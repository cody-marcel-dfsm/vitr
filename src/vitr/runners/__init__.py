"""Test runners. A runner is `run(config, target) -> {"outcome": "passed" | "failed", ...}`.

`config.root` is the directory the tests run in: the candidate copy of a commit."""

from __future__ import annotations

import configparser
import json
import os
import re
import subprocess
import sys
import threading
import tomllib
from pathlib import Path

from .. import diagnostics, execution_source, limits
from ..config import Config
from ..errors import VitrError

OUTPUT_TAIL = diagnostics.TAIL


def _run(config: Config, command: list[str], env: dict[str, str] | None = None) -> dict:
    return diagnostics.run(config.root, command, env)


def _pytest_config(root: Path) -> str:
    """The configuration file pytest would accept in `root` itself, in pytest's order, or an empty one.

    pytest.toml, .pytest.toml, pytest.ini and .pytest.ini always count; pyproject.toml counts with a
    `[tool.pytest]` table, tox.ini with `[pytest]` and setup.cfg with `[tool:pytest]`."""
    for name in ("pytest.toml", ".pytest.toml", "pytest.ini", ".pytest.ini"):
        if (root / name).is_file():
            return str(root / name)
    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        try:
            tool = tomllib.loads(pyproject.read_text(encoding="utf-8")).get("tool", {})
        except (tomllib.TOMLDecodeError, UnicodeDecodeError):
            tool = {}
        if isinstance(tool, dict) and "pytest" in tool:
            return str(pyproject)
    for name, section in (("tox.ini", "pytest"), ("setup.cfg", "tool:pytest")):
        path = root / name
        if path.is_file():
            parser = configparser.ConfigParser(interpolation=None)
            try:
                parser.read(path, encoding="utf-8")
            except (configparser.Error, UnicodeDecodeError):
                continue
            if parser.has_section(section):
                return str(path)
    return os.devnull


DURATIONS = ("--durations=20", "--durations-min=1.0")
PLUGIN = "vitr_test_limits"
PLUGIN_DIRECTORY = Path(__file__).resolve().parent / "pytest_plugin"
PROBE = ("import importlib.util as u, json; "
         "print(json.dumps({n: u.find_spec(n) is not None for n in ('xdist', 'pytest_timeout')}))")
PROBE_SECONDS = 30
PROBE_BYTES = 4096
_PLUGINS: dict[str, dict[str, bool]] = {}
_PROBING = threading.Lock()


def plugins(python: str, root: Path) -> dict[str, bool]:
    """Whether the interpreter, started in `root`, has pytest-xdist and pytest-timeout; probed once
    per interpreter and root."""
    key = f"{python}\0{root}"
    with _PROBING:
        if key not in _PLUGINS:
            found = {"xdist": False, "pytest_timeout": False}
            # The probe is a runner process like any other: the set's time limit kills it. Vitr waits on
            # the process, never on its pipe, then reads at most PROBE_BYTES already written and closes
            # the pipe, so a descendant holding the output open neither holds the set nor keeps a sink.
            limit = limits.CURRENT.get()
            process = None
            try:
                process = subprocess.Popen([python, "-c", PROBE], cwd=root, stdout=subprocess.PIPE,
                                           stderr=subprocess.DEVNULL, start_new_session=True)
                if limit is not None:
                    limit.register(process)
                process.wait(timeout=PROBE_SECONDS)
                os.set_blocking(process.stdout.fileno(), False)
                try:
                    data = process.stdout.read(PROBE_BYTES) or b""
                finally:
                    process.stdout.close()
                lines = data.decode("utf-8", "replace").strip().splitlines()
                reported = json.loads(lines[-1]) if process.returncode == 0 else {}
                found.update({name: reported.get(name) is True for name in found})
            except (OSError, ValueError, IndexError, AttributeError, subprocess.SubprocessError):
                if process is not None:
                    limits.kill(process)
                    process.wait()
                    if process.stdout is not None:
                        process.stdout.close()
            finally:
                if limit is not None and process is not None:
                    limit.unregister(process)
            _PLUGINS[key] = found
        return dict(_PLUGINS[key])


def _environment() -> dict[str, str]:
    """The caller's environment with Vitr's plugin directory first on PYTHONPATH."""
    environment = dict(os.environ)
    existing = environment.get("PYTHONPATH")
    environment["PYTHONPATH"] = str(PLUGIN_DIRECTORY) + (os.pathsep + existing if existing else "")
    return environment


def pytest(config: Config, target: str) -> dict:
    """Run one pytest target with its root directory, configuration and conftest files taken from
    `config.root` only: nothing above it, such as a working tree around the candidate copy, is read.

    Vitr's plugin holds each test to `[tests] test_time_limit`; in a limited set the target's tests
    also write their durations, and with pytest-xdist and two or more cores for the target its
    files spread over `-n` workers."""
    unsafe = _target_safety(config, target, selectors=True)
    if unsafe:
        return {"outcome": "failed", "exit": 2, "output": "; ".join(unsafe)}
    root = str(config.root)
    python = config.python or sys.executable
    found = plugins(python, config.root)
    pinned = ["--rootdir", root, "--confcutdir", root, "-c", _pytest_config(config.root)]
    place = limits.TARGET.get()
    timing = ["-p", PLUGIN, f"--vitr-test-time-limit={config.test_time_limit:g}"]
    if place is not None and place.durations is not None:
        timing.append(f"--vitr-durations={place.durations}")
    # Workers receive the execution-source facts through the plugin's Linux memfd copy, so a target
    # carrying facts spreads only on Linux.
    facts_reach = sys.platform.startswith("linux") or execution_source.VARIABLE not in os.environ
    spread = ["-n", str(place.workers), "--dist", "loadfile"] if (
        place is not None and place.workers >= 2 and found["xdist"] and facts_reach) else []
    # The slowest tests of one second or more close the output, so the recorded tail names them.
    outcome = _run(config, [python, "-m", "pytest", "-q", "-p", "no:cacheprovider", *pinned, *DURATIONS,
                            *timing, *spread, target], _environment())
    outcome = {**outcome, "plugins": found}
    if place is not None and place.durations is not None:
        durations = limits.read_durations(place.durations, limits.wall())
        outcome.update(durations=durations[:limits.DURATIONS], durations_total=len(durations))
    return outcome


def node(config: Config, target: str) -> dict:
    unsafe = _target_safety(config, target, selectors=False)
    if unsafe:
        return {"outcome": "failed", "exit": 2, "output": "; ".join(unsafe)}
    return _run(config, ["node", "--test", target])


def _target_safety(config: Config, target: str, *, selectors: bool) -> list[str]:
    if not isinstance(target, str) or not target.strip() or "\0" in target:
        return ["target must name one nonblank test path without NUL"]
    if not selectors and "::" in target:
        return ["node test targets do not accept pytest :: selectors"]
    if not selectors and any(character in target for character in "*?[]{}"):
        return ["node test targets must name one literal path without glob metacharacters"]
    path = target.split("::", 1)[0] if selectors else target
    if not path.strip() or path.startswith("-"):
        return ["target must be a test path, not an option or empty selector"]
    value = Path(path)
    if value.is_absolute():
        return ["test path must be root-relative to evaluate the committed candidate"]
    root = config.root.resolve()
    candidate = root / value
    try:
        candidate.resolve().relative_to(root)
    except ValueError:
        return ["test path must stay inside the project root"]
    # Reject symlink components and collected directory descendants before either
    # proposal approval or execution; absolute symlinks otherwise escape the copy.
    current = root
    for part in value.parts:
        current = current / part
        if current.is_symlink():
            return ["test paths must not traverse symlinks"]
    if candidate.is_dir() and any(item.is_symlink() for item in candidate.rglob("*")):
        return ["test directories must not contain symlinks"]
    return []


def _path_problems(config: Config, target: str, scope: list[str], *, selectors: bool) -> list[str]:
    """Validate a runner's single path argument without importing or executing tests."""
    unsafe = _target_safety(config, target, selectors=selectors)
    if unsafe:
        return unsafe
    path = target.split("::", 1)[0] if selectors else target
    candidate = config.root / path
    if candidate.is_file() or candidate.is_dir():
        return []
    relative = candidate.resolve().relative_to(config.root.resolve()).as_posix()
    declared = any(value.rstrip("/") in (path.rstrip("/"), relative) for value in scope)
    command = path.split(None, 1)[0] in ("pytest", "python", "python3", "node", "npm", "npx", "sh", "bash")
    literal = not any(character in path for character in "*?[]")
    command = command or re.search(r"\s--?\S", path) is not None
    explicit = "/" in path or not any(character.isspace() for character in path)
    if declared and literal and not command and explicit:
        return []
    return [f"test path {path!r} does not exist and is not an exact literal declared future test path"]


def _pytest_target(config: Config, target: str, scope: list[str]) -> list[str]:
    return _path_problems(config, target, scope, selectors=True)


def _node_target(config: Config, target: str, scope: list[str]) -> list[str]:
    return _path_problems(config, target, scope, selectors=False)


pytest.validate_target = _pytest_target
node.validate_target = _node_target
