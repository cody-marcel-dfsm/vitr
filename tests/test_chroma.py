"""The chroma retriever against real Chroma builds, with a deterministic embedding function."""

import math
from unittest import mock

import chromadb
import pytest
from chromadb import EmbeddingFunction

from vitr import steps
from vitr.errors import VitrError
from vitr.retrievers import chroma
from vitr.retrievers.chroma import CHUNK_CHARACTERS, COLLECTION, OVERLAP_CHARACTERS, Chroma

from helpers import CONFIG, ScriptedEngine, indexed_project, proposal_answer, use_retriever

VECTORS = """
[corpus.indexes.knowledge]
kind = "chroma"
sources = ["authorities", "decisions"]

[corpus.indexes.code]
kind = "chroma"
sources = ["code"]
"""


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


@pytest.fixture
def project():
    project = indexed_project(VECTORS)
    yield project
    project.close()


def retriever(config, embedding=None):
    return Chroma(config, {}, embedding or Letters())


def stored(directory):
    client = Chroma._client(directory)
    found = client.get_collection(COLLECTION, embedding_function=Letters()).get(include=["metadatas"])
    return dict(zip(found["ids"], found["metadatas"])), [getattr(c, "name", c) for c in client.list_collections()]


def test_chunking():
    assert chroma.chunks("short") == ["short"]
    text = "".join(chr(97 + i % 26) for i in range(CHUNK_CHARACTERS * 3 + 17))
    parts = chroma.chunks(text)
    assert all(len(p) <= CHUNK_CHARACTERS for p in parts)
    assert all(len(p) == CHUNK_CHARACTERS for p in parts[:-1])
    for earlier, later in zip(parts, parts[1:]):
        assert earlier[-OVERLAP_CHARACTERS:] == later[:OVERLAP_CHARACTERS]
    assert parts[0] + "".join(p[OVERLAP_CHARACTERS:] for p in parts[1:]) == text


def test_full_builds_in_separate_directories(project, tmp_path):
    config = project.config()
    long_text = "b" * (CHUNK_CHARACTERS * 2)
    long_chunks = len(chroma.chunks(long_text))
    corpus = [("a.md", "alpha"), ("b.md", long_text), ("c.md", "gamma")]

    first = tmp_path / "first"
    first.mkdir()
    assert retriever(config).build(corpus, first) == {"chunks": long_chunks + 2}
    index, collections = stored(first)
    assert collections == [COLLECTION]
    assert index["a.md#0"] == {"source": "a.md"}
    assert sorted(i for i in index if i.startswith("b.md#")) == [f"b.md#{n}" for n in range(long_chunks)]

    second = tmp_path / "second"
    second.mkdir()
    embedding = Letters()
    assert retriever(config, embedding).build(corpus, second) == {"chunks": long_chunks + 2}
    assert len(embedding.embedded) == long_chunks + 2, "every document is embedded again; nothing is reused"
    assert sorted(stored(second)[0]) == sorted(index)

    third = tmp_path / "third"
    third.mkdir()
    assert retriever(config).build([("a.md", "alpha"), ("b.md", "beta")], third) == {"chunks": 2}
    assert sorted(stored(third)[0]) == ["a.md#0", "b.md#0"]
    assert sorted(stored(first)[0]) == sorted(index), "an earlier build is never changed"


def test_query_shape_order_and_empty_builds(project, tmp_path):
    config = project.config()
    empty = tmp_path / "empty"
    empty.mkdir()
    assert retriever(config).build([], empty) == {"chunks": 0}
    assert retriever(config).query(empty, "anything", 8) == []
    full = tmp_path / "full"
    full.mkdir()
    retriever(config).build([("a.md", "aaaa"), ("z.md", "zzzz"), ("m.md", "aaaz")], full)
    found = retriever(config).query(full, "aaaa", 8)
    assert [item["source"] for item in found] == ["a.md#0", "m.md#0", "z.md#0"]
    assert all(set(item) == {"source", "text"} for item in found)
    assert found[0]["text"] == "aaaa"
    assert len(retriever(config).query(full, "aaaa", 2)) == 2


def test_query_of_a_directory_without_the_collection(project, tmp_path):
    with pytest.raises(VitrError, match="no collection 'vitr'; run `vitr reindex`"):
        retriever(project.config()).query(tmp_path, "storage", 8)


def test_build_and_query_failures_are_vitr_errors(project, tmp_path):
    config = project.config()
    broken = Chroma(config, {}, Letters(fail=True))
    with pytest.raises(VitrError, match="Building the chroma index failed"):
        broken.build([("a.md", "alpha")], tmp_path / "broken")
    good = tmp_path / "good"
    good.mkdir()
    retriever(config).build([("a.md", "alpha")], good)
    with pytest.raises(VitrError, match="Querying the chroma index failed"):
        broken.query(good, "alpha", 8)
    with mock.patch.object(chromadb, "PersistentClient", side_effect=RuntimeError("store is corrupt")):
        with pytest.raises(VitrError, match="store is corrupt"):
            retriever(config).build([("a.md", "alpha")], tmp_path / "other")
        with pytest.raises(VitrError, match="store is corrupt"):
            retriever(config).query(good, "alpha", 8)


def test_failed_chroma_build_keeps_the_live_build(project):
    config = project.config()
    with use_retriever(lambda c, name: Chroma(c, {}, Letters())):
        live = steps.reindex(config)["indexes"]["knowledge"]
    with use_retriever(lambda c, name: Chroma(c, {}, Letters(fail=name == "knowledge"))):
        result = steps.reindex(config)
    assert "embedding service unavailable" in result["errors"]["knowledge"]
    assert list(result["indexes"]) == ["code"]
    builds = project.root / ".vitr/index/knowledge/builds"
    assert [p.name for p in builds.iterdir()] == [live["id"]]


def test_reindex_then_propose_receives_labelled_retrieval(project):
    config = project.config()
    with use_retriever(lambda c, name: Chroma(c, {}, Letters())):
        built = steps.reindex(config)
        assert built["status"] == "COMPLETE", built
        assert (built["indexes"]["knowledge"]["documents"], built["indexes"]["knowledge"]["chunks"]) == (2, 2)
        engine = ScriptedEngine(proposal_answer())
        with engine.patch():
            result = steps.propose(config, "Add subtraction to the app.", "claude")
    assert result["status"] == "COMPLETE"
    prompt = engine.requests[0].prompt
    assert "retrieved knowledge docs/architecture.md#0" in prompt
    assert "retrieved knowledge docs/decisions/0001.md#0" in prompt
    assert "retrieved code src/app.py#0" in prompt
    assert prompt.index("retrieved code ") < prompt.index("retrieved knowledge ")


def test_propose_without_a_build_is_error(project):
    project.write("vitr.toml", CONFIG + VECTORS)
    engine = ScriptedEngine(proposal_answer())
    with engine.patch(), use_retriever(lambda c, name: Chroma(c, {}, Letters())):
        result = steps.propose(project.config(), "Add subtraction to the app.", "claude")
    assert result["status"] == "ERROR" and "vitr reindex" in result["message"]
    assert engine.requests == []
