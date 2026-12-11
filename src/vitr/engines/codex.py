"""The Codex CLI in its read-only sandbox, with the response schema enforced."""

from __future__ import annotations

import json

from ..errors import EngineError
from ..delivery import prepared
from . import EngineAnswer, EngineRequest, launch


def run(request: EngineRequest) -> EngineAnswer:
    with prepared(request) as delivered:
        return _run(delivered)


def _run(request: EngineRequest) -> EngineAnswer:
    if not request.model:
        raise EngineError("The codex engine needs [reviewer] models.codex in vitr.toml")
    schema_file = request.run_dir / "schema.json"
    schema_file.write_text(json.dumps(request.schema), encoding="utf-8")
    output_file = request.run_dir / "answer.json"
    command = ["codex", "exec", "--json", "--sandbox", "read-only", "--ephemeral", "--skip-git-repo-check",
               "-C", str(request.cwd), "--output-schema", str(schema_file), "-o", str(output_file),
               "-m", request.model]
    if request.effort:
        command += ["-c", f'model_reasoning_effort="{request.effort}"']
    for directory in request.read_dirs:
        command += ["--add-dir", str(directory)]
    command.append("-")
    launch(command, request, "codex")
    try:
        answer = json.loads(output_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise EngineError("codex returned no structured answer") from None
    return EngineAnswer(answer, request.model)
