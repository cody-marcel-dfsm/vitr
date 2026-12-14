"""`vitr init`: a starter configuration, reviewer instructions and the client skills."""

from __future__ import annotations

from pathlib import Path

from . import skills
from .config import CONFIG_NAME, STATE_DIR

STARTER = """\
[project]
name = "{name}"
specs = "specs"

[corpus]
authorities = ["docs/architecture.md"]
decisions = "docs/decisions/"

[reviewer]
instructions = "docs/vitr-reviewer.md"
engines = ["claude"]
models = {{ claude = "claude-haiku-5-5" }}
efforts = {{ claude = "medium" }}

[change_classes]
docs = {{ tests = "changed" }}
bug_fix = {{ tests = "spec" }}
feature = {{ tests = "spec", layers = ["unit"] }}

[code]
include = ["src/**", "tests/**"]

[tests]
runner = "pytest"
layers = {{ unit = "tests/" }}

[classifications]
protected_effects = []

[review]
cohort_paths = 40

[policy.implementation]
allow = ["deterministic", "model"]
decides = ["deterministic", "model"]

[policy.build]
allow = ["deterministic"]
decides = ["deterministic"]
"""

INSTRUCTIONS = """\
# Reviewer instructions for {name}

What this project protects, what a good change looks like here, and what always counts as high risk.
"""


def init(root: Path) -> dict:
    written = []
    config = root / CONFIG_NAME
    if not config.exists():
        config.write_text(STARTER.format(name=root.name), encoding="utf-8")
        written.append(CONFIG_NAME)
    instructions = root / "docs" / "vitr-reviewer.md"
    if not instructions.exists():
        instructions.parent.mkdir(parents=True, exist_ok=True)
        instructions.write_text(INSTRUCTIONS.format(name=root.name), encoding="utf-8")
        written.append("docs/vitr-reviewer.md")
    ignore = root / ".gitignore"
    lines = ignore.read_text(encoding="utf-8").splitlines() if ignore.exists() else []
    if f"{STATE_DIR}/" not in lines:
        with open(ignore, "a", encoding="utf-8") as stream:
            if lines and lines[-1] != "":
                stream.write("\n")
            stream.write(f"{STATE_DIR}/\n")
        written.append(".gitignore")
    installed = skills.install(root)
    return {"step": "init", "class": "deterministic", "status": "COMPLETE", "verdict": None,
            "written": written, "skills": installed["installed"], "skipped": installed["skipped"]}
