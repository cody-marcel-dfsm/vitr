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
OPTIONAL = ("replaces", "fields", "reconciles", "reconciliation", "seeds")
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
    change_class = (config.change_classes.get(spec["change_class"])
                    if isinstance(spec["change_class"], str) else None)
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
    criterion_ids = [identifier for identifier in criterion_ids if isinstance(identifier, str)]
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
            if not isinstance(criterion, str):
                problems.append(f"test {test['id']} covers members must be strings")
                continue
            if criterion not in criterion_ids:
                problems.append(f"test {test['id']} covers unknown criterion {criterion!r}")
            covered.add(criterion)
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

    if "replaces" in spec and (not isinstance(spec["replaces"], str)
                               or re.fullmatch(r"[0-9a-f]{64}", spec["replaces"]) is None):
        problems.append("replaces must be a 64-character lowercase hexadecimal seal")

    problems.extend(reconciliation_shape(spec))

    if "fields" in spec:
        fields = spec["fields"]
        if not isinstance(fields, dict):
            problems.append("fields must be an object")
        else:
            empty = [name for name, value in fields.items() if blank(value)]
            if empty:
                problems.append(f"fields has blank values: {', '.join(empty)}")

    problems.extend(seeds_shape(spec))

    classifications = spec["classifications"]
    if not isinstance(classifications, dict):
        problems.append("classifications must be an object")
    else:
        if classifications.get("authentication") not in ("none", "authentication"):
            problems.append("classifications.authentication must be none or authentication")
        effects = classifications.get("protected_effects")
        if not isinstance(effects, list) or any(e not in config.protected_effects for e in effects):
            problems.append("classifications.protected_effects must come from vitr.toml")
    return problems


def seeds_shape(spec: dict[str, Any]) -> list[str]:
    """The sealed seed-update attribute: sorted, unique seed files from `[spec] seeds`.

    Vitr determines it on approval from the proposed change. A specification sealed before the
    attribute existed, or in a project that declares no seed files, carries none.
    """
    if "seeds" not in spec:
        return []
    seeds = spec["seeds"]
    if not isinstance(seeds, list) or not all(isinstance(item, str) for item in seeds):
        return ["seeds must be a list of strings"]
    # Like `fields`, verification never reads the current declarations, so a sealed
    # specification stays valid when `[spec] seeds` changes; sealing checks the paths.
    return [] if seeds == sorted(set(seeds)) else ["seeds must be sorted and unique"]


def undeclared_seeds(seeds: list[str], config: Config) -> list[str]:
    """Answered seeds that match no `[spec] seeds` path: Vitr refuses to seal them."""
    return [item for item in seeds if not gitio.matches(item, config.seed_paths)]


def seed_attribute(spec: dict[str, Any]) -> dict[str, Any]:
    """The seed-update attribute as steps log it: whether a seed update is sealed, and which seeds."""
    seeds = spec.get("seeds") if isinstance(spec.get("seeds"), list) else []
    return {"seed_update": bool(seeds), "seeds": list(seeds)}


def seed_findings(spec: dict[str, Any], changed: list[str], config: Config) -> list[dict[str, Any]]:
    """Seed files the committed range changes against the seeds the specification seals.

    A changed seed file the specification does not seal, or a sealed seed the range does not
    change, is a high-risk finding; its repair is a revised specification (`propose --revise`).
    """
    if not config.seed_paths:
        return []
    sealed = set(spec.get("seeds") or [])
    changed_seeds = {path for path in changed if gitio.matches(path, config.seed_paths)}
    findings = []
    for path, summary, required in (
            *((path, f"The range changes seed file {path} that the specification does not seal",
               "The specification seals every seed file the change updates") for path in sorted(changed_seeds - sealed)),
            *((path, f"The specification seals seed file {path} that the range does not change",
               "The specification seals only seed files the change updates") for path in sorted(sealed - changed_seeds))):
        findings.append({"id": None, "kind": "requirement_gap", "risk": "high", "summary": summary,
                         "reproduction": "The specification's `seeds` against the seed files its own commits change",
                         "required_behavior": required + "; revise it with `vitr propose --revise`",
                         "affected_paths": [path],
                         "acceptance_checks": ["`vitr test` and `vitr review` report no seed attribute finding"]})
    return findings


def default_path(config: Config, title: str) -> Path:
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:60] or "change"
    return config.path(config.specs) / f"{slug}.json"


OBLIGATIONS = ("acceptance", "tests", "data_types", "change_class", "scope", "references", "fields", "classifications")


def parent_seals(document):
    """Declared usable edges; malformed declarations still fail full verification."""
    if not isinstance(document, dict):
        return []
    values = [document["replaces"]] if isinstance(document.get("replaces"), str) else []
    if isinstance(document.get("reconciles"), list):
        values += [value for value in document["reconciles"] if isinstance(value, str)]
    return list(dict.fromkeys(values))


def source_lineage(document, config, lookup):
    """Authenticate only the selected directed source ancestry, without executing retirees.

    A retired base is historical metadata here. The selected document's ordinary admission
    retains its existing known-base check in assemble_review.
    """
    found, active = {}, set()

    def visit(value):
        identity = value.get("seal") if isinstance(value, dict) else None
        if identity in active:
            raise ValueError("replacement cycle in source lineage")
        if identity in found:
            if canonical(found[identity]) != canonical(value):
                raise ValueError("conflicting source documents for one seal")
            return
        problems = verify(value, config, check_base=False)
        if problems:
            raise ValueError("invalid source specification: " + "; ".join(problems))
        active.add(identity)
        parents = {}
        for parent in parent_seals(value):
            original = lookup(parent)
            if original is None:
                raise ValueError("missing source predecessor " + parent)
            visit(original)
            parents[parent] = original
        problems = reconciliation_problems(value, parents)
        if problems:
            raise ValueError("invalid source reconciliation: " + "; ".join(problems))
        active.remove(identity)
        found[identity] = value

    visit(document)
    return found


def reconciliation_shape(document):
    present = "reconciles" in document
    if not present:
        return ["reconciliation requires reconciles"] if "reconciliation" in document else []
    extra, primary = document["reconciles"], document.get("replaces")
    if (not isinstance(primary, str) or re.fullmatch(r"[0-9a-f]{64}", primary) is None
            or not isinstance(extra, list) or not extra
            or not all(isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) for value in extra)
            or extra != sorted(set(extra)) or any(value <= primary for value in extra)):
        return ["reconciles must be sorted unique additional seals greater than replaces"]
    correspondence = document.get("reconciliation")
    if not isinstance(correspondence, list) or len(correspondence) != len(extra) + 1:
        return ["reconciliation must cover every predecessor exactly once"]
    problems = []
    for row, identity in zip(correspondence, [primary, *extra]):
        if not isinstance(row, dict) or set(row) != {"seal", "obligations"} or row.get("seal") != identity:
            problems.append("reconciliation sources must match sorted predecessor seals")
            continue
        entries = row.get("obligations")
        if not isinstance(entries, list) or len(entries) != len(OBLIGATIONS):
            problems.append("reconciliation needs all eight ordered obligations")
            continue
        for item, field in zip(entries, OBLIGATIONS):
            if (not isinstance(item, dict) or set(item) != {"field", "disposition", "reason"}
                    or item.get("field") != field or item.get("disposition") not in ("preserved", "changed")
                    or blank(item.get("reason"))):
                problems.append("reconciliation needs ordered obligations, dispositions and nonblank reasons")
    return problems


def reconciliation_problems(document, originals):
    problems = reconciliation_shape(document)
    if problems or "reconciles" not in document:
        return problems
    for row in document["reconciliation"]:
        original = originals.get(row["seal"])
        if original is None:
            problems.append("unknown reconciliation predecessor " + row["seal"])
            continue
        for entry in row["obligations"]:
            field = entry["field"]
            same = canonical(document.get(field, {})) == canonical(original.get(field, {}))
            if same != (entry["disposition"] == "preserved"):
                problems.append("reconciliation " + row["seal"] + " " + field + " disposition does not match content")
    return problems


def replacement_entries(documents: dict[str, Any], read_problems: dict[str, list[str]],
                        changed: list[str], config: Config, history=None, allow_forks=False,
                        *, allow_missing_retired_bases=False) -> list[dict[str, Any]]:
    """Verify complete participating DAGs; only explicit, authenticated joins resolve forks."""
    identities, predecessors = {}, {}
    paths = set(documents) | set(read_problems)
    adjacent = {path: set() for path in paths}
    historical = {}

    def index(path, document):
        if isinstance(document, dict):
            identity = document.get("seal")
            if isinstance(identity, str):
                identities.setdefault(identity, []).append(path)
            predecessors[path] = parent_seals(document)

    for path, document in documents.items():
        index(path, document)

    def connect():
        for members in identities.values():
            for path in members[1:]:
                adjacent[members[0]].add(path)
                adjacent[path].add(members[0])
        for path, parents in list(predecessors.items()):
            for parent in parents:
                for other in identities.get(parent, []):
                    adjacent[path].add(other)
                    adjacent[other].add(path)

    connect()
    visited = set()
    for seed in changed:
        pending = [seed]
        while pending:
            path = pending.pop()
            if path in visited:
                continue
            visited.add(path)
            for parent in predecessors.get(path, []):
                if parent in identities or history is None:
                    continue
                original = historical.get(path, {}).get("path", path)
                found = history(original, parent)
                if found is not None:
                    document, at = found
                    key = original + "\0" + parent
                    documents[key] = document
                    historical[key] = {"path": original, "historical_commit": at}
                    adjacent[key] = set()
                    index(key, document)
                    connect()
            pending.extend(adjacent[path] - visited)

    def label(path):
        evidence = historical.get(path)
        return f"{evidence['path']}@{evidence['historical_commit']}" if evidence else path

    entries, seen = {}, set()
    for seed in changed:
        if seed in seen:
            continue
        component, pending = set(), [seed]
        while pending:
            path = pending.pop()
            if path in component:
                continue
            component.add(path)
            pending.extend(adjacent[path] - component)
        seen.update(component)
        problems, successors = [], {}
        for path in sorted(component):
            document = documents.get(path)
            errors = read_problems.get(path)
            if errors is None:
                try:
                    errors = verify(document, config, check_base=not allow_missing_retired_bases)
                except (TypeError, AttributeError) as error:
                    errors = [f"invalid specification shape: {error}"]
            entry = {"path": historical.get(path, {}).get("path", path),
                     "seal": document.get("seal") if isinstance(document, dict) else None,
                     "problems": list(errors), "test": None}
            entry.update(historical.get(path, {}))
            entries[path] = entry
            problems.extend(f"{label(path)}: {error}" for error in errors)
            identity = entry["seal"]
            if isinstance(identity, str) and len(identities[identity]) > 1:
                problems.append("duplicate specification seal " + identity + ": " + ", ".join(sorted(identities[identity])))
            originals = {}
            for parent in predecessors.get(path, []):
                matches = identities.get(parent, [])
                if not matches and allow_missing_retired_bases and history is not None and path in historical:
                    # A retired document's predecessor that history no longer holds (a code line
                    # squashed one commit per release) ends its recorded chain; current documents
                    # still name only known seals.
                    continue
                if not matches:
                    problems.append(f"{label(path)}: unknown replaces seal {parent}")
                elif len(matches) == 1:
                    successors.setdefault(matches[0], set()).add(path)
                    originals[parent] = documents[matches[0]]
            if isinstance(document, dict):
                problems.extend(f"{label(path)}: {error}" for error in reconciliation_problems(document, originals))
        # Iterative topological elimination covers arbitrary multi-parent histories.
        remaining = {path: 0 for path in component}
        for children in successors.values():
            for child in children:
                remaining[child] += 1
        ready = [path for path, count in remaining.items() if not count]
        finished = 0
        while ready:
            path = ready.pop()
            finished += 1
            for child in successors.get(path, []):
                remaining[child] -= 1
                if remaining[child] == 0:
                    ready.append(child)
        if finished != len(component):
            problems.append("replacement cycle")
        sinks = sorted(path for path in component if not successors.get(path))
        for parent, children in sorted(successors.items()):
            if len(children) > 1 and len(sinks) != 1 and not allow_forks:
                problems.append(f"{label(parent)}: ambiguous replacement fork: " + ", ".join(sorted(children)))
        # A historical base is sealed context, never an execution input. Establish every
        # structural/graph obligation before applying this range-only distinction. Admission
        # callers retain strict verification above; malformed graphs grant no retired roles.
        # A sink whose base is absent (its unpublished base was squashed away) is reported beside the
        # range and stays valid: the base is sealed context, and corrals never stop a range
        # (owner direction, Cody, 2026-12-14).
        if allow_missing_retired_bases and not problems:
            for path in sinks:
                base = documents[path]["base"]
                if not gitio.exists(config.root, base):
                    entries[path].setdefault("notes", []).append(f"base {base} is not in this repository")
        if problems:
            evidence = "invalid replacement component: " + "; ".join(sorted(set(problems)))
            for path in component:
                entries[path]["problems"].append(evidence)
        else:
            for parent, children in successors.items():
                if len(children) == 1:
                    entries[parent]["replaced_by"] = documents[next(iter(children))]["seal"]
                elif not allow_forks:
                    entries[parent]["replaced_by"] = documents[sinks[0]]["seal"]
                    entries[parent]["replacement_successors"] = sorted(documents[child]["seal"] for child in children)
    return sorted(entries.values(), key=lambda entry: (entry["path"], "historical_commit" in entry,
                                                      entry.get("historical_commit", ""), str(entry["seal"])))
