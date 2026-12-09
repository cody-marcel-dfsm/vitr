"""The sealed specification `vitr-spec/1`: sealing, privacy scan and verification."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from . import gitio
from .canonical import canonical, sha256
from .config import Config

KIND = "vitr-spec/1"
FIELDS = ("kind", "title", "change_class", "base", "scope", "acceptance", "tests", "data_types",
          "findings", "classifications", "references", "verdict", "stamp")
OPTIONAL = ("replaces", "fields")
RISKS = ("high", "medium", "low")

SECRET_PATTERNS = (
    ("private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("AWS access key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("GitHub token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b")),
    ("API secret key", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b")),
    ("Slack token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b")),
    ("credential assignment", re.compile(r"(?i)\b(password|passwd|secret|token|api_key)\s*[:=]\s*['\"]?[^\s'\"]{8,}")),
    ("email address", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
)
VERBATIM_LENGTH = 120


def blank(value: Any) -> bool:
    """A field value is blank when it is not a string, or is empty or only whitespace."""
    return not isinstance(value, str) or not value.strip()


def field_values(entries: list[dict[str, Any]], config: Config) -> tuple[dict[str, str], list[str]]:
    """Map a propose answer's `fields` entries to the sealed `fields` object.

    Returns the declared values in declaration order, stored exactly as
    answered, and one problem per declared field that has no entry, a blank
    value or more than one entry. Entries for undeclared names are ignored.
    """
    values, problems = {}, []
    for name, description in config.required_fields.items():
        found = [entry.get("value") for entry in entries if entry.get("name") == name]
        if len(found) == 1 and not blank(found[0]):
            values[name] = found[0]
        elif len(found) > 1:
            problems.append(f"The required specification field {name!r} ({description}) is answered more than once")
        else:
            problems.append(f"The required specification field {name!r} ({description}) has no value")
    return values, problems


def seal(spec: dict[str, Any]) -> str:
    body = {key: value for key, value in spec.items() if key != "seal"}
    return sha256(KIND + "\0", canonical(body))


def sealed(spec: dict[str, Any]) -> dict[str, Any]:
    out = {key: value for key, value in spec.items() if key != "seal"}
    out["seal"] = seal(out)
    return out


def _strings(value: Any):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def privacy_problems(spec: dict[str, Any], private_texts: list[str]) -> list[str]:
    """Secrets, personal data or verbatim private corpus text in a specification."""
    problems = []
    for text in _strings(spec):
        for label, pattern in SECRET_PATTERNS:
            if pattern.search(text):
                problems.append(f"contains a possible {label}")
        if len(text) >= VERBATIM_LENGTH:
            for start in range(0, len(text) - VERBATIM_LENGTH + 1, VERBATIM_LENGTH // 2):
                window = text[start:start + VERBATIM_LENGTH]
                if any(window in private for private in private_texts):
                    problems.append("quotes private corpus text verbatim")
                    break
    return sorted(set(problems))


def verify(spec: Any, config: Config, check_base: bool = True) -> list[str]:
    """Every problem with a specification's shape, seal, coverage and base. Empty means valid."""
    if not isinstance(spec, dict):
        return ["the specification is not a JSON object"]
    problems = []
    missing = [key for key in (*FIELDS, "seal") if key not in spec]
    if missing:
        problems.append(f"missing fields: {', '.join(missing)}")
    unknown = [key for key in spec if key not in (*FIELDS, *OPTIONAL, "seal")]
    if unknown:
        problems.append(f"unknown fields: {', '.join(unknown)}")
    if missing:
        return problems
    if spec["kind"] != KIND:
        problems.append(f"kind is {spec['kind']!r}, expected {KIND!r}")
    if spec["seal"] != seal(spec):
        problems.append("the seal does not match the content")
    if spec["verdict"] != "APPROVED":
        problems.append("the verdict is not APPROVED")
    if not isinstance(spec["title"], str) or not spec["title"].strip():
        problems.append("title is empty")
    change_class = config.change_classes.get(spec["change_class"])
    if change_class is None:
        problems.append(f"change_class {spec['change_class']!r} is not in vitr.toml")
    if not isinstance(spec["base"], str) or not gitio.HEX40.match(spec["base"]):
        problems.append("base is not a 40-hex commit")
    elif check_base and not gitio.exists(config.root, spec["base"]):
        problems.append(f"base {spec['base']} is not in this repository")
    for key in ("scope", "data_types", "references"):
        if not isinstance(spec[key], list) or not all(isinstance(item, str) for item in spec[key]):
            problems.append(f"{key} must be a list of strings")

    criteria = spec["acceptance"] if isinstance(spec["acceptance"], list) else []
    if not isinstance(spec["acceptance"], list):
        problems.append("acceptance must be a list")
    criterion_ids = [item.get("id") for item in criteria if isinstance(item, dict)]
    if len(criterion_ids) != len(criteria) or not all(isinstance(i, str) for i in criterion_ids):
        problems.append("every acceptance criterion needs an id and a criterion")
    if len(set(criterion_ids)) != len(criterion_ids):
        problems.append("acceptance ids are not unique")

    tests = spec["tests"] if isinstance(spec["tests"], list) else []
    if not isinstance(spec["tests"], list):
        problems.append("tests must be a list")
    test_ids, covered, layers = [], set(), set()
    for test in tests:
        if not isinstance(test, dict) or not all(isinstance(test.get(k), str) for k in ("id", "layer", "target")):
            problems.append("every test needs an id, layer and target")
            continue
        test_ids.append(test["id"])
        layers.add(test["layer"])
        covers = test.get("covers", [])
        if not isinstance(covers, list):
            problems.append(f"test {test['id']} covers must be a list")
            continue
        for criterion in covers:
            if criterion not in criterion_ids:
                problems.append(f"test {test['id']} covers unknown criterion {criterion!r}")
        covered.update(covers)
        if config.layers and test["layer"] not in config.layers:
            problems.append(f"test {test['id']} has unknown layer {test['layer']!r}")
    if len(set(test_ids)) != len(test_ids):
        problems.append("test ids are not unique")
    if change_class is not None and change_class.tests == "spec":
        uncovered = [c for c in criterion_ids if c not in covered]
        if uncovered:
            problems.append(f"acceptance criteria without a test: {', '.join(uncovered)}")
        missing_layers = [layer for layer in change_class.layers if layer not in layers]
        if missing_layers:
            problems.append(f"{change_class.name} needs tests in layers: {', '.join(missing_layers)}")

    findings = spec["findings"] if isinstance(spec["findings"], list) else []
    if any(isinstance(f, dict) and f.get("risk") == "high" and f.get("state") != "resolved" for f in findings):
        problems.append("an approved specification carries an open high-risk finding")

    if "fields" in spec:
        fields = spec["fields"]
        if not isinstance(fields, dict):
            problems.append("fields must be an object")
        else:
            empty = [name for name, value in fields.items() if blank(value)]
            if empty:
                problems.append(f"fields has blank values: {', '.join(empty)}")

    classifications = spec["classifications"]
    if not isinstance(classifications, dict):
        problems.append("classifications must be an object")
    else:
        if classifications.get("api_version") not in ("none", "change"):
            problems.append("classifications.api_version must be none or change")
        if classifications.get("authentication") not in ("none", "authentication"):
            problems.append("classifications.authentication must be none or authentication")
        effects = classifications.get("protected_effects")
        if not isinstance(effects, list) or any(e not in config.protected_effects for e in effects):
            problems.append("classifications.protected_effects must come from vitr.toml")
    return problems


def default_path(config: Config, title: str) -> Path:
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:60] or "change"
    return config.path(config.specs) / f"{slug}.json"
