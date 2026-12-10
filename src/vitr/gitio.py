"""Reading a candidate commit from Git without touching the working tree."""

from __future__ import annotations

import hashlib
import io
import os
import re
import shutil
import subprocess
import tarfile
from functools import lru_cache
from pathlib import Path
from typing import Callable

from .canonical import sha256
from .errors import VitrError

HEX40 = re.compile(r"^[0-9a-f]{40}$")


def git(root: Path, *args: str, binary: bool = False) -> str | bytes:
    done = subprocess.run(["git", "-C", str(root), *args], capture_output=True)
    if done.returncode != 0:
        raise VitrError(f"git {' '.join(args)} failed: {done.stderr.decode(errors='replace').strip()}")
    return done.stdout if binary else done.stdout.decode("utf-8")


def resolve(root: Path, revision: str) -> str:
    commit = git(root, "rev-parse", "--verify", "--quiet", f"{revision}^{{commit}}").strip()
    if not HEX40.match(commit):
        raise VitrError(f"{revision} is not a commit")
    return commit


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


def _listing(root: Path, commit: str) -> list[tuple[str, str, str, str]]:
    return _entries(git(root, "ls-tree", "-r", "-z", "--full-tree", commit, binary=True))


def tree(root: Path, commit: str) -> dict[str, str]:
    """Map every file path in `commit` to its blob id."""
    return {path: blob for _mode, kind, blob, path in _listing(root, commit) if kind == "blob"}


def show(root: Path, commit: str, path: str) -> bytes:
    return git(root, "show", f"{commit}:{path}", binary=True)


def diff(root: Path, base: str, commit: str, paths: list[str]) -> str:
    if not paths:
        return ""
    return git(root, "diff", "--no-color", "--no-ext-diff", base, commit, "--", *paths)


def export(root: Path, commit: str, destination: Path) -> None:
    """Write the files of `commit` to `destination`, for the reviewer to read."""
    archive = git(root, "archive", "--format=tar", commit, binary=True)
    destination.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(archive)) as bundle:
        bundle.extractall(destination, filter="data")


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
    if not from_store:
        return
    contents = read(sorted({blob for _, blob, _ in from_store}))
    for target, blob, mode in from_store:
        content = contents[blob]
        if mode == "120000":
            os.symlink(content.decode("utf-8"), target)
        else:
            target.write_bytes(content)
            if mode == "100755":
                target.chmod(0o755)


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
