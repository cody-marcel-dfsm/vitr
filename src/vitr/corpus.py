"""The project's knowledge, read live for every assessment."""

from __future__ import annotations

import posixpath
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from . import extensions, gitio, indexes
from .canonical import canonical, sha256
from .config import STATE_DIR, Config
from .errors import ConfigError, VitrError

TEXT_SUFFIXES = {".md", ".txt", ".rst", ".toml", ".json", ".yaml", ".yml"}
RETRIEVE_LIMIT = 8


@dataclass
class Context:
    """What one assessment reads from the corpus."""

    authorities: dict[str, str] = field(default_factory=dict)
    sections: dict[str, str] = field(default_factory=dict)
    retrieved: list[dict[str, str]] = field(default_factory=list)  # each with index, source and text
    listings: dict[str, list[str]] = field(default_factory=dict)

    def private_texts(self) -> list[str]:
        return [*self.authorities.values(), *self.sections.values(), *(r["text"] for r in self.retrieved)]


def _read(config: Config, relative: str) -> str:
    path = config.path(relative)
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ConfigError(f"Corpus file {relative} does not exist") from None
    except UnicodeDecodeError as error:
        raise ConfigError(f"Corpus file {relative} is not UTF-8 text: {error}") from None
    except OSError as error:
        raise ConfigError(f"Corpus file {relative} cannot be read: {error}") from None


def _listing(config: Config, relative: str | None) -> list[str]:
    if not relative:
        return []
    directory = config.path(relative)
    if not directory.is_dir():
        raise ConfigError(f"Corpus directory {relative} does not exist")
    return sorted(p.relative_to(config.root).as_posix() for p in directory.rglob("*")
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
    for name in config.indexes:
        context.retrieved.extend(retrieve(config, name, text))
    return context


def retrieve(config: Config, name: str, text: str) -> list[dict[str, str]]:
    """Query the live build of one index, nearest first. Never builds, and never falls back to another index."""
    with indexes.open_current(config, name) as directory:
        try:
            found = extensions.retriever(config, name).query(directory, text, RETRIEVE_LIMIT)
        except VitrError as error:
            raise VitrError(f"Querying index {name} failed: {error}; run `vitr reindex` to rebuild it") from error
        except Exception as error:
            raise VitrError(f"Querying index {name} failed: {type(error).__name__}: {error}; "
                            "run `vitr reindex` to rebuild it") from error
    if not isinstance(found, list) or len(found) > RETRIEVE_LIMIT or not all(
            isinstance(item, dict) and set(item) == {"source", "text"}
            and isinstance(item["source"], str) and isinstance(item["text"], str) for item in found):
        raise VitrError(f"The {config.indexes[name].kind} retriever of index {name} returned an invalid query "
                        f"result; it must be at most {RETRIEVE_LIMIT} items with string source and text. "
                        "Run `vitr reindex` after correcting the retriever")
    return [{"index": name, "source": item["source"], "text": item["text"]} for item in found]


def _code(config: Config) -> list[str]:
    """The project's current files that `[code]` classifies as code, outside Vitr's own state."""
    listed = gitio.git(config.root, "ls-files", "-z", "--cached", "--others", "--exclude-standard", binary=True)
    paths = set()
    for raw in listed.split(b"\0"):
        if not raw:
            continue
        path = raw.decode("utf-8")
        if path == STATE_DIR or path.startswith(STATE_DIR + "/"):
            continue
        if gitio.matches(path, config.code_include) and not gitio.matches(path, config.code_exclude) \
                and config.path(path).is_file():
            paths.add(path)
    return sorted(paths)


def _relative(config: Config, path: str) -> str:
    """`path` as a normalized project-relative POSIX path."""
    normal = posixpath.normpath(path)
    if posixpath.isabs(normal) or normal == ".." or normal.startswith("../") or normal == ".":
        raise ConfigError(f"Corpus file {path} is not a file inside the project")
    return normal


def documents(config: Config, sources: tuple[str, ...]) -> list[tuple[str, str]]:
    """The current documents of the named sources as sorted, unique (path, text) pairs."""
    paths: list[str] = []
    for source in sources:
        if source == "authorities":
            paths.extend(config.authorities)
        elif source == "code":
            paths.extend(_code(config))
        else:
            paths.extend(_listing(config, getattr(config, source)))
    unique = sorted({_relative(config, path) for path in paths})
    return [(path, _read(config, path)) for path in unique]


def digest(documents: list[tuple[str, str]]) -> str:
    """`sources_sha256`: the digest of the sorted list of each document's path and text digest."""
    return sha256(canonical([[path, sha256(text)] for path, text in documents]))
