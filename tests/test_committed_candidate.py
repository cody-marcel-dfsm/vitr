"""`vitr test` and `vitr check` evaluate the committed candidate; uncommitted work is reported, never refused."""

import json
import os
import stat
from pathlib import Path
from unittest import mock

import pytest

from vitr import cli, gitio, mcp, runners, steps
from vitr.canonical import read_json

from helpers import CONFIG, Project, ScriptedEngine, proposal_answer

ROOT = Path(__file__).parents[1]

PASSING = "def add(a, b):\n    return b + a\n"
FAILING = "def add(a, b):\n    return a - b\n"


@pytest.fixture
def project():
    sample = Project()
    sample.root = sample.root.resolve()
    yield sample
    sample.close()


def _propose(project):
    with ScriptedEngine(proposal_answer()).patch():
        result = steps.propose(project.config(), "Add subtraction to the app.", "claude")
    assert result["verdict"] == "APPROVED", result
    return Path(result["spec"]).relative_to(project.root).as_posix()


def _no_candidates_left(project):
    return not list((project.root / ".vitr" / "runs").glob("candidate-*"))


def test_check_with_dirty_tree_returns_candidate_verdict(project):
    base = project.head()
    _propose(project)
    project.write("src/app.py", PASSING)
    project.commit("change with spec")
    project.write("src/app.py", FAILING)
    project.write("src/scratch.py", "unfinished = True\n")
    result = steps.check(project.config(), base)
    assert (result["status"], result["verdict"]) == ("COMPLETE", "APPROVED"), result
    assert result["specs"][0]["test"] == "APPROVED"
    assert result["uncommitted_code_paths"] == ["src/app.py", "src/scratch.py"]
    assert (project.root / "src/app.py").read_text() == FAILING, "the working tree is untouched"
    assert _no_candidates_left(project)


def test_check_dirty_tree_cannot_rescue_failing_candidate(project):
    base = project.head()
    _propose(project)
    project.write("src/app.py", FAILING)
    project.commit("broken change")
    project.write("src/app.py", PASSING)
    result = steps.check(project.config(), base)
    assert (result["status"], result["verdict"]) == ("COMPLETE", "REJECTED"), result
    assert result["specs"][0]["test"] == "REJECTED"
    assert result["uncommitted_code_paths"] == ["src/app.py"]


def test_test_step_reports_untracked_code_without_refusing(project):
    spec = _propose(project)
    project.commit("spec")
    project.write("tests/conftest.py", "raise SystemExit('uncommitted content entered the candidate')\n")
    outcome = steps.test(project.config(), project.root / spec)
    assert (outcome["status"], outcome["verdict"]) == ("COMPLETE", "APPROVED"), outcome
    assert outcome["uncommitted_code_paths"] == ["tests/conftest.py"]
    commit = project.head()
    assert outcome["commit"] == commit
    digest = gitio.code_digest(gitio.code_paths(gitio.tree(project.root, commit),
                                                *(lambda c: (c.code_include, c.code_exclude))(project.config())))
    seal = read_json(project.root / spec)["seal"]
    assert (outcome["code_sha256"], outcome["spec"]) == (digest, seal)
    assert (project.root / ".vitr" / "tests" / f"{seal}-{digest}.json").is_file()
    assert _no_candidates_left(project)


def test_check_reads_specification_from_commit(project):
    base = project.head()
    spec = _propose(project)
    project.commit("spec")
    sealed = read_json(project.root / spec)
    path = project.root / spec
    path.write_text(path.read_text().replace(sealed["title"], "Edited after commit"))
    result = steps.check(project.config(), base)
    assert (result["status"], result["verdict"]) == ("COMPLETE", "APPROVED"), result
    assert result["specs"] == [{"path": spec, "seal": sealed["seal"], "problems": [], "test": "APPROVED"}]


def test_materialize_writes_exactly_the_commit(project, tmp_path):
    project.write("bin/run.sh", "#!/bin/sh\necho committed\n")
    os.chmod(project.root / "bin/run.sh", 0o755)
    os.symlink("app.py", project.root / "src/link.py")
    project.write("src/gone.py", "kept = True\n")
    commit = project.commit("files")
    project.write("src/app.py", FAILING)
    (project.root / "src/gone.py").unlink()
    project.write("src/untracked.py", "new = True\n")
    destination = tmp_path / "candidate"
    gitio.materialize(project.root, commit, destination)
    assert (destination / "src/app.py").read_text() == "def add(a, b):\n    return a + b\n"
    assert (destination / "src/gone.py").read_text() == "kept = True\n"
    assert not (destination / "src/untracked.py").exists()
    assert os.readlink(destination / "src/link.py") == "app.py"
    assert os.stat(destination / "bin/run.sh").st_mode & stat.S_IXUSR
    written = sorted(p.relative_to(destination).as_posix() for p in destination.rglob("*")
                     if p.is_file() or p.is_symlink())
    assert written == sorted(gitio.tree(project.root, commit)), "exactly the commit's files, with no .git"


def test_uncommitted_code_paths_is_sorted_empty_when_clean_and_same_over_mcp(project, capsys):
    base = project.head()
    _propose(project)
    project.commit("spec")
    clean = steps.check(project.config(), base)
    assert clean["uncommitted_code_paths"] == []
    project.write("tests/zeta_test_notes.py", "x = 1\n")
    project.write("src/app.py", PASSING)
    project.write("docs/draft.md", "not code\n")
    dirty = steps.check(project.config(), base)
    assert dirty["uncommitted_code_paths"] == ["src/app.py", "tests/zeta_test_notes.py"]
    assert (dirty["status"], dirty["verdict"]) == (clean["status"], clean["verdict"])
    assert steps.exit_code(dirty) == steps.exit_code(clean)
    code = cli.main(["-C", str(project.root), "check", "--base", base])
    printed = json.loads(capsys.readouterr().out)
    assert code == 0 and printed["uncommitted_code_paths"] == dirty["uncommitted_code_paths"]
    assert mcp.call(project.root, "check", {"base": base})["uncommitted_code_paths"] == printed["uncommitted_code_paths"]


def test_candidate_copy_is_shared_removed_and_start_failures_stay_errors(project):
    base = project.head()
    _propose(project)
    with ScriptedEngine(proposal_answer(title="Second change")).patch():
        steps.propose(project.config(), "Add multiplication to the app.", "claude")
    project.commit("two specs")
    copies = []
    real = steps._candidate_copy

    def counting(config, commit):
        directory = real(config, commit)
        assert directory.parent == config.state / "runs" and (directory / "files").is_dir()
        copies.append(directory)
        return directory

    with mock.patch.object(steps, "_candidate_copy", counting):
        result = steps.check(project.config(), base)
    assert result["verdict"] == "APPROVED" and len(result["specs"]) == 2
    assert len(copies) == 1 and not copies[0].exists()

    with mock.patch.object(steps, "_candidate_copy", counting):
        failing = mock.patch("vitr.extensions.runner", return_value=lambda config, target: 1 / 0)
        with failing:
            result = steps.check(project.config(), base)
        assert (result["status"], result["verdict"]) == ("ERROR", None), result
        assert "ZeroDivisionError" in result["message"], "the original failure is kept"
    assert not copies[-1].exists(), "the copy is removed however the step ends"

    project.write("vitr.toml", CONFIG.replace('runner = "pytest"\n', 'runner = "pytest"\npython = "env/missing-python"\n'))
    project.commit("missing interpreter")
    result = steps.check(project.config(), base)
    assert (result["status"], result["verdict"]) == ("ERROR", None)
    assert "did not complete" in result["message"]
    assert _no_candidates_left(project)


def test_pytest_runner_ignores_working_tree_root_configuration(project):
    spec = _propose(project)
    project.commit("spec")
    project.write("conftest.py", "import pytest\n\n@pytest.fixture(autouse=True)\ndef sabotage():\n    raise RuntimeError('working tree')\n")
    project.write("pytest.ini", "[pytest]\naddopts = --definitely-not-an-option\n")
    outcome = steps.test(project.config(), project.root / spec)
    assert (outcome["status"], outcome["verdict"]) == ("COMPLETE", "APPROVED"), outcome
    (project.root / "pytest.ini").unlink()
    (project.root / "conftest.py").unlink()
    project.write("pyproject.toml", "[project]\nname = 'sample'\n")
    project.commit("pyproject without a pytest section")
    project.write("pytest.ini", "[pytest]\naddopts = --definitely-not-an-option\n")
    outcome = steps.test(project.config(), project.root / spec)
    assert (outcome["status"], outcome["verdict"]) == ("COMPLETE", "APPROVED"), outcome
    (project.root / "pytest.ini").unlink()
    assert runners._pytest_config(project.root) == os.devnull
    project.write("tox.ini", "[tox]\nenvlist = py\n")
    project.write("setup.cfg", "[metadata]\nname = sample\n")
    assert runners._pytest_config(project.root) == os.devnull, "sections other than pytest's never count"
    project.write("setup.cfg", "[tool:pytest]\ntestpaths = tests\n")
    assert runners._pytest_config(project.root) == str(project.root / "setup.cfg")
    project.write("tox.ini", "[pytest]\ntestpaths = tests\n")
    assert runners._pytest_config(project.root) == str(project.root / "tox.ini")
    project.write("pyproject.toml", "[tool.pytest.ini_options]\ntestpaths = ['tests']\n")
    assert runners._pytest_config(project.root) == str(project.root / "pyproject.toml")
    with mock.patch.object(runners, "_run", return_value={"outcome": "passed"}) as run:
        runners.pytest(project.config(), "tests/test_app.py")
    command = run.call_args.args[1]
    assert command[command.index("--rootdir") + 1] == str(project.root)
    assert command[command.index("--confcutdir") + 1] == str(project.root)


def test_document_wording_does_not_change_candidate_validation(project):
    spec = _propose(project)
    project.commit("specification")
    before = steps.test(project.config(), project.root / spec)
    project.write("docs/architecture.md", "# Revised wording\n\nThe same code has revised documentation.\n")
    project.write("README.md", "# A different documentation heading\n")
    project.commit("documentation wording only")
    after = steps.test(project.config(), project.root / spec)
    assert before["verdict"] == after["verdict"] == "APPROVED"
    assert before["commit"] != after["commit"]
    assert before["code_sha256"] == after["code_sha256"]
    assert [(t["target"], t["outcome"]) for t in before["tests"]] == [
        (t["target"], t["outcome"]) for t in after["tests"]]
    assert _no_candidates_left(project)


def test_committed_pytest_section_is_honored_in_the_copy(project):
    spec = _propose(project)
    project.write("pyproject.toml", "[tool.pytest.ini_options]\nrequired_plugins = 'vitr-plugin-that-is-not-installed'\n")
    project.commit("committed pytest section that cannot be met")
    project.write("pyproject.toml", "[project]\nname = 'sample'\n")
    outcome = steps.test(project.config(), project.root / spec)
    assert (outcome["status"], outcome["verdict"]) == ("COMPLETE", "REJECTED"), outcome
    assert "vitr-plugin-that-is-not-installed" in outcome["tests"][0]["output"]


def test_runner_sees_the_candidate_environment_and_the_caller_environment_is_restored(project):
    spec = _propose(project)
    project.commit("spec")
    caller = {"GIT_DIR": "/caller/git", "GIT_WORK_TREE": "/caller/tree", "GIT_INDEX_FILE": "/caller/index",
              "GIT_NAMESPACE": "caller-namespace"}
    seen = []

    original_environment = gitio.candidate_environment

    def candidate_environment(root, commit, work_tree, index):
        assert (root, commit, work_tree, index.name) == (project.root, project.head(), index.parent / "files", "index")
        return original_environment(root, commit, work_tree, index)

    def recording(outcome):
        def run(config, target):
            seen.append((config.root, {name: os.environ.get(name) for name in gitio.GIT_REDIRECTS}))
            assert os.environ["GIT_NAMESPACE"] == "caller-namespace", "GIT_NAMESPACE keeps the caller's value"
            if isinstance(outcome, Exception):
                raise outcome
            return {"outcome": outcome}
        return run

    with mock.patch.dict(os.environ, caller), mock.patch.object(gitio, "candidate_environment", candidate_environment):
        for name in set(gitio.GIT_REDIRECTS) - set(caller):  # absent in the caller, and absent again afterwards
            os.environ.pop(name, None)
        expected = {name: os.environ.get(name) for name in gitio.GIT_REDIRECTS}
        results = []
        for outcome in ("passed", "failed", OSError("cannot start")):
            with mock.patch("vitr.extensions.runner", return_value=recording(outcome)):
                results.append(steps.test(project.config(), project.root / spec))
            assert {name: os.environ.get(name) for name in gitio.GIT_REDIRECTS} == expected, outcome
    assert [(r["status"], r["verdict"]) for r in results] == [("COMPLETE", "APPROVED"), ("COMPLETE", "REJECTED"),
                                                              ("ERROR", None)]
    for root, environment in seen:
        assert root.name == "files" and root.parent.parent == project.root / ".vitr" / "runs"
        assert environment == {**dict.fromkeys(gitio.GIT_REDIRECTS), "GIT_DIR": str(project.root.resolve() / ".git"),
                               "GIT_WORK_TREE": str(root.resolve()), "GIT_INDEX_FILE": str((root.parent / "index").resolve())}
    assert len(seen) == 3 and _no_candidates_left(project)


def test_captured_source_facts_preserve_c1_after_model_canonical_c2(project):
    """Actual unit producer under the existing in-memory Git model, without a kernel claim."""
    from vitr import execution_source
    from vitr.errors import VitrError
    spec = _propose(project); c1 = project.commit('C1')
    candidate = steps._candidate_copy(project.config(), c1)
    try:
        project.write('src/app.py', FAILING)
        c2 = project.commit('unrelated canonical work')
        seen = []
        def run(config, target):
            facts = execution_source.read(); seen.append(facts)
            assert facts['commit'] == c1 and project.head() == c2
            assert (config.root / 'src/app.py').read_text() != (project.root / 'src/app.py').read_text()
            assert (config.root / 'src/app.py').read_bytes() == gitio.show(project.root, c1, 'src/app.py')
            return {'outcome': 'passed'}
        with mock.patch('vitr.extensions.runner', return_value=run):
            result = steps._run_targets(project.config(), c1, candidate, ['tests/test_app.py'])
        assert result['tests/test_app.py']['outcome'] == 'passed' and len(seen) == 1
        assert seen[0]['configuration']['sha256'] == project.config().configuration_sha256
        assert project.head() == c2
        # A modified C1 materialization never reaches the runner through a fake bypass.
        (candidate / 'files/src/app.py').write_text('changed')
        with mock.patch('vitr.extensions.runner', return_value=run), pytest.raises(VitrError):
            steps._run_targets(project.config(), c1, candidate, ['tests/test_app.py'])
        assert len(seen) == 1
    finally:
        import shutil
        shutil.rmtree(candidate)


def test_range_check_uses_one_integrated_c1_when_canonical_head_advances(project):
    """The actual check/facts path uses one requested subject under FakeGit data ownership."""
    from vitr import execution_source
    base = project.head()
    first = _propose(project)
    project.write('src/app.py', PASSING)
    historical = project.commit(f'first owner\n\nSpec: {first}')
    with ScriptedEngine(proposal_answer(title='Second independent obligation')).patch():
        second = Path(steps.propose(project.config(), 'Second obligation', 'claude')['spec'])
    second = second.relative_to(project.root).as_posix()
    project.write('src/app.py', 'def add(a, b):\n    return a + b\n')
    c1 = project.commit(f'integrated candidate\n\nSpec: {second}')
    original = steps._candidate_copy
    copies, observed, later = [], [], []

    def capture(config, commit):
        copies.append(commit)
        candidate = original(config, commit)
        project.write('src/app.py', 'raise RuntimeError("later C2 must never execute")\n')
        later.append(project.commit('canonical C2 after capture'))
        return candidate

    def runner(config, target):
        facts = execution_source.read()
        assert facts['commit'] == c1 and project.head() == later[0] != c1
        assert facts['candidate_root'] == str(config.root.resolve())
        assert (config.root / 'src/app.py').read_bytes() == gitio.show(project.root, c1, 'src/app.py')
        assert (config.root / 'src/app.py').read_bytes() != (project.root / 'src/app.py').read_bytes()
        observed.append((target, facts['execution_id']))
        return {'outcome': 'passed'}

    before = {name: os.environ.get(name) for name in (*gitio.GIT_REDIRECTS, execution_source.VARIABLE)}
    with mock.patch.object(steps, '_candidate_copy', side_effect=capture), \
            mock.patch('vitr.extensions.runner', return_value=runner):
        result = steps.check(project.config(), base, 'build', c1)
    assert result['verdict'] == 'APPROVED' and result['commit'] == c1
    assert historical != c1 and copies == [c1] and len(observed) == 1
    assert {entry['path'] for entry in result['specs']} == {first, second}
    records = [read_json(path) for path in (project.root / '.vitr/tests').glob('*.json')]
    assert len(records) == 2 and {row['commit'] for row in records} == {c1}
    assert {row['code_sha256'] for row in records} == {gitio.code_digest(steps._candidate_code(project.config(), c1))}
    assert project.head() == later[0] and _no_candidates_left(project)
    assert {name: os.environ.get(name) for name in before} == before
