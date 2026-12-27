"""`vitr mcp`: Vitr's steps as MCP tools over standard input and output (JSON-RPC 2.0, one message per line)."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any

from . import __version__, config as configuration, steps
from .errors import VitrError

PROTOCOL = "2025-06-18"
_CONTEXT = {"type": "string", "description": "policy context (default: implementation)"}
_ANSWER = {"type": "object", "description": "the reviewer's structured answer to the assembled prompt"}
_RUN = {"type": "string", "description": "the run to complete; required with answer"}
_MODEL = {"type": "string", "description": "the model that produced the answer"}
_SPEC = {"type": "string", "description": "path of the specification, relative to the project root"}

TOOLS = [
    {"name": "ask", "description": "Answer a question from the project's corpus, with sources. "
                                    "Model step, in two calls. Call without answer to assemble the step: the server "
                                    "returns the prompt, the answer schema and the run id. Give only the prompt and schema to "
                                    "an isolated reviewer session, then call again with run and its answer to complete it. The calling agent is the "
                                    "engine; the server runs no reviewer process.",
     "inputSchema": {"type": "object",
                     "properties": {"question": {"type": "string"}, "answer": _ANSWER, "run": _RUN,
                                    "model": _MODEL, "context": _CONTEXT}}},
    {"name": "propose", "description": "Review a proposed change. On approval, write a sealed specification. "
                                        "Model step, in two calls. Call without answer to assemble the step: the "
                                        "server returns the prompt, the answer schema and the run id. Give only the prompt "
                                        "and schema to an isolated reviewer session, then call again with run and its answer to complete it. The calling "
                                        "agent is the engine; the server runs no reviewer process.",
     "inputSchema": {"type": "object",
                     "properties": {"proposal": {"type": "string", "description": "the proposal text"},
                                    "reconcile": {"type": "array", "items": {"type": "string"}, "description": "assembly-only committed active tips to consolidate"},
                                    "revise": {"type": "string", "description": "specification this replaces"},
                                    "base": {"type": "string", "description": "assembly-only comparison commit; ancestor of captured HEAD, default HEAD"},
                                    "base_only": {"type": "boolean", "description": "assembly-only exact committed-content revision; requires revise and base"},
                                    "out": {"type": "string"}, "answer": _ANSWER, "run": _RUN,
                                    "model": _MODEL, "context": _CONTEXT}}},
    {"name": "rank", "description": "Rank two through 25 alternative proposals for one problem, best first. "
                                     "With the reviewer ranking engine (the default) it is a model step in two calls, like "
                                     "ask: call without answer to assemble, give only the prompt and schema to an isolated "
                                     "reviewer session, then call again with run and its answer. With the jev ranking "
                                     "engine, which vitr.toml [ranking] configures, one call returns the ranking.",
     "inputSchema": {"type": "object",
                     "properties": {"proposals": {"type": "array", "items": {"type": "string"},
                                                  "description": "the alternative proposal texts, in order"},
                                    "ranker": {"type": "string", "enum": ["reviewer", "jev"],
                                               "description": "assembly-only ranking engine (default: [ranking] engine)"},
                                    "answer": _ANSWER, "run": _RUN, "model": _MODEL, "context": _CONTEXT}}},
    {"name": "verify", "description": "Check a specification's shape, seal, coverage and base. Deterministic.",
     "inputSchema": {"type": "object", "required": ["spec"], "properties": {"spec": _SPEC, "context": _CONTEXT}}},
    {"name": "test", "description": "Run exactly the specification's tests on the committed code. Deterministic.",
     "inputSchema": {"type": "object", "required": ["spec"], "properties": {"spec": _SPEC, "context": _CONTEXT}}},
    {"name": "check", "description": "Check the range from a base commit to a commit (HEAD by default): changed "
                                     "code needs a changed "
                                     "specification that verifies and passes its tests; metadata_only projects authenticated roles without execution or approval. Deterministic.",
     "inputSchema": {"type": "object", "required": ["base"],
                     "properties": {"base": {"type": "string", "description": "the commit the range starts from"},
                                    "commit": {"type": "string",
                                               "description": "the commit the range ends at (default: HEAD)"},
                                    "metadata_only": {"type": "boolean", "description": "structural roles only; no tests, models or approval"},
                                    "context": _CONTEXT}}},
    {"name": "review", "description": "Review a finished change at a commit against its specification. "
                                       "Model step, in two calls. Call without answer to assemble the step: the "
                                       "server returns one prompt per cohort, the answer schema and the run id. "
                                       "Give each prompt and the schema, and nothing else, to an isolated reviewer session, then "
                                       "call again with run and answer, a list with one answer per cohort, to complete it. The calling agent is the engine; the "
                                       "server runs no reviewer process.",
     "inputSchema": {"type": "object",
                     "properties": {"spec": _SPEC, "commit": {"type": "string", "description": "default HEAD"},
                                    "request": {"type": "string"},
                                    "answer": {"type": "array", "description": "one {cohort, answer} per cohort",
                                               "items": {"type": "object", "required": ["answer"],
                                                         "properties": {"cohort": {"type": ["string", "null"]},
                                                                        "answer": _ANSWER}}},
                                    "run": _RUN, "model": _MODEL, "context": _CONTEXT}}},
    {"name": "reindex", "description": "Rebuild every configured index, or the named ones, completely from the "
                                       "current sources, and publish each new build atomically. Deterministic.",
     "inputSchema": {"type": "object",
                     "properties": {"indexes": {"type": "array", "items": {"type": "string"},
                                                "description": "index names to rebuild (default: every index)"}}}},
    {"name": "status", "description": "Show review series, open findings, the quality record and index freshness.",
     "inputSchema": {"type": "object", "properties": {}}},
]


def call(root: Path, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    started = time.time()
    result = _call(root, name, arguments)
    one_call = name == "rank" and "answer" not in arguments and isinstance(result, dict) \
        and result.get("status") != "AWAITING_REVIEWER"
    if name in steps.MODEL_STEPS and isinstance(result, dict) and not one_call:
        try:
            result = steps.record_caller_timing(configuration.load(root), result, "answer" in arguments,
                                                started, time.time())
        except (VitrError, OSError, ValueError) as error:
            # A failed timing write keeps the seed check the review result already holds.
            raise steps.carry_seed_evidence(error, steps.result_seed_evidence(result), result.get("run"))
    return result


def _call(root: Path, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    config = configuration.load(root)
    context = arguments.get("context", "implementation")

    def path(key: str) -> Path | None:
        value = arguments.get(key)
        return (root / value) if value else None

    def run() -> str:
        if "run" not in arguments:
            raise VitrError("Completing a step needs the run id from the assemble call")
        return arguments["run"]

    def needs(key: str) -> Any:
        # Model tools take their assembly input only when assembling; completing needs run and answer.
        if key not in arguments:
            raise VitrError(f"Assembling {name} needs {key}")
        return arguments[key]

    if name == "ask":
        if "answer" in arguments:
            return steps.complete_ask(config, run(), arguments["answer"], arguments.get("model"))
        return steps.assemble_ask(config, needs("question"), context)
    if name == "propose":
        if "answer" in arguments:
            if "base" in arguments or "base_only" in arguments or "reconcile" in arguments:
                raise VitrError("Proposal completion uses its captured base and mode; base/base_only/reconcile are assembly-only inputs")
            return steps.complete_propose(config, run(), arguments["answer"], arguments.get("model"))
        return steps.assemble_propose(config, needs("proposal"), path("revise"), path("out"), context,
                                      base=arguments.get("base"), base_only=arguments.get("base_only", False), reconcile=arguments.get("reconcile"))
    if name == "rank":
        if "answer" in arguments:
            if "ranker" in arguments or "proposals" in arguments:
                raise VitrError("Rank completion uses its captured alternatives and engine; proposals and ranker "
                                "are assembly-only inputs")
            return steps.complete_rank(config, run(), arguments["answer"], arguments.get("model"))
        proposals = needs("proposals")
        if not isinstance(proposals, list) or not all(isinstance(item, str) for item in proposals):
            raise VitrError("proposals is a list of proposal texts")
        return steps.assemble_rank(config, [(f"proposal {number}", text) for number, text in enumerate(proposals, 1)],
                                   context, ranker=arguments.get("ranker"))
    if name == "verify":
        return steps.verify(config, path("spec"), context)
    if name == "test":
        return steps.test(config, path("spec"), context)
    if name == "check":
        return steps.check(config, arguments["base"], context, arguments.get("commit", "HEAD"),
                           metadata_only=arguments.get("metadata_only", False))
    if name == "review":
        if "answer" in arguments:
            answers = arguments["answer"]
            if not isinstance(answers, list):
                raise VitrError("The review answer is a list with one answer per cohort")
            # As on the command line, every answer decides (decision 0013): an answer marked
            # INCOMPLETE is decided like a complete one and its missing text is the coverage gap.
            outcomes = {}
            for item in answers:
                if not isinstance(item, dict):
                    raise VitrError("Each review answer is an object with cohort and answer")
                if item.get("cohort") in outcomes:
                    raise VitrError(f"The review answers name cohort {item.get('cohort')!r} more than once")
                answer = item.get("answer")
                if not isinstance(answer, dict):
                    raise VitrError("Each review answer is an object")
                answer, coverage_gap = steps._decided(answer)
                outcomes[item.get("cohort")] = {"status": answer.get("status"), "answer": answer,
                                                "model": arguments.get("model"), "missing": None,
                                                "coverage_gap": coverage_gap}
            return steps.complete_review(config, run(), outcomes)
        needs("spec")
        return steps.assemble_review(config, path("spec"), arguments.get("commit", "HEAD"),
                                     arguments.get("request", ""), context)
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
            # An assembled review's seed check travels on the error itself.
            outcome.update(steps.error_seed_evidence(error))
            arguments = params.get("arguments") or {}
            if "seed_findings" not in outcome and params.get("name") == "review" and "answer" in arguments \
                    and isinstance(arguments.get("run"), str):
                # A completion that failed before loading its run reads the seed check the run recorded.
                try:
                    outcome.update(steps.recorded_seed_evidence(configuration.load(root), arguments["run"]))
                except (VitrError, OSError):
                    pass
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
