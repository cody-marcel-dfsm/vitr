"""Test runners. A runner is `run(config, target) -> {"outcome": "passed" | "failed", ...}`."""

from __future__ import annotations

import subprocess
import sys

from ..config import Config

OUTPUT_TAIL = 4000


def _run(config: Config, command: list[str]) -> dict:
    done = subprocess.run(command, cwd=config.root, capture_output=True, text=True)
    return {"outcome": "passed" if done.returncode == 0 else "failed", "exit": done.returncode,
            "output": (done.stdout + done.stderr)[-OUTPUT_TAIL:]}


def pytest(config: Config, target: str) -> dict:
    return _run(config, [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", target])


def node(config: Config, target: str) -> dict:
    return _run(config, ["node", "--test", target])
