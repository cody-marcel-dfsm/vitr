"""Extensions discovered through Python entry points.

- `vitr.engines`: reviewer process adapters.
- `vitr.retrievers`: index kinds. A factory `(config, settings)` returns an object with
  `build(documents, directory) -> {"chunks": n}` and `query(directory, text, limit)`.
- `vitr.runners`: test runners.
- `vitr.checks`: deterministic checks added to proposal and review steps.
"""

from __future__ import annotations

from importlib.metadata import entry_points
from typing import Any

from .config import Config
from .errors import ConfigError

GROUPS = ("vitr.engines", "vitr.retrievers", "vitr.runners", "vitr.checks")


def load(group: str, name: str) -> Any:
    for point in entry_points(group=group):
        if point.name == name:
            return point.load()
    raise ConfigError(f"No {group} extension named {name!r} is installed")


def names(group: str) -> list[str]:
    return sorted(point.name for point in entry_points(group=group))


def engine(name: str):
    return load("vitr.engines", name)


def runner(name: str):
    return load("vitr.runners", name)


def retriever(config: Config, name: str):
    """The retriever of configured index `name`, given the index's own settings."""
    index = config.indexes[name]
    factory = load("vitr.retrievers", index.kind)
    return factory(config, dict(index.settings))


def checks() -> list[Any]:
    return [point.load() for point in sorted(entry_points(group="vitr.checks"), key=lambda p: p.name)]
