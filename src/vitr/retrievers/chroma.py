"""A Chroma vector index (`pip install vitr[chroma]`).

`chromadb` is imported only when a build is made or opened, so the core never depends on it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..config import Config
from ..errors import ConfigError, VitrError

CHUNK_CHARACTERS = 1500
OVERLAP_CHARACTERS = 200
COLLECTION = "vitr"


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


class Chroma:
    """The `chroma` retriever. Each build is a complete Chroma store in the directory Vitr gives it.

    `embedding_function` defaults to Chroma's own."""

    def __init__(self, config: Config, settings: dict[str, Any], embedding_function: Any = None):
        if settings:
            raise ConfigError(f"The chroma retriever takes no settings; remove {', '.join(sorted(settings))}")
        self.embedding_function = embedding_function

    @staticmethod
    def _client(directory: Path):
        try:
            import chromadb
        except ImportError:
            raise ConfigError("The chroma retriever needs chromadb: pip install vitr[chroma]") from None
        from chromadb.config import Settings

        return chromadb.PersistentClient(path=str(directory), settings=Settings(anonymized_telemetry=False))

    def _options(self) -> dict[str, Any]:
        return {} if self.embedding_function is None else {"embedding_function": self.embedding_function}

    def build(self, documents: list[tuple[str, str]], directory: Path) -> dict[str, int]:
        added = [(f"{path}#{number}", chunk, {"source": path})
                 for path, text in documents for number, chunk in enumerate(chunks(text))]
        try:
            client = self._client(directory)
            collection = client.create_collection(COLLECTION, metadata={"hnsw:space": "cosine"}, **self._options())
            batch = client.get_max_batch_size()
            for start in range(0, len(added), batch):
                part = added[start:start + batch]
                collection.add(ids=[a[0] for a in part], documents=[a[1] for a in part],
                               metadatas=[a[2] for a in part])
        except VitrError:
            raise
        except Exception as error:
            raise VitrError(f"Building the chroma index failed: {error}") from error
        return {"chunks": len(added)}

    def query(self, directory: Path, text: str, limit: int) -> list[dict[str, str]]:
        try:
            client = self._client(directory)
            if COLLECTION not in [getattr(c, "name", c) for c in client.list_collections()]:
                raise VitrError(f"The chroma build in {directory} has no collection {COLLECTION!r}; "
                                "run `vitr reindex`")
            collection = client.get_collection(COLLECTION, **self._options())
            count = collection.count()
            if count == 0:
                return []
            found = collection.query(query_texts=[text], n_results=min(limit, count), include=["documents"])
        except VitrError:
            raise
        except Exception as error:
            raise VitrError(f"Querying the chroma index failed: {error}") from error
        return [{"source": ident, "text": document} for ident, document in zip(found["ids"][0], found["documents"][0])]
