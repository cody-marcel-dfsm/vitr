"""Client skills: installed into a project's agent skill directories, or bundled as plugins."""

from __future__ import annotations

import json
import shutil
from importlib.resources import as_file, files
from pathlib import Path

from . import __version__

TARGETS = (".agents/skills", ".claude/skills")
MARKER = ".vitr-version"
DESCRIPTION = "Ask, propose, build to a sealed specification and review changes with Vitr."


def _source():
    return files("vitr").joinpath("skills")


def names() -> list[str]:
    return sorted(entry.name for entry in _source().iterdir() if entry.is_dir())


def _copy(name: str, destination: Path) -> None:
    with as_file(_source().joinpath(name)) as source:
        if destination.exists():
            shutil.rmtree(destination)
        shutil.copytree(source, destination)
    (destination / MARKER).write_text(__version__ + "\n", encoding="utf-8")


def install(root: Path) -> dict:
    installed, skipped = [], []
    for target in TARGETS:
        for name in names():
            destination = root / target / name
            if destination.exists() and not (destination / MARKER).exists():
                skipped.append(f"{target}/{name} exists and is not a Vitr skill")
                continue
            _copy(name, destination)
            installed.append(f"{target}/{name}")
    return {"step": "skills install", "class": "deterministic", "status": "COMPLETE", "verdict": None,
            "version": __version__, "installed": installed, "skipped": skipped}


def check(root: Path) -> dict:
    stale, missing = [], []
    for target in TARGETS:
        for name in names():
            marker = root / target / name / MARKER
            if not marker.exists():
                missing.append(f"{target}/{name}")
            elif marker.read_text(encoding="utf-8").strip() != __version__:
                stale.append(f"{target}/{name} ({marker.read_text(encoding='utf-8').strip()})")
    current = not stale and not missing
    return {"step": "skills check", "class": "deterministic", "status": "COMPLETE",
            "verdict": "APPROVED" if current else "REJECTED", "version": __version__,
            "stale": stale, "missing": missing}


def bundle(client: str, out: Path) -> dict:
    """Write a Claude Code or Codex plugin holding the client skills and the MCP server."""
    out.mkdir(parents=True, exist_ok=True)
    for name in names():
        _copy(name, out / "skills" / name)
    manifest = {"name": "vitr", "version": __version__, "description": DESCRIPTION,
                "homepage": "https://github.com/cody-marcel-dfsm/vitr", "license": "Apache-2.0",
                "keywords": ["architecture", "review", "specification"], "skills": "./skills/",
                "mcpServers": "./.mcp.json"}
    directory = out / (".claude-plugin" if client == "claude" else ".codex-plugin")
    directory.mkdir(exist_ok=True)
    (directory / "plugin.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    servers = {"mcpServers": {"vitr": {"command": "vitr", "args": ["mcp"]}}}
    (out / ".mcp.json").write_text(json.dumps(servers, indent=2) + "\n", encoding="utf-8")
    return {"step": "skills bundle", "class": "deterministic", "status": "COMPLETE", "verdict": None,
            "client": client, "out": str(out), "skills": names()}
