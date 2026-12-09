"""Finding kinds: a `design_conflict` or `requirement_gap` is always high risk and blocks."""

import json
import unittest
from pathlib import Path
from unittest import mock

from vitr import mcp, skills, spec as specs, steps
from vitr.canonical import read_json, write_json
from vitr.errors import InvalidAnswer

from helpers import Project, ScriptedEngine, finding, proposal_answer, review_answer

PROPOSAL = "Add subtraction to the app."


def no_engine():
    def fail(name):
        raise AssertionError("no engine")
    return mock.patch("vitr.extensions.engine", fail)


class KindCase(unittest.TestCase):
    def setUp(self):
        self.project = Project()
        self.config = self.project.config()

    def tearDown(self):
        self.project.close()

    def propose(self, *answers):
        engine = ScriptedEngine(*answers)
        with engine.patch():
            return steps.propose(self.config, PROPOSAL, "claude"), engine

    def approved_spec(self):
        result, _ = self.propose(proposal_answer())
        self.project.commit("spec")
        return Path(result["spec"])

    def review(self, path, *answers):
        engine = ScriptedEngine(*answers)
        with engine.patch():
            return steps.review(self.config, path, "HEAD", "", "claude"), engine


class AnswerTests(KindCase):
    def test_answer_without_kind_or_with_unknown_kind_is_invalid(self):
        without = {k: v for k, v in finding("low").items() if k != "kind"}
        unknown = {**finding("low"), "kind": "style"}
        for bad in (without, unknown):
            with self.subTest(finding=bad):
                assembled = steps.assemble_propose(self.config, PROPOSAL)
                with self.assertRaises(InvalidAnswer):
                    steps.complete_propose(self.config, assembled["run"], proposal_answer(findings=[bad]))
                self.assertEqual(list(self.config.path(self.config.specs).glob("*.json")), [],
                                 "no specification is written")
                completed = steps.complete_propose(self.config, assembled["run"], proposal_answer())
                self.assertEqual(completed["verdict"], "APPROVED", "the run stayed open for a corrected answer")
                Path(completed["spec"]).unlink()
        path = self.approved_spec()
        for bad in (without, unknown):
            with self.subTest(review=bad):
                assembled = steps.assemble_review(self.config, path)
                with self.assertRaises(InvalidAnswer):
                    steps.complete_review(self.config, assembled["run"], {None: {
                        "status": "COMPLETE", "answer": review_answer([bad]), "model": None}})
                self.assertEqual(list((self.project.root / ".vitr/receipts").glob("*.json")), [])
                self.assertEqual(self.project.config().state.joinpath("series").exists()
                                 and any(read_json(p)["rounds"] for p in (self.project.root / ".vitr/series").glob("*.json")),
                                 False, "no series round is written")


class ProposeTests(KindCase):
    def test_propose_design_conflict_or_requirement_gap_blocks_at_any_risk(self):
        for kind in ("design_conflict", "requirement_gap"):
            for risk in ("medium", "low"):
                with self.subTest(kind=kind, risk=risk):
                    result, _ = self.propose(proposal_answer(findings=[finding(risk, kind=kind)]))
                    self.assertEqual((result["status"], result["verdict"]), ("COMPLETE", "REJECTED"))
                    self.assertEqual([(f["kind"], f["risk"]) for f in result["findings"]], [(kind, "high")])
                    self.assertNotIn("spec", result)
                    self.assertEqual(list(self.config.path(self.config.specs).glob("*.json")), [])

    def test_propose_medium_defect_approves_and_seals_kind(self):
        result, _ = self.propose(proposal_answer(findings=[finding("medium")]))
        self.assertEqual(result["verdict"], "APPROVED")
        document = read_json(Path(result["spec"]))
        self.assertEqual([(f["kind"], f["risk"]) for f in document["findings"]], [("defect", "medium")])
        self.assertEqual(specs.verify(document, self.config), [])

    def test_propose_prompt_carries_governing_design_instructions(self):
        _, engine = self.propose(proposal_answer())
        prompt = " ".join(engine.requests[0].prompt.split())
        for text in ("governing design", "written from its governing design", "cites",
                     "`design_conflict`", "document path and section", "explicitly amends a passage",
                     "`requirement_gap`", "missing or ambiguous", "the document that should state it",
                     "Every other finding is a `defect`",
                     "`design_conflict` and `requirement_gap` findings are always high risk"):
            self.assertIn(text, prompt)


class ReviewTests(KindCase):
    def test_review_design_conflict_blocks_until_resolved(self):
        path = self.approved_spec()
        first, _ = self.review(path, review_answer([finding("low", kind="design_conflict")]))
        self.assertEqual(first["verdict"], "REJECTED")
        self.assertNotIn("receipt", first)
        self.assertEqual([(f["id"], f["kind"], f["risk"]) for f in first["findings"]],
                         [("F001", "design_conflict", "high")])
        self.project.write("src/app.py", "def add(a, b):\n    return int(a) + int(b)\n")
        self.project.commit("repair one")
        again, _ = self.review(path, review_answer([finding("low", id="F001", kind="design_conflict")]))
        self.assertEqual(again["verdict"], "REJECTED", "a re-reported design conflict stays high")
        self.assertEqual([(f["id"], f["risk"]) for f in again["findings"]], [("F001", "high")])
        self.assertNotIn("receipt", again)
        self.project.write("src/app.py", "def add(a, b):\n    return int(a) + int(b)  # repaired\n")
        self.project.commit("repair two")
        last, _ = self.review(path, review_answer(resolved=[{"id": "F001", "evidence": "follows the design"}]))
        self.assertEqual(last["verdict"], "APPROVED")
        self.assertTrue(Path(last["receipt"]).exists())

    def test_review_requirement_gap_blocks(self):
        path = self.approved_spec()
        result, _ = self.review(path, review_answer([finding("medium", kind="requirement_gap")]))
        self.assertEqual(result["verdict"], "REJECTED")
        self.assertEqual(result["findings"][0]["risk"], "high")

    def test_review_prompt_carries_design_conflict_instruction(self):
        path = self.approved_spec()
        _, engine = self.review(path, review_answer())
        prompt = " ".join(engine.requests[0].prompt.split())
        for text in ("governing design", "`design_conflict`", "document path and section",
                     "Every other finding is a `defect`",
                     "`design_conflict` and `requirement_gap` findings are always high risk"):
            self.assertIn(text, prompt)


class ProjectCheckTests(KindCase):
    def test_project_check_findings_are_high_defects(self):
        check = lambda config, step, data: ["the check failed"]
        with mock.patch("vitr.extensions.checks", lambda: [check]):
            proposed, _ = self.propose(proposal_answer())
        self.assertEqual([(f["kind"], f["risk"]) for f in proposed["findings"]], [("defect", "high")])
        path = self.approved_spec()
        with mock.patch("vitr.extensions.checks", lambda: [check]):
            reviewed, _ = self.review(path, review_answer())
        self.assertEqual([(f["kind"], f["risk"]) for f in reviewed["findings"]], [("defect", "high")])


class StoredFindingTests(KindCase):
    def test_findings_without_kind_keep_their_stored_risk(self):
        result, _ = self.propose(proposal_answer(findings=[finding("medium")]))
        document = read_json(Path(result["spec"]))
        document["findings"] = [{k: v for k, v in f.items() if k != "kind"} for f in document["findings"]]
        document = specs.sealed(document)
        self.assertEqual(specs.verify(document, self.config), [])
        write_json(Path(result["spec"]), document)
        self.project.commit("spec")
        path = Path(result["spec"])
        first, _ = self.review(path, review_answer([finding("medium")]))
        self.assertEqual(first["verdict"], "APPROVED")
        series_path = next((self.project.root / ".vitr/series").glob("*.json"))
        series = read_json(series_path)
        for item in series["findings"].values():
            item.pop("kind")
            item["risk"] = "low"
        write_json(series_path, series)
        self.project.write("src/app.py", "def add(a, b):\n    return b + a\n")
        self.project.commit("code")
        second, _ = self.review(path, review_answer())
        self.assertEqual(second["verdict"], "APPROVED", "a stored low finding without kind does not block")
        series = read_json(series_path)
        for item in series["findings"].values():
            item["risk"] = "high"
        write_json(series_path, series)
        self.project.write("src/app.py", "def add(a, b):\n    return a + b\n")
        self.project.commit("code again")
        third, _ = self.review(path, review_answer())
        self.assertEqual(third["verdict"], "REJECTED", "a stored high finding without kind blocks")


class SkillTests(KindCase):
    def test_installed_propose_skill_starts_from_the_governing_design(self):
        skills.install(self.project.root)
        text = (self.project.root / ".claude/skills/vitr-propose/SKILL.md").read_text(encoding="utf-8")
        first = text.index("\n1. ")
        write = text.index("\n2. ")
        step_one = text[first:write]
        self.assertIn("governing design", step_one)
        self.assertIn("read each one in full", step_one)
        self.assertIn("Write the proposal from that design", text[write:])
        self.assertIn("Cite each governing document and the passages", text[write:])


class TransportTests(KindCase):
    def test_mcp_and_command_line_settle_kinds_identically(self):
        conflict = proposal_answer(findings=[finding("medium", kind="design_conflict")])
        cli, _ = self.propose(conflict)
        with no_engine():
            assembled = mcp.call(self.project.root, "propose", {"proposal": PROPOSAL})
            over_mcp = mcp.call(self.project.root, "propose", {"proposal": PROPOSAL, "run": assembled["run"],
                                                               "answer": json.loads(json.dumps(conflict))})
        for result in (cli, over_mcp):
            self.assertEqual(result["verdict"], "REJECTED")
            self.assertEqual([(f["kind"], f["risk"]) for f in result["findings"]], [("design_conflict", "high")])

        path = self.approved_spec()
        answer = review_answer([finding("medium", kind="design_conflict")])
        reviewed, _ = self.review(path, answer)
        self.project.write("src/app.py", "def add(a, b):\n    return b + a\n")
        self.project.commit("code")
        with no_engine():
            assembled = mcp.call(self.project.root, "review", {"spec": str(path.relative_to(self.project.root))})
            outcome = mcp.call(self.project.root, "review", {"spec": str(path.relative_to(self.project.root)),
                                                             "run": assembled["run"],
                                                             "answer": [{"cohort": None, "answer": answer}]})
        self.assertEqual(reviewed["verdict"], outcome["verdict"])
        self.assertEqual(reviewed["verdict"], "REJECTED")
        self.assertEqual([(f["kind"], f["risk"]) for f in reviewed["findings"]], [("design_conflict", "high")])
        new = [f for f in outcome["findings"] if f["id"] != "F001"]
        self.assertEqual([(f["kind"], f["risk"]) for f in new], [("design_conflict", "high")])


if __name__ == "__main__":
    unittest.main()
