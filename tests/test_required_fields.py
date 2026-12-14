"""Project-declared required specification fields: `[spec.required_fields]` and the sealed `fields`."""

import json
from pathlib import Path

import pytest

from vitr import skills, spec as specs, steps
from vitr.canonical import read_json
from vitr.config import parse
from vitr.errors import ConfigError, InvalidAnswer

from helpers import CONFIG, Project, ScriptedEngine, finding, proposal_answer

PROPOSAL = "Add subtraction to the app."
DECLARED = """
[spec.required_fields]
first_release = "Who receives the change first."
acceptance_environment = "Where and how the acceptance criteria are tested."
"""
BASE = {"project": {"name": "x"}, "change_classes": {"docs": {}}, "code": {"include": ["src/**"]}}


class Case:
    def __init__(self, declared=DECLARED):
        self.project = Project()
        self.declare(declared)

    def declare(self, text):
        self.project.write("vitr.toml", CONFIG + text)
        self.config = self.project.config()

    def propose(self, *answers):
        engine = ScriptedEngine(*answers)
        with engine.patch():
            return steps.propose(self.config, PROPOSAL, "claude"), engine

    def specs_written(self):
        return list(self.config.path(self.config.specs).glob("*.json"))


@pytest.fixture
def case():
    made = Case()
    yield made
    made.project.close()


@pytest.fixture
def plain():
    made = Case(declared="")
    yield made
    made.project.close()


def entries(**values):
    return [{"name": name, "value": value} for name, value in values.items()]


COMPLETE = entries(first_release="The maintainers' own project.",
                   acceptance_environment="The unit suite on a local checkout.")


def gaps(result):
    return [f for f in result["findings"] if f["kind"] == "requirement_gap"]


def test_required_fields_table_parses_in_declaration_order():
    config = parse(Path("."), {**BASE, "spec": {"required_fields": {"zeta": "Last letter.", "alpha": "First."}}})
    assert list(config.required_fields.items()) == [("zeta", "Last letter."), ("alpha", "First.")]
    assert parse(Path("."), BASE).required_fields == {}


def test_invalid_name_or_blank_description_is_a_config_error():
    for table in ({"Upper": "x"}, {"1st": "x"}, {"has-dash": "x"}, {"ok": 3}, {"ok": ""}, {"ok": "   "}):
        with pytest.raises(ConfigError):
            parse(Path("."), {**BASE, "spec": {"required_fields": table}})
    with pytest.raises(ConfigError):
        parse(Path("."), {**BASE, "spec": {"required_fields": ["first_release"]}})


def test_propose_prompt_carries_the_declared_fields(case):
    _, engine = case.propose(proposal_answer(fields=COMPLETE))
    prompt = engine.requests[0].prompt
    assert '"required_spec_fields": {\n    "first_release": "Who receives the change first.",' in prompt
    flat = " ".join(prompt.split())
    assert "In every complete answer, whatever its findings, answer `fields` with one entry per field" in flat
    assert "Answer an empty list when none are declared." in flat
    assert ("When neither states a declared field, leave its entry out and invent no value; Vitr raises that "
            "`requirement_gap` itself, so report no finding of your own for it.") in flat


def test_answer_without_fields_is_invalid(case):
    without = {k: v for k, v in proposal_answer().items() if k != "fields"}
    malformed = proposal_answer(fields=[{"name": "first_release"}])
    for bad in (without, malformed):
        assembled = steps.assemble_propose(case.config, PROPOSAL)
        with pytest.raises(InvalidAnswer):
            steps.complete_propose(case.config, assembled["run"], bad)
        assert case.specs_written() == []
        completed = steps.complete_propose(case.config, assembled["run"], proposal_answer(fields=COMPLETE))
        assert completed["verdict"] == "APPROVED", "the run stayed open for a corrected answer"
        Path(completed["spec"]).unlink()


def test_complete_answer_seals_declared_values_as_answered(case):
    answered = entries(acceptance_environment="  The unit suite on a local checkout.\n",
                       first_release="The maintainers' own project.")
    result, _ = case.propose(proposal_answer(fields=answered))
    assert result["verdict"] == "APPROVED"
    document = read_json(Path(result["spec"]))
    expected = [("first_release", "The maintainers' own project."),
                ("acceptance_environment", "  The unit suite on a local checkout.\n")]
    assert document["fields"] == dict(expected), "values are sealed exactly as answered"
    values, problems = specs.field_values(answered, case.config)
    assert (list(values.items()), problems) == (expected, []), "values follow declaration order"
    assert specs.verify(document, case.config) == []


def test_missing_blank_or_duplicated_field_rejects_with_a_requirement_gap(case):
    one = entries(first_release="The maintainers' own project.")
    blank = [*one, {"name": "acceptance_environment", "value": " \t\n"}]
    duplicated = [*one, *entries(acceptance_environment="A"), *entries(acceptance_environment="B")]
    for answered in (one, blank, duplicated):
        result, _ = case.propose(proposal_answer(fields=answered, findings=[finding("low")]))
        assert (result["status"], result["verdict"]) == ("COMPLETE", "REJECTED")
        found = gaps(result)
        assert len(found) == 1
        assert found[0]["risk"] == "high"
        assert "acceptance_environment" in found[0]["summary"]
        assert "Where and how the acceptance criteria are tested." in found[0]["summary"]
        assert "states one value" in found[0]["required_behavior"]
        assert set(found[0]) >= {"summary", "reproduction", "required_behavior", "affected_paths",
                                 "acceptance_checks"}
        assert [f["kind"] for f in result["findings"]] == ["defect", "requirement_gap"], \
            "the gap follows the reviewer's own findings"
        assert "spec" not in result
        assert case.specs_written() == []
    result, _ = case.propose(proposal_answer(fields=[]))
    assert [f["summary"].split("'")[1] for f in gaps(result)] == ["first_release", "acceptance_environment"]


def test_undeclared_entries_are_ignored(case):
    result, _ = case.propose(proposal_answer(fields=[*COMPLETE, *entries(extra="ignored", other=" ")]))
    assert result["verdict"] == "APPROVED"
    assert gaps(result) == []
    assert set(read_json(Path(result["spec"]))["fields"]) == {"first_release", "acceptance_environment"}


def test_no_declarations_seals_no_fields_and_earlier_specifications_still_verify(plain):
    result, _ = plain.propose(proposal_answer(fields=entries(extra="ignored")))
    document = read_json(Path(result["spec"]))
    assert "fields" not in document
    assert specs.verify(document, plain.config) == []
    plain.declare(DECLARED)
    assert specs.verify(document, plain.config) == [], "a later declaration leaves earlier specifications valid"
    Path(result["spec"]).unlink()
    sealed, _ = plain.propose(proposal_answer(fields=COMPLETE))
    with_fields = read_json(Path(sealed["spec"]))
    assert "fields" in with_fields
    plain.declare('\n[spec.required_fields]\nsomething_else = "Another field."\n')
    assert specs.verify(with_fields, plain.config) == []
    plain.declare("")
    assert specs.verify(with_fields, plain.config) == []


def test_malformed_or_blank_fields_fails_verify(case):
    result, _ = case.propose(proposal_answer(fields=COMPLETE))
    document = read_json(Path(result["spec"]))
    for fields, problem in ((["first_release"], "fields must be an object"),
                            ({"first_release": 3}, "fields has blank values: first_release"),
                            ({"first_release": "  "}, "fields has blank values: first_release")):
        changed = specs.sealed({**json.loads(json.dumps(document)), "fields": fields})
        assert problem in specs.verify(changed, case.config)


def test_installed_propose_skill_names_the_declared_fields(case):
    skills.install(case.project.root)
    text = (case.project.root / ".claude/skills/vitr-propose/SKILL.md").read_text(encoding="utf-8")
    flat = " ".join(text.split())
    assert "When the project's `vitr.toml` declares `[spec.required_fields]`, state a value for each declared field in the proposal." in flat
