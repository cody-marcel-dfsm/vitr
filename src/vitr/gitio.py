"""Reading a candidate commit from Git without touching the working tree."""

from __future__ import annotations

import re
import subprocess
import tarfile
import io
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
