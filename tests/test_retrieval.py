"""Retrieval from named indexes. These tests run on a core-only install, without chromadb."""

import json
import subprocess
import sys
import tomllib
from pathlib import Path
from unittest import mock

import pytest

from vitr import corpus, extensions, steps
from vitr.errors import ConfigError, VitrError
from vitr.retrievers.chroma import Chroma

from helpers import CONFIG, FileRetriever, ScriptedEngine, indexed_project, proposal_answer, use_retriever

REPOSITORY = Path(__file__).resolve().parents[1]


@pytest.fixture
def indexed():
    """A throwaway project with two configured indexes, `code` and `knowledge`."""
    project = indexed_project()
    yield project
    project.close()


@pytest.fixture
def built(indexed):
    with use_retriever():
        assert steps.reindex(indexed.config())["status"] == "COMPLETE"
    return indexed


def propose(config, retriever=lambda config, name: FileRetriever(), answer=None):
    engine = ScriptedEngine(answer or proposal_answer())
    with engine.patch(), use_retriever(retriever):
        return steps.propose(config, "Add subtraction to the app.", "claude"), engine


def test_core_does_not_import_chromadb():
    code = "import sys, vitr, vitr.steps, vitr.retrievers.chroma; print('chromadb' in sys.modules)"
    output = subprocess.run([sys.executable, "-c", code], check=True, capture_output=True, text=True).stdout
    assert output.strip() == "False"


def test_chroma_entry_point_and_extra():
    project = tomllib.loads((REPOSITORY / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project.get("dependencies", []) == []
    assert project["optional-dependencies"]["chroma"] == ["chromadb>=1.0"]
    assert project["entry-points"]["vitr.retrievers"]["chroma"] == "vitr.retrievers.chroma:Chroma"
    assert extensions.load("vitr.retrievers", "chroma") is Chroma


def test_missing_package_fails_plainly(indexed, tmp_path):
    indexed.write("vitr.toml", CONFIG + '\n[corpus.indexes.vectors]\nkind = "chroma"\nsources = ["decisions"]\n')
    config = indexed.config()
    with mock.patch.dict(sys.modules, {"chromadb": None}):
        with pytest.raises(ConfigError, match=r"vitr\[chroma\]"):
            Chroma(config, {}).query(tmp_path, "storage", 8)
        result = steps.reindex(config)
    assert result["status"] == "ERROR"
    assert "vitr[chroma]" in result["errors"]["vectors"]


def test_chroma_rejects_settings_it_does_not_take(indexed):
    with pytest.raises(ConfigError, match="no settings; remove depth"):
        Chroma(indexed.config(), {"depth": 2})


def test_every_index_is_queried_in_name_order_with_labels(built):
    result, engine = propose(built.config())
    assert result["status"] == "COMPLETE", result
    prompt = engine.requests[0].prompt
    labels = [line.split(" ", 2)[2].rstrip(">") for line in prompt.splitlines()
              if line.startswith("<<<DATA ") and " retrieved " in line]
    assert labels == ["retrieved code src/app.py", "retrieved code tests/test_app.py",
                      "retrieved knowledge docs/architecture.md", "retrieved knowledge docs/decisions/0001.md"]


def test_retriever_order_and_limit_are_kept(built):
    class Many(FileRetriever):
        def query(self, directory, text, limit):
            assert limit == 8
            return [{"source": f"z{n}", "text": f"item {n}"} for n in reversed(range(limit))]

    with use_retriever(lambda config, name: Many()):
        context = corpus.gather(built.config(), "anything")
    assert [(r["index"], r["source"]) for r in context.retrieved] == (
        [("code", f"z{n}") for n in reversed(range(8))] + [("knowledge", f"z{n}") for n in reversed(range(8))])


def test_retrieved_text_is_privacy_scanned(built):
    private = "The retrieved passage only the index holds, describing an internal arrangement " * 3

    class Private(FileRetriever):
        def query(self, directory, text, limit):
            return [{"source": "secret.md#0", "text": private}]

    result, engine = propose(built.config(), lambda config, name: Private(), proposal_answer(title=private[:150]))
    assert result["status"] == "INCOMPLETE"
    assert "quotes private corpus text verbatim" in result["missing"]
    assert private in engine.requests[0].prompt


def test_query_failure_is_error_without_fallback_or_model(built):
    class Broken(FileRetriever):
        def query(self, directory, text, limit):
            raise RuntimeError("store offline")

    calls = []

    def make(config, name):
        calls.append(name)
        return Broken() if name == "code" else FileRetriever()

    result, engine = propose(built.config(), make)
    assert result["status"] == "ERROR"
    assert "index code" in result["message"] and "store offline" in result["message"]
    assert "run `vitr reindex`" in result["message"]
    assert engine.requests == [] and calls == ["code"]


@pytest.mark.parametrize("found", [None, [{"source": "a"}], [{"source": "a", "text": 1}],
                                   [{"source": "a", "text": "b", "extra": 1}],
                                   [{"source": "a", "text": "b"}] * 9])
def test_invalid_query_results_are_rejected(built, found):
    class Odd(FileRetriever):
        def query(self, directory, text, limit):
            return found

    with use_retriever(lambda config, name: Odd()), pytest.raises(VitrError, match="invalid query result.*vitr reindex"):
        corpus.gather(built.config(), "anything")


def test_missing_build_fails_without_creating_one(indexed):
    result, engine = propose(indexed.config())
    assert result["status"] == "ERROR"
    assert "Index code has no published build" in result["message"] and "vitr reindex" in result["message"]
    assert engine.requests == []
    assert not (indexed.root / ".vitr/index").exists()


def test_corrupt_or_incompatible_builds_fail_plainly(built):
    config = built.config()
    current = built.root / ".vitr/index/knowledge/current.json"
    record = json.loads(current.read_text())

    current.write_text("{not json")
    with use_retriever(), pytest.raises(VitrError, match="Index knowledge has an unreadable current.json"):
        corpus.gather(config, "x")
    current.write_text(json.dumps({**record, "chunks": -1}))
    with use_retriever(), pytest.raises(VitrError, match="Index knowledge has a corrupt current.json.*vitr reindex"):
        corpus.gather(config, "x")
    current.write_text(json.dumps({**record, "id": "20260101T000000Z-00000000"}))
    with use_retriever(), pytest.raises(VitrError, match="live build 20260101T000000Z-00000000 is missing"):
        corpus.gather(config, "x")
    current.write_text(json.dumps({**record, "sources": ["decisions"]}))
    with use_retriever(), pytest.raises(VitrError, match="not the configured ones; run `vitr reindex`"):
        corpus.gather(config, "x")
    assert sorted(p.name for p in (built.root / ".vitr/index/knowledge/builds").iterdir()) == [record["id"]]


def test_no_configured_indexes_keeps_ordinary_gathering():
    from helpers import Project
    project = Project()
    try:
        with mock.patch("vitr.extensions.retriever", side_effect=AssertionError("no retriever")):
            context = corpus.gather(project.config(), "storage")
        assert context.retrieved == [] and "docs/architecture.md" in context.authorities
        assert not (project.root / ".vitr/index").exists()
    finally:
        project.close()


def test_workflow_tests_core_and_extra():
    workflow = (REPOSITORY / ".github/workflows/tests.yml").read_text(encoding="utf-8")
    assert "python -m pip install -e .\n" in workflow
    assert 'python -m pip install -e ".[chroma]"' in workflow
    assert "python -m pytest --ignore=tests/test_chroma.py" in workflow
    chroma_tests = (REPOSITORY / "tests/test_chroma.py").read_text(encoding="utf-8")
    assert "\nimport chromadb\n" in chroma_tests
    assert "skip" not in chroma_tests
