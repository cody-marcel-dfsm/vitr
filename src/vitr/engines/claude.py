"""The Claude Code CLI in print mode, with read-only tools and the response schema enforced."""

from __future__ import annotations

import json

from ..errors import EngineError
from . import EngineAnswer, EngineRequest, launch

READ_TOOLS = "Read,Grep,Glob"


def run(request: EngineRequest) -> EngineAnswer:
    command = ["claude", "-p", "--output-format", "json",
               "--json-schema", json.dumps(request.schema, separators=(",", ":")),
               "--restricted", "--strict-mcp-config", "--tools", READ_TOOLS,
               "--allowedTools", READ_TOOLS, "--no-session-persistence"]
    for directory in request.read_dirs:
        command += ["--add-dir", str(directory)]
    if request.model:
        command += ["--model", request.model]
    done = launch(command, request, "claude")
    try:
        envelope = json.loads(done.stdout)
    except ValueError:
        raise EngineError("claude returned output that is not JSON") from None
    if isinstance(envelope, list):
        results = [event for event in envelope if isinstance(event, dict) and event.get("type") == "result"]
        if len(results) != 1:
            raise EngineError("claude output has no single result event")
        envelope = results[0]
    if not isinstance(envelope, dict):
        raise EngineError("claude returned no result envelope")
    if envelope.get("is_error"):
        raise EngineError(f"claude reported an error: {str(envelope.get('result'))[-1500:]}")
    answer = envelope.get("structured_output")
    if answer is None:
        try:
            answer = json.loads(envelope.get("result") or "")
        except ValueError:
            raise EngineError("claude returned no structured answer") from None
    usage = envelope.get("modelUsage")
    model = request.model or (next(iter(usage)) if isinstance(usage, dict) and usage else None)
    if not model:
        raise EngineError("claude reported no model identity")
    if not isinstance(answer, dict):
        raise EngineError("claude's answer is not a JSON object")
    return EngineAnswer(answer, model)
