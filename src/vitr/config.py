"""Loading and checking a project's `vitr.toml`."""

from __future__ import annotations

import re
import hashlib
import tomllib
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from .errors import ConfigError

CONFIG_NAME = "vitr.toml"
STATE_DIR = ".vitr"
CLASSES = ("deterministic", "model")
POLICY_KEYS = ("allow", "decides", "change_classes", "require")
TEST_MODES = ("changed", "spec")
DEFAULT_COHORT_PATHS = 40
COHORT_NAME = re.compile(r"^[A-Za-z0-9_-]+$")
INDEX_NAME = re.compile(r"^[A-Za-z0-9_-]+\Z")
INDEX_SOURCES = ("authorities", "decisions", "history", "patterns", "code")
DOCUMENTS = "documents."  # an index source `documents.<group>` names one `[corpus.documents]` group
RESERVED_DIRECTORIES = (STATE_DIR, ".git")
INDEX_LOCATION_KEYS = ("path", "collection")
FIELD_NAME = re.compile(r"^[a-z][a-z0-9_]*\Z")


RANKING_ENGINES = ("reviewer", "jev")
RANKING_KEYS = ("engine", "criteria", "jev")
JEV_KEYS = ("command", "timeout")
CRITERION_KEYS = ("id", "instruction", "levels", "weight")
# Owner direction, Cody, 2026-12-17: "25s is what call to Vitr must stop in."
MAX_JEV_TIMEOUT = 25
DEFAULT_JEV_TIMEOUT = MAX_JEV_TIMEOUT
# Vitr's default ranking criteria: how well an alternative serves the project, in Jev's criterion shape.
DEFAULT_CRITERIA = (
    {"id": "fit", "instruction": "How well does the proposal follow the project's constitution, architecture and "
     "decisions?", "levels": ["Conflicts with them", "Follows some", "Follows most", "Follows them fully"],
     "weight": 35},
    {"id": "correct", "instruction": "How likely is the proposed change to solve the stated problem correctly, "
     "for its stated cause?", "levels": ["Unlikely", "Partly", "Mostly", "Fully, with evidence"], "weight": 30},
    {"id": "complete", "instruction": "How completely does it specify behavior, affected paths and the tests that "
     "prove it?", "levels": ["Vague", "Partly specified", "Mostly specified", "Fully specified and testable"],
     "weight": 20},
    {"id": "simple", "instruction": "How small and simple is the change for what it achieves?",
     "levels": ["Much larger than needed", "Larger than needed", "Close to minimal", "Minimal"], "weight": 15},
)


@dataclass(frozen=True)
class Ranking:
    """`[ranking]`: the default ranking engine, the criteria and the operator's optional Jev command."""
    engine: str = "reviewer"
    criteria: tuple[dict[str, Any], ...] = DEFAULT_CRITERIA
    jev_command: tuple[str, ...] = ()
    jev_timeout: int = DEFAULT_JEV_TIMEOUT


# Owner direction (Cody, 2026-12-29): a specification's tests run in under two minutes for every
# class but a new feature, which has five; a single test past 80 s (1 min 20 s) is a wrong test.
DEFAULT_TEST_SET_LIMITS = {"docs_only": 120, "bug_fix": 120, "deep_bug_fix": 120, "feature": 300, "default": 120}
DEFAULT_TEST_TIME_LIMIT = 80


@dataclass(frozen=True)
class ChangeClass:
    name: str
    tests: str
    stages: tuple[str, ...] = ()
    layers: tuple[str, ...] = ()


@dataclass(frozen=True)
class Policy:
    context: str
    allow: tuple[str, ...]
    decides: tuple[str, ...]
    change_classes: tuple[str, ...] = ()
    require: tuple[str, ...] = ()


@dataclass(frozen=True)
class Index:
    """One `[corpus.indexes.<name>]` table: its retriever kind, its sources and the retriever's own settings."""

    name: str
    kind: str
    sources: tuple[str, ...]
    settings: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ActorProfile:
    executables: tuple[str, ...]
    candidate_read: tuple[str, ...]
    generated_read: tuple[str, ...]
    environment: tuple[str, ...]


@dataclass(frozen=True)
class Config:
    root: Path
    name: str
    specs: str
    authorities: tuple[str, ...]
    decisions: str | None
    history: str | None
    patterns: str | None
    topics: str | None
    instructions: str | None
    engines: tuple[str, ...]
    models: dict[str, str]
    efforts: dict[str, str]
    change_classes: dict[str, ChangeClass]
    code_include: tuple[str, ...]
    code_exclude: tuple[str, ...]
    runner: str | None
    layers: dict[str, str]
    protected_effects: tuple[str, ...]
    budgets: dict[str, int]
    python: str | None = None
    cohort_paths: int = DEFAULT_COHORT_PATHS
    cohort_workers: int | None = None
    cohorts: tuple[tuple[str, tuple[str, ...]], ...] = ()
    policies: dict[str, Policy] = field(default_factory=dict)
    indexes: dict[str, Index] = field(default_factory=dict)
    documents: dict[str, tuple[str, ...]] = field(default_factory=dict)
    required_fields: dict[str, str] = field(default_factory=dict)
    seed_paths: tuple[str, ...] = ()

    actors: dict[str, ActorProfile] = field(default_factory=dict)
    test_set_limits: dict[str, int] = field(default_factory=lambda: dict(DEFAULT_TEST_SET_LIMITS))
    test_time_limit: int = DEFAULT_TEST_TIME_LIMIT
    ranking: Ranking = field(default_factory=Ranking)
    configuration_sha256: str | None = None

    @property
    def state(self) -> Path:
        return self.root / STATE_DIR

    def path(self, relative: str) -> Path:
        return self.root / relative

    def policy(self, context: str) -> Policy:
        if context in self.policies:
            return self.policies[context]
        if context == "implementation":
            return Policy(context, CLASSES, CLASSES)
        raise ConfigError(f"vitr.toml has no [policy.{context}] section")

    def budget(self, step: str) -> int:
        return self.budgets[f"{step}_seconds"]

    def test_set_limit(self, change_class: str | None) -> int:
        """Seconds a specification's test set may run: its change class's limit, else `default`."""
        if isinstance(change_class, str) and change_class != "default" and change_class in self.test_set_limits:
            return self.test_set_limits[change_class]
        return self.test_set_limits["default"]


def is_index_source(name: Any) -> bool:
    """Whether `name` is an index source: a built-in source or `documents.<group>` with a valid group name."""
    if not isinstance(name, str):
        return False
    if name.startswith(DOCUMENTS):
        return bool(INDEX_NAME.match(name[len(DOCUMENTS):]))
    return name in INDEX_SOURCES


DEFAULT_BUDGETS = {"ask_seconds": 120, "propose_seconds": 180, "review_seconds": 180, "rank_seconds": 180}


def find_root(start: Path) -> Path:
    """Return the nearest directory at or above `start` that holds `vitr.toml`."""
    start = start.resolve()
    for directory in (start, *start.parents):
        if (directory / CONFIG_NAME).is_file():
            return directory
    raise ConfigError(f"No {CONFIG_NAME} found at or above {start}; run `vitr init`")


def load(root: Path) -> Config:
    path = root / CONFIG_NAME
    try:
        raw = path.read_bytes()
        data = tomllib.loads(raw.decode("utf-8"))
    except FileNotFoundError:
        raise ConfigError(f"{path} does not exist; run `vitr init`") from None
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{path}: {error}") from None
    return replace(parse(root, data), configuration_sha256=hashlib.sha256(raw).hexdigest())


def parse(root: Path, data: dict[str, Any]) -> Config:
    project = _table(data, "project")
    corpus = _table(data, "corpus")
    reviewer = _table(data, "reviewer")
    code = _table(data, "code")
    tests = _table(data, "tests")
    classifications = _table(data, "classifications")

    name = project.get("name")
    if not isinstance(name, str) or not name:
        raise ConfigError("[project] name is required")

    classes = {}
    for class_name, value in _table(data, "change_classes").items():
        if not isinstance(value, dict):
            raise ConfigError(f"[change_classes] {class_name} must be a table")
        mode = value.get("tests", "spec")
        if mode not in TEST_MODES:
            raise ConfigError(f"[change_classes] {class_name}.tests must be one of {', '.join(TEST_MODES)}")
        classes[class_name] = ChangeClass(
            class_name, mode, _strings(value, "stages", class_name), _strings(value, "layers", class_name))
    if not classes:
        raise ConfigError("[change_classes] must list at least one change class")

    include = _strings(code, "include", "code")
    if not include:
        raise ConfigError("[code] include must list the project's code paths")

    layers = tests.get("layers", {})
    if not isinstance(layers, dict) or not all(isinstance(v, str) for v in layers.values()):
        raise ConfigError("[tests] layers must map layer names to directories")
    for change_class in classes.values():
        unknown = [layer for layer in change_class.layers if layer not in layers]
        if unknown:
            raise ConfigError(f"[change_classes] {change_class.name} names unknown layers: {', '.join(unknown)}")

    budgets = dict(DEFAULT_BUDGETS)
    for key, value in _table(data, "budgets").items():
        if key not in DEFAULT_BUDGETS or not isinstance(value, int) or value <= 0:
            raise ConfigError(f"[budgets] {key} is not a known positive budget")
        budgets[key] = value

    policies = {}
    for context, value in _table(data, "policy").items():
        if not isinstance(value, dict):
            raise ConfigError(f"[policy.{context}] must be a table")
        unknown = [key for key in value if key not in POLICY_KEYS]
        if unknown:
            raise ConfigError(f"[policy.{context}] has unknown key {unknown[0]!r}; its keys are allow, decides, "
                              "change_classes and require")
        allow = _strings(value, "allow", f"policy.{context}")
        decides = _strings(value, "decides", f"policy.{context}")
        for listed in (*allow, *decides):
            if listed not in CLASSES:
                raise ConfigError(f"[policy.{context}] names unknown class {listed!r}")
        if not set(decides) <= set(allow):
            raise ConfigError(f"[policy.{context}] decides must be a subset of allow")
        require = _strings(value, "require", f"policy.{context}")
        if not set(require) <= set(CLASSES):
            raise ConfigError(f"[policy.{context}] require names an unknown class")
        policies[context] = Policy(
            context, allow, decides, _strings(value, "change_classes", f"policy.{context}"), require)

    engines = _strings(reviewer, "engines", "reviewer") or ("claude",)
    models = reviewer.get("models", {})
    if not isinstance(models, dict) or not all(isinstance(v, str) for v in models.values()):
        raise ConfigError("[reviewer] models must map engine names to model ids")
    efforts = reviewer.get("efforts", {})
    if not isinstance(efforts, dict) or not all(
            isinstance(v, str) and re.fullmatch(r"[a-z]+", v) for v in efforts.values()):
        raise ConfigError("[reviewer] efforts must map engine names to lowercase effort levels")

    cohort_paths, cohorts, cohort_workers = _review(_table(data, "review"), layers)

    authorities = _strings(corpus, "authorities", "corpus")
    sources = {"authorities": bool(authorities), "decisions": _string(corpus, "decisions"),
               "history": _string(corpus, "history"), "patterns": _string(corpus, "patterns"), "code": True}
    documents = _documents(corpus)
    indexes = _indexes(corpus, sources, documents)

    return Config(
        root=root,
        name=name,
        specs=_string(project, "specs") or "specs",
        authorities=authorities,
        decisions=_string(corpus, "decisions"),
        history=_string(corpus, "history"),
        patterns=_string(corpus, "patterns"),
        topics=_string(corpus, "topics"),
        instructions=_string(reviewer, "instructions"),
        engines=engines,
        models=dict(models),
        efforts=dict(efforts),
        change_classes=classes,
        code_include=include,
        code_exclude=_strings(code, "exclude", "code"),
        runner=_string(tests, "runner"),
        python=_python(root, tests),
        actors=_actors(tests),
        test_set_limits=_test_set_limits(tests),
        test_time_limit=_seconds(tests, "test_time_limit", DEFAULT_TEST_TIME_LIMIT, "tests"),
        layers=dict(layers),
        protected_effects=_strings(classifications, "protected_effects", "classifications"),
        budgets=budgets,
        cohort_paths=cohort_paths,
        cohort_workers=cohort_workers,
        cohorts=cohorts,
        policies=policies,
        indexes=indexes,
        documents=documents,
        required_fields=_required_fields(_table(data, "spec")),
        seed_paths=_strings(_table(data, "spec"), "seeds", "spec"),
        ranking=_ranking(_table(data, "ranking")),
    )


def _ranking(table: dict[str, Any]) -> Ranking:
    """`[ranking]`: `engine` (default reviewer), optional `criteria`, and `[ranking.jev]` command and timeout.

    Jev is used only when this table names its command; Vitr itself holds no Jev access.
    """
    unknown = [key for key in table if key not in RANKING_KEYS]
    if unknown:
        raise ConfigError(f"[ranking] has unknown key {unknown[0]!r}; its keys are {', '.join(RANKING_KEYS)}")
    engine = table.get("engine", "reviewer")
    if engine not in RANKING_ENGINES:
        raise ConfigError(f"[ranking] engine must be one of {', '.join(RANKING_ENGINES)}")
    jev = table.get("jev", {})
    if not isinstance(jev, dict):
        raise ConfigError("[ranking.jev] must be a table")
    unknown = [key for key in jev if key not in JEV_KEYS]
    if unknown:
        raise ConfigError(f"[ranking.jev] has unknown key {unknown[0]!r}; its keys are {', '.join(JEV_KEYS)}")
    command = _strings(jev, "command", "ranking.jev")
    if any(not part for part in command):
        raise ConfigError("[ranking.jev] command must hold non-empty strings")
    timeout = jev.get("timeout", DEFAULT_JEV_TIMEOUT)
    if not isinstance(timeout, int) or isinstance(timeout, bool) or not 0 < timeout <= MAX_JEV_TIMEOUT:
        raise ConfigError(f"[ranking.jev] timeout must be a whole number of seconds from 1 through {MAX_JEV_TIMEOUT}")
    if engine == "jev" and not command:
        raise ConfigError("[ranking] engine = \"jev\" needs [ranking.jev] command: the operator's command that "
                          "reaches Jev")
    criteria = table.get("criteria")
    return Ranking(engine, DEFAULT_CRITERIA if criteria is None else _criteria(criteria), command, timeout)


def _criteria(value: Any) -> tuple[dict[str, Any], ...]:
    """Ranking criteria in Jev's shape: 1-6 tables of unique id, instruction, 2-10 levels and weight 1-100."""
    if not isinstance(value, list) or not 1 <= len(value) <= 6:
        raise ConfigError("[ranking] criteria must list one through six criteria")
    criteria, seen = [], set()
    for number, item in enumerate(value, 1):
        where = f"[ranking] criteria {number}"
        if not isinstance(item, dict) or set(item) - set(CRITERION_KEYS):
            raise ConfigError(f"{where} must be a table with keys {', '.join(CRITERION_KEYS)}")
        ident, instruction, levels = item.get("id"), item.get("instruction"), item.get("levels")
        weight = item.get("weight", 1)
        if not isinstance(ident, str) or not ident or ident in seen:
            raise ConfigError(f"{where} needs a unique non-empty id")
        if not isinstance(instruction, str) or not instruction.strip():
            raise ConfigError(f"{where} needs an instruction")
        if (not isinstance(levels, list) or not 2 <= len(levels) <= 10
                or not all(isinstance(level, str) and level.strip() for level in levels)):
            raise ConfigError(f"{where} levels must list two through ten descriptions, lowest first")
        if isinstance(weight, bool) or not isinstance(weight, (int, float)) or not 0 < weight <= 100:
            raise ConfigError(f"{where} weight must be above 0 and at most 100")
        seen.add(ident)
        criteria.append({"id": ident, "instruction": instruction, "levels": list(levels), "weight": weight})
    return tuple(criteria)


def _required_fields(spec: dict[str, Any]) -> dict[str, str]:
    """`[spec.required_fields]`: the fields every specification must carry, name to description, in order."""
    table = spec.get("required_fields", {})
    if not isinstance(table, dict):
        raise ConfigError("[spec.required_fields] must map field names to descriptions")
    for name, description in table.items():
        if not FIELD_NAME.match(name):
            raise ConfigError(f"[spec.required_fields] {name!r} must match ^[a-z][a-z0-9_]*$")
        if not isinstance(description, str) or not description.strip():
            raise ConfigError(f"[spec.required_fields] {name} must have a description")
    return dict(table)


def _documents(corpus: dict[str, Any]) -> dict[str, tuple[str, ...]]:
    """The named document groups of `[corpus.documents]`: index-only knowledge selected by path globs."""
    table = corpus.get("documents", {})
    if not isinstance(table, dict):
        raise ConfigError("[corpus.documents] must map document group names to lists of path globs")
    groups = {}
    for name, globs in table.items():
        if not isinstance(name, str) or not INDEX_NAME.match(name):
            raise ConfigError(f"[corpus.documents] group name {name!r} must be non-empty and use only "
                              "letters, digits, _ and -")
        if not isinstance(globs, list) or not globs or not all(isinstance(g, str) for g in globs):
            raise ConfigError(f"[corpus.documents] {name} must be a non-empty list of path globs")
        for glob in globs:
            problem = _glob_problem(glob)
            if problem:
                raise ConfigError(f"[corpus.documents] {name} glob {glob!r} {problem}")
        groups[name] = tuple(globs)
    return dict(sorted(groups.items()))


def _glob_problem(glob: str) -> str | None:
    """Why `glob` is not a relative POSIX path glob inside the project, or None."""
    if not glob:
        return "is empty"
    if "\\" in glob:
        return "uses \\; write a POSIX path with /"
    if glob.startswith("/"):
        return "is absolute; write it relative to the project root"
    for part in glob.split("/"):
        if part in ("", ".", ".."):
            return "has an empty, . or .. component"
        if part in RESERVED_DIRECTORIES:
            return f"names {part}, which is never knowledge"
    return None


def _indexes(corpus: dict[str, Any], configured: dict[str, Any],
             documents: dict[str, tuple[str, ...]]) -> dict[str, Index]:
    """The named indexes of `[corpus.indexes.<name>]`; Vitr owns where each one is stored."""
    if "index" in corpus:
        raise ConfigError("[corpus] index is not a setting; configure each index as [corpus.indexes.<name>] "
                          "with kind and sources, then run `vitr reindex`")
    table = corpus.get("indexes", {})
    if not isinstance(table, dict):
        raise ConfigError("[corpus.indexes] must map index names to tables")
    indexes = {}
    for name, value in table.items():
        where = f"[corpus.indexes.{name}]"
        if not isinstance(name, str) or not INDEX_NAME.match(name):
            raise ConfigError(f"[corpus.indexes] name {name!r} must be non-empty and use only letters, digits, _ and -")
        if not isinstance(value, dict):
            raise ConfigError(f"{where} must be a table with kind and sources")
        kind = value.get("kind")
        if not isinstance(kind, str) or not kind.strip():
            raise ConfigError(f"{where} kind must name a vitr.retrievers extension")
        located = [key for key in INDEX_LOCATION_KEYS if key in value]
        if located:
            raise ConfigError(f"{where} sets {', '.join(located)}; Vitr stores every index under .vitr/index/, "
                              "so remove the location settings")
        sources = value.get("sources")
        if not isinstance(sources, list) or not sources or not all(isinstance(s, str) for s in sources):
            raise ConfigError(f"{where} sources must be a non-empty list drawn from {', '.join(INDEX_SOURCES)} "
                              f"and {DOCUMENTS}<group>")
        unknown = [s for s in sources if not is_index_source(s)]
        if unknown:
            raise ConfigError(f"{where} sources names unknown sources {', '.join(map(repr, unknown))}; "
                              f"use {', '.join(INDEX_SOURCES)} or {DOCUMENTS}<group>")
        if len(set(sources)) != len(sources):
            raise ConfigError(f"{where} sources lists a source more than once")
        groups = [s for s in sources if s.startswith(DOCUMENTS) and s[len(DOCUMENTS):] not in documents]
        if groups:
            raise ConfigError(f"{where} sources names {', '.join(groups)}, which [corpus.documents] does not configure")
        missing = [s for s in sources if not s.startswith(DOCUMENTS) and not configured[s]]
        if missing:
            raise ConfigError(f"{where} sources names {', '.join(missing)}, which [corpus] does not configure")
        settings = {k: v for k, v in value.items() if k not in ("kind", "sources")}
        indexes[name] = Index(name, kind, tuple(sources), settings)
    return dict(sorted(indexes.items()))


def _review(review: dict[str, Any], layers: dict[str, str]):
    """The review split threshold, the ordered cohorts a large review divides into, and how many
    cohort reviewers run at once (`cohort_workers`; every cohort at once when it is not set)."""
    threshold = review.get("cohort_paths", DEFAULT_COHORT_PATHS)
    if not isinstance(threshold, int) or isinstance(threshold, bool) or threshold <= 0:
        raise ConfigError("[review] cohort_paths must be a positive integer")
    workers = review.get("cohort_workers")
    if workers is not None and (not isinstance(workers, int) or isinstance(workers, bool) or workers <= 0):
        raise ConfigError("[review] cohort_workers must be a positive integer")
    table = review.get("cohorts")
    if table is None:
        verification = tuple(directory.rstrip("/") + "/**" for directory in layers.values())
        return threshold, (("governance", ()), ("implementation", ()), ("verification", verification)), workers
    if not isinstance(table, dict):
        raise ConfigError("[review] cohorts must map cohort names to path patterns")
    cohorts = []
    for name, patterns in table.items():
        if not COHORT_NAME.match(name):
            raise ConfigError(f"[review] cohorts name {name!r} must use only letters, digits, _ and -")
        if not isinstance(patterns, list) or not all(isinstance(p, str) for p in patterns):
            raise ConfigError(f"[review] cohorts.{name} must be a list of path patterns")
        cohorts.append((name, tuple(patterns)))
    if "implementation" not in table:
        cohorts.append(("implementation", ()))
    return threshold, tuple(cohorts), workers


def _table(data: dict[str, Any], key: str) -> dict[str, Any]:
    value = data.get(key, {})
    if not isinstance(value, dict):
        raise ConfigError(f"[{key}] must be a table")
    return value


def _seconds(table: dict[str, Any], key: str, default: int, where: str) -> int:
    value = table.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ConfigError(f"[{where}] {key} must be a positive whole number of seconds")
    return value


def _test_set_limits(tests: dict[str, Any]) -> dict[str, int]:
    """`[tests.time_limits]`: change class name (or `default`) to the seconds its test set may run."""
    table = tests.get("time_limits", {})
    if not isinstance(table, dict):
        raise ConfigError("[tests.time_limits] must map change class names to seconds")
    limits = dict(DEFAULT_TEST_SET_LIMITS)
    for name in table:
        limits[name] = _seconds(table, name, 0, "tests.time_limits")
    return limits


def _python(root: Path, tests: dict[str, Any]) -> str | None:
    """The interpreter the pytest runner starts: a path (resolved against the root) or a command name."""
    value = tests.get("python")
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ConfigError("[tests] python must be a non-empty string")
    return str(root / value) if "/" in value or "\\" in value else value


def _string(table: dict[str, Any], key: str) -> str | None:
    value = table.get(key)
    if value is not None and not isinstance(value, str):
        raise ConfigError(f"{key} must be a string")
    return value


def _strings(table: dict[str, Any], key: str, where: str) -> tuple[str, ...]:
    value = table.get(key, [])
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ConfigError(f"[{where}] {key} must be a list of strings")
    return tuple(value)


# Profiles describe parent-owned authority, never request-supplied sandbox policy.
_ACTOR_KEYS = {"executables", "candidate_read", "generated_read", "environment"}
_ACTOR_RESERVED_ENV = re.compile(
    r"^(?:VITR_|LD_|DYLD_|PYTHON|PERL|RUBY|GEM_|NODE_OPTIONS$|JAVA_TOOL_OPTIONS$|"
    r"_JAVA_OPTIONS$|JDK_|PATH$|HOME$|TMPDIR$|ENV$|BASH_ENV$|SHELLOPTS$|ZDOTDIR$)")


def _actors(tests):
    table = tests.get("actors", {})
    if not isinstance(table, dict):
        raise ConfigError("[tests.actors] must contain named profile tables")
    result = {}
    for name, values in table.items():
        where = f"tests.actors.{name}"
        if not isinstance(name, str) or not INDEX_NAME.fullmatch(name):
            raise ConfigError("Actor profile names use letters, digits, _ and -")
        if not isinstance(values, dict) or set(values) != _ACTOR_KEYS:
            raise ConfigError(f"[{where}] requires exactly {', '.join(sorted(_ACTOR_KEYS))}")
        fields = {key: _strings(values, key, where) for key in _ACTOR_KEYS}
        for key, entries in fields.items():
            if len(entries) != len(set(entries)) or any(not v or "\0" in v for v in entries):
                raise ConfigError(f"[{where}] {key} has empty, duplicate or NUL entries")
        if not fields["executables"] or not fields["candidate_read"]:
            raise ConfigError(f"[{where}] executables and candidate_read must be nonempty")
        for value in fields["executables"]:
            if value != "@runner" and not re.fullmatch(r"[A-Za-z0-9_.+-]+", value):
                raise ConfigError(f"[{where}] executable must name a PATH command or @runner")
        for key in ("candidate_read", "generated_read"):
            paths = fields[key]
            for value in paths:
                parts = value.split("/")
                if (any(p in ("", ".", "..") or p.startswith(".")
                        for p in parts) or any(c in value for c in "\\*?[]{}\r\n")):
                    raise ConfigError(f"[{where}] {key} must name literal public relative input paths")
                if any(other != value and value.startswith(other + "/") for other in paths):
                    raise ConfigError(f"[{where}] overlapping {key} roots")
        for key in fields["environment"]:
            if not re.fullmatch(r"[A-Z][A-Z0-9_]*", key) or _ACTOR_RESERVED_ENV.match(key):
                raise ConfigError(f"[{where}] environment contains a reserved or invalid key")
        result[name] = ActorProfile(**fields)
    return result
