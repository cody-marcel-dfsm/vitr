"""`gitio` against Git itself, read-only, on the one repository Vitr's tests run from.

These tests pass in a plain checkout and in a candidate copy, which reaches the project's
repository through the runner's Git environment. They read that repository and create none.
"""

import errno
import os
import re
import shutil
import subprocess
import sys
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
    assert fakegit.blob_id(gitio.show(ROOT, head, "src/vitr/gitio.py")) == files["src/vitr/gitio.py"]
    gitio.export(ROOT, head, tmp_path / "export")
    assert _written(tmp_path / "export") == sorted(files)
    assert gitio.diff(ROOT, head, head, ["src/vitr/gitio.py"]) == ""
    added = gitio.diff(ROOT, EMPTY_TREE, head, ["src/vitr/gitio.py"])
    assert "new file mode" in added and "+++ b/src/vitr/gitio.py" in added
    assert any(line.startswith("+") and not line.startswith("+++") for line in added.splitlines())
    listed = set(gitio.listed(ROOT))
    assert {path for path in files if (ROOT / path).is_file()} <= listed
    assert not [path for path in listed if path.startswith(".vitr/")]
    uncommitted = gitio.uncommitted(ROOT, ("src/**", "tests/**"), ())
    assert uncommitted == sorted(uncommitted)


def test_a_limited_diff_reads_at_most_its_limit_and_stops_git():
    head = gitio.resolve(ROOT, "HEAD")
    whole = gitio.diff(ROOT, EMPTY_TREE, head, ["src/vitr/gitio.py", "src/vitr/steps.py"])
    assert len(whole.encode()) > 4096
    part = gitio.diff(ROOT, EMPTY_TREE, head, ["src/vitr/gitio.py", "src/vitr/steps.py"], limit=4096)
    assert len(part.encode()) <= 4096 and whole.startswith(part)
    assert gitio.diff(ROOT, EMPTY_TREE, head, ["src/vitr/gitio.py"], limit=10 ** 9) == \
        gitio.diff(ROOT, EMPTY_TREE, head, ["src/vitr/gitio.py"])
    assert gitio.diff(ROOT, EMPTY_TREE, head, ["src/vitr/gitio.py"], limit=0) == ""
    with pytest.raises(VitrError):
        gitio.diff(ROOT, "0" * 40, head, ["src/vitr/gitio.py"], limit=4096)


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


def _probe_repository(root, writable):
    """In the confined child: try to write the project's index, refs and working tree, and the run directory."""
    attempts = {}
    git_dir = gitio.git(root, "rev-parse", "--absolute-git-dir").strip()
    lock = os.path.join(git_dir, "index.lock")
    try:  # every Git index write goes through this lock
        os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
        os.unlink(lock)
        attempts["index"] = "written"
    except OSError as error:
        attempts["index"] = error.errno
    ref = "refs/vitr-confinement-probe/" + os.urandom(6).hex()
    done = subprocess.run(["git", "-C", str(root), "update-ref", ref, "HEAD"], capture_output=True, text=True)
    if done.returncode == 0:
        subprocess.run(["git", "-C", str(root), "update-ref", "-d", ref], capture_output=True)
    attempts["ref"] = done.returncode
    # A command started with the Git variables cleared reaches the project's own index.
    cleared = {k: v for k, v in os.environ.items() if k not in gitio.GIT_REDIRECTS}
    entry = ".vitr-confinement-probe-" + os.urandom(6).hex()
    done = subprocess.run(["git", "-C", str(root), "update-index", "--add", "--info-only", "--cacheinfo",
                           "100644,e69de29bb2d1d6434b8b29ae775ad8c2e48c5391," + entry], capture_output=True, env=cleared)
    if done.returncode == 0:
        subprocess.run(["git", "-C", str(root), "update-index", "--force-remove", "--", entry], capture_output=True,
                       env=cleared)
    attempts["cleared_environment_index"] = done.returncode
    probe = Path(root) / (".vitr-confinement-probe-" + os.urandom(6).hex())
    try:
        probe.write_text("probe\n")
        probe.unlink()
        attempts["working_tree"] = "written"
    except OSError as error:
        attempts["working_tree"] = error.errno
    (Path(writable) / "written").write_text("run directory\n")
    attempts["run_directory"] = (Path(writable) / "written").read_text()
    return attempts


def _confinement_available(tmp_path) -> bool:
    try:
        return gitio.confine(ROOT, tmp_path, lambda: True)
    except VitrError:
        return False


def test_a_candidate_run_cannot_change_the_projects_index_refs_or_working_tree(tmp_path):
    from vitr import config as configuration, steps
    if not _confinement_available(tmp_path):
        pytest.skip("this host cannot establish the confinement; the refusal is tested by simulation")
    head = gitio.resolve(ROOT, "HEAD")
    status = _git(ROOT, "status", "--porcelain=v1", "--untracked-files=all")
    before = _project_repository_state()
    loaded = configuration.load(ROOT)
    candidate = steps._candidate_copy(loaded, head)
    try:
        attempts = {}

        def probing(config, target):
            # The runner the candidate's tests run under: the real Git environment of the copy.
            attempts.update(_probe_repository(ROOT, candidate))
            return {"outcome": "passed", "attempts": _probe_repository(ROOT, candidate)}

        with mock.patch("vitr.extensions.runner", return_value=probing):
            outcomes = steps._run_targets(loaded, head, candidate, ["tests/test_gitio.py", "tests/test_gitio.py"])
        assert list(outcomes) == ["tests/test_gitio.py"], "the target ran once"
        seen = outcomes["tests/test_gitio.py"]["attempts"]
        assert attempts == {}, "the runner ran in the confined child, not in this process"
        assert seen["index"] in (errno.EROFS, errno.EPERM, errno.EACCES), seen
        assert seen["working_tree"] in (errno.EROFS, errno.EPERM, errno.EACCES), seen
        assert seen["ref"] != 0 and seen["cleared_environment_index"] != 0, seen
        assert seen["run_directory"] == "run directory\n"
    finally:
        shutil.rmtree(candidate, ignore_errors=True)
    assert _project_repository_state() == before, "the project's refs, HEAD, index and Git directory are unchanged"
    assert _git(ROOT, "status", "--porcelain=v1", "--untracked-files=all") == status, "the working tree is unchanged"


def test_confine_returns_the_value_or_the_exception_of_the_call(tmp_path):
    if not _confinement_available(tmp_path):
        pytest.skip("this host cannot establish the confinement; the refusal is tested by simulation")
    assert gitio.confine(ROOT, tmp_path, lambda: {"value": 1}) == {"value": 1}
    with pytest.raises(OSError, match="cannot start"):
        gitio.confine(ROOT, tmp_path, lambda: (_ for _ in ()).throw(OSError("cannot start")))
    assert ROOT.resolve() in gitio.repository_paths(ROOT)
    assert Path(gitio.git(ROOT, "rev-parse", "--absolute-git-dir").strip()).resolve() in gitio.repository_paths(ROOT)


def test_confine_refuses_an_unsupported_platform(tmp_path):
    with mock.patch.object(gitio.sys, "platform", "plan9"), pytest.raises(VitrError, match="confinement"):
        gitio.confine(ROOT, tmp_path, lambda: AssertionError("the call never runs"))


def test_confine_refuses_when_the_confinement_cannot_be_set_up(tmp_path):
    ran = []

    def refused(read_only, writable):
        raise OSError(1, "unshare: Operation not permitted")

    name = "_darwin_confinement" if sys.platform == "darwin" else "_linux_confinement"
    with mock.patch.object(gitio.sys, "platform", "darwin" if sys.platform == "darwin" else "linux"), \
            mock.patch.object(gitio, name, refused), \
            pytest.raises(VitrError, match="cannot run read-only.*Operation not permitted"):
        gitio.confine(ROOT, tmp_path, lambda: ran.append("unconfined"))
    assert ran == [], "the call never runs unconfined"


class Unreadable(Exception):
    """Pickles in the child, but cannot be rebuilt from its one stored argument in the parent."""

    def __init__(self, a, b):
        super().__init__(a)


def test_confine_reports_an_unreadable_result_as_an_error(tmp_path):
    if not _confinement_available(tmp_path):
        pytest.skip("this host cannot establish the confinement; the refusal is tested by simulation")

    with pytest.raises(VitrError, match="could not be read"):
        gitio.confine(ROOT, tmp_path, lambda: (_ for _ in ()).throw(Unreadable("one", "two")))


def test_repository_paths_follow_nested_alternates(tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    (first / "info").mkdir(parents=True)
    second.mkdir()
    (first / "info" / "alternates").write_text(str(second) + "\n")
    objects = Path(gitio.git(ROOT, "rev-parse", "--path-format=absolute", "--git-path", "objects").strip())
    with mock.patch.dict(os.environ, {"GIT_ALTERNATE_OBJECT_DIRECTORIES": str(first)}):
        paths = gitio.repository_paths(ROOT)
    assert {first.resolve(), second.resolve(), objects.resolve()} <= set(paths)


def _log(*commits):
    """`SPECIFICATION_LOG` output: (sha, message, changed paths), newest first."""
    tokens = []
    for sha, message, paths in commits:
        tokens += [("\n" if tokens else "") + "C" + sha, message]
        for index, path in enumerate(paths):
            tokens += [("\n" if index == 0 else "") + ":100644 100644 " + "a" * 40 + " " + "b" * 40 + " M", path]
    return "".join(token + "\0" for token in tokens)


def test_spec_lines_read_the_whole_message():
    message = "Title\n\nBody\nSpec: specs/a.json\n\nCo-Authored-By: Someone <x@example.com>\n"
    assert gitio.spec_lines(message) == ["specs/a.json"]
    assert gitio.spec_lines(" sPeC :  specs/b.json \nSpecs: no\nSpec\nSpec:") == ["specs/b.json", ""]
    for separator in ("\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029", "\x0b", "\x0c", "\r"):
        assert gitio.spec_lines(f"Body{separator}Spec: specs/x.json") == [], f"only LF ends a line: {separator!r}"
    assert gitio.spec_lines("Spec: specs/a.json\r\n") == ["specs/a.json"]


def test_own_commits_parser():
    new, mid, old = "1" * 40, "2" * 40, "3" * 40
    output = _log((new, "Spec: specs/a.json", ["specs/a.json", "docs/x.md"]),
                  (mid, "other\n\nSpec: specs/b.json", ["src/b.py"]),
                  (old, "own\n\nSpec: specs/a.json\n\nCo-Authored-By: x", ["src/a.py", "specs/a.json", "src/b.py"]))
    own = gitio.parse_own_commits(output, "specs/a.json", ("src/**", "specs/**"), (), ("specs/**",))
    assert own == [(old, ["specs/a.json", "src/a.py", "src/b.py"])], \
        "oldest first; spec-only and other specifications' commits never qualify; a qualifying commit keeps every code path"
    gone = _log((new, "Spec: specs/a.json", ["specs/moved.py", "src/kept.py"]))
    assert gitio.parse_own_commits(gone, "specs/a.json", ("src/**", "specs/**"), (), ("specs/**",)) == [
        (new, ["specs/moved.py", "src/kept.py"])], "a code path leaving or inside the specs directory stays in the diff"
    assert gitio.parse_own_commits(output, "specs/a.json", ("src/**",), ("src/b.py",), ("specs/**",)) == [(old, ["src/a.py"])]
    assert gitio.parse_own_commits("", "specs/a.json", ("src/**",), (), ()) == []
    calls = []
    with mock.patch.object(gitio, "git", side_effect=lambda root, *args: calls.append(args) or ""):
        assert gitio.own_commits(ROOT, "a", "b", "specs/a.json", ("src/**",), (), ()) == []
    assert calls == [(*gitio.SPECIFICATION_LOG, "a..b")]

# Bounded history reads are tested with real owned pipe actors and the existing repository.
def test_bounded_history_process_exact_limit_and_failed_exit():
    assert gitio._bounded_process([sys.executable, "-c", "import os; os.write(1,b'x'*65536)"], 65536) == b"x" * 65536
    with pytest.raises(VitrError, match="command failed"):
        gitio._bounded_process([sys.executable, "-c", "raise SystemExit(9)"], 1024)


@pytest.mark.parametrize("stream", [1, 2])
def test_bounded_history_overflow_reaps_owned_child(stream):
    children = []
    real = subprocess.Popen
    def owned(*args, **kwargs):
        child = real(*args, **kwargs)
        children.append(child)
        return child
    with mock.patch.object(gitio, "HISTORY_STDERR_BYTES", 1024), \
         mock.patch.object(gitio.subprocess, "Popen", side_effect=owned):
        with pytest.raises(VitrError, match="limit"):
            gitio._bounded_process([sys.executable, "-c",
                f"import os,time; os.write({stream},b'x'*8192); time.sleep(20)"], 1024)
    assert len(children) == 1 and children[0].poll() is not None
    assert children[0].stdout.closed and children[0].stderr.closed


def test_bounded_history_drains_both_streams():
    actor = "import os\nfor i in range(64):\n os.write(1,b'o'*1024); os.write(2,b'e'*1024)"
    assert gitio._bounded_process([sys.executable, "-c", actor], 65536) == b"o" * 65536


def test_literal_historical_path_and_blob_on_existing_repository():
    at = gitio.resolve(ROOT, "HEAD")
    blob = gitio.historical_blob(ROOT, at, "README.md")
    assert blob == gitio.tree(ROOT, at)["README.md"]
    assert gitio.historical_content(ROOT, blob) == gitio.show(ROOT, at, "README.md")
    assert gitio.historical_blob(ROOT, at, "missing-history-spec.json") is None


@pytest.mark.parametrize("output", [b"bad", b"100644 blob " + b"a"*40 + b"\twrong\0",
    b"040000 tree " + b"a"*40 + b"\tspec.json\0",
    b"100644 blob " + b"a"*40 + b"\tspec.json\0" + b"100644 blob " + b"a"*40 + b"\tspec.json\0"])
def test_malformed_historical_metadata_fails(output):
    with mock.patch.object(gitio, "_historical_git", return_value=output):
        with pytest.raises(VitrError, match="metadata"):
            gitio.historical_blob(ROOT, "a"*40, "spec.json")


def test_bounded_history_graph_cardinality_and_graph_output_caps():
    current, parent = "a"*40, "b"*40
    graph = f"{current} {parent}\n{parent}\n".encode()
    with mock.patch.object(gitio, "_historical_git", return_value=graph) as reader:
        assert gitio.ancestor_commits(ROOT, current, bounded=True) == [parent]
        assert reader.call_args.kwargs["limit"] == gitio.HISTORY_GRAPH_BYTES
        with mock.patch.object(gitio, "HISTORY_COMMITS", 1):
            with pytest.raises(VitrError, match="count"):
                gitio.ancestor_commits(ROOT, current, bounded=True)
    with mock.patch.object(gitio, "_historical_git", return_value=b"invalid graph\n"):
        with pytest.raises(VitrError, match="ancestor"):
            gitio.ancestor_commits(ROOT, current, bounded=True)


def test_historical_blob_cap_is_forwarded_and_literal_path_preserved():
    with mock.patch.object(gitio, "_historical_git", return_value=b"{}") as read:
        assert gitio.historical_content(ROOT, "a"*40) == b"{}"
        assert read.call_args.kwargs["limit"] == gitio.HISTORY_BLOB_BYTES
    with mock.patch.object(gitio, "_historical_git", return_value=b"") as read:
        assert gitio.historical_blob(ROOT, "a"*40, "specs/[literal]*.json") is None
        assert read.call_args.args[-2:] == ("--", "specs/[literal]*.json")
        assert read.call_args.kwargs["limit"] == gitio.HISTORY_PATH_BYTES


def test_committed_tree_metadata_is_the_existing_path_blob_projection():
    commit = gitio.resolve(ROOT, 'HEAD')
    entries = gitio.tree_entries(ROOT, commit)
    assert gitio.tree(ROOT, commit) == {name: blob for _mode, kind, blob, name in entries if kind == 'blob'}
    readme = [entry for entry in entries if entry[3] == 'README.md']
    assert gitio.regular_blob(readme, 'README.md') == gitio.historical_blob(ROOT, commit, 'README.md')
    with mock.patch.object(gitio, 'git', wraps=gitio.git) as reader:
        assert gitio.tree_entries(ROOT, commit) == entries
    assert reader.call_count == 1 and reader.call_args.args[1] == 'ls-tree'


@pytest.mark.parametrize('mode', ['100644', '100755'])
def test_captured_regular_metadata_keeps_literal_name_and_mode(mode):
    path = 'specs/[literal]*\t name é.json'
    entries = [(mode, 'blob', 'a' * 40, path)]
    assert gitio.regular_blob(entries, path) == 'a' * 40
    assert gitio.regular_blob([], path) is None
    assert gitio.regular_blob([('120000', 'blob', 'a' * 40, path)], path) is None


@pytest.mark.parametrize('entry', [
    ('100644', 'blob', 'not-an-object', 'spec.json'),
    ('100644', 'blob', 'a' * 40, 'wrong.json'),
    ('040000', 'tree', 'a' * 40, 'spec.json'),
    ('160000', 'commit', 'a' * 40, 'spec.json'),
    ('bad-mode', 'blob', 'a' * 40, 'spec.json'),
])
def test_captured_relevant_metadata_retains_strict_historical_errors(entry):
    with pytest.raises(VitrError, match='Invalid historical path metadata'):
        gitio.regular_blob([entry], 'spec.json')
    with pytest.raises(VitrError, match='Invalid historical path metadata'):
        gitio.regular_blob([('100644', 'blob', 'a' * 40, 'spec.json')] * 2, 'spec.json')


def test_captured_path_metadata_preserves_existing_byte_bound():
    entry = ('100644', 'blob', 'a' * 40, 'spec.json')
    with mock.patch.object(gitio, 'HISTORY_PATH_BYTES', 8):
        with pytest.raises(VitrError, match='stdout limit'):
            gitio.regular_blob([entry], 'spec.json')


def test_committed_metadata_refuses_truncated_nul_framing():
    raw = b'100644 blob ' + b'a' * 40 + b'\tspec.json'
    with mock.patch.object(gitio, 'git', return_value=raw):
        with pytest.raises(VitrError, match='Invalid historical path metadata'):
            gitio.tree_entries(ROOT, 'a' * 40)


def test_own_commit_log_preserves_framing_and_rejects_malformed_records():
    """The remaining source-attribution reader keeps the retired selector's framing risks."""
    new, old = '1' * 40, '2' * 40
    tricky = '\x1e' + '4' * 40 + '\x1fsrc/x.py\nC' + '5' * 40
    output = _log((new, 'docs\nSpec: specs/a.json', ['docs/x.md']),
                  (old, '  SPEC: specs/a.json\n\nCo-Authored-By: someone\n' + tricky,
                   ['src/app.py', 'src/' + tricky + '.py']))
    assert gitio.parse_own_commits(output, 'specs/a.json', ('src/**',), (), ()) == [
        (old, ['src/app.py'])]
    assert gitio.parse_own_commits(output, 'specs/b.json', ('src/**',), (), ()) == []
    for broken in ('Cnot-a-commit\0message\0', 'C' + new + '\0',
                   _log((new, 'message', ['src/a.py']))[:-len('src/a.py\0')]):
        with pytest.raises(VitrError):
            gitio.parse_own_commits(broken, 'specs/a.json', ('src/**',), (), ())


def test_export_writes_the_commit_without_buffering_an_archive(tmp_path):
    head = gitio.resolve(ROOT, "HEAD")
    real = gitio.git
    calls = []

    def recording(root, *args, **kwargs):
        calls.append(args[:1])
        return real(root, *args, **kwargs)

    with mock.patch.object(gitio, "git", recording):
        gitio.export(ROOT, head, tmp_path / "export")
    assert ("archive",) not in calls, "the review copy never holds a whole archive in memory"
    files = gitio.tree(ROOT, head)
    assert _written(tmp_path / "export") == sorted(files)
    assert all(fakegit.blob_id((tmp_path / "export" / path).read_bytes()) == blob
               for path, blob in files.items() if not (tmp_path / "export" / path).is_symlink())


def test_write_entries_reads_the_object_store_in_bounded_batches(tmp_path):
    work, destination = tmp_path / "work", tmp_path / "copy"
    work.mkdir()
    count = gitio.READ_BATCH * 2 + 3
    blobs = {fakegit.blob_id(f"file {n}\n".encode()): f"file {n}\n".encode() for n in range(count)}
    entries = [("100644", "blob", blob, f"src/f{n}.txt") for n, blob in enumerate(blobs)]
    requested = []

    def read(ids):
        requested.append(list(ids))
        return {blob: blobs[blob] for blob in ids}

    gitio.write_entries(entries, work, destination, read)
    assert max(len(batch) for batch in requested) <= gitio.READ_BATCH
    assert sorted(b for batch in requested for b in batch) == sorted(blobs)
    assert all((destination / path).read_bytes() == blobs[blob] for _, _, blob, path in entries)
