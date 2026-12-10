"""`gitio` against Git itself, read-only, on the one repository Vitr's tests run from.

These tests pass in a plain checkout and in a candidate copy, which reaches the project's
repository through the runner's Git environment. They read that repository and create none.
"""

import os
import re
import subprocess
from pathlib import Path
from unittest import mock

import pytest

from vitr import gitio
from vitr.errors import VitrError

import fakegit

ROOT = Path(__file__).parents[1]
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"


def _git(directory, *args, env=None):
    return subprocess.run(["git", "-C", str(directory), *args], capture_output=True, text=True, check=True,
                          env=env).stdout


def _written(destination):
    return sorted(p.relative_to(destination).as_posix() for p in destination.rglob("*") if p.is_file() or p.is_symlink())


def _project_repository_state():
    """The project's refs, HEAD, configuration, index and Git directory listings."""
    git_dir = Path(gitio.git(ROOT, "rev-parse", "--absolute-git-dir").strip())
    common = Path(gitio.git(ROOT, "rev-parse", "--path-format=absolute", "--git-common-dir").strip())
    index = Path(gitio.git(ROOT, "rev-parse", "--path-format=absolute", "--git-path", "index").strip())
    return (gitio.git(ROOT, "for-each-ref"), (git_dir / "HEAD").read_bytes(), (common / "config").read_bytes(),
            index.read_bytes() if index.is_file() else None, gitio.git(ROOT, "count-objects"),
            sorted(os.listdir(git_dir)), sorted(os.listdir(common)))


def test_repository_functions_read_head(tmp_path):
    head = gitio.resolve(ROOT, "HEAD")
    assert gitio.HEX40.match(head)
    assert gitio.exists(ROOT, head) and not gitio.exists(ROOT, "0" * 40)
    with pytest.raises(VitrError):
        gitio.resolve(ROOT, "refs/heads/vitr-no-such-name")
    files = gitio.tree(ROOT, head)
    assert "src/vitr/gitio.py" in files and all(gitio.HEX40.match(blob) for blob in files.values())
    assert fakegit.blob_id(gitio.show(ROOT, head, "README.md")) == files["README.md"]
    gitio.export(ROOT, head, tmp_path / "export")
    assert _written(tmp_path / "export") == sorted(files)
    assert gitio.diff(ROOT, head, head, ["README.md"]) == ""
    assert "+# Vitr" in gitio.diff(ROOT, EMPTY_TREE, head, ["README.md"])
    listed = set(gitio.listed(ROOT))
    assert {path for path in files if (ROOT / path).is_file()} <= listed
    assert not [path for path in listed if path.startswith(".vitr/")]
    uncommitted = gitio.uncommitted(ROOT, ("src/**", "tests/**"), ())
    assert uncommitted == sorted(uncommitted)


def test_materialize_writes_the_head_commit_byte_exact(tmp_path):
    head = gitio.resolve(ROOT, "HEAD")
    files = gitio.tree(ROOT, head)
    gitio.materialize(ROOT, head, tmp_path / "copied")
    assert _written(tmp_path / "copied") == sorted(files), "exactly the commit's files, no .git"
    assert all(gitio._blob_id(tmp_path / "copied" / path) == blob for path, blob in files.items())
    with mock.patch.object(gitio, "_blob_id", return_value=""):
        gitio.materialize(ROOT, head, tmp_path / "from-git")
    assert _written(tmp_path / "from-git") == sorted(files)
    assert all((tmp_path / "from-git" / path).read_bytes() == (tmp_path / "copied" / path).read_bytes()
               for path in files)


def test_entries_are_written_with_their_modes(tmp_path):
    work, destination = tmp_path / "work", tmp_path / "copy"
    (work / "src").mkdir(parents=True)
    (work / "src/same.py").write_bytes(b"same\n")
    (work / "src/edited.py").write_bytes(b"edited\n")
    contents = {b"same\n", b"committed\n", b"#!/bin/sh\n", b"same.py"}
    blobs = {fakegit.blob_id(content): content for content in contents}
    entries = [("100644", "blob", fakegit.blob_id(b"same\n"), "src/same.py"),
               ("100644", "blob", fakegit.blob_id(b"committed\n"), "src/edited.py"),
               ("100755", "blob", fakegit.blob_id(b"#!/bin/sh\n"), "bin/run.sh"),
               ("120000", "blob", fakegit.blob_id(b"same.py"), "src/link.py"),
               ("160000", "commit", "1" * 40, "vendor/lib")]
    requested = []

    def read(ids):
        requested.append(ids)
        return {blob: blobs[blob] for blob in ids}

    gitio.write_entries(entries, work, destination, read)
    assert (destination / "src/same.py").read_bytes() == b"same\n"
    assert (destination / "src/edited.py").read_bytes() == b"committed\n"
    assert os.stat(destination / "bin/run.sh").st_mode & 0o100
    assert os.readlink(destination / "src/link.py") == "same.py"
    assert (destination / "vendor/lib").is_dir() and not any((destination / "vendor/lib").iterdir())
    assert fakegit.blob_id(b"same\n") not in requested[0], "a matching working-tree file is copied"
    assert not (destination / ".git").exists()


def test_candidate_environment_lists_the_commit_and_leaves_the_project_repository_unchanged(tmp_path):
    head = gitio.resolve(ROOT, "HEAD")
    files = tmp_path / "files"
    gitio.materialize(ROOT, head, files)
    before = _project_repository_state()
    environment = gitio.candidate_environment(ROOT, head, files, tmp_path / "index")
    assert set(environment) == {"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"} | (
        set(environment) & {"GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES"})
    assert all(os.path.isabs(value) for value in environment.values())
    assert environment["GIT_WORK_TREE"] == str(files) and environment["GIT_INDEX_FILE"] == str(tmp_path / "index")
    (files / "added-in-the-copy.txt").write_text("not committed\n")
    runner = {**os.environ, **environment}
    assert sorted(_git(files, "ls-files", "-z", env=runner).split("\0")[:-1]) == sorted(gitio.tree(ROOT, head))
    assert _git(files, "rev-parse", "HEAD", env=runner).strip() == head
    assert _git(files, "status", "--porcelain", "--untracked-files=no", env=runner) == ""
    assert _project_repository_state() == before, "the project's repository is unchanged"

    git_dir = environment["GIT_DIR"]
    objects = gitio.git(ROOT, "rev-parse", "--path-format=absolute", "--git-path", "objects").strip()
    index = gitio.git(ROOT, "rev-parse", "--path-format=absolute", "--git-path", "index").strip()
    caller = {"GIT_DIR": git_dir, "GIT_WORK_TREE": str(ROOT), "GIT_INDEX_FILE": index,
              "GIT_OBJECT_DIRECTORY": os.path.relpath(objects, ROOT)}
    with mock.patch.dict(os.environ, caller):
        redirected = gitio.candidate_environment(ROOT, head, files, tmp_path / "index-2")
    assert redirected["GIT_DIR"] == git_dir
    assert Path(redirected["GIT_OBJECT_DIRECTORY"]).resolve() == Path(objects).resolve()
    runner = {**os.environ, **caller, **redirected}
    assert sorted(_git(files, "ls-files", "-z", env=runner).split("\0")[:-1]) == sorted(gitio.tree(ROOT, head))
    assert _git(files, "status", "--porcelain", "--untracked-files=no", env=runner) == ""
    assert _project_repository_state() == before, "unchanged under a redirecting caller environment"


def test_status_and_listing_parsers():
    status = b"\x00".join([b" M src/a.py", b"M  src/b.py", b" D src/c.py", b"?? src/d.py", b"R  src/new.py",
                           b"src/old.py", b""])
    assert gitio._status_paths(status) == {"src/a.py", "src/b.py", "src/c.py", "src/d.py", "src/new.py", "src/old.py"}
    blob = "a" * 40
    listing = "\x00".join([f"100644 blob {blob}\tsrc/a.py", f"100755 blob {blob}\tbin/run sh",
                            f"120000 blob {blob}\tsrc/link.py", f"160000 commit {blob}\tvendor/lib", ""]).encode()
    assert gitio._entries(listing) == [("100644", "blob", blob, "src/a.py"), ("100755", "blob", blob, "bin/run sh"),
                                       ("120000", "blob", blob, "src/link.py"), ("160000", "commit", blob, "vendor/lib")]


def test_fake_conforms_to_git(tmp_path):
    head = gitio.resolve(ROOT, "HEAD")
    gitio.materialize(ROOT, head, tmp_path / "head")
    files = gitio.tree(ROOT, head)
    repository = fakegit.Repository(tmp_path / "head")
    try:
        fake = repository.commit("head")
        assert repository.tree(fake) == files
        assert all(repository.show(fake, path) == gitio.show(ROOT, head, path) for path in files)
        assert repository.diff(fake, fake, sorted(files)) == "" == gitio.diff(ROOT, head, head, sorted(files))
        assert repository.listed() == sorted(files), "a clean copy lists exactly the commit's paths"
        assert repository.uncommitted(("**",), ()) == []
        gitio.export(ROOT, head, tmp_path / "real-export")
        for name in ("fake-export", "fake-copy"):
            repository.write(fake, tmp_path / name)
            assert _written(tmp_path / name) == _written(tmp_path / "real-export") == sorted(files)
            assert all((tmp_path / name / path).read_bytes() == (tmp_path / "head" / path).read_bytes()
                       for path in files)
            assert all(os.stat(tmp_path / name / path).st_mode & 0o100 == os.stat(tmp_path / "head" / path).st_mode & 0o100
                       for path in files)
    finally:
        repository.close()
    repository = fakegit.Repository(tmp_path / "ignoring")
    try:
        (tmp_path / "ignoring").mkdir()
        (tmp_path / "ignoring/kept.log").write_text("tracked\n")
        repository.commit("tracked log")
        (tmp_path / "ignoring/.gitignore").write_text("*.log\n")
        (tmp_path / "ignoring/new.log").write_text("ignored\n")
        assert sorted(repository.tree(repository.commit("ignore logs"))) == [".gitignore", "kept.log"]
        assert repository.listed() == [".gitignore", "kept.log"]
    finally:
        repository.close()


def test_no_test_or_tool_creates_a_repository():
    words = {"in" + "it", "cl" + "one"}
    calls = [re.compile(r"\bgit\s+(" + "|".join(words) + r")\b"),
             re.compile(r"[\"'](" + "|".join(words) + r")[\"']\s*,\s*[\"']-"),
             re.compile(r"[\"']git[\"'][^\n]*[\"'](" + "|".join(words) + r")[\"']"),
             re.compile(r"[\"']work" + r"tree[\"']\s*,\s*[\"']add[\"']"),
             re.compile(r"\bwork" + r"tree\s+add\b")]
    found = [f"{path.relative_to(ROOT)}:{number}"
             for path in sorted([*(ROOT / "src").rglob("*.py"), *(ROOT / "tests").rglob("*.py")])
             for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
             if any(call.search(line) for call in calls)]
    assert found == []
