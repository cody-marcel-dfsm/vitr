"""Validate a reviewer's structured answer against its step schema.

The reviewer is the agent running Vitr, so its answer arrives as data: from
the command line it comes from the engine process, over MCP it comes from the
calling agent. Either way Vitr checks the answer against the step's JSON
schema before it runs the step's result processing. A malformed answer is a
bad answer, not a step failure: the run stays open and the reviewer can
answer again.
"""

from __future__ import annotations

from typing import Any

from .prompt import schema

_TYPES = {"string": str, "integer": int, "number": (int, float), "boolean": bool,
          "array": list, "object": dict, "null": type(None)}


def validate(step: str, answer: Any) -> list[str]:
    """Every problem with `answer` as a `step` answer. Empty means valid."""
    return _validate(schema(step), answer, "answer")


def _validate(schema: dict[str, Any], value: Any, path: str) -> list[str]:
    problems = []
    expected = schema.get("type")
    if expected is not None:
        names = [expected] if isinstance(expected, str) else expected
        if not any(_isinstance(value, name) for name in names):
            return [f"{path} must be {' or '.join(names)}"]
    if "enum" in schema and value not in schema["enum"]:
        problems.append(f"{path} must be one of {', '.join(repr(item) for item in schema['enum'])}")
    if isinstance(value, dict):
        for key in schema.get("required", []):
            if key not in value:
                problems.append(f"{path} is missing {key!r}")
        for key, subschema in schema.get("properties", {}).items():
            if key in value:
                problems.extend(_validate(subschema, value[key], f"{path}.{key}"))
        if schema.get("additionalProperties") is False:
            for key in value:
                if key not in schema.get("properties", {}):
                    problems.append(f"{path} has unknown field {key!r}")
    if isinstance(value, list):
        for index, item in enumerate(value):
            problems.extend(_validate(schema["items"], item, f"{path}[{index}]"))
    return problems


def _isinstance(value: Any, name: str) -> bool:
    if name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if name == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    return isinstance(value, _TYPES[name])
