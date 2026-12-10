"""Test runners. A runner is `run(config, target) -> {"outcome": "passed" | "failed", ...}`.

`config.root` is the directory the tests run in: the candidate copy of a commit."""

from __future__ import annotations

import configparser
import os
import subprocess
import sys
import tomllib
from pathlib import Path

from ..config import Config
from ..errors import VitrError

OUTPUT_TAIL = 4000


def _run(config: Config, command: list[str]) -> dict:
    try:
        done = subprocess.run(command, cwd=config.root, capture_output=True, text=True)
    except OSError as error:
        raise VitrError(f"Could not start {command[0]}: {error}") from error
    return {"outcome": "passed" if done.returncode == 0 else "failed", "exit": done.returncode,
            "output": (done.stdout + done.stderr)[-OUTPUT_TAIL:]}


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


def pytest(config: Config, target: str) -> dict:
    """Run one pytest target with its root directory, configuration and conftest files taken from
    `config.root` only: nothing above it, such as a working tree around the candidate copy, is read."""
    root = str(config.root)
    pinned = ["--rootdir", root, "--confcutdir", root, "-c", _pytest_config(config.root)]
    return _run(config, [config.python or sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                         *pinned, target])


def node(config: Config, target: str) -> dict:
    return _run(config, ["node", "--test", target])


def _path_problems(config: Config, target: str, scope: list[str], *, selectors: bool) -> list[str]:
    """Validate a runner's single path argument without importing or executing tests."""
    if not isinstance(target, str) or not target.strip():
        return ["target must name one nonblank test path"]
    if not selectors and "::" in target:
        return ["node test targets do not accept pytest :: selectors"]
    path = target.split("::", 1)[0] if selectors else target
    if not path or path.startswith("-"):
        return ["target must be a test path, not an option or empty selector"]
    root = config.root.resolve()
    candidate = (root / path).resolve()
    try:
        relative = candidate.relative_to(root).as_posix()
    except ValueError:
        return ["test path must stay inside the project root"]
    if candidate.is_file() or candidate.is_dir():
        return []
    # Only exact declarations admit a future path; broad source globs do not turn
    # misspelled existing targets into prospective tests.
    declared = any(value.rstrip("/") in (path.rstrip("/"), relative) for value in scope)
    command = path.split(None, 1)[0] in ("pytest", "python", "python3", "node", "npm", "npx", "sh", "bash")
    if declared and not command and ("/" in path or Path(path).suffix):
        return []
    return [f"test path {path!r} does not exist and is not an exact declared future test path"]


def _pytest_target(config: Config, target: str, scope: list[str]) -> list[str]:
    return _path_problems(config, target, scope, selectors=True)


def _node_target(config: Config, target: str, scope: list[str]) -> list[str]:
    return _path_problems(config, target, scope, selectors=False)


pytest.validate_target = _pytest_target
node.validate_target = _node_target
