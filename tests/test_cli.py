"""CLI consolidation exercises native authentication, review and sealing."""
import json
from test_lineage_reconciliation import project, fork, answer_for
from helpers import ScriptedEngine
from vitr import cli, steps
from vitr.canonical import read_json

def test_cli_reconcile_seals_all_committed_source_identities(project, capsys):
    _, branches = fork(project)
    proposal = project.root / "proposal.md"
    proposal.write_text("Consolidate both branches retaining obligations.")
    with ScriptedEngine(answer_for(branches)).patch():
        assert cli.main(["-C", str(project.root), "propose", str(proposal), "--engine", "claude",
            "--reconcile", str(branches[0]), "--reconcile", str(branches[1])]) == 0
    result = json.loads(capsys.readouterr().out)
    document = read_json(__import__("pathlib").Path(result["spec"]))
    assert [document["replaces"], *document["reconciles"]] == sorted(read_json(path)["seal"] for path in branches)

def test_cli_one_input_and_revise_conflict_are_native_errors(project, capsys):
    root, branches = fork(project)
    proposal = project.root / "proposal.md"
    proposal.write_text("Admission failure.")
    for extra in [[], ["--revise", str(root)], ["--base-only"]]:
        with ScriptedEngine().patch():
            assert cli.main(["-C", str(project.root), "propose", str(proposal), "--engine", "claude",
                "--reconcile", str(branches[0]), *extra]) == 3
        assert json.loads(capsys.readouterr().out)["status"] == "ERROR"
