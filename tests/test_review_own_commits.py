"""A review reads its specification's own commits; interleaved commits of other sessions never enter it."""

import json
import re
from pathlib import Path

import pytest

from vitr import gitio, steps

from helpers import Project, ScriptedEngine, finding, proposal_answer, review_answer


@pytest.fixture
def project():
    project = Project()
    yield project
    project.close()


def propose(project, title):
    with ScriptedEngine(proposal_answer(title=title)).patch():
        result = steps.propose(project.config(), f"{title}.", "claude")
    assert result["verdict"] == "APPROVED", result
    return Path(result["spec"]).relative_to(project.root).as_posix()


def review(project, spec, *answers):
    engine = ScriptedEngine(*answers)
    with engine.patch():
        result = steps.review(project.config(), project.root / spec, "HEAD", "", "claude")
    return result, engine.requests[0].prompt


def data(prompt, name):
    found = re.search(r"<<<DATA \S+ " + re.escape(name) + r">>>\n(.*?)\n<<<END", prompt, re.S)
    return found.group(1) if found else None


def candidate(prompt):
    return json.loads(data(prompt, "candidate"))


def interleaved(project):
    """Session A's spec and code, with session B's commit between and after."""
    a = propose(project, "Session A")
    project.commit("session A's specification")
    project.write("src/app.py", "def add(a, b):\n    return b + a\n")
    own = project.commit(f"session A\n\nSpec: {a}\n\nCo-Authored-By: Someone <x@example.com>\n")
    project.write("src/other.py", "def other():\n    return 1\n")
    project.commit("session B\n\nSpec: Vault/specs/session-b.json\n")
    return a, own


def test_interleaved_commits_are_outside_the_review(project):
    a, own = interleaved(project)
    _, prompt = review(project, a, review_answer())
    seen = candidate(prompt)
    assert seen["changed_code_paths"] == ["src/app.py"]
    assert seen["own_commits"] == [own]
    assert "report no defect that only another commit's change introduced" in seen["interleaved_commits"]
    diff = data(prompt, "diff")
    assert "src/app.py" in diff and "src/other.py" not in diff


def test_later_round_reads_own_commits_since_the_previous_round(project):
    a, _ = interleaved(project)
    first, _ = review(project, a, review_answer([finding("high")]))
    assert first["verdict"] == "APPROVED" and [f["id"] for f in first["findings"]] == ["F001"]
    # Only another session commits: an empty owned delta, still assessing the open finding.
    project.write("src/other.py", "def other():\n    return 2\n")
    project.commit("session B again\n\nSpec: Vault/specs/session-b.json\n")
    _, prompt = review(project, a, review_answer([finding("high", id="F001")], presence="yes"))
    seen = candidate(prompt)
    assert (seen["changed_code_paths"], seen["own_commits"]) == ([], [])
    assert "F001" in data(prompt, "open findings")
    assert data(prompt, "diff") == ""
    # Session A's repair is the next round's whole delta.
    project.write("src/app.py", "def add(a, b):\n    return a + b\n")
    repair = project.commit(f"repair\n\nSpec: {a}")
    project.write("src/other.py", "def other():\n    return 3\n")
    project.commit("session B once more\n\nSpec: Vault/specs/session-b.json\n")
    _, prompt = review(project, a, review_answer(resolved=[{"id": "F001", "evidence": "fixed"}]))
    seen = candidate(prompt)
    assert (seen["changed_code_paths"], seen["own_commits"]) == (["src/app.py"], [repair])


def test_a_specification_no_commit_names_is_reviewed_over_the_whole_change(project):
    a = propose(project, "Unnamed")
    project.commit("specification")
    project.write("src/app.py", "def add(a, b):\n    return b + a\n")
    project.write("src/other.py", "def other():\n    return 1\n")
    project.commit("no Spec line")
    _, prompt = review(project, a, review_answer())
    seen = candidate(prompt)
    assert seen["changed_code_paths"] == ["src/app.py", "src/other.py"]
    assert "own_commits" not in seen and "interleaved_commits" not in seen


def test_review_instructions_state_the_boundary():
    text = (Path(__file__).resolve().parents[1] / "src/vitr/reviewer/review.md").read_text(encoding="utf-8")
    assert "`own_commits`" in text and "another commit's change" in text
