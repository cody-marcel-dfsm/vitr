"""The command line and the MCP tool both dispatch reindex to the same step and return the same result."""

import io
import json
from contextlib import redirect_stdout
from itertools import count
from unittest import mock

import pytest

from vitr import cli, mcp, steps

from helpers import FileRetriever, indexed_project, use_retriever


@pytest.fixture
def project():
    project = indexed_project()
    yield project
    project.close()


def controlled():
    """Fixed build ids and times, so two runs over the same sources return identical results."""
    numbers = count()
    return (mock.patch("vitr.indexes.new_build_id", lambda: f"20261129T000000Z-{next(numbers):08x}"),
            mock.patch("vitr.steps.utc_now", lambda: "2026-11-29T00:00:00Z"))


def run_cli(project, *args):
    out = io.StringIO()
    with redirect_stdout(out):
        code = cli.main(["-C", str(project.root), *args])
    return code, json.loads(out.getvalue())


def run_mcp(project, arguments):
    messages = [{"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                 "params": {"name": "reindex", "arguments": arguments}}]
    out = io.StringIO()
    mcp.serve(project.root, io.StringIO(json.dumps(messages[0]) + "\n"), out)
    return json.loads(out.getvalue())["result"]


def test_mcp_tool_schema():
    (tool,) = [t for t in mcp.TOOLS if t["name"] == "reindex"]
    schema = tool["inputSchema"]
    assert (schema["type"], list(schema["properties"]), schema.get("required")) == ("object", ["indexes"], None)
    assert {k: v for k, v in schema["properties"]["indexes"].items() if k != "description"} == {
        "type": "array", "items": {"type": "string"}}
    assert "index" not in {t["name"] for t in mcp.TOOLS}


@pytest.mark.parametrize("cli_args, arguments, step_selection", [
    ((), {}, None),
    (("--index", "code"), {"indexes": ["code"]}, ["code"]),
    (("--index", "knowledge", "--index", "code", "--index", "code"), {"indexes": ["knowledge", "code", "code"]},
     ["knowledge", "code", "code"]),
])
def test_cli_and_mcp_dispatch_identically(project, cli_args, arguments, step_selection):
    with mock.patch("vitr.steps.reindex", return_value={"status": "COMPLETE", "marker": 1}) as step:
        code, printed = run_cli(project, "reindex", *cli_args)
        served = run_mcp(project, arguments)
    assert [c.args[1] for c in step.call_args_list] == [step_selection, step_selection]
    assert code == 0 and printed == served["structuredContent"] == {"status": "COMPLETE", "marker": 1}


def test_cli_and_mcp_return_the_same_result(project):
    twin = indexed_project()
    results = []
    try:
        for transport, root in (("cli", project), ("mcp", twin)):
            ids, times = controlled()
            with use_retriever(), ids, times:
                if transport == "cli":
                    code, outcome = run_cli(root, "reindex", "--index", "code")
                    assert code == 0
                else:
                    served = run_mcp(root, {"indexes": ["code"]})
                    assert served["isError"] is False
                    outcome = served["structuredContent"]
            results.append(outcome)
    finally:
        twin.close()
    assert results[0] == results[1]
    assert results[0]["indexes"]["code"]["id"] == "20261129T000000Z-00000000"


def test_partial_failure_is_error_exit(project):
    def make(config, name):
        class Failing(FileRetriever):
            def build(self, documents, directory):
                raise RuntimeError("down")
        return Failing() if name == "knowledge" else FileRetriever()

    with use_retriever(make):
        code, outcome = run_cli(project, "reindex")
        served = run_mcp(project, {})
    assert code == 3 and outcome["status"] == "ERROR" and list(outcome["errors"]) == ["knowledge"]
    assert served["isError"] is True and list(served["structuredContent"]["errors"]) == ["knowledge"]
    assert steps.exit_code(outcome) == 3


def test_unknown_selection_fails_through_both(project):
    code, outcome = run_cli(project, "reindex", "--index", "nope")
    served = run_mcp(project, {"indexes": ["nope"]})["structuredContent"]
    assert code == 3 and outcome == served and "nope" in outcome["errors"]["$run"]


def test_old_index_command_is_gone(project, capsys):
    with pytest.raises(SystemExit):
        cli.main(["-C", str(project.root), "index"])
    assert "invalid choice: 'index'" in capsys.readouterr().err
    assert not hasattr(steps, "index")
