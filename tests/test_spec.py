"""Local sealed relation validation and authenticated-parent comparisons."""
import copy
import pytest
from test_lineage_reconciliation import project, fork, joined, checked
from vitr import spec
from vitr.canonical import read_json, write_json

@pytest.mark.parametrize("kind", ["empty", "duplicate", "primary", "malformed", "missing-correspondence", "order", "reason", "false-preserved"])
def test_malformed_join_metadata_or_false_correspondence_rejects(project, kind):
    base = project.head()
    _, branches = fork(project)
    path = joined(project, branches)
    document = read_json(path)
    if kind == "empty": document["reconciles"] = []
    if kind == "duplicate": document["reconciles"] *= 2
    if kind == "primary": document["reconciles"] = [document["replaces"]]
    if kind == "malformed": document["reconciles"] = [{}]
    if kind == "missing-correspondence": del document["reconciliation"]
    if kind == "order": document["reconciliation"][0]["obligations"].reverse()
    if kind == "reason": document["reconciliation"][0]["obligations"][0]["reason"] = ""
    if kind == "false-preserved": document["acceptance"][0]["criterion"] = "Changed without assessment"
    write_json(path, spec.sealed(document))
    if kind != "false-preserved":
        assert spec.verify(read_json(path), project.config())
    project.commit("synthetic invalid joined metadata")
    result, ran = checked(project, base)
    assert result["verdict"] == "REJECTED" and not ran
