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
