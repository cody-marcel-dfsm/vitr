"""The design's index examples, held here as code, match the implemented contracts.

These are the configuration, record and result examples of the design's Indexes section. The
tests read only code: non-code files never affect a test, so the review keeps the design's copies
in step with these, and these in step with the implementation.
"""

import tomllib
from pathlib import Path

from vitr import cli, indexes, mcp
from vitr.config import parse

CONFIGURATION = """
[corpus.documents]
issues = ["docs/issues/**/*.md"]
guides = ["docs/guides/**", "docs/runbooks/*.md"]

[corpus.indexes.knowledge]
kind = "chroma"
sources = ["authorities", "decisions", "history", "documents.issues"]

[corpus.indexes.code]
kind = "chroma"
sources = ["code", "patterns"]

[corpus.indexes.guides]
kind = "chroma"
sources = ["documents.guides"]
"""

RECORD = {
    "name": "knowledge", "id": "20261129T155115Z-3f2a9c01", "kind": "chroma",
    "sources": ["authorities", "decisions", "history", "documents.issues"],
    "sources_sha256": "9d5ed678fe57bcca610140957afab571b3c1f4b2e9a3b1d1a2f8d2f0e6c1a0b7",
    "documents": 1242, "chunks": 9310, "built": "2026-11-29T15:51:15Z",
}

RESULT = {
    "step": "reindex", "class": "deterministic", "status": "ERROR", "verdict": None,
    "indexes": {"code": {
        "name": "code", "id": "20261129T155117Z-0b6d44e2", "kind": "chroma", "sources": ["code", "patterns"],
        "sources_sha256": "2c26b46b68ffc68ff99b453c1d30413413422d706483bfa0f98a5e886266e7ae",
        "documents": 118, "chunks": 905, "built": "2026-11-29T15:51:17Z", "replaced": "20261128T090000Z-77aa01cd"}},
    "errors": {"knowledge": "Rebuilding index knowledge failed: Building the chroma index failed: embedding "
                            "service unavailable; its live build is unchanged"},
}

STATUS = {"indexes": {"code": None, "guides": None, "knowledge": {**RECORD, "fresh": False}}}


def test_documented_configuration_parses():
    data = {"project": {"name": "x"}, "change_classes": {"docs": {}}, "code": {"include": ["src/**"]},
            "corpus": {"authorities": ["a.md"], "decisions": "d/", "history": "h/", "patterns": "p/",
                       **tomllib.loads(CONFIGURATION)["corpus"]}}
    config = parse(Path("/project"), data)
    assert list(config.indexes) == ["code", "guides", "knowledge"]
    assert config.indexes["code"].sources == ("code", "patterns")
    assert config.indexes["knowledge"].sources == tuple(RECORD["sources"])
    assert config.documents == {"guides": ("docs/guides/**", "docs/runbooks/*.md"), "issues": ("docs/issues/**/*.md",)}
    assert all(index.kind == "chroma" and index.settings == {} for index in config.indexes.values())


def test_documented_records_and_results_match_contracts():
    indexes.check_record(dict(RECORD), RECORD["name"])
    assert set(RESULT) == {"step", "class", "status", "verdict", "indexes", "errors"}
    assert RESULT["status"] == ("ERROR" if RESULT["errors"] else "COMPLETE")
    for name, record in RESULT["indexes"].items():
        assert set(record) == set(indexes.RECORD_KEYS) | {"replaced"}
        indexes.check_record({k: v for k, v in record.items() if k != "replaced"}, name)
        assert indexes.BUILD_ID.match(record["replaced"])
    for name, record in STATUS["indexes"].items():
        if record is not None:
            assert isinstance(record["fresh"], bool)
            indexes.check_record({k: v for k, v in record.items() if k != "fresh"}, name)


def test_command_and_tool_documentation_expose_reindex():
    parser = cli._parser()
    commands = next(a for a in parser._actions if a.dest == "command").choices
    assert "reindex" in commands and "index" not in commands
    reindex = commands["reindex"]
    (selection,) = [a for a in reindex._actions if a.dest == "indexes"]
    assert selection.option_strings == ["--index"] and selection.default is None
    assert type(selection).__name__ == "_AppendAction"
    assert "rebuild" in reindex.format_help()
    tools = {tool["name"]: tool for tool in mcp.TOOLS}
    assert "index" not in tools
    assert "Rebuild every configured index" in tools["reindex"]["description"]
    assert "index freshness" in tools["status"]["description"]
