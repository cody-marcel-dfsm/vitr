"""The chroma retriever against a real Chroma index, with a deterministic embedding function."""

import math
import unittest
from pathlib import Path
from unittest import mock

import chromadb
from chromadb import EmbeddingFunction

from vitr import steps
from vitr.canonical import sha256
from vitr.config import parse
from vitr.errors import ConfigError, VitrError
from vitr.retrievers import chroma
from vitr.retrievers.chroma import CHUNK_CHARACTERS, OVERLAP_CHARACTERS, Chroma

from helpers import ScriptedEngine, proposal_answer
from test_retrieval import IndexedCase


class Letters(EmbeddingFunction):
    """Normalized letter counts, so nearness is predictable; counts every text it embeds."""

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


class ChromaCase(IndexedCase):
    def retriever(self, embedding=None):
        return Chroma(self.config, embedding or Letters())


class SettingsTests(ChromaCase):
    def test_index_settings(self):
        retriever = self.retriever()
        self.assertEqual((retriever.path, retriever.name), (self.config.root / ".vitr/index", "vitr"))

        def configured(index):
            data = {"project": {"name": "x"}, "change_classes": {"docs": {}}, "code": {"include": ["src/**"]},
                    "corpus": {"index": index}}
            return parse(Path("/project"), data)

        retriever = Chroma(configured({"kind": "chroma", "path": "knowledge/index", "collection": "notes"}))
        self.assertEqual((retriever.path, retriever.name), (Path("/project/knowledge/index"), "notes"))
        for bad in ({"kind": "chroma", "path": ""}, {"kind": "chroma", "collection": 3}):
            with self.assertRaises(ConfigError):
                Chroma(configured(bad))


class ChunkTests(unittest.TestCase):
    def test_chunking(self):
        self.assertEqual(chroma.chunks("short"), ["short"])
        text = "".join(chr(97 + i % 26) for i in range(CHUNK_CHARACTERS * 3 + 17))
        parts = chroma.chunks(text)
        self.assertTrue(all(len(p) <= CHUNK_CHARACTERS for p in parts))
        self.assertTrue(all(len(p) == CHUNK_CHARACTERS for p in parts[:-1]))
        for earlier, later in zip(parts, parts[1:]):
            self.assertEqual(earlier[-OVERLAP_CHARACTERS:], later[:OVERLAP_CHARACTERS])
        rebuilt = parts[0] + "".join(p[OVERLAP_CHARACTERS:] for p in parts[1:])
        self.assertEqual(rebuilt, text)


class BuildTests(ChromaCase):
    def stored(self):
        collection = self.retriever()._client().get_collection("vitr", embedding_function=Letters())
        found = collection.get(include=["metadatas"])
        return dict(zip(found["ids"], found["metadatas"]))

    def test_incremental_build(self):
        long_text = "b" * (CHUNK_CHARACTERS * 2)
        embedding = Letters()
        first = self.retriever(embedding).build([("a.md", "alpha"), ("b.md", long_text), ("c.md", "gamma")])
        self.assertEqual(first, {"documents": 3, "chunks_added": 1 + len(chroma.chunks(long_text)) + 1,
                                 "chunks_removed": 0})
        stored = self.stored()
        self.assertEqual(stored["a.md#0"], {"source": "a.md", "sha256": sha256("alpha")})
        self.assertEqual(sorted(i for i in stored if i.startswith("b.md#")),
                         [f"b.md#{n}" for n in range(len(chroma.chunks(long_text)))])

        embedding = Letters()
        again = self.retriever(embedding).build([("a.md", "alpha"), ("b.md", long_text), ("c.md", "gamma")])
        self.assertEqual(again, {"documents": 3, "chunks_added": 0, "chunks_removed": 0})
        self.assertEqual(embedding.embedded, [])

        embedding = Letters()
        changed = self.retriever(embedding).build([("a.md", "alpha"), ("b.md", "beta")])
        self.assertEqual(changed, {"documents": 2, "chunks_added": 1,
                                   "chunks_removed": len(chroma.chunks(long_text)) + 1})
        self.assertEqual(embedding.embedded, ["beta"])
        self.assertEqual(sorted(self.stored()), ["a.md#0", "b.md#0"])


class QueryTests(ChromaCase):
    def test_query_shape_and_order(self):
        retriever = self.retriever()
        retriever.build([])
        self.assertEqual(retriever.query("anything", 8), [])
        retriever.build([("a.md", "aaaa"), ("z.md", "zzzz"), ("m.md", "aaaz")])
        found = retriever.query("aaaa", 8)
        self.assertEqual([item["source"] for item in found], ["a.md#0", "m.md#0", "z.md#0"])
        self.assertTrue(all(set(item) == {"source", "text"} for item in found))
        self.assertEqual(found[0]["text"], "aaaa")
        self.assertEqual(len(retriever.query("aaaa", 2)), 2)

    def test_query_without_index(self):
        with self.assertRaises(VitrError) as raised:
            self.retriever().query("storage", 8)
        self.assertIn("vitr index", str(raised.exception))

    def test_propose_without_index_is_error(self):
        engine = ScriptedEngine(proposal_answer())
        with engine.patch(), mock.patch("vitr.extensions.retriever", lambda config: Chroma(config, Letters())):
            result = steps.propose(self.config, "Add subtraction to the app.", "claude")
        self.assertEqual(result["status"], "ERROR")
        self.assertIn("vitr index", result["message"])
        self.assertEqual(engine.requests, [])
        self.assertFalse((self.config.root / "specs").exists())

    def test_chroma_failures_are_vitr_errors(self):
        broken = self.retriever(Letters(fail=True))
        with self.assertRaises(VitrError):
            broken.build([("a.md", "alpha")])
        self.retriever().build([("a.md", "alpha")])
        with self.assertRaises(VitrError):
            broken.query("alpha", 8)
        with mock.patch("vitr.extensions.retriever", lambda config: Chroma(config, Letters(fail=True))):
            self.assertEqual(steps.index(self.config)["status"], "ERROR")


class EndToEndTests(ChromaCase):
    def test_index_then_propose_receives_retrieved(self):
        with mock.patch("vitr.extensions.retriever", lambda config: Chroma(config, Letters())):
            built = steps.index(self.config)
            self.assertEqual((built["status"], built["documents"], built["chunks_removed"]), ("COMPLETE", 2, 0))
            engine = ScriptedEngine(proposal_answer())
            with engine.patch():
                result = steps.propose(self.config, "Add subtraction to the app.", "claude")
        self.assertEqual(result["status"], "COMPLETE")
        prompt = engine.requests[0].prompt
        self.assertIn("retrieved docs/architecture.md#0", prompt)
        self.assertIn("retrieved docs/decisions/0001.md#0", prompt)


if __name__ == "__main__":
    unittest.main()
