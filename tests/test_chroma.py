"""The chroma retriever against a real Chroma index, with a deterministic embedding function."""

import math
from pathlib import Path
from unittest import mock

import chromadb
import pytest
from chromadb import EmbeddingFunction

from vitr import steps
from vitr.canonical import sha256
from vitr.config import parse
from vitr.errors import ConfigError, VitrError
from vitr.retrievers import chroma
from vitr.retrievers.chroma import CHUNK_CHARACTERS, OVERLAP_CHARACTERS, Chroma

from helpers import ScriptedEngine, proposal_answer
from test_retrieval import indexed  # noqa: F401  (fixture)


class Letters(EmbeddingFunction):
    """Normalized letter counts, so nearness is predictable; records every text it embeds."""

    def __init__(self, fail: bool = False):
        self.embedded: list[str] = []
        self.fail = fail

    def __call__(self, input):
        if self.fail:
            raise RuntimeError("embedding service unavailable")
        self.embedded.extend(input)
        vectors = []
        for text in input:
            counts = [float(text.lower().count(chr(97 + i))) + 1e-6 for i in range(26)]
            norm = math.sqrt(sum(c * c for c in counts))
            vectors.append([c / norm for c in counts])
        return vectors

    @staticmethod
    def name():
        return "vitr-test-letters"

    def get_config(self):
        return {}

    @staticmethod
    def build_from_config(config):
        return Letters()


def stored(retriever):
    collection = retriever._client().get_collection(retriever.name, embedding_function=Letters())
    found = collection.get(include=["metadatas"])
    return dict(zip(found["ids"], found["metadatas"]))


def test_index_settings(indexed):
    config = indexed.config()
    retriever = Chroma(config, Letters())
    assert (retriever.path, retriever.name) == (config.root / ".vitr/index", "vitr")

    def configured(index):
        data = {"project": {"name": "x"}, "change_classes": {"docs": {}}, "code": {"include": ["src/**"]},
                "corpus": {"index": index}}
        return parse(Path("/project"), data)

    retriever = Chroma(configured({"kind": "chroma", "path": "knowledge/index", "collection": "notes"}))
    assert (retriever.path, retriever.name) == (Path("/project/knowledge/index"), "notes")
    for bad in ({"kind": "chroma", "path": ""}, {"kind": "chroma", "collection": 3}):
        with pytest.raises(ConfigError):
            Chroma(configured(bad))


def test_chunking():
    assert chroma.chunks("short") == ["short"]
    text = "".join(chr(97 + i % 26) for i in range(CHUNK_CHARACTERS * 3 + 17))
    parts = chroma.chunks(text)
    assert all(len(p) <= CHUNK_CHARACTERS for p in parts)
    assert all(len(p) == CHUNK_CHARACTERS for p in parts[:-1])
    for earlier, later in zip(parts, parts[1:]):
        assert earlier[-OVERLAP_CHARACTERS:] == later[:OVERLAP_CHARACTERS]
    assert parts[0] + "".join(p[OVERLAP_CHARACTERS:] for p in parts[1:]) == text


def test_incremental_build(indexed):
    config = indexed.config()
    long_text = "b" * (CHUNK_CHARACTERS * 2)
    long_chunks = len(chroma.chunks(long_text))
    corpus = [("a.md", "alpha"), ("b.md", long_text), ("c.md", "gamma")]

    first = Chroma(config, Letters()).build(corpus)
    assert first == {"documents": 3, "chunks_added": long_chunks + 2, "chunks_removed": 0}
    index = stored(Chroma(config, Letters()))
    assert index["a.md#0"] == {"source": "a.md", "sha256": sha256("alpha"), "chunks": 1}
    assert sorted(i for i in index if i.startswith("b.md#")) == [f"b.md#{n}" for n in range(long_chunks)]

    embedding = Letters()
    assert Chroma(config, embedding).build(corpus) == {"documents": 3, "chunks_added": 0, "chunks_removed": 0}
    assert embedding.embedded == []

    embedding = Letters()
    changed = Chroma(config, embedding).build([("a.md", "alpha"), ("b.md", "beta")])
    assert changed == {"documents": 2, "chunks_added": 1, "chunks_removed": long_chunks + 1}
    assert embedding.embedded == ["beta"]
    assert sorted(stored(Chroma(config, Letters()))) == ["a.md#0", "b.md#0"]


def test_partly_indexed_source_is_rebuilt(indexed):
    config = indexed.config()
    long_text = "b" * (CHUNK_CHARACTERS * 2)
    long_chunks = len(chroma.chunks(long_text))
    retriever = Chroma(config, Letters())
    retriever.build([("b.md", long_text)])
    retriever._client().get_collection("vitr", embedding_function=Letters()).delete(ids=[f"b.md#{long_chunks - 1}"])

    repaired = Chroma(config, Letters()).build([("b.md", long_text)])
    assert repaired == {"documents": 1, "chunks_added": long_chunks, "chunks_removed": long_chunks - 1}
    assert len(stored(retriever)) == long_chunks


def test_query_shape_and_order(indexed):
    retriever = Chroma(indexed.config(), Letters())
    retriever.build([])
    assert retriever.query("anything", 8) == []
    retriever.build([("a.md", "aaaa"), ("z.md", "zzzz"), ("m.md", "aaaz")])
    found = retriever.query("aaaa", 8)
    assert [item["source"] for item in found] == ["a.md#0", "m.md#0", "z.md#0"]
    assert all(set(item) == {"source", "text"} for item in found)
    assert found[0]["text"] == "aaaa"
    assert len(retriever.query("aaaa", 2)) == 2


def test_query_without_index(indexed):
    config = indexed.config()
    with pytest.raises(VitrError, match="vitr index"):
        Chroma(config, Letters()).query("storage", 8)
    assert not (config.root / ".vitr/index").exists()
    Chroma(config, Letters()).build([])
    with pytest.raises(VitrError, match="vitr index"):
        Chroma(
            parse(config.root, {"project": {"name": "x"}, "change_classes": {"docs": {}},
                                "code": {"include": ["src/**"]},
                                "corpus": {"index": {"kind": "chroma", "collection": "other"}}}),
            Letters()).query("storage", 8)


def test_propose_without_index_is_error(indexed):
    config = indexed.config()
    engine = ScriptedEngine(proposal_answer())
    with engine.patch(), mock.patch("vitr.extensions.retriever", lambda c: Chroma(c, Letters())):
        result = steps.propose(config, "Add subtraction to the app.", "claude")
    assert result["status"] == "ERROR"
    assert "vitr index" in result["message"]
    assert engine.requests == []
    assert not (config.root / "specs").exists()


def test_chroma_failures_are_vitr_errors(indexed):
    config = indexed.config()
    broken = Chroma(config, Letters(fail=True))
    with pytest.raises(VitrError):
        broken.build([("a.md", "alpha")])
    Chroma(config, Letters()).build([("a.md", "alpha")])
    with pytest.raises(VitrError):
        broken.query("alpha", 8)
    with mock.patch("vitr.extensions.retriever", lambda c: Chroma(c, Letters(fail=True))):
        assert steps.index(config)["status"] == "ERROR"
    with mock.patch.object(chromadb, "PersistentClient", side_effect=RuntimeError("index is corrupt")):
        with pytest.raises(VitrError, match="index is corrupt"):
            Chroma(config, Letters()).build([("a.md", "alpha")])
        with pytest.raises(VitrError, match="index is corrupt"):
            Chroma(config, Letters()).query("alpha", 8)


def test_index_then_propose_receives_retrieved(indexed):
    config = indexed.config()
    with mock.patch("vitr.extensions.retriever", lambda c: Chroma(c, Letters())):
        built = steps.index(config)
        assert (built["status"], built["documents"], built["chunks_removed"]) == ("COMPLETE", 2, 0)
        engine = ScriptedEngine(proposal_answer())
        with engine.patch():
            result = steps.propose(config, "Add subtraction to the app.", "claude")
    assert result["status"] == "COMPLETE"
    prompt = engine.requests[0].prompt
    assert "retrieved docs/architecture.md#0" in prompt
    assert "retrieved docs/decisions/0001.md#0" in prompt


def test_chunks_without_a_count_are_rebuilt(indexed):
    config = indexed.config()
    retriever = Chroma(config, Letters())
    retriever.build([("a.md", "alpha")])
    retriever._client().get_collection("vitr", embedding_function=Letters()).update(
        ids=["a.md#0"], metadatas=[{"source": "a.md", "sha256": sha256("alpha"), "chunks": None}])
    assert Chroma(config, Letters()).build([("a.md", "alpha")]) == {
        "documents": 1, "chunks_added": 1, "chunks_removed": 1}
