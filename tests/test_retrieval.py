"""Retrieval tests that run on a core-only install, without chromadb."""

import subprocess
import sys
import tomllib
from pathlib import Path
from unittest import mock

import pytest

from vitr import extensions, steps
from vitr.errors import ConfigError
from vitr.retrievers.chroma import Chroma

from helpers import CONFIG, Project

REPOSITORY = Path(__file__).resolve().parents[1]
INDEXED = CONFIG.replace('topics = "docs/topics.toml"\n', 'topics = "docs/topics.toml"\nindex = { kind = "chroma" }\n')


@pytest.fixture
def indexed():
    """A throwaway project whose corpus has a chroma index configured."""
    project = Project()
    project.write("vitr.toml", INDEXED)
    yield project
    project.close()


def test_core_does_not_import_chromadb():
    code = "import sys, vitr, vitr.retrievers.chroma; print('chromadb' in sys.modules)"
    output = subprocess.run([sys.executable, "-c", code], check=True, capture_output=True, text=True).stdout
    assert output.strip() == "False"


def test_chroma_entry_point_and_extra():
    project = tomllib.loads((REPOSITORY / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project.get("dependencies", []) == []
    assert project["optional-dependencies"]["chroma"] == ["chromadb>=1.0"]
    assert project["entry-points"]["vitr.retrievers"]["chroma"] == "vitr.retrievers.chroma:Chroma"
    assert extensions.load("vitr.retrievers", "chroma") is Chroma


def test_missing_package_fails_plainly(indexed):
    config = indexed.config()
    (config.root / ".vitr/index").mkdir(parents=True)
    with mock.patch.dict(sys.modules, {"chromadb": None}):
        with pytest.raises(ConfigError, match=r"vitr\[chroma\]"):
            Chroma(config).query("storage", 8)
        result = steps.index(config)
    assert result["status"] == "ERROR"
    assert "vitr[chroma]" in result["message"]


def test_index_result_reports_counts(indexed):
    class StandIn:
        def build(self, documents):
            return {"documents": len(documents), "chunks_added": 3, "chunks_removed": 1}

    with mock.patch("vitr.extensions.retriever", lambda config: StandIn()):
        result = steps.index(indexed.config())
    assert {k: result[k] for k in ("step", "class", "status", "verdict")} == {
        "step": "index", "class": "deterministic", "status": "COMPLETE", "verdict": None}
    assert (result["documents"], result["chunks_added"], result["chunks_removed"]) == (2, 3, 1)
    assert all(isinstance(result[k], int) for k in ("documents", "chunks_added", "chunks_removed"))


def test_workflow_tests_core_and_extra():
    workflow = (REPOSITORY / ".github/workflows/tests.yml").read_text(encoding="utf-8")
    assert "python -m pip install -e .\n" in workflow
    assert 'python -m pip install -e ".[chroma]"' in workflow
    assert "python -m pytest --ignore=tests/test_chroma.py" in workflow
    chroma_tests = (REPOSITORY / "tests/test_chroma.py").read_text(encoding="utf-8")
    assert "\nimport chromadb\n" in chroma_tests
    assert "skip" not in chroma_tests
