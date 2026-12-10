"""Runner-owned pre-seal contracts without test collection or execution."""
import json
from pathlib import Path
from unittest import mock

import pytest

from helpers import Project, ScriptedEngine, proposal_answer, finding
from vitr import cli, extensions, mcp, runners, spec, steps
from vitr.canonical import read_json
from vitr.errors import VitrError


@pytest.fixture
def project():
    value = Project()
    yield value
    value.close()


def answer(target, scope=None):
    values = {"tests": [{"id": "T1", "layer": "unit", "target": target,
                          "covers": ["A1"], "purpose": "proves the behavior"}]}
    if scope is not None:
        values["scope"] = scope
    return proposal_answer(**values)


def proposed(project, response):
    with ScriptedEngine(response).patch():
        return steps.propose(project.config(), "A controlled change.", "claude")


@pytest.mark.parametrize("target", ["pytest tests/test_app.py", "python -m pytest tests/test_app.py",
    "tools/vitr --help", "complete native range check", "tests/does_not_exist.py", "-k", "", "::test_app"])
def test_invalid_targets_reject_before_seal_and_preserve_answer(project, target):
    response = answer(target)
    response["findings"] = [finding("medium")]
    with mock.patch.object(runners, "_run", side_effect=AssertionError("no test execution")), \
            mock.patch.object(spec, "sealed", side_effect=AssertionError("no sealing")):
        result = proposed(project, response)
    assert (result["status"], result["verdict"]) == ("COMPLETE", "REJECTED")
    assert "spec" not in result
    assert len(result["findings"]) == 2
    gap = result["findings"][1]
    assert gap["kind"] == "requirement_gap" and gap["risk"] == "high"
    assert f"Test T1 target {target!r}:" in gap["summary"]
    assert gap["reproduction"] == "Configured runner 'pytest' validate_target"
    assert read_json(project.root / ".vitr/runs" / result["run"] / "answer.json") == response
    assert not list((project.root / "specs").glob("*.json"))


@pytest.mark.parametrize("target", ["tests/test_app.py", "tests/", "tests/test_app.py::test_add",
                                     "tests/test_app.py::test_future[param with spaces]"])
def test_existing_paths_and_future_selectors_are_accepted(project, target):
    assert proposed(project, answer(target))["verdict"] == "APPROVED"


def test_path_spaces_future_files_and_no_live_verification(project):
    project.write("tests/test with spaces.py", "def test_ok(): pass\n")
    assert proposed(project, answer("tests/test with spaces.py::test_ok"))["verdict"] == "APPROVED"
    future = "tests/new file.py::test_future[param with spaces]"
    assert proposed(project, answer(future, ["tests/new file.py"]))["verdict"] == "APPROVED"
    assert proposed(project, answer("tests/new_dir/", ["tests/new_dir/"]))["verdict"] == "APPROVED"
    assert proposed(project, answer("tests/new.py", ["tests/**"]))["verdict"] == "REJECTED"
    result = proposed(project, answer("tests/test_app.py"))
    document = read_json(Path(result["spec"]))
    (project.root / "tests/test_app.py").unlink()
    with mock.patch.object(runners.pytest, "validate_target", side_effect=AssertionError("history is stable")):
        assert spec.verify(document, project.config()) == []


def test_custom_runner_owns_its_target_semantics(project):
    def custom(config, target):
        raise AssertionError("no execution")
    calls = []
    custom.validate_target = lambda config, target, scope: calls.append((target, scope)) or ([] if target == "manual:proof" else ["requires manual:proof"])
    with mock.patch.object(extensions, "runner", return_value=custom):
        assert proposed(project, answer("manual:proof"))["verdict"] == "APPROVED"
        result = proposed(project, answer("tests/test_app.py"))
    assert result["verdict"] == "REJECTED" and "requires manual:proof" in result["findings"][0]["summary"]
    assert [t for t, scope in calls] == ["manual:proof", "tests/test_app.py"]
    with mock.patch.object(extensions, "runner", return_value=lambda config, target: None):
        assert proposed(project, answer("freeform manual evidence"))["verdict"] == "APPROVED"
    config = project.config()
    config = __import__('dataclasses').replace(config, runner=None)
    with ScriptedEngine(answer("manual review")).patch(), \
            mock.patch.object(extensions, "runner", side_effect=AssertionError("no runner discovery")):
        assert steps.propose(config, "Manual proof.", "claude")["verdict"] == "APPROVED"


@pytest.mark.parametrize("failure", [VitrError("missing runner"), RuntimeError("validator broke"), "invalid-result"])
def test_runner_failures_are_honest_and_keep_original_answer(project, failure):
    def custom(config, target):
        raise AssertionError("no execution")
    def validate(config, target, scope):
        if isinstance(failure, Exception):
            raise failure
        return None
    custom.validate_target = validate
    response = answer("tests/test_app.py")
    with ScriptedEngine(response).patch(), mock.patch.object(extensions, "runner", return_value=custom):
        result = steps.propose(project.config(), "Controlled failure.", "claude")
    assert result["status"] == "ERROR" and result["verdict"] is None and "spec" not in result
    assert read_json(project.root / ".vitr/runs" / result["run"] / "answer.json") == response


def test_node_validator_and_actual_runner_dispatch(project):
    validate = runners.node.validate_target
    project.write("tests/sample.js", "test('sample', () => {})\n")
    assert validate(project.config(), "tests/sample.js", []) == []
    assert validate(project.config(), "tests/future.js", ["tests/future.js"]) == []
    assert validate(project.config(), "tests/sample.js::test", [])
    assert validate(project.config(), "node --test tests/sample.js", [])
    with mock.patch.object(runners, "_run", return_value={"outcome": "passed"}) as invoked:
        target = "tests/test_app.py::test_add[param with spaces]"
        runners.pytest(project.config(), target)
    assert invoked.call_args.args[1][-1] == target


def test_cli_and_mcp_proposal_completion_have_same_contract(project, capsys):
    response = answer("pytest tests/test_app.py")
    proposal = project.root / "proposal.md"
    proposal.write_text("Controlled proposal.\n")
    with ScriptedEngine(response).patch():
        assert cli.main(["-C", str(project.root), "propose", str(proposal), "--engine", "claude"]) == 1
    printed = json.loads(capsys.readouterr().out)
    pending = mcp.call(project.root, "propose", {"proposal": proposal.read_text()})
    result = mcp.call(project.root, "propose", {"run": pending["run"], "answer": response})
    assert (result["status"], result["verdict"], result["findings"]) == (printed["status"], printed["verdict"], printed["findings"])


def test_mcp_hook_failure_records_error_and_incomplete_answer_never_validates(project):
    response = answer("tests/test_app.py")
    pending = mcp.call(project.root, "propose", {"proposal": "Controlled failure"})
    with mock.patch.object(extensions, "runner", side_effect=VitrError("runner missing")):
        result = mcp.call(project.root, "propose", {"run": pending["run"], "answer": response})
    assert result["status"] == "ERROR" and result["verdict"] is None
    directory = project.root / ".vitr/runs" / pending["run"]
    assert read_json(directory / "answer.json") == response
    assert read_json(directory / "run.json")["status"] == "ERROR"
    response.update(status="INCOMPLETE", missing="Need a target")
    with mock.patch.object(extensions, "runner", side_effect=AssertionError("no validation")):
        assert proposed(project, response)["status"] == "INCOMPLETE"
