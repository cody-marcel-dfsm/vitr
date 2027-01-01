"""Vitr's pytest plugin: one time limit per test and a duration line per test.

Loaded by Vitr's pytest runner with `-p vitr_test_limits`, this directory first on PYTHONPATH, so
the project's interpreter needs nothing installed. It uses only the standard library and pytest.

- `--vitr-test-time-limit=<seconds>`: a test's setup, call and teardown share one budget. In the
  main thread a SIGALRM armed for each phase fails the test by name with `pytest.fail`, carrying
  the stack of every thread. `faulthandler.dump_traceback_later(limit + BACKSTOP, exit=True)` is
  the backstop for a hang outside Python, or off the main thread: it writes every thread's stack
  to the process's original standard error and ends the process, so the target fails at once.
- `--vitr-durations=<path>`: the controlling pytest process appends one JSON line when each test
  starts and one when it ends, with its setup + call + teardown seconds and outcome.
- Execution-source facts under pytest-xdist: the runner passes its sealed `VITR_EXECUTION_SOURCE_FD`
  to the controlling pytest process, and execnet starts each worker with inherited descriptors
  closed while the variable still names the number. The controller hands each worker the exact
  document bytes, and the worker holds them in a new sealed read-only memfd that the variable then
  names, so a test in a worker reads the same facts as one in the controller (Linux; the runner
  spreads a target carrying facts only there).
"""

from __future__ import annotations

import faulthandler
import json
import os
import signal
import sys
import threading
import time
import traceback

import pytest

BACKSTOP = 5.0
clock = time.monotonic
wall = time.time

# The process's own standard error, duplicated before pytest captures file descriptors, so the
# backstop's stacks reach the runner's pipe.
try:
    _STDERR = os.fdopen(os.dup(2), "w", buffering=1)
except OSError:  # pragma: no cover - no standard error to duplicate
    _STDERR = None


def pytest_addoption(parser):
    group = parser.getgroup("vitr", "Vitr test limits")
    group.addoption("--vitr-test-time-limit", dest="vitr_test_time_limit", type=float, default=0.0,
                    help="Seconds each test's setup, call and teardown may take together; 0 for none.")
    group.addoption("--vitr-durations", dest="vitr_durations", default=None,
                    help="File that receives one JSON line per test start and end.")


EXECUTION_SOURCE = "VITR_EXECUTION_SOURCE_FD"
EXECUTION_SOURCE_INPUT = "vitr_execution_source"
EXECUTION_SOURCE_MAX = 65536


def execution_source_bytes() -> bytes | None:
    """The controller's advertised facts document, read with pread; None when none is advertised."""
    value = os.environ.get(EXECUTION_SOURCE)
    if value is None or not value.isdigit() or len(value) > 10:
        return None
    try:
        size = os.fstat(int(value)).st_size
        if not 0 < size <= EXECUTION_SOURCE_MAX:
            return None
        raw = os.pread(int(value), size + 1, 0)
    except OSError:
        return None
    return raw if len(raw) == size else None


def hold_execution_source(raw: bytes) -> int:
    """Hold `raw` in a new sealed, read-only, inheritable memfd and advertise it; returns the FD."""
    import fcntl
    writer = os.memfd_create("vitr-execution-source", os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
    try:
        view = memoryview(raw)
        while view:
            view = view[os.write(writer, view):]
        fcntl.fcntl(writer, fcntl.F_ADD_SEALS,
                    fcntl.F_SEAL_WRITE | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_SEAL)
        reader = os.open(f"/proc/self/fd/{writer}", os.O_RDONLY)
    finally:
        os.close(writer)
    if os.pread(reader, len(raw) + 1, 0) != raw:
        os.close(reader)
        raise OSError("execution-source copy differs from the controller's document")
    os.set_inheritable(reader, True)
    os.environ[EXECUTION_SOURCE] = str(reader)
    return reader


@pytest.hookimpl(optionalhook=True)
def pytest_configure_node(node):
    """pytest-xdist, in the controller: give the worker the facts document its inherited FD loses."""
    raw = execution_source_bytes()
    if raw is not None:
        node.workerinput[EXECUTION_SOURCE_INPUT] = raw.decode("utf-8", "surrogateescape")


def pytest_configure(config):
    controller = not hasattr(config, "workerinput")
    if not controller and EXECUTION_SOURCE_INPUT in config.workerinput:
        hold_execution_source(config.workerinput[EXECUTION_SOURCE_INPUT].encode("utf-8", "surrogateescape"))
    config.pluginmanager.register(
        Limits(config.getoption("vitr_test_time_limit") or 0.0,
               config.getoption("vitr_durations") if controller else None),
        "vitr-test-limits-runtime")


def thread_stacks() -> str:
    """Every thread's current stack, as text."""
    names = {thread.ident: thread.name for thread in threading.enumerate()}
    parts = []
    for ident, frame in sorted(sys._current_frames().items()):
        parts.append(f"Thread {names.get(ident, ident)}:\n" + "".join(traceback.format_stack(frame)))
    return "\n".join(parts)


class Limits:
    def __init__(self, seconds: float, durations: str | None, *, signals=signal, faults=faulthandler):
        self.seconds = float(seconds)
        self.durations = durations
        self.signals = signals
        self.faults = faults
        self.deadline = None
        self.item = None
        self.phase = None
        self.previous = None
        self.spent: dict[str, float] = {}
        self.failed: dict[str, str] = {}

    # The per-test budget -------------------------------------------------

    def _main_thread(self) -> bool:
        return (threading.current_thread() is threading.main_thread()
                and hasattr(self.signals, "SIGALRM") and hasattr(self.signals, "setitimer"))

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_protocol(self, item, nextitem):
        if self.seconds > 0:
            self.deadline = clock() + self.seconds
            self.item = item
            if _STDERR is not None:
                self.faults.dump_traceback_later(self.seconds + BACKSTOP, exit=True, file=_STDERR)
        try:
            yield
        finally:
            if self.seconds > 0:
                self.faults.cancel_dump_traceback_later()
                self.deadline = self.item = None

    def _phase(self, phase):
        armed = False
        if self.deadline is not None and self._main_thread():
            remaining = max(self.deadline - clock(), 0.001)
            self.phase = phase
            self.previous = self.signals.signal(self.signals.SIGALRM, self.alarm)
            self.signals.setitimer(self.signals.ITIMER_REAL, remaining)
            armed = True
        try:
            yield
        finally:
            if armed:
                self.signals.setitimer(self.signals.ITIMER_REAL, 0)
                self.signals.signal(self.signals.SIGALRM, self.previous or self.signals.SIG_DFL)
                self.phase = None

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_setup(self, item):
        yield from self._phase("setup")

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_call(self, item):
        yield from self._phase("call")

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_teardown(self, item):
        yield from self._phase("teardown")

    def alarm(self, signum=None, frame=None):
        name = self.item.nodeid if self.item is not None else "the test"
        pytest.fail(f"{name} exceeded Vitr's {self.seconds:g} s per-test time limit during {self.phase}\n\n"
                    f"{thread_stacks()}", pytrace=True)

    # Duration lines ------------------------------------------------------

    def _write(self, line: dict) -> None:
        if not self.durations:
            return
        try:
            with open(self.durations, "a", encoding="utf-8") as stream:
                stream.write(json.dumps(line, sort_keys=True) + "\n")
        except OSError:
            pass

    def pytest_runtest_logstart(self, nodeid, location):
        self.spent[nodeid] = 0.0
        self._write({"event": "start", "nodeid": nodeid, "time": wall()})

    def pytest_runtest_logreport(self, report):
        self.spent[report.nodeid] = self.spent.get(report.nodeid, 0.0) + float(getattr(report, "duration", 0.0) or 0.0)
        if report.failed:
            self.failed[report.nodeid] = "failed"
        elif report.skipped and report.nodeid not in self.failed:
            self.failed[report.nodeid] = "skipped"
        if report.when == "teardown":
            outcome = self.failed.pop(report.nodeid, "passed")
            self._write({"event": "end", "nodeid": report.nodeid, "outcome": outcome,
                         "seconds": round(self.spent.pop(report.nodeid, 0.0), 3)})
