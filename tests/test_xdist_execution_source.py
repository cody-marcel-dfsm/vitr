"""The execution-source facts reach pytest-xdist workers, whose inherited descriptors execnet closes."""

import importlib.util
import os
import subprocess
import sys
import textwrap
from types import SimpleNamespace

import pytest

from helpers import Project
from vitr import execution_source, limits, runners

sys.path.insert(0, str(runners.PLUGIN_DIRECTORY))
import vitr_test_limits as plugin  # noqa: E402

linux = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="memfd facts are Linux only")
DOCUMENT = b'{"kind": "vitr-execution-source/1", "execution_id": "' + b"a" * 32 + b'"}'


@pytest.fixture
def advertised(monkeypatch):
    """An advertised sealed facts FD, as the runner hands the controlling pytest process."""
    # Recorded by monkeypatch so the plugin's own assignment is undone after the test.
    monkeypatch.setenv(plugin.EXECUTION_SOURCE, "unset")
    fd = plugin.hold_execution_source(DOCUMENT)
    yield fd
    os.close(fd)


@linux
def test_worker_copy_is_a_sealed_read_only_fd_that_execution_source_admits(advertised):
    assert os.environ[plugin.EXECUTION_SOURCE] == str(advertised)
    raw, _ = execution_source._read_fd(advertised)
    assert raw == DOCUMENT
    assert os.get_inheritable(advertised), "the test process's children inherit it as the controller's do"
    with pytest.raises(OSError):
        os.write(advertised, b"x")


@linux
def test_controller_hands_each_worker_the_exact_document_and_the_worker_advertises_its_copy(advertised, monkeypatch):
    node = SimpleNamespace(workerinput={})
    plugin.pytest_configure_node(node)
    handed = node.workerinput[plugin.EXECUTION_SOURCE_INPUT]

    # The worker starts with the variable naming a descriptor execnet closed.
    monkeypatch.setenv(plugin.EXECUTION_SOURCE, "987654")
    registered = []
    config = SimpleNamespace(workerinput=node.workerinput, getoption=lambda name: None,
                             pluginmanager=SimpleNamespace(register=lambda *a: registered.append(a)))
    plugin.pytest_configure(config)
    copy = int(os.environ[plugin.EXECUTION_SOURCE])
    try:
        assert copy != advertised
        assert execution_source._read_fd(copy)[0] == DOCUMENT == handed.encode("utf-8", "surrogateescape")
        assert registered, "the time limits still register in the worker"
    finally:
        os.close(copy)


def test_no_advertised_facts_hands_workers_nothing(monkeypatch):
    monkeypatch.delenv(plugin.EXECUTION_SOURCE, raising=False)
    node = SimpleNamespace(workerinput={})
    plugin.pytest_configure_node(node)
    assert node.workerinput == {}


@pytest.mark.parametrize("platform, facts, spreads", [
    ("linux", True, True), ("linux", False, True), ("darwin", False, True), ("darwin", True, False)])
def test_a_target_carrying_facts_spreads_only_where_workers_receive_them(tmp_path, monkeypatch, platform, facts, spreads):
    project = Project()
    try:
        calls = []
        monkeypatch.setattr(runners, "_run", lambda config, command, env=None: calls.append(command) or
                            {"outcome": "passed", "exit": 0, "output": ""})
        monkeypatch.setattr(runners, "plugins", lambda python, root: {"xdist": True, "pytest_timeout": False})
        monkeypatch.setattr(runners.sys, "platform", platform)
        if facts:
            monkeypatch.setenv(execution_source.VARIABLE, "7")
        else:
            monkeypatch.delenv(execution_source.VARIABLE, raising=False)
        token = limits.TARGET.set(limits.Target(None, 4))
        try:
            runners.pytest(project.config(), "tests/test_app.py")
        finally:
            limits.TARGET.reset(token)
        assert ("-n" in calls[0]) is spreads
    finally:
        project.close()


@linux
@pytest.mark.skipif(importlib.util.find_spec("xdist") is None, reason="pytest-xdist is not installed")
def test_real_xdist_workers_read_the_controllers_facts(tmp_path, advertised):
    (tmp_path / "test_reads.py").write_text(textwrap.dedent("""
        import os
        def test_reads_facts():
            fd = int(os.environ["VITR_EXECUTION_SOURCE_FD"])
            assert os.environ.get("PYTEST_XDIST_WORKER")
            assert os.pread(fd, 65537, 0).startswith(b'{"kind": "vitr-execution-source/1"')
    """))
    environment = {**os.environ, "PYTHONPATH": str(runners.PLUGIN_DIRECTORY)}
    completed = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "vitr_test_limits",
         "-n", "2", "--dist", "loadfile", "test_reads.py"],
        cwd=tmp_path, env=environment, pass_fds=(advertised,), capture_output=True, text=True, timeout=60)
    assert completed.returncode == 0, completed.stdout + completed.stderr
