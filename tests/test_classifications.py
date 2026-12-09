"""Classifications carry only the project's protected effects and authentication impact."""

import json
from importlib import resources
from pathlib import Path

import pytest

from vitr import spec as specs
from vitr import steps
from vitr.canonical import read_json

from helpers import CLASSIFICATIONS, CohortEngine, Project, ScriptedEngine, proposal_answer, review_answer
from test_cohorts import CohortReviewCase

PROJECT_KEYS = {"protected_effects", "authentication"}


@pytest.fixture
def project():
    sample = Project()
    yield sample
    sample.close()


@pytest.fixture
def cohorts():
    case = CohortReviewCase()
    case.setUp()
    yield case
    case.tearDown()


def _propose(project, **overrides):
    config = project.config()
    engine = ScriptedEngine(proposal_answer(**overrides))
    with engine.patch():
        result = steps.propose(config, "Add subtraction to the app.", "claude")
    return read_json(Path(result["spec"])), config


def _packaged(*parts):
    return resources.files("vitr").joinpath(*parts).read_text(encoding="utf-8")


def test_spec_without_api_version_verifies(project):
    document, config = _propose(project)
    assert set(document["classifications"]) == PROJECT_KEYS
    assert specs.verify(document, config) == []


def test_spec_with_retired_api_version_keys_still_verifies(project):
    document, config = _propose(project)
    document["classifications"].update(api_version="none", api_version_request=None)
    document = specs.sealed(document)
    assert specs.verify(document, config) == []


def test_answer_schemas_carry_no_api_version():
    for name in ("propose.json", "review.json"):
        classifications = json.loads(_packaged("schemas", name))["properties"]["classifications"]
        assert set(classifications["properties"]) == PROJECT_KEYS, name
        assert set(classifications["required"]) == PROJECT_KEYS, name
        assert classifications["additionalProperties"] is False, name


def test_propose_seals_only_project_classifications(project):
    document, _ = _propose(project, classifications={"protected_effects": ["stored-data-format"],
                                                     "authentication": "authentication"})
    assert document["classifications"] == {"protected_effects": ["stored-data-format"],
                                           "authentication": "authentication"}


def test_review_combines_only_project_classifications(cohorts):
    cohorts.change("src/a.py")
    single = cohorts.review(ScriptedEngine(review_answer()))
    assert set(single["classifications"]) == PROJECT_KEYS
    cohorts.large()
    engine = CohortEngine(
        {"governance": review_answer(),
         "implementation": {**review_answer(),
                            "classifications": {**CLASSIFICATIONS, "protected_effects": ["stored-data-format"]}},
         "verification": {**review_answer(),
                          "classifications": {**CLASSIFICATIONS, "authentication": "authentication"}}})
    combined = cohorts.review(engine)
    assert combined["classifications"] == {"protected_effects": ["stored-data-format"],
                                           "authentication": "authentication"}


def test_reviewer_instructions_carry_no_api_version():
    assert "protected effects from the project's list, and authentication impact" in _packaged("reviewer", "propose.md")
    for name in ("propose.md", "review.md", "ask.md", "role.md"):
        body = _packaged("reviewer", name).lower()
        assert "api version" not in body, name
        assert "api_version" not in body, name
