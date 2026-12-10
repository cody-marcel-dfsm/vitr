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
        relative = raw.decode("utf-8")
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
        from_git.append((target, blob, mode))
    if from_git:
        _write_from_git(root, from_git)
    _git_view(root, commit, destination)


def _write_from_git(root: Path, from_git: list[tuple[Path, str, str]]) -> None:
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


GIT_REDIRECTS = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY",
                 "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE")


def _plain_environment() -> dict[str, str]:
    """The environment without the variables that redirect Git to another repository."""
    return {k: v for k, v in os.environ.items() if k not in GIT_REDIRECTS}


def _git_view(root: Path, commit: str, destination: Path) -> None:
    """Make `destination` a Git repository of `commit` sharing `root`'s objects, refs and remotes.

    Commands that read `root` keep the caller's environment; every command that builds the view
    runs without the redirecting variables, so nothing is written into `root`'s repository."""
    common = Path(git(root, "rev-parse", "--path-format=absolute", "--git-common-dir").strip())
    # The object directories the project's own Git commands read, in the caller's environment.
    stores = [git(root, "rev-parse", "--path-format=absolute", "--git-path", "objects").strip()]
    stores += [p for p in os.environ.get("GIT_ALTERNATE_OBJECT_DIRECTORIES", "").split(os.pathsep) if p]
    refs = git(root, "for-each-ref", "--format=%(objectname) %(refname)")
    branch = subprocess.run(["git", "-C", str(root), "symbolic-ref", "-q", "HEAD"], capture_output=True, text=True)
    remotes = subprocess.run(["git", "-C", str(root), "config", "--get-regexp", r"^remote\..*\.(url|fetch)$"],
                             capture_output=True, text=True).stdout

    def view(*args: str, stdin: str | None = None) -> None:
        done = subprocess.run(["git", "-C", str(destination), *args], input=stdin, capture_output=True, text=True,
                              env=_plain_environment())
        if done.returncode != 0:
            raise VitrError(f"git {' '.join(args)} failed in the candidate copy: {done.stderr.strip()}")

    view("init", "-q")
    alternates = destination / ".git" / "objects" / "info" / "alternates"
    alternates.parent.mkdir(parents=True, exist_ok=True)
    alternates.write_text("".join(f"{store}\n" for store in stores), encoding="utf-8")
    if (common / "shallow").is_file():
        shutil.copyfile(common / "shallow", destination / ".git" / "shallow")
    updates = "".join(f"update {name} {sha}\n" for sha, name in
                      (line.split(" ", 1) for line in refs.splitlines() if line))
    if updates:
        view("update-ref", "--stdin", stdin=updates)
    for line in remotes.splitlines():
        key, _, value = line.partition(" ")
        view("config", "--add", key, value)
    name = branch.stdout.strip() if branch.returncode == 0 else ""
    if name and git(root, "rev-parse", "--verify", "--quiet", name).strip() == commit:
        view("symbolic-ref", "HEAD", name)
    else:
        view("update-ref", "--no-deref", "HEAD", commit)
    view("read-tree", commit)
    view("update-index", "-q", "--refresh")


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
