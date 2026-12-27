"""A sample project with a vitr.toml whose commits the in-process Git fake holds, and a scripted engine."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from unittest import mock

from vitr import config as configuration
from vitr.engines import EngineAnswer

from fakegit import Repository

CONFIG = """\
[project]
name = "sample"

[corpus]
authorities = ["docs/architecture.md"]
decisions = "docs/decisions/"
topics = "docs/topics.toml"

[change_classes]
docs = { tests = "changed" }
feature = { tests = "spec", layers = ["unit"] }

[code]
include = ["src/**", "tests/**"]

[tests]
runner = "pytest"
layers = { unit = "tests/" }

[classifications]
protected_effects = ["stored-data-format"]

[policy.build]
allow = ["deterministic"]
decides = ["deterministic"]
"""


class Project:
    def __init__(self):
        self._dir = tempfile.TemporaryDirectory()
        self.root = Path(self._dir.name)
        self.write("vitr.toml", CONFIG)
        self.write("docs/architecture.md", "# Architecture\n\n## Storage\n\nRecords live in one table.\n")
        self.write("docs/decisions/0001.md", "# 0001\n\nUse one table.\n")
        self.write("docs/topics.toml", '[topics]\n"storage" = ["docs/architecture.md#Storage"]\n')
        self.write("src/app.py", "def add(a, b):\n    return a + b\n")
        self.write("tests/test_app.py", "import sys, pathlib\nsys.path.insert(0, str(pathlib.Path(__file__).parents[1] / 'src'))\n"
                   "from app import add\n\ndef test_add():\n    assert add(1, 2) == 3\n")
        self.repository = Repository(self.root)
        self.commit("start")

    def close(self):
        self.repository.close()
        self._dir.cleanup()

    def write(self, relative: str, text: str) -> None:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def commit(self, message: str) -> str:
        """Commit the whole working tree, as `git add -A` and `git commit` would."""
        return self.repository.commit(message)

    def head(self) -> str:
        return self.repository.head

    def commit_count(self) -> int:
        return len(self.repository.order)

    def config(self):
        return configuration.load(self.root)


class ScriptedEngine:
    """Answers each assessment with the next scripted answer and records the prompts."""

    def __init__(self, *answers: dict, model: str = "test-model"):
        self.answers = list(answers)
        self.last = None
        self.requests = []
        self.model = model

    def __call__(self, request):
        self.requests.append(request)
        if request.run_dir.name == "draft-correction" and not self.answers:
            # A propose correction with no scripted answer returns the refused draft unchanged:
            # the reviewer could not correct it, so the run reports the refusal itself.
            self.answers.append(self.last)
        answer = self.answers.pop(0)
        self.last = answer
        if isinstance(answer, Exception):
            raise answer
        return EngineAnswer(json.loads(json.dumps(answer)), self.model)

    def patch(self):
        return mock.patch("vitr.extensions.engine", lambda name: self)


CLASSIFICATIONS = {"protected_effects": [], "authentication": "none"}


def proposal_answer(**overrides) -> dict:
    answer = {"status": "COMPLETE", "missing": None, "title": "Add subtraction", "change_class": "feature",
              "scope": ["src/app.py", "tests/test_app.py"],
              "acceptance": [{"id": "A1", "criterion": "add returns the sum"}],
              "tests": [{"id": "T1", "layer": "unit", "target": "tests/test_app.py", "covers": ["A1"],
                         "purpose": "proves addition"}],
              "data_types": [], "seeds": [], "fields": [], "findings": [], "classifications": CLASSIFICATIONS,
              "references": ["docs/architecture.md"]}
    answer.update(overrides)
    return answer


def finding(risk="high", paths=("src/app.py",), id=None, kind="defect") -> dict:
    return {"id": id, "kind": kind, "risk": risk, "summary": f"{risk} problem", "reproduction": "run it",
            "required_behavior": "works", "affected_paths": list(paths), "acceptance_checks": ["test passes"]}


def review_answer(findings=(), resolved=(), presence="unknown") -> dict:
    """A review answer; each finding without `in_previous_candidate` gets `presence`."""
    findings = [{"in_previous_candidate": presence, **f} for f in findings]
    return {"status": "COMPLETE", "missing": None, "findings": findings, "resolved": list(resolved),
            "classifications": CLASSIFICATIONS, "references": ["docs/architecture.md"],
            "repair_plan": None, "summary": "reviewed"}


class CohortEngine:
    """Answers each cohort with its own scripted answer; records requests by cohort."""

    def __init__(self, answers: dict, models: dict | None = None, before: dict | None = None):
        self.answers = answers
        self.models = models or {}
        self.before = before or {}
        self.requests = {}

    @staticmethod
    def cohort(request):
        return request.run_dir.name if request.run_dir.parent.name == "cohorts" else None

    def __call__(self, request):
        cohort = self.cohort(request)
        self.requests[cohort] = request
        if cohort in self.before:
            self.before[cohort]()
        answer = self.answers[cohort]
        if isinstance(answer, Exception):
            raise answer
        return EngineAnswer(json.loads(json.dumps(answer)), self.models.get(cohort, "test-model"))

    def patch(self):
        return mock.patch("vitr.extensions.engine", lambda name: self)


INDEXES = """
[corpus.indexes.knowledge]
kind = "files"
sources = ["authorities", "decisions"]

[corpus.indexes.code]
kind = "files"
sources = ["code"]
"""


class FileRetriever:
    """A stand-in retriever: a build is the documents as JSON in its directory; a query returns them in order."""

    def __init__(self, config=None, settings=None):
        self.settings = settings

    def build(self, documents, directory):
        (Path(directory) / "documents.json").write_text(json.dumps(documents), encoding="utf-8")
        return {"chunks": len(documents)}

    def query(self, directory, text, limit):
        documents = json.loads((Path(directory) / "documents.json").read_text(encoding="utf-8"))
        return [{"source": path, "text": body} for path, body in documents][:limit]


def use_retriever(make=lambda config, name: FileRetriever()):
    """Serve every index with `make(config, name)` instead of an installed extension."""
    return mock.patch("vitr.extensions.retriever", make)


def indexed_project(extra: str = INDEXES) -> Project:
    project = Project()
    project.write("vitr.toml", CONFIG + extra)
    return project
