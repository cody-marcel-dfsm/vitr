"""The seed-update attribute: Vitr determines it on approval, seals it, and test and review check it."""

from pathlib import Path

import pytest

from vitr import spec as specs, steps
from vitr.canonical import read_json
from vitr.config import parse

from helpers import CONFIG, Project, ScriptedEngine, proposal_answer, review_answer

SEEDS = '\n[spec]\nseeds = ["seeds/*.json"]\n'
BASE = {"project": {"name": "x"}, "change_classes": {"docs": {}}, "code": {"include": ["src/**"]}}


class Case:
    def __init__(self, declared=SEEDS):
        self.project = Project()
        self.project.write("vitr.toml", CONFIG.replace('include = ["src/**", "tests/**"]',
                                                      'include = ["src/**", "tests/**", "seeds/**"]') + declared)
        self.project.write("seeds/a.json", '{"a": 1}\n')
        self.project.write("seeds/b.json", '{"b": 1}\n')
        self.project.commit("seeds")
        self.config = self.project.config()

    def propose(self, **answer):
        engine = ScriptedEngine(proposal_answer(scope=["src/app.py", "tests/test_app.py", "seeds/a.json"], **answer))
        with engine.patch():
            result = steps.propose(self.config, "Add subtraction and its seed.", "claude")
        self.project.commit("spec")
        path = Path(result["spec"])
        return path, path.relative_to(self.project.root).as_posix(), engine

    def change(self, spec_name, *paths):
        for path in paths:
            self.project.write(path, (self.project.root / path).read_text() + " ")
        return self.project.commit("Change\n\nSpec: " + spec_name)

    def review(self, path):
        engine = ScriptedEngine(review_answer())
        with engine.patch():
            return steps.review(self.config, path, "HEAD", "", "claude")


@pytest.fixture
def case():
    made = Case()
    yield made
    made.project.close()


def test_seed_paths_parse_from_spec_table():
    assert parse(Path("."), {**BASE, "spec": {"seeds": ["db/seeds/*.json"]}}).seed_paths == ("db/seeds/*.json",)
    assert parse(Path("."), BASE).seed_paths == ()


def test_vitr_seals_the_attribute_it_determines_on_approval(case):
    path, _name, engine = case.propose(seeds=["seeds/a.json", "seeds/a.json"])
    document = read_json(path)
    assert document["seeds"] == ["seeds/a.json"]
    assert specs.verify(document, case.config) == []
    assert '"seed_paths"' in engine.requests[0].prompt and "seeds/*.json" in engine.requests[0].prompt


def test_no_seed_update_seals_an_empty_attribute(case):
    path, _name, _engine = case.propose(seeds=[])
    assert read_json(path)["seeds"] == []
    assert specs.seed_attribute(read_json(path)) == {"seed_update": False, "seeds": []}


def test_project_without_seed_paths_seals_no_attribute():
    made = Case(declared="")
    try:
        path, _name, _engine = made.propose(seeds=[])
        assert "seeds" not in read_json(path)
    finally:
        made.project.close()


def test_verify_refuses_unsorted_or_undeclared_seeds(case):
    path, _name, _engine = case.propose(seeds=["seeds/a.json"])
    document = read_json(path)
    for seeds, problem in ((["seeds/b.json", "seeds/a.json"], "seeds must be sorted and unique"),
                           ("seeds/a.json", "seeds must be a list of strings")):
        changed = specs.sealed({**document, "seeds": seeds})
        assert problem in specs.verify(changed, case.config)


def test_sealing_refuses_a_seed_outside_the_declared_paths(case):
    engine = ScriptedEngine(proposal_answer(seeds=["src/app.py"]))
    with engine.patch():
        result = steps.propose(case.config, "Change the app.", "claude")
    assert result["verdict"] != "APPROVED" and "spec" not in result
    assert "matches no [spec] seeds path" in str(result)


def test_a_sealed_attribute_stays_valid_when_the_declared_paths_change(case):
    path, _name, _engine = case.propose(seeds=["seeds/a.json"])
    case.project.write("vitr.toml", (case.project.root / "vitr.toml").read_text().replace("seeds/*.json", "db/*.json"))
    assert specs.verify(read_json(path), case.project.config()) == []


def test_test_logs_the_attribute_and_approves_a_matching_range(case):
    path, name, _engine = case.propose(seeds=["seeds/a.json"])
    case.change(name, "seeds/a.json", "src/app.py")
    outcome = steps.test(case.config, path)
    assert outcome["verdict"] == "APPROVED", outcome
    assert (outcome["seed_update"], outcome["seeds"], outcome["seed_findings"]) == (True, ["seeds/a.json"], [])


def test_unsealed_changed_seed_and_unchanged_sealed_seed_are_findings(case):
    path, name, _engine = case.propose(seeds=["seeds/a.json"])
    case.change(name, "seeds/b.json")
    outcome = steps.test(case.config, path)
    assert outcome["verdict"] == "REJECTED"
    summaries = [f["summary"] for f in outcome["seed_findings"]]
    assert summaries == ["The range changes seed file seeds/b.json that the specification does not seal",
                         "The specification seals seed file seeds/a.json that the range does not change"]
    assert all(f["risk"] == "high" and "propose --revise" in f["required_behavior"]
               for f in outcome["seed_findings"])
    reviewed = case.review(path)
    assert reviewed["seed_update"] is True and reviewed["seeds"] == ["seeds/a.json"]
    assert {f["summary"] for f in reviewed["findings"]} >= set(summaries)
    assert [f["summary"] for f in reviewed["seed_findings"]] == summaries


def test_an_incomplete_review_still_reports_its_seed_findings(case):
    path, name, _engine = case.propose(seeds=[])
    case.change(name, "seeds/b.json")
    from vitr.errors import EngineTimeout
    engine = ScriptedEngine(EngineTimeout("the reviewer ran out of time"))
    with engine.patch():
        reviewed = steps.review(case.config, path, "HEAD", "", "claude")
    assert reviewed["status"] == "INCOMPLETE"
    assert [f["affected_paths"] for f in reviewed["seed_findings"]] == [["seeds/b.json"]]
    recorded = read_json(case.config.state / "runs" / reviewed["run"] / "run.json")
    assert [f["affected_paths"] for f in recorded["seed_check"]["findings"]] == [["seeds/b.json"]]


def test_review_of_a_matching_range_adds_no_seed_finding(case):
    path, name, _engine = case.propose(seeds=[])
    case.change(name, "src/app.py")
    reviewed = case.review(path)
    assert reviewed["seed_update"] is False and reviewed["findings"] == []


def test_specification_sealed_before_the_attribute_still_verifies(case):
    path, _name, _engine = case.propose(seeds=[])
    legacy = specs.sealed({key: value for key, value in read_json(path).items() if key != "seeds"})
    assert specs.verify(legacy, case.config) == []
    assert specs.seed_attribute(legacy) == {"seed_update": False, "seeds": []}


def test_mcp_completion_failure_returns_the_recorded_seed_evidence(case, monkeypatch):
    from vitr import mcp
    from vitr.errors import VitrError
    path, name, _engine = case.propose(seeds=[])
    case.change(name, "seeds/b.json")
    assembled = steps.assemble_review(case.config, path, "HEAD", "", "implementation", engine="caller")
    assert assembled["status"] == "AWAITING_REVIEWER"

    def broken(*_args, **_kwargs):
        raise VitrError("completion failed")
    monkeypatch.setattr(steps, "complete_review", broken)
    reply = mcp.handle(case.project.root, {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
        "name": "review", "arguments": {"run": assembled["run"],
                                        "answer": [{"cohort": None, "answer": review_answer()}]}}})
    outcome = reply["result"]["structuredContent"]
    assert outcome["status"] == "ERROR" and outcome["message"] == "completion failed"
    assert [f["affected_paths"] for f in outcome["seed_findings"]] == [["seeds/b.json"]]
