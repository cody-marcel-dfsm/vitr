"""Exact candidate binding remains independent of freeform model response content."""
import copy
import json
from pathlib import Path
from unittest import mock

import pytest

from helpers import Project, ScriptedEngine, finding, proposal_answer
from vitr import cli, extensions, mcp, spec, steps
from vitr.canonical import canonical, read_json, write_json
from vitr.errors import InvalidAnswer, VitrError

MUTABLE = {"base", "replaces", "stamp", "findings", "seal"}


@pytest.fixture
def project():
    value = Project()
    yield value
    value.close()


def original(project, *, optional=False, old_findings=(), commit=True):
    if optional:
        project.write("vitr.toml", (project.root / "vitr.toml").read_text() + '\n[spec.required_fields]\ncustody = "Evidence"\n')
    response = proposal_answer(title="Original exact obligations", scope=["src/app.py"],
        references=["zeta", "alpha"], data_types=["ZType", "AType"], findings=list(old_findings))
    response["tests"][0]["purpose"] = "Exact e\u0301 purpose; punctuation stays."
    if optional:
        response["fields"] = [{"name": "custody", "value": "Exact optional e\u0301 value"}]
    with ScriptedEngine(response, model="original-model").patch():
        result = steps.propose(project.config(), "Original approved change.", "claude")
    assert result["verdict"] == "APPROVED", result
    path = Path(result["spec"])
    document = read_json(path)
    if commit:
        project.commit("original approved specification")
    return path, document


def drift():
    response = proposal_answer(title="Unrequested rewrite", change_class="docs", scope=["wrong/path"],
        acceptance=[{"id": "A9", "criterion": "Unrequested different acceptance"}],
        references=["alpha", "zeta"], data_types=["DifferentType"])
    response["tests"] = [{"id": "T9", "layer": "unit", "target": "pytest wrong.py",
                          "covers": ["A9"], "purpose": "Paraphrased purpose"}]
    return response


def bound(project, path, response=None, **overrides):
    options = {"revise": path, "base": project.head(), "base_only": True,
               "out": project.root / "specs/successor.json"}
    options.update(overrides)
    with ScriptedEngine(response or drift(), model="current-model").patch():
        return steps.propose(project.config(), "Review the exact base-only candidate.", "claude", **options)


def assert_preserved(before, after):
    assert set(after) - set(before) <= MUTABLE
    for name, value in before.items():
        if name not in MUTABLE:
            assert canonical(after[name]) == canonical(value), name


def assert_closed(project, result, response):
    directory = project.root / ".vitr/runs" / result["run"]
    assert read_json(directory / "answer.json") == response
    assert not (directory / "pending.json").exists()
    assert read_json(directory / "run.json")["status"] == result["status"]
    return directory


def test_drifting_answer_cannot_change_any_preserved_field_or_optional_keys(project):
    path, before = original(project, optional=True)
    old_bytes = path.read_bytes()
    # Current declarations can be removed without dropping historic optional keys.
    project.write("vitr.toml", (project.root / "vitr.toml").read_text().split('\n[spec.required_fields]')[0])
    result = bound(project, path)
    assert result["verdict"] == "APPROVED", result
    after = read_json(Path(result["spec"]))
    assert_preserved(before, after)
    assert path.read_bytes() == old_bytes
    assert after["replaces"] == before["seal"]
    assert after["base"] == project.head()
    assert after["stamp"]["model"] == "current-model"
    assert result["revision_mode"] == "base-only" and result["preserved_from"] == before["seal"]
    directory = assert_closed(project, result, drift())
    candidate = read_json(directory / "base-only-candidate.json")
    assert candidate["tests"] == before["tests"] and candidate["references"] == before["references"]
    assert spec.verify(after, project.config()) == []


@pytest.mark.parametrize("status", ["reject", "incomplete", "required-change"])
def test_reviewer_findings_are_corrals_and_incomplete_keeps_authority(project, status):
    path, before = original(project)
    response = drift()
    if status == "incomplete":
        response.update(status="INCOMPLETE", missing="Need evidence")
    else:
        response["findings"] = [finding("high" if status == "reject" else "low",
                                        kind="defect" if status == "reject" else "requirement_gap")]
    result = bound(project, path, response)
    # An answer the reviewer marked INCOMPLETE still decides; its unread material is a coverage gap.
    assert result["status"] == "COMPLETE" and result["verdict"] == "APPROVED"
    assert result["coverage_gap"] == ("Need evidence" if status == "incomplete" else None)
    if status != "incomplete":
        # A finding is a corral: the successor is sealed and carries it open.
        after = read_json(Path(result["spec"]))
        assert [(f["summary"], f["state"]) for f in after["findings"]] == [(response["findings"][0]["summary"], "open")]
        assert spec.verify(after, project.config()) == []
    assert_closed(project, result, response)
    assert read_json(path) == before


def test_current_findings_replace_old_findings_without_claiming_old_resolution(project):
    path, before = original(project, old_findings=[finding("medium")])
    response = drift()
    response["findings"] = [finding("low")]
    result = bound(project, path, response)
    assert result["verdict"] == "APPROVED"
    after = read_json(Path(result["spec"]))
    assert [f["summary"] for f in after["findings"]] == ["low problem"]
    assert after["findings"][0]["origin"] == "initial" and after["findings"][0]["state"] == "open"
    assert read_json(path)["findings"] == before["findings"]
    with mock.patch.object(extensions, "checks", return_value=[lambda config, step, answer: ["project problem"]]):
        checked = bound(project, path, response)
    assert checked["verdict"] == "APPROVED"
    assert [f["summary"] for f in checked["findings"]] == ["low problem", "project problem"]
    assert [f["summary"] for f in read_json(Path(checked["spec"]))["findings"]] == ["low problem", "project problem"]


def test_policy_and_extension_checks_use_defensive_effective_candidate(project):
    path, before = original(project)
    project.write("vitr.toml", (project.root / "vitr.toml").read_text() +
                  '\n[policy.implementation]\nallow = ["deterministic", "model"]\ndecides = ["model"]\nchange_classes = ["feature"]\n')
    seen = []
    def check(config, step, response):
        seen.append(copy.deepcopy(response))
        response["tests"][0]["purpose"] = "mutation must not escape"
        response["references"].reverse()
        response["findings"].append(finding("high"))
        return []
    with mock.patch.object(extensions, "checks", return_value=[check]):
        result = bound(project, path)
    assert result["verdict"] == "APPROVED" and result["decides"] is True
    assert seen[0]["change_class"] == before["change_class"] == "feature"
    assert seen[0]["tests"] == before["tests"]
    assert_preserved(before, read_json(Path(result["spec"])))


@pytest.mark.parametrize("case", ["uncommitted", "changed", "seal", "json", "old-base", "missing", "shape", "class"])
def test_original_authenticity_and_validation_fail_before_reviewer(project, case):
    path, before = original(project, commit=case != "uncommitted")
    if case == "changed":
        changed = copy.deepcopy(before); changed["tests"][0]["purpose"] = "Uncommitted different purpose"
        write_json(path, spec.sealed(changed))
    elif case == "seal":
        write_json(path, {**before, "title": "tampered"})
    elif case == "json":
        path.write_text("{")
    elif case == "missing":
        path.unlink()
    elif case == "shape":
        write_json(path, [])
    elif case == "class":
        write_json(path, spec.sealed({**before, "change_class": "undefined"}))
    elif case == "old-base":
        write_json(path, spec.sealed({**before, "base": "f" * 40}))
        project.commit("controlled invalid old-base fixture")
    engine = ScriptedEngine(drift())
    with engine.patch():
        result = steps.propose(project.config(), "Exact base-only.", "claude", revise=path,
                               base=project.head(), base_only=True)
    assert result["status"] == "ERROR" and result["verdict"] is None
    assert engine.requests == [] and "spec" not in result
    directory = project.root / ".vitr/runs" / result["run"]
    assert read_json(directory / "run.json")["status"] == "ERROR"
    assert not (directory / "pending.json").exists() and not (directory / "answer.json").exists()


@pytest.mark.parametrize("options", [{"base_only": True}, {"base_only": True, "base": "HEAD"},
                                      {"base_only": "yes", "base": "HEAD"}])
def test_mode_dependencies_and_boolean_type_are_required(project, options):
    engine = ScriptedEngine(drift())
    with engine.patch():
        result = steps.propose(project.config(), "Invalid mode request.", "claude", **options)
    assert result["status"] == "ERROR" and not engine.requests


def test_missing_base_and_outside_original_are_rejected(project, tmp_path):
    path, before = original(project)
    assert bound(project, path, base=None)["status"] == "ERROR"
    outside = tmp_path / "outside.json"
    write_json(outside, before)
    assert bound(project, outside)["status"] == "ERROR"


@pytest.mark.parametrize("failure", ["required", "target", "runner-error", "project-error", "privacy", "verify"])
def test_completion_failures_use_declared_status_and_preserve_raw_evidence(project, failure):
    path, before = original(project)
    output = project.root / "specs/successor.json"
    pending = steps.assemble_propose(project.config(), "Exact recovery.", revise=path, base=project.head(),
                                     base_only=True, out=output)
    assert pending["status"] == "AWAITING_REVIEWER"
    response = drift()
    if failure == "required":
        project.write("vitr.toml", (project.root / "vitr.toml").read_text() + '\n[spec.required_fields]\nnew_value = "New required value"\n')
    if failure == "target":
        (project.root / "tests/test_app.py").unlink()
    def project_error(config, step, answer):
        raise RuntimeError("project exception")
    patch = ({"runner-error": mock.patch.object(extensions, "runner", side_effect=ImportError("runner unavailable")),
              "project-error": mock.patch.object(extensions, "checks", return_value=[project_error]),
              "privacy": mock.patch.object(spec, "privacy_problems", return_value=["privacy problem"]),
              "verify": mock.patch.object(spec, "verify", return_value=["candidate verification problem"])}.get(failure,
              mock.patch.object(extensions, "names", wraps=extensions.names)))
    with patch:
        result = steps.complete_propose(project.config(), pending["run"], response, model="current-model")
    expected = "ERROR" if failure.endswith("error") else "INCOMPLETE" if failure in ("privacy", "verify") else "COMPLETE"
    assert result["status"] == expected, result
    assert result["verdict"] == ("REJECTED" if expected == "COMPLETE" else None)
    directory = assert_closed(project, result, response)
    assert not output.exists()
    if expected == "INCOMPLETE":
        assert (directory / "unsealed-spec.json").is_file() and result["missing"]


def test_malformed_answers_and_completion_overrides_remain_retryable(project):
    path, _ = original(project)
    pending = mcp.call(project.root, "propose", {"proposal": "Exact recovery.", "revise": str(path),
                                                "base": project.head(), "base_only": True})
    with pytest.raises(InvalidAnswer):
        mcp.call(project.root, "propose", {"run": pending["run"], "answer": {"status": "COMPLETE"}})
    for override in ({"base_only": False}, {"base": project.head()}):
        with pytest.raises(VitrError, match="assembly-only"):
            mcp.call(project.root, "propose", {"run": pending["run"], "answer": drift(), **override})
    directory = project.root / ".vitr/runs" / pending["run"]
    assert (directory / "pending.json").exists()
    result = mcp.call(project.root, "propose", {"run": pending["run"], "answer": drift(), "model": "current-model"})
    assert result["verdict"] == "APPROVED"


def test_mutable_files_and_refs_do_not_change_captured_payload(project):
    path, before = original(project)
    pending = steps.assemble_propose(project.config(), "Exact recovery.", revise=path, base=project.head(), base_only=True)
    project.write("docs/later.md", "later source\n"); project.commit("later HEAD")
    write_json(path, {"changed after assembly": True})
    result = steps.complete_propose(project.config(), pending["run"], drift(), model="current-model")
    assert result["verdict"] == "APPROVED"
    assert_preserved(before, read_json(Path(result["spec"])))


def test_cli_mcp_exact_mode_and_same_path_native_validation(project, capsys):
    path, before = original(project)
    proposal = project.root / "proposal.md"; proposal.write_text("Exact recovery.\n")
    base = project.head()
    with ScriptedEngine(drift(), model="current-model").patch():
        assert cli.main(["-C", str(project.root), "propose", str(proposal), "--engine", "claude",
                         "--revise", str(path), "--base", base, "--base-only"]) == 0
    result = json.loads(capsys.readouterr().out)
    after = read_json(path)
    assert result["revision_mode"] == "base-only" and result["preserved_from"] == before["seal"]
    assert_preserved(before, after)
    project.commit("native same-path exact successor")
    assert steps.verify(project.config(), path)["verdict"] == "APPROVED"
    assert steps.test(project.config(), path)["verdict"] == "APPROVED"
    checked = steps.check(project.config(), before["base"])
    assert checked["verdict"] == "APPROVED", checked
    assert any(e["seal"] == before["seal"] and e.get("historical_commit") for e in checked["specs"])


def test_default_freeform_revision_still_uses_model_content(project):
    path, before = original(project)
    response = proposal_answer(title="Freeform semantic revision", references=["different reference"])
    with ScriptedEngine(response).patch():
        result = steps.propose(project.config(), "A semantic revision.", "claude", revise=path, base=project.head())
    assert result["verdict"] == "APPROVED"
    after = read_json(Path(result["spec"]))
    assert after["title"] == response["title"] and after["references"] == response["references"]
    assert "revision_mode" not in result and after["replaces"] == before["seal"]


@pytest.mark.parametrize("decision", ["approve", "corral", "incomplete"])
def test_real_transports_share_fixed_candidate_decisions_and_raw_evidence(project, capsys, decision):
    path, before = original(project)
    response = drift()
    if decision == "corral":
        response["findings"] = [finding("high")]
    elif decision == "incomplete":
        response.update(status="INCOMPLETE", missing="More evidence required")
    proposal = project.root / "proposal.md"
    proposal.write_text("Independent fixed-candidate decision.\n")
    options = ["--revise", str(path), "--base", project.head(), "--base-only", "--out", "specs/cli-successor.json"]
    with ScriptedEngine(response, model="current-model").patch():
        assert cli.main(["-C", str(project.root), "propose", str(proposal), "--engine", "claude", *options]) == {
            "approve": 0, "corral": 0, "incomplete": 0}[decision]
    printed = json.loads(capsys.readouterr().out)
    pending = mcp.call(project.root, "propose", {"proposal": proposal.read_text(), "revise": str(path),
        "base": project.head(), "base_only": True, "out": "specs/mcp-successor.json"})
    result = mcp.call(project.root, "propose", {"run": pending["run"], "answer": response, "model": "current-model"})
    for key in ("status", "verdict", "missing", "coverage_gap", "findings", "revision_mode", "preserved_from"):
        assert printed.get(key) == result.get(key), key
    assert_closed(project, printed, response)
    assert_closed(project, result, response)
    assert_preserved(before, read_json(Path(printed["spec"])))
    assert_preserved(before, read_json(Path(result["spec"])))
    assert read_json(path) == before
