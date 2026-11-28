"""Retrieval tests that run on a core-only install, without chromadb."""

import subprocess
import sys
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from vitr import extensions, steps
from vitr.errors import ConfigError
from vitr.retrievers.chroma import Chroma

from helpers import CONFIG, Project

REPOSITORY = Path(__file__).resolve().parents[1]
INDEXED = CONFIG.replace('topics = "docs/topics.toml"\n', 'topics = "docs/topics.toml"\nindex = { kind = "chroma" }\n')


class IndexedCase(unittest.TestCase):
    def setUp(self):
        self.project = Project()
        self.project.write("vitr.toml", INDEXED)
        self.config = self.project.config()

    def tearDown(self):
        self.project.close()


class CoreTests(unittest.TestCase):
    def test_core_does_not_import_chromadb(self):
        code = "import sys, vitr, vitr.retrievers.chroma; print('chromadb' in sys.modules)"
        output = subprocess.run([sys.executable, "-c", code], check=True, capture_output=True, text=True).stdout
        self.assertEqual(output.strip(), "False")

    def test_chroma_entry_point_and_extra(self):
        project = tomllib.loads((REPOSITORY / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        self.assertEqual(project.get("dependencies", []), [])
        self.assertEqual(project["optional-dependencies"]["chroma"], ["chromadb>=1.0"])
        self.assertEqual(project["entry-points"]["vitr.retrievers"]["chroma"], "vitr.retrievers.chroma:Chroma")
        self.assertIs(extensions.load("vitr.retrievers", "chroma"), Chroma)

    def test_workflow_tests_core_and_extra(self):
        workflow = (REPOSITORY / ".github/workflows/tests.yml").read_text(encoding="utf-8")
        self.assertIn("python -m pip install -e .\n", workflow)
        self.assertIn('python -m pip install -e ".[chroma]"', workflow)
        self.assertIn("python -m pytest --ignore=tests/test_chroma.py", workflow)
        chroma_tests = (REPOSITORY / "tests/test_chroma.py").read_text(encoding="utf-8")
        self.assertIn("\nimport chromadb\n", chroma_tests)
        self.assertNotIn("skip", chroma_tests)


class MissingPackageTests(IndexedCase):
    def test_missing_package_fails_plainly(self):
        with mock.patch.dict(sys.modules, {"chromadb": None}):
            with self.assertRaises(ConfigError) as raised:
                Chroma(self.config).query("storage", 8)
            self.assertIn("vitr[chroma]", str(raised.exception))
            result = steps.index(self.config)
        self.assertEqual(result["status"], "ERROR")
        self.assertIn("vitr[chroma]", result["message"])


class IndexResultTests(IndexedCase):
    def test_index_result_reports_counts(self):
        class StandIn:
            def build(self, documents):
                return {"documents": len(documents), "chunks_added": 3, "chunks_removed": 1}

        with mock.patch("vitr.extensions.retriever", lambda config: StandIn()):
            result = steps.index(self.config)
        self.assertEqual({k: result[k] for k in ("step", "class", "status", "verdict")},
                         {"step": "index", "class": "deterministic", "status": "COMPLETE", "verdict": None})
        self.assertEqual((result["documents"], result["chunks_added"], result["chunks_removed"]), (2, 3, 1))
        self.assertTrue(all(isinstance(result[k], int) for k in ("documents", "chunks_added", "chunks_removed")))


if __name__ == "__main__":
    unittest.main()
