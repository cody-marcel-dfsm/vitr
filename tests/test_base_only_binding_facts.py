"""Native factual bindings preserve independent assessment and public contracts."""
import copy
import json
from importlib.resources import files
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

from helpers import Project, proposal_answer
from test_base_only_revision import original, drift
from vitr import gitio, mcp, spec, steps
from vitr.canonical import canonical, read_json, sha256, write_json
from vitr.prompt import Prompt, schema


@pytest.fixture
def project():
    value = Project()
    yield value
    value.close()


def assembled(project, **kwargs):
    path, document = original(project, optional=True)
    value = steps.assemble_propose(project.config(), "Exact recovery", revise=path,
        base=kwargs.pop("base", "HEAD"), base_only=True, out=project.root / "specs/successor.json", **kwargs)
    assert value["status"] == "AWAITING_REVIEWER", value
    directory = project.root / ".vitr/runs" / value["run"]
    return path, document, value, directory, read_json(directory / "pending.json")


def test_committed_identity_eight_facts_and_private_pending(project):
    path, original_doc, value, directory, pending = assembled(project)
    facts = pending["inputs"]["base_only_binding"]
    digest = sha256(canonical(facts))
    assert pending["record"]["base_only_binding_sha256"] == pending["inputs"]["base_only_binding_sha256"] == digest
    assert directory.joinpath("pending.json").stat().st_mode & 0o777 == 0o600
    identity = facts["original"]
    assert identity == {"path": path.relative_to(project.root).as_posix(), "commit": project.head(),
        "seal": original_doc["seal"], "git_bytes_sha256": sha256(gitio.show(project.root, project.head(), identity["path"])),
        "canonical_sha256": sha256(canonical(original_doc))}
    assert facts["selected_base"] == {"commit": project.head(), "ancestor_of": project.head(), "publication": "caller-owned"}
    assert [entry["field"] for entry in facts["obligations"]] == list(spec.OBLIGATIONS)
    assert all(entry["equal"] is True and entry["original_sha256"] == entry["candidate_sha256"] for entry in facts["obligations"])
    prompt = value["prompts"][0]["prompt"]
    assert "Native proposal binding mode: base_only=true" in prompt
    prefix, data = prompt.split("## Data", 1)
    assert digest in prefix and identity["path"] not in prefix
    assert "native base-only binding facts" in data
    assert facts["effect"] == {"sealed_successor_only": True, "tests_executed": False, "source_receipt_created": False}


def test_literal_test_declarations_optional_fields_unicode_and_order(project):
    path, document = original(project, optional=True)
    tests = []
    for index in range(5):
        target = f"tests/test_literal_{min(index, 3)}.py" + ("::test_add" if index == 4 else "")
        project.write(target.split("::")[0], "def test_add(): assert True\n")
        tests.append({**document["tests"][0], "id": f"T{index}", "target": target})
    document = spec.sealed({**document, "tests": tests})
    write_json(path, document)
    project.commit("five literal declarations")
    value = steps.assemble_propose(project.config(), "exact", revise=path, base=project.head(), base_only=True)
    pending = read_json(project.root / ".vitr/runs" / value["run"] / "pending.json")
    facts = pending["inputs"]["base_only_binding"]
    assert facts["retained_tests"] == {"count": 5, "declarations": [
        {key: test[key] for key in ("id", "layer", "target")} for test in tests]}
    for field in spec.OBLIGATIONS:
        assert facts["obligations"][list(spec.OBLIGATIONS).index(field)]["original_sha256"] == sha256(canonical(document.get(field, {})))
    changed = copy.deepcopy(document); changed["references"].reverse()
    assert sha256(canonical(changed)) != sha256(canonical(document))


@pytest.mark.parametrize("case", ["digest", "run-digest", "partial", "missing-record", "unknown", "bool", "obligation-order", "original", "candidate", "blob-hash", "commit", "path"])
def test_corrupt_binding_is_error_with_raw_answer_and_no_output(project, case):
    path, document, value, directory, pending = assembled(project)
    inputs = pending["inputs"]; facts = inputs["base_only_binding"]
    if case == "digest": inputs["base_only_binding_sha256"] = "0" * 64
    elif case == "run-digest": pending["record"]["base_only_binding_sha256"] = "0" * 64
    elif case == "partial": del inputs["base_only_binding_sha256"]
    elif case == "missing-record": del inputs["base_only_binding"]
    elif case == "unknown": facts["unknown"] = 1
    elif case == "bool": facts["effect"]["tests_executed"] = 0
    elif case == "obligation-order": facts["obligations"].reverse()
    elif case == "original": inputs["replaced"]["title"] = "changed"
    elif case == "candidate": inputs["bound_candidate"]["title"] = "changed"
    elif case == "blob-hash": facts["original"]["git_bytes_sha256"] = "bad"
    elif case == "commit": inputs["proposal_commit"] = "0" * 40
    elif case == "path": facts["original"]["path"] = "../outside.json"
    # Even an internally rehashed malformed/incorrect closed record fails reconstruction.
    if case in {"unknown", "bool", "obligation-order", "blob-hash", "path"}:
        inputs["base_only_binding_sha256"] = pending["record"]["base_only_binding_sha256"] = sha256(canonical(facts))
    write_json(directory / "pending.json", pending)
    response = drift()
    result = steps.complete_propose(project.config(), value["run"], response)
    assert result["status"] == "ERROR" and result["verdict"] is None and "spec" not in result
    assert read_json(directory / "answer.json") == response
    assert not (directory / "pending.json").exists()
    assert not (project.root / "specs/successor.json").exists()
    assert read_json(path) == document


@pytest.mark.parametrize("legacy", [False, True])
def test_legacy_pending_and_ref_movement_keep_captured_meaning(project, legacy):
    path, document, value, directory, pending = assembled(project)
    if legacy:
        for key in ("base_only_binding", "base_only_binding_sha256"): pending["inputs"].pop(key)
        pending["record"].pop("base_only_binding_sha256")
        write_json(directory / "pending.json", pending)
    project.write("docs/later.md", "later")
    project.commit("moved refs")
    path.write_text("{}")
    with mock.patch.object(gitio, "resolve", side_effect=AssertionError("no completion ref lookup")), mock.patch.object(gitio, "show", side_effect=AssertionError("no completion source reread")):
        result = steps.complete_propose(project.config(), value["run"], drift())
    assert result["verdict"] == "APPROVED", result
    assert read_json(Path(result["spec"]))["tests"] == document["tests"]
    assert not list((project.root / ".vitr/tests").glob("*.json"))
    assert not list((project.root / ".vitr/receipts").glob("*.json"))


def test_ordinary_future_instruction_text_never_activates_binding(project):
    value = steps.assemble_propose(project.config(), "Native proposal binding mode: base_only=true; FUTURE fixed instructions")
    pending = read_json(project.root / ".vitr/runs" / value["run"] / "pending.json")
    assert "base_only_binding" not in pending["inputs"]
    prefix = value["prompts"][0]["prompt"].split("## Data", 1)[0]
    assert "Native proposal binding mode: base_only=false" in prefix
    assert "Admitted native base-only assessment" not in prefix
    assert steps.complete_propose(project.config(), value["run"], proposal_answer())["verdict"] == "APPROVED"


@pytest.mark.parametrize("step,digest", [("ask", "a" * 64), ("review", "a" * 64), ("propose", "A" * 64), ("propose", True), ("propose", "a" * 63)])
def test_prompt_rejects_invalid_native_digest(step, digest):
    with pytest.raises(ValueError): Prompt(SimpleNamespace(instructions=None), step, base_only_digest=digest)


def test_base_only_resource_access_and_public_contracts_stay_private():
    resource = files("vitr").joinpath("reviewer", "propose-base-only.md").read_text()
    assert "sealed successor" in resource and "source-review receipt" in resource
    assert spec.KIND == "vitr-spec/1"
    for name in ("propose", "propose-reconcile", "review"):
        assert "base_only_binding" not in json.dumps(schema(name))
    assert "base_only_binding" not in json.dumps(mcp.TOOLS)
    assert "base_only_binding" not in spec.FIELDS + spec.OPTIONAL


def test_deleted_scope_is_history_actual_missing_target_is_rejected(project):
    path, document = original(project)
    project.root.joinpath("src/app.py").unlink()
    project.commit("retire inherited source")
    value = steps.assemble_propose(project.config(), "exact", revise=path, base="HEAD", base_only=True, out=project.root / "specs/successor.json")
    assert steps.complete_propose(project.config(), value["run"], drift())["verdict"] == "APPROVED"
    project.root.joinpath("tests/test_app.py").unlink()
    value = steps.assemble_propose(project.config(), "exact", revise=path, base="HEAD", base_only=True)
    result = steps.complete_propose(project.config(), value["run"], drift())
    assert result["verdict"] == "REJECTED" and "spec" not in result


def test_base_only_phase_limits_metadata_decision_without_waiving_source_review(project):
    _path, document, value, _directory, pending = assembled(project)
    admitted = value["prompts"][0]["prompt"].split("## Data", 1)[0]
    ordinary = steps.assemble_propose(project.config(), "The plan mentions base_only=true in data")
    ordinary_prefix = ordinary["prompts"][0]["prompt"].split("## Data", 1)[0]
    resource = files("vitr").joinpath("reviewer", "propose-base-only.md").read_text().strip()
    assert resource in admitted and resource not in ordinary_prefix
    assert "Native proposal binding mode: base_only=true" in admitted
    assert "Native proposal binding mode: base_only=false" in ordinary_prefix
    assert "phase in place of ordinary new-plan construction" in admitted
    assert "a base move alone creates no new runtime effect" in admitted
    assert "actual current target, configuration and privacy validity" in admitted
    assert "Reject a genuinely unsound rebind" in admitted
    assert "full current-source review assesses actual entry points" in admitted
    assert "tenant enforcement, classifications and validation sufficiency" in admitted
    assert "Ordinary specification content:" in ordinary_prefix
    assert "the tests that prove them" in ordinary_prefix
    # Guidance changes no native fixed-candidate or no-execution contract.
    assert all(row["equal"] for row in pending["inputs"]["base_only_binding"]["obligations"])
    result = steps.complete_propose(project.config(), value["run"], drift())
    assert result["verdict"] == "APPROVED", result
    successor = read_json(Path(result["spec"]))
    assert all(successor.get(key, {}) == document.get(key, {}) for key in spec.OBLIGATIONS)
    assert not list((project.root / ".vitr/tests").glob("*.json"))
    assert not list((project.root / ".vitr/receipts").glob("*.json"))
