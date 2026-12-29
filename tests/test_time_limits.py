"""Test-set time limits by change class, the per-test limit, parallel targets and recorded timings.

Every timing here runs on a fake clock and the watchdog on a fake wait; no test waits in real time."""

import concurrent.futures
import json
import os
import re
import signal
import subprocess
import sys
import threading
from pathlib import Path
from unittest import mock

import pytest

import vitr
from vitr import config as configuration, diagnostics, extensions, limits, runners, steps
from vitr.canonical import read_json
from vitr.errors import ConfigError

from helpers import CONFIG, Project, ScriptedEngine, proposal_answer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src" / "vitr" / "runners" / "pytest_plugin"))
import vitr_test_limits as plugin  # noqa: E402

CLASSES = CONFIG.replace('feature = { tests = "spec", layers = ["unit"] }',
                         'feature = { tests = "spec", layers = ["unit"] }\nbug_fix = { tests = "spec" }\n'
                         'deep_bug_fix = { tests = "spec" }')


class FakeClock:
    def __init__(self, now=1000.0):
        self.now = now
        self.mutex = threading.Lock()

    def __call__(self):
        with self.mutex:
            return self.now

    def advance(self, seconds):
        with self.mutex:
            self.now += seconds


@pytest.fixture
def clock(monkeypatch):
    fake = FakeClock()
    monkeypatch.setattr(limits, "clock", fake)
    return fake


@pytest.fixture
def project():
    project = Project()
    project.write("vitr.toml", CLASSES)
    project.write("tests/test_other.py", "def test_other():\n    assert True\n")
    project.write("tests/test_third.py", "def test_third():\n    assert True\n")
    project.commit("classes and more tests")
    yield project
    project.close()


def propose(project, change_class="feature", targets=("tests/test_app.py",), title=None):
    tests = [{"id": f"T{n}", "layer": "unit", "target": t, "covers": ["A1"], "purpose": t}
             for n, t in enumerate(targets, 1)]
    answer = proposal_answer(title=title or f"A {change_class} change", change_class=change_class,
                             scope=["src/app.py", *targets], tests=tests)
    with ScriptedEngine(answer).patch():
        result = steps.propose(project.config(), "Change the app.", "claude")
    assert result["verdict"] == "APPROVED", result
    return Path(result["spec"])


def configured(keys: str = "", tables: str = ""):
    """The sample configuration with `keys` added to `[tests]` and `tables` at its end."""
    return configuration.parse(Path("/project"), __import__("tomllib").loads(
        CONFIG.replace('[tests]\nrunner = "pytest"', '[tests]\nrunner = "pytest"\n' + keys) + "\n" + tables))


# Configuration ------------------------------------------------------------

def test_defaults_follow_the_owner_direction():
    config = configured("")
    assert config.test_time_limit == 80
    assert {name: config.test_set_limit(name) for name in ("docs_only", "bug_fix", "deep_bug_fix", "feature")} == {
        "docs_only": 120, "bug_fix": 120, "deep_bug_fix": 120, "feature": 300}
    assert config.test_set_limit("docs") == 120 and config.test_set_limit(None) == 120, "default for other classes"


def test_projects_set_their_own_limits():
    config = configured("test_time_limit = 30", "[tests.time_limits]\nfeature = 240\ndefault = 90\ndocs = 45\n")
    assert config.test_time_limit == 30
    assert (config.test_set_limit("feature"), config.test_set_limit("docs"), config.test_set_limit("bug_fix"),
            config.test_set_limit("other")) == (240, 45, 120, 90)


@pytest.mark.parametrize("keys,tables", [("test_time_limit = 0", ""), ("test_time_limit = true", ""),
                                         ("test_time_limit = 1.5", ""), ("time_limits = 3", ""),
                                         ("", "[tests.time_limits]\nfeature = -1"),
                                         ("", "[tests.time_limits]\nfeature = \"300\"")])
def test_invalid_limits_are_refused(keys, tables):
    with pytest.raises(ConfigError):
        configured(keys, tables)


# The set limit and its watchdog -----------------------------------------

def sleeper():
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"], start_new_session=True)


def test_watchdog_kills_every_running_process_group_at_the_limit(clock, monkeypatch):
    monkeypatch.setattr(limits, "wait", lambda event, seconds: False)  # the limit passes at once
    process = sleeper()
    limit = limits.SetLimit(120)
    assert limit.register(process)
    limit.start()
    limit.stop()
    assert process.wait() == -signal.SIGKILL
    assert limit.expired and limit.over() and limit.unregister(process) is True


def test_a_process_started_after_the_limit_is_killed_at_once(clock):
    limit = limits.SetLimit(120)
    limit.expire()
    process = sleeper()
    assert limit.register(process) is False
    assert process.wait() == -signal.SIGKILL and limit.unregister(process) is True


def test_a_set_within_its_limit_is_never_killed(clock, monkeypatch):
    waits = []
    monkeypatch.setattr(limits, "wait", lambda event, seconds: waits.append(seconds) or True)
    limit = limits.SetLimit(120).start()
    clock.advance(120)
    limit.stop()
    assert waits == [120] and not limit.expired
    assert limit.over() is False, "a set that ends exactly at its limit is within it"
    clock.advance(0.001)
    assert limit.over() is True


def test_diagnostics_run_reports_a_target_the_limit_killed(clock, tmp_path):
    limit = limits.SetLimit(120)
    limit.expire()
    token = limits.CURRENT.set(limit)
    try:
        outcome = diagnostics.run(tmp_path, [sys.executable, "-c", "import time; time.sleep(600)"])
    finally:
        limits.CURRENT.reset(token)
    assert outcome["outcome"] == "failed" and outcome["timed_out"] is True and outcome["exit"] == -signal.SIGKILL


def test_diagnostics_run_outside_a_limit_is_unchanged(tmp_path):
    outcome = diagnostics.run(tmp_path, [sys.executable, "-c", "print('ok')"])
    assert outcome == {"outcome": "passed", "exit": 0, "output": "ok\n"}


# test and check -----------------------------------------------------------

def advancing(clock, seconds_by_target, ran=None):
    def run(config, target):
        if ran is not None:
            ran.append(target)
        clock.advance(seconds_by_target.get(target, 0.0))
        return {"outcome": "passed", "exit": 0, "output": ""}
    return run


@pytest.mark.parametrize("change_class,seconds", [("feature", 300), ("bug_fix", 120), ("deep_bug_fix", 120),
                                                  ("docs", 120)])
def test_test_takes_the_sealed_change_class_limit(project, clock, change_class, seconds):
    path = propose(project, change_class)
    project.commit("spec")
    with mock.patch.object(extensions, "runner", return_value=advancing(clock, {"tests/test_app.py": 2.5})):
        result = steps.test(project.config(), path)
    assert result["verdict"] == "APPROVED", result
    assert result["time_limit"] == {"seconds": seconds, "elapsed": 2.5, "exceeded": False}
    assert result["tests"][0]["seconds"] == 2.5


def test_an_exceeded_set_is_a_rejected_test_defect_naming_the_slowest_tests(project, clock):
    path = propose(project, "bug_fix", ("tests/test_app.py", "tests/test_other.py"))
    project.commit("spec")
    ran = []

    def run(config, target):
        ran.append(target)
        place = limits.TARGET.get()
        place.durations.write_text(
            json.dumps({"event": "start", "nodeid": f"{target}::test_slow", "time": 0}) + "\n"
            + json.dumps({"event": "end", "nodeid": f"{target}::test_slow", "outcome": "passed", "seconds": 70.0}) + "\n"
            + json.dumps({"event": "end", "nodeid": f"{target}::test_quick", "outcome": "passed", "seconds": 60.0}) + "\n")
        clock.advance(130)
        durations = limits.read_durations(place.durations)
        return {"outcome": "passed", "exit": 0, "output": "", "durations": durations,
                "durations_total": len(durations)}

    with mock.patch.object(steps, "_cores", return_value=1), \
            mock.patch.object(extensions, "runner", return_value=run):
        result = steps.test(project.config(), path)
    assert ran == ["tests/test_app.py"], "a target not started by the limit never starts"
    assert (result["status"], result["verdict"]) == ("COMPLETE", "REJECTED")
    limit = result["time_limit"]
    assert (limit["seconds"], limit["elapsed"], limit["exceeded"], limit["defect"]) == (120, 130.0, True, "test")
    assert limit["slowest"] == [
        {"test": "tests/test_app.py::test_slow", "target": "tests/test_app.py", "outcome": "passed", "seconds": 70.0},
        {"test": "tests/test_app.py::test_quick", "target": "tests/test_app.py", "outcome": "passed", "seconds": 60.0}]
    assert "130.0 s, over its 120 s limit" in limit["message"] and "tests/test_app.py::test_slow (70.0 s)" in limit["message"]
    first, second = result["tests"]
    assert first["outcome"] == "passed" and "timed_out" not in first
    assert (second["outcome"], second["timed_out"], second["started"]) == ("failed", True, False)
    record = read_json(next((project.root / ".vitr" / "tests").glob("*.json")))
    assert record["time_limit"] == limit and record["verdict"] == "REJECTED"


def test_check_takes_the_largest_limit_of_its_specifications(project, clock):
    base = project.head()
    propose(project, "bug_fix", ("tests/test_app.py",), "A bug fix")
    propose(project, "feature", ("tests/test_other.py",), "A feature")
    project.write("src/app.py", "def add(a, b):\n    return b + a\n")
    project.commit("two specifications")
    with mock.patch.object(extensions, "runner", return_value=advancing(clock, {"tests/test_app.py": 200})):
        result = steps.check(project.config(), base)
    assert result["verdict"] == "APPROVED" and "time_limit" not in result, result
    records = [read_json(p) for p in (project.root / ".vitr" / "tests").glob("*.json")]
    assert [r["time_limit"]["seconds"] for r in records] == [300, 300]
    assert all(not r["time_limit"]["exceeded"] for r in records)

    project.write("src/app.py", "def add(a, b):\n    return a + b\n")
    project.commit("again")
    with mock.patch.object(extensions, "runner", return_value=advancing(clock, {"tests/test_app.py": 301})):
        result = steps.check(project.config(), base)
    assert result["verdict"] == "REJECTED" and result["time_limit"]["exceeded"] is True
    assert result["time_limit"]["defect"] == "test"


# Parallel targets ---------------------------------------------------------

def test_targets_run_in_parallel_and_keep_their_order_and_verdict(project, clock):
    path = propose(project, "feature", ("tests/test_third.py", "tests/test_app.py", "tests/test_other.py"))
    project.commit("spec")
    together = threading.Barrier(3, timeout=30)

    def run(config, target):
        together.wait()  # returns only when all three targets run at once
        return {"outcome": "failed" if target == "tests/test_app.py" else "passed", "exit": 0, "output": ""}

    with mock.patch.object(steps, "_cores", return_value=4), \
            mock.patch.object(extensions, "runner", return_value=run):
        result = steps.test(project.config(), path)
    assert [t["target"] for t in result["tests"]] == ["tests/test_third.py", "tests/test_app.py", "tests/test_other.py"]
    assert [t["outcome"] for t in result["tests"]] == ["passed", "failed", "passed"]
    assert result["verdict"] == "REJECTED"


def concurrency(project, path, cores):
    running, peak, mutex = [0], [0], threading.Lock()

    def run(config, target):
        with mutex:
            running[0] += 1
            peak[0] = max(peak[0], running[0])
        with mutex:
            running[0] -= 1
        return {"outcome": "passed"}

    with mock.patch.object(steps, "_cores", return_value=cores), \
            mock.patch.object(extensions, "runner", return_value=run):
        result = steps.test(project.config(), path)
    return result, peak[0]


def test_one_core_or_an_actor_capability_runs_targets_one_at_a_time(project, clock):
    path = propose(project, "feature", ("tests/test_third.py", "tests/test_app.py", "tests/test_other.py"))
    project.commit("spec")
    result, peak = concurrency(project, path, 1)
    assert result["verdict"] == "APPROVED" and peak == 1

    class Capability:
        read_only = ()
        protected_directories = ()

    import contextlib
    with mock.patch("vitr.actors.execution", lambda *a, **k: contextlib.nullcontext(Capability())), \
            mock.patch.object(steps, "ThreadPoolExecutor", wraps=steps.ThreadPoolExecutor) as pool:
        result, peak = concurrency(project, path, 8)
    assert result["verdict"] == "APPROVED" and peak == 1
    assert pool.call_args.kwargs["max_workers"] == 1


def test_overlapping_targets_share_one_chain_in_order():
    targets = ["tests/a.py", "tests/b.py::test_x", "tests/a.py::test_y", "src/t.py", "tests/b.py", "tests/c/",
               "tests/c/test_d.py", "./tests/e.py"]
    assert steps._target_chains(targets) == [[0, 2], [1, 4], [3], [5, 6], [7]]
    assert steps._target_chains(["tests/", "tests/a.py", "src/b.py"]) == [[0, 1], [2]]


def test_the_first_target_in_order_that_raised_decides_the_error(project, clock):
    path = propose(project, "feature", ("tests/test_third.py", "tests/test_app.py", "tests/test_other.py"))
    project.commit("spec")

    def run(config, target):
        if target != "tests/test_third.py":
            raise OSError(f"runner raised on {target}")
        return {"outcome": "passed"}

    with mock.patch.object(steps, "_cores", return_value=4), \
            mock.patch.object(extensions, "runner", return_value=run):
        result = steps.test(project.config(), path)
    assert result["status"] == "ERROR" and "tests/test_app.py" in result["message"], result


# Durations ----------------------------------------------------------------

def test_duration_lines_parse_slowest_first_with_interrupted_tests(tmp_path):
    path = tmp_path / "d.jsonl"
    path.write_text("\n".join([
        json.dumps({"event": "start", "nodeid": "t.py::a", "time": 10.0}),
        json.dumps({"event": "end", "nodeid": "t.py::a", "outcome": "passed", "seconds": 1.25}),
        json.dumps({"event": "start", "nodeid": "t.py::b", "time": 11.0}),
        json.dumps({"event": "end", "nodeid": "t.py::b", "outcome": "failed", "seconds": 1.25}),
        json.dumps({"event": "start", "nodeid": "t.py::hung", "time": 12.0}),
        "not json", json.dumps(["not", "a", "line"])]) + "\n")
    assert limits.read_durations(path, now=20.0) == [
        {"test": "t.py::hung", "outcome": "interrupted", "seconds": 8.0},
        {"test": "t.py::a", "outcome": "passed", "seconds": 1.25},
        {"test": "t.py::b", "outcome": "failed", "seconds": 1.25}]
    assert limits.read_durations(tmp_path / "missing.jsonl") == []


def test_slowest_ties_resolve_by_target_then_test_and_targets_without_durations_count():
    outcomes = {"b.py": {"durations": [{"test": "b.py::x", "seconds": 2.0}]},
                "a.py": {"durations": [{"test": "a.py::y", "seconds": 2.0}, {"test": "a.py::z", "seconds": 1.0}]},
                "node.js": {"outcome": "passed", "seconds": 3.0}}
    assert [row["test"] for row in limits.slowest(outcomes)] == ["node.js", "a.py::y", "b.py::x", "a.py::z"]
    assert len(limits.slowest({"t": {"durations": [{"test": str(n), "seconds": n} for n in range(30)]}})) == 10


# The pytest runner --------------------------------------------------------

def test_runner_loads_the_packaged_plugin_records_durations_and_spreads_with_xdist(tmp_path, monkeypatch):
    project = Project()
    try:
        durations = tmp_path / "t.jsonl"
        calls = []

        def run(config, command, env=None):
            calls.append((command, env))
            durations.write_text(json.dumps({"event": "end", "nodeid": "tests/test_app.py::test_add",
                                             "outcome": "passed", "seconds": 0.5}) + "\n")
            return {"outcome": "passed", "exit": 0, "output": ""}

        monkeypatch.setattr(runners, "_run", run)
        monkeypatch.setattr(runners, "plugins", lambda python, root: {"xdist": True, "pytest_timeout": False})
        token = limits.TARGET.set(limits.Target(durations, 4))
        try:
            outcome = runners.pytest(project.config(), "tests/test_app.py")
        finally:
            limits.TARGET.reset(token)
        command, env = calls[0]
        assert command[-9:] == ["-p", "vitr_test_limits", "--vitr-test-time-limit=80",
                                f"--vitr-durations={durations}", "-n", "4", "--dist", "loadfile", "tests/test_app.py"]
        assert env["PYTHONPATH"].split(os.pathsep)[0] == str(runners.PLUGIN_DIRECTORY)
        assert runners.PLUGIN_DIRECTORY.is_relative_to(Path(vitr.__file__).parent), "the plugin ships in the package"
        assert outcome["plugins"] == {"xdist": True, "pytest_timeout": False}
        assert outcome["durations"] == [{"test": "tests/test_app.py::test_add", "outcome": "passed", "seconds": 0.5}]
        assert outcome["durations_total"] == 1

        monkeypatch.setattr(runners, "plugins", lambda python, root: {"xdist": False, "pytest_timeout": False})
        token = limits.TARGET.set(limits.Target(durations, 4))
        try:
            runners.pytest(project.config(), "tests/test_app.py")
        finally:
            limits.TARGET.reset(token)
        assert "-n" not in calls[1][0], "without pytest-xdist the target runs in one process"
    finally:
        project.close()


def test_probe_reports_xdist_and_pytest_timeout_of_the_interpreter(tmp_path):
    runners._PLUGINS.clear()
    found = runners.plugins(sys.executable, tmp_path)
    import importlib.util
    assert found == {"xdist": importlib.util.find_spec("xdist") is not None,
                     "pytest_timeout": importlib.util.find_spec("pytest_timeout") is not None}
    assert runners.plugins(str(tmp_path / "missing-python"), tmp_path) == {"xdist": False, "pytest_timeout": False}


def test_the_plugin_imports_in_a_bare_interpreter_from_its_directory(tmp_path):
    completed = subprocess.run([sys.executable, "-I", "-c", f"import sys; sys.path.insert(0, {str(runners.PLUGIN_DIRECTORY)!r}); "
                                "import vitr_test_limits; print(vitr_test_limits.BACKSTOP)"],
                               capture_output=True, text=True, timeout=60, cwd=tmp_path)
    assert completed.stdout.strip() == "5.0", completed.stderr


# The pytest plugin --------------------------------------------------------

class FakeSignals:
    SIGALRM = signal.SIGALRM
    ITIMER_REAL = signal.ITIMER_REAL
    SIG_DFL = signal.SIG_DFL

    def __init__(self):
        self.timers, self.handlers = [], []

    def signal(self, number, handler):
        self.handlers.append(handler)
        return "previous"

    def setitimer(self, which, seconds):
        self.timers.append(seconds)


class FakeFaults:
    def __init__(self):
        self.calls = []

    def dump_traceback_later(self, seconds, exit, file):
        self.calls.append(("later", seconds, exit))

    def cancel_dump_traceback_later(self):
        self.calls.append(("cancel",))


class Item:
    nodeid = "tests/test_x.py::test_hangs"


def drive(wrapper):
    """Run an old-style hook wrapper around an inner call."""
    generator = wrapper
    next(generator)
    with pytest.raises(StopIteration):
        generator.send(None)


def test_plugin_holds_setup_call_and_teardown_to_one_budget_and_fails_by_name(monkeypatch):
    fake = FakeClock(0.0)
    monkeypatch.setattr(plugin, "clock", fake)
    signals, faults = FakeSignals(), FakeFaults()
    limits_ = plugin.Limits(80, None, signals=signals, faults=faults)
    protocol = limits_.pytest_runtest_protocol(Item(), None)
    next(protocol)
    assert faults.calls == [("later", 85.0, True)], "the backstop ends a hang outside Python"
    setup = limits_.pytest_runtest_setup(Item())
    next(setup)
    fake.advance(30)
    with pytest.raises(StopIteration):
        setup.send(None)
    call = limits_.pytest_runtest_call(Item())
    next(call)
    assert signals.timers == [80, 0, 50], "setup's 30 s leave the call 50 s"
    with pytest.raises(pytest.fail.Exception) as failed:
        limits_.alarm()
    assert "tests/test_x.py::test_hangs exceeded Vitr's 80 s per-test time limit during call" in str(failed.value)
    assert "Thread " in str(failed.value), "the failure carries every thread's stack"
    with pytest.raises(StopIteration):
        call.send(None)
    assert signals.timers[-1] == 0 and signals.handlers[-1] == "previous"
    with pytest.raises(StopIteration):
        protocol.send(None)
    assert faults.calls[-1] == ("cancel",)


def test_plugin_off_the_main_thread_relies_on_the_backstop(monkeypatch):
    monkeypatch.setattr(plugin, "clock", FakeClock(0.0))
    signals, faults = FakeSignals(), FakeFaults()
    limits_ = plugin.Limits(80, None, signals=signals, faults=faults)
    limits_.deadline = 80.0

    def phase():
        drive(limits_.pytest_runtest_call(Item()))

    worker = threading.Thread(target=phase)
    worker.start()
    worker.join()
    assert signals.timers == [], "no alarm is armed off the main thread"


def test_plugin_without_a_limit_arms_nothing():
    signals, faults = FakeSignals(), FakeFaults()
    limits_ = plugin.Limits(0, None, signals=signals, faults=faults)
    drive(limits_.pytest_runtest_protocol(Item(), None))
    drive(limits_.pytest_runtest_call(Item()))
    assert signals.timers == [] and faults.calls == []


def test_plugin_writes_a_start_and_end_line_per_test(tmp_path, monkeypatch):
    monkeypatch.setattr(plugin, "wall", lambda: 42.0)
    path = tmp_path / "d.jsonl"
    limits_ = plugin.Limits(0, str(path))

    class Report:
        def __init__(self, when, duration, failed=False, skipped=False):
            self.nodeid, self.when, self.duration, self.failed, self.skipped = "t.py::a", when, duration, failed, skipped

    limits_.pytest_runtest_logstart("t.py::a", None)
    for report in (Report("setup", 0.25), Report("call", 1.5, failed=True), Report("teardown", 0.25)):
        limits_.pytest_runtest_logreport(report)
    assert [json.loads(line) for line in path.read_text().splitlines()] == [
        {"event": "start", "nodeid": "t.py::a", "time": 42.0},
        {"event": "end", "nodeid": "t.py::a", "outcome": "failed", "seconds": 2.0}]


# Documentation and version -------------------------------------------------

def test_design_states_the_limits_and_the_version_advanced():
    design = (ROOT / "Vault/docs/design/review-process.md").read_text(encoding="utf-8")
    for phrase in ("[tests.time_limits]", "test_time_limit", "120", "300", "80", "\"defect\": \"test\"",
                   "timed_out", "durations", "pytest-xdist", "vitr_test_limits"):
        assert phrase in design, phrase
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "[tests.time_limits]" in readme
    major, minor, patch = map(int, re.match(r"^(\d+)\.(\d+)\.(\d+)$", vitr.__version__).groups())
    assert (major, minor) == (0, 0) and patch >= 27


# Bounds after the limit ------------------------------------------------------

def test_the_set_waits_at_most_the_grace_after_its_limit_then_errors(project, clock):
    """A killed target that never returns makes the step ERROR after one GRACE, never waited on."""
    path = propose(project, "bug_fix", ("tests/test_app.py", "tests/test_other.py"))
    project.commit("spec")
    release = threading.Event()
    timeouts = []

    def run(config, target):
        if target == "tests/test_app.py":
            release.wait(60)  # stands for a target the limit cannot stop; released below
        return {"outcome": "passed"}

    real_wait = concurrent.futures.wait

    def fake_wait(futures, timeout=None):
        timeouts.append(timeout)
        if len(timeouts) == 1:
            real_wait(futures, return_when=concurrent.futures.FIRST_COMPLETED)  # the free target returns at once
            clock.advance(121)  # the limit passes while the set waits
        done = {f for f in futures if f.done()}
        return done, set(futures) - done

    try:
        with mock.patch.object(steps, "_cores", return_value=4), \
                mock.patch.object(steps.concurrent.futures, "wait", fake_wait), \
                mock.patch.object(extensions, "runner", return_value=run):
            result = steps.test(project.config(), path)
    finally:
        release.set()
    assert timeouts == [120, limits.GRACE], "until the limit, then one grace across every chain"
    assert result["status"] == "ERROR" and "could not stop tests/test_app.py" in result["message"], result
    assert "tests/test_other.py" not in result["message"]


def test_the_plugin_probe_is_killed_by_the_set_limit(clock, tmp_path):
    runners._PLUGINS.clear()
    limit = limits.SetLimit(120)
    limit.expire()
    started = []
    real = subprocess.Popen

    def popen(*args, **kwargs):
        process = real([sys.executable, "-c", "import time; time.sleep(600)"], **kwargs)
        started.append((process, kwargs.get("start_new_session")))
        return process

    token = limits.CURRENT.set(limit)
    try:
        with mock.patch.object(runners.subprocess, "Popen", popen):
            found = runners.plugins(sys.executable, tmp_path)
    finally:
        limits.CURRENT.reset(token)
        runners._PLUGINS.clear()
    (process, session), = started
    assert session is True and process.returncode == -signal.SIGKILL
    assert found == {"xdist": False, "pytest_timeout": False}


def test_a_probe_descendant_holding_its_output_never_holds_the_set(clock, tmp_path):
    """The set kills the probe's group; a descendant in another session keeps the output open, and
    the probe still returns at once."""
    runners._PLUGINS.clear()
    limit = limits.SetLimit(120)
    limit.expire()
    marker = tmp_path / "descendant.pid"
    real = subprocess.Popen
    # The descendant keeps writing to the probe's output; the probe's own output passes the read bound.
    writer = "import sys, time\nwhile True:\n    try:\n        sys.stdout.write('y' * 65536); sys.stdout.flush()\n    except OSError:\n        break\n"
    script = ("import os, subprocess, sys, time; "
              f"child = subprocess.Popen([sys.executable, '-c', {writer!r}], start_new_session=True); "
              f"open({str(marker)!r}, 'w').write(str(child.pid)); sys.stdout.write('x' * 100000); time.sleep(600)")

    def popen(command, **kwargs):
        process = real([sys.executable, "-c", script], **kwargs)
        while not (marker.exists() and marker.read_text()):  # the descendant exists before the limit acts
            pass
        return process

    token = limits.CURRENT.set(limit)
    try:
        with mock.patch.object(runners.subprocess, "Popen", popen):
            found = runners.plugins(sys.executable, tmp_path)
    finally:
        limits.CURRENT.reset(token)
        runners._PLUGINS.clear()
        descendant = int(marker.read_text()) if marker.exists() and marker.read_text() else None
    assert found == {"xdist": False, "pytest_timeout": False}
    assert descendant is not None
    try:
        os.kill(descendant, 0)
    except ProcessLookupError:
        pass  # the closed pipe already ended the writer
    else:
        os.kill(descendant, signal.SIGKILL)


def test_a_probe_past_its_own_timeout_is_killed_reaped_and_its_pipe_closed(tmp_path):
    """The probe's own PROBE_SECONDS bound, on a fake wait: no limit applies and nothing waits in real
    time, and a descendant in another session holding the probe's pipe does not hold `plugins()`."""
    runners._PLUGINS.clear()
    real = subprocess.Popen
    seen = []
    marker = tmp_path / "descendant.pid"
    script = ("import subprocess, sys, time; "
              "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)'], start_new_session=True); "
              f"open({str(marker)!r}, 'w').write(str(child.pid)); time.sleep(600)")

    class Overdue:
        """A real sleeping probe, its descendant holding the pipe, whose bounded wait reports the timeout at once."""

        def __init__(self, command, **kwargs):
            self.process = real([sys.executable, "-c", script], **kwargs)
            self.pid, self.stdout = self.process.pid, self.process.stdout
            seen.append(self)
            while not (marker.exists() and marker.read_text()):  # the descendant holds the pipe now
                pass

        @property
        def returncode(self):
            return self.process.returncode

        def wait(self, timeout=None):
            if timeout is not None:
                assert timeout == runners.PROBE_SECONDS
                raise subprocess.TimeoutExpired("probe", timeout)
            return self.process.wait()

        def kill(self):
            self.process.kill()

    try:
        with mock.patch.object(runners.subprocess, "Popen", Overdue):
            found = runners.plugins(sys.executable, tmp_path)
        descendant = int(marker.read_text())
        os.kill(descendant, 0)  # still alive and holding the pipe when plugins() returned
    finally:
        runners._PLUGINS.clear()
        if marker.exists() and marker.read_text():
            os.kill(int(marker.read_text()), signal.SIGKILL)
    (probe,) = seen
    assert found == {"xdist": False, "pytest_timeout": False}
    assert probe.returncode == -signal.SIGKILL, "the overdue probe is killed and reaped"
    assert probe.stdout.closed, "its output pipe is closed without reading"


def test_a_killed_target_whose_descendant_holds_its_pipes_returns_after_the_drain_grace(clock, tmp_path, monkeypatch):
    monkeypatch.setattr(limits, "DRAIN_GRACE", 0.01)
    marker = tmp_path / "descendant.pid"
    script = ("import subprocess, sys, time; "
              "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)'], start_new_session=True); "
              f"open({str(marker)!r}, 'w').write(str(child.pid)); time.sleep(600)")
    limit = limits.SetLimit(120)
    outcomes = []

    def target():
        token = limits.CURRENT.set(limit)
        try:
            outcomes.append(diagnostics.run(tmp_path, [sys.executable, "-c", script]))
        finally:
            limits.CURRENT.reset(token)

    worker = threading.Thread(target=target)
    worker.start()
    try:
        while not (marker.exists() and marker.read_text()):  # the descendant holds the pipes now
            pass
        limit.expire()
        worker.join()
    finally:
        if marker.exists() and marker.read_text():
            os.kill(int(marker.read_text()), signal.SIGKILL)
    (outcome,) = outcomes
    assert outcome["outcome"] == "failed" and outcome["timed_out"] is True and outcome["exit"] == -signal.SIGKILL


def test_the_plugin_in_real_pytest_fails_an_alarmed_test_by_name_and_writes_its_lines(tmp_path):
    """Real pytest with the shipped plugin; the test raises the alarm itself, so nothing waits."""
    (tmp_path / "test_alarmed.py").write_text(
        "import os, signal, pytest\n\n"
        "@pytest.fixture\ndef alarmed_setup():\n    os.kill(os.getpid(), signal.SIGALRM)\n    yield\n\n"
        "def test_fine():\n    pass\n\n"
        "def test_call():\n    os.kill(os.getpid(), signal.SIGALRM)\n\n"
        "def test_setup(alarmed_setup):\n    pass\n")
    durations = tmp_path / "d.jsonl"
    environment = {**os.environ, "PYTHONPATH": str(runners.PLUGIN_DIRECTORY)}
    completed = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--rootdir", str(tmp_path), "-c", os.devnull,
         "-p", "vitr_test_limits", "--vitr-test-time-limit=80", f"--vitr-durations={durations}", "test_alarmed.py"],
        cwd=tmp_path, env=environment, capture_output=True, text=True, timeout=120)
    assert completed.returncode == 1, completed.stdout + completed.stderr
    assert "test_alarmed.py::test_call exceeded Vitr's 80 s per-test time limit during call" in completed.stdout
    assert "test_alarmed.py::test_setup exceeded Vitr's 80 s per-test time limit during setup" in completed.stdout
    assert "Thread " in completed.stdout
    ended = {row["test"]: row["outcome"] for row in limits.read_durations(durations)}
    assert ended == {"test_alarmed.py::test_fine": "passed", "test_alarmed.py::test_call": "failed",
                     "test_alarmed.py::test_setup": "failed"}
