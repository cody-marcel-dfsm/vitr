# Named document groups: index-only knowledge selected by path globs

**Problem:** An index can draw only on authorities, decisions, history, patterns and code, so most of a large project's knowledge (for example a thousand issue conclusions in one folder and many other documentation folders) cannot be indexed at all. Widening `history` to cover it is no answer, because the full listing of `history` goes into every prompt, and the owner's direction (2026-11-29) is that one reindex command covers every underlying index over all the knowledge the project names.

**Cause:** Every corpus source was designed as knowledge the reviewer reads inline or sees listed, and there is no kind of source that exists only to be indexed and reached through retrieval.

**Recommended change:** Add `[corpus.documents]`, a table of named document groups, each a non-empty list of path globs, which an index names as the source `documents.<group>`; group documents are never read or listed into a prompt and reach the reviewer only through retrieval, so several indexes can cover different folders.

Configuration:
- A group name uses letters, digits, `_` and `-`. Each glob is a non-empty, relative POSIX pattern in the `[code]` glob syntax (`*`, `?`, `**`), with no `\`, no empty, `.` or `..` component, and nothing under `.vitr/` or `.git/`.
- An index source `documents.<group>` must name a configured group; unused groups are allowed.

```toml
[corpus.documents]
issues = ["docs/issues/**/*.md"]
guides = ["docs/guides/**", "docs/runbooks/*.md"]

[corpus.indexes.knowledge]
kind = "chroma"
sources = ["authorities", "decisions", "documents.issues"]

[corpus.indexes.guides]
kind = "chroma"
sources = ["documents.guides"]
```

Collection:
- A glob is matched against the files under its literal leading directory, walked without following directory links and skipping `.vitr/` and `.git/`. A matched file counts when its suffix is one the corpus already accepts as text (`.md`, `.txt`, `.rst`, `.toml`, `.json`, `.yaml`, `.yml`).
- Each glob must match at least one such file, and every matched file (and the walked directory) must resolve inside the project root; otherwise collection fails plainly, naming the glob or file. A missing leading directory, unreadable file or non-UTF-8 text fails plainly too.
- Group documents join the index's source documents like any other source: unique, sorted project-relative paths, counted once, covered by `sources_sha256` and `documents`. `vitr status` freshness therefore covers them, and an index record's `sources` lists `documents.<group>` names, which record validation accepts.

Docs: update the design's Corpus, Indexes and Project configuration sections, the architecture's corpus and config rows, and the README.

Unit tests in `tests/` cover:
- two indexes over different groups, each built from only its own folder's text files, with non-text files skipped;
- group documents absent from every prompt and listing while their retrieved items are labelled as usual;
- rejected group names, globs (absolute, `\`, `..`, `.`, empty components, `.vitr/`, `.git/`) and unknown `documents.<group>` sources;
- a glob matching no text file, a missing leading directory, a file link leading outside the root (fails) and a directory link (not followed);
- deterministic sorted order with a file matched by two globs and by another source counted once;
- `sources_sha256` and `vitr status` freshness changing when a group file is edited, added or removed;
- an index record with a `documents.<group>` source passing validation.
