"""`vitr mcp`: Vitr's steps as MCP tools over standard input and output (JSON-RPC 2.0, one message per line)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from . import __version__, config as configuration, steps
from .errors import VitrError

PROTOCOL = "2025-06-18"
_CONTEXT = {"type": "string", "description": "policy context (default: implementation)"}
_ENGINE = {"type": "string", "description": "engine from [reviewer] engines (default: the first)"}
_SPEC = {"type": "string", "description": "path of the specification, relative to the project root"}

TOOLS = [
    {"name": "ask", "description": "Answer a question from the project's corpus, with sources. Model step.",
     "inputSchema": {"type": "object", "required": ["question"],
                     "properties": {"question": {"type": "string"}, "engine": _ENGINE, "context": _CONTEXT}}},
    {"name": "propose", "description": "Review a proposed change. On approval, write a sealed specification. Model step.",
     "inputSchema": {"type": "object", "required": ["proposal"],
                     "properties": {"proposal": {"type": "string", "description": "the proposal text"},
                                    "revise": {"type": "string", "description": "specification this replaces"},
                                    "out": {"type": "string"}, "engine": _ENGINE, "context": _CONTEXT}}},
    {"name": "verify", "description": "Check a specification's shape, seal, coverage and base. Deterministic.",
     "inputSchema": {"type": "object", "required": ["spec"], "properties": {"spec": _SPEC, "context": _CONTEXT}}},
    {"name": "test", "description": "Run exactly the specification's tests on the committed code. Deterministic.",
     "inputSchema": {"type": "object", "required": ["spec"], "properties": {"spec": _SPEC, "context": _CONTEXT}}},
    {"name": "check", "description": "Gate the range from a base commit to HEAD: changed code needs a changed "
                                     "specification that verifies and passes its tests. Deterministic.",
     "inputSchema": {"type": "object", "required": ["base"],
                     "properties": {"base": {"type": "string", "description": "the commit the range starts from"},
                                    "context": _CONTEXT}}},
    {"name": "review", "description": "Review a finished change at a commit against its specification. Model step.",
     "inputSchema": {"type": "object", "required": ["spec"],
                     "properties": {"spec": _SPEC, "commit": {"type": "string", "description": "default HEAD"},
                                    "request": {"type": "string"}, "engine": _ENGINE, "context": _CONTEXT}}},
    {"name": "reindex", "description": "Rebuild every configured index, or the named ones, completely from the "
                                       "current sources, and publish each new build atomically. Deterministic.",
     "inputSchema": {"type": "object",
                     "properties": {"indexes": {"type": "array", "items": {"type": "string"},
                                                "description": "index names to rebuild (default: every index)"}}}},
    {"name": "status", "description": "Show review series, open findings, the quality record and index freshness.",
     "inputSchema": {"type": "object", "properties": {}}},
]


def call(root: Path, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    config = configuration.load(root)
    context = arguments.get("context", "implementation")

    def path(key: str) -> Path | None:
        value = arguments.get(key)
        return (root / value) if value else None

    if name == "ask":
        return steps.ask(config, arguments["question"], arguments.get("engine"), context)
    if name == "propose":
        return steps.propose(config, arguments["proposal"], arguments.get("engine"), path("revise"), path("out"), context)
    if name == "verify":
        return steps.verify(config, path("spec"), context)
    if name == "test":
        return steps.test(config, path("spec"), context)
    if name == "check":
        return steps.check(config, arguments["base"], context)
    if name == "review":
        return steps.review(config, path("spec"), arguments.get("commit", "HEAD"), arguments.get("request", ""),
                            arguments.get("engine"), context)
    if name == "reindex":
        return steps.reindex(config, arguments.get("indexes"))
    if name == "status":
        return steps.status(config)
    raise KeyError(name)


def handle(root: Path, message: dict[str, Any]) -> dict[str, Any] | None:
    method, ident = message.get("method"), message.get("id")
    if ident is None:
        return None
    if method == "initialize":
        result = {"protocolVersion": message.get("params", {}).get("protocolVersion", PROTOCOL),
                  "capabilities": {"tools": {}}, "serverInfo": {"name": "vitr", "version": __version__}}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        params = message.get("params", {})
        try:
            outcome = call(root, params.get("name"), params.get("arguments") or {})
        except KeyError as error:
            return _error(ident, -32602, f"Unknown tool or missing argument: {error}")
        except (VitrError, OSError) as error:
            outcome = {"status": "ERROR", "verdict": None, "message": str(error)}
        failed = outcome.get("status") in ("ERROR", "POLICY")
        result = {"content": [{"type": "text", "text": json.dumps(outcome, indent=2, ensure_ascii=False)}],
                  "structuredContent": outcome, "isError": failed}
    else:
        return _error(ident, -32601, f"Method not found: {method}")
    return {"jsonrpc": "2.0", "id": ident, "result": result}


def _error(ident: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": ident, "error": {"code": code, "message": message}}


def serve(root: Path, stdin=None, stdout=None) -> int:
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    for line in stdin:
        if not line.strip():
            continue
        try:
            message = json.loads(line)
        except ValueError:
            reply = _error(None, -32700, "Parse error")
        else:
            reply = handle(root, message) if isinstance(message, dict) else _error(None, -32600, "Invalid request")
        if reply is not None:
            stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
            stdout.flush()
    return 0
