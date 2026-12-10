"""`vitr check` over a commit range, and the pytest runner's configured interpreter."""

import json
import os
import stat
import sys
from pathlib import Path
from unittest import mock

import pytest

from vitr import gitio, mcp, runners, steps
from vitr.canonical import read_json, write_json
from vitr.config import parse
from vitr.errors import ConfigError

from helpers import CONFIG, Project, ScriptedEngine, proposal_answer

FIELDS = {"step", "class", "status", "verdict", "base", "commit", "code_paths", "specs", "problems",
          "uncommitted_code_paths"}


@pytest.fixture
def project():
    project = Project()
    yield project
    project.close()


def head(project):
    return project.head()


def propose(project, **overrides):
    engine = ScriptedEngine(proposal_answer(**overrides))
    with engine.patch():
        result = steps.propose(project.config(), "Add subtraction to the app.", "claude")
    assert result["verdict"] == "APPROVED", result
    return Path(result["spec"]).relative_to(project.root).as_posix()


def no_runner():
    return mock.patch("vitr.extensions.runner", side_effect=AssertionError("no test may run"))


def test_code_change_without_specification_is_rejected(project):
    base = head(project)
    project.write("src/app.py", "def add(a, b):\n    return b + a\n")
    project.commit("code only")
    result = steps.check(project.config(), base)
    assert set(result) == FIELDS
    assert (result["status"], result["verdict"]) == ("COMPLETE", "REJECTED")
    assert (result["base"], result["commit"]) == (base, head(project))
    assert result["code_paths"] == ["src/app.py"]
    assert result["specs"] == []
    assert len(result["problems"]) == 1 and "src/app.py" in result["problems"][0]
    assert steps.exit_code(result) == 1


def test_docs_only_range_approves_with_nothing_to_run(project):
    base = head(project)
    project.write("docs/architecture.md", "# Architecture\n\nRecords live in two tables.\n")
    project.commit("docs")
    with no_runner():
        result = steps.check(project.config(), base)
    assert (result["status"], result["verdict"]) == ("COMPLETE", "APPROVED")
    assert (result["code_paths"], result["specs"], result["problems"]) == ([], [], [])


def test_valid_specification_with_passing_tests_approves(project):
    base = head(project)
    spec = propose(project)
    project.write("src/app.py", "def add(a, b):\n    return b + a\n")
    project.commit("change with spec")
    config = project.config()
    result = steps.check(config, base, "build")
    assert set(result) == FIELDS
    assert (result["status"], result["verdict"]) == ("COMPLETE", "APPROVED"), result
    assert result["code_paths"] == ["src/app.py"]
    document = read_json(project.root / spec)
    assert result["specs"] == [{"path": spec, "seal": document["seal"], "problems": [], "test": "APPROVED"}]
    recorded = list((project.root / ".vitr/tests").glob(f"{document['seal']}-*.json"))
    assert len(recorded) == 1
    assert read_json(recorded[0])["verdict"] == "APPROVED"
    assert steps.exit_code(result) == 0


def test_failing_test_rejects(project):
    base = head(project)
    propose(project)
    project.write("src/app.py", "def add(a, b):\n    return a - b\n")
    project.commit("broken change")
    result = steps.check(project.config(), base)
    assert (result["status"], result["verdict"]) == ("COMPLETE", "REJECTED")
    assert result["specs"][0]["test"] == "REJECTED"
    assert result["specs"][0]["problems"] == []


def test_invalid_specification_rejects_and_others_still_run(project):
    base = head(project)
    broken = propose(project, title="Broken change")
    valid = propose(project, title="Valid change")
    document = read_json(project.root / broken)
    document["title"] = "Edited after sealing"
    write_json(project.root / broken, document)
    project.commit("two specs")
    result = steps.check(project.config(), base)
    assert (result["status"], result["verdict"]) == ("COMPLETE", "REJECTED")
    entries = {entry["path"]: entry for entry in result["specs"]}
    assert set(entries) == {broken, valid}
    assert "the seal does not match the content" in entries[broken]["problems"]
    assert entries[broken]["test"] is None
    assert (entries[valid]["problems"], entries[valid]["test"]) == ([], "APPROVED")


def test_unfinished_test_step_is_error_not_rejection(project):
    base = head(project)
    spec = propose(project)
    project.write("vitr.toml", CONFIG.replace('runner = "pytest"\n', ""))
    project.commit("spec without a runner")
    result = steps.check(project.config(), base)
    assert (result["status"], result["verdict"]) == ("ERROR", None)
    assert spec in result["message"] and "runner" in result["message"]
    assert steps.exit_code(result) == 3


def test_policy_and_unknown_base(project):
    project.write("vitr.toml", CONFIG + '\n[policy.review_only]\nallow = ["model"]\ndecides = ["model"]\n')
    project.commit("policy")
    config = project.config()
    result = steps.check(config, head(project), "review_only")
    assert (result["status"], result["verdict"]) == ("POLICY", None)
    result = steps.check(config, "0" * 40)
    assert (result["status"], result["verdict"]) == ("ERROR", None)


def test_mcp_tool_matches_command_line(project, capsys):
    tool = next(t for t in mcp.TOOLS if t["name"] == "check")
    assert tool["inputSchema"]["required"] == ["base"]
    assert set(tool["inputSchema"]["properties"]) == {"base", "commit", "context"}
    base = head(project)
    propose(project)
    project.commit("spec")
    from vitr import cli
    code = cli.main(["-C", str(project.root), "check", "--base", base])
    printed = json.loads(capsys.readouterr().out)
    assert code == 0
    assert mcp.call(project.root, "check", {"base": base}) == printed
    fixed = head(project)
    project.write("docs/later.md", "# Later\n")
    project.commit("later")
    code = cli.main(["-C", str(project.root), "check", "--base", base, "--commit", fixed])
    printed = json.loads(capsys.readouterr().out)
    assert code == 0 and printed["commit"] == fixed
    assert mcp.call(project.root, "check", {"base": base, "commit": fixed}) == printed


def test_check_of_a_fixed_commit_ignores_commits_made_after_it(project):
    base = head(project)
    spec = propose(project)
    project.write("src/app.py", "def add(a, b):\n    return b + a\n")
    project.commit("change with spec")
    fixed = head(project)
    fixed_code = gitio.code_digest(steps._candidate_code(project.config(), fixed))
    # Another session commits a broken change, new code and a revised specification after the
    # commit was captured.
    project.write("src/app.py", "def add(a, b):\n    return a - b\n")
    project.write("src/other.py", "VALUE = 1\n")
    later_spec = spec[:-len(".json")] + "-later.json"
    project.write(later_spec, (project.root / spec).read_text())
    project.commit("later, with a broken change and another specification")
    assert head(project) != fixed
    result = steps.check(project.config(), base, "build", fixed)
    assert (result["status"], result["verdict"]) == ("COMPLETE", "APPROVED"), result
    assert (result["base"], result["commit"]) == (base, fixed)
    assert result["code_paths"] == ["src/app.py"]
    assert [entry["path"] for entry in result["specs"]] == [spec]
    document = read_json(project.root / spec)
    records = [read_json(path) for path in (project.root / ".vitr/tests").glob(f"{document['seal']}-*.json")]
    assert [(r["commit"], r["code_sha256"], r["verdict"]) for r in records] == [(fixed, fixed_code, "APPROVED")]
    # HEAD itself carries the failing change.
    assert steps.check(project.config(), base, "build")["verdict"] == "REJECTED"
    unknown = steps.check(project.config(), base, "build", "0" * 40)
    assert (unknown["status"], unknown["verdict"]) == ("ERROR", None)


def test_check_keeps_candidate_when_head_moves_during_run(project):
    base = head(project)
    spec = propose(project)
    project.write("src/app.py", "def add(a, b):\n    return b + a\n")
    project.commit("change with spec")
    fixed = head(project)
    copy = steps._candidate_copy

    def commit_then_copy(config, commit):
        # Another session commits while the check runs, after it resolved its candidate.
        project.write("src/app.py", "def add(a, b):\n    return a - b\n")
        project.commit("committed during the check")
        return copy(config, commit)

    with mock.patch.object(steps, "_candidate_copy", side_effect=commit_then_copy):
        result = steps.check(project.config(), base, "build")
    assert head(project) != fixed
    assert (result["status"], result["verdict"], result["commit"]) == ("COMPLETE", "APPROVED", fixed), result
    document = read_json(project.root / spec)
    records = [read_json(path) for path in (project.root / ".vitr/tests").glob(f"{document['seal']}-*.json")]
    assert [(r["commit"], r["verdict"]) for r in records] == [(fixed, "APPROVED")]


def configured(tests):
    data = {"project": {"name": "x"}, "change_classes": {"docs": {}}, "code": {"include": ["src/**"]},
            "tests": tests}
    return parse(Path("/project"), data)


def test_tests_python_setting_is_parsed_and_checked():
    assert configured({"runner": "pytest"}).python is None
    assert configured({"python": "python3.12"}).python == "python3.12"
    assert configured({"python": ".venv/bin/python"}).python == "/project/.venv/bin/python"
    for bad in ("", "  ", 3, ["python3"]):
        with pytest.raises(ConfigError):
            configured({"python": bad})


def fake_interpreter(directory: Path, name: str) -> Path:
    """An executable that records its arguments and succeeds."""
    path = directory / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > "{path}.args"\n')
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def test_pytest_runner_uses_configured_interpreter(project, tmp_path):
    root = str(project.root)
    arguments = ["-m", "pytest", "-q", "-p", "no:cacheprovider", "--rootdir", root, "--confcutdir", root,
                 "-c", os.devnull, "tests/test_app.py"]
    script = fake_interpreter(project.root, "env/bin/python")
    project.write("vitr.toml", CONFIG.replace('runner = "pytest"', 'runner = "pytest"\npython = "env/bin/python"'))
    outcome = runners.pytest(project.config(), "tests/test_app.py")
    assert outcome["outcome"] == "passed"
    assert Path(f"{script}.args").read_text().split("\n")[:-1] == arguments

    command = fake_interpreter(tmp_path, "projectpython")
    project.write("vitr.toml", CONFIG.replace('runner = "pytest"', 'runner = "pytest"\npython = "projectpython"'))
    with mock.patch.dict(os.environ, {"PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}"}):
        assert runners.pytest(project.config(), "tests/test_app.py")["outcome"] == "passed"
    assert Path(f"{command}.args").read_text().split("\n")[:-1] == arguments

    project.write("vitr.toml", CONFIG)
    with mock.patch("subprocess.run") as run:
        run.return_value = mock.Mock(returncode=0, stdout="", stderr="")
        runners.pytest(project.config(), "tests/test_app.py")
    assert run.call_args.args[0] == [sys.executable, *arguments]


def test_missing_interpreter_fails_plainly(project):
    spec = propose(project)
    project.write("vitr.toml", CONFIG.replace('runner = "pytest"', 'runner = "pytest"\npython = "env/missing/python"'))
    project.commit("spec and missing interpreter")
    with mock.patch("subprocess.run", wraps=__import__("subprocess").run) as run:
        result = steps.test(project.config(), project.root / spec)
    assert (result["status"], result["verdict"]) == ("ERROR", None)
    assert "env/missing/python" in result["message"]
    assert all(call.args[0][0] != sys.executable for call in run.call_args_list)
    assert not (project.root / ".vitr/tests").exists() or not list((project.root / ".vitr/tests").iterdir())


def test_unreadable_specification_is_named_and_others_still_run(project):
    base = head(project)
    valid = propose(project)
    project.write("specs/garbled.json", "{not json")
    project.commit("garbled spec")
    result = steps.check(project.config(), base)
    assert (result["status"], result["verdict"]) == ("COMPLETE", "REJECTED")
    entries = {entry["path"]: entry for entry in result["specs"]}
    assert entries["specs/garbled.json"]["test"] is None
    assert "not a readable JSON specification" in entries["specs/garbled.json"]["problems"][0]
    assert entries[valid]["test"] == "APPROVED"


@pytest.mark.parametrize("directory", ["./specs/", ".", "./"])
def test_specs_directory_is_normalized(project, directory):
    project.write("vitr.toml", CONFIG.replace('name = "sample"', f'name = "sample"\nspecs = "{directory}"'))
    project.commit("specs directory")
    base = head(project)
    spec = propose(project)
    project.commit("spec")
    result = steps.check(project.config(), base)
    assert (result["status"], result["verdict"]) == ("COMPLETE", "APPROVED"), result
    assert spec in [entry["path"] for entry in result["specs"]]


def test_each_distinct_target_runs_once_and_every_specification_is_recorded(project):
    base = head(project)
    second = {"id": "T2", "layer": "unit", "target": "tests/test_other.py", "covers": ["A1"], "purpose": "proves more"}
    first = propose(project, title="First change")
    revised = propose(project, title="Revised change", tests=[*proposal_answer()["tests"], second])
    project.write("tests/test_other.py", "def test_other():\n    assert True\n")
    project.commit("two specifications naming the same test")
    ran = []

    def counting(config, target):
        ran.append(target)
        return {"outcome": "failed" if target == "tests/test_other.py" else "passed"}

    with mock.patch("vitr.extensions.runner", return_value=counting):
        result = steps.check(project.config(), base)
    assert ran == ["tests/test_app.py", "tests/test_other.py"], "each distinct target ran once, in first-appearance order"
    entries = {entry["path"]: entry["test"] for entry in result["specs"]}
    assert entries == {first: "APPROVED", revised: "REJECTED"}
    assert result["verdict"] == "REJECTED"
    recorded = {read_json(path)["spec"]: read_json(path) for path in (project.root / ".vitr" / "tests").glob("*.json")}
    assert {seal: [t["target"] for t in record["tests"]] for seal, record in recorded.items()} == {
        read_json(project.root / first)["seal"]: ["tests/test_app.py"],
        read_json(project.root / revised)["seal"]: ["tests/test_app.py", "tests/test_other.py"]}


def test_unavailable_confinement_is_error_for_test_and_check(project):
    from vitr import gitio
    from vitr.errors import VitrError
    base = head(project)
    first = propose(project, title="First change")
    second = propose(project, title="Second change")
    project.commit("two specifications")
    refusal = VitrError("Candidate tests cannot run read-only against the project's repository: unshare: Operation not permitted")
    ran = []
    with mock.patch.object(gitio, "confine", side_effect=refusal), \
            mock.patch("vitr.extensions.runner", return_value=lambda config, target: ran.append(target)):
        tested = steps.test(project.config(), project.root / first)
        checked = steps.check(project.config(), base)
    assert ran == [], "no target runs"
    assert (tested["status"], tested.get("verdict")) == ("ERROR", None), tested
    assert "cannot run read-only" in tested["message"]
    assert (checked["status"], checked.get("verdict")) == ("ERROR", None), checked
    assert first in checked["message"] and second in checked["message"] and "cannot run read-only" in checked["message"]
    assert not list((project.root / ".vitr" / "tests").glob("*.json")), "no result is recorded"
