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


def tree(root: Path, commit: str) -> dict[str, str]:
    """Map every file path in `commit` to its blob id."""
    listing = git(root, "ls-tree", "-r", "-z", "--full-tree", commit, binary=True)
    files = {}
    for entry in listing.split(b"\0"):
        if not entry:
            continue
        meta, path = entry.split(b"\t", 1)
        _mode, kind, blob = meta.decode().split(" ")
        if kind == "blob":
            files[path.decode("utf-8")] = blob
    return files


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
    """Write exactly the files of `commit` to `destination`.

    A working-tree file whose content hashes to the committed blob is copied
    (a copy-on-write clone where the filesystem supports it); every other file
    (uncommitted, deleted, a symbolic link) is written from Git. Uncommitted
    content never enters `destination`.
    """
    listing = git(root, "ls-tree", "-r", "-z", "--full-tree", commit, binary=True)
    destination.mkdir(parents=True, exist_ok=True)
    from_git: list[tuple[Path, str, str]] = []
    for entry in listing.split(b"\0"):
        if not entry:
            continue
        meta, raw = entry.split(b"\t", 1)
        mode, kind, blob = meta.decode().split(" ")
        if kind != "blob":
            continue
        relative = raw.decode("utf-8")
        target = destination / relative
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
        from_git.append((target, blob, mode))
    if not from_git:
        return
    request = "".join(f"{blob}\n" for _, blob, _ in from_git).encode()
    done = subprocess.run(["git", "-C", str(root), "cat-file", "--batch"], input=request, capture_output=True)
    if done.returncode != 0:
        raise VitrError(f"git cat-file --batch failed: {done.stderr.decode(errors='replace').strip()}")
    output, offset = done.stdout, 0
    for target, blob, mode in from_git:
        header_end = output.index(b"\n", offset)
        oid, kind, size = output[offset:header_end].decode().split(" ")
        if oid != blob or kind != "blob":
            raise VitrError(f"git cat-file returned {oid} {kind} for {blob}")
        start = header_end + 1
        content = output[start:start + int(size)]
        offset = start + int(size) + 1
        if mode == "120000":
            os.symlink(content.decode("utf-8"), target)
        else:
            target.write_bytes(content)
            if mode == "100755":
                target.chmod(0o755)


def uncommitted(root: Path, include: tuple[str, ...], exclude: tuple[str, ...]) -> list[str]:
    """The `[code]` paths that are modified, staged, deleted or untracked in the working tree, sorted."""
    status = git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all", binary=True)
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
    return sorted(p for p in paths if matches(p, include) and not matches(p, exclude))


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
