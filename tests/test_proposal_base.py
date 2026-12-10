"""A proposal comparison ancestor is independent of its captured current source context."""
import json
from pathlib import Path
from unittest import mock

import pytest

from helpers import Project, ScriptedEngine, proposal_answer, review_answer
from vitr import cli, gitio, mcp, spec, steps
from vitr.canonical import read_json
from vitr.errors import VitrError


@pytest.fixture
def project():
    value = Project()
    yield value
    value.close()


def committed_forward(project):
    base = project.head()
    project.write("src/app.py", "def add(a, b):\n    return b + a\n")
    return base, project.commit("unpublished source change")


def propose(project, **kwargs):
    with ScriptedEngine(proposal_answer()).patch() as unused:
        return steps.propose(project.config(), "A controlled source change.", "claude", **kwargs)


def test_default_and_explicit_head_capture_once_and_keep_sealed_shape(project):
    for options in ({}, {"base": "HEAD"}):
        before = project.head()
        with mock.patch.object(gitio, "resolve", wraps=gitio.resolve) as resolve, \
                mock.patch.object(gitio, "ancestor_commits", side_effect=AssertionError("HEAD is equal")):
            result = propose(project, **options)
        assert result["verdict"] == "APPROVED", result
        assert [call.args[1] for call in resolve.call_args_list] == ["HEAD"]
        document = read_json(Path(result["spec"]))
        assert document["base"] == before
        assert "proposal_commit" not in document and "requested_base" not in document
        assert document["kind"] == "vitr-spec/1"
        assert spec.verify(document, project.config()) == []


def test_explicit_ancestor_and_unpublished_ancestor_are_accepted(project):
    published, unpublished = committed_forward(project)
    project.write("docs/later.md", "Current source context\n")
    source = project.commit("later integrated candidate")
    for base in (published, unpublished, source):
        result = propose(project, base=base)
        assert result["verdict"] == "APPROVED", result
        assert read_json(Path(result["spec"]))["base"] == base


def test_assembly_records_actual_source_separately_and_completion_ignores_ref_movement(project):
    base, source = committed_forward(project)
    original = gitio.resolve
    refs = {"origin/main": base}
    def resolve(root, revision):
        return refs[revision] if revision in refs else original(root, revision)
    with mock.patch.object(gitio, "resolve", side_effect=resolve):
        pending = steps.assemble_propose(project.config(), "A controlled change.", base="origin/main")
    assert pending["status"] == "AWAITING_REVIEWER"
    directory = project.root / ".vitr/runs" / pending["run"]
    inputs = read_json(directory / "pending.json")["inputs"]
    assert (inputs["base"], inputs["proposal_commit"], inputs["requested_base"]) == (base, source, "origin/main")
    record = read_json(directory / "run.json")
    assert (record["base"], record["proposal_commit"], record["requested_base"]) == (base, source, "origin/main")
    prompt = pending["prompts"][0]["prompt"]
    assert base in prompt and source in prompt and "proposal_commit" in prompt
    project.write("docs/later.md", "New HEAD and moved publication\n")
    refs["origin/main"] = project.commit("moved after assembly")
    with mock.patch.object(gitio, "resolve", side_effect=AssertionError("captured commits never re-resolve")):
        result = steps.complete_propose(project.config(), pending["run"], proposal_answer(), model="test-model")
    assert result["verdict"] == "APPROVED", result
    assert read_json(Path(result["spec"]))["base"] == base


@pytest.mark.parametrize("base", ["", " ", [], {}, 4, "unknown", "0" * 40])
def test_invalid_bases_fail_durably_before_reviewer_or_pending_approval(project, base):
    engine = ScriptedEngine(proposal_answer())
    with engine.patch():
        result = steps.propose(project.config(), "Controlled invalid base.", "claude", base=base)
    assert result["status"] == "ERROR" and result["verdict"] is None
    assert engine.requests == []
    directory = project.root / ".vitr/runs" / result["run"]
    assert read_json(directory / "run.json")["status"] == "ERROR"
    assert not (directory / "pending.json").exists()
    assert not list((project.root / "specs").glob("*.json"))


def test_known_nonancestor_is_rejected_against_captured_candidate(project):
    base = project.head()
    project.write("src/branch.py", "VALUE = 1\n")
    unrelated = project.commit("other branch commit")
    project.write("src/branch.py", "VALUE = 2\n")
    source = project.commit("current branch source")
    project.repository.parents[source] = [base]
    result = propose(project, base=unrelated)
    assert result["status"] == "ERROR" and "not an ancestor" in result["message"]
    assert unrelated in result["message"] and source in result["message"]


@pytest.mark.parametrize("message", ["ambiguous object name", "not a commit"])
def test_revision_resolution_errors_are_honest_and_skip_corpus_and_reviewer(project, message):
    original = gitio.resolve
    def resolve(root, revision):
        if revision == "selected":
            raise VitrError(message)
        return original(root, revision)
    with mock.patch.object(gitio, "resolve", side_effect=resolve), \
            mock.patch("vitr.corpus.gather", side_effect=AssertionError("no corpus before validation")):
        result = propose(project, base="selected")
    assert result["status"] == "ERROR" and message in result["message"]


def test_real_blob_reference_is_not_a_commit():
    root = Path(__file__).parents[1]
    with pytest.raises(VitrError):
        gitio.resolve(root, "HEAD:src/vitr/steps.py")


def test_mcp_completion_cannot_override_captured_base_and_remains_retryable(project):
    base, source = committed_forward(project)
    pending = mcp.call(project.root, "propose", {"proposal": "Controlled change.", "base": base})
    with pytest.raises(VitrError, match="assembly-only"):
        mcp.call(project.root, "propose", {"run": pending["run"], "answer": proposal_answer(), "base": source})
    directory = project.root / ".vitr/runs" / pending["run"]
    assert read_json(directory / "pending.json")["inputs"]["base"] == base
    assert read_json(directory / "run.json")["status"] == "AWAITING_REVIEWER"
    result = mcp.call(project.root, "propose", {"run": pending["run"], "answer": proposal_answer()})
    assert result["verdict"] == "APPROVED"
    assert read_json(Path(result["spec"]))["base"] == base


def test_cli_mcp_base_and_revision_preserve_obligations_and_linkage(project, capsys):
    base, source = committed_forward(project)
    proposal = project.root / "proposal.md"
    proposal.write_text("A controlled source change.\n")
    with ScriptedEngine(proposal_answer()).patch():
        assert cli.main(["-C", str(project.root), "propose", str(proposal), "--engine", "claude", "--base", base]) == 0
    first = json.loads(capsys.readouterr().out)
    before = read_json(Path(first["spec"]))
    project.commit("original specification")
    # Same path revision is native; neither old document nor seal is edited manually.
    pending = mcp.call(project.root, "propose", {"proposal": proposal.read_text(), "revise": first["spec"], "base": base})
    second = mcp.call(project.root, "propose", {"run": pending["run"], "answer": proposal_answer(), "model": "test-model"})
    after = read_json(Path(second["spec"]))
    assert after["base"] == before["base"] == base
    assert after["replaces"] == before["seal"]
    for field in ("acceptance", "tests", "data_types", "change_class", "scope", "classifications"):
        assert after[field] == before[field]
    assert after["seal"] != before["seal"]
    project.commit("native same-path revision")
    checked = steps.check(project.config(), base)
    assert checked["verdict"] == "APPROVED", checked
    assert any(e.get("historical_commit") and e["seal"] == before["seal"] for e in checked["specs"])


def test_explicit_base_keeps_verify_test_check_and_review_candidate_contracts(project):
    base, source = committed_forward(project)
    result = propose(project, base=base)
    path = Path(result["spec"])
    candidate = project.commit("implementation and specification")
    assert steps.verify(project.config(), path)["verdict"] == "APPROVED"
    tested = steps.test(project.config(), path)
    checked = steps.check(project.config(), source)
    assert tested["verdict"] == checked["verdict"] == "APPROVED", (tested, checked)
    assert tested["commit"] == checked["commit"] == candidate
    assert checked["base"] == source, "check caller's base stays independent of sealed comparison base"
    with ScriptedEngine(review_answer()).patch():
        reviewed = steps.review(project.config(), path, candidate, "", "claude")
    assert reviewed["verdict"] == "APPROVED" and reviewed["commit"] == candidate, reviewed


def test_cli_mcp_invalid_base_parity(project, capsys):
    proposal = project.root / "proposal.md"
    proposal.write_text("Controlled invalid proposal.\n")
    engine = ScriptedEngine(proposal_answer())
    with engine.patch():
        assert cli.main(["-C", str(project.root), "propose", str(proposal), "--engine", "claude", "--base", "unknown"]) == 3
    printed = json.loads(capsys.readouterr().out)
    tool = mcp.call(project.root, "propose", {"proposal": proposal.read_text(), "base": "unknown"})
    assert (printed["status"], printed["verdict"], printed["message"]) == (tool["status"], tool["verdict"], tool["message"])
    assert engine.requests == []
    schema = next(item for item in mcp.TOOLS if item["name"] == "propose")["inputSchema"]
    assert schema["properties"]["base"]["type"] == "string"
