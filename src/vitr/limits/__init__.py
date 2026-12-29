"""Time limits for a specification's test set and the timing records its targets carry.

Every timing read goes through `clock` and the watchdog's wait through `wait`, so tests replace
both with fakes and never wait in real time."""

from __future__ import annotations

import contextvars
import json
import os
import signal
import threading
import time
from pathlib import Path
from typing import Any, Callable

clock: Callable[[], float] = time.monotonic
wall: Callable[[], float] = time.time


def wait(event: threading.Event, seconds: float) -> bool:
    """Wait on `event` for up to `seconds`; True when it was set."""
    return event.wait(seconds)


CURRENT = contextvars.ContextVar("vitr_test_set_limit", default=None)
SLOWEST = 10
DURATIONS = 200


GRACE = 10.0        # the most a set waits after its limit before the step is ERROR
DRAIN_GRACE = 5.0   # the most a killed runner's leftover output pipes are read


class SetLimit:
    """One test set's wall-clock limit. Its watchdog kills every registered runner process group
    when the limit passes; a process registered after that is killed at once."""

    def __init__(self, seconds: float):
        self.seconds = seconds
        self.started = clock()
        self.expired = False
        self._done = threading.Event()
        self._mutex = threading.Lock()
        self._processes: set = set()
        self._killed: set[int] = set()  # id() of each process the limit killed
        self._watchdog: threading.Thread | None = None

    def elapsed(self) -> float:
        return max(0.0, clock() - self.started)

    def start(self) -> "SetLimit":
        self._watchdog = threading.Thread(target=self._watch, name="vitr-test-set-limit", daemon=True)
        self._watchdog.start()
        return self

    def _watch(self) -> None:
        remaining = self.seconds - self.elapsed()
        if remaining > 0 and wait(self._done, remaining):
            return
        if not self._done.is_set():
            self.expire()

    def stop(self) -> None:
        self._done.set()
        if self._watchdog is not None:
            self._watchdog.join()

    def expire(self) -> None:
        """Mark the set over its limit and kill every runner process group still running in it."""
        with self._mutex:
            self.expired = True
            processes = list(self._processes)
            self._killed.update(id(process) for process in processes)
        for process in processes:
            kill(process)

    def register(self, process) -> bool:
        """Track a started runner process; False (and the process killed) when the set is already over."""
        with self._mutex:
            if not self.expired:
                self._processes.add(process)
                return True
            self._killed.add(id(process))
        kill(process)
        return False

    def unregister(self, process) -> bool:
        """Stop tracking a finished process; True when the limit killed it."""
        with self._mutex:
            self._processes.discard(process)
            return id(process) in self._killed

    def over(self) -> bool:
        return self.expired or self.elapsed() > self.seconds


class Target:
    """What the runner of one target in a limited set needs: its duration file and its xdist workers."""

    def __init__(self, durations: Path | None, workers: int):
        self.durations = durations
        self.workers = workers


TARGET = contextvars.ContextVar("vitr_test_target", default=None)


def kill(process) -> None:
    """Kill a runner's whole process group (it starts in its own session), or the process itself."""
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (AttributeError, TypeError, OSError):
        try:
            process.kill()
        except OSError:
            pass


# Per-test duration lines -------------------------------------------------

def read_durations(path: Path, now: float | None = None) -> list[dict[str, Any]]:
    """Each test's duration from the plugin's JSON lines, slowest first.

    A test that started and never ended was interrupted: its seconds are those it had run by
    `now` (wall-clock), or unknown when `now` is not given."""
    started: dict[str, float] = {}
    ended: dict[str, dict[str, Any]] = {}
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    for line in text.splitlines():
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if not isinstance(item, dict) or not isinstance(item.get("nodeid"), str):
            continue
        if item.get("event") == "start" and isinstance(item.get("time"), (int, float)):
            started.setdefault(item["nodeid"], float(item["time"]))
        elif item.get("event") == "end" and isinstance(item.get("seconds"), (int, float)):
            ended[item["nodeid"]] = {"test": item["nodeid"], "outcome": str(item.get("outcome", "unknown")),
                                     "seconds": round(float(item["seconds"]), 3)}
    tests = list(ended.values())
    for nodeid, at in started.items():
        if nodeid not in ended:
            seconds = round(max(0.0, now - at), 3) if now is not None else None
            tests.append({"test": nodeid, "outcome": "interrupted", "seconds": seconds})
    return sorted(tests, key=lambda item: (-(item["seconds"] or 0.0), item["test"]))


def slowest(outcomes: dict[str, dict[str, Any]], count: int = SLOWEST) -> list[dict[str, Any]]:
    """The slowest tests across targets, slowest first (ties by target, then test); a started target
    without per-test durations counts as one test, and a target never started has none."""
    rows = []
    for target, outcome in outcomes.items():
        if outcome.get("started") is False:
            continue
        durations = outcome.get("durations")
        if durations:
            rows.extend({**item, "target": target} for item in durations if isinstance(item.get("seconds"), (int, float)))
        elif isinstance(outcome.get("seconds"), (int, float)):
            rows.append({"test": target, "target": target, "outcome": outcome.get("outcome"),
                         "seconds": outcome["seconds"]})
    return sorted(rows, key=lambda item: (-item["seconds"], item["target"], item["test"]))[:count]


def summary(limit: SetLimit, outcomes: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """The record's `time_limit`: the limit, the set's elapsed time and, when it ran over, the test defect."""
    elapsed = round(limit.elapsed(), 3)
    exceeded = limit.over()
    result = {"seconds": limit.seconds, "elapsed": elapsed, "exceeded": exceeded}
    if exceeded:
        top = slowest(outcomes)
        named = ", ".join(f"{item['test']} ({item['seconds']} s)" for item in top[:3]) or "no test finished"
        result.update(defect="test", slowest=top,
                      message=(f"The test set ran {elapsed} s, over its {limit.seconds} s limit; the tests are "
                               f"too slow. Slowest: {named}"))
    return result
