"""A Chroma vector index over the corpus (`pip install vitr[chroma]`).

`chromadb` is imported only when the index is opened, so the core never depends on it.
"""

from __future__ import annotations

from typing import Any

from ..canonical import sha256
from ..config import Config
from ..errors import ConfigError, VitrError

CHUNK_CHARACTERS = 1500
OVERLAP_CHARACTERS = 200
DEFAULT_PATH = ".vitr/index"
DEFAULT_COLLECTION = "vitr"


def chunks(text: str) -> list[str]:
    """Fixed-size character chunks with overlap that together cover the whole text."""
    if len(text) <= CHUNK_CHARACTERS:
        return [text]
    output, start = [], 0
    while True:
        end = min(start + CHUNK_CHARACTERS, len(text))
        output.append(text[start:end])
        if end == len(text):
            return output
        start = end - OVERLAP_CHARACTERS


def _setting(index: dict[str, Any], key: str, default: str) -> str:
    value = index.get(key, default)
    if not isinstance(value, str) or not value:
        raise ConfigError(f"[corpus] index.{key} must be a non-empty string")
    return value


class Chroma:
    """The `chroma` retriever. `embedding_function` defaults to Chroma's own."""

    def __init__(self, config: Config, embedding_function: Any = None):
        self.path = config.path(_setting(config.index, "path", DEFAULT_PATH))
        self.name = _setting(config.index, "collection", DEFAULT_COLLECTION)
        self.embedding_function = embedding_function

    def _client(self):
        try:
            import chromadb
        except ImportError:
            raise ConfigError("The chroma retriever needs chromadb: pip install vitr[chroma]") from None
        from chromadb.config import Settings

        return chromadb.PersistentClient(path=str(self.path), settings=Settings(anonymized_telemetry=False))

    def _options(self) -> dict[str, Any]:
        return {} if self.embedding_function is None else {"embedding_function": self.embedding_function}

    def build(self, documents: list[tuple[str, str]]) -> dict[str, int]:
        try:
            client = self._client()
            collection = client.get_or_create_collection(self.name, metadata={"hnsw:space": "cosine"},
                                                         **self._options())
            stored = collection.get(include=["metadatas"])
            indexed: dict[str, list[tuple[str, dict]]] = {}
            for ident, metadata in zip(stored["ids"], stored["metadatas"]):
                indexed.setdefault(metadata["source"], []).append((ident, metadata))
            current = {path: (sha256(text), text) for path, text in documents}

            def complete(source: str) -> bool:
                entries = indexed[source]
                return all(m.get("sha256") == current[source][0] and m.get("chunks") == len(entries) for _, m in entries)

            stale = [ident for source, entries in indexed.items()
                     if source not in current or not complete(source) for ident, _ in entries]
            added = []
            for path, (digest, text) in current.items():
                if path in indexed and complete(path):
                    continue
                parts = chunks(text)
                for number, chunk in enumerate(parts):
                    added.append((f"{path}#{number}", chunk, {"source": path, "sha256": digest, "chunks": len(parts)}))
            if stale:
                collection.delete(ids=stale)
            batch = client.get_max_batch_size()
            for start in range(0, len(added), batch):
                part = added[start:start + batch]
                collection.add(ids=[a[0] for a in part], documents=[a[1] for a in part],
                               metadatas=[a[2] for a in part])
        except VitrError:
            raise
        except Exception as error:
            raise VitrError(f"Building the chroma index failed: {error}") from error
        return {"documents": len(current), "chunks_added": len(added), "chunks_removed": len(stale)}

    def query(self, text: str, limit: int) -> list[dict[str, str]]:
        missing = f"The chroma index {self.path} has no collection {self.name!r}; run `vitr index`"
        if not self.path.is_dir():
            raise VitrError(missing)
        try:
            client = self._client()
            if self.name not in [getattr(c, "name", c) for c in client.list_collections()]:
                raise VitrError(missing)
            collection = client.get_collection(self.name, **self._options())
            count = collection.count()
            if count == 0:
                return []
            found = collection.query(query_texts=[text], n_results=min(limit, count), include=["documents"])
        except VitrError:
            raise
        except Exception as error:
            raise VitrError(f"Querying the chroma index failed: {error}") from error
        return [{"source": ident, "text": document} for ident, document in zip(found["ids"][0], found["documents"][0])]
