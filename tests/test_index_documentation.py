"""The documented index configuration, records and results match the implemented contracts."""

import json
import re
import tomllib
from pathlib import Path

from vitr import indexes, mcp
from vitr.config import parse

REPOSITORY = Path(__file__).resolve().parents[1]
DESIGN = REPOSITORY / "Vault/docs/design/review-process.md"
ACTIVE = [REPOSITORY / "README.md", REPOSITORY / "Vault/docs/architecture.md", DESIGN]


def blocks(language):
    return re.findall(rf"```{language}\n(.*?)```", DESIGN.read_text(encoding="utf-8"), re.S)


def section(heading):
    text = DESIGN.read_text(encoding="utf-8")
    start = text.index(heading)
    return text[start:text.index("\n## ", start)]


def test_documented_configurations_parse():
    configured = []
    for block in blocks("toml"):
        data = tomllib.loads(block)
        if "indexes" not in data.get("corpus", {}):
            continue
        if "project" not in data:
            data = {"project": {"name": "x"}, "change_classes": {"docs": {}}, "code": {"include": ["src/**"]},
                    "corpus": {"authorities": ["a.md"], "decisions": "d/", "history": "h/", "patterns": "p/",
                               **data["corpus"]}}
        configured.append(parse(Path("/project"), data))
    assert len(configured) == 2
    assert all(config.indexes for config in configured)
    for config in configured:
        for index in config.indexes.values():
            assert index.kind == "chroma" and index.settings == {}


def test_documented_records_and_results_match_contracts():
    examples = [json.loads(block) for block in blocks("json") if '"chunks"' in block]
    records = [e for e in examples if "step" not in e and "indexes" not in e]
    results = [e for e in examples if e.get("step") == "reindex"]
    statuses = [e for e in examples if "step" not in e and "indexes" in e]
    assert len(records) == len(results) == len(statuses) == 1

    indexes.check_record(records[0], records[0]["name"])
    (result,) = results
    assert set(result) == {"step", "class", "status", "verdict", "indexes", "errors"}
    assert (result["class"], result["verdict"]) == ("deterministic", None)
    for name, record in result["indexes"].items():
        assert set(record) == set(indexes.RECORD_KEYS) | {"replaced"}
        indexes.check_record({k: v for k, v in record.items() if k != "replaced"}, name)
    assert result["status"] == ("ERROR" if result["errors"] else "COMPLETE")
    for name, record in statuses[0]["indexes"].items():
        if record is not None:
            assert isinstance(record.pop("fresh"), bool)
            indexes.check_record(record, name)


def test_active_documentation_exposes_reindex():
    for path in ACTIVE:
        text = path.read_text(encoding="utf-8")
        assert "vitr reindex" in text, path
        assert not re.search(r"`vitr index`|vitr index\b(?!es)", text), path
        assert "index = {" not in text, path
    commands = section("## Commands")
    assert "| `vitr reindex [--index <name>]...` |" in commands
    mcp_row = next(line for line in commands.splitlines() if line.startswith("| `vitr mcp`"))
    for tool in mcp.TOOLS:
        assert f"`{tool['name']}`" in mcp_row
    assert "reindex" in {tool["name"] for tool in mcp.TOOLS}
    corpus = section("## Corpus")
    for term in ("retrieved <name> <source>", "sources_sha256", ".vitr/index/lock", "current.json", "`fresh`",
                 "`$run`", "`replaced`", "build(documents, directory)", "query(directory, text, limit)"):
        assert term in corpus, term
