# A built-in Chroma retriever

**Problem:** The design makes a vector index the first retrieval step and names
`index = { kind = "chroma", path = ".vitr/index" }` and the `vitr[chroma]` extra, but Vitr ships no
retriever, so a project whose knowledge is too large to read in full (thousands of documents) has
no index to retrieve from and `vitr index` fails with no `vitr.retrievers` extension installed.

**Cause:** The retriever was left out of the first build because Vitr's own corpus is small enough
to read inline.

**Recommended change:** Add `src/vitr/retrievers/chroma.py`, registered as the `chroma` entry in
`vitr.retrievers`, with an optional extra `chroma = ["chromadb>=1.0"]` in `pyproject.toml`; the
core keeps no dependency and imports `chromadb` only inside the retriever, failing plainly with a
message naming `vitr[chroma]` when it is missing. The factory takes the `Config` and reads
`index.path` (relative to the project root, default `.vitr/index`) and `index.collection`
(default `"vitr"`). `build(documents)` splits each document into fixed-size character chunks with
overlap, ids `<path>#<n>`, metadata holding the source path and the SHA-256 of its text, and
updates the collection incrementally: it deletes the chunks of removed or changed sources and adds
the chunks of new or changed ones, leaving unchanged sources untouched, and returns the number of
documents indexed and chunks added and removed. `query(text, limit)` returns up to `limit` items
`{"source": "<path>#<n>", "text": ...}` in rank order, and fails plainly with a message to run
`vitr index` when the collection does not exist. Chroma's default embedding function is used;
tests inject a deterministic embedding function through the factory, so no model is downloaded.
The tests workflow installs `.[chroma]`. Update the design's status line and the architecture
module table. Unit tests in `tests/` cover chunking, incremental build (unchanged, changed,
removed sources), query shape and order, the missing-index and missing-package failures, and
`vitr index` plus a proposal's corpus receiving retrieved items.
