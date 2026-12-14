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
    "tools/vitr --help", "complete native range check", "tests/does_not_exist.py", "-k", "", "::test_app", "  ::test_app"])
def test_invalid_targets_reject_before_seal_and_preserve_answer(project, target):
    response = answer(target)
    response["findings"] = [finding("medium")]
    # A blocked draft is sealed in memory only to verify it before its one correction; nothing is written.
    with mock.patch.object(runners, "_run", side_effect=AssertionError("no test execution")), \
            mock.patch("vitr.steps.write_json", wraps=steps.write_json) as written:
        result = proposed(project, response)
    assert not [c for c in written.call_args_list if isinstance(c.args[1], dict) and "seal" in c.args[1]]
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
    # The refused draft is checked again after its in-run correction, which here returned it unchanged.
    assert [t for t, scope in calls] == ["manual:proof", "tests/test_app.py", "tests/test_app.py"]
    assert result["draft_correction"]["corrected"] is True
    assert result["draft_correction"]["remaining"] == result["draft_correction"]["refused"]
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


def test_mcp_hook_failure_records_error_and_an_incomplete_answer_still_decides(project):
    response = answer("tests/test_app.py")
    pending = mcp.call(project.root, "propose", {"proposal": "Controlled failure"})
    with mock.patch.object(extensions, "runner", side_effect=VitrError("runner missing")):
        result = mcp.call(project.root, "propose", {"run": pending["run"], "answer": response})
    assert result["status"] == "ERROR" and result["verdict"] is None
    directory = project.root / ".vitr/runs" / pending["run"]
    assert read_json(directory / "answer.json") == response
    assert read_json(directory / "run.json")["status"] == "ERROR"
    response.update(status="INCOMPLETE", missing="Need a target")
    # Corrals, not blockers: the partial answer is decided like a complete one, its targets validated.
    decided = proposed(project, response)
    assert (decided["status"], decided["verdict"], decided["coverage_gap"]) == ("COMPLETE", "APPROVED", "Need a target")


@pytest.mark.parametrize("runner", [runners.pytest, runners.node])
def test_literal_future_path_contract_does_not_admit_commands_prose_or_globs(project, runner):
    validate = runner.validate_target
    for target in ("tests/*.py", "tests/a?.py", "tools/vitr --help", "a prose sentence.txt"):
        assert validate(project.config(), target, [target]), target
    for target in ("futuretests", "./test with spaces.py", "tests/test with spaces.py"):
        assert validate(project.config(), target, [target]) == [], target
    response = answer("tools/vitr --help", ["tools/vitr --help"])
    assert proposed(project, response)["verdict"] == "REJECTED"


@pytest.mark.parametrize("problem", ["missing", "load", "lookup", "noncallable", "execute", "badreturn"])
def test_all_runner_setup_and_hook_failures_share_durable_transport_results(project, capsys, problem):
    class Custom:
        def __call__(self, config, target):
            raise AssertionError("no execution")
        @property
        def validate_target(self):
            if problem == "lookup":
                raise RuntimeError("lookup failed")
            if problem == "noncallable":
                return 3
            def validate(config, target, scope):
                if problem == "execute":
                    raise RuntimeError("execution failed")
                return None
            return validate
    loading = VitrError("missing installed runner") if problem == "missing" else ImportError("entrypoint import failed")
    def patched():
        return (mock.patch.object(extensions, "runner", side_effect=loading) if problem in ("missing", "load")
                else mock.patch.object(extensions, "runner", return_value=Custom()))
    response = answer("tests/test_app.py")
    proposal = project.root / "proposal.md"
    proposal.write_text("Controlled failure.\n")
    with ScriptedEngine(response).patch(), patched(), \
            mock.patch.object(spec, "sealed", side_effect=AssertionError("no sealing")):
        assert cli.main(["-C", str(project.root), "propose", str(proposal), "--engine", "claude"]) == 3
    printed = json.loads(capsys.readouterr().out)
    pending = mcp.call(project.root, "propose", {"proposal": proposal.read_text()})
    with patched(), mock.patch.object(spec, "sealed", side_effect=AssertionError("no sealing")):
        result = mcp.call(project.root, "propose", {"run": pending["run"], "answer": response})
    for output in (printed, result):
        assert output["status"] == "ERROR" and output["verdict"] is None and "spec" not in output
        directory = project.root / ".vitr/runs" / output["run"]
        assert read_json(directory / "answer.json") == response
        assert read_json(directory / "run.json")["status"] == "ERROR"
        assert not (directory / "pending.json").exists()
    assert printed["message"] == result["message"]


@pytest.mark.parametrize("runner_name", ["pytest", "node"])
@pytest.mark.parametrize("unsafe", ["absolute", "symlink", "directory-symlink"])
def test_unsafe_legacy_targets_never_execute_live_working_tree(project, runner_name, unsafe):
    project.write("vitr.toml", (project.root / "vitr.toml").read_text().replace('runner = "pytest"', f'runner = "{runner_name}"'))
    project.write("tests/sample.js", "require('node:test')('sample', () => {});\n")
    relative = "tests/test_app.py" if runner_name == "pytest" else "tests/sample.js"
    base = project.head()
    result = proposed(project, answer(relative))
    path = Path(result["spec"])
    document = read_json(path)
    if unsafe == "absolute":
        target = str(project.root / relative)
    else:
        link = project.root / "tests/linked-test"
        link.symlink_to(project.root / relative)
        target = "tests/linked-test" if unsafe == "symlink" else "tests/"
    assert proposed(project, answer(target))["verdict"] == "REJECTED"
    # A controlled historical fixture proves execution safety even for a previously
    # sealed target or a symlink introduced after the original target was sealed.
    document["tests"][0]["target"] = target
    from vitr.canonical import write_json
    write_json(path, spec.sealed(document))
    project.commit("legacy target fixture")
    project.write(relative, "raise AssertionError('live working tree must never execute')\n")
    assert spec.verify(read_json(path), project.config()) == []
    with mock.patch.object(runners, "_run", side_effect=AssertionError("unsafe target started execution")):
        tested = steps.test(project.config(), path)
        checked = steps.check(project.config(), base)
    assert tested["verdict"] == checked["verdict"] == "REJECTED", (tested, checked)
    assert tested["tests"][0]["outcome"] == "failed"


@pytest.mark.parametrize("target", ["{tests/sample.js,/etc/hostname}", "tests/missing-*.js",
                                     "tests/[ab].js", "tests/literal?.js"])
def test_node_globs_are_rejected_before_seal_and_historical_execution(project, target):
    project.write("vitr.toml", (project.root / "vitr.toml").read_text().replace('runner = "pytest"', 'runner = "node"'))
    project.write("tests/sample.js", "require('node:test')('sample', () => {});\n")
    # Existing filenames with glob characters must receive the same rejection: Node
    # interprets their spelling as a glob and may add targets beyond that literal file.
    if target.startswith("tests/"):
        project.write(target, "throw new Error('must not execute')\n")
    assert proposed(project, answer(target, [target]))["verdict"] == "REJECTED"
    base = project.head()
    valid = proposed(project, answer("tests/sample.js"))
    path = Path(valid["spec"])
    document = read_json(path)
    document["tests"][0]["target"] = target
    from vitr.canonical import write_json
    write_json(path, spec.sealed(document))
    project.commit("historical glob fixture")
    with mock.patch.object(runners, "_run", side_effect=AssertionError("glob execution must never start")):
        tested = steps.test(project.config(), path)
        checked = steps.check(project.config(), base)
    assert tested["verdict"] == checked["verdict"] == "REJECTED"
    assert "glob metacharacters" in tested["tests"][0]["output"]
