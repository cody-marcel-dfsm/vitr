"""`vitr status` reports each configured index's live record and whether its sources changed since."""

import json
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest

from vitr import steps

from helpers import indexed_project, use_retriever

STATUS_FIELDS = {"step", "class", "status", "verdict", "series", "repeats", "quality", "indexes"}


@pytest.fixture
def project():
    project = indexed_project()
    yield project
    project.close()


def reindex(config, *names):
    with use_retriever():
        result = steps.reindex(config, list(names) or None)
    assert result["status"] == "COMPLETE", result
    return result


def test_null_before_first_build_and_fields_preserved(project):
    with mock.patch("vitr.extensions.load", side_effect=AssertionError("status loads no retriever")):
        report = steps.status(project.config())
    assert set(report) == STATUS_FIELDS
    assert (report["step"], report["status"], report["verdict"]) == ("status", "COMPLETE", None)
    assert report["indexes"] == {"code": None, "knowledge": None}
    assert not (project.root / ".vitr/index").exists(), "status builds nothing"


def test_freshness_follows_source_changes(project):
    config = project.config()
    built = reindex(config)
    report = steps.status(config)["indexes"]
    for name in ("code", "knowledge"):
        expected = {k: v for k, v in built["indexes"][name].items() if k != "replaced"}
        assert report[name] == {**expected, "fresh": True}

    project.write("docs/decisions/0002.md", "# 0002\n")
    assert steps.status(config)["indexes"]["knowledge"]["fresh"] is False, "added source"
    assert steps.status(config)["indexes"]["code"]["fresh"] is True
    reindex(config, "knowledge")
    assert steps.status(config)["indexes"]["knowledge"]["fresh"] is True

    project.write("docs/decisions/0002.md", "# 0002\n\nEdited.\n")
    assert steps.status(config)["indexes"]["knowledge"]["fresh"] is False, "edited source"
    reindex(config, "knowledge")
    (project.root / "docs/decisions/0002.md").unlink()
    assert steps.status(config)["indexes"]["knowledge"]["fresh"] is False, "deleted source"
    project.write("src/extra.py", "z = 3\n")
    assert steps.status(config)["indexes"]["code"]["fresh"] is False, "untracked code counts"
    reindex(config)
    assert all(r["fresh"] for r in steps.status(config)["indexes"].values())


def test_changed_index_configuration_is_not_fresh(project):
    reindex(project.config())
    project.write("vitr.toml", (project.root / "vitr.toml").read_text().replace(
        'sources = ["authorities", "decisions"]', 'sources = ["decisions", "authorities"]'))
    assert steps.status(project.config())["indexes"]["knowledge"]["fresh"] is False


def test_corrupt_records_and_source_failures_are_errors(project):
    config = project.config()
    reindex(config)
    current = project.root / ".vitr/index/code/current.json"
    record = json.loads(current.read_text())
    current.write_text(json.dumps({**record, "documents": "two"}))
    report = steps.status(config)
    assert (report["step"], report["status"]) == ("status", "ERROR")
    assert "Index code has a corrupt current.json" in report["message"]
    current.write_text(json.dumps(record))
    (project.root / "docs/architecture.md").unlink()
    report = steps.status(config)
    assert report["status"] == "ERROR" and "architecture.md does not exist" in report["message"]


def test_status_does_not_import_retrievers(project):
    reindex(project.config())
    code = (f"import sys; from pathlib import Path; sys.path.insert(0, {str(Path(__file__).parent)!r}); "
            "import fakegit; from vitr import config, steps; "
            f"root = Path({str(project.root)!r}); fakegit.adopt(root); fakegit.install().start(); "
            "r = steps.status(config.load(root)); "
            "print(r['status'], 'chromadb' in sys.modules, 'vitr.retrievers.chroma' in sys.modules)")
    output = subprocess.run([sys.executable, "-c", code], check=True, capture_output=True, text=True).stdout
    assert output.split() == ["COMPLETE", "False", "False"]
