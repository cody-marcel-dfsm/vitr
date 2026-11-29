# Vitr manages the whole life cycle of every index it draws from

**Problem:** Vitr draws its knowledge from several sources, but it can configure only one vector index (`[corpus] index`), whose location the project chooses (`path`, `collection`). `vitr index` patches that index in place, so a failed build leaves a half-updated index that queries still read. The result never names which index now serves retrieval, and the step is missing from the MCP API. The owner's direction (2026-11-29) is that Vitr fully manages its own life cycle, through one reindex operation that privately manages every underlying index and returns fresh indexes.

**Cause:** The first retriever was written as one project-located store with incremental refresh, so the retriever, rather than Vitr, owns the index's location, replacement and cleanup, and the corpus has no way to name more than one index.

**Recommended change:** Replace `[corpus] index` and `vitr index` with named indexes and `vitr reindex [--index <name>]...` (`steps.reindex`, CLI and an MCP tool of the same name), a deterministic step that rebuilds every configured index, or only the named ones, completely from the current sources and returns them.

Configuration:
- Each `[corpus.indexes.<name>]` has a `kind` (a `vitr.retrievers` extension) and `sources`, a non-empty list from `authorities`, `decisions`, `history`, `patterns` and `code` (files matched by `[code]`).
- Any other keys belong to the retriever, except location: `path` and `collection` are rejected.
- Index names use letters, digits, `_` and `-`.

Storage and builds:
- Vitr owns all index storage under `.vitr/index/`.
- `reindex` holds an exclusive lock on `.vitr/index/lock` for the whole run.
- For each selected index, it builds into a new empty directory `.vitr/index/<name>/builds/<id>/`, where the id is the UTC build time plus a short random suffix. It then replaces `.vitr/index/<name>/current.json` atomically with `name`, `id`, `kind`, `sources`, `sources_sha256`, `documents`, `chunks` and `built`. Last, it deletes that index's other builds and the storage of any index no longer configured.
- `sources_sha256` is the SHA-256 of the canonical JSON of the sorted list of each source document's path and text SHA-256.
- A failed build removes its own directory and leaves that index's live build untouched. The step continues with the other indexes and returns `ERROR` naming each failed index.
- The result maps each rebuilt index name to its new record and its `replaced` id (or null).

Retrieval:
- A retriever factory takes the `Config` and the index's settings. `build(documents, directory)` builds a complete index in the empty directory it is given and returns `{"chunks": n}`. `query(directory, text, limit)` reads the directory Vitr resolves from `current.json`.
- Steps that read the corpus query every configured index. Each item reaches the reviewer labelled `retrieved <name> <source>`.
- A configured index with no current build fails the step plainly with an `ERROR` telling the user to run `vitr reindex`.
- The `chroma` retriever drops incremental refresh. It keeps its chunking and a fixed internal collection name.

Status and docs:
- `vitr status` adds `indexes`, mapping each configured name to its current record plus `fresh` (true when `sources_sha256` matches the sources as they are now), or null when it has no build.
- Update the design's corpus and index sections, Commands and MCP rows, the architecture flow and the README.

Unit tests in `tests/` cover:
- building two indexes over different sources;
- `--index` selecting one;
- a rebuild that replaces and deletes the previous build;
- a failed build that keeps that index's live build, still rebuilds the others and leaves no partial directory;
- removing an index from the configuration deletes its storage;
- rejected location keys, unknown sources and bad names;
- labelled retrieval from every index;
- the missing-build error;
- status freshness before and after a source edit;
- the MCP tool matching the CLI;
- the lock serializing two reindexes.
