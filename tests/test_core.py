import io
import json
import unittest
from pathlib import Path

from vitr import gitio, mcp, skills, spec as specs, steps
from vitr.canonical import read_json
from vitr.config import parse
from vitr.errors import ConfigError, EngineError, EngineTimeout

from helpers import (Project, ScriptedEngine, finding, indexed_project, proposal_answer, review_answer,
                     use_retriever)


class ConfigTests(unittest.TestCase):
    def test_code_include_required(self):
        with self.assertRaises(ConfigError):
            parse(Path("."), {"project": {"name": "x"}, "change_classes": {"docs": {}}})


class GlobTests(unittest.TestCase):
    def test_patterns(self):
        self.assertTrue(gitio.matches("src/a/b.py", ("src/**",)))
        self.assertTrue(gitio.matches("pyproject.toml", ("pyproject.toml",)))
        self.assertTrue(gitio.matches("a/b/c.py", ("**/*.py",)))
        self.assertTrue(gitio.matches("c.py", ("**/*.py",)))
        self.assertFalse(gitio.matches("docs/a.md", ("src/**", "**/*.py")))
        self.assertFalse(gitio.matches("src/a/b.py", ("src/*.py",)))


class ProjectCase(unittest.TestCase):
    def setUp(self):
        self.project = Project()
        self.config = self.project.config()

    def tearDown(self):
        self.project.close()

    def propose(self, *answers):
        engine = ScriptedEngine(*answers)
        with engine.patch():
            return steps.propose(self.config, "Add subtraction to the app.", "claude"), engine


class ProposeTests(ProjectCase):
    def test_approved_proposal_writes_a_valid_sealed_spec(self):
        result, engine = self.propose(proposal_answer())
        self.assertEqual((result["status"], result["verdict"]), ("COMPLETE", "APPROVED"))
        document = read_json(Path(result["spec"]))
        self.assertEqual(document["seal"], specs.seal(document))
        self.assertEqual(specs.verify(document, self.config), [])
        self.assertEqual(document["stamp"]["model"], "test-model")
        self.assertEqual(document["base"], self.project.head())
        prompt = engine.requests[0].prompt
        self.assertIn("Records live in one table.", prompt)
        self.assertIn("docs/decisions/0001.md", prompt)

    def test_high_finding_is_a_corral_carried_in_the_sealed_spec(self):
        result, _ = self.propose(proposal_answer(findings=[finding("high")]))
        self.assertEqual(result["verdict"], "APPROVED")
        self.assertEqual(steps.exit_code(result), 0)
        document = read_json(Path(result["spec"]))
        self.assertEqual([(f["risk"], f["state"]) for f in document["findings"]], [("high", "open")])
        self.assertEqual(specs.verify(document, self.config), [])

    def test_medium_finding_does_not_block(self):
        result, _ = self.propose(proposal_answer(findings=[finding("medium")]))
        self.assertEqual(result["verdict"], "APPROVED")

    def test_uncovered_criterion_is_incomplete_not_sealed(self):
        answer = proposal_answer(acceptance=[{"id": "A1", "criterion": "x"}, {"id": "A2", "criterion": "y"}])
        result, _ = self.propose(answer)
        self.assertEqual(result["status"], "INCOMPLETE")
        self.assertIn("A2", result["missing"])
        self.assertEqual(steps.exit_code(result), 2)

    def test_secret_is_never_sealed(self):
        result, _ = self.propose(proposal_answer(title="Use token=abcdefgh12345678"))
        self.assertEqual(result["status"], "INCOMPLETE")
        self.assertIn("credential", result["missing"])

    def test_engine_error_and_timeout(self):
        result, _ = self.propose(EngineError("boom"))
        self.assertEqual((result["status"], steps.exit_code(result)), ("ERROR", 3))
        result, _ = self.propose(EngineTimeout("slow"))
        self.assertEqual((result["status"], steps.exit_code(result)), ("INCOMPLETE", 2))

    def test_build_policy_refuses_model_step(self):
        engine = ScriptedEngine()
        with engine.patch():
            result = steps.propose(self.config, "x", "claude", context="build")
        self.assertEqual((result["status"], steps.exit_code(result)), ("POLICY", 4))
        self.assertEqual(engine.requests, [])

    def test_tampered_spec_fails_verify(self):
        result, _ = self.propose(proposal_answer())
        path = Path(result["spec"])
        document = read_json(path)
        document["title"] = "Something else"
        path.write_text(json.dumps(document))
        outcome = steps.verify(self.config, path)
        self.assertEqual(outcome["verdict"], "REJECTED")
        self.assertIn("the seal does not match the content", outcome["problems"])


class ReviewTests(ProjectCase):
    def approved_spec(self):
        result, _ = self.propose(proposal_answer())
        self.project.commit("spec")
        return Path(result["spec"])

    def review(self, path, *answers, request=""):
        engine = ScriptedEngine(*answers)
        with engine.patch():
            return steps.review(self.config, path, "HEAD", request, "claude"), engine

    def test_review_reads_the_named_commit_not_the_working_tree(self):
        path = self.approved_spec()
        self.project.write("src/app.py", "def add(a, b):\n    return a - b  # uncommitted\n")
        result, engine = self.review(path, review_answer())
        self.assertEqual(result["verdict"], "APPROVED")
        candidate = engine.requests[0].cwd
        self.assertFalse(candidate.exists(), "the exported candidate is removed after the run")
        self.assertNotIn("uncommitted", engine.requests[0].prompt)
        self.assertTrue(Path(result["receipt"]).exists())

    def test_non_code_change_keeps_identity(self):
        path = self.approved_spec()
        first, _ = self.review(path, review_answer())
        self.project.write("docs/architecture.md", "# Architecture\n\n## Storage\n\nEdited.\n")
        self.project.commit("docs only")
        second, engine = self.review(path, review_answer())
        self.assertEqual(first["code_sha256"], second["code_sha256"])
        self.assertEqual(first["request_sha256"], second["request_sha256"])
        self.assertIn("repeat", second, "the same request on the same code is a repeat")
        self.assertIn("earlier attempts at this request", engine.requests[0].prompt)

    def test_code_change_changes_identity(self):
        path = self.approved_spec()
        first, _ = self.review(path, review_answer())
        self.project.write("src/app.py", "def add(a, b):\n    return b + a\n")
        self.project.commit("code")
        second, _ = self.review(path, review_answer())
        self.assertNotEqual(first["request_sha256"], second["request_sha256"])
        self.assertNotIn("repeat", second)

    def test_findings_are_stable_across_rounds(self):
        path = self.approved_spec()
        first, _ = self.review(path, review_answer([finding("high")]))
        self.assertEqual(first["verdict"], "APPROVED", "an open high finding is carried forward, never a rejection")
        self.assertEqual([f["id"] for f in first["findings"]], ["F001"])
        self.assertEqual(read_json(Path(first["receipt"]))["open_findings"], ["F001"])
        self.project.write("src/app.py", "def add(a, b):\n    return int(a) + int(b)\n")
        self.project.commit("repair")
        second, engine = self.review(path, review_answer(
            [finding("low", paths=("tests/test_app.py",))], resolved=[{"id": "F001", "evidence": "fixed"}],
            presence="yes"))
        self.assertIn("F001", engine.requests[0].prompt)
        self.assertEqual(second["verdict"], "APPROVED")
        self.assertEqual([(f["id"], f["origin"]) for f in second["findings"]], [("F002", "missed")])

    def test_repeat_after_incomplete_records_cause(self):
        path = self.approved_spec()
        first, _ = self.review(path, EngineTimeout("slow"))
        self.assertEqual(first["status"], "INCOMPLETE")
        second, _ = self.review(path, review_answer())
        self.assertEqual(second["repeat"]["cause"], "incomplete")
        self.assertEqual(second["verdict"], "APPROVED", "a repeat is assessed fresh, never answered from history")

    def test_reworded_request_is_related(self):
        path = self.approved_spec()
        first, _ = self.review(path, review_answer())
        second, engine = self.review(path, review_answer(), request="Look at overflow")
        self.assertNotIn("repeat", second)
        self.assertIn(first["run"], read_json(self.config.state / "runs" / second["run"] / "run.json")["related"])

    def test_repair_plan_requested_after_two_rounds_with_open_high_findings(self):
        path = self.approved_spec()
        for _ in range(2):
            self.review(path, review_answer([finding("high")]))
        _, engine = self.review(path, review_answer())
        self.assertIn("repair plan required", engine.requests[0].prompt)
        self.assertEqual(steps.status(self.config)["quality"]["first_pass_approved"], 0,
                         "a first round that left a high finding open is not a first pass")

    def test_status_reports_quality(self):
        path = self.approved_spec()
        self.review(path, review_answer())
        self.review(path, review_answer())
        report = steps.status(self.config)
        self.assertEqual(report["quality"]["first_pass_approved"], 1)
        self.assertEqual(report["quality"]["repeats"], 1)


class SupplementalKnowledgeTests(unittest.TestCase):
    """Indexes are knowledge: rebuilding or editing them never changes what binds a review or a test."""

    def setUp(self):
        self.project = indexed_project()
        self.config = self.project.config()
        self.retriever = use_retriever()
        self.retriever.start()
        self.assertEqual(steps.reindex(self.config)["status"], "COMPLETE")

    def tearDown(self):
        self.retriever.stop()
        self.project.close()

    def test_reindexing_keeps_review_and_test_identity_and_assesses_fresh(self):
        engine = ScriptedEngine(proposal_answer())
        with engine.patch():
            proposed = steps.propose(self.config, "Add subtraction to the app.", "claude")
        path = Path(proposed["spec"])
        self.project.commit("spec")
        first_test = steps.test(self.config, path)

        engine = ScriptedEngine(review_answer())
        with engine.patch():
            first = steps.review(self.config, path, "HEAD", "", "claude")
        self.assertIn("retrieved knowledge docs/architecture.md", engine.requests[0].prompt)

        self.project.write("docs/decisions/0002.md", "# 0002\n\nA new decision only the index carries.\n")
        self.project.commit("knowledge only")
        rebuilt = steps.reindex(self.config)
        self.assertEqual(rebuilt["status"], "COMPLETE")
        self.assertIsNotNone(rebuilt["indexes"]["knowledge"]["replaced"])

        engine = ScriptedEngine(review_answer())
        with engine.patch():
            second = steps.review(self.config, path, "HEAD", "", "claude")
        second_test = steps.test(self.config, path)
        self.assertEqual(len(engine.requests), 1, "the repeated request is assessed fresh")
        self.assertIn("A new decision only the index carries.", engine.requests[0].prompt)
        self.assertEqual((first["code_sha256"], first["request_sha256"]),
                         (second["code_sha256"], second["request_sha256"]))
        self.assertIn("repeat", second)
        self.assertEqual(first_test["code_sha256"], second_test["code_sha256"])
        receipt = read_json(Path(second["receipt"]))
        self.assertFalse({"indexes", "sources_sha256", "retrieved"} & set(receipt))
        self.assertNotIn(rebuilt["indexes"]["knowledge"]["id"], json.dumps(receipt))


class TestStepTests(ProjectCase):
    def test_runs_spec_tests_on_committed_code(self):
        result, _ = self.propose(proposal_answer())
        self.project.commit("spec")
        outcome = steps.test(self.config, Path(result["spec"]), context="build")
        self.assertEqual(outcome["verdict"], "APPROVED", outcome)
        self.assertEqual(outcome["tests"][0]["outcome"], "passed")


class SkillsAndMcpTests(ProjectCase):
    def test_install_and_check(self):
        self.assertEqual(skills.check(self.project.root)["verdict"], "REJECTED")
        installed = skills.install(self.project.root)
        self.assertIn(".claude/skills/vitr-review", installed["installed"])
        self.assertEqual(skills.check(self.project.root)["verdict"], "APPROVED")

    def test_install_never_overwrites_a_foreign_skill(self):
        self.project.write(".claude/skills/vitr-ask/SKILL.md", "mine")
        installed = skills.install(self.project.root)
        self.assertEqual((self.project.root / ".claude/skills/vitr-ask/SKILL.md").read_text(), "mine")
        self.assertTrue(installed["skipped"])

    def test_bundle(self):
        out = self.project.root / "plugin"
        skills.bundle("claude", out)
        manifest = json.loads((out / ".claude-plugin/plugin.json").read_text())
        self.assertEqual(manifest["name"], "vitr")
        self.assertTrue((out / "skills/vitr-propose/SKILL.md").exists())

    def test_mcp_session(self):
        messages = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "status", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "nope", "arguments": {}}},
        ]
        out = io.StringIO()
        mcp.serve(self.project.root, io.StringIO("\n".join(json.dumps(m) for m in messages) + "\n"), out)
        replies = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual([r["id"] for r in replies], [1, 2, 3, 4])
        self.assertEqual({t["name"] for t in replies[1]["result"]["tools"]},
                         {"ask", "propose", "rank", "verify", "test", "check", "review", "reindex", "status"})
        self.assertEqual(replies[2]["result"]["structuredContent"]["step"], "status")
        self.assertIn("error", replies[3])

    def test_mcp_and_cli_share_results(self):
        answer = {"status": "COMPLETE", "answer": "One table.", "references": ["docs/architecture.md"],
                  "missing": None}
        assembled = mcp.call(self.project.root, "ask", {"question": "Where is storage?"})
        self.assertEqual(assembled["status"], "AWAITING_REVIEWER")
        self.assertIn("Records live in one table.", assembled["prompts"][0]["prompt"],
                      "topic sections join the prompt")
        outcome = mcp.call(self.project.root, "ask", {"question": "Where is storage?", "run": assembled["run"],
                                                      "answer": answer})
        self.assertEqual(outcome["answer"], "One table.")
        self.assertEqual(outcome["engine"], "caller", "the calling agent is the engine over MCP")
        engine = ScriptedEngine(answer)
        with engine.patch():
            cli_outcome = steps.ask(self.project.config(), "Where is storage?", "claude")
        self.assertEqual(cli_outcome["answer"], "One table.")
        self.assertEqual(cli_outcome["engine"], "claude", "the command line runs a fresh agent-CLI session")


if __name__ == "__main__":
    unittest.main()


class ReplacementShapeTests(ProjectCase):
    def test_replaces_shape_preserves_contract_and_seal(self):
        result, _ = self.propose(proposal_answer())
        original = read_json(Path(result["spec"]))
        self.assertEqual(specs.verify(original, self.config), [])
        for value in ["a" * 64, "0" * 64]:
            document = specs.sealed({**original, "replaces": value})
            self.assertEqual(specs.verify(document, self.config), [])
            self.assertEqual(document["kind"], "vitr-spec/1")
        for value in [None, [], {}, 7, "", "a" * 63, "a" * 65, "A" * 64,
                      " " + "a" * 64, "a" * 64 + "\n", "g" * 64]:
            with self.subTest(value=value):
                document = specs.sealed({**original, "replaces": value})
                self.assertEqual(specs.verify(document, self.config),
                                 ["replaces must be a 64-character lowercase hexadecimal seal"])

    def test_malformed_field_types_are_verification_problems(self):
        result, _ = self.propose(proposal_answer())
        original = read_json(Path(result["spec"]))
        for value in ([], {}):
            for field in ("change_class", "acceptance_id", "covers_member"):
                with self.subTest(value=value, field=field):
                    document = json.loads(json.dumps(original))
                    if field == "change_class":
                        document[field] = value
                    elif field == "acceptance_id":
                        document["acceptance"][0]["id"] = value
                    else:
                        document["tests"][0]["covers"] = [value]
                    self.assertTrue(specs.verify(specs.sealed(document), self.config))
