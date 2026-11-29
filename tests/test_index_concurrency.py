"""The reindex lock and query/reindex overlap, across independent processes.

Synchronization uses events, and a wrapped `fcntl.flock` that signals when a process is about to
block on a lock another process holds, so no assertion depends on timing.
"""

import fcntl
import multiprocessing
import os
from pathlib import Path
from unittest import mock

import pytest

from vitr import corpus, indexes, steps
from vitr.canonical import read_json

from helpers import CONFIG, FileRetriever, indexed_project, use_retriever

context = multiprocessing.get_context("spawn")
WAIT = 60  # a safety bound for a broken implementation, never a timing assumption


@pytest.fixture
def project():
    project = indexed_project()
    yield project
    project.close()


def signalling_flock(blocked):
    """`fcntl.flock` that sets `blocked` when the lock is held elsewhere, then waits for it."""
    real = fcntl.flock

    def flock(handle, operation):
        if operation & fcntl.LOCK_NB or operation == fcntl.LOCK_UN:
            return real(handle, operation)
        try:
            return real(handle, operation | fcntl.LOCK_NB)
        except BlockingIOError:
            blocked.set()
            return real(handle, operation)

    return mock.patch("fcntl.flock", flock)


class Gate(FileRetriever):
    """A build or query that records its start in `log`, then waits for `proceed`."""

    def __init__(self, log, label, started, proceed):
        self.log, self.label, self.started, self.proceed = log, label, started, proceed

    def build(self, documents, directory):
        self.log.put(f"{self.label} start")
        self.started.set()
        assert self.proceed.wait(WAIT)
        self.log.put(f"{self.label} end")
        return super().build(documents, directory)

    def query(self, directory, text, limit):
        self.started.set()
        assert self.proceed.wait(WAIT)
        return super().query(directory, text, limit)


def run_reindex(root, retriever, queue, blocked=None, selection=("code",)):
    from vitr import config as configuration
    with use_retriever(lambda config, name: retriever):
        if blocked is not None:
            with signalling_flock(blocked):
                result = steps.reindex(configuration.load(Path(root)), list(selection))
        else:
            result = steps.reindex(configuration.load(Path(root)), list(selection))
    queue.put(("result", result))


def lock_is_free(config):
    handle = os.open(indexes.storage(config) / indexes.LOCK, os.O_RDONLY)
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False
    finally:
        os.close(handle)


def results(queue, count):
    found = []
    while len(found) < count:
        item = queue.get(timeout=WAIT)
        if isinstance(item, tuple) and item[0] == "result":
            found.append(item[1])
    return found


def test_whole_runs_serialize(project):
    config = project.config()
    log = context.Queue()
    a_started, a_proceed, b_blocked = context.Event(), context.Event(), context.Event()
    b_started, b_proceed = context.Event(), context.Event()
    b_proceed.set()
    done = context.Queue()
    first = context.Process(target=run_reindex, args=(project.root, Gate(log, "A", a_started, a_proceed), done))
    first.start()
    assert a_started.wait(WAIT)
    assert not lock_is_free(config), "a running reindex holds the lock exclusively"
    second = context.Process(target=run_reindex,
                             args=(project.root, Gate(log, "B", b_started, b_proceed), done, b_blocked))
    second.start()
    assert b_blocked.wait(WAIT), "the second reindex waits for the first"
    assert not b_started.is_set()
    a_proceed.set()
    outcomes = results(done, 2)
    first.join(WAIT), second.join(WAIT)
    assert [o["status"] for o in outcomes] == ["COMPLETE", "COMPLETE"]
    assert [log.get(timeout=WAIT) for _ in range(4)] == ["A start", "A end", "B start", "B end"]
    assert outcomes[1]["indexes"]["code"]["replaced"] == outcomes[0]["indexes"]["code"]["id"]
    assert lock_is_free(config)


class Crash(FileRetriever):
    def build(self, documents, directory):
        os._exit(9)


class Raise(FileRetriever):
    def build(self, documents, directory):
        raise RuntimeError("broken store")


def test_lock_is_released_after_failure_and_crash(project):
    config = project.config()
    done = context.Queue()
    worker = context.Process(target=run_reindex, args=(project.root, Raise(), done))
    worker.start()
    (outcome,) = results(done, 1)
    worker.join(WAIT)
    assert outcome["status"] == "ERROR" and "broken store" in outcome["errors"]["code"]
    assert lock_is_free(config)

    crashed = context.Process(target=run_reindex, args=(project.root, Crash(), done))
    crashed.start()
    crashed.join(WAIT)
    assert crashed.exitcode == 9
    assert lock_is_free(config)
    with use_retriever():
        assert steps.reindex(config, ["code"])["status"] == "COMPLETE"


def test_an_index_named_lock_has_usable_storage(project):
    project.write("vitr.toml", CONFIG + '\n[corpus.indexes.lock]\nkind = "files"\nsources = ["decisions"]\n'
                  '\n[corpus.indexes.code]\nkind = "files"\nsources = ["code"]\n')
    config = project.config()
    with use_retriever():
        first = steps.reindex(config)
        second = steps.reindex(config)
        assert second["status"] == "COMPLETE", second
        assert second["indexes"]["lock"]["replaced"] == first["indexes"]["lock"]["id"]
        found = corpus.retrieve(config, "lock", "anything")
    assert [item["source"] for item in found] == ["docs/decisions/0001.md"]
    lock_dir = project.root / ".vitr/index/lock"
    assert sorted(p.name for p in lock_dir.iterdir()) == ["builds", "current.json"]
    assert lock_is_free(config)

    project.write("vitr.toml", CONFIG + '\n[corpus.indexes.code]\nkind = "files"\nsources = ["code"]\n')
    with use_retriever():
        assert steps.reindex(project.config(), [])["status"] == "COMPLETE"
    assert lock_dir.is_dir() and list(lock_dir.iterdir()) == [], "lock infrastructure stays"
    assert lock_is_free(config)


def run_query(root, retriever, queue):
    from vitr import config as configuration
    with use_retriever(lambda config, name: retriever):
        found = corpus.retrieve(configuration.load(Path(root)), "code", "anything")
    queue.put(("result", found))


def test_query_keeps_its_build_through_publication_and_cleanup(project):
    config = project.config()
    with use_retriever():
        live = steps.reindex(config, ["code"])["indexes"]["code"]
    old_build = project.root / ".vitr/index/code/builds" / live["id"]
    project.write("src/new.py", "y = 2\n")

    querying, finish = context.Event(), context.Event()
    queries = context.Queue()
    reader = context.Process(target=run_query, args=(project.root, Gate(None, "Q", querying, finish), queries))
    reader.start()
    assert querying.wait(WAIT)

    blocked, done = context.Event(), context.Queue()
    writer = context.Process(target=run_reindex, args=(project.root, FileRetriever(), done, blocked))
    writer.start()
    assert blocked.wait(WAIT), "removing the old build waits for the query holding it"
    current = read_json(project.root / ".vitr/index/code/current.json")
    assert current["id"] != live["id"], "the new build is published while the query runs"
    assert old_build.is_dir() and (old_build / "documents.json").is_file()

    finish.set()
    (found,) = results(queries, 1)
    (outcome,) = results(done, 1)
    reader.join(WAIT), writer.join(WAIT)
    assert "src/new.py" not in [item["source"] for item in found], "the query read its own complete build"
    assert outcome["status"] == "COMPLETE" and outcome["indexes"]["code"]["replaced"] == live["id"]
    assert not old_build.exists()
    with use_retriever():
        assert "src/new.py" in [i["source"] for i in corpus.retrieve(config, "code", "anything")]


def test_query_retries_when_its_build_is_removed_before_it_locks(project):
    config = project.config()
    with use_retriever():
        first = steps.reindex(config, ["code"])["indexes"]["code"]
        second = steps.reindex(config, ["code"])["indexes"]["code"]
    stale = dict(first)
    stale.pop("replaced")
    real = indexes.read_current
    answers = [stale]

    def read_current(config_arg, name):
        return answers.pop() if answers else real(config_arg, name)

    with use_retriever(), mock.patch("vitr.indexes.read_current", read_current):
        with indexes.open_current(config, "code") as directory:
            assert directory.name == second["id"]
