"""Test runners. A runner is `run(config, target) -> {"outcome": "passed" | "failed", ...}`.

`config.root` is the directory the tests run in: the candidate copy of a commit."""

from __future__ import annotations

import os
import subprocess
import sys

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


PYTEST_CONFIGS = ("pytest.ini", ".pytest.ini", "pyproject.toml", "tox.ini", "setup.cfg")


def pytest(config: Config, target: str) -> dict:
    """Run one pytest target with its root directory, configuration and conftest files taken from
    `config.root` only: nothing above it, such as a working tree around the candidate copy, is read."""
    root = str(config.root)
    pinned = ["--rootdir", root, "--confcutdir", root]
    if not any((config.root / name).is_file() for name in PYTEST_CONFIGS):
        pinned += ["-c", os.devnull]
    return _run(config, [config.python or sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                         *pinned, target])


def node(config: Config, target: str) -> dict:
    return _run(config, ["node", "--test", target])
