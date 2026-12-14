# 0025 The review's candidate copy never holds the whole commit in memory

**Problem.** `vitr review` copies the named commit for its reviewer with `gitio.export`, which
captures `git archive --format=tar <commit>` whole in memory and extracts it from a `BytesIO`. For
BOS the archive is 2.49 GB, so every BOS review process reached 3.1–3.2 GB and systemd-oomd killed
it five times on 2026-12-14 (aio, 15 GB; journal entries at 09:51, 10:03, 10:15, 10:16, 10:38
local), each leaving an empty run directory (`.vitr/runs/20261214T165018Z-b1b066` and others) and
no verdict; the change then shipped unreviewed.

**Cause.** `export` buffers the whole archive, and `materialize` (the candidate copy `vitr test`
and `check` already use) reads every blob it cannot copy from the working tree in one
`git cat-file --batch` call, so its memory also grows with the commit.

**Recommended change.** `gitio.export` writes the commit through `gitio.materialize` (each file
whose working-tree content hashes to the committed blob is copied, every other blob comes from the
object store), and `gitio.write_entries` reads object-store blobs in batches of at most
`READ_BATCH = 16` blobs and writes each batch before reading the next, so the file contents held in memory are at
most one batch of blobs instead of the whole commit. The listing of paths, modes and blob ids stays
proportional to the commit's file count (a few hundred bytes per file, about 10 MB for BOS's
files), which is not the memory this change bounds. The exported copy holds exactly the commit's paths and bytes, as
before. `Vault/docs/architecture.md` "A review reads an exported copy of the named commit, never the
working tree." becomes "A review reads an exported copy of the named commit, never the working
tree; the copy is written file by file like the test candidate copy, holding at most one batch of
file contents in memory." Version 0.0.13. Tests (`tests/test_gitio.py`): `export` runs no `git archive` and
still writes exactly the commit's paths and bytes; `write_entries` calls its reader with at most
`READ_BATCH` blobs per call and writes every entry.
