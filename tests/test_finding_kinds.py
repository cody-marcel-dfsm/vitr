"""Finding kinds: a `design_conflict` or `requirement_gap` is always high risk and blocks."""

import json
from pathlib import Path
from unittest import mock

import pytest

from vitr import mcp, skills, spec as specs, steps
from vitr.canonical import read_json, write_json
from vitr.errors import InvalidAnswer

from helpers import Project, ScriptedEngine, finding, proposal_answer, review_answer

PROPOSAL = "Add subtraction to the app."


def no_engine():
    def fail(name):
        raise AssertionError("no engine")
    return mock.patch("vitr.extensions.engine", fail)


class Case:
    def __init__(self):
        self.project = Project()
        self.config = self.project.config()

    def propose(self, *answers):
        engine = ScriptedEngine(*answers)
        with engine.patch():
            return steps.propose(self.config, PROPOSAL, "claude"), engine

    def approved_spec(self):
        result, _ = self.propose(proposal_answer())
        self.project.commit("spec")
        return Path(result["spec"])

    def review(self, path, *answers):
        engine = ScriptedEngine(*answers)
        with engine.patch():
            return steps.review(self.config, path, "HEAD", "", "claude"), engine

    def specs_written(self):
        return list(self.config.path(self.config.specs).glob("*.json"))

    def series_rounds(self):
        return [r for p in (self.project.root / ".vitr/series").glob("*.json") for r in read_json(p)["rounds"]]

    def receipts(self):
        return list((self.project.root / ".vitr/receipts").glob("*.json"))


@pytest.fixture
def case():
    made = Case()
    yield made
    made.project.close()


def kinds(findings):
    return [(f["kind"], f["risk"]) for f in findings]


def flat(text):
    return " ".join(text.split())


def test_answer_without_kind_or_with_unknown_kind_is_invalid(case):
    without = {k: v for k, v in finding("low").items() if k != "kind"}
    unknown = {**finding("low"), "kind": "style"}
    for bad in (without, unknown):
        assembled = steps.assemble_propose(case.config, PROPOSAL)
        with pytest.raises(InvalidAnswer):
            steps.complete_propose(case.config, assembled["run"], proposal_answer(findings=[bad]))
        assert case.specs_written() == [], "no specification is written"
        completed = steps.complete_propose(case.config, assembled["run"], proposal_answer())
        assert completed["verdict"] == "APPROVED", "the run stayed open for a corrected answer"
        Path(completed["spec"]).unlink()
    path = case.approved_spec()
    for bad in (without, unknown):
        assembled = steps.assemble_review(case.config, path)
        with pytest.raises(InvalidAnswer):
            steps.complete_review(case.config, assembled["run"],
                                  {None: {"status": "COMPLETE", "answer": review_answer([bad]), "model": None}})
        assert case.receipts() == []
        assert case.series_rounds() == [], "no series round is written"


def test_propose_design_conflict_or_requirement_gap_is_a_high_corral_at_any_risk(case):
    for kind in ("design_conflict", "requirement_gap"):
        for risk in ("medium", "low"):
            result, _ = case.propose(proposal_answer(findings=[finding(risk, kind=kind)]))
            assert (result["status"], result["verdict"]) == ("COMPLETE", "APPROVED")
            assert kinds(result["findings"]) == [(kind, "high")]
            document = read_json(Path(result["spec"]))
            assert [(f["kind"], f["risk"], f["state"]) for f in document["findings"]] == [(kind, "high", "open")]
            assert specs.verify(document, case.config) == []
            Path(result["spec"]).unlink()


def test_propose_medium_defect_approves_and_seals_kind(case):
    result, _ = case.propose(proposal_answer(findings=[finding("medium")]))
    assert result["verdict"] == "APPROVED"
    document = read_json(Path(result["spec"]))
    assert kinds(document["findings"]) == [("defect", "medium")]
    assert specs.verify(document, case.config) == []


def test_propose_prompt_carries_governing_design_instructions(case):
    _, engine = case.propose(proposal_answer())
    prompt = flat(engine.requests[0].prompt)
    for text in ("define the behavior the change touches", "written from its governing design",
                 "cites the documents and passages", "`design_conflict`", "document path and section",
                 "explicitly amends a passage", "`requirement_gap`", "missing or ambiguous",
                 "the document that should state it", "Every other finding is a `defect`",
                 "`design_conflict` and `requirement_gap` findings are always high risk"):
        assert text in prompt


def test_review_design_conflict_is_carried_open_until_resolved(case):
    path = case.approved_spec()
    first, _ = case.review(path, review_answer([finding("low", kind="design_conflict")]))
    assert first["verdict"] == "APPROVED"
    assert read_json(Path(first["receipt"]))["open_findings"] == ["F001"]
    assert [(f["id"], f["kind"], f["risk"]) for f in first["findings"]] == [("F001", "design_conflict", "high")]
    case.project.write("src/app.py", "def add(a, b):\n    return int(a) + int(b)\n")
    case.project.commit("repair one")
    again, _ = case.review(path, review_answer([finding("low", id="F001", kind="design_conflict")]))
    assert again["verdict"] == "APPROVED"
    assert [(f["id"], f["risk"]) for f in again["findings"]] == [("F001", "high")], "a re-reported design conflict stays high"
    assert read_json(Path(again["receipt"]))["open_findings"] == ["F001"]
    case.project.write("src/app.py", "def add(a, b):\n    return int(a) + int(b)  # repaired\n")
    case.project.commit("repair two")
    last, _ = case.review(path, review_answer(resolved=[{"id": "F001", "evidence": "follows the design"}]))
    assert last["verdict"] == "APPROVED"
    assert last["findings"] == []
    assert read_json(Path(last["receipt"]))["open_findings"] == []

    gap_path = case.approved_spec()
    gap, _ = case.review(gap_path, review_answer([finding("medium", kind="requirement_gap")]))
    assert gap["verdict"] == "APPROVED"
    assert kinds(gap["findings"]) == [("requirement_gap", "high")]


def test_review_prompt_carries_design_conflict_instruction(case):
    path = case.approved_spec()
    _, engine = case.review(path, review_answer())
    prompt = flat(engine.requests[0].prompt)
    for text in ("governing design", "`design_conflict`", "document path and section",
                 "Every other finding is a `defect`",
                 "`design_conflict` and `requirement_gap` findings are always high risk"):
        assert text in prompt


def test_project_check_findings_are_high_defects(case):
    check = lambda config, step, data: ["the check failed"]
    with mock.patch("vitr.extensions.checks", lambda: [check]):
        proposed, _ = case.propose(proposal_answer())
    assert kinds(proposed["findings"]) == [("defect", "high")]
    path = case.approved_spec()
    with mock.patch("vitr.extensions.checks", lambda: [check]):
        reviewed, _ = case.review(path, review_answer())
    assert kinds(reviewed["findings"]) == [("defect", "high")]


def test_findings_without_kind_keep_their_stored_risk(case):
    result, _ = case.propose(proposal_answer(findings=[finding("medium")]))
    path = Path(result["spec"])
    document = read_json(path)
    document["findings"] = [{k: v for k, v in f.items() if k != "kind"} for f in document["findings"]]
    document = specs.sealed(document)
    assert specs.verify(document, case.config) == []
    write_json(path, document)
    case.project.commit("spec")
    first, _ = case.review(path, review_answer([finding("medium")]))
    assert first["verdict"] == "APPROVED"
    series_path = next((case.project.root / ".vitr/series").glob("*.json"))

    def store(risk):
        series = read_json(series_path)
        for item in series["findings"].values():
            item.pop("kind", None)
            item["risk"] = risk
        write_json(series_path, series)

    store("low")
    case.project.write("src/app.py", "def add(a, b):\n    return b + a\n")
    case.project.commit("code")
    second, _ = case.review(path, review_answer())
    assert second["verdict"] == "APPROVED"
    assert [f["risk"] for f in second["findings"]] == ["low"], "a stored low finding without kind keeps low"
    store("high")
    case.project.write("src/app.py", "def add(a, b):\n    return a + b\n")
    case.project.commit("code again")
    third, _ = case.review(path, review_answer())
    assert third["verdict"] == "APPROVED"
    assert [f["risk"] for f in third["findings"]] == ["high"], "a stored high finding without kind keeps high"


def test_installed_propose_skill_starts_from_the_governing_design(case):
    skills.install(case.project.root)
    text = (case.project.root / ".claude/skills/vitr-propose/SKILL.md").read_text(encoding="utf-8")
    step_one = text[text.index("\n1. "):text.index("\n2. ")]
    rest = flat(text[text.index("\n2. "):])
    assert "governing design" in step_one
    assert "read each one in full" in step_one
    assert "Write the proposal from that design" in rest
    assert "Cite each governing document and the passages" in rest


def test_mcp_and_command_line_settle_kinds_identically(case):
    conflict = proposal_answer(findings=[finding("medium", kind="design_conflict")])
    cli, _ = case.propose(conflict)
    with no_engine():
        assembled = mcp.call(case.project.root, "propose", {"proposal": PROPOSAL})
        over_mcp = mcp.call(case.project.root, "propose", {"proposal": PROPOSAL, "run": assembled["run"],
                                                           "answer": json.loads(json.dumps(conflict))})
    for result in (cli, over_mcp):
        assert result["verdict"] == "APPROVED"
        assert kinds(result["findings"]) == [("design_conflict", "high")]

    path = case.approved_spec()
    relative = str(path.relative_to(case.project.root))
    answer = review_answer([finding("medium", kind="design_conflict")])
    reviewed, _ = case.review(path, answer)
    case.project.write("src/app.py", "def add(a, b):\n    return b + a\n")
    case.project.commit("code")
    with no_engine():
        assembled = mcp.call(case.project.root, "review", {"spec": relative})
        outcome = mcp.call(case.project.root, "review", {"spec": relative, "run": assembled["run"],
                                                         "answer": [{"cohort": None, "answer": answer}]})
    assert reviewed["verdict"] == outcome["verdict"] == "APPROVED"
    assert kinds(reviewed["findings"]) == [("design_conflict", "high")]
    new = [f for f in outcome["findings"] if f["id"] != "F001"]
    assert kinds(new) == [("design_conflict", "high")]
