"""The calling agent is the engine: the assemble/complete split and the MCP two-phase flow.

Assembling a model step builds the reviewer prompt and opens the run; it
never runs a reviewer process. Completing it takes the reviewer's structured
answer and runs the step's result processing. The command line runs both
phases with a fresh agent-CLI session as the reviewer; over MCP the calling
agent is the reviewer, so a model tool called without an answer assembles and
the same tool called with an answer completes.
"""

import json
import unittest
from pathlib import Path
from unittest import mock

from vitr import mcp, records, spec as specs, steps
from vitr.answer import validate
from vitr.canonical import read_json
from vitr.errors import InvalidAnswer, VitrError
from vitr.prompt import Prompt

from helpers import CLASSIFICATIONS, Project, ScriptedEngine, finding, proposal_answer, review_answer

ASK_ANSWER = {"status": "COMPLETE", "answer": "One table.", "references": ["docs/architecture.md"],
              "missing": None}


def no_engine():
    """An engine that fails the test if Vitr ever tries to run a reviewer process."""
    def fail(name):
        raise AssertionError("no engine")

    return mock.patch("vitr.extensions.engine", fail)


class AnswerValidationTests(unittest.TestCase):
    def test_valid_answers_pass(self):
        self.assertEqual(validate("ask", ASK_ANSWER), [])
        self.assertEqual(validate("propose", proposal_answer()), [])
        self.assertEqual(validate("review", review_answer()), [])

    def test_missing_required_field_is_a_problem(self):
        answer = {k: v for k, v in ASK_ANSWER.items() if k != "references"}
        self.assertIn("answer is missing 'references'", validate("ask", answer))

    def test_unknown_field_is_a_problem(self):
        self.assertIn("answer has unknown field 'note'", validate("ask", {**ASK_ANSWER, "note": "hi"}))

    def test_wrong_enum_is_a_problem(self):
        self.assertIn("answer.status must be one of 'COMPLETE', 'INCOMPLETE'",
                      validate("ask", {**ASK_ANSWER, "status": "DONE"}))

    def test_null_where_the_schema_wants_a_string_is_a_problem(self):
        self.assertIn("answer.summary must be string", validate("review", {**review_answer(), "summary": None}))

    def test_nested_finding_problems_are_named(self):
        answer = proposal_answer(findings=[{**finding("high"), "risk": "fatal"}])
        self.assertIn("answer.findings[0].risk must be one of 'high', 'medium', 'low'",
                      validate("propose", answer))


class ProjectCase(unittest.TestCase):
    def setUp(self):
        self.project = Project()
        self.config = self.project.config()

    def tearDown(self):
        self.project.close()

    def run_dir(self, run):
        return self.project.root / ".vitr/runs" / run


class AssembleCompleteTests(ProjectCase):
    def test_assemble_ask_returns_the_call_without_running_an_engine(self):
        with no_engine():
            assembled = steps.assemble_ask(self.config, "Where is storage?")
        self.assertEqual(assembled["status"], "AWAITING_REVIEWER")
        self.assertEqual(assembled["engine"], "caller")
        self.assertEqual(len(assembled["prompts"]), 1)
        self.assertIsNone(assembled["prompts"][0]["cohort"])
        self.assertIn("Records live in one table.", assembled["prompts"][0]["prompt"])
        self.assertEqual(assembled["schema"]["properties"]["answer"]["type"], "string")
        run = read_json(self.run_dir(assembled["run"]) / "run.json")
        self.assertEqual(run["status"], "AWAITING_REVIEWER")
        self.assertTrue((self.run_dir(assembled["run"]) / "pending.json").is_file())
        self.assertTrue((self.run_dir(assembled["run"]) / "prompt.md").is_file())

    def test_complete_ask_returns_the_answer_and_closes_the_run(self):
        assembled = steps.assemble_ask(self.config, "Where is storage?")
        result = steps.complete_ask(self.config, assembled["run"], ASK_ANSWER, model="reviewer-model")
        self.assertEqual((result["status"], result["answer"], result["engine"], result["model"]),
                         ("COMPLETE", "One table.", "caller", "reviewer-model"))
        self.assertFalse((self.run_dir(assembled["run"]) / "pending.json").exists())
        run = read_json(self.run_dir(assembled["run"]) / "run.json")
        self.assertEqual(run["status"], "COMPLETE")

    def test_complete_ask_rejects_a_malformed_answer_and_stays_open(self):
        assembled = steps.assemble_ask(self.config, "Where is storage?")
        with self.assertRaises(InvalidAnswer) as caught:
            steps.complete_ask(self.config, assembled["run"], {"status": "COMPLETE"})
        self.assertIn("not a valid ask answer", str(caught.exception))
        self.assertTrue((self.run_dir(assembled["run"]) / "pending.json").is_file())
        result = steps.complete_ask(self.config, assembled["run"], ASK_ANSWER)
        self.assertEqual(result["status"], "COMPLETE")

    def test_complete_unknown_run_raises(self):
        with self.assertRaises(VitrError) as caught:
            steps.complete_ask(self.config, "20260101T000000Z-deadbeef", ASK_ANSWER)
        self.assertIn("awaits its reviewer", str(caught.exception))

    def test_complete_twice_raises(self):
        assembled = steps.assemble_ask(self.config, "Where is storage?")
        steps.complete_ask(self.config, assembled["run"], ASK_ANSWER)
        with self.assertRaises(VitrError):
            steps.complete_ask(self.config, assembled["run"], ASK_ANSWER)

    def test_assemble_propose_then_complete_writes_the_spec(self):
        with no_engine():
            assembled = steps.assemble_propose(self.config, "Add subtraction to the app.")
        self.assertEqual(assembled["status"], "AWAITING_REVIEWER")
        result = steps.complete_propose(self.config, assembled["run"], proposal_answer())
        self.assertEqual((result["status"], result["verdict"]), ("COMPLETE", "APPROVED"))
        self.assertEqual(result["engine"], "caller")
        document = read_json(Path(result["spec"]))
        self.assertEqual(document["seal"], specs.seal(document))
        self.assertEqual(steps.verify(self.config, Path(result["spec"]))["verdict"], "APPROVED")

    def test_cli_ask_still_runs_a_fresh_agent_cli_session(self):
        engine = ScriptedEngine(ASK_ANSWER)
        with engine.patch():
            result = steps.ask(self.config, "Where is storage?", "claude")
        self.assertEqual(len(engine.requests), 1)
        self.assertEqual((result["status"], result["answer"], result["engine"]), ("COMPLETE", "One table.", "claude"))
        self.assertIn("Records live in one table.", engine.requests[0].prompt)

    def test_unwritten_prompt_is_kept_in_the_pending_record(self):
        store = records.Store(self.config)
        run, record = steps._open_run(store, "ask", "implementation")
        prompt = Prompt(self.config, "ask")
        prompt.data("question", "Where is storage?")
        pending = {"record": record, "inputs": {"question": "Where is storage?"}}
        with mock.patch.object(Path, "write_text", side_effect=OSError("read-only")):
            steps._save_pending(store, run, pending, [(None, prompt)])
        saved = read_json(self.run_dir(run) / "pending.json")
        self.assertEqual(len(saved["unwritten_prompts"]), 1)
        self.assertIn("Where is storage?", saved["unwritten_prompts"][0]["prompt"])

    def test_complete_propose_scans_the_corpus_the_reviewer_was_given(self):
        private = "Private storage note: the ledger keeps every record in one append-only table forever, and the nightly job copies that table to the cold archive bucket."
        self.project.write("docs/architecture.md", "# Architecture\n\n## Storage\n\n" + private + "\n")
        self.project.commit("private corpus")
        assembled = steps.assemble_propose(self.config, "Change storage.")
        self.project.write("docs/architecture.md", "# Architecture\n\n## Storage\n\nRewritten.\n")
        self.project.commit("corpus edit before completion")
        answer = proposal_answer(acceptance=[{"id": "A1", "criterion": private}])
        result = steps.complete_propose(self.config, assembled["run"], answer)
        self.assertEqual((result["status"], result["verdict"]), ("INCOMPLETE", None))
        self.assertIn("quotes private corpus text verbatim", result["missing"])
        self.assertNotIn("spec", result)

    def test_completed_runs_keep_the_full_answer(self):
        assembled = steps.assemble_propose(self.config, "Add subtraction to the app.")
        answer = proposal_answer()
        steps.complete_propose(self.config, assembled["run"], answer)
        self.assertEqual(read_json(self.run_dir(assembled["run"]) / "answer.json"), answer)
        asked = steps.assemble_ask(self.config, "Where is storage?")
        steps.complete_ask(self.config, asked["run"], ASK_ANSWER)
        self.assertEqual(read_json(self.run_dir(asked["run"]) / "answer.json"), ASK_ANSWER)

    def test_cli_malformed_answer_leaves_the_run_open_for_a_corrected_answer(self):
        engine = ScriptedEngine({"status": "COMPLETE"})
        with engine.patch():
            result = steps.ask(self.config, "Where is storage?", "claude")
        self.assertEqual(result["status"], "ERROR")
        self.assertIn("stays open", result["message"])
        self.assertTrue((self.run_dir(result["run"]) / "pending.json").is_file())
        completed = steps.complete_ask(self.config, result["run"], ASK_ANSWER)
        self.assertEqual(completed["status"], "COMPLETE")

    def test_cli_non_object_review_answer_leaves_the_run_and_candidate_open(self):
        spec = self.project.root / McpTwoPhaseTests.approved_spec(self)
        for malformed in ([], None, "text"):
            with self.subTest(answer=malformed):
                engine = ScriptedEngine(malformed)
                with engine.patch():
                    result = steps.review(self.config, spec, engine="claude")
                self.assertEqual(result["status"], "ERROR")
                self.assertIn("stays open", result["message"])
                self.assertTrue((self.run_dir(result["run"]) / "pending.json").is_file())
                self.assertTrue((self.run_dir(result["run"]) / "candidate").is_dir())
                outcome = steps.complete_review(self.config, result["run"],
                                                {None: {"status": "COMPLETE", "answer": review_answer(), "model": "m"}})
                self.assertEqual(outcome["status"], "COMPLETE")

    def test_cli_engine_failure_closes_the_run(self):
        engine = ScriptedEngine(VitrError("engine crashed"))
        with engine.patch():
            result = steps.ask(self.config, "Where is storage?", "claude")
        self.assertEqual(result["status"], "ERROR")
        self.assertFalse((self.run_dir(result["run"]) / "pending.json").exists())

    def test_policy_refusal_records_a_failure_not_an_awaiting_run(self):
        assembled = steps.assemble_propose(self.config, "x", context="build")
        self.assertEqual((assembled["status"], steps.exit_code(assembled)), ("POLICY", 4))
        self.assertFalse((self.run_dir(assembled["run"]) / "pending.json").exists())


class McpTwoPhaseTests(ProjectCase):
    def test_mcp_ask_two_phase(self):
        with no_engine():
            assembled = mcp.call(self.project.root, "ask", {"question": "Where is storage?"})
            self.assertEqual(assembled["status"], "AWAITING_REVIEWER")
            outcome = mcp.call(self.project.root, "ask", {"question": "Where is storage?",
                                                          "run": assembled["run"], "answer": ASK_ANSWER})
        self.assertEqual(outcome["answer"], "One table.")
        self.assertEqual(outcome["engine"], "caller")

    def test_mcp_complete_without_a_run_is_an_error(self):
        message = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                   "params": {"name": "ask", "arguments": {"question": "Where is storage?", "answer": ASK_ANSWER}}}
        reply = mcp.handle(self.project.root, message)
        outcome = reply["result"]["structuredContent"]
        self.assertEqual(outcome["status"], "ERROR")
        self.assertIn("run id", outcome["message"])
        self.assertTrue(reply["result"]["isError"])

    def test_mcp_propose_two_phase_writes_the_spec(self):
        with no_engine():
            assembled = mcp.call(self.project.root, "propose", {"proposal": "Add subtraction to the app."})
            result = mcp.call(self.project.root, "propose", {"proposal": "Add subtraction to the app.",
                                                             "run": assembled["run"], "answer": proposal_answer()})
        self.assertEqual((result["status"], result["verdict"]), ("COMPLETE", "APPROVED"))
        self.assertEqual(steps.verify(self.config, Path(result["spec"]))["verdict"], "APPROVED")

    def approved_spec(self):
        engine = ScriptedEngine(proposal_answer())
        with engine.patch():
            result = steps.propose(self.config, "Add subtraction to the app.", "claude")
        self.project.commit("spec")
        return Path(result["spec"]).relative_to(self.project.root)

    def test_mcp_review_two_phase(self):
        spec = self.approved_spec()
        with no_engine():
            assembled = mcp.call(self.project.root, "review", {"spec": str(spec)})
            self.assertEqual(assembled["status"], "AWAITING_REVIEWER")
            self.assertEqual(len(assembled["prompts"]), 1)
            self.assertIsNone(assembled["prompts"][0]["cohort"])
            outcome = mcp.call(self.project.root, "review", {"spec": str(spec), "run": assembled["run"],
                                                             "answer": [{"cohort": None, "answer": review_answer()}]})
        self.assertEqual((outcome["status"], outcome["verdict"]), ("COMPLETE", "APPROVED"))
        self.assertEqual(outcome["engine"], "caller")
        self.assertTrue(Path(outcome["receipt"]).exists())

    def test_mcp_review_incomplete_answer_issues_no_receipt(self):
        spec = self.approved_spec()
        with no_engine():
            assembled = mcp.call(self.project.root, "review", {"spec": str(spec)})
            answer = {**review_answer(), "status": "INCOMPLETE", "missing": "the diff was not read"}
            outcome = mcp.call(self.project.root, "review", {"spec": str(spec), "run": assembled["run"],
                                                             "answer": [{"cohort": None, "answer": answer}]})
        self.assertEqual((outcome["status"], outcome["verdict"]), ("INCOMPLETE", None))
        self.assertEqual(outcome["missing"], "the diff was not read")
        self.assertNotIn("receipt", outcome)

    def test_mcp_completion_needs_only_run_and_answer(self):
        tools = {tool["name"]: tool for tool in mcp.TOOLS}
        for name in ("ask", "propose", "review"):
            self.assertEqual(tools[name]["inputSchema"].get("required", []), [], name)
        with no_engine():
            asked = mcp.call(self.project.root, "ask", {"question": "Where is storage?"})
            done = mcp.call(self.project.root, "ask", {"run": asked["run"], "answer": ASK_ANSWER})
        self.assertEqual(done["status"], "COMPLETE")
        with self.assertRaises(VitrError) as caught:
            mcp.call(self.project.root, "ask", {})
        self.assertIn("needs question", str(caught.exception))

    def test_mcp_review_completes_without_repeating_spec(self):
        spec = self.approved_spec()
        with no_engine():
            assembled = mcp.call(self.project.root, "review", {"spec": str(spec)})
            outcome = mcp.call(self.project.root, "review", {"run": assembled["run"],
                                                             "answer": [{"cohort": None, "answer": review_answer()}]})
        self.assertEqual(outcome["verdict"], "APPROVED")
        self.assertEqual(read_json(self.run_dir(assembled["run"]) / "answer.json"), review_answer())

    def test_mcp_review_with_a_duplicate_cohort_is_an_error_and_stays_open(self):
        spec = self.approved_spec()
        assembled = mcp.call(self.project.root, "review", {"spec": str(spec)})
        incomplete = {**review_answer(), "status": "INCOMPLETE", "missing": "x"}
        with self.assertRaises(VitrError) as caught:
            mcp.call(self.project.root, "review", {"run": assembled["run"], "answer": [
                {"cohort": None, "answer": incomplete}, {"cohort": None, "answer": review_answer()}]})
        self.assertIn("more than once", str(caught.exception))
        self.assertTrue((self.run_dir(assembled["run"]) / "pending.json").is_file())
        outcome = mcp.call(self.project.root, "review", {"run": assembled["run"],
                                                         "answer": [{"cohort": None, "answer": review_answer()}]})
        self.assertEqual(outcome["verdict"], "APPROVED")

    def test_mcp_review_with_the_wrong_cohorts_is_an_error(self):
        spec = self.approved_spec()
        assembled = mcp.call(self.project.root, "review", {"spec": str(spec)})
        with self.assertRaises(VitrError) as caught:
            mcp.call(self.project.root, "review", {"spec": str(spec), "run": assembled["run"],
                                                   "answer": [{"cohort": "other", "answer": review_answer()}]})
        self.assertIn("cohorts", str(caught.exception))
        self.assertTrue((self.run_dir(assembled["run"]) / "pending.json").is_file(), "the run stays open")

    def test_mcp_deterministic_tools_are_unchanged(self):
        spec = self.approved_spec()
        outcome = mcp.call(self.project.root, "verify", {"spec": str(spec)})
        self.assertEqual(outcome["verdict"], "APPROVED")
        status = mcp.call(self.project.root, "status", {})
        self.assertEqual(status["status"], "COMPLETE")


REVIEW_TABLE = '\n[review]\ncohort_paths = 2\ncohorts = { governance = ["src/policy/**"], implementation = ["src/**"], verification = ["tests/**"] }\n'


class McpSplitReviewTests(ProjectCase):
    def setUp(self):
        super().setUp()
        self.project.write("vitr.toml", (self.project.root / "vitr.toml").read_text() + REVIEW_TABLE)
        self.project.commit("cohorts")
        engine = ScriptedEngine(proposal_answer(scope=["src/**", "tests/**"]))
        with engine.patch():
            result = steps.propose(self.config, "Grow the app.", "claude")
        self.spec = Path(result["spec"]).relative_to(self.project.root)
        self.project.commit("spec")

    def change(self, *paths):
        for path in paths:
            self.project.write(path, f"# {path} {len(self.project.git('log', '--oneline').splitlines())}\n")
        return self.project.commit("change")

    def test_mcp_review_split_across_cohorts(self):
        self.change("src/policy/rules.py", "src/a.py", "src/b.py", "tests/test_a.py")
        with no_engine():
            assembled = mcp.call(self.project.root, "review", {"spec": str(self.spec)})
        self.assertEqual([p["cohort"] for p in assembled["prompts"]],
                         ["governance", "implementation", "verification"])
        answers = [{"cohort": cohort, "answer": review_answer()}
                   for cohort in ("governance", "implementation", "verification")]
        outcome = mcp.call(self.project.root, "review", {"spec": str(self.spec), "run": assembled["run"],
                                                         "answer": answers})
        self.assertEqual((outcome["status"], outcome["verdict"]), ("COMPLETE", "APPROVED"))
        self.assertEqual([c["name"] for c in outcome["cohorts"]],
                         ["governance", "implementation", "verification"])
        self.assertTrue(Path(outcome["receipt"]).exists())

    def test_mcp_review_answer_order_does_not_change_cohort_order(self):
        self.change("src/policy/rules.py", "src/a.py", "src/b.py", "tests/test_a.py")
        assembled = mcp.call(self.project.root, "review", {"spec": str(self.spec)})
        answers = [{"cohort": cohort, "answer": review_answer(findings=[finding("medium", (f"src/{cohort}.py",))])}
                   for cohort in ("verification", "implementation", "governance")]
        outcome = mcp.call(self.project.root, "review", {"run": assembled["run"], "answer": answers})
        self.assertEqual([c["name"] for c in outcome["cohorts"]],
                         ["governance", "implementation", "verification"])
        numbered = {f["id"]: f["affected_paths"] for f in outcome["findings"]}
        self.assertEqual(numbered["F001"], ["src/governance.py"])
        for cohort in ("governance", "implementation", "verification"):
            self.assertTrue((self.run_dir(assembled["run"]) / "cohorts" / cohort / "answer.json").is_file())


if __name__ == "__main__":
    unittest.main()
