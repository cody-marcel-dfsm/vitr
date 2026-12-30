import threading
import unittest
from unittest import mock
from pathlib import Path

from vitr import steps
from vitr.canonical import read_json
from vitr.config import parse
from vitr.errors import ConfigError, EngineError, EngineTimeout

from helpers import CLASSIFICATIONS, CohortEngine, Project, ScriptedEngine, finding, proposal_answer, review_answer

BASE = {"project": {"name": "x"}, "change_classes": {"docs": {}}, "code": {"include": ["src/**"]}}


def configured(**review):
    return parse(Path("."), {**BASE, "tests": {"layers": {"unit": "tests/unit/", "functional": "checks"}},
                             **({"review": review} if review else {})})


class CohortConfigTests(unittest.TestCase):
    def test_review_table_is_parsed_and_checked(self):
        config = configured(cohort_paths=5, cohorts={"core": ["src/core/**"], "implementation": ["src/**"]})
        self.assertEqual(config.cohort_paths, 5)
        self.assertEqual(config.cohort_workers, None)
        self.assertEqual(configured(cohort_workers=2).cohort_workers, 2)
        self.assertEqual(config.cohorts, (("core", ("src/core/**",)), ("implementation", ("src/**",))))
        for bad, key in (({"cohort_paths": 0}, "cohort_paths"), ({"cohort_paths": True}, "cohort_paths"),
                         ({"cohort_workers": 0}, "cohort_workers"), ({"cohort_workers": True}, "cohort_workers"),
                         ({"cohorts": {"core": "src/**"}}, "cohorts.core"),
                         ({"cohorts": {"a/b": ["src/**"]}}, "a/b"), ({"cohorts": ["x"]}, "cohorts")):
            with self.subTest(bad=bad), self.assertRaises(ConfigError) as caught:
                configured(**bad)
            self.assertIn(key, str(caught.exception))

    def test_default_cohorts_come_from_the_project(self):
        config = configured()
        self.assertEqual(config.cohorts, (("governance", ()), ("implementation", ()),
                                          ("verification", ("tests/unit/**", "checks/**"))))
        self.assertEqual(config.cohort_paths, 40)
        other = parse(Path("."), {**BASE, "tests": {"layers": {"unit": "spec/"}}})
        self.assertEqual(other.cohorts[2], ("verification", ("spec/**",)))
        custom = configured(cohorts={"core": ["src/core/**"]})
        self.assertEqual([name for name, _ in custom.cohorts], ["core", "implementation"])


class CohortAssignmentTests(unittest.TestCase):
    def test_each_path_joins_one_cohort(self):
        config = configured(cohorts={"core": ["src/core/**"], "wide": ["src/**"], "verification": ["tests/**"]})
        assigned = steps.assign_cohorts(config, ["src/core/a.py", "src/b.py", "tests/t.py", "other/gone.py"])
        self.assertEqual(assigned, {"core": ["src/core/a.py"], "wide": ["src/b.py"], "verification": ["tests/t.py"],
                                    "implementation": ["other/gone.py"]})
        flat = [p for paths in assigned.values() for p in paths]
        self.assertEqual(len(flat), len(set(flat)))
        self.assertEqual(steps.assign_cohorts(config, list(reversed(flat))), assigned)


REVIEW_TABLE = '\n[review]\ncohort_paths = 2\ncohorts = { governance = ["src/policy/**"], implementation = ["src/**"], verification = ["tests/**"] }\n'


class CohortReviewCase(unittest.TestCase):
    """A committed spec in a project whose review splits into cohorts."""

    def setUp(self):
        self.project = Project()
        self.project.write("vitr.toml", (self.project.root / "vitr.toml").read_text() + REVIEW_TABLE)
        self.project.commit("cohorts")
        engine = ScriptedEngine(proposal_answer(scope=["src/**", "tests/**"]))
        with engine.patch():
            self.spec = Path(steps.propose(self.project.config(), "Grow the app.", "claude")["spec"])
        self.project.commit("spec")

    def tearDown(self):
        self.project.close()

    def change(self, *paths):
        for path in paths:
            self.project.write(path, f"# {path} {self.project.commit_count()}\n")
        return self.project.commit("change")

    def review(self, engine, request=""):
        with engine.patch():
            return steps.review(self.project.config(), self.spec, "HEAD", request, "claude")

    def large(self):
        self.change("src/policy/rules.py", "src/a.py", "src/b.py", "tests/test_a.py")


class CohortReviewTests(CohortReviewCase):
    def test_small_candidate_reviews_as_before(self):
        self.change("src/a.py", "src/b.py")
        engine = ScriptedEngine(review_answer())
        result = self.review(engine)
        self.assertEqual(len(engine.requests), 1)
        self.assertNotIn("cohorts", result)
        self.assertEqual(result["verdict"], "APPROVED")
        self.change("src/a.py", "src/b.py", "src/c.py")
        engine = ScriptedEngine(review_answer())
        result = self.review(engine)
        self.assertEqual(len(engine.requests), 1, "one non-empty cohort reviews unsplit")
        self.assertNotIn("cohorts", result)

    def test_large_candidate_runs_one_reviewer_per_cohort(self):
        self.change("src/a.py")
        self.review(ScriptedEngine(review_answer([finding("high", id=None)])))
        self.large()
        engine = CohortEngine({c: review_answer() for c in ("governance", "implementation", "verification")})
        self.review(engine)
        self.assertEqual(set(engine.requests), {"governance", "implementation", "verification"})
        self.assertEqual(len({r.run_dir for r in engine.requests.values()}), 3)
        governance = engine.requests["governance"].prompt
        self.assertIn("src/policy/rules.py", governance)
        self.assertNotIn("+++ b/tests/test_a.py", governance)
        self.assertNotIn("+++ b/src/a.py", governance)
        self.assertIn("+++ b/tests/test_a.py", engine.requests["verification"].prompt)
        for request in engine.requests.values():
            self.assertIn("open findings", request.prompt)
            self.assertIn("F001", request.prompt)
            self.assertTrue((request.run_dir / "prompt.md").exists())

    def test_cohort_workers_bounds_how_many_reviewers_run_at_once(self):
        self.project.write("vitr.toml", (self.project.root / "vitr.toml").read_text().replace(
            "[review]\n", "[review]\ncohort_workers = 1\n", 1))
        self.project.commit("one cohort reviewer at a time")
        self.large()
        lock, running, most = threading.Lock(), [0], [0]

        def enter():
            with lock:
                running[0] += 1
                most[0] = max(most[0], running[0])
            with lock:
                running[0] -= 1

        names = ("governance", "implementation", "verification")
        engine = CohortEngine({c: review_answer() for c in names}, before={c: enter for c in names})
        result = self.review(engine)
        self.assertEqual(set(engine.requests), set(names))
        self.assertEqual(most[0], 1)
        self.assertEqual(result["verdict"], "APPROVED")

    def test_cohorts_combine_into_one_decision(self):
        self.change("src/a.py")
        first = self.review(ScriptedEngine(review_answer([finding("low", id=None)])))
        self.assertEqual([f["id"] for f in first["findings"]], ["F001"])
        self.large()
        done = threading.Event()
        engine = CohortEngine(
            {"governance": review_answer([finding("low", paths=["src/policy/rules.py"])], resolved=[{"id": "F001", "evidence": "gone"}]),
             "implementation": {**review_answer([finding("low", id="F001"), finding("medium", paths=["src/a.py"])]),
                                "classifications": {**CLASSIFICATIONS, "protected_effects": ["stored-data-format"]},
                                "references": ["docs/decisions/0001.md"]},
             "verification": {**review_answer(), "classifications": {**CLASSIFICATIONS, "authentication": "authentication"}}},
            before={"governance": lambda: done.wait(5), "verification": done.set})
        result = self.review(engine)
        findings = {f["id"]: f for f in result["findings"]}
        self.assertEqual(findings["F001"]["state"], "open", "re-reported by one cohort, resolved by another")
        self.assertEqual(findings["F002"]["affected_paths"], ["src/policy/rules.py"], "ids follow cohort order")
        self.assertEqual(findings["F003"]["affected_paths"], ["src/a.py"])
        self.assertEqual(result["verdict"], "APPROVED")
        self.assertEqual(result["classifications"]["protected_effects"], ["stored-data-format"])
        self.assertEqual(result["classifications"]["authentication"], "authentication")
        self.assertEqual(result["references"], ["docs/architecture.md", "docs/decisions/0001.md"])
        series = read_json(self.project.root / ".vitr/series" / f"{result['spec']}.json")
        self.assertEqual(len(series["rounds"]), 2)
        self.assertTrue(Path(result["receipt"]).exists())
        self.change("src/policy/rules.py", "src/a.py", "tests/test_a.py")
        corralled = self.review(CohortEngine({"governance": review_answer([finding("high")]),
                                              "implementation": review_answer(), "verification": review_answer()}))
        self.assertEqual(corralled["verdict"], "APPROVED")
        high = [f["id"] for f in corralled["findings"] if f["risk"] == "high"]
        self.assertEqual(len(high), 1)
        self.assertTrue(set(high) <= set(read_json(Path(corralled["receipt"]))["open_findings"]))

    def test_unfinished_cohort_never_approves(self):
        self.large()
        spec_seal = read_json(self.spec)["seal"]
        series_path = self.project.root / ".vitr/series" / f"{spec_seal}.json"
        for failure, status in ((EngineTimeout("slow"), "INCOMPLETE"), (EngineError("crash"), "ERROR")):
            with self.subTest(status=status):
                engine = CohortEngine({"governance": review_answer(), "implementation": failure,
                                       "verification": review_answer()})
                result = self.review(engine)
                self.assertEqual(result["status"], status)
                self.assertIsNone(result["verdict"])
                self.assertNotIn("receipt", result)
                self.assertFalse(series_path.exists())
                self.assertEqual(set(engine.requests), {"governance", "implementation", "verification"})
                self.assertIn("implementation", result.get("missing") or result.get("message"))

    def test_cohorts_are_recorded(self):
        self.large()
        engine = CohortEngine({c: review_answer() for c in ("governance", "implementation", "verification")},
                              models={"verification": "other-model"})
        result = self.review(engine)
        self.assertEqual([c["name"] for c in result["cohorts"]], ["governance", "implementation", "verification"])
        self.assertEqual(result["cohorts"][2]["model"], "other-model")
        self.assertEqual(result["model"], "test-model, other-model")
        self.assertEqual(result["cohorts"][0]["changed_code_paths"], ["src/policy/rules.py"])
        run = read_json(self.project.root / ".vitr/runs" / result["run"] / "run.json")
        self.assertEqual(run["cohorts"], result["cohorts"])
        receipt = read_json(Path(result["receipt"]))
        self.assertEqual([(c["name"], c["model"]) for c in receipt["cohorts"]],
                         [("governance", "test-model"), ("implementation", "test-model"), ("verification", "other-model")])
        self.change("src/policy/rules.py", "src/a.py", "tests/test_a.py")
        same = self.review(CohortEngine({c: review_answer() for c in ("governance", "implementation", "verification")}))
        self.assertEqual(same["model"], "test-model")

    def test_identity_ignores_cohorts(self):
        self.large()
        cohorts = ("governance", "implementation", "verification")
        split = self.review(CohortEngine({**{c: review_answer() for c in cohorts}, "verification": EngineTimeout("slow")}))
        self.assertEqual(split["status"], "INCOMPLETE")
        engine = CohortEngine({c: review_answer() for c in cohorts})
        again = self.review(engine)
        self.assertEqual(again["repeat"]["earlier"], [split["run"]])
        self.assertEqual(again["repeat"]["cause"], "incomplete")
        self.assertEqual(len(steps.status(self.project.config())["repeats"]), 1, "one repeat event for the run")
        for request in engine.requests.values():
            self.assertIn("earlier attempts at this request", request.prompt)
        self.project.write("vitr.toml", (self.project.root / "vitr.toml").read_text().replace("cohort_paths = 2", "cohort_paths = 99"))
        unsplit_engine = ScriptedEngine(review_answer())
        unsplit = self.review(unsplit_engine)
        self.assertEqual(len(unsplit_engine.requests), 1)
        self.assertEqual((split["request_sha256"], split["code_sha256"]),
                         (unsplit["request_sha256"], unsplit["code_sha256"]))
        self.assertEqual((again["request_sha256"], again["code_sha256"]),
                         (unsplit["request_sha256"], unsplit["code_sha256"]))

    def test_repair_plan_round_is_one_reviewer(self):
        for _ in range(2):
            self.change("src/a.py")
            self.review(ScriptedEngine(review_answer([finding("high")])))
        self.large()
        engine = ScriptedEngine({**review_answer(), "repair_plan": "one plan"})
        result = self.review(engine)
        self.assertEqual(len(engine.requests), 1)
        self.assertIn("repair plan required", engine.requests[0].prompt)
        self.assertNotIn("cohorts", result)
        self.assertEqual(result["repair_plan"], "one plan")

    def test_project_checks_receive_the_combined_answer(self):
        seen = []

        def check(config, step, data):
            if step == "review":
                seen.append(data)
                return ["blocked"] if data["classifications"]["authentication"] == "authentication" else []
            return []

        self.large()
        engine = CohortEngine({"governance": review_answer(), "implementation": review_answer([finding("low")]),
                               "verification": {**review_answer(), "classifications": {**CLASSIFICATIONS, "authentication": "authentication"}}})
        with mock.patch("vitr.extensions.checks", lambda: [check]):
            result = self.review(engine)
        self.assertEqual(len(seen), 1, "checks run once")
        self.assertEqual(set(seen[0]), set(review_answer()))
        self.assertEqual(len(seen[0]["findings"]), 1)
        self.assertEqual(result["verdict"], "APPROVED")
        self.assertIn("blocked", [f["summary"] for f in result["findings"]], "the project check's finding is carried open")

    def test_unsplit_incomplete_answer_decides_and_reports_its_coverage_gap(self):
        self.change("src/a.py")
        answer = {**review_answer(), "status": "INCOMPLETE", "missing": "could not read x", "summary": "partial"}
        result = self.review(ScriptedEngine(answer))
        self.assertEqual((result["status"], result["verdict"], result["coverage_gap"], result["summary"]),
                         ("COMPLETE", "APPROVED", "could not read x", "partial"))
        self.assertIn("receipt", result)
        self.change("src/a.py")
        result = self.review(ScriptedEngine({**review_answer(), "summary": "all clear"}))
        self.assertEqual(result["summary"], "all clear")

    def test_any_cohort_failure_is_attributed(self):
        self.large()
        engine = CohortEngine({"governance": review_answer(), "implementation": OSError("disk full"),
                               "verification": review_answer()})
        result = self.review(engine)
        self.assertEqual(result["status"], "ERROR")
        self.assertEqual([c["status"] for c in result["cohorts"]], ["COMPLETE", "ERROR", "COMPLETE"])
        self.assertIn("implementation: disk full", result["message"])
        self.assertNotIn("receipt", result)

    def test_cohort_run_directory_failure_is_attributed(self):
        self.large()
        engine = CohortEngine({c: review_answer() for c in ("governance", "implementation", "verification")})
        real = Path.mkdir

        def mkdir(path, *args, **kwargs):
            if path.name == "verification" and path.parent.name == "cohorts":
                raise OSError("read-only")
            return real(path, *args, **kwargs)

        with mock.patch.object(Path, "mkdir", mkdir):
            result = self.review(engine)
        self.assertEqual([c["status"] for c in result["cohorts"]], ["COMPLETE", "COMPLETE", "ERROR"])
        self.assertIn("verification: read-only", result["message"])
        self.assertNotIn("receipt", result)

    def test_unsplit_check_receives_the_reviewer_answer(self):
        seen = []
        self.change("src/a.py")
        answer = {**review_answer([finding("low")]), "summary": "exact"}
        with mock.patch("vitr.extensions.checks", lambda: [lambda c, step, data: seen.append(data) or []]):
            self.review(ScriptedEngine(answer))
        self.assertEqual(seen[-1], answer)


if __name__ == "__main__":
    unittest.main()
