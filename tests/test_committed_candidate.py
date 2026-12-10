"""`vitr test` and `vitr check` evaluate the committed candidate; uncommitted work is reported, never refused."""

import json
import os
import stat
import subprocess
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
    base = project.git("rev-parse", "HEAD")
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
    base = project.git("rev-parse", "HEAD")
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
    commit = project.git("rev-parse", "HEAD")
    assert outcome["commit"] == commit
    digest = gitio.code_digest(gitio.code_paths(gitio.tree(project.root, commit),
                                                *(lambda c: (c.code_include, c.code_exclude))(project.config())))
    seal = read_json(project.root / spec)["seal"]
    assert (outcome["code_sha256"], outcome["spec"]) == (digest, seal)
    assert (project.root / ".vitr" / "tests" / f"{seal}-{digest}.json").is_file()
    assert _no_candidates_left(project)


def test_check_reads_specification_from_commit(project):
    base = project.git("rev-parse", "HEAD")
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
                     if (p.is_file() or p.is_symlink()) and p.relative_to(destination).parts[0] != ".git")
    assert written == sorted(gitio.tree(project.root, commit))


def test_uncommitted_code_paths_is_sorted_empty_when_clean_and_same_over_mcp(project, capsys):
    base = project.git("rev-parse", "HEAD")
    _propose(project)
    project.commit("spec")
    clean = steps.check(project.config(), base)
    assert clean["uncommitted_code_paths"] == []
    project.write("tests/zeta_test_notes.py", "x = 1\n")
    project.write("src/app.py", PASSING)
    project.git("add", "src/app.py")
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
    base = project.git("rev-parse", "HEAD")
    _propose(project)
    with ScriptedEngine(proposal_answer(title="Second change")).patch():
        steps.propose(project.config(), "Add multiplication to the app.", "claude")
    project.commit("two specs")
    copies = []
    real = steps._candidate_copy

    def counting(config, commit):
        directory = real(config, commit)
        assert directory.parent == config.state / "runs"
        copies.append(directory)
        return directory

    with mock.patch.object(steps, "_candidate_copy", counting):
        result = steps.check(project.config(), base)
    assert result["verdict"] == "APPROVED" and len(result["specs"]) == 2
    assert len(copies) == 1 and not copies[0].exists()

    with mock.patch.object(steps, "_candidate_copy", counting):
        failing = mock.patch("vitr.extensions.runner", return_value=lambda config, target: 1 / 0)
        with failing, pytest.raises(ZeroDivisionError):
            steps.check(project.config(), base)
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


def test_documents_and_skill_describe_the_committed_candidate():
    design = (ROOT / "Vault/docs/design/review-process.md").read_text()
    architecture = (ROOT / "Vault/docs/architecture.md").read_text()
    skill = (ROOT / "src/vitr/skills/vitr-build-to-spec/SKILL.md").read_text()
    for text in (design, architecture, skill):
        assert "uncommitted_code_paths" in text or "uncommitted code paths" in text.lower()
        assert "refuse uncommitted" not in text.lower() and "refuses uncommitted" not in text.lower()
    assert "differs fails with `ERROR`" not in design
    assert "Running the committed candidate" in design
    assert "project's environment" in design
    for statement in ("Git view of the commit", "objects/info/alternates", "GIT_WORK_TREE",
                      "Vitr writes nothing into the project's own repository", "not part of the code digest"):
        assert statement in design, statement
    for statement in ("Git repository of the commit sharing the project's", "redirect a repository",
                      "Vitr writes nothing into the project's repository", "outside the code digest"):
        assert statement in " ".join(architecture.split()), statement


def test_committed_pytest_section_is_honored_in_the_copy(project):
    spec = _propose(project)
    project.write("pyproject.toml", "[tool.pytest.ini_options]\nrequired_plugins = 'vitr-plugin-that-is-not-installed'\n")
    project.commit("committed pytest section that cannot be met")
    project.write("pyproject.toml", "[project]\nname = 'sample'\n")
    outcome = steps.test(project.config(), project.root / spec)
    assert (outcome["status"], outcome["verdict"]) == ("COMPLETE", "REJECTED"), outcome
    assert "vitr-plugin-that-is-not-installed" in outcome["tests"][0]["output"]


def _git(directory, *args, env=None):
    import subprocess
    return subprocess.run(["git", "-C", str(directory), *args], capture_output=True, text=True, check=True,
                          env=env).stdout


def test_candidate_is_a_clean_git_view_of_the_commit(project, tmp_path):
    project.git("remote", "add", "origin", "https://example.invalid/sample.git")
    project.git("update-ref", "refs/remotes/origin/main", "HEAD")
    commit = project.git("rev-parse", "HEAD")
    project.write("src/untracked.py", "new = True\n")
    before = (_git(project.root, "for-each-ref"), _git(project.root, "count-objects", "-v"),
              (project.root / ".git" / "config").read_text())
    destination = tmp_path / "candidate"
    gitio.materialize(project.root, commit, destination)
    assert sorted(_git(destination, "ls-files").split()) == sorted(gitio.tree(project.root, commit))
    assert _git(destination, "rev-parse", "HEAD").strip() == commit
    assert _git(destination, "status", "--porcelain") == ""
    assert _git(destination, "symbolic-ref", "HEAD").strip() == "refs/heads/main"
    assert _git(destination, "remote", "get-url", "origin").strip() == "https://example.invalid/sample.git"
    assert _git(destination, "rev-parse", "refs/remotes/origin/main").strip() == commit
    after = (_git(project.root, "for-each-ref"), _git(project.root, "count-objects", "-v"),
             (project.root / ".git" / "config").read_text())
    assert after == before, "the project's repository gains no ref, object or configuration"
    objects = destination / ".git" / "objects"
    assert (objects / "info" / "alternates").read_text().strip() == str((project.root / ".git" / "objects").resolve())
    assert not [p for p in objects.rglob("*") if p.is_file() and p.parent.name not in ("info", "pack")], \
        "objects are read through alternates, never copied"
    older = tmp_path / "older"
    first = project.git("rev-list", "--max-parents=0", "HEAD")
    project.write("src/later.py", "later = True\n")
    project.commit("later")
    gitio.materialize(project.root, first, older)
    assert _git(older, "rev-parse", "HEAD").strip() == first
    detached = subprocess.run(["git", "-C", str(older), "symbolic-ref", "-q", "HEAD"], capture_output=True)
    assert detached.returncode != 0, "HEAD is detached at a commit the project's branch does not name"
    assert _git(older, "status", "--porcelain") == ""


def test_tests_see_the_candidate_repository_under_a_git_environment(project):
    spec = _propose(project)
    project.write("tests/test_app.py", "import subprocess\n\ndef test_add():\n"
                  "    listed = subprocess.run(['git', 'ls-files'], capture_output=True, text=True, check=True).stdout.split()\n"
                  "    assert 'tests/test_app.py' in listed\n"
                  "    assert 'src/untracked.py' not in listed\n"
                  "    assert subprocess.run(['git', 'status', '--porcelain', '--untracked-files=no'], capture_output=True, text=True).stdout == ''\n")
    project.commit("git-reading test")
    project.write("src/untracked.py", "new = True\n")
    project.git("add", "src/untracked.py")
    environment = {"GIT_DIR": str(project.root / ".git"), "GIT_WORK_TREE": str(project.root)}
    before = (_git(project.root, "for-each-ref"), _git(project.root, "symbolic-ref", "HEAD"),
              (project.root / ".git" / "config").read_text(), (project.root / ".git" / "index").read_bytes())
    with mock.patch.dict(os.environ, environment):
        outcome = steps.test(project.config(), project.root / spec)
        assert {k: os.environ[k] for k in environment} == environment, "the environment is restored"
    assert (outcome["status"], outcome["verdict"]) == ("COMPLETE", "APPROVED"), outcome
    after = (_git(project.root, "for-each-ref"), _git(project.root, "symbolic-ref", "HEAD"),
             (project.root / ".git" / "config").read_text(), (project.root / ".git" / "index").read_bytes())
    assert after == before, "building the view under a redirecting environment leaves the project's repository as it was"
    project.git("rm", "-q", "--cached", "src/untracked.py")
    (project.root / "src/untracked.py").unlink()
    project.write("tests/test_app.py", "def test_add():\n    assert False\n")
    project.commit("regress")
    with mock.patch.dict(os.environ, environment):
        rejected = steps.test(project.config(), project.root / spec)
        assert {k: os.environ[k] for k in environment} == environment, "restored after a rejected run"
        with mock.patch("vitr.extensions.runner", return_value=lambda config, target: (_ for _ in ()).throw(OSError("cannot start"))):
            unstartable = steps.test(project.config(), project.root / spec)
        assert {k: os.environ[k] for k in environment} == environment, "restored after a runner that cannot start"
    assert rejected["verdict"] == "REJECTED"
    assert unstartable["status"] == "ERROR"


def test_view_carries_submodule_entries_and_the_shallow_boundary(project, tmp_path):
    other = project.git("rev-parse", "HEAD")
    project.git("update-index", "--add", "--cacheinfo", f"160000,{other},vendor/lib")
    project.git("commit", "-q", "-m", "submodule entry")
    commit = project.git("rev-parse", "HEAD")
    (project.root / ".git" / "shallow").write_text(other + "\n")
    destination = tmp_path / "candidate"
    gitio.materialize(project.root, commit, destination)
    assert (destination / "vendor/lib").is_dir() and not any((destination / "vendor/lib").iterdir())
    assert _git(destination, "status", "--porcelain") == ""
    assert (destination / ".git" / "shallow").read_text() == other + "\n"


def test_building_the_git_view_under_a_git_environment_leaves_the_project_repository_unchanged(project, tmp_path):
    commit = project.git("rev-parse", "HEAD")
    project.write("src/app.py", FAILING)
    project.git("add", "src/app.py")
    git_dir = project.root / ".git"
    before = (_git(project.root, "for-each-ref"), (git_dir / "HEAD").read_text(), (git_dir / "config").read_text(),
              (git_dir / "index").read_bytes(), _git(project.root, "count-objects", "-v"))
    destination = tmp_path / "candidate"
    with mock.patch.dict(os.environ, {"GIT_DIR": str(git_dir), "GIT_WORK_TREE": str(project.root),
                                      "GIT_INDEX_FILE": str(git_dir / "index")}):
        gitio.materialize(project.root, commit, destination)
    after = (_git(project.root, "for-each-ref"), (git_dir / "HEAD").read_text(), (git_dir / "config").read_text(),
             (git_dir / "index").read_bytes(), _git(project.root, "count-objects", "-v"))
    assert after == before
    assert _git(destination, "rev-parse", "HEAD").strip() == commit
    assert sorted(_git(destination, "ls-files").split()) == sorted(gitio.tree(project.root, commit))
    assert _git(destination, "status", "--porcelain") == "", "the staged change stays in the project"
    assert (destination / "src/app.py").read_text() != FAILING


def test_view_from_a_linked_worktree_is_clean(project, tmp_path):
    linked = tmp_path / "linked"
    project.git("worktree", "add", "-q", "--detach", str(linked))
    commit = project.git("rev-parse", "HEAD")
    destination = tmp_path / "candidate"
    gitio.materialize(linked, commit, destination)
    assert _git(destination, "status", "--porcelain") == ""
    assert sorted(_git(destination, "ls-files").split()) == sorted(gitio.tree(project.root, commit))
