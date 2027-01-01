"""Reading a candidate commit from Git without touching the working tree."""

from __future__ import annotations

import ctypes
import hashlib
import json
import selectors
import os
import pickle
import re
import shutil
import stat
import subprocess
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable

from .canonical import sha256
from .errors import VitrError

HEX40 = re.compile(r"^[0-9a-f]{40}$")


def git(root: Path, *args: str, binary: bool = False) -> str | bytes:
    if args[:len(SPECIFICATION_LOG)] == SPECIFICATION_LOG:
        output = _historical_git(root, *args, limit=HISTORY_GRAPH_BYTES)
        return output if binary else output.decode("utf-8")
    done = subprocess.run(["git", "-C", str(root), *args], capture_output=True)
    if done.returncode != 0:
        raise VitrError(f"git {' '.join(args)} failed: {done.stderr.decode(errors='replace').strip()}")
    return done.stdout if binary else done.stdout.decode("utf-8")


def resolve(root: Path, revision: str) -> str:
    commit = git(root, "rev-parse", "--verify", "--quiet", f"{revision}^{{commit}}").strip()
    if not HEX40.match(commit):
        raise VitrError(f"{revision} is not a commit")
    return commit


# Each commit of a range as `git log -z` lists it. NUL never occurs in a message or a path, so the
# output is a sequence of NUL-separated tokens framed by position: `C<sha>`, the whole message, then
# for each changed path (a merge's against its first parent; renames as a delete and an add) a raw
# status token followed by the path.
SPECIFICATION_LOG = ("log", "--topo-order", "--diff-merges=first-parent", "--no-renames", "--raw", "--no-abbrev",
                     "-z", "--format=C%H%x00%B")
_COMMIT_TOKEN = re.compile(r"^\n?C([0-9a-f]{40})$")
_RAW_TOKEN = re.compile(r"^\n?:[0-7]{6} [0-7]{6} [0-9a-f]{40} [0-9a-f]{40} [A-Z][0-9]*$")


def spec_lines(message: str) -> list[str]:
    """The trimmed values of a message's `Spec:` lines: any line whose trimmed key before its first
    colon is `Spec` in any case. Git's trailer parser reads only the last paragraph, and a `Spec:`
    line is usually followed by a `Co-Authored-By:` paragraph."""
    values = []
    # Git separates message lines with LF alone; other control and Unicode separators stay inside a line.
    for line in message.split("\n"):
        key, colon, value = line.partition(":")
        if colon and key.strip().lower() == "spec":
            values.append(value.strip())
    return values


def _log_records(output: str) -> list[tuple[str, str, list[str]]]:
    """`SPECIFICATION_LOG` output as (commit, message, changed paths), newest first."""
    tokens = output.split("\0")
    if tokens and tokens[-1] in ("", "\n"):
        tokens.pop()
    records, position = [], 0
    while position < len(tokens):
        header = _COMMIT_TOKEN.match(tokens[position])
        if header is None or position + 1 >= len(tokens):
            raise VitrError(f"git log listed an unreadable record at token {position}")
        commit, message, position = header.group(1), tokens[position + 1], position + 2
        changed = []
        while position < len(tokens) and _RAW_TOKEN.match(tokens[position]):
            if position + 1 >= len(tokens):
                raise VitrError("git log listed a change without its path")
            changed.append(tokens[position + 1])
            position += 2
        records.append((commit, message, changed))
    return records


def parse_own_commits(output: str, path: str | None, include: tuple[str, ...], exclude: tuple[str, ...],
                      ignore: tuple[str, ...]) -> list[tuple[str, list[str]] | tuple[str, list[str], list[str]]]:
    """A specification's own commits from `SPECIFICATION_LOG` output, oldest first, each with every
    code path it changes: the commits with a `Spec:` line naming `path` that change a code path
    outside the `ignore` patterns (the specifications directory). `ignore` decides only whether a
    commit qualifies; a qualifying commit's code paths are all kept for its diff."""
    records = _log_records(output)
    if len(records) > HISTORY_COMMITS:
        raise VitrError("Historical source commit count exceeded its limit")
    own = []
    for commit, message, changed in records:
        code = sorted(p for p in changed if matches(p, include) and not matches(p, exclude))
        trailers = spec_lines(message)
        if any(not matches(p, ignore) for p in code) and trailers:
            if path is None:
                # Metadata discovery only. Callers must authenticate each actual committed
                # document before treating a trailer as source ownership.
                own.append((commit, code, trailers))
            elif path in trailers:
                own.append((commit, code))
    return own[::-1]


def own_commits(root: Path, base: str | None, commit: str, path: str | None, include: tuple[str, ...], exclude: tuple[str, ...],
                ignore: tuple[str, ...]) -> list[tuple[str, list[str]] | tuple[str, list[str], list[str]]]:
    """A specification's own commits in `base..commit`, oldest first, read with one `git log`."""
    revision = f"{base}..{commit}" if base is not None else commit
    output = git(root, *SPECIFICATION_LOG, revision)
    return parse_own_commits(output, path, include, exclude, ignore)


def exists(root: Path, commit: str) -> bool:
    return subprocess.run(["git", "-C", str(root), "cat-file", "-e", f"{commit}^{{commit}}"],
                          capture_output=True).returncode == 0


def _entries(listing: bytes) -> list[tuple[str, str, str, str]]:
    """Parse `git ls-tree -r -z` output into (mode, kind, object id, path) entries."""
    entries = []
    for entry in listing.split(b"\0"):
        if not entry:
            continue
        meta, path = entry.split(b"\t", 1)
        mode, kind, blob = meta.decode().split(" ")
        entries.append((mode, kind, blob, path.decode("utf-8")))
    return entries


def _listing(root: Path, commit: str, directory: str | None = None) -> list[tuple[str, str, str, str]]:
    scope = ["--", directory.rstrip("/")] if directory and directory.rstrip("/") not in ("", ".") else []
    output = (git(root, "--literal-pathspecs", "ls-tree", "-r", "-z", "--full-tree", commit, *scope, binary=True)
              if scope else git(root, "ls-tree", "-r", "-z", "--full-tree", commit, binary=True))
    if output and not output.endswith(b"\0"):
        raise VitrError("Invalid historical path metadata")
    return _entries(output)


def ancestor_order(output: str, candidate: str) -> list[str]:
    """Proper ancestors by shortest parent distance, then full SHA, independent of log order."""
    parents = {}
    for line in output.splitlines():
        values = line.split()
        if not values or any(not HEX40.fullmatch(value) for value in values):
            raise VitrError("Invalid committed ancestor graph")
        parents[values[0]] = values[1:]
    if candidate not in parents:
        raise VitrError("Captured candidate is missing from its ancestor graph")
    seen, frontier, ordered = {candidate}, {candidate}, []
    while frontier:
        following = {parent for child in frontier for parent in parents.get(child, [])} - seen
        ordered.extend(sorted(following))
        seen.update(following)
        frontier = following
    return ordered


HISTORY_GRAPH_BYTES = 16 * 1024 * 1024
HISTORY_COMMITS = 100000
HISTORY_PATH_BYTES = 64 * 1024
HISTORY_BLOB_BYTES = 8 * 1024 * 1024
HISTORY_STDERR_BYTES = 64 * 1024


def _bounded_process(command: list[str], limit: int) -> bytes:
    """Drain both pipes with bounded retention; always reap this exact owned child."""
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
        buffers = {process.stdout: bytearray(), process.stderr: bytearray()}
        with selectors.DefaultSelector() as selector:
            for pipe in buffers:
                selector.register(pipe, selectors.EVENT_READ)
            try:
                while selector.get_map():
                    for key, _ in selector.select():
                        pipe = key.fileobj
                        chunk = os.read(pipe.fileno(), 64 * 1024)
                        if not chunk:
                            selector.unregister(pipe)
                            continue
                        maximum = limit if pipe is process.stdout else HISTORY_STDERR_BYTES
                        if len(buffers[pipe]) + len(chunk) > maximum:
                            raise VitrError("Historical Git output exceeded its " +
                                            ("stdout" if pipe is process.stdout else "stderr") + " limit")
                        buffers[pipe].extend(chunk)
                if process.wait() != 0:
                    raise VitrError("Historical Git command failed")
                return bytes(buffers[process.stdout])
            finally:
                if process.poll() is None:
                    process.kill()
                process.wait()


def _historical_git(root: Path, *args: str, limit: int) -> bytes:
    return _bounded_process(["git", "--literal-pathspecs", "-C", str(root), *args], limit)


def ancestor_commits(root: Path, candidate: str, bounded: bool = False) -> list[str]:
    if not bounded:
        return ancestor_order(git(root, "rev-list", "--parents", candidate), candidate)
    output = _historical_git(root, "rev-list", "--parents", candidate, limit=HISTORY_GRAPH_BYTES)
    if output.count(b"\n") > HISTORY_COMMITS:
        raise VitrError("Historical ancestor count exceeded its limit")
    try:
        return ancestor_order(output.decode("ascii"), candidate)
    except UnicodeError as error:
        raise VitrError("Invalid historical ancestor graph") from error


def directory_commits(root: Path, candidate: str, directory: str) -> set[str]:
    """The ancestors of `candidate` whose tree at `directory` differs from a parent's, roots included.

    Every ancestor's tree at `directory` equals the tree of one of these commits, so a reader of
    that directory's committed documents visits only them."""
    pathspec = directory.rstrip("/") or "."
    output = _historical_git(root, "log", "--full-history", "--format=%H", candidate, "--", pathspec,
                             limit=HISTORY_GRAPH_BYTES)
    if output.count(b"\n") > HISTORY_COMMITS:
        raise VitrError("Historical ancestor count exceeded its limit")
    try:
        found = output.decode("ascii").split()
    except UnicodeError as error:
        raise VitrError("Invalid historical ancestor graph") from error
    if not all(HEX40.fullmatch(value) for value in found):
        raise VitrError("Invalid historical ancestor graph")
    return set(found)


def historical_blob(root: Path, commit: str, path: str) -> str | None:
    """One literal path only: an absent path is empty successful metadata."""
    output = _historical_git(root, "ls-tree", "-z", "--full-tree", commit, "--", path,
                             limit=HISTORY_PATH_BYTES)
    try:
        if output and not output.endswith(b"\0"):
            raise ValueError("unterminated metadata")
        entries = _entries(output)
        return regular_blob(entries, path)
    except (ValueError, UnicodeError) as error:
        raise VitrError("Invalid historical path metadata") from error


def regular_blob(entries: list[tuple[str, str, str, str]], path: str) -> str | None:
    """Validate one literal path's captured metadata without reading Git again."""
    if sum(len(f"{mode} {kind} {blob}\t{name}\0".encode("utf-8"))
           for mode, kind, blob, name in entries) > HISTORY_PATH_BYTES:
        raise VitrError("Historical Git output exceeded its stdout limit")
    try:
        if not entries:
            return None
        if len(entries) != 1:
            raise ValueError("multiple path entries")
        mode, kind, blob, name = entries[0]
        if name != path or kind != "blob" or not HEX40.fullmatch(blob) or not re.fullmatch("[0-7]{6}", mode):
            raise ValueError("invalid path entry")
        if mode not in ("100644", "100755"):
            return None
        return blob
    except (ValueError, UnicodeError) as error:
        raise VitrError("Invalid historical path metadata") from error


def historical_content(root: Path, blob: str) -> bytes:
    return _historical_git(root, "cat-file", "blob", blob, limit=HISTORY_BLOB_BYTES)


class HistoricalPredecessors:
    """Lazy ancestry plus one transient decoded document, independent of source-tree size."""
    def __init__(self, root: Path, candidate: str):
        self.root, self.candidate = root, candidate
        self.ancestors = None

    def __call__(self, path: str, seal: str):
        if self.ancestors is None:
            self.ancestors = ancestor_commits(self.root, self.candidate, bounded=True)
        previous_blob, document = None, None
        for at in self.ancestors:
            blob = historical_blob(self.root, at, path)
            if blob is None:
                continue
            if blob != previous_blob:
                # Release the previous decoded body before reading the next blob.
                document = None
                previous_blob = blob
                try:
                    document = json.loads(historical_content(self.root, blob))
                except ValueError:
                    document = None
            if isinstance(document, dict) and document.get("seal") == seal:
                return document, at
        return None


def tree(root: Path, commit: str) -> dict[str, str]:
    """Map every file path in `commit` to its blob id."""
    return {path: blob for _mode, kind, blob, path in tree_entries(root, commit) if kind == "blob"}


def tree_entries(root: Path, commit: str, directory: str | None = None) -> list[tuple[str, str, str, str]]:
    """Committed mode/kind/object/path facts, read once by each metadata consumer; with
    `directory`, only the entries under it."""
    return _listing(root, commit, directory)


def show(root: Path, commit: str, path: str) -> bytes:
    return git(root, "show", f"{commit}:{path}", binary=True)


def diff(root: Path, base: str, commit: str, paths: list[str], limit: int | None = None) -> str:
    """The diff of `paths` from `base` to `commit`; with `limit`, at most `limit` bytes of it.

    A limited read stops git once it has the bytes, so a diff of large generated files never
    has to fit in memory whole.
    """
    if not paths:
        return ""
    args = ("diff", "--no-color", "--no-ext-diff", base, commit, "--", *paths)
    if limit is None:
        return git(root, *args)
    if limit <= 0:
        return ""
    process = subprocess.Popen(["git", "-C", str(root), *args], stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE)
    chunks, size = [], 0
    try:
        while size < limit:
            chunk = process.stdout.read(min(65536, limit - size))
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
        truncated = size >= limit and process.poll() is None
    finally:
        process.stdout.close()
        if process.poll() is None:
            process.kill()
        stderr = process.stderr.read()
        process.stderr.close()
        process.wait()
    if not truncated and process.returncode != 0:
        raise VitrError(f"git {' '.join(args)} failed: {stderr.decode(errors='replace').strip()}")
    return b"".join(chunks).decode("utf-8", errors="ignore")


def export(root: Path, commit: str, destination: Path) -> None:
    """Write the files of `commit` to `destination`, for the reviewer to read.

    The copy is written file by file, like the test candidate copy, holding at
    most one batch of file contents in memory (the path listing stays).
    """
    materialize(root, commit, destination)


def _blob_id(path: Path) -> str:
    digest = hashlib.sha1(b"blob %d\0" % path.stat().st_size)
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def materialize(root: Path, commit: str, destination: Path) -> None:
    """Write exactly the files of `commit` to `destination`, a plain directory.

    A working-tree file whose content hashes to the committed blob is copied
    (a copy-on-write clone where the filesystem supports it); every other file
    (uncommitted, deleted, a symbolic link) is written from the project's
    object store. Uncommitted content never enters `destination`.
    """
    write_entries(_listing(root, commit), root, destination, lambda blobs: _read_blobs(root, blobs))


READ_BATCH = 16  # object-store blobs read per batch when writing a copy


def write_entries(entries: list[tuple[str, str, str, str]], root: Path, destination: Path,
                  read: Callable[[list[str]], dict[str, bytes]]) -> None:
    """Write ls-tree `entries` to `destination`, copying matching working-tree files from `root`
    and taking every other blob's content from `read(blob ids)`."""
    destination.mkdir(parents=True, exist_ok=True)
    from_store: list[tuple[Path, str, str]] = []
    for mode, kind, blob, relative in entries:
        target = destination / relative
        if kind == "commit":
            target.mkdir(parents=True, exist_ok=True)  # a submodule entry: an empty, uninitialized directory
            continue
        if kind != "blob":
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        source = root / relative
        if mode != "120000" and source.is_file() and not source.is_symlink():
            try:
                shutil.copyfile(source, target)
                if _blob_id(target) == blob:
                    if mode == "100755":
                        target.chmod(0o755)
                    continue
            except OSError:
                pass
            target.unlink(missing_ok=True)
        from_store.append((target, blob, mode))
    blobs = sorted({blob for _, blob, _ in from_store})
    by_blob: dict[str, list[tuple[Path, str]]] = {}
    for target, blob, mode in from_store:
        by_blob.setdefault(blob, []).append((target, mode))
    # Read and write one bounded batch at a time: file contents in memory stay at one batch.
    for start in range(0, len(blobs), READ_BATCH):
        batch = blobs[start:start + READ_BATCH]
        contents = read(batch)
        for blob in batch:
            for target, mode in by_blob[blob]:
                if mode == "120000":
                    os.symlink(contents[blob].decode("utf-8"), target)
                else:
                    target.write_bytes(contents[blob])
                    if mode == "100755":
                        target.chmod(0o755)
        del contents


def _read_blobs(root: Path, blobs: list[str]) -> dict[str, bytes]:
    request = "".join(f"{blob}\n" for blob in blobs).encode()
    done = subprocess.run(["git", "-C", str(root), "cat-file", "--batch"], input=request, capture_output=True)
    if done.returncode != 0:
        raise VitrError(f"git cat-file --batch failed: {done.stderr.decode(errors='replace').strip()}")
    output, offset, contents = done.stdout, 0, {}
    for blob in blobs:
        header_end = output.index(b"\n", offset)
        oid, kind, size = output[offset:header_end].decode().split(" ")
        if oid != blob or kind != "blob":
            raise VitrError(f"git cat-file returned {oid} {kind} for {blob}")
        start = header_end + 1
        contents[blob] = output[start:start + int(size)]
        offset = start + int(size) + 1
    return contents


GIT_REDIRECTS = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY",
                 "GIT_ALTERNATE_OBJECT_DIRECTORIES")


def candidate_environment(root: Path, commit: str, work_tree: Path, index: Path) -> dict[str, str]:
    """Write `index`, a Git index file of `commit` refreshed against `work_tree`, and return the
    Git environment under which Git commands see `work_tree` as the commit in the project's one
    repository: its Git directory, `work_tree` as the work tree and `index` as the index, plus
    absolute forms of the caller's `GIT_COMMON_DIR`, `GIT_OBJECT_DIRECTORY` and
    `GIT_ALTERNATE_OBJECT_DIRECTORIES` when it sets them.

    The project's repository is read as the caller's environment names it. Only `index` is
    written: the project's refs, HEAD, index, configuration and objects stay as they were."""
    environment = {"GIT_DIR": git(root, "rev-parse", "--absolute-git-dir").strip(),
                   "GIT_WORK_TREE": str(work_tree), "GIT_INDEX_FILE": str(index)}
    if os.environ.get("GIT_COMMON_DIR"):
        environment["GIT_COMMON_DIR"] = git(root, "rev-parse", "--path-format=absolute", "--git-common-dir").strip()
    if os.environ.get("GIT_OBJECT_DIRECTORY"):
        environment["GIT_OBJECT_DIRECTORY"] = git(root, "rev-parse", "--path-format=absolute",
                                                  "--git-path", "objects").strip()
    if os.environ.get("GIT_ALTERNATE_OBJECT_DIRECTORIES"):
        # Relative entries name directories from `root`, where Vitr's own Git commands start.
        environment["GIT_ALTERNATE_OBJECT_DIRECTORIES"] = os.pathsep.join(
            os.path.normpath(os.path.join(root, p)) for p in os.environ["GIT_ALTERNATE_OBJECT_DIRECTORIES"].split(os.pathsep) if p)
    run_env = {**os.environ, **environment}
    # These index settings would place files in the project's Git directory; the candidate index needs neither.
    settings = ("-c", "core.splitIndex=false", "-c", "core.fsmonitor=false")
    for args in (("read-tree", commit), ("update-index", "-q", "--refresh")):
        done = subprocess.run(["git", "-C", str(work_tree), *settings, *args], capture_output=True, text=True, env=run_env)
        if done.returncode != 0:
            raise VitrError(f"git {' '.join(args)} failed for the candidate index: {done.stderr.strip()}")
    return environment


def execution_source_inputs(root: Path, commit: str, files: Path, index: Path,
                            environment: dict[str, str]) -> dict[str, Any]:
    """Validate the actual materialized tree and dedicated index before native code runs."""
    entries = tree_entries(root, commit)
    expected, gitlinks = {}, {}
    files = files.resolve(strict=True)
    for mode, kind, blob, relative in entries:
        path = Path(relative)
        if ((kind, mode) not in (("blob", "100644"), ("blob", "100755"), ("blob", "120000"), ("commit", "160000"))
                or not HEX40.fullmatch(blob) or not path.parts or path.is_absolute()
                or any(part in (".", "..") for part in path.parts) or relative in expected):
            raise VitrError("Invalid execution source tree")
        target = files / path
        if any(parent.is_symlink() for parent in target.parents if parent != files and files in parent.parents):
            raise VitrError("Execution source parent changed")
        info = target.lstat()
        if kind == "commit":
            # Existing materialization represents a gitlink by an empty directory.
            # Its commit OID belongs to another repository and need not be local.
            if not stat.S_ISDIR(info.st_mode) or any(target.iterdir()):
                raise VitrError("Execution source gitlink materialization changed")
            gitlinks[relative] = info
            expected[relative] = (mode, blob)
            continue
        if mode == "120000":
            if not stat.S_ISLNK(info.st_mode):
                raise VitrError("Execution source type changed")
            raw = os.fsencode(os.readlink(target))
            actual = hashlib.sha1(b"blob %d\0" % len(raw) + raw).hexdigest()
        else:
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or bool(info.st_mode & stat.S_IXUSR) != (mode == "100755")):
                raise VitrError("Execution source type or mode changed")
            digest = hashlib.sha1(b"blob %d\0" % info.st_size)
            descriptor = os.open(target, os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(descriptor, "rb") as stream:
                before = os.fstat(stream.fileno())
                if (before.st_dev, before.st_ino) != (info.st_dev, info.st_ino):
                    raise VitrError("Execution source identity changed")
                for chunk in iter(lambda: stream.read(65536), b""):
                    digest.update(chunk)
                after = os.fstat(stream.fileno())
            if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                raise VitrError("Execution source changed during capture")
            actual = digest.hexdigest()
        final = target.lstat()
        if (final.st_dev, final.st_ino, final.st_mode, final.st_size, final.st_mtime_ns, final.st_ctime_ns) != (
                info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns):
            raise VitrError("Execution source identity changed during capture")
        if actual != blob:
            raise VitrError("Execution source bytes changed")
        expected[relative] = (mode, blob)
    present = {p.relative_to(files).as_posix() for p in files.rglob("*") if p.is_symlink() or p.is_file()}
    if present != set(expected) - set(gitlinks):
        raise VitrError("Execution source file set changed")
    for relative, before in gitlinks.items():
        target = files / relative
        after = target.lstat()
        if (not stat.S_ISDIR(after.st_mode) or any(target.iterdir())
                or (before.st_dev, before.st_ino, before.st_mode, before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                    after.st_dev, after.st_ino, after.st_mode, after.st_size, after.st_mtime_ns, after.st_ctime_ns)):
            raise VitrError("Execution source gitlink identity changed")
    info = index.lstat()
    if index.is_symlink() or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise VitrError("Invalid execution source index")
    index_before = index.read_bytes()
    result = subprocess.run(["git", "-C", str(files), "ls-files", "--stage", "-z"],
                            env={**os.environ, **environment}, capture_output=True)
    if result.returncode or (result.stdout and not result.stdout.endswith(b"\0")):
        raise VitrError("Cannot read execution source index")
    indexed = {}
    for item in result.stdout.split(b"\0"):
        if not item:
            continue
        meta, relative = item.split(b"\t", 1)
        mode, blob, stage = meta.decode("ascii").split(" ")
        name = relative.decode("utf-8")
        if stage != "0" or name in indexed:
            raise VitrError("Invalid execution source index entry")
        indexed[name] = (mode, blob)
    final = index.lstat()
    if (indexed != expected or index.read_bytes() != index_before
            or (final.st_dev, final.st_ino, final.st_mode, final.st_nlink, final.st_size, final.st_mtime_ns, final.st_ctime_ns) != (
                info.st_dev, info.st_ino, info.st_mode, info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns)):
        raise VitrError("Execution source index changed")
    tree_id = git(root, "rev-parse", commit + "^{tree}").strip()
    if not HEX40.fullmatch(tree_id):
        raise VitrError("Invalid execution source tree identity")
    return {"tree": tree_id, "index": {"path": str(index.resolve()),
            "sha256": hashlib.sha256(index_before).hexdigest()}}


def repository_paths(root: Path) -> list[Path]:
    """The project's root and every directory its Git repository keeps state in: the Git
    directory, the common directory and the object directories, as the caller's environment names them."""
    paths = [Path(root).resolve()]
    for args in (("--absolute-git-dir",), ("--path-format=absolute", "--git-common-dir"),
                 ("--path-format=absolute", "--git-path", "objects")):
        paths.append(Path(git(root, "rev-parse", *args).strip()).resolve())
    for entry in os.environ.get("GIT_ALTERNATE_OBJECT_DIRECTORIES", "").split(os.pathsep):
        if entry:
            paths.append(Path(os.path.join(root, entry)).resolve())
    # Every object directory Git reaches through alternates, nested ones included.
    pending = [path for path in paths[3:]]
    seen: set[Path] = set()
    while pending:
        objects = pending.pop()
        if objects in seen:
            continue
        seen.add(objects)
        alternates = objects / "info" / "alternates"
        if alternates.is_file():
            for line in alternates.read_text(encoding="utf-8").splitlines():
                if line.strip() and not line.startswith("#"):
                    found = Path(os.path.join(objects, line.strip())).resolve()
                    paths.append(found)
                    pending.append(found)
    return sorted({path for path in paths if path.exists()})


def confine(root: Path, writable: Path, call: Callable[[], Any], *, additional_read_only=(), writable_only=False, protected_directories=(), immutable_files=()) -> Any:
    """Run `call` in a forked child where the project's repository can only be read.

    The project's root, Git directory, common directory and object directories are read-only in
    the child; `writable` (the candidate's run directory) stays writable, as does everything outside
    the project. Linux confines the child with unprivileged user and mount namespaces, macOS with a
    sandbox profile that denies writes; elsewhere, or when the confinement cannot be set up, the
    call does not run and a VitrError says why. The call's return value, or the exception it
    raised, comes back to the caller."""
    read_only = [*repository_paths(root), *map(Path, additional_read_only)]
    writable = Path(writable).resolve()
    if sys.platform.startswith("linux"):
        apply = _linux_confinement
    elif sys.platform == "darwin":
        if immutable_files:
            apply = lambda paths, run: _darwin_confinement(paths, run, writable_only=writable_only,
                protected_directories=protected_directories, immutable_files=immutable_files)
        elif writable_only:
            apply = lambda paths, run: _darwin_confinement(paths, run, writable_only=True,
                protected_directories=protected_directories)
        else:
            apply = _darwin_confinement
    else:
        raise VitrError(f"Candidate tests need a confinement Vitr supports (Linux or macOS), not {sys.platform}")
    reader, writer = os.pipe()
    sys.stdout.flush()
    sys.stderr.flush()
    pid = os.fork()
    if pid == 0:  # the child
        status = 0
        try:
            os.close(reader)
            try:
                apply(read_only, writable)
            except Exception as error:  # noqa: BLE001 - reported to the parent as a confinement failure
                outcome = ("confinement", f"{type(error).__name__}: {error}")
            else:
                try:
                    outcome = ("value", call())
                except BaseException as error:  # noqa: BLE001 - the parent re-raises it
                    outcome = ("raised", error)
            try:
                payload = pickle.dumps(outcome)
            except Exception as error:  # noqa: BLE001
                payload = pickle.dumps(("raised", VitrError(f"Candidate result could not be returned: {error!r}")))
            with os.fdopen(writer, "wb") as stream:
                stream.write(payload)
        except BaseException:  # noqa: BLE001
            status = 70
        finally:
            os._exit(status)
    os.close(writer)
    with os.fdopen(reader, "rb") as stream:
        payload = stream.read()
    _, wait_status = os.waitpid(pid, 0)
    if not payload:
        raise VitrError(f"The confined candidate run ended without a result (wait status {wait_status})")
    try:
        kind, value = pickle.loads(payload)
    except Exception as error:  # noqa: BLE001 - a result the caller cannot read is an incomplete run
        raise VitrError(f"The confined candidate run's result could not be read: {type(error).__name__}: {error}") from error
    if kind == "confinement":
        raise VitrError(f"Candidate tests cannot run read-only against the project's repository: {value}")
    if kind == "raised":
        raise value
    return value


_CLONE_NEWNS, _CLONE_NEWUSER = 0x00020000, 0x10000000
_MS_RDONLY, _MS_REMOUNT, _MS_BIND, _MS_REC, _MS_PRIVATE = 1, 32, 4096, 16384, 1 << 18
# Flags a remount inside a user namespace must keep as the mount already has them.
_MS_KEPT = {"nosuid": 2, "nodev": 4, "noexec": 8, "noatime": 1024, "nodiratime": 2048,
            "relatime": 1 << 21, "strictatime": 1 << 24}


def _mounts() -> list[tuple[str, set[str]]]:
    """(mount point, per-mount options) of the calling process's mounts, in mount order."""
    rows = []
    with open("/proc/self/mountinfo", encoding="utf-8") as stream:
        for line in stream:
            fields = line.split()
            point = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), fields[4])
            rows.append((point, set(fields[5].split(","))))
    return rows


def _under(point: str, top: Path) -> bool:
    return point == str(top) or point.startswith(str(top).rstrip("/") + "/")


def _linux_confinement(read_only: list[Path], writable: Path) -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    libc.mount.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_ulong, ctypes.c_void_p)

    def mount(source: str | None, target: str, flags: int) -> None:
        if libc.mount(source.encode() if source else None, target.encode(), None, flags, None) != 0:
            number = ctypes.get_errno()
            raise OSError(number, f"mount {target}: {os.strerror(number)}")

    def read_only_below(top: Path) -> None:
        for point, options in _mounts():
            if _under(point, top):
                flags = sum(flag for name, flag in _MS_KEPT.items() if name in options)
                mount(None, point, _MS_REMOUNT | _MS_BIND | flags | _MS_RDONLY)

    uid, gid = os.geteuid(), os.getegid()
    if libc.unshare(_CLONE_NEWUSER | _CLONE_NEWNS) != 0:
        number = ctypes.get_errno()
        raise OSError(number, f"unshare: {os.strerror(number)}")
    for name, text in (("setgroups", "deny"), ("uid_map", f"{uid} {uid} 1"), ("gid_map", f"{gid} {gid} 1")):
        with open(f"/proc/self/{name}", "w", encoding="ascii") as stream:
            stream.write(text)
    mount(None, "/", _MS_REC | _MS_PRIVATE)
    original = {point: "rw" in options for point, options in _mounts()}

    def was_writable(point: str) -> bool:
        """Whether the mount that covered `point` before confinement was writable."""
        owner = max((p for p in original if _under(point, Path(p))), key=len, default="/")
        return original.get(owner, False)

    for path in read_only:
        mount(str(path), str(path), _MS_BIND | _MS_REC)
        read_only_below(path)
    # The writable directory's own mounts become writable again, unless they were read-only already.
    mount(str(writable), str(writable), _MS_BIND | _MS_REC)
    for point, options in _mounts():
        if _under(point, writable) and was_writable(point):
            flags = sum(flag for name, flag in _MS_KEPT.items() if name in options)
            mount(None, point, _MS_REMOUNT | _MS_BIND | flags)


def _sandbox_path(path: Path) -> str:
    return '"' + os.path.realpath(path).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _darwin_confinement(read_only: list[Path], writable: Path, *, writable_only=False, protected_directories=(), immutable_files=()) -> None:
    profile = ("(version 1)\n(allow default)\n(deny file-write* "
               + " ".join(f"(subpath {_sandbox_path(path)})" for path in read_only)
               + f")\n(allow file-write* (subpath {_sandbox_path(writable)}))\n")
    if writable_only:
        # The global rule already protects repository/runtime paths outside RUN.
        # Repeating a repository ancestor after the RUN allow would deny RUN too.
        nested = [path for path in read_only if path == writable or writable in path.parents]
        profile = ("(version 1)\n(allow default)\n(deny file-write*)\n"
            + f"(allow file-write* (subpath {_sandbox_path(writable)}) (literal \"/dev/null\"))\n")
        if nested:
            profile += ("(deny file-write* "
                + " ".join(f"(subpath {_sandbox_path(path)})" for path in nested) + ")\n")
    if writable_only:
        protected = {writable, *map(Path, protected_directories)}
        for root in read_only:
            if writable in root.parents:
                protected.update(p for p in root.parents if p == writable or writable in p.parents)
        profile += ("(deny file-write-unlink file-write-mode file-write-owner file-write-flags "
            + " ".join(f"(literal {_sandbox_path(p)})" for p in sorted(protected)) + ")\n")
    if immutable_files:
        # These original single-link inodes have no construction writer. Deny both
        # namespace aliases and vnode mutation, independently of the writable RUN rule.
        profile += ("(deny file-write* file-link "
            + " ".join(f"(literal {_sandbox_path(p)})" for p in immutable_files) + ")\n")
        profile += ("(deny file-write-unlink file-write-mode file-write-owner file-write-flags "
            + " ".join(f"(literal {_sandbox_path(p)})" for p in protected_directories) + ")\n")
    library = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
    library.sandbox_init.argtypes = (ctypes.c_char_p, ctypes.c_uint64, ctypes.POINTER(ctypes.c_char_p))
    error = ctypes.c_char_p()
    if library.sandbox_init(profile.encode(), 0, ctypes.byref(error)) != 0:
        raise OSError(f"sandbox_init: {(error.value or b'').decode(errors='replace')}")


def listed(root: Path) -> list[str]:
    """The project's tracked paths and its untracked paths that are not ignored."""
    output = git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard", binary=True)
    return [raw.decode("utf-8") for raw in output.split(b"\0") if raw]


def uncommitted(root: Path, include: tuple[str, ...], exclude: tuple[str, ...]) -> list[str]:
    """The `[code]` paths that are modified, staged, deleted or untracked in the working tree, sorted."""
    status = git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all", binary=True)
    return sorted(p for p in _status_paths(status) if matches(p, include) and not matches(p, exclude))


def _status_paths(status: bytes) -> set[str]:
    """Every path `git status --porcelain=v1 -z` names, both sides of a rename or copy included."""
    paths, entries = set(), status.split(b"\0")
    index = 0
    while index < len(entries):
        entry = entries[index].decode("utf-8")
        index += 1
        if not entry:
            continue
        paths.add(entry[3:])
        if entry[0] in "RC":
            paths.add(entries[index].decode("utf-8"))
            index += 1
    return paths


@lru_cache(maxsize=256)
def _pattern(glob: str) -> re.Pattern[str]:
    out, index = [], 0
    while index < len(glob):
        if glob.startswith("**/", index):
            out.append("(?:.*/)?")
            index += 3
        elif glob.startswith("**", index):
            out.append(".*")
            index += 2
        elif glob[index] == "*":
            out.append("[^/]*")
            index += 1
        elif glob[index] == "?":
            out.append("[^/]")
            index += 1
        else:
            out.append(re.escape(glob[index]))
            index += 1
    return re.compile("".join(out) + r"\Z")


def matches(path: str, globs: tuple[str, ...]) -> bool:
    return any(_pattern(glob).match(path) for glob in globs)


def code_paths(files: dict[str, str], include: tuple[str, ...], exclude: tuple[str, ...]) -> dict[str, str]:
    """Keep the files the project classifies as code."""
    return {path: blob for path, blob in files.items() if matches(path, include) and not matches(path, exclude)}


def code_digest(code: dict[str, str]) -> str:
    """Digest of the candidate's code: every code path and its content identity."""
    lines = "".join(f"{path}\0{blob}\n" for path, blob in sorted(code.items()))
    return sha256("vitr-code/1\0", lines)
