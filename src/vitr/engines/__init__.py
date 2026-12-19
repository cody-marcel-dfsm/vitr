"""Reviewer process adapters.

An engine is a callable::

    run(request: EngineRequest) -> EngineAnswer

that launches one isolated, read-only reviewer process and returns its JSON answer and the
model that produced it. Engines are registered under the `vitr.engines` entry point group.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..errors import EngineError, EngineTimeout


@dataclass(frozen=True)
class EngineRequest:
    prompt: str
    schema: dict[str, Any]
    cwd: Path
    run_dir: Path
    timeout: int
    model: str | None = None
    effort: str | None = None
    read_dirs: tuple[Path, ...] = field(default_factory=tuple)
    delivery_sha256: str | None = None
    review_deadline: float | None = None
    review_progress: str | None = None


@dataclass(frozen=True)
class EngineAnswer:
    answer: dict[str, Any]
    model: str


def launch(command: list[str], request: EngineRequest, label: str) -> subprocess.CompletedProcess:
    """Run the reviewer with the prompt on stdin; keep its output in the run directory."""
    try:
        done = subprocess.run(command, input=request.prompt, capture_output=True, text=True,
                              cwd=request.cwd, timeout=request.timeout)
    except subprocess.TimeoutExpired as expired:
        (request.run_dir / "engine.stdout").write_text(_text(expired.stdout), encoding="utf-8")
        (request.run_dir / "engine.stderr").write_text(_text(expired.stderr), encoding="utf-8")
        raise EngineTimeout(f"{label} reviewer exceeded its {request.timeout}s budget") from None
    except FileNotFoundError:
        raise EngineError(f"The {label} command is not installed") from None
    (request.run_dir / "engine.stdout").write_text(done.stdout or "", encoding="utf-8")
    (request.run_dir / "engine.stderr").write_text(done.stderr or "", encoding="utf-8")
    if done.returncode != 0:
        tail = (done.stderr or done.stdout or "")[-1500:]
        raise EngineError(f"{label} reviewer exited {done.returncode}: {tail}")
    return done


def _text(value: str | bytes | None) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value or ""
