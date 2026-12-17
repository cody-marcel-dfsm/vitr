"""Ranking alternative proposals: the reviewer engine by default, Jev only through configuration."""

import json
import sys
import unittest

from vitr import config as configuration, mcp, steps
from vitr.errors import ConfigError

from helpers import CONFIG, Project, ScriptedEngine, proposal_answer

FAKE_JEV = """\
import json, os, sys
request = json.load(sys.stdin)
with open("jev-request.json", "w") as out:
    json.dump({"request": request, "secret_seen": os.environ.get("JEV_TEST_SECRET")}, out)
mode = os.environ.get("FAKE_JEV_MODE", "reverse")
if mode == "fail":
    sys.stderr.write("token=SECRET-VALUE")
    sys.exit(7)
if mode == "report":
    print(json.dumps({"error": "access_unavailable"}))
    sys.exit(2)
if mode == "leak":
    print(json.dumps({"error": "credential=SECRET-VALUE"}))
    sys.exit(2)
if mode == "leak_code":
    print(json.dumps({"error": "lowercasecredential"}))
    sys.exit(2)
if mode == "leak_scores":
    print(json.dumps({"items": [{"rank": n, "item": {"id": i}, "score": 0.5,
                                 "criterion_scores": {"fit": "credential=SECRET-VALUE"}}
                                for n, i in ((1, "P1"), (2, "P2"))]}))
    sys.exit(0)
if mode == "extra_scores":
    print(json.dumps({"items": [{"rank": n, "item": {"id": i, "note": "SECRET-VALUE"}, "score": 0.5,
                                 "note": "SECRET-VALUE",
                                 "criterion_scores": {c: 0.5 for c in ("fit", "correct", "complete", "simple")}
                                                     | {"SECRET-VALUE": 1}}
                                for n, i in ((1, "P1"), (2, "P2"))]}))
    sys.exit(0)
if mode in ("huge_score", "infinite_score"):
    score = 10 ** 400 if mode == "huge_score" else float("inf")
    print(json.dumps({"items": [{"rank": n, "item": {"id": i}, "score": score if mode == "infinite_score" else 0.5,
                                 "criterion_scores": {c["id"]: (score if mode == "huge_score" else 0.5)
                                                      for c in request["criteria"]}}
                                for n, i in ((1, "P1"), (2, "P2"))]}))
    sys.exit(0)
if mode == "leak_ok":
    print(json.dumps({"error": "token SECRET-VALUE"}))
    sys.exit(0)
if mode == "garbage":
    print("not json")
    sys.exit(0)
if mode == "sleep":
    import time
    time.sleep(5)
if mode in ("grandchild", "escaped"):
    import subprocess, time
    extra = {"start_new_session": True} if mode == "escaped" else {}
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], **extra)
    with open("grandchild.pid", "w") as out:
        out.write(str(child.pid))
    time.sleep(30)
ids = [item["id"] for item in request["items"]]
if mode == "duplicate":
    ids = [ids[0]] * len(ids)
if mode == "array_id":
    print(json.dumps({"items": [{"rank": n, "item": {"id": ["SECRET-VALUE"]}, "score": 0.5,
                                 "criterion_scores": {}} for n in (1, 2)]}))
    sys.exit(0)
if mode == "bool_rank":
    print(json.dumps({"items": [{"rank": True, "item": {"id": "P1"}, "score": 0.5, "criterion_scores": {}},
                                {"rank": 2, "item": {"id": "P2"}, "score": 0.4, "criterion_scores": {}}]}))
    sys.exit(0)
if mode == "unknown_id":
    print(json.dumps({"items": [{"rank": n, "item": {"id": i}, "score": 0.5,
                                 "criterion_scores": {c["id"]: 0.5 for c in request["criteria"]}}
                                for n, i in ((1, "P1"), (2, "SECRET-VALUE"))]}))
    sys.exit(0)
ranked = list(reversed(ids))
print(json.dumps({"items": [{"rank": n, "item": {"id": i, "content": "x"}, "score": 1 - n / 10,
                             "criterion_scores": {c["id"]: 0.5 for c in request["criteria"]}}
                            for n, i in enumerate(ranked, 1)],
                  "elapsed_ms": 3}))
"""

JEV = f"""
[ranking.jev]
command = [{json.dumps(sys.executable)}, "fake_jev.py"]
timeout = 2
"""


def rank_answer(*ids, status="COMPLETE", missing=None):
    return {"status": status, "ranking": [{"id": i, "rationale": f"{i} fits"} for i in ids],
            "references": ["docs/architecture.md"], "missing": missing}


class RankingCase(unittest.TestCase):
    def setUp(self):
        self.project = Project()
        self.project.write("fake_jev.py", FAKE_JEV)
        self.proposals = [("a.md", "Alternative A: store records in one table."),
                          ("b.md", "Alternative B: store records in two tables.")]

    def tearDown(self):
        self.project.close()

    def configure(self, extra=""):
        self.project.write("vitr.toml", CONFIG + extra)
        return self.project.config()

    def jev_request(self):
        return json.loads((self.project.root / "jev-request.json").read_text())


class ConfigurationTests(RankingCase):
    def test_reviewer_is_the_default_and_jev_needs_explicit_configuration(self):
        config = self.configure()
        self.assertEqual(config.ranking.engine, "reviewer")
        self.assertEqual(config.ranking.jev_command, ())
        self.assertEqual(self.configure(JEV).ranking.engine, "reviewer")
        self.assertEqual(self.configure('\n[ranking]\nengine = "jev"\n' + JEV).ranking.engine, "jev")

    def test_invalid_ranking_configuration_fails_plainly(self):
        bad = ['\n[ranking]\nengine = "jev"\n',
               '\n[ranking]\nengine = "other"\n',
               '\n[ranking]\nmode = "x"\n',
               '\n[ranking.jev]\ncommand = ["x"]\ntimeout = 0\n',
               '\n[ranking.jev]\ncommand = ["x"]\ntimeout = 26\n',
               '\n[ranking]\ncriteria = []\n',
               '\n[ranking]\ncriteria = [{id = "a", instruction = "x", levels = ["one"]}]\n',
               '\n[ranking]\ncriteria = [{id = "a", instruction = "x", levels = ["l", "h"], weight = 101}]\n']
        for extra in bad:
            with self.subTest(extra=extra), self.assertRaises(ConfigError):
                self.configure(extra)

    def test_jev_calls_stop_within_25_seconds_by_default_and_at_most(self):
        self.assertEqual(self.configure('\n[ranking.jev]\ncommand = ["x"]\n').ranking.jev_timeout, 25)
        self.assertEqual(self.configure('\n[ranking.jev]\ncommand = ["x"]\ntimeout = 25\n').ranking.jev_timeout, 25)

    def test_configured_criteria_replace_the_defaults(self):
        config = self.configure('\n[ranking]\ncriteria = [{id = "speed", instruction = "How fast?", '
                                'levels = ["slow", "fast"], weight = 3}]\n')
        self.assertEqual(config.ranking.criteria, ({"id": "speed", "instruction": "How fast?",
                                                    "levels": ["slow", "fast"], "weight": 3},))


class ReviewerRankingTests(RankingCase):
    def test_reviewer_ranks_best_first_and_records_identity(self):
        config = self.configure(JEV)
        engine = ScriptedEngine(rank_answer("P2", "P1"))
        with engine.patch():
            result = steps.rank(config, self.proposals, "claude")
        self.assertEqual(result["status"], "COMPLETE", result)
        self.assertEqual(result["ranker"], "reviewer")
        self.assertEqual([(r["rank"], r["id"], r["source"]) for r in result["ranking"]],
                         [(1, "P2", "b.md"), (2, "P1", "a.md")])
        self.assertEqual(result["ranking"][0]["rationale"], "P2 fits")
        self.assertEqual(len(result["request_sha256"]), 64)
        prompt = engine.requests[0].prompt
        self.assertIn("## Step: rank", prompt)
        self.assertIn("Alternative B", prompt)
        self.assertFalse((self.project.root / "jev-request.json").exists())

    def test_a_repeated_request_is_ranked_fresh_and_recorded_as_a_repeat(self):
        config = self.configure()
        engine = ScriptedEngine(rank_answer("P1", "P2"), rank_answer("P2", "P1"))
        with engine.patch():
            first = steps.rank(config, self.proposals, "claude")
            second = steps.rank(config, self.proposals, "claude")
        self.assertNotIn("repeat", first)
        self.assertEqual(second["repeat"]["earlier"], [first["run"]])
        self.assertEqual(second["ranking"][0]["id"], "P2")
        self.assertEqual(len(engine.requests), 2)

    def test_an_answer_that_skips_an_alternative_leaves_the_run_open(self):
        config = self.configure()
        engine = ScriptedEngine(rank_answer("P1"))
        with engine.patch():
            result = steps.rank(config, self.proposals, "claude")
        self.assertEqual(result["status"], "ERROR")
        self.assertIn("stays open", result["message"])
        completed = steps.complete_rank(config, result["run"], rank_answer("P1", "P2"))
        self.assertEqual([r["id"] for r in completed["ranking"]], ["P1", "P2"])

    def test_an_incomplete_answer_still_ranks_and_reports_the_gap(self):
        config = self.configure()
        engine = ScriptedEngine(rank_answer("P1", "P2", status="INCOMPLETE", missing="decision 0001"))
        with engine.patch():
            result = steps.rank(config, self.proposals, "claude")
        self.assertEqual(result["status"], "COMPLETE")
        self.assertEqual(result["coverage_gap"], "decision 0001")

    def test_the_count_of_alternatives_is_bounded(self):
        config = self.configure()
        for proposals in (self.proposals[:1], [(f"{n}.md", f"text {n}") for n in range(26)]):
            result = steps.rank(config, proposals, "claude")
            self.assertEqual(result["status"], "ERROR")
            self.assertIn("2 through 25", result["message"])

    def test_policy_is_checked_before_any_engine_runs(self):
        config = self.configure('\n[ranking]\nengine = "jev"\n' + JEV)
        result = steps.rank(config, self.proposals, context="build")
        self.assertEqual(result["status"], "POLICY")
        self.assertFalse((self.project.root / "jev-request.json").exists())

    def test_mcp_reviewer_ranking_is_two_phase(self):
        self.configure()
        assembled = mcp.call(self.project.root, "rank", {"proposals": [t for _, t in self.proposals]})
        self.assertEqual(assembled["status"], "AWAITING_REVIEWER")
        self.assertEqual(assembled["schema"]["required"], ["status", "ranking", "references", "missing"])
        result = mcp.call(self.project.root, "rank", {"run": assembled["run"], "answer": rank_answer("P2", "P1")})
        self.assertEqual([r["source"] for r in result["ranking"]], ["proposal 2", "proposal 1"])


class JevRankingTests(RankingCase):
    def setUp(self):
        super().setUp()
        self.config = self.configure('\n[ranking]\nengine = "jev"\n' + JEV)

    def test_jev_ranks_through_the_operator_command(self):
        result = steps.rank(self.config, self.proposals)
        self.assertEqual(result["status"], "COMPLETE", result)
        self.assertEqual((result["ranker"], result["engine"], result["model"]), ("jev", "jev", "jev"))
        self.assertEqual([(r["rank"], r["id"], r["source"]) for r in result["ranking"]],
                         [(1, "P2", "b.md"), (2, "P1", "a.md")])
        self.assertEqual(result["ranking"][0]["criterion_scores"],
                         {"fit": 0.5, "correct": 0.5, "complete": 0.5, "simple": 0.5})
        request = self.jev_request()["request"]
        self.assertEqual(set(request), {"items", "criteria", "brief"})
        self.assertEqual(request["items"], [{"id": "P1", "content": self.proposals[0][1]},
                                            {"id": "P2", "content": self.proposals[1][1]}])
        self.assertEqual(request["criteria"], [dict(c) for c in configuration.DEFAULT_CRITERIA])

    def test_the_operator_environment_reaches_the_command_and_vitr_records_no_credentials(self):
        import os
        from unittest import mock
        with mock.patch.dict(os.environ, {"JEV_TEST_SECRET": "operator-value"}):
            result = steps.rank(self.config, self.proposals)
        self.assertEqual(self.jev_request()["secret_seen"], "operator-value")
        self.assertNotIn("operator-value", json.dumps(result))
        stored = (self.project.root / ".vitr" / "runs" / result["run"] / "run.json").read_text()
        self.assertNotIn("operator-value", stored)

    def test_command_failures_are_errors_without_standard_error(self):
        import os
        from unittest import mock
        cases = {"fail": "exited with status 7", "report": "status 2: access_unavailable", "leak_code": "withheld",
                 "leak_scores": "finite score for each configured criterion",
                 "leak": "withheld", "leak_ok": "withheld", "garbage": "not JSON", "duplicate": "exactly once",
                 "sleep": "within 2 seconds", "array_id": "string id", "bool_rank": "integer rank",
                 "unknown_id": "exactly once"}
        for mode, message in cases.items():
            with self.subTest(mode=mode), mock.patch.dict(os.environ, {"FAKE_JEV_MODE": mode}):
                result = steps.rank(self.config, self.proposals)
                self.assertEqual(result["status"], "ERROR")
                self.assertIn(message, result["message"])
                self.assertNotIn("SECRET-VALUE", json.dumps(result))
                stored = (self.project.root / ".vitr" / "runs" / result["run"] / "run.json").read_text()
                self.assertNotIn("SECRET-VALUE", stored)
                mcp_result = mcp.call(self.project.root, "rank", {"proposals": [t for _, t in self.proposals]})
                self.assertEqual(mcp_result["status"], "ERROR")
                self.assertNotIn("SECRET-VALUE", json.dumps(mcp_result))
                proposed = steps.propose_alternatives(self.config, self.proposals, "claude")
                self.assertEqual((proposed["step"], proposed["status"]), ("rank", "ERROR"))
                self.assertNotIn("SECRET-VALUE", json.dumps(proposed))

    def test_a_successful_result_is_projected_to_its_documented_fields(self):
        import os
        from unittest import mock
        with mock.patch.dict(os.environ, {"FAKE_JEV_MODE": "extra_scores"}):
            result = steps.rank(self.config, self.proposals)
        self.assertEqual(result["status"], "COMPLETE", result)
        self.assertEqual(set(result["ranking"][0]), {"id", "rank", "score", "criterion_scores", "source"})
        self.assertNotIn("SECRET-VALUE", json.dumps(result))
        stored = (self.project.root / ".vitr" / "runs" / result["run"] / "run.json").read_text()
        self.assertNotIn("SECRET-VALUE", stored)

    def test_number_range_never_escapes_validation(self):
        import os
        from unittest import mock
        with mock.patch.dict(os.environ, {"FAKE_JEV_MODE": "huge_score"}):
            self.assertEqual(steps.rank(self.config, self.proposals)["status"], "COMPLETE")
        with mock.patch.dict(os.environ, {"FAKE_JEV_MODE": "infinite_score"}):
            result = steps.rank(self.config, self.proposals)
            self.assertEqual(result["status"], "ERROR")
            self.assertIn("finite score", result["message"])
            self.assertTrue((self.project.root / ".vitr" / "runs" / result["run"] / "run.json").is_file())

    def test_a_timeout_kills_the_command_group_and_never_waits_on_an_escaped_child(self):
        """At the timeout Vitr kills the command's process group (`grandchild` mode) and returns
        within the bound. A child the command moved into its own session (`escaped` mode) is outside
        that group: Vitr does not kill it and never waits on it, so the test removes it itself."""
        import os, signal, time
        from unittest import mock
        for mode in ("grandchild", "escaped"):
            with self.subTest(mode=mode), mock.patch.dict(os.environ, {"FAKE_JEV_MODE": mode}):
                started = time.monotonic()
                result = steps.rank(self.config, self.proposals)
                elapsed = time.monotonic() - started
                self.assertEqual(result["status"], "ERROR")
                self.assertIn("did not answer within 2 seconds", result["message"])
                self.assertLess(elapsed, 4)
                stored = (self.project.root / ".vitr" / "runs" / result["run"] / "run.json").read_text()
                self.assertIn("did not answer within 2 seconds", stored)
                pid = int((self.project.root / "grandchild.pid").read_text())
                if mode == "grandchild":
                    deadline = time.monotonic() + 2
                    while time.monotonic() < deadline:
                        try:
                            os.kill(pid, 0)
                        except ProcessLookupError:
                            break
                        try:
                            os.waitpid(pid, os.WNOHANG)
                        except ChildProcessError:
                            pass
                        time.sleep(0.05)
                    with self.assertRaises(ProcessLookupError):
                        os.kill(pid, 0)
                else:
                    os.kill(pid, 0)  # still running: escaped children stay the command's responsibility
                    os.kill(pid, signal.SIGKILL)

    def test_an_oversized_request_is_refused_before_the_command_runs(self):
        result = steps.rank(self.config, [("a.md", "x" * 40000), ("b.md", "y" * 40000)])
        self.assertEqual(result["status"], "ERROR")
        self.assertIn("65536", result["message"])
        self.assertFalse((self.project.root / "jev-request.json").exists())

    def test_ranker_selects_an_engine_for_one_call(self):
        engine = ScriptedEngine(rank_answer("P1", "P2"))
        with engine.patch():
            result = steps.rank(self.config, self.proposals, "claude", ranker="reviewer")
        self.assertEqual(result["ranker"], "reviewer")
        unconfigured = self.configure()
        result = steps.rank(unconfigured, self.proposals, ranker="jev")
        self.assertEqual(result["status"], "ERROR")
        self.assertIn("[ranking.jev] command", result["message"])

    def test_mcp_jev_ranking_completes_in_one_call(self):
        result = mcp.call(self.project.root, "rank", {"proposals": [t for _, t in self.proposals]})
        self.assertEqual(result["status"], "COMPLETE", result)
        self.assertEqual(result["ranking"][0]["id"], "P2")


class ProposeAlternativesTests(RankingCase):
    def test_propose_reviews_the_top_ranked_alternative(self):
        config = self.configure('\n[ranking]\nengine = "jev"\n' + JEV)
        engine = ScriptedEngine(proposal_answer())
        with engine.patch():
            result = steps.propose_alternatives(config, self.proposals, "claude")
        self.assertEqual(result["verdict"], "APPROVED", result)
        self.assertEqual(result["proposal_source"], "b.md")
        self.assertEqual([r["id"] for r in result["ranking"]], ["P2", "P1"])
        self.assertIn("Alternative B", engine.requests[0].prompt)
        self.assertNotIn("Alternative A", engine.requests[0].prompt)

    def test_a_failed_ranking_proposes_nothing(self):
        import os
        from unittest import mock
        config = self.configure('\n[ranking]\nengine = "jev"\n' + JEV)
        engine = ScriptedEngine()
        with engine.patch(), mock.patch.dict(os.environ, {"FAKE_JEV_MODE": "fail"}):
            result = steps.propose_alternatives(config, self.proposals, "claude")
        self.assertEqual((result["step"], result["status"]), ("rank", "ERROR"))
        self.assertEqual(engine.requests, [])


if __name__ == "__main__":
    unittest.main()
