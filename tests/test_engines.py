"""The command-line engines run an explicit model at the configured effort.

Both built-in engines refuse to start without `[reviewer] models.<engine>`, so a reviewer never
runs its CLI's default model. `[reviewer] efforts` gives each engine an effort level: claude
receives `--effort <level>` and codex `-c model_reasoning_effort="<level>"`.
"""

import json
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from vitr import config as configuration, mcp, steps
from vitr.engines import EngineAnswer, EngineRequest, claude, codex
from vitr.errors import ConfigError, EngineError
from vitr.init import STARTER

from helpers import Project, proposal_answer, review_answer

ROOT = Path(__file__).resolve().parents[1]
ASK_ANSWER = {"status": "COMPLETE", "answer": "One table.", "references": ["docs/architecture.md"],
              "missing": None}
REVIEWER = """
[reviewer]
engines = ["codex", "claude"]
models = { codex = "codex-model", claude = "claude-model" }
efforts = { codex = "none", claude = "low" }
"""


class Launch:
    """Stands in for the reviewer process: records the command and returns a valid answer."""

    def __init__(self, request: EngineRequest | None = None):
        self.commands = []
        self.request = request

    def __call__(self, command, **kwargs):
        self.commands.append(command)
        if command[0] == "codex":
            Path(command[command.index("-o") + 1]).write_text(json.dumps(ASK_ANSWER), encoding="utf-8")
            return subprocess.CompletedProcess(command, 0, "", "")
        envelope = {"type": "result", "is_error": False, "structured_output": ASK_ANSWER,
                    "modelUsage": {"some-other-model": {}}}
        return subprocess.CompletedProcess(command, 0, json.dumps(envelope), "")

    def patch(self):
        return mock.patch("vitr.engines.subprocess.run", self)


class EngineCase(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.dir = Path(self._dir.name)

    def tearDown(self):
        self._dir.cleanup()

    def request(self, model=None, effort=None):
        return EngineRequest(prompt="question", schema={"type": "object"}, cwd=self.dir, run_dir=self.dir,
                             timeout=10, model=model, effort=effort)


class ClaudeEngineTests(EngineCase):
    def test_refuses_to_run_without_a_model_and_names_the_setting(self):
        launch = Launch()
        with launch.patch(), self.assertRaises(EngineError) as caught:
            claude.run(self.request(effort="low"))
        self.assertIn("[reviewer] models.claude", str(caught.exception))
        self.assertEqual(launch.commands, [], "no reviewer process starts")

    def test_passes_the_model_and_effort_and_records_the_configured_model(self):
        launch = Launch()
        with launch.patch():
            answer = claude.run(self.request(model="claude-model", effort="low"))
        command = launch.commands[0]
        self.assertEqual(command[command.index("--model") + 1], "claude-model")
        self.assertEqual(command[command.index("--effort") + 1], "low")
        for kept in ("--restricted", "--strict-mcp-config", "--no-session-persistence", "--json-schema"):
            self.assertIn(kept, command)
        self.assertEqual(command[command.index("--tools") + 1], "Read,Grep,Glob")
        self.assertEqual(answer, EngineAnswer(ASK_ANSWER, "claude-model"))

    def test_no_effort_entry_passes_no_effort_argument(self):
        launch = Launch()
        with launch.patch():
            claude.run(self.request(model="claude-model"))
        self.assertNotIn("--effort", launch.commands[0])


class CodexEngineTests(EngineCase):
    def test_still_refuses_to_run_without_a_model(self):
        launch = Launch()
        with launch.patch(), self.assertRaises(EngineError) as caught:
            codex.run(self.request(effort="none"))
        self.assertIn("[reviewer] models.codex", str(caught.exception))
        self.assertEqual(launch.commands, [])

    def test_passes_the_model_and_the_reasoning_effort_override(self):
        launch = Launch()
        with launch.patch():
            answer = codex.run(self.request(model="codex-model", effort="none"))
        command = launch.commands[0]
        self.assertEqual(command[command.index("-m") + 1], "codex-model")
        self.assertEqual(command[command.index("-c") + 1], 'model_reasoning_effort="none"')
        self.assertEqual(command[command.index("--sandbox") + 1], "read-only")
        self.assertIn("--output-schema", command)
        self.assertEqual(answer, EngineAnswer(ASK_ANSWER, "codex-model"))

    def test_no_effort_entry_passes_no_override(self):
        launch = Launch()
        with launch.patch():
            codex.run(self.request(model="codex-model"))
        self.assertNotIn("-c", launch.commands[0])


class EffortConfigTests(unittest.TestCase):
    def setUp(self):
        self.project = Project()

    def tearDown(self):
        self.project.close()

    def load(self, reviewer):
        text = (self.project.root / "vitr.toml").read_text()
        self.project.write("vitr.toml", text + reviewer)
        return configuration.load(self.project.root)

    def test_efforts_default_to_an_empty_mapping(self):
        self.assertEqual(self.project.config().efforts, {})

    def test_efforts_map_engines_to_levels(self):
        config = self.load(REVIEWER)
        self.assertEqual(config.efforts, {"codex": "none", "claude": "low"})
        self.assertEqual(config.models, {"codex": "codex-model", "claude": "claude-model"})

    def test_any_lowercase_word_is_accepted(self):
        self.assertEqual(self.load('\n[reviewer]\nefforts = { claude = "someday" }\n').efforts,
                         {"claude": "someday"})

    def test_malformed_efforts_name_the_setting(self):
        for bad in ('"low"', '{ claude = 1 }', '{ claude = "" }', '{ claude = "Low" }',
                    '{ codex = "low\\" x=\\"1" }'):
            with self.subTest(efforts=bad):
                text = (self.project.root / "vitr.toml").read_text().split("\n[reviewer]")[0]
                self.project.write("vitr.toml", text + f"\n[reviewer]\nefforts = {bad}\n")
                with self.assertRaises(ConfigError) as caught:
                    configuration.load(self.project.root)
                self.assertIn("[reviewer] efforts", str(caught.exception))


class PropagationTests(unittest.TestCase):
    def setUp(self):
        self.project = Project()
        text = (self.project.root / "vitr.toml").read_text()
        self.project.write("vitr.toml", text + REVIEWER + '\n[review]\ncohort_paths = 1\n'
                           'cohorts = { implementation = ["src/**"], verification = ["tests/**"] }\n')
        self.project.commit("reviewer")
        self.config = self.project.config()
        self.requests = []

    def tearDown(self):
        self.project.close()

    def engine(self, *answers):
        queue = list(answers)

        def make(name):
            def run(request):
                self.requests.append((name, request))
                return EngineAnswer(queue.pop(0) if len(queue) > 1 else queue[0], self.config.models[name])
            return run

        return mock.patch("vitr.extensions.engine", make)

    def test_each_step_gets_the_selected_engines_own_model_and_effort(self):
        with self.engine(ASK_ANSWER):
            steps.ask(self.config, "Where is storage?", "codex")
            steps.ask(self.config, "Where is storage?", "claude")
            steps.ask(self.config, "Where is storage?")
        seen = [(name, r.model, r.effort) for name, r in self.requests]
        self.assertEqual(seen, [("codex", "codex-model", "none"), ("claude", "claude-model", "low"),
                                ("codex", "codex-model", "none")])

    def test_propose_and_every_review_cohort_carry_the_effort(self):
        with self.engine(proposal_answer(scope=["src/**", "tests/**"])):
            result = steps.propose(self.config, "Grow the app.", "claude")
        spec = Path(result["spec"])
        self.project.write("src/a.py", "# a\n")
        self.project.write("tests/test_a.py", "# t\n")
        self.project.commit("change")
        self.requests.clear()
        with self.engine(review_answer()):
            outcome = steps.review(self.config, spec, engine="claude")
        self.assertEqual(outcome["status"], "COMPLETE")
        self.assertGreaterEqual(len(self.requests), 2, "one request per cohort")
        self.assertEqual({(n, r.model, r.effort) for n, r in self.requests}, {("claude", "claude-model", "low")})

    def test_an_engine_without_an_effort_entry_borrows_none(self):
        config = configuration.parse(self.project.root, {
            **tomllib.loads((self.project.root / "vitr.toml").read_text()),
            "reviewer": {"engines": ["codex", "claude"], "models": {"codex": "m", "claude": "n"},
                         "efforts": {"codex": "none"}}})
        self.config = config
        with self.engine(ASK_ANSWER):
            steps.ask(config, "Where is storage?", "claude")
        self.assertIsNone(self.requests[0][1].effort)

    def test_mcp_never_launches_an_engine(self):
        def fail(name):
            raise AssertionError("no engine")

        with mock.patch("vitr.extensions.engine", fail), mock.patch("vitr.engines.subprocess.run", fail):
            assembled = mcp.call(self.project.root, "ask", {"question": "Where is storage?"})
            done = mcp.call(self.project.root, "ask", {"run": assembled["run"], "answer": ASK_ANSWER})
        self.assertEqual((done["status"], done["engine"]), ("COMPLETE", "caller"))


class SelectionTests(unittest.TestCase):
    def test_starter_selects_haiku_at_medium(self):
        reviewer = tomllib.loads(STARTER.format(name="sample"))["reviewer"]
        self.assertEqual(reviewer["engines"], ["claude"])
        self.assertEqual(reviewer["models"], {"claude": "claude-haiku-5-5"})
        self.assertEqual(reviewer["efforts"], {"claude": "medium"})

    def test_starter_parses(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "vitr.toml").write_text(STARTER.format(name="sample"), encoding="utf-8")
            config = configuration.load(Path(directory))
        self.assertEqual((config.models, config.efforts), ({"claude": "claude-haiku-5-5"}, {"claude": "medium"}))

    def test_vitr_runs_codex_first_on_luna_then_haiku(self):
        config = configuration.load(ROOT)
        self.assertEqual(config.engines, ("codex", "claude"))
        self.assertEqual(config.models, {"codex": "gpt-6-luna", "claude": "claude-haiku-5-5"})
        self.assertEqual(config.efforts, {"codex": "medium", "claude": "medium"})

    def test_design_documents_both_settings_and_the_direction(self):
        design = (ROOT / "Vault/docs/design/review-process.md").read_text(encoding="utf-8")
        engines = design.split("## Engines", 1)[1].split("\n## ", 1)[0]
        for text in ("`[reviewer] models.claude`", "`[reviewer] models.codex`", "`[reviewer] efforts`",
                     "`--effort <level>`", '`-c model_reasoning_effort="<level>"`',
                     "You can use medium reasoning though", "0012-reviewer-effort-medium.md"):
            self.assertIn(text, engines)
        self.assertIn('efforts = { codex = "medium", claude = "medium" }', design)


if __name__ == "__main__":
    unittest.main()
