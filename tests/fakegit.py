"""An in-process fake of the repository functions in `vitr.gitio`.

A `Repository` holds a project's commits in memory; its working tree is a plain directory. While
`install()` is active, each `gitio` repository function serves the roots a `Repository` holds and
passes every other root to the real function. No test creates a Git repository.
"""

from __future__ import annotations

import difflib
import fnmatch
import hashlib
import os
import stat
import struct
from pathlib import Path
from unittest import mock

from vitr import gitio
from vitr.errors import VitrError

_REAL = {name: getattr(gitio, name) for name in
         ("resolve", "exists", "tree", "tree_entries", "execution_source_inputs", "show", "diff", "export", "materialize", "candidate_environment",
          "confine", "uncommitted", "listed", "ancestor_commits",
          "own_commits", "historical_blob", "historical_content")}
_REPOSITORIES: dict[Path, "Repository"] = {}

Entry = tuple[str, bytes]  # (mode, content); a symbolic link's content is its target


def blob_id(content: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(content) + content).hexdigest()


def entry_id(mode, content):
    if mode == '160000':
        value = content.decode('ascii')
        if not gitio.HEX40.fullmatch(value):
            raise VitrError('Invalid unit gitlink OID')
        return value
    return blob_id(content)


class Repository:
    def __init__(self, root: Path):
        self.root = Path(root).resolve()
        self.commits: dict[str, dict[str, Entry]] = {}
        self.order: list[str] = []
        self.parents: dict[str, list[str]] = {}
        self.messages: dict[str, str] = {}
        self.gitlinks: dict[str, str] = {}
        _REPOSITORIES[self.root] = self

    def close(self) -> None:
        _REPOSITORIES.pop(self.root, None)

    # Working tree -------------------------------------------------------

    def _ignored(self, relative: str) -> bool:
        parts = relative.split("/")
        for depth in range(len(parts)):
            ignore = self.root.joinpath(*parts[:depth], ".gitignore")
            if not ignore.is_file():
                continue
            rest = "/".join(parts[depth:])
            for pattern in ignore.read_text(encoding="utf-8").splitlines():
                pattern = pattern.strip().rstrip("/")
                if pattern and not pattern.startswith("#") and any(
                        fnmatch.fnmatchcase(candidate, pattern) for candidate in (rest, parts[depth], parts[-1])):
                    return True
        return False

    def _pruned(self, directory: str, tracked: set[str]) -> bool:
        """An ignored directory that holds no tracked path."""
        return self._ignored(directory) and not any(path.startswith(directory + "/") for path in tracked)

    def working(self) -> dict[str, Entry]:
        """The working tree's files that are tracked at HEAD or not ignored, as commit entries."""
        tracked = set(self.commits[self.head]) if self.order else set()
        files = {}
        for directory, names, filenames in os.walk(self.root):
            names.sort()
            for name in [*filenames, *(n for n in names if os.path.islink(os.path.join(directory, n)))]:
                path = Path(directory, name)
                relative = path.relative_to(self.root).as_posix()
                if relative not in tracked and self._ignored(relative):
                    continue
                if path.is_symlink():
                    files[relative] = ("120000", os.readlink(path).encode())
                else:
                    mode = "100755" if path.stat().st_mode & stat.S_IXUSR else "100644"
                    files[relative] = (mode, path.read_bytes())
            names[:] = [n for n in names if not os.path.islink(os.path.join(directory, n))
                        and not self._pruned(Path(directory, n).relative_to(self.root).as_posix(), tracked)]
        for relative, oid in self.gitlinks.items():
            target = self.root / relative
            if target.is_dir() and not target.is_symlink() and not any(target.iterdir()):
                files[relative] = ('160000', oid.encode('ascii'))
        return files

    def commit(self, message: str) -> str:
        files = self.working()
        parent = self.order[-1] if self.order else ""
        listing = "".join(f"{mode} {entry_id(mode, content)} {path}\n" for path, (mode, content) in sorted(files.items()))
        sha = hashlib.sha1(f"{parent}\n{len(self.order)}\n{message}\n{listing}".encode()).hexdigest()
        self.commits[sha] = files
        self.parents[sha] = [parent] if parent else []
        self.messages[sha] = message
        self.order.append(sha)
        return sha

    @property
    def head(self) -> str:
        return self.order[-1]

    # gitio's repository functions -----------------------------------------

    def resolve(self, revision: str) -> str:
        if revision == "HEAD" and self.order:
            return self.head
        if revision.startswith("HEAD~") and revision[5:].isdigit() and int(revision[5:]) < len(self.order):
            return self.order[-1 - int(revision[5:])]
        if revision in self.commits:
            return revision
        raise VitrError(f"{revision} is not a commit")

    def log(self, base: str, commit: str) -> str:
        """`gitio.SPECIFICATION_LOG` output for `base..commit` of this linear history, framed as Git
        frames it: `C<sha>`, the message, then a raw status token and the path for each change."""
        start, end = self.order.index(self.resolve(base)), self.order.index(self.resolve(commit))
        tokens = []
        for position in range(end, start, -1):
            sha, parent = self.order[position], self.files(self.order[position - 1])
            files = self.files(sha)
            tokens += [("\n" if tokens else "") + "C" + sha, self.messages[sha]]
            for index, path in enumerate(sorted(p for p in set(files) | set(parent) if files.get(p) != parent.get(p))):
                old, new = parent.get(path), files.get(path)
                status = "A" if old is None else "D" if new is None else "M"
                mode = lambda entry: entry[0] if entry else "000000"
                blob = lambda entry: blob_id(entry[1]) if entry else "0" * 40
                tokens += [("\n" if index == 0 else "") + f":{mode(old)} {mode(new)} {blob(old)} {blob(new)} {status}", path]
        return "".join(token + "\0" for token in tokens)

    def ancestor_commits(self, candidate, bounded=False):
        candidate = self.resolve(candidate)
        lines = [" ".join([sha, *self.parents.get(sha, [])]) for sha in self.order]
        return gitio.ancestor_order("\n".join(lines), candidate)

    def directory_commits(self, candidate, directory):
        """Ancestors whose files under `directory` differ from their parent's, roots included."""
        prefix = directory.rstrip("/") + "/" if directory.rstrip("/") else ""
        under = lambda files: {p: e for p, e in files.items() if p.startswith(prefix)}
        found = set()
        for sha in self.ancestor_commits(candidate):
            parents = self.parents.get(sha) or ([self.order[self.order.index(sha) - 1]]
                                                if self.order.index(sha) > 0 else [])
            mine = under(self.commits[sha])
            if not parents or any(under(self.commits[parent]) != mine for parent in parents):
                found.add(sha)
        return found

    def files(self, commit: str) -> dict[str, Entry]:
        if commit.endswith("^") and commit[:-1] in self.commits and self.order.index(commit[:-1]) > 0:
            commit = self.order[self.order.index(commit[:-1]) - 1]  # the first (only) parent
        if commit not in self.commits:
            raise VitrError(f"git ls-tree failed: {commit} is not a commit")
        return self.commits[commit]

    def tree(self, commit: str) -> dict[str, str]:
        return {path: entry_id(mode, content) for path, (mode, content) in self.files(commit).items() if mode != "160000"}

    def show(self, commit: str, path: str) -> bytes:
        files = self.files(commit)
        if path not in files:
            raise VitrError(f"git show {commit}:{path} failed: path does not exist")
        return files[path][1]

    def diff(self, base: str, commit: str, paths: list[str], limit: int | None = None) -> str:
        """The unified diff of `paths`; with `limit`, its first `limit` bytes, as the real reader stops."""
        whole = self._diff(base, commit, paths)
        return whole if limit is None else whole.encode()[:max(limit, 0)].decode("utf-8", errors="ignore")

    def _diff(self, base: str, commit: str, paths: list[str]) -> str:
        before, after = self.files(base), self.files(commit)
        out = []
        for path in sorted(set(paths)):
            old, new = before.get(path, ("", b""))[1], after.get(path, ("", b""))[1]
            if old == new:
                continue
            out.append(f"diff --git a/{path} b/{path}\n")
            out.extend(difflib.unified_diff(old.decode().splitlines(True), new.decode().splitlines(True),
                                            f"a/{path}" if path in before else "/dev/null",
                                            f"b/{path}" if path in after else "/dev/null"))
        return "".join(out)

    def write(self, commit: str, destination: Path) -> None:
        entries = [(mode, "commit" if mode == "160000" else "blob", entry_id(mode, content), path)
                   for path, (mode, content) in self.files(commit).items()]
        contents = {entry_id(mode, content): content for mode, content in self.files(commit).values() if mode != "160000"}
        gitio.write_entries(entries, self.root, Path(destination), lambda blobs: {b: contents[b] for b in blobs})

    def uncommitted(self, include, exclude) -> list[str]:
        committed, working = self.files(self.head), self.working()
        changed = {p for p in committed.keys() | working.keys() if committed.get(p) != working.get(p)}
        return sorted(p for p in changed if gitio.matches(p, include) and not gitio.matches(p, exclude))

    def listed(self) -> list[str]:
        return sorted(self.files(self.head).keys() | self.working().keys())


def _index_bytes(files):
    """A bounded real DIRC-v2 representation of this unit double's existing C1."""
    if len(files) > 100000:
        raise VitrError("Unit Git index exceeds fixture bound")
    body = bytearray(b'DIRC' + struct.pack('>II', 2, len(files)))
    for path, (mode, content) in sorted(files.items()):
        name = path.encode('utf-8')
        item = struct.pack('>10I20sH', 0, 0, 0, 0, 0, 0, int(mode, 8), 0, 0, len(content),
                           bytes.fromhex(entry_id(mode, content)), min(len(name), 4095)) + name + b'\0'
        body.extend(item + b'\0' * (-len(item) % 8))
    body.extend(hashlib.sha1(body).digest())
    return bytes(body)


def _tree_id(files):
    root = {}
    for path, (mode, content) in files.items():
        current = root
        parts = path.split('/')
        for part in parts[:-1]:
            current = current.setdefault(part, {})
        current[parts[-1]] = (mode, bytes.fromhex(entry_id(mode, content)))
    def tree(node):
        body = bytearray()
        for name in sorted(node, key=lambda name: (name + ('/' if isinstance(node[name], dict) else '')).encode()):
            child = node[name]
            mode, blob = ('40000', tree(child)) if isinstance(child, dict) else child
            body.extend(mode.encode() + b' ' + name.encode() + b'\0' + blob)
        return hashlib.sha1(b'tree %d\0' % len(body) + body).digest()
    return tree(root).hex()


def _candidate_environment(repository, commit, work_tree, index):
    index.write_bytes(_index_bytes(repository.files(commit)))
    return dict(GIT_DIR=str(repository.root / '.git'), GIT_WORK_TREE=str(work_tree.resolve()), GIT_INDEX_FILE=str(index.resolve()))


def _execution_source_inputs(repository, commit, files, index, environment):
    """Controlled unit facts only; no real native confinement or authority is asserted."""
    expected = repository.files(commit)
    for relative, (mode, content) in expected.items():
        target = files / relative
        if mode == '160000':
            if not target.is_dir() or target.is_symlink() or any(target.iterdir()):
                raise VitrError('Unit execution source gitlink changed')
            continue
        if mode == '120000':
            actual = os.fsencode(os.readlink(target)) if target.is_symlink() else None
        else:
            if target.is_symlink() or not target.is_file():
                raise VitrError('Unit execution source type changed')
            actual = target.read_bytes()
            if bool(target.stat().st_mode & stat.S_IXUSR) != (mode == '100755'):
                raise VitrError('Unit execution source mode changed')
        if actual != content:
            raise VitrError('Unit execution source bytes changed')
    present = {p.relative_to(files).as_posix() for p in files.rglob('*') if p.is_file() or p.is_symlink()}
    raw = _index_bytes(expected)
    blobs = {path for path, (mode, _) in expected.items() if mode != '160000'}
    if (present != blobs or index.is_symlink() or index.read_bytes() != raw
            or environment != dict(GIT_DIR=str(repository.root / '.git'), GIT_WORK_TREE=str(files.resolve()), GIT_INDEX_FILE=str(index.resolve()))):
        raise VitrError('Unit execution source index or environment changed')
    return {'tree': _tree_id(expected), 'index': {'path': str(index.resolve()), 'sha256': hashlib.sha256(raw).hexdigest()}}


def _confine(repository, writable, call, *, additional_read_only=(), writable_only=False,
             protected_directories=(), immutable_files=()):
    # Assert the call grammar; actual kernel confinement remains covered by real OS probes.
    assert type(writable_only) is bool
    assert all(Path(p).is_absolute() for p in (*additional_read_only, *protected_directories, *immutable_files))
    assert all(not Path(p).is_relative_to(writable) for p in immutable_files)
    assert all(any(Path(p).is_relative_to(parent) for parent in additional_read_only) for p in immutable_files)
    return call()


def _serve(name: str, method):
    def function(root, *args, **kwargs):
        repository = _REPOSITORIES.get(Path(root).resolve())
        if repository is None:
            return _REAL[name](root, *args, **kwargs)
        return method(repository, *args, **kwargs)
    return function


def install():
    """Patch `vitr.gitio` so the roots a `Repository` holds are served in process."""
    return mock.patch.multiple(gitio, **{
        "resolve": _serve("resolve", Repository.resolve),
        "exists": _serve("exists", lambda r, commit: commit in r.commits),
        "tree": _serve("tree", Repository.tree),
        "tree_entries": _serve("tree_entries", lambda r, commit, directory=None:
                               [(mode, "commit" if mode == "160000" else "blob", entry_id(mode, content), path)
                                for path, (mode, content) in r.files(commit).items()
                                if not directory or path.startswith(directory.rstrip("/") + "/")]),
        "show": _serve("show", Repository.show),
        "diff": _serve("diff", Repository.diff),
        "export": _serve("export", Repository.write),
        "materialize": _serve("materialize", Repository.write),
        "candidate_environment": _serve("candidate_environment", _candidate_environment),
        "execution_source_inputs": _serve("execution_source_inputs", _execution_source_inputs),
        # A sample project has no Git directory to protect; its candidate runs in process.
        "confine": _serve("confine", _confine),
        "uncommitted": _serve("uncommitted", Repository.uncommitted),
        "listed": _serve("listed", Repository.listed),
        "historical_blob": _serve("historical_blob", lambda r, commit, path:
                                  blob_id(r.files(commit)[path][1]) if path in r.files(commit) else None),
        "historical_content": _serve("historical_content", lambda r, blob:
                                     next(content for files in r.commits.values() for mode, content in files.values()
                                          if blob_id(content) == blob)),
        "ancestor_commits": _serve("ancestor_commits", Repository.ancestor_commits),
        "directory_commits": _serve("directory_commits", Repository.directory_commits),
        "own_commits": _serve("own_commits", lambda r, base, commit, path, include, exclude, ignore:
                              gitio.parse_own_commits(r.log(base, commit), path, include, exclude, ignore)),
    })


def adopt(root: Path) -> Repository:
    """A repository whose one commit is `root`'s working tree, for a test's child process."""
    repository = Repository(root)
    repository.commit("adopted")
    return repository
