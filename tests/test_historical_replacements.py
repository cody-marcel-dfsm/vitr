"""Same-path native revisions authenticate their predecessors from captured Git ancestry."""
import json
from pathlib import Path
from unittest import mock

import pytest
from helpers import Project, ScriptedEngine, proposal_answer
from vitr import cli, gitio, mcp, spec, steps
from vitr.canonical import read_json, write_json


@pytest.fixture
def project():
    value = Project()
    yield value
    value.close()


def revision(project, parent=None, target="tests/test_app.py"):
    response = proposal_answer(title="Same path", scope=[target], tests=[
        {"id": "T1", "layer": "unit", "target": target, "covers": ["A1"], "purpose": "current behavior"}])
    with ScriptedEngine(response).patch():
        result = steps.propose(project.config(), "Approved behavior revision.", "claude", revise=parent)
    assert result["verdict"] == "APPROVED", result
    return result, read_json(Path(result["spec"]))


def check(project, base, commit="HEAD"):
    ran = []
    with mock.patch("vitr.extensions.runner", return_value=lambda config, target:
                    ran.append(target) or {"outcome": "passed"}):
        result = steps.check(project.config(), base, "build", commit)
    return result, ran


def test_native_same_path_multihop_history_and_exact_result_order(project, capsys):
    base = project.head()
    first, a = revision(project, target="retired.py")
    project.commit("original")
    project.write("docs/later.md", "Repeated original occurrence\n")
    nearest_a = project.commit("same old seal remains")
    second, b = revision(project, Path(first["spec"]))
    nearest_b = project.commit("middle revision")
    final, c = revision(project, Path(second["spec"]))
    fixed = project.commit("final revision")
    assert first["spec"] == second["spec"] == final["spec"]
    relative = Path(final["spec"]).relative_to(project.root).as_posix()
    result, ran = check(project, base)
    assert result["verdict"] == "APPROVED", result
    assert ran == ["tests/test_app.py"]
    expected = [{"path": relative, "seal": c["seal"], "problems": [], "test": "APPROVED"}]
    retired = [{"path": relative, "historical_commit": at, "seal": doc["seal"],
                "problems": [], "test": None, "replaced_by": successor["seal"]}
               for doc, successor, at in ((a, b, nearest_a), (b, c, nearest_b))]
    expected += sorted(retired, key=lambda entry: (entry["historical_commit"], entry["seal"]))
    assert result["specs"] == expected
    records = list((project.root / ".vitr/tests").glob("*.json"))
    assert len(records) == 1 and read_json(records[0])["spec"] == c["seal"]
    with mock.patch("vitr.extensions.runner", return_value=lambda config, target: {"outcome": "passed"}):
        assert cli.main(["-C", str(project.root), "check", "--base", base, "--commit", fixed, "--context", "build"]) == 0
        printed = json.loads(capsys.readouterr().out)
        assert mcp.call(project.root, "check", {"base": base, "commit": fixed, "context": "build"}) == printed == result


def test_history_before_range_base_and_working_tree_impostor_is_ignored(project):
    first, a = revision(project, target="retired.py")
    project.commit("original before range")
    base = project.commit("unchanged old version")
    second, b = revision(project, Path(first["spec"]))
    fixed = project.commit("same path revision")
    # Native propose can overwrite the working file again; a fixed check cannot see it.
    third, _ = revision(project, Path(second["spec"]))
    project.commit("future version beyond captured candidate")
    result, ran = check(project, base, fixed)
    assert result["verdict"] == "APPROVED", result
    assert [entry["seal"] for entry in result["specs"]] == [b["seal"], a["seal"]]
    assert result["specs"][1]["historical_commit"] == base
    assert ran == ["tests/test_app.py"]


@pytest.mark.parametrize("problem", ["tampered", "shape", "different-path", "uncommitted"])
def test_invalid_or_unavailable_history_does_not_suppress_independent_obligations(project, problem):
    base = project.head()
    first, a = revision(project, target="retired.py")
    path = Path(first["spec"])
    if problem == "tampered":
        a["title"] = "Edited after sealing"
        write_json(path, a)
    elif problem == "shape":
        a["change_class"] = []
        a = spec.sealed(a)
        write_json(path, a)
    if problem != "uncommitted":
        if problem == "different-path":
            other = path.with_name("old-different-path.json")
            path.rename(other)
            project.commit("old only at another path")
            write_json(path, a)
        else:
            project.commit("historical version")
    current, b = revision(project, path)
    if problem == "different-path":
        other.unlink()
    # Independent valid component has its own title/path.
    with ScriptedEngine(proposal_answer(title="Independent")).patch():
        independent = steps.propose(project.config(), "Independent obligation.", "claude")
    project.commit("current candidate")
    result, ran = check(project, base)
    assert result["verdict"] == "REJECTED", result
    assert ran == ["tests/test_app.py"]
    independent_path = Path(independent["spec"]).relative_to(project.root).as_posix()
    assert next(e for e in result["specs"] if e["path"] == independent_path)["test"] == "APPROVED"
    dependent = [e for e in result["specs"] if e["path"] != independent_path]
    assert all(e["problems"] and e["test"] is None and "replaced_by" not in e for e in dependent)
    if problem in ("tampered", "shape"):
        assert any("historical_commit" in e for e in dependent)
    else:
        assert "unknown replaces" in str(dependent)


def test_history_lookup_is_lazy_and_committed_duplicates_still_reject(project):
    first, _ = revision(project)
    project.commit("original")
    base = project.head()
    with mock.patch.object(gitio, "ancestor_commits", side_effect=AssertionError("unrelated history must not load")):
        result, ran = check(project, base)
    assert result["verdict"] == "APPROVED" and not ran
    project.write("specs/duplicate.json", Path(first["spec"]).read_text())
    project.commit("duplicate current identity")
    result, ran = check(project, base)
    assert result["verdict"] == "REJECTED" and not ran
    assert "duplicate specification seal" in str(result)


def test_ancestor_order_uses_shortest_distance_then_sha_independent_of_discovery_order():
    candidate, low, high, shared, deep = [x * 40 for x in "5abc1"]
    lines = [f"{candidate} {high} {low}", f"{high} {shared}", f"{low} {deep}",
             f"{shared} {deep}", deep]
    expected = [low, high, deep, shared]
    assert gitio.ancestor_order("\n".join(lines), candidate) == expected
    assert gitio.ancestor_order("\n".join(reversed(lines)), candidate) == expected


def test_real_ancestor_graph_reads_this_one_repository_without_mutation():
    root = Path(__file__).parents[1]
    candidate = gitio.resolve(root, "HEAD")
    graph = gitio.git(root, "rev-list", "--parents", candidate)
    assert gitio.ancestor_commits(root, candidate) == gitio.ancestor_order(graph, candidate)
    assert candidate not in gitio.ancestor_commits(root, candidate)


def test_merge_history_selects_nearest_tied_identity_through_check(project):
    base = project.head()
    first, a = revision(project, target="retired.py")
    path = Path(first["spec"])
    original = project.commit("original")
    left = project.commit("left valid occurrence")
    bad = {**a, "title": "invalid right occurrence retains declared seal"}
    write_json(path, bad)
    right = project.commit("right invalid occurrence")
    write_json(path, a)
    current, b = revision(project, path)
    merged = project.commit("merged successor")
    repository = project.repository
    repository.parents[left] = [original]
    repository.parents[right] = [original]
    repository.parents[merged] = [right, left]
    result, ran = check(project, base)
    selected = min(left, right)
    archived = next(entry for entry in result["specs"] if "historical_commit" in entry)
    assert archived["historical_commit"] == selected
    assert result["verdict"] == ("APPROVED" if selected == left else "REJECTED")
    repository.parents[merged] = [left, right]
    again, _ = check(project, base)
    assert again == result, "parent discovery order never changes evidence or results"


def test_invalid_nearest_occurrence_does_not_fall_back_to_older_valid_seal(project):
    base = project.head()
    first, a = revision(project, target="retired.py")
    path = Path(first["spec"])
    project.commit("older valid")
    write_json(path, {**a, "title": "tampered nearest occurrence"})
    nearest = project.commit("nearest invalid")
    revision(project, path)
    project.commit("current successor")
    result, ran = check(project, base)
    assert result["verdict"] == "REJECTED" and not ran
    archived = next(entry for entry in result["specs"] if "historical_commit" in entry)
    assert archived["historical_commit"] == nearest
    assert "seal does not match" in str(archived["problems"])


def test_recovered_history_connects_unchanged_sibling_fork_and_preserves_independent_tests(project):
    first, a = revision(project, target="retired.py")
    original = Path(first["spec"])
    project.commit("original")
    with ScriptedEngine(proposal_answer(title="Unchanged sibling")).patch():
        sibling = steps.propose(project.config(), "Separate successor.", "claude", revise=original)
    project.commit("original and unchanged sibling")
    base = project.head()
    revision(project, original)
    with ScriptedEngine(proposal_answer(title="Independent live")).patch():
        independent = steps.propose(project.config(), "Independent.", "claude")
    project.commit("same-path successor plus independent obligation")
    result, ran = check(project, base)
    assert result["verdict"] == "REJECTED" and ran == ["tests/test_app.py"]
    sibling_path = Path(sibling["spec"]).relative_to(project.root).as_posix()
    assert "ambiguous replacement fork" in str(next(e for e in result["specs"] if e["path"] == sibling_path))
    assert any("historical_commit" in e for e in result["specs"])


@pytest.mark.parametrize("shallow", [False, True])
def test_unreachable_branch_or_shallow_history_cannot_supply_predecessor(project, shallow):
    base = project.head()
    first, _ = revision(project, target="retired.py")
    project.commit("identity exists on unrelated history")
    revision(project, Path(first["spec"]))
    current = project.commit("captured candidate")
    project.repository.parents[current] = [] if shallow else [base]
    result, ran = check(project, base)
    assert result["verdict"] == "REJECTED" and not ran
    assert "unknown replaces seal" in str(result)


def test_one_ancestry_scan_and_cached_path_reads_for_multihop_chain(project):
    base = project.head()
    first, _ = revision(project, target="retired.py")
    project.commit("original")
    second, _ = revision(project, Path(first["spec"]))
    project.commit("middle")
    revision(project, Path(second["spec"]))
    candidate = project.commit("current")
    with mock.patch.object(gitio, "ancestor_commits", wraps=gitio.ancestor_commits) as ancestry, \
            mock.patch.object(gitio, "tree", wraps=gitio.tree) as trees, \
            mock.patch.object(gitio, "show", wraps=gitio.show) as blobs:
        result, ran = check(project, base)
    assert result["verdict"] == "APPROVED" and ran == ["tests/test_app.py"]
    assert ancestry.call_count == 1
    historical_trees = [call.args[1] for call in trees.call_args_list if call.args[1] != candidate and call.args[1] != base]
    assert historical_trees == []
    historical_blobs = [(call.args[1], call.args[2]) for call in blobs.call_args_list if call.args[1] != candidate]
    assert len(historical_blobs) == len(set(historical_blobs))

def test_history_working_memory_does_not_scale_with_unrelated_tree_inventory(project):
    import tracemalloc
    path = "specs/current.json"
    ancestors = [f"{i:040x}" for i in range(1, 601)]
    reads = []
    # The same unrelated payload is never copied into lookup memory or listed by tree().
    inventory = {f"unrelated/{i}": "f"*40 for i in range(10000)}
    def blob(root, at, name):
        assert name == path
        return "a"*40
    def content(root, identity):
        reads.append(identity)
        return json.dumps({"seal": "b"*64, "payload": "x"*100000}).encode()
    with mock.patch.object(gitio, "ancestor_commits", return_value=ancestors), \
         mock.patch.object(gitio, "historical_blob", side_effect=blob) as paths, \
         mock.patch.object(gitio, "historical_content", side_effect=content), \
         mock.patch.object(gitio, "tree", side_effect=AssertionError("whole tree forbidden")):
        tracemalloc.start()
        resolver = gitio.HistoricalPredecessors(project.root, project.head())
        assert resolver(path, "c"*64) is None
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
    assert len(inventory) == 10000 and paths.call_count == 600 and reads == ["a"*40]
    assert peak < 4 * 1024 * 1024


@pytest.mark.parametrize("failed_read", ["metadata", "blob", "ancestry"])
def test_historical_read_error_is_native_check_error_before_execution(project, failed_read):
    base = project.head()
    first, _ = revision(project, target="retired.py")
    project.commit("old sealed version")
    revision(project, Path(first["spec"]))
    project.commit("current version")
    name = {"metadata": "historical_blob", "blob": "historical_content", "ancestry": "ancestor_commits"}[failed_read]
    from vitr.errors import VitrError
    with mock.patch.object(gitio, name, side_effect=VitrError("bounded historical read failed")):
        result, ran = check(project, base)
    assert result["status"] == "ERROR" and result["verdict"] is None and not ran


def test_historical_nonmatching_versions_retain_only_one_decoded_document(project):
    import tracemalloc
    ancestors = [f"{i:040x}" for i in range(1, 81)]
    count = 0
    def content(root, identity):
        nonlocal count
        count += 1
        return json.dumps({"seal": "b"*64, "payload": "x"*100000}).encode()
    with mock.patch.object(gitio, "ancestor_commits", return_value=ancestors), \
         mock.patch.object(gitio, "historical_blob", side_effect=lambda root, at, path: at), \
         mock.patch.object(gitio, "historical_content", side_effect=content):
        tracemalloc.start()
        assert gitio.HistoricalPredecessors(project.root, project.head())("specs/x.json", "c"*64) is None
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
    assert count == 80 and peak < 4 * 1024 * 1024


def test_retired_predecessor_whose_own_predecessor_left_history_ends_the_chain(project):
    # A code line squashed one commit per release keeps a retired revision whose predecessor's
    # commit is gone; that ends the recorded chain, while a current document still names known seals.
    base = project.head()
    first, a = revision(project, target="retired.py")
    orphan = spec.sealed({**a, "replaces": "f" * 64})
    write_json(Path(first["spec"]), orphan)
    project.commit("retired revision whose predecessor was squashed away")
    final, c = revision(project, Path(first["spec"]))
    project.commit("final revision")
    result, ran = check(project, base)
    assert result["verdict"] == "APPROVED", result
    assert ran == ["tests/test_app.py"]
    retired = [entry for entry in result["specs"] if "historical_commit" in entry]
    assert [entry["seal"] for entry in retired] == [orphan["seal"]] and retired[0]["problems"] == []
    current = next(entry for entry in result["specs"] if "historical_commit" not in entry)
    assert current["seal"] == c["seal"] and current["problems"] == []
