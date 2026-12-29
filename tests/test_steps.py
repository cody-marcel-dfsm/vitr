"""First-pass completeness: the property sweep, presence-based origin, revisions and their counts."""

import unittest
from pathlib import Path
from unittest import mock

from vitr import steps
from vitr.canonical import read_json
from vitr.prompt import schema

from helpers import CohortEngine, Project, ScriptedEngine, finding, proposal_answer, review_answer
from test_cohorts import CohortReviewCase

ROOT = Path(__file__).resolve().parents[1]


def text(relative):
    return (ROOT / relative).read_text(encoding="utf-8")


class SeriesCase(unittest.TestCase):
    def setUp(self):
        self.project = Project()
        self.config = self.project.config()
        engine = ScriptedEngine(proposal_answer())
        with engine.patch():
            self.spec = Path(steps.propose(self.config, "Add subtraction to the app.", "claude")["spec"])
        self.project.commit("spec")

    def tearDown(self):
        self.project.close()

    def review(self, *answers):
        engine = ScriptedEngine(*answers)
        with engine.patch():
            return steps.review(self.config, self.spec, "HEAD", "", "claude"), engine

    def repair(self, body="return int(a) + int(b)"):
        self.project.write("src/app.py", f"def add(a, b):\n    {body}  # {self.project.commit_count()}\n")
        return self.project.commit("repair")

    def series(self):
        return read_json(next((self.config.state / "series").glob("*.json")))


def test_property_sweep_instructions():
    # The packaged instructions are code; the governing design is reviewed by Vitr, never tested here.
    role, review = text("src/vitr/reviewer/role.md"), text("src/vitr/reviewer/review.md")
    for phrase in ("property that fails and every place in the candidate where it fails",
                   "entry point, phase and failure path", "`reproduction` and `acceptance_checks`"):
        assert phrase in role, phrase
    assert "only for the same failing instance" in review
    assert "a newly found instance of the same property is a new finding" in review
    for phrase in ("`in_previous_candidate`", "In round 1 it is `unknown`", "`previous_round_commit`",
                   "say why in `reproduction`"):
        assert phrase in review, phrase


class PresenceTests(SeriesCase):
    def check_review_presence_contract(self):
        item = schema("review")["properties"]["findings"]["items"]
        self.assertIn("in_previous_candidate", item["required"])
        self.assertEqual(item["properties"]["in_previous_candidate"]["enum"], ["yes", "no", "unknown"])

        first, engine = self.review(review_answer([finding("high")]))
        self.assertEqual((first["verdict"], [f["id"] for f in first["findings"]]), ("APPROVED", ["F001"]))
        self.assertNotIn('"previous_round_commit"', engine.requests[0].prompt, "round 1 has no previous commit")
        previous = self.project.head()
        self.repair()
        missing = review_answer([finding("low")])
        del missing["findings"][0]["in_previous_candidate"]
        for bad in (missing, review_answer([finding("low")], presence="maybe")):
            with self.subTest(bad=bad["findings"][0].get("in_previous_candidate")):
                result, engine = self.review(bad)
                self.assertNotEqual(result["status"], "COMPLETE")
                self.assertIsNone(result.get("verdict"))
                self.assertEqual(len(self.series()["rounds"]), 1, "a malformed answer leaves the series unchanged")
                self.assertIn(f'"previous_round_commit": "{previous}"', engine.requests[0].prompt)
        for value in ("yes", "no", "unknown"):
            with self.subTest(value=value):
                result, _ = self.review(review_answer([finding("low")], presence=value,
                                                      resolved=[{"id": "F001", "evidence": "fixed"}]))
                self.assertEqual(result["status"], "COMPLETE")

    def test_later_round_prompt_diff_runs_from_the_previous_commit(self):
        self.review(review_answer([finding("high")]))
        previous = self.project.head()
        self.repair()
        with mock.patch.object(steps.gitio, "diff", wraps=steps.gitio.diff) as diff:
            _, engine = self.review(review_answer(resolved=[{"id": "F001", "evidence": "fixed"}]))
        self.assertEqual(diff.call_args.args[1], previous)
        self.assertIn(f'"previous_round_commit": "{previous}"', engine.requests[0].prompt)


class OriginTests(SeriesCase):
    def check_finding_origins(self):
        first, _ = self.review(review_answer([finding("high", paths=("src/app.py",)), finding("low")], presence="yes"))
        self.assertEqual([f["origin"] for f in first["findings"]], ["initial", "initial"], "round 1 ignores presence")
        self.repair()
        changed, unchanged = ("src/app.py",), ("tests/test_app.py",)
        cases = [("yes", changed, "missed"), ("yes", unchanged, "missed"), ("no", changed, "repair"),
                 ("no", unchanged, "repair"), ("unknown", changed, "unclassified"),
                 ("unknown", unchanged, "unclassified")]
        answer = review_answer(resolved=[{"id": "F001", "evidence": "fixed"}, {"id": "F002", "evidence": "fixed"}])
        answer["findings"] = [{**finding("low", paths=paths), "in_previous_candidate": value} for value, paths, _ in cases]
        second, _ = self.review(answer)
        origins = {f["id"]: f["origin"] for f in self.series()["findings"].values()}
        self.assertEqual([origins[f"F{n:03d}"] for n in range(3, 9)], [origin for _, _, origin in cases])
        self.assertEqual(second["verdict"], "APPROVED")

    def test_project_check_findings(self):
        def check(config, step, data):
            return ["blocked"] if step == "review" else []

        with mock.patch("vitr.extensions.checks", lambda: [check]):
            first, _ = self.review(review_answer())
            stored = self.series()["findings"]["F001"]
            self.assertEqual((stored["origin"], "in_previous_candidate" in stored), ("initial", False))
            self.repair()
            self.review(review_answer(resolved=[{"id": "F001", "evidence": "fixed"}]))
        self.assertEqual(self.series()["findings"]["F002"]["origin"], "unclassified")


class RevisionTests(SeriesCase):
    def check_finding_revisions(self):
        original = {**finding("high"), "reproduction": "trickle the body", "required_behavior": "bound the body"}
        first, _ = self.review(review_answer([original]))
        stored = self.series()["findings"]["F001"]
        self.assertEqual(stored["revisions"], [])
        found_in = stored["found_in"]

        self.repair()
        same = {**original, "id": "F001", "summary": "reworded only", "in_previous_candidate": "yes"}
        self.review(review_answer([same]))
        stored = self.series()["findings"]["F001"]
        self.assertEqual(stored["revisions"], [], "no revision without a changed reproduction or required behavior")
        self.assertEqual(stored["summary"], "reworded only")

        for field, value in (("reproduction", "stall the TLS handshake"), ("required_behavior", "bound every phase")):
            with self.subTest(field=field):
                before = {k: stored[k] for k in steps.REVISED_FIELDS}
                self.repair()
                result, _ = self.review(review_answer([{**original, "id": "F001", field: value,
                                                        "in_previous_candidate": "no"}]))
                stored = self.series()["findings"]["F001"]
                self.assertEqual(stored["revisions"][-1], {"replaced_in": result["run"], **before})
                self.assertEqual(set(stored["revisions"][-1]), {"replaced_in", *steps.REVISED_FIELDS})
                self.assertEqual(stored[field], value)
                self.assertEqual((stored["origin"], stored["found_in"]), ("initial", found_in))
        self.assertEqual(len(stored["revisions"]), 2)

    def test_older_findings_without_revisions_read_as_empty(self):
        self.review(review_answer([finding("high")]))
        path = next((self.config.state / "series").glob("*.json"))
        series = read_json(path)
        del series["findings"]["F001"]["revisions"]
        steps.records.Store(self.config).save_series(series)
        self.repair()
        result, _ = self.review(review_answer([{**finding("high", id="F001"), "reproduction": "new instance"}]))
        self.assertEqual(len(self.series()["findings"]["F001"]["revisions"]), 1)
        self.assertEqual(self.status_counts(), (1, 0))

    def status_counts(self):
        quality = steps.status(self.config)["quality"]
        return quality["missed_findings"], quality["unclassified_findings"]


class CohortRevisionTests(CohortReviewCase):
    def check_cohort_finding_revisions(self):
        self.large()
        first = self.review(CohortEngine({"governance": review_answer(), "implementation": review_answer([finding("high")]),
                                          "verification": review_answer()}))
        self.assertEqual((first["verdict"], [f["id"] for f in first["findings"]]), ("APPROVED", ["F001"]))
        self.large()
        governance = {**finding("high", id="F001"), "reproduction": "governance instance"}
        verification = {**finding("high", id="F001"), "reproduction": "verification instance"}
        arrivals = []
        engine = CohortEngine({"governance": review_answer([governance]),
                               "implementation": review_answer(resolved=[{"id": "F001", "evidence": "fixed"}]),
                               "verification": review_answer([verification])},
                              before={"verification": lambda: arrivals.append("verification"),
                                      "governance": lambda: arrivals.append("governance")})
        second = self.review(engine)
        stored = read_json(next((self.project.config().state / "series").glob("*.json")))["findings"]["F001"]
        self.assertEqual(stored["state"], "open", "a re-report keeps it open despite another cohort's resolution")
        self.assertEqual(stored["reproduction"], "governance instance", "the first cohort in configured order wins")
        self.assertEqual(len(stored["revisions"]), 1)
        self.assertEqual(stored["revisions"][0]["reproduction"], "run it")
        self.assertEqual(stored["revisions"][0]["replaced_in"], second["run"])


class QualityCountTests(SeriesCase):
    def check_quality_counts(self):
        self.review(review_answer([finding("high"), finding("low")]))
        self.repair()
        answer = review_answer([{**finding("high", id="F001"), "reproduction": "another instance"}],
                               resolved=[{"id": "F002", "evidence": "fixed"}])
        answer["findings"] += [{**finding("low"), "in_previous_candidate": v} for v in ("yes", "yes", "no", "unknown")]
        self.review(answer)
        series = read_json(next((self.config.state / "series").glob("*.json")))
        series["findings"]["F009"] = {**series["findings"]["F003"], "id": "F009", "state": "resolved"}
        series["findings"]["F010"] = {k: v for k, v in series["findings"]["F006"].items() if k != "revisions"}
        series["findings"]["F010"]["id"] = "F010"
        steps.records.Store(self.config).save_series(series)
        result = steps.status(self.config)
        entry = result["series"][0]
        # missed: F003, F004 and resolved F009 (origin missed) + F001's one revision; unclassified: F006, F010.
        self.assertEqual((entry["missed"], entry["unclassified"]), (4, 2))
        self.assertEqual((result["quality"]["missed_findings"], result["quality"]["unclassified_findings"]), (4, 2))


def run(case, method):
    """Run one case method with its fixture, as the sealed specification's module-level target."""
    instance = case(method)
    instance.setUp()
    try:
        getattr(instance, method)()
    finally:
        instance.tearDown()


def test_review_presence_contract():
    run(PresenceTests, "check_review_presence_contract")


def test_finding_origins():
    run(OriginTests, "check_finding_origins")


def test_finding_revisions():
    run(RevisionTests, "check_finding_revisions")


def test_cohort_finding_revisions():
    run(CohortRevisionTests, "check_cohort_finding_revisions")


def test_quality_counts():
    run(QualityCountTests, "check_quality_counts")


class OwnershipPromptTests(SeriesCase):
    def check_review_assembly_uses_ownership(self):
        spec = self.spec.relative_to(self.project.root).as_posix()
        self.project.write("src/app.py", "def add(a, b):\n    return b + a\n")
        own = self.project.commit(f"own\n\nSpec: {spec}")
        self.project.write("src/other.py", "x = 1\n")
        self.project.commit("another session")
        with mock.patch.object(steps.gitio, "diff", wraps=steps.gitio.diff) as diff:
            _, engine = self.review(review_answer([finding("high")]))
        self.assertEqual([call.args[1:] for call in diff.call_args_list], [(own + "^", own, ["src/app.py"])])
        self.assertIn('"own_commits"', engine.requests[0].prompt)


def test_review_assembly_uses_ownership():
    run(OwnershipPromptTests, "check_review_assembly_uses_ownership")


def test_review_evidence_shows_target_timings_and_the_set_limit():
    """A record with timings shows the reviewer each target's seconds, its slowest tests and the limit."""
    slow = [{"test": f"tests/test_app.py::t{n}", "outcome": "passed", "seconds": float(10 - n)} for n in range(8)]
    tested = {"commit": "c", "code_sha256": "d", "spec": "s", "verdict": "REJECTED", "time": "t", "context": "implementation",
              "uncommitted_code_paths": [],
              "time_limit": {"seconds": 120, "elapsed": 130.0, "exceeded": True, "defect": "test"},
              "tests": [{"id": "T1", "target": "tests/test_app.py", "outcome": "passed", "exit": 0, "output": "",
                         "seconds": 129.5, "durations": slow},
                        {"id": "T2", "target": "tests/test_other.py", "outcome": "failed", "exit": None,
                         "output": "Not started", "seconds": 0.0, "timed_out": True}]}
    evidence = steps._test_evidence(tested)
    assert evidence["time_limit"] == tested["time_limit"]
    first, second = evidence["tests"]
    assert first["seconds"] == 129.5 and first["slowest_tests"] == slow[:5] and "timed_out" not in first
    assert second["timed_out"] is True and "slowest_tests" not in second
    untimed = steps._test_evidence({**tested, "tests": [{"id": "T1", "target": "x", "outcome": "passed", "exit": 0}]})
    del untimed["time_limit"]
    assert set(untimed["tests"][0]) == {"id", "target", "outcome", "exit", "output_tail"}, "older records keep their shape"


def test_test_and_check_record_the_same_limited_set_shape():
    """`vitr test` and `vitr check` record each target's seconds and the set's time_limit alike."""
    project = Project()
    try:
        engine = ScriptedEngine(proposal_answer())
        with engine.patch():
            spec = Path(steps.propose(project.config(), "Add subtraction to the app.", "claude")["spec"])
        base = project.repository.order[0]
        project.commit("spec")
        with mock.patch("vitr.extensions.runner", return_value=lambda config, target: {"outcome": "passed"}):
            tested = steps.test(project.config(), spec)
            checked = steps.check(project.config(), base)
        assert tested["verdict"] == checked["verdict"] == "APPROVED"
        assert tested["time_limit"]["seconds"] == 300 and tested["time_limit"]["exceeded"] is False
        assert isinstance(tested["tests"][0]["seconds"], float)
        records = [read_json(p) for p in (project.root / ".vitr" / "tests").glob("*.json")]
        assert records and all(set(r["time_limit"]) == {"seconds", "elapsed", "exceeded"} for r in records)
        assert "time_limit" not in checked, "a check within its limit keeps its deterministic result"
    finally:
        project.close()
