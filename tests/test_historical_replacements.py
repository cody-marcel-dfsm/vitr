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
