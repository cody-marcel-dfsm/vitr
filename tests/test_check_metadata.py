"""Structural range projection uses native authentication and never executes approval work."""
import contextlib
import copy
import dataclasses
import json
from pathlib import Path
from unittest import mock

import pytest
from test_check import project, replacement
from helpers import ScriptedEngine, proposal_answer
from vitr import cli, gitio, mcp, spec, steps
from vitr.canonical import read_json, write_json
from vitr.errors import VitrError

def metadata(project, base, commit="HEAD", config=None):
    return steps.check(config or project.config(), base, "build", commit, metadata_only=True)

def files(root):
    return {path.relative_to(root).as_posix(): path.read_bytes()
            for path in root.rglob("*") if path.is_file()}

@contextlib.contextmanager
def no_execution():
    with contextlib.ExitStack() as stack:
        for name in ("vitr.extensions.runner", "vitr.extensions.engine", "vitr.steps._candidate_copy",
                     "vitr.gitio.export", "vitr.gitio.confine", "vitr.steps._run_targets",
                     "vitr.steps._record_tests", "vitr.steps._target_gaps", "vitr.records.Store"):
            stack.enter_context(mock.patch(name, side_effect=AssertionError("metadata must never execute or write: " + name)))
        yield

def test_metadata_cli_mcp_parity_no_execution_or_state_writes(project, capsys):
    base = project.head()
    path = replacement(project, "Current")
    candidate = project.commit("current source")
    before = files(project.config().state)
    with no_execution():
        direct = metadata(project, base, candidate)
        assert cli.main(["-C", str(project.root), "check", "--base", base, "--commit", candidate,
                         "--context", "build", "--metadata-only"]) == 0
        output = json.loads(capsys.readouterr().out)
        remote = mcp.call(project.root, "check", {"base":base,"commit":candidate,"context":"build","metadata_only":True})
    assert direct == output == remote
    assert direct["verdict"] is None and direct["valid"] is True
    assert direct["mode"] == "metadata-only" and direct["tests_executed"] is False
    assert direct["changed_spec_paths"] == [path]
    entry = direct["specs"][0]
    assert entry["role"] == "active" and entry["spec_base"] == base and entry["base_is_ancestor"] is True
    assert entry["test"] is None and files(project.config().state) == before

def test_retired_nonancestor_base_is_valid_while_active_fact_remains_independent(project):
    published = project.head()
    project.write("docs/old.md", "Old unpublished context")
    oldbase = project.commit("old comparison context")
    original = replacement(project, "Retired")
    project.commit("old original")
    with ScriptedEngine(proposal_answer(title="Current")).patch():
        result = steps.propose(project.config(), "Forward reviewed current obligation.", "claude",
            revise=project.root / original, base=published)
    current = Path(result["spec"]).relative_to(project.root).as_posix()
    candidate = project.commit("current replayed source and preserved original")
    project.repository.parents[candidate] = [published]
    with no_execution():
        result = metadata(project, published, candidate)
    entries = {entry["path"]:entry for entry in result["specs"]}
    assert result["valid"] is True
    assert entries[original]["role"] == "retired" and entries[original]["spec_base"] == oldbase
    assert entries[original]["base_is_ancestor"] is False
    assert entries[current]["role"] == "active" and entries[current]["base_is_ancestor"] is True

def test_active_nonancestor_base_is_a_fact_not_a_new_native_gate(project):
    published = project.head()
    project.write("docs/old.md", "Old context")
    oldbase = project.commit("old source context")
    path = replacement(project, "Current")
    candidate = project.commit("forward replay")
    project.repository.parents[candidate] = [published]
    result = metadata(project, published, candidate)
    assert result["valid"] is True and result["verdict"] is None
    assert result["specs"][0]["role"] == "active"
    assert result["specs"][0]["spec_base"] == oldbase and result["specs"][0]["base_is_ancestor"] is False

def test_no_runner_and_no_confinement_are_irrelevant(project):
    base = project.head()
    replacement(project, "Current")
    project.commit("source")
    config = dataclasses.replace(project.config(), runner=None)
    with no_execution():
        assert metadata(project, base, config=config)["valid"] is True

def test_range_and_candidate_are_captured_once_despite_new_commit(project):
    base = project.head()
    path = replacement(project, "Captured")
    captured = project.commit("captured metadata candidate")
    tree = gitio.tree
    changed = False
    def interleave(root, at):
        nonlocal changed
        if not changed:
            changed = True
            project.write("src/app.py", "future candidate must not enter metadata")
            project.write(path, "{}")
            project.commit("later future source and forged spec")
        return tree(root, at)
    with no_execution(), mock.patch.object(gitio, "resolve", wraps=gitio.resolve) as resolve, \
         mock.patch.object(gitio, "tree", side_effect=interleave):
        result = metadata(project, base)
    assert resolve.call_count == 2
    assert result["base"] == base and result["commit"] == captured and result["valid"] is True
    assert result["code_paths"] == [] and result["specs"][0]["seal"] != None

@pytest.mark.parametrize("kind", ["malformed","forged","unknown","fork","duplicate"])
def test_invalid_components_have_no_trusted_roles_and_independent_component_survives(project, kind):
    base = project.head()
    root = replacement(project, "Original")
    parent = project.root / root
    if kind == "malformed":
        parent.write_text("{bad")
    elif kind == "forged":
        document = read_json(parent); document["title"] = "forged"; write_json(parent, document)
    elif kind == "unknown":
        document = read_json(parent); document["replaces"] = "0"*64; write_json(parent, spec.sealed(document))
    elif kind == "fork":
        replacement(project, "Left", root); replacement(project, "Right", root)
    elif kind == "duplicate":
        project.write("specs/duplicate.json", parent.read_text())
    independent = replacement(project, "Independent")
    project.commit("invalid participating source and valid independent source")
    with no_execution():
        result = metadata(project, base)
    assert result["status"] == "COMPLETE" and result["valid"] is False
    assert result["verdict"] is None and steps.exit_code(result) == 1
    assert any(entry["path"] == independent and entry["role"] == "active" for entry in result["specs"])
    assert all(entry["role"] == "invalid" and entry["base_is_ancestor"] is None
               for entry in result["specs"] if entry["path"] != independent)
    assert all(entry["test"] is None for entry in result["specs"])

def test_exact_forward_original_admission_is_visible_without_history_fabrication(project):
    base = project.head()
    root = replacement(project, "Original")
    original = (project.root / root).read_bytes()
    successor = replacement(project, "Current", root)
    (project.root / root).unlink()
    project.commit("successor was committed without original")
    assert metadata(project, base)["valid"] is False
    project.write("specs/recovered-original.json", original.decode())
    project.commit("honest forward admission of authentic original")
    result = metadata(project, base)
    assert result["valid"] is True
    retired = next(entry for entry in result["specs"] if entry["path"] == "specs/recovered-original.json")
    assert retired["role"] == "retired" and "historical_commit" not in retired
    assert retired["replaced_by"] == read_json(project.root / successor)["seal"]

def test_same_path_history_and_join_roles_share_the_native_resolver(project):
    from test_historical_replacements import revision
    base = project.head()
    first, old = revision(project, target="retired.py")
    old_at = project.commit("old samepath original")
    revision(project, Path(first["spec"]))
    project.commit("samepath successor")
    result = metadata(project, base)
    assert result["valid"] is True
    historical = next(entry for entry in result["specs"] if "historical_commit" in entry)
    assert historical["historical_commit"] == old_at and historical["role"] == "retired"
    assert historical["seal"] == old["seal"]

def test_explicit_join_and_unjoined_extra_branch_metadata(project):
    from test_lineage_reconciliation import fork, joined, original
    base = project.head()
    root, branches = fork(project)
    current = joined(project, branches)
    project.commit("approved joined obligations")
    result = metadata(project, base)
    assert result["valid"] is True
    assert len([entry for entry in result["specs"] if entry["role"] == "active"]) == 1
    retired_root = next(entry for entry in result["specs"] if entry["seal"] == read_json(root)["seal"])
    assert retired_root["replacement_successors"] and retired_root["role"] == "retired"
    original(project, "Extra unjoined branch", root)
    project.commit("later extra branch")
    assert metadata(project, base)["valid"] is False

@pytest.mark.parametrize("bad", [None,0,1,"true",[],{}])
def test_metadata_only_requires_a_real_boolean_and_safe_error(project, bad):
    with no_execution():
        result = steps.check(project.config(), project.head(), metadata_only=bad)
    assert result["status"] == "ERROR" and result["valid"] is None and result["verdict"] is None
    assert result["mode"] == "metadata-only" and result["tests_executed"] is False
    assert result["base"] is None and result["commit"] is None and result["specs"] == []
    assert result["message"] == "Metadata range query failed"

@pytest.mark.parametrize("stage", ["base","commit","history"])
def test_query_failures_have_safe_bound_identity_and_no_partial_roles(project, stage):
    base = project.head()
    replacement(project, "Current")
    candidate = project.commit("query candidate")
    if stage == "history":
        patch = mock.patch.object(gitio, "ancestor_commits", side_effect=VitrError("private-token raw Git failure"))
        args = (base,candidate)
    else:
        real = gitio.resolve
        def resolve(root, value):
            if value == "broken":
                raise VitrError("private-token raw Git failure")
            return real(root,value)
        patch = mock.patch.object(gitio,"resolve",side_effect=resolve)
        args = ("broken",candidate) if stage == "base" else (base,"broken")
    with no_execution(), patch:
        result = metadata(project,*args)
    assert result["status"] == "ERROR" and steps.exit_code(result) == 3
    assert result["valid"] is None and result["specs"] == [] and "private-token" not in json.dumps(result)
    assert result["base"] == (None if stage == "base" else base)
    assert result["commit"] == (candidate if stage == "history" else None)

def test_policy_denial_is_explicit_and_safe(project):
    from vitr.errors import PolicyError
    with mock.patch.object(steps, "require", side_effect=PolicyError("private policy text")):
        result = metadata(project, project.head())
    assert result["status"] == "POLICY" and steps.exit_code(result) == 4
    assert result["valid"] is None and result["message"] == "Metadata query is disallowed by policy"

def test_code_without_changed_spec_remains_structurally_invalid(project):
    base = project.head()
    project.write("src/app.py","changed source")
    project.commit("code without spec")
    result = metadata(project, base)
    assert result["valid"] is False and result["changed_spec_paths"] == [] and result["problems"]

def test_cycle_cannot_be_projected_as_retired(project):
    base = project.head()
    replacement(project, "A"); replacement(project, "B")
    project.commit("cycle fixture candidate")
    docs = {"specs/a.json":{"seal":"a"*64,"replaces":"b"*64},
            "specs/b.json":{"seal":"b"*64,"replaces":"a"*64}}
    real = spec.replacement_entries
    def cycle(documents, unreadable, changed, config, history, **kwargs):
        documents.clear(); documents.update(copy.deepcopy(docs))
        with mock.patch.object(spec,"verify",return_value=[]):
            return real(documents,{},list(documents),config)
    with mock.patch.object(spec,"replacement_entries",side_effect=cycle), no_execution():
        result = metadata(project,base)
    assert result["valid"] is False
    assert all(entry["role"] == "invalid" and entry["base_is_ancestor"] is None for entry in result["specs"])
