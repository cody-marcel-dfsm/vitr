"""Classifications carry only the project's protected effects and authentication impact."""

import json
import unittest
from importlib import resources
from pathlib import Path

from vitr import spec as specs
from vitr import steps
from vitr.canonical import read_json

from helpers import CLASSIFICATIONS, CohortEngine, Project, ScriptedEngine, proposal_answer, review_answer
from test_cohorts import CohortReviewCase

PROJECT_KEYS = {"protected_effects", "authentication"}


def _schema(name):
    return json.loads(resources.files("vitr").joinpath("schemas", name).read_text(encoding="utf-8"))


class SpecificationClassificationTests(unittest.TestCase):
    def setUp(self):
        self.project = Project()
        self.config = self.project.config()

    def tearDown(self):
        self.project.close()

    def propose(self, **overrides):
        engine = ScriptedEngine(proposal_answer(**overrides))
        with engine.patch():
            result = steps.propose(self.config, "Add subtraction to the app.", "claude")
        return read_json(Path(result["spec"]))

    def test_spec_without_api_version_verifies(self):
        document = self.propose()
        self.assertEqual(set(document["classifications"]), PROJECT_KEYS)
        self.assertEqual(specs.verify(document, self.config), [])

    def test_spec_with_retired_api_version_keys_still_verifies(self):
        document = self.propose()
        document["classifications"].update(api_version="none", api_version_request=None)
        document = specs.sealed({k: v for k, v in document.items() if k != "seal"})
        self.assertEqual(specs.verify(document, self.config), [])

    def test_propose_seals_only_project_classifications(self):
        document = self.propose(classifications={"protected_effects": ["stored-data-format"],
                                                 "authentication": "authentication"})
        self.assertEqual(document["classifications"],
                         {"protected_effects": ["stored-data-format"], "authentication": "authentication"})


class SchemaAndInstructionTests(unittest.TestCase):
    def test_answer_schemas_carry_no_api_version(self):
        for name in ("propose.json", "review.json"):
            with self.subTest(schema=name):
                classifications = _schema(name)["properties"]["classifications"]
                self.assertEqual(set(classifications["properties"]), PROJECT_KEYS)
                self.assertEqual(set(classifications["required"]), PROJECT_KEYS)
                self.assertFalse(classifications["additionalProperties"])

    def test_reviewer_instructions_carry_no_api_version(self):
        text = resources.files("vitr").joinpath("reviewer", "propose.md").read_text(encoding="utf-8")
        self.assertIn("protected effects from the project's list, and authentication impact", text)
        for name in ("propose.md", "review.md", "ask.md", "role.md"):
            body = resources.files("vitr").joinpath("reviewer", name).read_text(encoding="utf-8").lower()
            self.assertNotIn("api version", body, name)
            self.assertNotIn("api_version", body, name)


class ReviewClassificationTests(CohortReviewCase):
    def test_review_combines_only_project_classifications(self):
        self.change("src/a.py")
        single = self.review(ScriptedEngine(review_answer()))
        self.assertEqual(set(single["classifications"]), PROJECT_KEYS)
        self.large()
        engine = CohortEngine(
            {"governance": review_answer(),
             "implementation": {**review_answer(),
                                "classifications": {**CLASSIFICATIONS, "protected_effects": ["stored-data-format"]}},
             "verification": {**review_answer(),
                              "classifications": {**CLASSIFICATIONS, "authentication": "authentication"}}})
        combined = self.review(engine)
        self.assertEqual(combined["classifications"],
                         {"protected_effects": ["stored-data-format"], "authentication": "authentication"})


if __name__ == "__main__":
    unittest.main()
