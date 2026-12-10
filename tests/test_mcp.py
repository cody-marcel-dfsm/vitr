"""MCP uses the same captured candidate and independent correspondence schema."""
import pytest
from pathlib import Path
from test_lineage_reconciliation import project, fork, answer_for
from vitr import mcp
from vitr.canonical import read_json
from vitr.errors import VitrError

def test_mcp_reconciliation_schema_and_completion_overrides(project):
    _, branches = fork(project)
    assembled = mcp.call(project.root, "propose", {"proposal":"Join both approved branches.", "reconcile":[str(p) for p in branches]})
    assert "reconciliation" in assembled["schema"]["required"]
    for overrides in [{"reconcile":[]}, {"base":"HEAD"}, {"base_only":False}]:
        with pytest.raises(VitrError):
            mcp.call(project.root, "propose", {"run":assembled["run"], "answer":answer_for(branches), **overrides})
    result = mcp.call(project.root, "propose", {"run":assembled["run"],"answer":answer_for(branches),"model":"isolated-test"})
    assert result["verdict"] == "APPROVED", result
    document = read_json(Path(result["spec"]))
    assert [document["replaces"],*document["reconciles"]] == sorted(read_json(p)["seal"] for p in branches)
    normal = mcp.call(project.root, "propose", {"proposal":"Default proposal."})
    assert "reconciliation" not in normal["schema"]["properties"]
