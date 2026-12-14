"""Native approved joins preserve all original branches and run only the consolidated tip."""
import copy
import json
from pathlib import Path
from unittest import mock
import pytest
from helpers import Project, ScriptedEngine, proposal_answer
from vitr import steps, spec, gitio
from vitr.canonical import canonical, read_json

@pytest.fixture
def project():
    value = Project()
    yield value
    value.close()

def original(project, title, parent=None):
    with ScriptedEngine(proposal_answer(title=title)).patch():
        result = steps.propose(project.config(), "Approved neutral obligation.", "claude", revise=parent)
    assert result["verdict"] == "APPROVED", result
    return Path(result["spec"])

def fork(project, count=2):
    root = original(project, "Original")
    project.commit("original approved obligation")
    branches = [original(project, "Branch " + str(i), root) for i in range(count)]
    project.commit("approved independent revisions")
    return root, branches

def answer_for(paths, **overrides):
    answer = proposal_answer(**{"title": "Consolidated", **overrides})
    actual = copy.deepcopy(answer)
    actual["fields"] = {entry["name"]: entry["value"] for entry in answer["fields"]}
    answer["reconciliation"] = []
    for document in sorted((read_json(path) for path in paths), key=lambda item: item["seal"]):
        answer["reconciliation"].append({"seal": document["seal"], "obligations": [
            {"field": field, "disposition": "preserved" if canonical(actual.get(field, {})) == canonical(document.get(field, {})) else "changed",
             "reason": "Retains this exact obligation." if canonical(actual.get(field, {})) == canonical(document.get(field, {})) else "Approved combined content accounts for both source obligations."}
            for field in spec.OBLIGATIONS]})
    return answer

def joined(project, paths, **overrides):
    with ScriptedEngine(answer_for(paths, **overrides)).patch():
        result = steps.propose(project.config(), "Reconcile all branch obligations.", "claude", reconcile=paths)
    assert result["verdict"] == "APPROVED", result
    return Path(result["spec"])

def checked(project, base):
    ran = []
    with mock.patch("vitr.extensions.runner", return_value=lambda config, target: ran.append(target) or {"outcome": "passed"}):
        result = steps.check(project.config(), base, "build")
    return result, ran

def test_native_join_retains_originals_and_executes_only_sink(project):
    base = project.head()
    root, branches = fork(project)
    before = {path: path.read_bytes() for path in [root, *branches]}
    path = joined(project, branches)
    document = read_json(path)
    assert document["replaces"] == min(read_json(p)["seal"] for p in branches)
    assert document["reconciles"] == [max(read_json(p)["seal"] for p in branches)]
    assert not spec.verify(document, project.config())
    project.commit("approved consolidation")
    result, ran = checked(project, base)
    assert result["verdict"] == "APPROVED", result
    assert ran == ["tests/test_app.py"]
    entries = {entry["seal"]: entry for entry in result["specs"]}
    original_entry = entries[read_json(root)["seal"]]
    assert original_entry["replaced_by"] == document["seal"]
    assert original_entry["replacement_successors"] == sorted(read_json(p)["seal"] for p in branches)
    assert entries[document["seal"]]["test"] == "APPROVED"
    assert all(entry["test"] is None for identity, entry in entries.items() if identity != document["seal"])
    assert {path: path.read_bytes() for path in before} == before

def test_transitive_join_and_multiple_ancestors(project):
    base = project.head()
    _, branches = fork(project)
    first = joined(project, branches)
    project.commit("first join")
    left, right = original(project, "Second left", first), original(project, "Second right", first)
    project.commit("second fork")
    final = joined(project, [left, right], title="Second consolidation")
    project.commit("second join")
    result, ran = checked(project, base)
    assert result["verdict"] == "APPROVED", result
    assert ran == ["tests/test_app.py"]
    assert len(result["specs"]) == 7
    assert next(entry for entry in result["specs"] if entry["seal"] == read_json(final)["seal"])["test"] == "APPROVED"

def test_disposition_mismatch_rejects_before_seal(project):
    _, branches = fork(project)
    answer = answer_for(branches)
    answer["reconciliation"][0]["obligations"][0]["disposition"] = "changed"
    with ScriptedEngine(answer).patch():
        result = steps.propose(project.config(), "Explicit invalid correspondence.", "claude", reconcile=branches)
    assert result["verdict"] == "REJECTED" and "spec" not in result
    assert "disposition does not match" in str(result["findings"])

@pytest.mark.parametrize("status", ["INCOMPLETE", "CORRAL"])
def test_reviewer_independence_and_raw_answer_retention(project, status):
    _, branches = fork(project)
    answer = answer_for(branches)
    if status == "INCOMPLETE":
        answer.update(status="INCOMPLETE", missing="Need more evidence")
    else:
        answer["findings"] = [{"id": None, "kind": "defect", "risk": "high", "summary": "Missing obligation",
            "reproduction": "Input conflict", "required_behavior": "Retain obligation", "affected_paths": [],
            "acceptance_checks": ["Both branches retained"]}]
    with ScriptedEngine(answer).patch():
        result = steps.propose(project.config(), "Review independently.", "claude", reconcile=branches)
    if status == "INCOMPLETE":
        # The reviewer's partial reading still decides; what it left unread is the coverage gap.
        assert result["verdict"] == "APPROVED" and result["coverage_gap"] == "Need more evidence", result
        assert Path(result["spec"]).is_file()
    else:
        # The reviewer's own finding is a corral: the reconciliation seals and carries it open.
        assert result["verdict"] == "APPROVED", result
        assert [(f["summary"], f["state"]) for f in read_json(Path(result["spec"]))["findings"]] == [
            ("Missing obligation", "open")]
    assert read_json(project.config().state / "runs" / result["run"] / "answer.json") == answer

def test_unknown_source_extension_fields_survive_explicit_assessment(project):
    import dataclasses
    config = dataclasses.replace(project.config(), required_fields={"legacy": "Original extension"})
    def emitted(title, parent=None):
        response = proposal_answer(title=title, fields=[{"name": "legacy", "value": "kept exact"}])
        with ScriptedEngine(response).patch():
            result = steps.propose(config, "Approved extension.", "claude", revise=parent)
        assert result["verdict"] == "APPROVED", result
        return Path(result["spec"])
    root = emitted("With extension")
    project.commit("original extension")
    branches = [emitted("Extension left", root), emitted("Extension right", root)]
    project.commit("extension branches")
    # Current declarations no longer mention legacy, but originals still own the metadata.
    path = joined(project, branches, fields=[{"name": "legacy", "value": "kept exact"}])
    assert read_json(path)["fields"] == {"legacy": "kept exact"}
    project.commit("retained extension consolidation")
    result, _ = checked(project, project.repository.order[0])
    assert result["verdict"] == "APPROVED", result


def test_unjoined_extra_leaf_rejects_but_unrelated_component_still_runs(project):
    base = project.head()
    root, branches = fork(project)
    path = joined(project, branches)
    # A new independent branch of the old root was not part of that approval.
    original(project, "Unjoined leaf", root)
    independent = original(project, "Unrelated live obligation")
    project.commit("later unjoined branch and separate component")
    result, ran = checked(project, base)
    assert result["verdict"] == "REJECTED" and ran == ["tests/test_app.py"]
    entries = {entry["seal"]: entry for entry in result["specs"]}
    assert entries[read_json(path)["seal"]]["test"] is None
    assert entries[read_json(independent)["seal"]]["test"] == "APPROVED"


def test_general_multiparent_cycle_is_detected_iteratively(project):
    identities = ["a"*64, "b"*64, "c"*64]
    documents = {"specs/a.json": {"seal": identities[0], "replaces": identities[2]},
                 "specs/b.json": {"seal": identities[1], "replaces": identities[0]},
                 "specs/c.json": {"seal": identities[2], "replaces": identities[0], "reconciles": [identities[1]]}}
    # Cryptographic cyclic fixed points are infeasible; isolate the graph primitive as existing cycle tests do.
    with mock.patch.object(spec, "verify", return_value=[]), mock.patch.object(spec, "reconciliation_problems", return_value=[]):
        result = spec.replacement_entries(documents, {}, ["specs/c.json"], project.config())
    assert all("cycle" in str(entry["problems"]) for entry in result)
    assert all("replaced_by" not in entry for entry in result)


def test_invalid_and_unknown_source_ancestry_cannot_be_consolidated(project):
    root, branches = fork(project)
    doc = read_json(branches[0])
    doc["replaces"] = "0"*64
    from vitr.canonical import write_json
    write_json(branches[0], spec.sealed(doc))
    project.commit("synthetic unknown predecessor")
    engine = ScriptedEngine()
    with engine.patch():
        result = steps.propose(project.config(), "No unknown original admission.", "claude", reconcile=branches)
    assert result["status"] == "ERROR" and not engine.requests
    assert "unknown" in result["message"]


def test_schemas_and_governing_join_contract_are_explicit():
    from vitr.prompt import schema
    assert "reconciliation" not in schema("propose")["properties"]
    assert "reconciliation" not in schema("review")["properties"]
    assert "reconciliation" in schema("propose-reconcile")["required"]
    design = (Path(__file__).parents[1] / "Vault/docs/design/review-process.md").read_text()
    assert "Explicit authenticated consolidation" in design and "replacement_successors" in design

def test_reconcile_authenticates_known_old_nonancestor_bases_and_binds_new_ancestor(project):
    published = project.head()
    project.write("docs/old-unpublished.md", "Old proposal context before linear replay")
    old_base = project.commit("old unpublished comparison base")
    _, branches = fork(project)
    captured = project.head()
    # Simulate a legitimate replay: the objects remain known, while current ancestry has moved.
    project.repository.parents[captured] = [published]
    assert old_base not in gitio.ancestor_commits(project.root, captured)
    assert all(gitio.exists(project.root, read_json(path)["base"]) for path in branches)
    assert all(read_json(path)["base"] not in gitio.ancestor_commits(project.root, captured) for path in branches)
    with ScriptedEngine(answer_for(branches)).patch():
        result = steps.propose(project.config(), "Reconcile historical approved sources on a stable base.",
            "claude", reconcile=branches, base=published)
    assert result["verdict"] == "APPROVED", result
    assert read_json(Path(result["spec"]))["base"] == published
