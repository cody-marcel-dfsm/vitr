"""The project's knowledge, read live for every assessment."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from . import extensions
from .config import Config
from .errors import ConfigError

TEXT_SUFFIXES = {".md", ".txt", ".rst", ".toml", ".json", ".yaml", ".yml"}


@dataclass
class Context:
    """What one assessment reads from the corpus."""

    authorities: dict[str, str] = field(default_factory=dict)
    sections: dict[str, str] = field(default_factory=dict)
    retrieved: list[dict[str, str]] = field(default_factory=list)
    listings: dict[str, list[str]] = field(default_factory=dict)

    def private_texts(self) -> list[str]:
        return [*self.authorities.values(), *self.sections.values(), *(r["text"] for r in self.retrieved)]


def _read(config: Config, relative: str) -> str:
    path = config.path(relative)
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ConfigError(f"Corpus file {relative} does not exist") from None


def _listing(config: Config, relative: str | None) -> list[str]:
    if not relative:
        return []
    directory = config.path(relative)
    if not directory.is_dir():
        raise ConfigError(f"Corpus directory {relative} does not exist")
    return sorted(str(p.relative_to(config.root)) for p in directory.rglob("*")
                  if p.is_file() and p.suffix in TEXT_SUFFIXES)


def section(text: str, heading: str) -> str | None:
    """The Markdown section under `heading`, up to the next heading of the same or higher level."""
    lines = text.splitlines()
    for index, line in enumerate(lines):
        match = re.match(r"^(#+)\s+(.*?)\s*$", line)
        if match and match.group(2) == heading:
            level = len(match.group(1))
            end = len(lines)
            for later in range(index + 1, len(lines)):
                other = re.match(r"^(#+)\s", lines[later])
                if other and len(other.group(1)) <= level:
                    end = later
                    break
            return "\n".join(lines[index:end]).strip()
    return None


def topics(config: Config) -> dict[str, list[str]]:
    if not config.topics:
        return {}
    try:
        data = tomllib.loads(_read(config, config.topics))
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{config.topics}: {error}") from None
    table = data.get("topics", data)
    out = {}
    for term, refs in table.items():
        if not isinstance(refs, list) or not all(isinstance(r, str) and "#" in r for r in refs):
            raise ConfigError(f"{config.topics}: {term} must list 'path#Heading' references")
        out[term] = refs
    return out


def check_topics(config: Config) -> list[str]:
    """Every topic reference whose document or heading does not exist."""
    problems = []
    for term, refs in topics(config).items():
        for ref in refs:
            path, heading = ref.split("#", 1)
            if not config.path(path).is_file():
                problems.append(f"topic {term!r}: {path} does not exist")
            elif section(_read(config, path), heading) is None:
                problems.append(f"topic {term!r}: {path} has no heading {heading!r}")
    return problems


def gather(config: Config, text: str) -> Context:
    """Read the corpus for an assessment of `text`."""
    problems = check_topics(config)
    if problems:
        raise ConfigError("; ".join(problems))
    context = Context()
    for relative in config.authorities:
        context.authorities[relative] = _read(config, relative)
    lowered = text.lower()
    for term, refs in topics(config).items():
        if re.search(r"(?<!\w)" + re.escape(term.lower()) + r"(?!\w)", lowered):
            for ref in refs:
                path, heading = ref.split("#", 1)
                context.sections[ref] = section(_read(config, path), heading) or ""
    context.listings = {
        "decisions": _listing(config, config.decisions),
        "history": _listing(config, config.history),
        "patterns": _listing(config, config.patterns),
    }
    if config.index:
        retriever = extensions.retriever(config)
        context.retrieved = retriever.query(text, limit=8)
    return context


def documents(config: Config) -> list[tuple[str, str]]:
    """Every corpus document as (path, text), for building an index."""
    paths = list(config.authorities)
    for relative in (config.decisions, config.history, config.patterns):
        paths.extend(_listing(config, relative))
    return [(path, _read(config, path)) for path in dict.fromkeys(paths)]
