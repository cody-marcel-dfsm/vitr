"""Captured committed-source admission and revisions of consolidated specifications."""
import copy
from pathlib import Path
from unittest import mock
import pytest
from test_lineage_reconciliation import project, fork, original, joined, answer_for, checked
from helpers import ScriptedEngine, proposal_answer
from vitr import steps
from vitr.canonical import read_json

@pytest.mark.parametrize("case", ["one", "duplicate", "modified", "outside", "uncommitted", "unrelated", "non-tip", "partial", "out", "revise", "base-only"])
def test_invalid_reconciliation_sources_never_launch_reviewer(project, case):
    root, branches = fork(project, 3 if case == "partial" else 2)
    paths, kwargs = list(branches), {}
    if case == "one": paths = paths[:1]
    if case == "duplicate": paths = [paths[0], paths[0]]
    if case == "modified": paths[0].write_text(paths[0].read_text().replace("Branch", "Edited"))
    if case == "outside": paths[0] = project.root / "outside.json"; paths[0].write_bytes(branches[0].read_bytes())
    if case == "uncommitted": paths[0] = original(project, "Uncommitted")
    if case == "unrelated": paths[0] = original(project, "Unrelated"); project.commit("unrelated")
    if case == "non-tip": paths[0] = root
    if case == "partial": paths = paths[:2]
    if case == "out": kwargs["out"] = root
    if case == "revise": kwargs["revise"] = root
    if case == "base-only": kwargs.update(base_only=True, revise=root, base=project.head())
    engine = ScriptedEngine()
    with engine.patch():
        result = steps.propose(project.config(), "Invalid source admission.", "claude", reconcile=paths, **kwargs)
    assert result["status"] == "ERROR" and result["verdict"] is None and not engine.requests
    assert "spec" not in result

def test_ref_and_source_movement_cannot_redefine_captured_sources(project):
    _, branches = fork(project)
    answer = answer_for(branches)
    captured = project.head()
    assembled = steps.assemble_propose(project.config(), "Captured source join.", reconcile=branches)
    assert assembled["status"] == "AWAITING_REVIEWER"
    branches[0].write_text("{}")
    project.commit("later unrelated captured source movement")
    result = steps.complete_propose(project.config(), assembled["run"], answer, "independent-test-reviewer")
    assert result["verdict"] == "APPROVED", result
    document = read_json(Path(result["spec"]))
    assert document["base"] == captured
    assert [document["replaces"], *document["reconciles"]] == [row["seal"] for row in answer["reconciliation"]]

@pytest.mark.parametrize("base_only", [False, True])
def test_revisions_inherit_join_transitively_without_copying_parent_relation(project, base_only):
    base = project.head()
    _, branches = fork(project)
    path = joined(project, branches)
    document = read_json(path)
    project.commit("approved join")
    with ScriptedEngine(proposal_answer(title="Forward revision")).patch():
        result = steps.propose(project.config(), "Forward revision.", "claude", revise=path,
            base=project.head() if base_only else None, base_only=base_only,
            out=project.root / "specs/forward.json")
    assert result["verdict"] == "APPROVED", result
    successor = read_json(Path(result["spec"]))
    assert successor["replaces"] == document["seal"]
    assert "reconciles" not in successor and "reconciliation" not in successor
    if base_only:
        assert {k:v for k,v in document.items() if k not in ("base","replaces","reconciles","reconciliation","stamp","findings","seal")} == {
            k:v for k,v in successor.items() if k not in ("base","replaces","stamp","findings","seal")}
    project.commit("forward inherits join")
    result, ran = checked(project, base)
    assert result["verdict"] == "APPROVED" and ran == ["tests/test_app.py"]

def test_default_output_cannot_overwrite_source(project):
    _, branches = fork(project)
    answer = answer_for(branches)
    answer["title"] = read_json(branches[0])["title"]
    before = branches[0].read_bytes()
    with ScriptedEngine(answer).patch():
        result = steps.propose(project.config(), "Source collision.", "claude", reconcile=branches)
    assert result["status"] == "ERROR" and branches[0].read_bytes() == before
