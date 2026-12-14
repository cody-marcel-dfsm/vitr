"""Propose corrects its own refused draft inside one run, and every model call records its round trip."""
from pathlib import Path

import pytest

from helpers import Project, ScriptedEngine, proposal_answer, review_answer
from vitr import records, steps
from vitr.canonical import read_json


@pytest.fixture
def project():
    value = Project()
    yield value
    value.close()


def target(path):
    return proposal_answer(tests=[{"id": "T1", "layer": "unit", "target": path, "covers": ["A1"],
                                   "purpose": "proves addition"}])


def run_record(project, result):
    return read_json(records.Store(project.config()).run_dir(result["run"]) / "run.json")


def test_refused_draft_is_corrected_in_the_same_run(project):
    engine = ScriptedEngine(target("tests/does_not_exist.py"), target("tests/test_app.py"))
    with engine.patch():
        result = steps.propose(project.config(), "Add subtraction.", "claude")
    assert result["verdict"] == "APPROVED" and Path(result["spec"]).is_file(), result
    assert len(engine.requests) == 2
    correction = engine.requests[1]
    assert correction.run_dir.name == "draft-correction" and correction.run_dir.parent.name == result["run"]
    assert "## Draft correction" in correction.prompt
    assert "your earlier draft answer" in correction.prompt and "tests/does_not_exist.py" in correction.prompt
    record = run_record(project, result)
    assert record["draft_correction"]["corrected"] is True
    assert record["draft_correction"]["remaining"] == []
    assert any("tests/does_not_exist.py" in item for item in record["draft_correction"]["refused"])
    assert record["verdict"] == "APPROVED" and record["findings"] == []
    run_dir = records.Store(project.config()).run_dir(result["run"])
    assert read_json(run_dir / "draft-answer.json")["tests"][0]["target"] == "tests/does_not_exist.py"
    assert read_json(run_dir / "answer.json")["tests"][0]["target"] == "tests/test_app.py"


def test_uncorrectable_draft_refusal_is_recorded_as_draft_not_proposal(project):
    with ScriptedEngine(target("tests/does_not_exist.py")).patch():
        result = steps.propose(project.config(), "Add subtraction.", "claude")
    assert result["verdict"] == "REJECTED"
    assert [f.get("source") for f in result["findings"]] == ["draft"]
    assert result["draft_correction"]["corrected"] is True and result["draft_correction"]["remaining"]


def test_uncovered_criterion_is_corrected_instead_of_incomplete(project):
    uncovered = proposal_answer(acceptance=[{"id": "A1", "criterion": "add returns the sum"},
                                            {"id": "A2", "criterion": "subtract returns the difference"}])
    covered = proposal_answer(acceptance=uncovered["acceptance"],
                              tests=[{"id": "T1", "layer": "unit", "target": "tests/test_app.py",
                                      "covers": ["A1", "A2"], "purpose": "proves both"}])
    with ScriptedEngine(uncovered, covered).patch():
        result = steps.propose(project.config(), "Add subtraction.", "claude")
    assert result["status"] == "COMPLETE" and result["verdict"] == "APPROVED", result
    assert any("A2" in item for item in result["draft_correction"]["refused"])


def test_proposal_findings_alone_cause_no_correction(project):
    gap = proposal_answer(findings=[{"id": None, "kind": "requirement_gap", "risk": "high",
                                         "summary": "gap", "reproduction": "read it", "required_behavior": "state it",
                                         "affected_paths": [], "acceptance_checks": ["stated"]}])
    engine = ScriptedEngine(gap)
    with engine.patch():
        result = steps.propose(project.config(), "Add subtraction.", "claude")
    assert result["verdict"] == "APPROVED" and len(engine.requests) == 1
    assert "spec" in result, "a proposal finding is a corral the sealed spec carries"
    assert "draft_correction" not in result


def test_mcp_completion_records_uncorrected_draft_refusal(project):
    assembled = steps.assemble_propose(project.config(), "Add subtraction.")
    result = steps.complete_propose(project.config(), assembled["run"], target("tests/does_not_exist.py"), "caller-model")
    assert result["verdict"] == "REJECTED"
    assert result["draft_correction"] == {"refused": result["draft_correction"]["refused"], "corrected": False}


def phases(result):
    return [item["phase"] for item in result["timing"]["phases"]]


def test_each_model_call_records_its_round_trip_by_phase(project):
    with ScriptedEngine({"status": "COMPLETE", "missing": None, "answer": "one table",
                         "references": ["docs/architecture.md"]}).patch():
        asked = steps.ask(project.config(), "Where do records live?", "claude")
    assert phases(asked) == ["assemble", "reviewer", "complete"]
    assert run_record(project, asked)["timing"] == asked["timing"]
    with ScriptedEngine(target("tests/does_not_exist.py"), target("tests/test_app.py")).patch():
        proposed = steps.propose(project.config(), "Add subtraction.", "claude")
    assert phases(proposed) == ["assemble", "reviewer", "evaluate", "draft_correction", "evaluate", "complete"]
    with ScriptedEngine(proposal_answer(title="Plain")).patch():
        plain = steps.propose(project.config(), "Plain.", "claude")
    assert phases(plain) == ["assemble", "reviewer", "evaluate", "complete"]
    timing = run_record(project, proposed)["timing"]
    assert timing["round_trip_seconds"] >= sum(item["seconds"] for item in timing["phases"]) - 0.01
    project.write("src/app.py", "def add(a, b):\n    return a + b\n\ndef sub(a, b):\n    return a - b\n")
    project.commit("subtract")
    with ScriptedEngine(review_answer()).patch():
        reviewed = steps.review(project.config(), Path(proposed["spec"]), request="Review subtraction.", engine="claude")
    assert phases(reviewed) == ["assemble", "reviewer", "complete"]
    assert list(reviewed["timing"]["phases"][1]["cohorts"]) == [""]


def test_status_reports_median_round_trip_and_draft_accounting(project):
    with ScriptedEngine(target("tests/does_not_exist.py"), target("tests/test_app.py")).patch():
        steps.propose(project.config(), "Add subtraction.", "claude")
    with ScriptedEngine(proposal_answer(title="Other")).patch():
        steps.propose(project.config(), "Other.", "claude")
    quality = steps.status(project.config())["quality"]
    assert quality["draft_corrections"] == {"corrected": 1, "remaining": 0, "uncorrected": 0, "failed": 0}
    timing = quality["timing"]["propose"]
    assert timing["runs"] == 2 and timing["median_round_trip_seconds"] >= 0
    assert set(timing["median_phase_seconds"]) == {"assemble", "reviewer", "evaluate", "draft_correction", "complete"}


def test_mcp_model_calls_record_assemble_reviewer_and_complete(project):
    from vitr import mcp
    assembled = mcp.call(project.root, "ask", {"question": "Where do records live?"})
    assert [p["phase"] for p in assembled["timing"]["phases"]] == ["assemble"]
    answered = mcp.call(project.root, "ask", {"run": assembled["run"], "model": "caller-model",
                                              "answer": {"status": "COMPLETE", "missing": None, "answer": "one table",
                                                         "references": ["docs/architecture.md"]}})
    timing = run_record(project, answered)["timing"]
    assert timing["source"] == "caller"
    assert [p["phase"] for p in timing["phases"]] == ["assemble", "reviewer", "complete"]
    assert timing["round_trip_seconds"] == round(sum(p["seconds"] for p in timing["phases"]), 3)


def test_blocked_answer_still_corrects_its_uncovered_criterion_in_one_run(project):
    gap = {"id": None, "kind": "defect", "risk": "high", "summary": "proposal problem", "reproduction": "read it",
           "required_behavior": "fix it", "affected_paths": [], "acceptance_checks": ["fixed"]}
    criteria = [{"id": "A1", "criterion": "add returns the sum"}, {"id": "A2", "criterion": "sub works"}]
    draft = proposal_answer(acceptance=criteria, findings=[gap],
                            tests=[{"id": "T1", "layer": "unit", "target": "tests/does_not_exist.py",
                                    "covers": ["A1"], "purpose": "proves addition"}])
    engine = ScriptedEngine(draft)
    with engine.patch():
        result = steps.propose(project.config(), "Add subtraction.", "claude")
    refused = result["draft_correction"]["refused"]
    assert any("does_not_exist" in item for item in refused) and any("A2" in item for item in refused)
    assert not any("open high-risk finding" in item for item in refused)
    assert result["verdict"] == "REJECTED" and len(engine.requests) == 2


def test_review_prompt_carries_the_bound_test_result(project):
    with ScriptedEngine(target("tests/test_app.py")).patch():
        proposed = steps.propose(project.config(), "Add subtraction.", "claude")
    project.write("src/app.py", "def add(a, b):\n    return a + b\n\ndef sub(a, b):\n    return a - b\n")
    project.commit("subtract")
    untested = ScriptedEngine(review_answer())
    with untested.patch():
        steps.review(project.config(), Path(proposed["spec"]), request="Review.", engine="claude")
    assert "No `vitr test` result is recorded" in untested.requests[0].prompt
    assert steps.test(project.config(), Path(proposed["spec"]))["verdict"] == "APPROVED"
    tested = ScriptedEngine(review_answer())
    with tested.patch():
        steps.review(project.config(), Path(proposed["spec"]), request="Review again.", engine="claude")
    prompt = tested.requests[0].prompt
    assert "native test result" in prompt and '"outcome": "passed"' in prompt and '"target": "tests/test_app.py"' in prompt


def test_every_cohort_prompt_carries_the_bound_test_result():
    from test_cohorts import CohortReviewCase
    from helpers import CohortEngine

    class Case(CohortReviewCase):
        def runTest(self):
            pass
    case = Case()
    case.setUp()
    try:
        case.large()
        engine = CohortEngine({name: review_answer() for name in ("governance", "implementation", "verification")})
        case.review(engine)
        assert set(engine.requests) == {"governance", "implementation", "verification"}
        for request in engine.requests.values():
            assert "native test result" in request.prompt and "No `vitr test` result is recorded" in request.prompt
    finally:
        case.tearDown()


@pytest.mark.parametrize("failure", ["engine", "invalid"])
def test_failed_correction_keeps_the_refusals_on_the_run(project, failure):
    from vitr.errors import EngineError
    second = EngineError("correction engine failed") if failure == "engine" else {"status": "COMPLETE"}
    with ScriptedEngine(target("tests/does_not_exist.py"), second).patch():
        result = steps.propose(project.config(), "Add subtraction.", "claude")
    assert result["status"] in ("ERROR", "INCOMPLETE")
    record = run_record(project, result)
    correction = record["draft_correction"]
    assert correction["corrected"] is False and correction["error"]
    assert any("tests/does_not_exist.py" in item for item in correction["refused"])
    if failure == "invalid":
        assert record["status"] == "AWAITING_REVIEWER"
    assert steps.status(project.config())["quality"]["draft_corrections"]["failed"] == 1
    if failure == "engine":
        assert [p["phase"] for p in result["timing"]["phases"]] == ["assemble", "reviewer", "evaluate", "draft_correction"]
