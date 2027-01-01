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


def test_a_seed_the_range_adds_and_removes_again_is_no_change(case):
    path, name, _engine = case.propose(seeds=["seeds/a.json"])
    case.change(name, "seeds/a.json", "src/app.py")
    case.project.write("seeds/c.json", '{"c": 1}\n')
    case.project.commit("Add an intermediate seed\n\nSpec: " + name)
    (case.project.root / "seeds/c.json").unlink()
    case.project.commit("Remove it again\n\nSpec: " + name)
    outcome = steps.test(case.config, path)
    assert outcome["seed_findings"] == [], outcome["seed_findings"]
    reviewed = case.review(path)
    assert reviewed["seed_findings"] == [], reviewed["seed_findings"]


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


def _mcp_review(case, arguments):
    from vitr import mcp
    reply = mcp.handle(case.project.root, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                           "params": {"name": "review", "arguments": arguments}})
    return reply["result"]["structuredContent"]


def _no_disk_read(monkeypatch):
    # The seed check must come from memory, never from reading the run record back.
    def refused(*_args, **_kwargs):
        raise AssertionError("seed evidence was read back from disk")
    monkeypatch.setattr(steps, "recorded_seed_evidence", refused)


def _mismatched(case):
    path, name, _engine = case.propose(seeds=[])
    case.change(name, "seeds/b.json")
    return path, path.relative_to(case.project.root).as_posix()


def _assert_seed_evidence(outcome):
    assert outcome["status"] == "ERROR" and outcome["verdict"] is None, outcome
    assert outcome["seed_update"] is False and outcome["seeds"] == []
    assert [f["affected_paths"] for f in outcome["seed_findings"]] == [["seeds/b.json"]]


def test_an_awaiting_review_assembly_carries_its_seed_check(case):
    path, _rel = _mismatched(case)
    assembled = steps.assemble_review(case.config, path, "HEAD", "", "implementation", engine="caller")
    assert assembled["status"] == "AWAITING_REVIEWER"
    assert [f["affected_paths"] for f in assembled["seed_findings"]] == [["seeds/b.json"]]


def test_mcp_assembly_timing_failure_keeps_the_seed_check(case, monkeypatch):
    _path, rel = _mismatched(case)
    _no_disk_read(monkeypatch)

    def broken(*_args, **_kwargs):
        raise OSError("timing write failed")
    monkeypatch.setattr(steps, "record_caller_timing", broken)
    outcome = _mcp_review(case, {"spec": rel})
    _assert_seed_evidence(outcome)
    assert outcome["message"] == "timing write failed" and isinstance(outcome["run"], str)


def test_mcp_completion_timing_failure_keeps_the_seed_check(case, monkeypatch):
    path, _rel = _mismatched(case)
    assembled = steps.assemble_review(case.config, path, "HEAD", "", "implementation", engine="caller")
    _no_disk_read(monkeypatch)

    def broken(*_args, **_kwargs):
        raise ValueError("timing record is not JSON")
    monkeypatch.setattr(steps, "record_caller_timing", broken)
    outcome = _mcp_review(case, {"run": assembled["run"], "answer": [{"cohort": None, "answer": review_answer()}]})
    _assert_seed_evidence(outcome)
    assert outcome["message"] == "timing record is not JSON"


def test_mcp_completion_run_record_failure_keeps_the_seed_check(case, monkeypatch):
    from vitr import records
    path, _rel = _mismatched(case)
    assembled = steps.assemble_review(case.config, path, "HEAD", "", "implementation", engine="caller")
    _no_disk_read(monkeypatch)

    def broken(self, record):
        raise OSError("run record write failed")
    monkeypatch.setattr(records.Store, "save_run", broken)
    outcome = _mcp_review(case, {"run": assembled["run"], "answer": [{"cohort": None, "answer": review_answer()}]})
    _assert_seed_evidence(outcome)
    assert outcome["message"] == "run record write failed" and outcome["run"] == assembled["run"]


def test_mcp_invalid_answer_keeps_the_seed_check_and_the_run_open(case, monkeypatch):
    path, _rel = _mismatched(case)
    assembled = steps.assemble_review(case.config, path, "HEAD", "", "implementation", engine="caller")
    _no_disk_read(monkeypatch)
    outcome = _mcp_review(case, {"run": assembled["run"], "answer": [{"cohort": "other", "answer": review_answer()}]})
    _assert_seed_evidence(outcome)
    assert (case.config.state / "runs" / assembled["run"] / "pending.json").is_file()


def test_cli_timing_failure_keeps_the_seed_check(case, monkeypatch, capsys):
    import json
    from vitr import cli
    path, _rel = _mismatched(case)

    def broken(self, store, result):
        raise OSError("timing write failed")
    monkeypatch.setattr(steps._Timing, "record", broken)
    engine = ScriptedEngine(review_answer())
    with engine.patch():
        code = cli.main(["-C", str(case.project.root), "review", str(path), "--engine", "claude"])
    outcome = json.loads(capsys.readouterr().out)
    assert code == 3
    _assert_seed_evidence(outcome)
    assert outcome["message"] == "timing write failed" and isinstance(outcome["run"], str)


def test_cli_assembly_run_record_failure_keeps_the_seed_check(case, monkeypatch, capsys):
    import json
    from vitr import cli, records
    path, _rel = _mismatched(case)
    original = records.Store.save_run

    def broken(self, record):
        if record.get("status") == "AWAITING_REVIEWER":
            raise OSError("run record write failed")
        return original(self, record)
    monkeypatch.setattr(records.Store, "save_run", broken)
    code = cli.main(["-C", str(case.project.root), "review", str(path), "--engine", "claude"])
    outcome = json.loads(capsys.readouterr().out)
    assert code == 3
    _assert_seed_evidence(outcome)
    assert outcome["message"] == "run record write failed"


def test_cli_failed_assembly_record_write_keeps_the_seed_check(case, monkeypatch, capsys):
    import json
    from vitr import cli, corpus, records
    path, _rel = _mismatched(case)

    def gather(*_args, **_kwargs):
        raise OSError("corpus unreadable")
    monkeypatch.setattr(corpus, "gather", gather)
    original = records.Store.save_run

    def broken(self, record):
        if record.get("status") == "ERROR":
            raise OSError("run record write failed")
        return original(self, record)
    monkeypatch.setattr(records.Store, "save_run", broken)
    code = cli.main(["-C", str(case.project.root), "review", str(path), "--engine", "claude"])
    outcome = json.loads(capsys.readouterr().out)
    assert code == 3
    _assert_seed_evidence(outcome)
    assert outcome["message"] == "run record write failed"


def test_failures_before_the_range_is_read_claim_no_seed_check(case, monkeypatch):
    _mismatched(case)
    case.project.write("Vault/specs/broken.json", "{}\n")

    def broken(*_args, **_kwargs):
        raise OSError("timing write failed")
    monkeypatch.setattr(steps, "record_caller_timing", broken)
    outcome = _mcp_review(case, {"spec": "Vault/specs/broken.json"})
    assert outcome["status"] == "ERROR" and outcome["message"] == "timing write failed"
    assert "seed_findings" not in outcome and "run" not in outcome


def _candidate_item(engine):
    prompt = engine.requests[0].prompt
    start = prompt.index(" candidate>>>\n") + len(" candidate>>>\n")
    import json
    return json.loads(prompt[start:prompt.index("\n<<<END ", start)])


def test_the_review_prompt_carries_the_seed_paths_and_the_deterministic_seed_check(case):
    path, name, _engine = case.propose(seeds=["seeds/a.json"])
    case.change(name, "seeds/a.json", "src/app.py")
    engine = ScriptedEngine(review_answer())
    with engine.patch():
        steps.review(case.config, path, "HEAD", "", "claude")
    check = _candidate_item(engine)["seed_check"]
    assert check["seed_paths"] == ["seeds/*.json"] and check["seeds"] == ["seeds/a.json"]
    assert check["findings"] == [] and "not a seed" in check["instruction"]


def test_a_changed_library_outside_the_seed_paths_is_no_seed_finding(case):
    # A library the seeds use reaches the database through them; only seed_paths files are seeds.
    case.project.write("seeds/publications/library.bosl", "library\n")
    case.project.commit("library")
    path, name, _engine = case.propose(seeds=["seeds/a.json"])
    case.change(name, "seeds/a.json", "seeds/publications/library.bosl")
    engine = ScriptedEngine(review_answer())
    with engine.patch():
        reviewed = steps.review(case.config, path, "HEAD", "", "claude")
    assert reviewed["seed_findings"] == []
    assert _candidate_item(engine)["seed_check"]["findings"] == []
