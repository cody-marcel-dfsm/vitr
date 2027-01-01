"""Vitr's steps. The command line and the MCP server both call these and return the same JSON."""

from __future__ import annotations

import copy
import dataclasses
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import concurrent.futures
import contextvars
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from . import __version__, actors, diagnostics, execution_source, corpus, extensions, gitio, indexes, limits, ranking, records, spec as specs
from .answer import validate as validate_answer
from .canonical import canonical, read_json, sha256, utc_now, write_json
from .config import Config, Policy
from .engines import EngineRequest
from .errors import (EXIT_APPROVED, EXIT_ERROR, EXIT_INCOMPLETE, EXIT_POLICY, EXIT_REJECTED,
                     EngineError, EngineTimeout, InvalidAnswer, PolicyError, VitrError)
from .prompt import Prompt, schema

DIFF_LIMIT = 200_000
MODEL_STEPS = ("ask", "propose", "review", "rank")


# Policy -----------------------------------------------------------------

def require(config: Config, context: str, determinism: str) -> Policy:
    policy = config.policy(context)
    if determinism not in policy.allow:
        raise PolicyError(f"The {context} policy does not allow {determinism} steps")
    return policy


def decides(policy: Policy, determinism: str, change_class: str | None) -> bool:
    """Whether a result of this class decides the verdict and the exit code in this policy's context."""
    if determinism not in policy.decides:
        return False
    if determinism == "model" and policy.change_classes and change_class not in policy.change_classes:
        return False
    return True


# Results ----------------------------------------------------------------

def exit_code(result: dict[str, Any]) -> int:
    if result.get("status") == "POLICY":
        return EXIT_POLICY
    if result.get("status") == "ERROR":
        return EXIT_ERROR
    if result.get("status") == "INCOMPLETE":
        return EXIT_INCOMPLETE if result.get("decides", True) else EXIT_APPROVED
    if result.get("mode") == "metadata-only" and result.get("valid") is False:
        return EXIT_REJECTED
    if result.get("verdict") == "REJECTED" and result.get("decides", True):
        return EXIT_REJECTED
    return EXIT_APPROVED


def failure(step: str, determinism: str, error: Exception) -> dict[str, Any]:
    status = "POLICY" if isinstance(error, PolicyError) else "INCOMPLETE" if isinstance(error, EngineTimeout) else "ERROR"
    result = {"step": step, "class": determinism, "status": status, "verdict": None, "message": str(error)}
    current, seen = error, set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, diagnostics.EvidenceError):
            result["diagnostics"] = current.evidence
            break
        current = current.__cause__
    return result


def _engine_name(config: Config, engine: str | None) -> str:
    name = engine or config.engines[0]
    if name not in config.engines:
        raise VitrError(f"Engine {name!r} is not listed in [reviewer] engines")
    return name


def _open_run(store, step, context):
    """A fresh run record for a model step. The caller adds its identity."""
    run_id = records.new_run_id()
    record = {"run": run_id, "step": step, "class": "model", "context": context,
              "time": utc_now()}
    return run_id, record


def _open_failure(store, step, context, error):
    """Record a step that failed before it assembled, and return the failure."""
    run_id, record = _open_run(store, step, context)
    result = failure(step, "model", error)
    result["run"] = run_id
    store.save_run({**record, **result})
    return result


def _awaiting_result(step, run, engine, prompts, answer_step=None):
    """The reviewer's call: the run id, its prompts, and the answer schema."""
    return {"step": step, "class": "model", "status": "AWAITING_REVIEWER",
            "verdict": None, "run": run, "engine": engine, "model": None,
            "prompts": [{"cohort": cohort, "prompt": prompt.text()}
                        for cohort, prompt in prompts],
            "schema": schema(answer_step or step)}


def _save_pending(store, run, pending, prompts):
    """Save a step awaiting its reviewer, with the prompts it was given.

    The pending record holds the run record and the step's inputs, so a
    later completion has everything it needs. The prompts are written next
    to it, one file per cohort, so the reviewer and the reader can see what
    the step was asked. A prompt whose file cannot be written is kept in
    the pending record instead, so the run record always holds the prompt.
    """
    directory = store.run_dir(run)
    unwritten, deliveries = [], []
    from .delivery import INLINE_BYTES, materialize
    for cohort, prompt in prompts:
        # The prompt file is a record of what the reviewer was asked; the
        # prompt itself travels in the assemble result. A directory that
        # cannot be written must not fail the step: on the command line the
        # cohort's reviewer phase reports the failure for that cohort.
        try:
            path = directory / "prompt.md" if cohort is None else directory / "cohorts" / cohort / "prompt.md"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(prompt.text(), encoding="utf-8")
            binding = materialize(prompt, path.parent)
            if binding:
                deliveries.append({"cohort": cohort, "sha256": binding})
        except OSError:
            unwritten.append({"cohort": cohort, "prompt": prompt.text()})
            if len(prompt.text().encode("utf-8")) > INLINE_BYTES:
                deliveries.append({"cohort": cohort, "error": "Large reviewer input delivery could not be recorded"})
    pending["deliveries"] = deliveries
    if unwritten:
        pending["unwritten_prompts"] = unwritten
    write_json(directory / "pending.json", pending)


def _load_pending(store, run, step):
    """The pending record of a run awaiting its reviewer.

    A run with no pending record is not awaiting anything: it never
    assembled, it already completed, or it is not a model step at all.
    """
    path = store.root / "runs" / run / "pending.json"
    if not path.is_file():
        raise VitrError(f"No {step} run {run} awaits its reviewer")
    pending = read_json(path)
    if pending.get("record", {}).get("step") != step:
        raise VitrError(f"Run {run} is not a {step} run")
    return pending


def _drop_pending(store, run):
    """Close a run's pending record. The completed run record stands."""
    path = store.root / "runs" / run / "pending.json"
    path.unlink(missing_ok=True)


def _drop_candidate(store, run):
    """Remove the exported candidate snapshot. The diff is in the prompt."""
    shutil.rmtree(store.root / "runs" / run / "candidate", ignore_errors=True)


def _rooted(config, value):
    """A path used by a step, resolved against the project root."""
    path = Path(value)
    return path if path.is_absolute() else config.root / path


def _delivery_binding(pending, cohort=None):
    for item in pending.get("deliveries", []):
        if item["cohort"] == cohort:
            if "error" in item:
                raise EngineError(item["error"])
            return item["sha256"]
    return None


def _run_engine(config: Config, step: str, engine: str, prompt: str, run_dir: Path,
                cwd: Path | None = None, answer_step: str | None = None, delivery_sha256: str | None = None) -> tuple[dict[str, Any], str]:
    """Run one reviewer process and return its structured answer and model.

    The command line runs a fresh agent-CLI session as the reviewer. The
    server never calls this: over MCP the calling agent is the engine.
    """
    run = extensions.engine(engine)
    answer = run(EngineRequest(
        prompt=prompt, schema=schema(answer_step or step), cwd=cwd or config.root, run_dir=run_dir,
        timeout=config.budget(step), model=config.models.get(engine), effort=config.efforts.get(engine),
        read_dirs=(config.root,) if cwd else (), delivery_sha256=delivery_sha256))
    write_json(run_dir / "answer.json", answer.answer)
    return answer.answer, answer.model


class _Timing:
    """The round trip of one command-line model call, by phase, recorded on its run.

    Phases are consecutive: `assemble` (corpus, prompt and run), `reviewer` (the reviewer
    process only; a split review's cohorts run in parallel and each cohort also records its own
    `reviewer_seconds`), for propose `evaluate` (each evaluation of an answer) and
    `draft_correction` (the correction's reviewer process), and `complete` (sealing and records,
    or a review's whole completion). `round_trip_seconds` is the whole call.
    """

    def __init__(self):
        self.started = self.last = time.monotonic()
        self.phases: list[dict[str, Any]] = []

    def phase(self, name: str) -> None:
        now = time.monotonic()
        self.phases.append({"phase": name, "seconds": round(now - self.last, 3)})
        self.last = now

    def record(self, store, result: dict[str, Any]) -> dict[str, Any]:
        timing = {"source": "command", "round_trip_seconds": round(time.monotonic() - self.started, 3),
                  "phases": self.phases}
        run = result.get("run")
        path = store.run_dir(run) / "run.json" if isinstance(run, str) else None
        if path is not None and path.is_file():
            saved = read_json(path)
            store.save_run({**saved, "timing": {**saved.get("timing", {}), **timing}})
        return {**result, "timing": timing}


def record_caller_timing(config: Config, result: dict[str, Any], completing: bool,
                         started: float, ended: float) -> dict[str, Any]:
    """Time an MCP model call, where the calling agent is the reviewer.

    Assembling records its `assemble` phase and when it ended. Completing adds `reviewer`, the
    wall-clock time from that assembly to this completion (the calling agent's own review), and
    `complete`; `round_trip_seconds` is their sum, so MCP and command-line calls compare alike.
    """
    run = result.get("run")
    store = records.Store(config)
    path = store.run_dir(run) / "run.json" if isinstance(run, str) else None
    if path is None or not path.is_file():
        return result
    saved = read_json(path)
    if not completing:
        timing = {"source": "caller", "assembled_at": round(ended, 3),
                  "phases": [{"phase": "assemble", "seconds": round(ended - started, 3)}]}
        # Completion writes the run from its pending record, so that record carries the timing too.
        pending_path = store.run_dir(run) / "pending.json"
        if pending_path.is_file():
            pending = read_json(pending_path)
            pending["record"] = {**pending.get("record", {}), "timing": timing}
            write_json(pending_path, pending)
    else:
        earlier = saved.get("timing") if isinstance(saved.get("timing"), dict) else {}
        phases = list(earlier.get("phases", []))
        if isinstance(earlier.get("assembled_at"), (int, float)):
            phases.append({"phase": "reviewer", "seconds": round(max(0.0, started - earlier["assembled_at"]), 3)})
        phases.append({"phase": "complete", "seconds": round(ended - started, 3)})
        timing = {**earlier, "source": "caller", "phases": phases,
                  "round_trip_seconds": round(sum(item["seconds"] for item in phases), 3)}
    store.save_run({**saved, "timing": timing})
    return {**result, "timing": timing}


# A finding of one of these kinds is high risk by definition, whatever risk the reviewer gave it.
HIGH_KINDS = ("design_conflict", "requirement_gap")


def _settled(finding: dict[str, Any]) -> dict[str, Any]:
    """The finding as stored: a `design_conflict` or `requirement_gap` is always `high`."""
    if finding.get("kind") in HIGH_KINDS:
        return {**finding, "risk": "high"}
    return finding


def _project_checks(config: Config, step: str, data: dict[str, Any]) -> list[dict[str, Any]]:
    found = []
    for check in extensions.checks():
        for problem in check(config, step, data) or []:
            found.append({"id": None, "kind": "defect", "risk": "high", "summary": str(problem), "reproduction": "Project check",
                          "required_behavior": "The project check passes", "affected_paths": [],
                          "acceptance_checks": [f"`vitr {step}` reports no project-check finding"]})
    return found


def _field_gaps(problems: list[str]) -> list[dict[str, Any]]:
    """One `requirement_gap` per declared specification field the answer leaves without one value."""
    return [{"id": None, "kind": "requirement_gap", "risk": "high", "summary": problem,
             "reproduction": "The propose answer's `fields` against `[spec.required_fields]` in vitr.toml",
             "required_behavior": "The proposal states one value for this required specification field",
             "affected_paths": [], "acceptance_checks": ["`vitr propose` raises no requirement_gap for this field"]}
            for problem in problems]


def _target_gaps(config: Config, answer: dict[str, Any]) -> list[dict[str, Any]]:
    """Ask the configured runner for its own optional pre-seal target contract."""
    if not config.runner or not answer["tests"]:
        return []
    try:
        runner = extensions.runner(config.runner)
        validator = getattr(runner, "validate_target", None)
    except Exception as error:
        raise VitrError(f"Runner {config.runner!r} target validation setup failed: {error}") from error
    if validator is None:
        return []
    if not callable(validator):
        raise VitrError(f"Runner {config.runner!r} validate_target is not callable")
    found = []
    for test in answer["tests"]:
        try:
            problems = validator(config, test["target"], answer["scope"])
            if not isinstance(problems, list) or not all(isinstance(item, str) for item in problems):
                raise ValueError("validate_target must return a list of strings")
        except Exception as error:
            raise VitrError(f"Runner {config.runner!r} target validation failed for test {test['id']}: {error}") from error
        for problem in problems:
            found.append({"id": None, "kind": "requirement_gap", "risk": "high",
                          "summary": f"Test {test['id']} target {test['target']!r}: {problem}",
                          "reproduction": f"Configured runner {config.runner!r} validate_target",
                          "required_behavior": "Name one runnable target accepted by the configured runner",
                          "affected_paths": [],
                          "acceptance_checks": [f"Runner {config.runner!r} accepts test {test['id']} target"]})
    return found



def _decided(answer):
    """Corrals, not blockers (owner direction, Cody, 2026-12-14): a reviewer answer always decides.

    An answer the reviewer marked INCOMPLETE still carries its whole assessment; Vitr decides it
    like a complete one and keeps what the reviewer did not read as the run's `coverage_gap`,
    reported beside the verdict. Returns (answer, coverage_gap or None)."""
    if isinstance(answer, dict) and answer.get("status") == "INCOMPLETE":
        return {**answer, "status": "COMPLETE"}, answer.get("missing") or "The reviewer did not state what it left unread"
    return answer, None

def _cli_failure(store, step: str, run_id: str, engine: str, error: VitrError) -> dict[str, Any]:
    """Record a command-line reviewer failure on its run.

    An engine that failed closes the run. An answer that did not match its
    schema leaves the run, and a review's candidate, open: a corrected answer
    can still complete it over MCP with the same run id.
    """
    result = failure(step, "model", error)
    result["run"] = run_id
    saved = read_json(store.run_dir(run_id) / "run.json")
    saved["engine"] = engine
    if isinstance(error, InvalidAnswer):
        result["message"] += f"; run {run_id} stays open for a corrected answer"
        store.save_run({**saved, **result, "status": "AWAITING_REVIEWER"})
        return result
    store.save_run({**saved, **result})
    _drop_pending(store, run_id)
    _drop_candidate(store, run_id)
    return result


# ask --------------------------------------------------------------------

def assemble_ask(config: Config, question: str, context: str = "implementation",
                 engine: str = "caller") -> dict[str, Any]:
    """Assemble an ask: build the reviewer prompt and open the run.

    Returns the reviewer's call: the run id, the prompt, and the answer
    schema. The run awaits its reviewer until `complete_ask` runs with the
    answer. A policy or configuration failure is returned as a failure
    result, with the run recorded.
    """
    store = records.Store(config)
    run_id, record = _open_run(store, "ask", context)
    record["request_sha256"] = sha256("vitr-ask/1\0", question)
    record["engine"] = engine
    try:
        require(config, context, "model")
        prompt = Prompt(config, "ask")
        prompt.corpus(config, corpus.gather(config, question))
        prompt.data("question", question)
        _save_pending(store, run_id, {"record": record, "inputs": {"question": question}},
                      [(None, prompt)])
    except VitrError as error:
        result = failure("ask", "model", error)
        result["run"] = run_id
        store.save_run({**record, **result})
        return result
    store.save_run({**record, "status": "AWAITING_REVIEWER", "verdict": None})
    return _awaiting_result("ask", run_id, engine, [(None, prompt)])


def complete_ask(config: Config, run: str, answer: dict[str, Any],
                 model: str | None = None) -> dict[str, Any]:
    """Complete an assembled ask with the reviewer's structured answer."""
    store = records.Store(config)
    pending = _load_pending(store, run, "ask")
    record = pending["record"]
    problems = validate_answer("ask", answer)
    if problems:
        raise InvalidAnswer("The answer is not a valid ask answer: " + "; ".join(problems))
    write_json(store.run_dir(run) / "answer.json", answer)
    result = {"step": "ask", "class": "model", "status": answer["status"], "verdict": None,
              "answer": answer["answer"], "references": answer["references"],
              "missing": answer.get("missing"), "engine": record.get("engine", "caller"),
              "model": model, "run": run}
    store.save_run({**record, **result})
    _drop_pending(store, run)
    return result


def ask(config: Config, question: str, engine: str | None = None, context: str = "implementation") -> dict[str, Any]:
    """Ask from the command line: assemble, then a fresh agent-CLI session answers."""
    store = records.Store(config)
    try:
        require(config, context, "model")
        name = _engine_name(config, engine)
    except VitrError as error:
        return _open_failure(store, "ask", context, error)
    timing = _Timing()
    assembled = assemble_ask(config, question, context, engine=name)
    timing.phase("assemble")
    if assembled["status"] != "AWAITING_REVIEWER":
        return timing.record(store, assembled)
    run_id = assembled["run"]
    try:
        answer, model = _run_engine(config, "ask", name, assembled["prompts"][0]["prompt"],
                                    store.run_dir(run_id), delivery_sha256=_delivery_binding(_load_pending(store, run_id, "ask")))
        timing.phase("reviewer")
        result = complete_ask(config, run_id, answer, model=model)
        timing.phase("complete")
    except VitrError as error:
        result = _cli_failure(store, "ask", run_id, name, error)
    return timing.record(store, result)


# rank -------------------------------------------------------------------

def _rank_identity(alternatives: list[dict[str, str]], ranker: str, criteria) -> str:
    """The rank request's identity: the ranking engine, the criteria and the alternatives' texts in order."""
    return sha256("vitr-rank/1\0", canonical({"ranker": ranker, "criteria": list(criteria),
                                              "alternatives": [item["text"] for item in alternatives]}))


def _rank_result(record: dict[str, Any], run_id: str, ranked: list[dict[str, Any]], alternatives,
                 **extra: Any) -> dict[str, Any]:
    result = {"step": "rank", "class": "model", "status": "COMPLETE", "verdict": None,
              "ranker": record["ranker"], "engine": record["engine"], "model": extra.pop("model", None),
              "ranking": ranking.ranked(ranked, alternatives), "request_sha256": record["request_sha256"],
              "run": run_id, **extra}
    if "repeat" in record:
        result["repeat"] = record["repeat"]
    return result


def assemble_rank(config: Config, proposals: list[tuple[str, str]], context: str = "implementation",
                  engine: str = "caller", ranker: str | None = None) -> dict[str, Any]:
    """Assemble a ranking of alternative proposals for one problem.

    `proposals` are (source, text) pairs, in the order given. The ranking engine is `ranker`, or
    `[ranking] engine` (reviewer by default). With the reviewer engine this returns the reviewer's
    call, and `complete_rank` completes it. With jev the operator's Jev command ranks the
    alternatives now and the result is complete. Either way the step is policy-checked as a model
    step before any engine runs, and a request matching earlier rank runs is recorded as a repeat
    and ranked fresh.
    """
    store = records.Store(config)
    run_id, record = _open_run(store, "rank", context)
    record["engine"] = engine
    try:
        require(config, context, "model")
        name = ranking.engine_name(config, ranker)
        alternatives = ranking.items(proposals)
        request_sha = _rank_identity(alternatives, name, config.ranking.criteria)
        record.update(ranker=name, request_sha256=request_sha,
                      alternatives=[{"id": item["id"], "source": item["source"],
                                     "text_sha256": sha256(item["text"])} for item in alternatives])
        same = [r for r in store.runs("rank") if r.get("request_sha256") == request_sha and r.get("run") != run_id]
        if same:
            record["repeat"] = store.record_repeat(run_id, same, records.initial_cause(same))
        if name == "jev":
            record["engine"] = "jev"
            ranked = ranking.run_jev(config, ranking.jev_request(config, alternatives))
            result = _rank_result(record, run_id, ranked, alternatives, model="jev")
            store.save_run({**record, **result})
            return result
        prompt = Prompt(config, "rank")
        prompt.corpus(config, corpus.gather(config, "\n\n".join(item["text"] for item in alternatives)))
        prompt.data("ranking criteria", list(config.ranking.criteria))
        for item in alternatives:
            prompt.data(f"alternative {item['id']} ({item['source']})", item["text"])
        _save_pending(store, run_id, {"record": record, "inputs": {"alternatives": alternatives}},
                      [(None, prompt)])
    except VitrError as error:
        result = failure("rank", "model", error)
        result["run"] = run_id
        store.save_run({**record, **result})
        return result
    store.save_run({**record, "status": "AWAITING_REVIEWER", "verdict": None})
    return _awaiting_result("rank", run_id, engine, [(None, prompt)])


def complete_rank(config: Config, run: str, answer: dict[str, Any], model: str | None = None) -> dict[str, Any]:
    """Complete a reviewer ranking with the reviewer's structured answer.

    An answer that does not match the schema, or does not rank every alternative exactly once,
    leaves the run open for a corrected answer.
    """
    store = records.Store(config)
    pending = _load_pending(store, run, "rank")
    record, alternatives = pending["record"], pending["inputs"]["alternatives"]
    problems = validate_answer("rank", answer)
    if problems:
        raise InvalidAnswer("The answer is not a valid rank answer: " + "; ".join(problems))
    try:
        ranked = ranking.reviewer_ranking(answer, [item["id"] for item in alternatives])
    except ranking.RankingError as error:
        raise InvalidAnswer(str(error)) from None
    write_json(store.run_dir(run) / "answer.json", answer)
    answer, coverage_gap = _decided(answer)
    result = _rank_result(record, run, ranked, alternatives, model=model, references=answer["references"],
                          coverage_gap=coverage_gap)
    store.save_run({**record, **result})
    _drop_pending(store, run)
    return result


def rank(config: Config, proposals: list[tuple[str, str]], engine: str | None = None,
         context: str = "implementation", ranker: str | None = None) -> dict[str, Any]:
    """Rank from the command line: Jev through the operator's command, or a fresh reviewer session."""
    store = records.Store(config)
    try:
        require(config, context, "model")
        name = ranking.engine_name(config, ranker)
        reviewer = _engine_name(config, engine) if name == "reviewer" else "jev"
    except VitrError as error:
        return _open_failure(store, "rank", context, error)
    timing = _Timing()
    assembled = assemble_rank(config, proposals, context, engine=reviewer, ranker=name)
    if name == "jev" or assembled["status"] != "AWAITING_REVIEWER":
        timing.phase("jev" if name == "jev" else "assemble")
        return timing.record(store, assembled)
    timing.phase("assemble")
    run_id = assembled["run"]
    try:
        answer, model = _run_engine(config, "rank", reviewer, assembled["prompts"][0]["prompt"],
                                    store.run_dir(run_id), delivery_sha256=_delivery_binding(_load_pending(store, run_id, "rank")))
        timing.phase("reviewer")
        result = complete_rank(config, run_id, answer, model=model)
        timing.phase("complete")
    except VitrError as error:
        result = _cli_failure(store, "rank", run_id, reviewer, error)
    return timing.record(store, result)


def propose_alternatives(config: Config, proposals: list[tuple[str, str]], engine: str | None = None,
                         context: str = "implementation", ranker: str | None = None, **options: Any) -> dict[str, Any]:
    """`vitr propose <proposal> --alternative <proposal>...`: rank them, then propose the top-ranked one.

    The proposal step runs exactly as `propose` does on the top-ranked text, with `options`; its
    result gains `ranking` and `ranking_run`. A ranking that does not complete is returned as is,
    and nothing is proposed.
    """
    ranked = rank(config, proposals, engine, context, ranker)
    if ranked.get("status") != "COMPLETE":
        return ranked
    texts = {f"P{number}": text for number, (_, text) in enumerate(proposals, 1)}
    top = ranked["ranking"][0]
    result = propose(config, texts[top["id"]], engine, context=context, **options)
    return {**result, "proposal_source": top["source"], "ranking": ranked["ranking"], "ranking_run": ranked["run"],
            "ranker": ranked["ranker"]}


# propose ----------------------------------------------------------------

def _number(series: dict[str, Any]) -> str:
    finding_id = f"F{series['next_finding']:03d}"
    series["next_finding"] += 1
    return finding_id


def _base_only_binding(config: Config, revise: Path, proposal_commit: str, base: str):
    """Authenticate a committed original and capture the exact fixed content candidate."""
    path = _rooted(config, revise)
    try:
        relative = path.resolve().relative_to(config.root.resolve()).as_posix()
    except ValueError:
        raise VitrError("A base-only original must be inside the project") from None
    try:
        original = read_json(path)
        raw = gitio.show(config.root, proposal_commit, relative)
        committed = json.loads(raw)
        problems = specs.verify(committed, config)
        if problems:
            raise VitrError("Invalid base-only original: " + "; ".join(problems))
        if canonical(committed) != canonical(original):
            raise VitrError("The base-only original differs from the captured committed specification")
    except (OSError, ValueError, TypeError, AttributeError) as error:
        raise VitrError(f"Cannot read or verify base-only original: {error}") from error
    return committed, _fixed_base_only_candidate(committed, base), {"path": relative,
                                                                  "git_bytes_sha256": sha256(raw)}


def _fixed_base_only_candidate(original, base):
    candidate = copy.deepcopy({key: value for key, value in original.items()
                               if key not in ("seal", "stamp", "findings", "reconciles", "reconciliation")})
    candidate.update(base=base, replaces=original["seal"])
    return candidate


def _base_only_facts(original, candidate, identity, proposal_commit, base):
    return {
        "original": {**identity, "commit": proposal_commit, "seal": original["seal"],
                     "canonical_sha256": sha256(canonical(original))},
        "selected_base": {"commit": base, "ancestor_of": proposal_commit, "publication": "caller-owned"},
        "candidate_sha256": sha256(canonical(candidate)),
        "obligations": [{"field": field, "original_sha256": sha256(canonical(original.get(field, {}))),
                         "candidate_sha256": sha256(canonical(candidate.get(field, {}))),
                         "equal": canonical(original.get(field, {})) == canonical(candidate.get(field, {}))}
                        for field in specs.OBLIGATIONS],
        "retained_tests": {"count": len(original["tests"]),
                           "declarations": [{key: test[key] for key in ("id", "layer", "target")}
                                            for test in original["tests"]]},
        "effect": {"sealed_successor_only": True, "tests_executed": False, "source_receipt_created": False}}


def _check_base_only_facts(inputs, record):
    """Check the captured closed facts before applying any schema-valid reviewer answer."""
    keys = ("base_only_binding", "base_only_binding_sha256")
    if not any(key in inputs for key in keys) and keys[1] not in record:
        return  # Runs captured before factual bindings retain their existing semantics.
    try:
        facts = inputs[keys[0]]
        digest = sha256(canonical(facts))
        if inputs.get("base_only") is not True or record.get("base_only") is not True:
            raise ValueError("mode")
        if digest != inputs[keys[1]] or digest != record[keys[1]]:
            raise ValueError("digest")
        original, base, commit = inputs["replaced"], inputs["base"], inputs["proposal_commit"]
        if base != record["base"] or commit != record["proposal_commit"]:
            raise ValueError("captured commits")
        identity = {key: facts["original"][key] for key in ("path", "git_bytes_sha256")}
        path = identity["path"]
        if (not isinstance(path, str) or not path or Path(path).is_absolute()
                or Path(path).as_posix() != path or any(part in ("", ".", "..") for part in path.split("/"))):
            raise ValueError("path")
        for value, size in ((base, 40), (commit, 40), (identity["git_bytes_sha256"], 64),
                            (original["seal"], 64)):
            if not isinstance(value, str) or len(value) != size or any(c not in "0123456789abcdef" for c in value):
                raise ValueError("identity")
        if specs.seal(original) != original["seal"]:
            raise ValueError("original seal")
        candidate = _fixed_base_only_candidate(original, base)
        expected = _base_only_facts(original, candidate, identity, commit, base)
        if (canonical(inputs["bound_candidate"]) != canonical(candidate)
                or canonical(facts) != canonical(expected)
                or not all(item["equal"] for item in expected["obligations"])):
            raise ValueError("facts")
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        raise VitrError("Base-only factual binding integrity check failed") from None


def _bound_propose_answer(answer, candidate):
    """Current reviewer decisions plus defensive copies of the fixed content payload."""
    effective = copy.deepcopy(answer)
    for key in ("title", "change_class", "scope", "acceptance", "tests", "data_types", "classifications", "references"):
        effective[key] = copy.deepcopy(candidate[key])
    effective["fields"] = [{"name": name, "value": value} for name, value in candidate.get("fields", {}).items()]
    effective["seeds"] = copy.deepcopy(candidate.get("seeds", []))
    return effective


def _reconciliation_binding(config, sources, proposal_commit, base, out):
    if not isinstance(sources, list) or len(sources) < 2 or any(not isinstance(path, (str, Path)) for path in sources):
        raise VitrError("Reconciliation requires at least two specification paths")
    originals, source_paths = [], []
    directory = config.path(config.specs).resolve()
    for source in sources:
        path = _rooted(config, source).resolve()
        try:
            path.relative_to(directory)
            relative = path.relative_to(config.root.resolve()).as_posix()
        except ValueError:
            raise VitrError("Reconciliation sources must be inside the configured specs directory") from None
        if not relative.endswith(".json"):
            raise VitrError("Reconciliation sources must be JSON specification paths")
        original, _, _identity = _base_only_binding(config, path, proposal_commit, base)
        originals.append(original)
        source_paths.append(relative)
    seals = [document["seal"] for document in originals]
    if len(set(source_paths)) != len(source_paths) or len(set(seals)) != len(seals):
        raise VitrError("Reconciliation sources must have unique paths and seals")
    documents, unreadable = {}, {}
    prefix = directory.relative_to(config.root.resolve()).as_posix().rstrip("/") + "/"
    if prefix == "./":
        prefix = ""
    for path in sorted(gitio.tree(config.root, proposal_commit)):
        if path.startswith(prefix) and path.endswith(".json"):
            try:
                documents[path] = json.loads(gitio.show(config.root, proposal_commit, path))
            except ValueError as error:
                unreadable[path] = [str(error)]
    entries = specs.replacement_entries(documents, unreadable, source_paths, config,
        gitio.HistoricalPredecessors(config.root, proposal_commit), allow_forks=True)
    problems = [problem for entry in entries for problem in entry["problems"]]
    if problems:
        raise VitrError("Invalid reconciliation ancestry: " + "; ".join(dict.fromkeys(problems)))
    closure = {entry["seal"]: next(document for document in documents.values()
        if isinstance(document, dict) and document.get("seal") == entry["seal"]) for entry in entries}
    adjacent = {identity: set() for identity in closure}
    parents = set()
    for identity, document in closure.items():
        for parent in specs.parent_seals(document):
            adjacent[identity].add(parent)
            adjacent[parent].add(identity)
            parents.add(parent)
    reached, pending = set(), [seals[0]]
    while pending:
        identity = pending.pop()
        if identity not in reached:
            reached.add(identity)
            pending.extend(adjacent[identity] - reached)
    if reached != set(closure) or set(seals) != set(closure) - parents:
        raise VitrError("Reconciliation inputs must be all active tips of exactly one component")
    protected_paths = [entry["path"] for entry in entries]
    if out is not None and _rooted(config, out).resolve() in {config.path(path).resolve() for path in protected_paths}:
        raise VitrError("Reconciliation output must preserve original specification paths")
    return sorted(originals, key=lambda document: document["seal"]), closure, protected_paths


def _reconciliation_values(answer, config, originals):
    allowed = set(config.required_fields)
    for original in originals:
        allowed.update(original.get("fields", {}))
    values, problems = specs.field_values(answer["fields"], config)
    for name in allowed - set(config.required_fields):
        found = [entry["value"] for entry in answer["fields"] if entry["name"] == name]
        if len(found) > 1 or any(specs.blank(value) for value in found):
            problems.append("Invalid reconciliation extension field " + name)
        elif found:
            values[name] = found[0]
    unknown = sorted({entry["name"] for entry in answer["fields"]} - allowed)
    problems.extend("Unknown reconciliation extension field " + name for name in unknown)
    return values, problems


def assemble_propose(config: Config, proposal: str, revise: Path | None = None,
                     out: Path | None = None, context: str = "implementation",
                     engine: str = "caller", base: str | None = None, base_only: bool = False,
                     reconcile: list[Path] | None = None) -> dict[str, Any]:
    """Assemble a propose: build the reviewer prompt and open the run.

    Returns the reviewer's call; see `_assemble_propose`.
    """
    return _assemble_propose(config, proposal, revise, out, context, engine, base, base_only, reconcile)[0]


def _assemble_propose(config: Config, proposal: str, revise: Path | None = None,
                      out: Path | None = None, context: str = "implementation",
                      engine: str = "caller", base: str | None = None, base_only: bool = False,
                      reconcile: list[Path] | None = None) -> tuple[dict[str, Any], Prompt | None]:
    """Assemble a propose: build the reviewer prompt and open the run.

    Returns the reviewer's call: the run id, the prompt, and the answer
    schema. The run awaits its reviewer until `complete_propose` runs with
    the answer. A policy or configuration failure is returned as a failure
    result, with the run recorded.
    """
    store = records.Store(config)
    run_id, record = _open_run(store, "propose", context)
    record["request_sha256"] = sha256("vitr-propose/1\0", proposal)
    record["engine"] = engine
    try:
        require(config, context, "model")
        if not proposal.strip():
            raise VitrError("The proposal is empty")
        if not isinstance(base_only, bool):
            raise VitrError("base_only must be a boolean")
        if base_only and (revise is None or base is None):
            raise VitrError("Base-only revision requires explicit --revise and --base")
        if reconcile is not None and (revise is not None or base_only):
            raise VitrError("Reconciliation is exclusive with revise and base_only")
        record["base_only"] = base_only
        if base is not None and (not isinstance(base, str) or not base.strip()):
            raise VitrError("The proposal base must be a nonblank commit revision")
        requested_base = base
        proposal_commit = gitio.resolve(config.root, "HEAD")
        record.update(proposal_commit=proposal_commit, requested_base=requested_base)
        base = (proposal_commit if requested_base in (None, "HEAD")
                else gitio.resolve(config.root, requested_base))
        record["base"] = base
        if base != proposal_commit and base not in gitio.ancestor_commits(config.root, proposal_commit):
            raise VitrError(f"Proposal base {base} is not an ancestor of captured proposal commit {proposal_commit}")
        bound_candidate = None
        binding = None
        if base_only:
            replaced, bound_candidate, identity = _base_only_binding(config, revise, proposal_commit, base)
            binding = _base_only_facts(replaced, bound_candidate, identity, proposal_commit, base)
            record["base_only_binding_sha256"] = sha256(canonical(binding))
            write_json(store.run_dir(run_id) / "base-only-candidate.json", bound_candidate)
            record["preserved_from"] = replaced["seal"]
        else:
            replaced = read_json(_rooted(config, revise)) if revise else None
        originals, closure, protected_paths = [], {}, []
        if reconcile is not None:
            originals, closure, protected_paths = _reconciliation_binding(config, reconcile, proposal_commit, base, out)
        knowledge = corpus.gather(config, proposal)
        prompt = Prompt(config, "propose", base_only_digest=record.get("base_only_binding_sha256"))
        prompt.corpus(config, knowledge)
        prompt.data("project rules", {
            "change_classes": {n: {"tests": c.tests, "layers": list(c.layers)} for n, c in config.change_classes.items()},
            "test_layers": config.layers, "test_runner": config.runner,
            "protected_effects": list(config.protected_effects),
            "required_spec_fields": dict(config.required_fields), "seed_paths": list(config.seed_paths),
            "base": base, "proposal_commit": proposal_commit})
        if replaced:
            prompt.data("specification being revised", replaced)
        if base_only:
            prompt.data("native base-only binding facts", binding)
            prompt.data("native revision mode", {"revision_mode": "base-only", "preserved_from": replaced["seal"]})
            prompt.data("fixed base-only candidate", bound_candidate)
        if originals:
            prompt.data("native reconciliation sources", originals)
            prompt.data("authenticated reconciliation ancestry", closure)
            prompt.data("native reconciliation obligations", list(specs.OBLIGATIONS))
        prompt.data("proposal", proposal)
        _save_pending(store, run_id, {"record": record, "inputs": {
            "proposal": proposal,
            "revise": str(_rooted(config, revise)) if revise else None,
            "out": str(_rooted(config, out)) if out else None,
            "base": base, "proposal_commit": proposal_commit, "requested_base": requested_base, "replaced": replaced,
            "base_only": base_only, "bound_candidate": bound_candidate,
            **({"base_only_binding": binding, "base_only_binding_sha256": record["base_only_binding_sha256"]}
               if binding is not None else {}),
            "reconciliation_sources": originals, "reconciliation_paths": protected_paths,
            "private_texts": knowledge.private_texts()}}, [(None, prompt)])
    except VitrError as error:
        result = failure("propose", "model", error)
        result["run"] = run_id
        store.save_run({**record, **result})
        return result, None
    store.save_run({**record, "status": "AWAITING_REVIEWER", "verdict": None})
    return _awaiting_result("propose", run_id, engine, [(None, prompt)],
                            "propose-reconcile" if originals else None), prompt


class _ProposeError(Exception):
    """An evaluation outcome that closes the run with status ERROR and this message."""


def _evaluate_propose(config: Config, inputs: dict[str, Any], answer: dict[str, Any],
                      originals: list[dict[str, Any]], stamp: dict[str, Any]) -> dict[str, Any]:
    """Assess one complete propose answer without writing anything.

    Returns its findings, its verdict, the sealed document when no draft refusal blocks, the
    document's own verification problems, and `draft`: every refusal Vitr's deterministic checks
    raised against the reviewer's drafted specification (required fields, reconciliation
    correspondence, runner test targets, specification verification and private text), as
    distinct from findings about the proposal.
    """
    counter = {"next_finding": 1}
    values, field_problems = (_reconciliation_values(answer, config, originals) if originals else
                              specs.field_values(answer["fields"], config))
    correspondence_gaps = []
    if originals:
        comparison = copy.deepcopy(answer)
        comparison["fields"] = values
        comparison.update(replaces=originals[0]["seal"], reconciles=[item["seal"] for item in originals[1:]])
        correspondence_gaps = specs.reconciliation_problems(comparison, {item["seal"]: item for item in originals})
    try:
        target_gaps = _target_gaps(config, copy.deepcopy(answer) if inputs.get("base_only") or originals else answer)
    except VitrError as error:
        raise _ProposeError(str(error)) from error
    try:
        project_findings = _project_checks(config, "propose",
                                           copy.deepcopy(answer) if inputs.get("base_only") or originals else answer)
    except Exception as error:
        if not inputs.get("base_only") and not originals:
            raise
        raise _ProposeError(f"Base-only project check failed: {error}") from error
    seed_gaps = [] if inputs.get("base_only") or not config.seed_paths else [
        {"id": None, "kind": "requirement_gap", "risk": "high",
         "summary": f"The seed-update attribute names {item}, which matches no [spec] seeds path",
         "reproduction": "The propose answer's `seeds` against `[spec] seeds` in vitr.toml",
         "required_behavior": "The attribute names only the project's seed files the change updates",
         "affected_paths": [item], "acceptance_checks": ["`vitr propose` seals the seed-update attribute"]}
        for item in specs.undeclared_seeds(sorted(set(answer.get("seeds") or [])), config)]
    draft_findings = [*_field_gaps([*field_problems, *correspondence_gaps]), *target_gaps, *seed_gaps]
    findings = [{**_settled(f), "id": _number(counter), "origin": "initial", "state": "open"}
                for f in [*answer["findings"], *draft_findings, *project_findings]]
    for finding in findings[len(answer["findings"]):len(answer["findings"]) + len(draft_findings)]:
        finding["source"] = "draft"
    # Findings are corrals (owner direction, Cody, 2026-12-14): the sealed specification carries
    # every reviewer and project finding as a requirement. Only Vitr's own refusals of the drafted
    # specification, which leave it invalid, keep it from sealing.
    blocked = any(f["risk"] == "high" and f.get("source") == "draft" for f in findings)
    # The drafted specification is built and verified even when findings block, so every draft
    # refusal is known before the run's one correction.
    classifications = {k: answer["classifications"][k] for k in ("protected_effects", "authentication")}
    document = {"kind": specs.KIND, "title": answer["title"], "change_class": answer["change_class"],
                "base": inputs["base"], "scope": answer["scope"], "acceptance": answer["acceptance"],
                "tests": answer["tests"], "data_types": answer["data_types"], "findings": findings,
                "classifications": classifications, "references": answer["references"],
                "verdict": "APPROVED", "stamp": stamp}
    if inputs.get("base_only"):
        document = copy.deepcopy(inputs["bound_candidate"])
        document.update(findings=findings, verdict="APPROVED", stamp=stamp)
    else:
        if config.required_fields or (originals and values):
            document["fields"] = values
        if config.seed_paths:
            # Vitr determines the seed-update attribute on approval, as it classifies change_class.
            document["seeds"] = sorted(set(answer.get("seeds") or []))
        if inputs["replaced"]:
            document["replaces"] = inputs["replaced"].get("seal")
    if originals:
        document.update(replaces=originals[0]["seal"], reconciles=[item["seal"] for item in originals[1:]],
                        reconciliation=copy.deepcopy(answer["reconciliation"]))
    document = specs.sealed(document)
    # A blocked answer's draft is checked without its blocking findings, which only the
    # proposal's revision resolves; every other verification problem is the draft's own.
    checked = document if not blocked else specs.sealed(
        {**{k: v for k, v in document.items() if k != "seal"},
         "findings": [f for f in findings if f.get("source") != "draft"]})
    # Scan against the corpus the reviewer was given at assembly, so a
    # corpus edit before completion cannot let its private text through.
    problems = specs.verify(checked, config)
    problems += specs.privacy_problems(checked, inputs["private_texts"])
    return {"findings": findings, "blocked": blocked, "document": None if blocked else document,
            "problems": problems, "draft": [*(f["summary"] for f in draft_findings), *problems]}


def complete_propose(config: Config, run: str, answer: dict[str, Any],
                     model: str | None = None, correct=None, phase=None) -> dict[str, Any]:
    """Complete an assembled propose with the reviewer's structured answer.

    On a complete answer the specification is sealed and written, exactly
    as the command line does today. A malformed answer raises and the run
    stays open, so the reviewer can answer again.

    `correct(answer, draft_problems)` is the command line's in-run draft correction: when Vitr's
    deterministic checks refuse the reviewer's drafted specification, the same run asks its
    reviewer once more with those refusals and assesses the corrected answer instead. The run
    records both the refusals and the outcome under `draft_correction`, so a drafting error is
    never counted as a proposal round. Over MCP there is no `correct`; the run records the
    uncorrected refusals the same way. A correction that fails keeps the refusals on the run
    record with `corrected: false` and its `error`.

    `phase(name)` marks the end of each timed phase: `evaluate` after each evaluation.
    """
    mark = phase or (lambda name: None)
    store = records.Store(config)
    pending = _load_pending(store, run, "propose")
    record = pending["record"]
    inputs = pending["inputs"]
    originals = inputs.get("reconciliation_sources", [])
    answer_step = "propose-reconcile" if originals else "propose"
    problems = validate_answer(answer_step, answer)
    if problems:
        raise InvalidAnswer("The answer is not a valid propose answer: " + "; ".join(problems))
    write_json(store.run_dir(run) / "answer.json", answer)
    try:
        _check_base_only_facts(inputs, record)
    except VitrError as error:
        return _cli_failure(store, "propose", run, record.get("engine", "caller"), error)
    if inputs.get("base_only"):
        answer = _bound_propose_answer(answer, inputs["bound_candidate"])
    policy = config.policy(record["context"])
    name = record.get("engine", "caller")

    def stamped(model_name):
        return {"vitr": __version__, "engine": name, "model": model_name, "time": utc_now()}

    stamp = stamped(model)
    answer, coverage_gap = _decided(answer)
    result = {"step": "propose", "class": "model", "engine": name, "model": model,
              "status": answer["status"], "verdict": None, "missing": None, "coverage_gap": coverage_gap,
              "decides": decides(policy, "model", answer.get("change_class")), "run": run}
    if inputs.get("base_only"):
        result.update(revision_mode="base-only", preserved_from=inputs["replaced"]["seal"])
    if answer["status"] == "COMPLETE":
        try:
            evaluation = _evaluate_propose(config, inputs, answer, originals, stamp)
            mark("evaluate")
            if evaluation["draft"]:
                correction = {"refused": list(evaluation["draft"]), "corrected": False}
                result["draft_correction"] = correction
                if correct is not None:
                    started = time.monotonic()
                    try:
                        corrected, corrected_model = correct(answer, list(evaluation["draft"]))
                        problems = validate_answer(answer_step, corrected)
                        if problems:
                            raise InvalidAnswer("The corrected answer is not a valid propose answer: "
                                                + "; ".join(problems))
                    except VitrError as error:
                        correction.update(error=str(error), seconds=round(time.monotonic() - started, 3))
                        store.save_run({**read_json(store.run_dir(run) / "run.json"), "draft_correction": correction})
                        raise
                    write_json(store.run_dir(run) / "draft-answer.json", answer)
                    write_json(store.run_dir(run) / "answer.json", corrected)
                    if inputs.get("base_only"):
                        corrected = _bound_propose_answer(corrected, inputs["bound_candidate"])
                    corrected, corrected_gap = _decided(corrected)
                    answer, model, stamp = corrected, corrected_model, stamped(corrected_model)
                    result.update(model=model, status=answer["status"], missing=None,
                                  coverage_gap=corrected_gap or result.get("coverage_gap"),
                                  decides=decides(policy, "model", answer.get("change_class")))
                    correction.update(corrected=True, seconds=round(time.monotonic() - started, 3))
                    if answer["status"] == "COMPLETE":
                        evaluation = _evaluate_propose(config, inputs, answer, originals, stamp)
                        mark("evaluate")
                        correction["remaining"] = list(evaluation["draft"])
                    else:
                        evaluation = None
        except _ProposeError as error:
            result.update(status="ERROR", verdict=None, message=str(error))
            store.save_run({**record, **result})
            _drop_pending(store, run)
            return result
        if evaluation is not None:
            result.update(verdict="REJECTED" if evaluation["blocked"] else "APPROVED",
                          findings=evaluation["findings"], references=answer["references"])
            document = evaluation["document"]
            if document is not None:
                if evaluation["problems"]:
                    write_json(store.run_dir(run) / "unsealed-spec.json", document)
                    result.update(status="INCOMPLETE", verdict=None, missing="; ".join(evaluation["problems"]))
                else:
                    path = Path(inputs["out"]) if inputs["out"] else specs.default_path(config, document["title"])
                    if originals and path.resolve() in {_rooted(config, original).resolve()
                                                        for original in inputs["reconciliation_paths"]}:
                        result.update(status="ERROR", verdict=None, message="Reconciliation output must preserve original specification paths")
                    else:
                        write_json(path, document)
                        result.update(spec=str(path), seal=document["seal"])
    store.save_run({**record, **result})
    _drop_pending(store, run)
    return result


def propose(config: Config, proposal: str, engine: str | None = None, revise: Path | None = None,
            out: Path | None = None, context: str = "implementation", base: str | None = None,
            base_only: bool = False, reconcile: list[Path] | None = None) -> dict[str, Any]:
    """Propose from the command line: assemble, then a fresh agent-CLI session answers."""
    store = records.Store(config)
    try:
        require(config, context, "model")
        name = _engine_name(config, engine)
    except VitrError as error:
        return _open_failure(store, "propose", context, error)
    timing = _Timing()
    assembled, prompt = _assemble_propose(config, proposal, revise, out, context, engine=name, base=base,
                                          base_only=base_only, reconcile=reconcile)
    timing.phase("assemble")
    if assembled["status"] != "AWAITING_REVIEWER":
        return timing.record(store, assembled)
    run_id = assembled["run"]
    answer_step = "propose-reconcile" if reconcile is not None else None

    def correct(draft, problems):
        directory = store.run_dir(run_id) / "draft-correction"
        directory.mkdir(parents=True, exist_ok=True)
        corrected = prompt.draft_correction(draft, problems)
        (directory / "prompt.md").write_text(corrected.text(), encoding="utf-8")
        from .delivery import materialize
        try:
            return _run_engine(config, "propose", name, corrected.text(), directory,
                               answer_step=answer_step, delivery_sha256=materialize(corrected, directory))
        finally:
            # A failed correction's reviewer time is still the draft_correction phase.
            timing.phase("draft_correction")

    try:
        answer, model = _run_engine(config, "propose", name, assembled["prompts"][0]["prompt"],
                                    store.run_dir(run_id), answer_step=answer_step,
                                    delivery_sha256=_delivery_binding(_load_pending(store, run_id, "propose")))
        timing.phase("reviewer")
        result = complete_propose(config, run_id, answer, model=model, correct=correct, phase=timing.phase)
        timing.phase("complete")
    except VitrError as error:
        result = _cli_failure(store, "propose", run_id, name, error)
    return timing.record(store, result)


# verify -----------------------------------------------------------------

def verify(config: Config, path: Path, context: str = "implementation") -> dict[str, Any]:
    try:
        require(config, context, "deterministic")
        document = read_json(path)
        problems = specs.verify(document, config)
    except (VitrError, OSError, ValueError) as error:
        return failure("verify", "deterministic", error)
    return {"step": "verify", "class": "deterministic", "status": "COMPLETE",
            "verdict": "REJECTED" if problems else "APPROVED", "problems": problems,
            "seal": document.get("seal") if isinstance(document, dict) else None}


# test -------------------------------------------------------------------

def _candidate_code(config: Config, commit: str) -> dict[str, str]:
    return gitio.code_paths(gitio.tree(config.root, commit), config.code_include, config.code_exclude)


def _uncommitted(config: Config) -> list[str]:
    return gitio.uncommitted(config.root, config.code_include, config.code_exclude)


def _candidate_copy(config: Config, commit: str) -> Path:
    """A fresh run directory of its own under `.vitr/runs/`: `files/` holds the commit's files and
    `index` the commit's Git index for the project's one repository."""
    parent = config.state / "runs"
    parent.mkdir(parents=True, exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix=f"candidate-{commit[:12]}-", dir=parent))
    try:
        gitio.materialize(config.root, commit, directory / "files")
    except BaseException:
        shutil.rmtree(directory, ignore_errors=True)
        raise
    return directory


def _cores() -> int:
    counter = getattr(os, "process_cpu_count", None) or os.cpu_count
    return max(1, counter() or 1)


def _target_chains(targets: list[str]) -> list[list[int]]:
    """Targets that select overlapping paths (the same file, or a directory and a path inside it),
    as chains of indexes in first-appearance order; each chain runs one target after another."""
    def parts(target: str) -> tuple[str, ...]:
        return tuple(part for part in target.split("::", 1)[0].split("/") if part not in ("", "."))

    def overlap(a: tuple[str, ...], b: tuple[str, ...]) -> bool:
        shorter = min(len(a), len(b))
        return a[:shorter] == b[:shorter]

    chains: list[list[int]] = []
    for index, target in enumerate(targets):
        mine = parts(target)
        joined = [c for c in chains if any(overlap(mine, parts(targets[i])) for i in c)]
        merged = sorted([index, *(i for c in joined for i in c)])
        chains = [c for c in chains if c not in joined] + [merged]
    return sorted(chains, key=lambda c: c[0])


def _run_targets(config: Config, commit: str, candidate: Path, targets: list[str],
                 diagnostic_context=None, limit_seconds: float | None = None) -> dict[str, dict[str, Any]]:
    """Each distinct target's outcome; see `_run_target_set`."""
    return _run_target_set(config, commit, candidate, targets, diagnostic_context, limit_seconds)[0]


def _run_target_set(config: Config, commit: str, candidate: Path, targets: list[str],
                    diagnostic_context=None, limit_seconds: float | None = None
                    ) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """Run each distinct test target once in the candidate copy, confined so the project's
    repository can only be read, within the set's time limit; returns each target's outcome and
    the set's `time_limit` summary.

    Chains of targets (`_target_chains`) run concurrently on up to the machine's cores, one chain at
    a time while a Darwin actor capability is active, whose broker serves one request at a time;
    within a chain targets run one after another. A target not started when the limit passes never
    starts, and the limit kills the process groups still running. Outcomes keep first-appearance
    order whatever order targets finish in."""
    runner = extensions.runner(config.runner)
    files = candidate / "files"
    in_candidate = dataclasses.replace(config, root=files)
    distinct = list(dict.fromkeys(targets))
    seconds_allowed = limit_seconds if limit_seconds is not None else config.test_set_limit(None)
    execution = diagnostic_context or diagnostics.Execution(
        candidate, config.state, commit, gitio.code_digest(_candidate_code(config, commit)),
        config.runner, distinct, frozenset(gitio.tree(config.root, commit)))
    timings = candidate / "timings"

    def run_all(sequential: bool):
        quota = diagnostics.Quota()
        limit = limits.SetLimit(seconds_allowed)
        stopping = []  # set when a target raised: no further target starts

        def one(index: int, target: str):
            if stopping:
                return None
            if limit.over():
                return {"outcome": "failed", "exit": None, "timed_out": True, "started": False, "seconds": 0.0,
                        "output": f"Not started: the test set reached its {seconds_allowed} s time limit"}
            context = execution.context(target, quota, index)
            timings.mkdir(exist_ok=True)
            place = limits.Target(timings / f"{sha256(target)}.jsonl", max(1, _cores() // workers))
            started = limits.clock()
            set_token, target_token = limits.CURRENT.set(limit), limits.TARGET.set(place)
            try:
                with diagnostics.staging(context):
                    outcome = runner(in_candidate, target)
                    outcome = diagnostics.finish(context, in_candidate, runner, outcome, execution.tracked)
            except BaseException:
                stopping.append(index)
                raise
            finally:
                limits.TARGET.reset(target_token)
                limits.CURRENT.reset(set_token)
            # Each target's wall time is part of its recorded outcome, so a slow target is named by the run itself.
            outcome = {**outcome, "seconds": round(max(0.0, limits.clock() - started), 3)}
            if outcome.get("outcome") != "failed":
                quota.release(context.key)
            return outcome

        chains = _target_chains(distinct)
        workers = 1 if sequential else max(1, min(_cores(), len(chains)))
        results: dict[int, Any] = {}
        errors: dict[int, BaseException] = {}

        def chain(members: list[int]) -> None:
            for index in members:
                try:
                    results[index] = one(index, distinct[index])
                except BaseException as error:  # noqa: BLE001 - re-raised in target order below
                    errors[index] = error
                    return

        limit.start()
        pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="vitr-target")
        stuck = False
        try:
            # Each chain runs in a copy of this context, so the execution's own descriptors reach its runner.
            futures = [pool.submit(contextvars.copy_context().run, chain, members) for members in chains]
            # Until the limit, then at most GRACE more for the killed targets to return, across every chain.
            _done, pending = concurrent.futures.wait(futures, timeout=max(0.0, seconds_allowed - limit.elapsed()))
            if pending:
                limit.expire()
                _done, pending = concurrent.futures.wait(futures, timeout=limits.GRACE)
            if pending:
                stuck = True
                names = ", ".join(distinct[i] for members, f in zip(chains, futures) if f in pending for i in members)
                raise VitrError(f"The test set's time limit could not stop {names}")
        finally:
            # A target the limit could not stop is never waited on: the step reports it and ends.
            pool.shutdown(wait=not stuck, cancel_futures=True)
            limit.stop()
        # The first target in order that raised decides the error, as when targets ran one by one.
        if errors:
            raise errors[min(errors)]
        outcomes = {target: results[index] for index, target in enumerate(distinct)}
        return outcomes, limits.summary(limit, outcomes)

    environment = gitio.candidate_environment(config.root, commit, files, candidate / "index")
    caller = {name: os.environ.get(name) for name in gitio.GIT_REDIRECTS}
    os.environ.update(environment)
    try:
        try:
            with execution_source.execution(config, commit, candidate, environment, execution.code_digest) as source:
                with actors.execution(config, candidate, execution.tracked) as capability:
                    outcomes, time_limit = gitio.confine(config.root, candidate,
                        lambda: run_all(sequential=capability is not None),
                        additional_read_only=(*source.read_only, *(capability.read_only if capability else ())),
                        writable_only=capability is not None,
                        protected_directories=(*source.protected_directories,
                            *(capability.protected_directories if capability else ())),
                        immutable_files=source.immutable_files)
        except Exception as error:
            evidence = execution.publish()
            if evidence:
                raise diagnostics.EvidenceError(str(error), evidence) from error
            raise
        execution.publish(outcomes)
        return outcomes, time_limit
    finally:
        for name, value in caller.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def _record_tests(config: Config, document: dict[str, Any], commit: str, outcomes: dict[str, dict[str, Any]],
                  seconds: float, context: str, uncommitted: list[str],
                  seed_check: dict[str, Any] | None = None, time_limit: dict[str, Any] | None = None) -> dict[str, Any]:
    """A specification's test result from its targets' outcomes, recorded against the candidate's code.

    A set that ran past its time limit is a test defect: the result is REJECTED and its
    `time_limit` names the slowest tests."""
    code_sha = gitio.code_digest(_candidate_code(config, commit))
    tests = [{"id": item["id"], "target": item["target"], **outcomes[item["target"]]} for item in document["tests"]]
    seed_check = seed_check or {**specs.seed_attribute(document), "findings": []}
    exceeded = bool(time_limit and time_limit.get("exceeded"))
    passed = all(o["outcome"] == "passed" for o in tests) and not seed_check["findings"] and not exceeded
    result = {"step": "test", "class": "deterministic", "status": "COMPLETE",
              "verdict": "APPROVED" if passed else "REJECTED", "spec": document["seal"],
              "commit": commit, "code_sha256": code_sha, "tests": tests,
              "seed_update": seed_check["seed_update"], "seeds": seed_check["seeds"],
              "seed_findings": seed_check["findings"],
              "uncommitted_code_paths": uncommitted,
              "seconds": round(seconds, 3), "time": utc_now(), "context": context}
    if time_limit is not None:
        result["time_limit"] = time_limit
    records.Store(config).save_test(result)
    return result


def _seed_check(config: Config, path: Path, document: dict[str, Any], commit: str) -> dict[str, Any]:
    """The sealed seed-update attribute and its findings against the specification's own committed changes."""
    rows = _source_selection(config, path, document, commit)["rows"]
    # The range's changes are the paths whose content differs between the base and the candidate;
    # a seed file an owned commit adds and a later one removes again is no change of the range.
    code, base_code = _candidate_code(config, commit), _candidate_code(config, document["base"])
    differs = {p for p in set(code) | set(base_code) if code.get(p) != base_code.get(p)}
    if rows:
        changed = sorted({p for _, paths in rows for p in paths} & differs)
    else:
        changed = sorted(differs)
    return {**specs.seed_attribute(document), "findings": specs.seed_findings(document, changed, config)}


def _run_tests(config: Config, document: dict[str, Any], commit: str, candidate: Path,
               context: str, uncommitted: list[str], seed_check: dict[str, Any] | None = None) -> dict[str, Any]:
    """Run a specification's tests in the candidate copy and record the result against its code."""
    started = time.monotonic()
    targets = [item["target"] for item in document["tests"]]
    diagnostic_context = diagnostics.Execution(candidate, config.state, commit,
        gitio.code_digest(_candidate_code(config, commit)), config.runner, list(dict.fromkeys(targets)),
        frozenset(gitio.tree(config.root, commit)))
    outcomes, time_limit = _run_target_set(config, commit, candidate, targets, diagnostic_context,
                                           config.test_set_limit(document.get("change_class")))
    return _record_tests(config, document, commit, outcomes, time.monotonic() - started, context, uncommitted,
                         seed_check, time_limit)


def test(config: Config, path: Path, context: str = "implementation") -> dict[str, Any]:
    """Run a specification's tests on the code committed at HEAD.

    The tests run in a copy of the commit, so uncommitted work in the
    working tree never enters the candidate; the uncommitted code paths
    are reported and change nothing.
    """
    candidate = None
    try:
        require(config, context, "deterministic")
        document = read_json(path)
        problems = specs.verify(document, config)
        if problems:
            raise VitrError("The specification is not valid: " + "; ".join(problems))
        if not config.runner:
            raise VitrError("[tests] runner is not set in vitr.toml")
        commit = gitio.resolve(config.root, "HEAD")
        uncommitted = _uncommitted(config)
        candidate = _candidate_copy(config, commit)
        seed_check = _seed_check(config, path, document, commit)
        return _run_tests(config, document, commit, candidate, context, uncommitted, seed_check)
    except (VitrError, OSError, ValueError) as error:
        return failure("test", "deterministic", error)
    finally:
        if candidate is not None:
            shutil.rmtree(candidate, ignore_errors=True)


# check ------------------------------------------------------------------

def _named_specs(config: Config, base: str, commit: str, directory: str, after: dict) -> list[str]:
    """The committed specifications that `Spec:` lines name on the range's code-changing commits."""
    ignore = ("**/*.json",) if directory == "" else (directory + "**",)
    rows = gitio.own_commits(config.root, base, commit, None, config.code_include, config.code_exclude, ignore)
    named = {name for _at, _code, trailers in rows for name in trailers
             if name in after and name.startswith(directory) and name.endswith(".json")}
    if not named:
        return []
    # Only a regular committed file is a specification; a symbolic link or submodule a line names is not.
    regular = {path for mode, kind, _blob, path in gitio.tree_entries(config.root, commit)
               if kind == "blob" and mode in ("100644", "100755")}
    return sorted(named & regular)


def check(config: Config, base: str, context: str = "implementation", commit: str = "HEAD",
          metadata_only: bool = False) -> dict[str, Any]:
    """The build's check of a range: code changed from `base` to `commit` (HEAD by default)
    needs a specification, changed in the range or committed earlier and named by a `Spec:` line of a
    code-changing commit in the range; verified replacement components run their surviving tips.

    `commit` is resolved once when the step starts. Specifications are read from it and
    tests run in a copy of it, so uncommitted work and commits made in the checkout while
    the step runs never enter the candidate; uncommitted work is reported and changes
    nothing. metadata_only returns structural roles and immutable ancestry facts, with no
    test/model execution or approval verdict."""
    candidate = None
    captured_base = captured_commit = None
    metadata_requested = metadata_only is not False
    try:
        if not isinstance(metadata_only, bool):
            raise VitrError("metadata_only must be a boolean")
        require(config, context, "deterministic")
        base = captured_base = gitio.resolve(config.root, base)
        commit = captured_commit = gitio.resolve(config.root, commit)
        before, after = gitio.tree(config.root, base), gitio.tree(config.root, commit)
        changed = sorted(p for p in set(before) | set(after) if before.get(p) != after.get(p))
        code_paths = [p for p in changed if gitio.matches(p, config.code_include)
                      and not gitio.matches(p, config.code_exclude)]
        directory = config.path(config.specs).resolve().relative_to(config.root.resolve()).as_posix()
        directory = "" if directory == "." else directory + "/"
        spec_paths = [p for p in changed if p in after and p.startswith(directory) and p.endswith(".json")]
        changed_specs = spec_paths
        if code_paths:
            # A repair commit names the specification an earlier commit of its piece committed: the range
            # carries code with its specification, and that specification is checked on the candidate.
            spec_paths = sorted(set(spec_paths) | set(_named_specs(config, base, commit, directory, after)))
        uncommitted = _uncommitted(config)
        result = {"step": "check", "class": "deterministic", "status": "COMPLETE", "verdict": None,
                  "base": base, "commit": commit, "code_paths": code_paths, "specs": [], "problems": [],
                  "uncommitted_code_paths": uncommitted}
        if code_paths and not spec_paths:
            result["problems"].append("code changed without a specification: " + ", ".join(code_paths))
        documents, read_problems = {}, {}
        historical_predecessor = None
        if spec_paths:
            for relative in sorted(p for p in after if p.startswith(directory) and p.endswith(".json")):
                try:
                    documents[relative] = json.loads(gitio.show(config.root, commit, relative))
                except ValueError as error:
                    read_problems[relative] = [f"not a readable JSON specification: {error}"]
            historical_predecessor = gitio.HistoricalPredecessors(config.root, commit)

            result["specs"] = specs.replacement_entries(documents, read_problems, spec_paths, config,
                                                        historical_predecessor,
                                                        allow_missing_retired_bases=True)
        if metadata_only:
            valid_entries = [entry for entry in result["specs"] if not entry["problems"]]
            ancestors = set()
            if valid_entries:
                loaded = historical_predecessor.ancestors if historical_predecessor is not None else None
                ancestors = set(loaded if loaded is not None else
                                gitio.ancestor_commits(config.root, commit, bounded=True))
            by_seal = {document["seal"]: document for document in documents.values()
                       if isinstance(document, dict) and isinstance(document.get("seal"), str)}
            for entry in result["specs"]:
                document = (by_seal.get(entry["seal"]) if "historical_commit" in entry
                            else documents.get(entry["path"]))
                declared = document.get("base") if isinstance(document, dict) else None
                entry["spec_base"] = declared if isinstance(declared, str) and gitio.HEX40.fullmatch(declared) else None
                entry["role"] = ("invalid" if entry["problems"] else
                                 "retired" if "replaced_by" in entry else "active")
                entry["base_is_ancestor"] = (None if entry["problems"] else
                                             declared == commit or declared in ancestors)
            result.update(mode="metadata-only", context=context, tests_executed=False,
                          changed_spec_paths=changed_specs,
                          valid=not result["problems"] and all(not entry["problems"] for entry in result["specs"]))
            return result
        tested = [(entry, documents[entry["path"]]) for entry in result["specs"]
                  if not entry["problems"] and "replaced_by" not in entry]
        if tested and not config.runner:
            names = ", ".join(entry["path"] for entry, _ in tested)
            raise VitrError(f"The tests of {names} did not complete: [tests] runner is not set in vitr.toml")
        if tested:
            # Every active obligation qualifies the same captured integrated candidate.
            # Historical ownership still attributes source reviews; it never selects test code.
            started = time.monotonic()
            try:
                candidate = _candidate_copy(config, commit)
                targets = [item["target"] for _, document in tested for item in document["tests"]]
                diagnostic_context = diagnostics.Execution(candidate, config.state, commit,
                    gitio.code_digest(_candidate_code(config, commit)), config.runner, list(dict.fromkeys(targets)),
                    frozenset(gitio.tree(config.root, commit)))
                # One candidate run serves every tested specification, within the largest of their limits.
                allowed = max(config.test_set_limit(document.get("change_class")) for _, document in tested)
                outcomes, time_limit = _run_target_set(config, commit, candidate, targets, diagnostic_context,
                                                       allowed)
            except Exception as error:
                names = ", ".join(entry["path"] for entry, _ in tested)
                raise VitrError(f"The tests of {names} did not complete: "
                                f"{type(error).__name__}: {error}") from error
            finally:
                if candidate is not None:
                    shutil.rmtree(candidate, ignore_errors=True)
                candidate = None
            seconds = time.monotonic() - started
            for entry, document in tested:
                entry["test"] = _record_tests(config, document, commit, outcomes, seconds, context,
                                              uncommitted, time_limit=time_limit)["verdict"]
            if time_limit["exceeded"]:
                # The check result names a set past its limit; every record carries its time_limit either way.
                result["time_limit"] = time_limit
        passed = not result["problems"] and all(not s["problems"] and ("replaced_by" in s or s["test"] == "APPROVED")
                                                          for s in result["specs"])
        result["verdict"] = "APPROVED" if passed else "REJECTED"
        return result
    except (VitrError, OSError, ValueError) as error:
        if metadata_requested:
            result = failure("check", "deterministic", error)
            result.update(mode="metadata-only", context=context, valid=None, tests_executed=False,
                          base=captured_base, commit=captured_commit, specs=[],
                          message=("Metadata query is disallowed by policy" if isinstance(error, PolicyError)
                                   else "Metadata range query failed"))
            return result
        return failure("check", "deterministic", error)
    finally:
        if candidate is not None:
            shutil.rmtree(candidate, ignore_errors=True)


# review -----------------------------------------------------------------

def review_identity(spec_seal: str, request: str, code_sha256: str) -> tuple[str, str]:
    """The review request text and its identity: the request with the candidate's code."""
    text = f"spec {spec_seal}\n{request.strip()}"
    return text, sha256("vitr-request/1\0", text, "\0", code_sha256)


def _summary(record: dict[str, Any], *, selected: bool) -> dict[str, Any]:
    keys = ("run", "time", "status", "verdict", "commit", "spec", "request_sha256", "code_sha256")
    if selected:
        keys += ("message", "missing", "summary", "coverage_gap")
    return {key: record.get(key) for key in keys} | {"findings": copy.deepcopy(record.get("findings", []))}


def _review_history(same: list[dict], related: list[dict], document: dict, selection: dict,
                    request_sha: str, code_sha: str) -> dict[str, Any]:
    """Attribute observations without treating identical code as identical subjects."""
    seals = {document["seal"]}
    if selection["mode"] != "conservative":
        seals.update(selection["seals"])
    groups = {name: [] for name in ("earlier attempts at this request", "selected_lineage_other_requests",
                                   "other_subjects_same_code", "unknown_subject")}
    for record in [*same, *related]:
        identity = record.get("spec")
        known = isinstance(identity, str) and re.fullmatch(r"[0-9a-f]{64}", identity) is not None
        selected = known and identity in seals
        if selected:
            group = "earlier attempts at this request" if record.get("request_sha256") == request_sha else "selected_lineage_other_requests"
        else:
            group = "other_subjects_same_code" if known else "unknown_subject"
        summary = _summary(record, selected=selected)
        summary["same_code"] = record.get("code_sha256") == code_sha
        groups[group].append(summary)
    return {"selected_subject": {"spec": document["seal"], "lineage_seals": sorted(seals),
                                 "request_sha256": request_sha, "code_sha256": code_sha}, **groups}


def assign_cohorts(config: Config, paths: list[str]) -> dict[str, list[str]]:
    """Each path joins the first cohort whose patterns match it, otherwise `implementation`."""
    assigned = {name: [] for name, _ in config.cohorts}
    for path in sorted(paths):
        name = next((name for name, patterns in config.cohorts if patterns and gitio.matches(path, patterns)),
                    "implementation")
        assigned[name].append(path)
    return assigned


def _combine_classifications(answers: list[dict[str, Any]]) -> dict[str, Any]:
    items = [a["classifications"] for a in answers]
    return {
        "protected_effects": list(dict.fromkeys(e for c in items for e in c["protected_effects"])),
        "authentication": "authentication" if any(c["authentication"] == "authentication" for c in items) else "none",
    }


def combine(answers: list[dict[str, Any]]) -> dict[str, Any]:
    """One reviewer answer from the cohorts' answers, in cohort order."""
    if len(answers) == 1:
        return answers[0]
    plans = [a["repair_plan"] for a in answers if a.get("repair_plan")]
    summaries = [a["summary"] for a in answers if a.get("summary")]
    return {"status": "COMPLETE", "missing": None,
            "findings": [f for a in answers for f in a["findings"]],
            "resolved": [r for a in answers for r in a["resolved"]],
            "classifications": _combine_classifications(answers),
            "references": list(dict.fromkeys(r for a in answers for r in a["references"])),
            "repair_plan": "\n\n".join(plans) or None, "summary": "\n\n".join(summaries) or None}


# A later round's finding takes its origin from the reviewer's presence answer alone.
PRESENCE_ORIGIN = {"yes": "missed", "no": "repair", "unknown": "unclassified"}
# The content a revision keeps when a later round replaces an open finding's.
REVISED_FIELDS = ("summary", "reproduction", "required_behavior", "affected_paths", "acceptance_checks")


def _origin(item: dict[str, Any], first_round: bool) -> str:
    """`initial` in round 1; later, from `in_previous_candidate`. A project-check finding has none."""
    if first_round:
        return "initial"
    return PRESENCE_ORIGIN.get(item.get("in_previous_candidate"), "unclassified")


def _merge(config: Config, series: dict[str, Any], answer: dict[str, Any], changed: list[str],
           first_round: bool, run_id: str) -> None:
    """Fold the combined answer into the series' findings under stable ids.

    The answer's findings are in cohort order, so the first re-report of an open id supplies its
    content; a re-report that changes its reproduction or required behavior keeps the replaced
    content as one revision for the round. Origin and `found_in` stay as first recorded.
    """
    reported = [_settled(f) for f in [*answer["findings"], *_project_checks(config, "review", answer)]]
    reopened = {f.get("id") for f in reported
                if f.get("id") in series["findings"] and series["findings"][f["id"]]["state"] == "open"}
    for item in answer["resolved"]:
        finding = series["findings"].get(item["id"])
        if finding and finding["state"] == "open" and item["id"] not in reopened:
            finding.update(state="resolved", evidence=item["evidence"], resolved_in=run_id)
    applied = set()
    for item in reported:
        if item.get("id") in reopened:
            if item["id"] in applied:
                continue
            applied.add(item["id"])
            finding = series["findings"][item["id"]]
            revisions = finding.setdefault("revisions", [])
            if any(item.get(k) != finding.get(k) for k in ("reproduction", "required_behavior")):
                revisions.append({"replaced_in": run_id, **{k: finding.get(k) for k in REVISED_FIELDS}})
            finding.update({k: v for k, v in item.items() if k not in ("id", "origin", "found_in", "revisions")})
            continue
        finding_id = _number(series)
        series["findings"][finding_id] = {**item, "id": finding_id, "origin": _origin(item, first_round),
                                          "state": "open", "found_in": run_id, "revisions": []}


def _source_selection(config: Config, path: Path, document, commit: str):
    """Resolve committed source authorization, independently of current path spelling."""
    directory = config.path(config.specs).resolve().relative_to(config.root.resolve()).as_posix()
    ignore = ("**/*.json",) if directory == "." else (directory + "/**",)
    catalog, bodies, indexed, current_paths, conflicts = {}, {}, set(), {}, set()
    metadata = {}

    def in_directory(name):
        return (isinstance(name, str) and name.endswith(".json") and not name.startswith("/")
                and "\\" not in name and "\0" not in name and ".." not in Path(name).parts
                and str(Path(name)) == name and (directory == "." or name.startswith(directory + "/")))

    def entries(at):
        if at not in metadata:
            selected = {}
            for entry in gitio.tree_entries(config.root, at, None if directory == "." else directory):
                if in_directory(entry[3]):
                    selected.setdefault(entry[3], []).append(entry)
            metadata[at] = selected
        return metadata[at]

    def body(at, name):
        blob = gitio.regular_blob(entries(at).get(name, []), name)
        if blob is None:
            return None, None
        if blob not in bodies:
            try:
                bodies[blob] = json.loads(gitio.historical_content(config.root, blob))
            except (ValueError, UnicodeError):
                bodies[blob] = None
        return blob, bodies[blob]

    def index(at):
        if at in indexed:
            return
        indexed.add(at)
        for name, facts in sorted(entries(at).items()):
            if not any(kind == "blob" for _mode, kind, _blob, _name in facts):
                continue
            _blob, value = body(at, name)
            if isinstance(value, dict) and isinstance(value.get("seal"), str):
                identity = value["seal"]
                previous = catalog.get(identity)
                if previous is not None and canonical(previous) != canonical(value):
                    conflicts.add(identity)
                else:
                    catalog[identity] = value
                if at == commit:
                    current_paths.setdefault(identity, set()).add(name)

    history = []

    def documented():
        # Only a commit that changes the specification directory can hold a document no later
        # commit of its line holds, so the walk visits those, in ancestor order.
        if not history:
            changing = gitio.directory_commits(config.root, commit, "" if directory == "." else directory)
            history.extend(at for at in gitio.ancestor_commits(config.root, commit, bounded=True)
                           if at in changing)
            history.append(None)
        return [at for at in history if at is not None]

    def lookup(identity):
        if identity not in catalog:
            for at in documented():
                index(at)
                if identity in catalog:
                    break
        if identity in conflicts:
            raise ValueError("conflicting historical documents for one source seal")
        if len(current_paths.get(identity, ())) > 1:
            raise ValueError("duplicate current source specification seal")
        return catalog.get(identity)

    try:
        index(commit)
        lookup(document["seal"])
        closure = specs.source_lineage(document, config, lookup)
        roots = [value for value in closure.values() if not specs.parent_seals(value)]
        # Start at the nearest common ancestor of the original authorization boundaries.
        # A later successor base cannot hide the original implementation commits.
        ancestors = gitio.ancestor_commits(config.root, commit, bounded=True)
        common = set(ancestors) | {commit}
        for value in roots:
            base = value["base"]
            if not gitio.exists(config.root, base):
                common.clear()
                break
            common &= set(gitio.ancestor_commits(config.root, base, bounded=True)) | {base}
        start = next((at for at in [commit, *ancestors] if at in common), None)
        rows = gitio.own_commits(config.root, start, commit, None,
                                config.code_include, config.code_exclude, ignore)
        owned, proofs = {}, []
        for at, changes, trailers in rows:
            for name in sorted(set(trailers)):
                if not in_directory(name):
                    continue
                blob, value = body(at, name)
                if not isinstance(value, dict) or value.get("seal") not in closure:
                    continue
                original = closure[value["seal"]]
                if canonical(value) != canonical(original):
                    raise ValueError("owner commit document does not match its source seal")
                owned.setdefault(at, set()).update(changes)
                proofs.append({"commit": at, "spec_path": name, "spec_blob": blob,
                               "spec_seal": value["seal"], "changed_code_paths": changes})
        ordered = [(at, sorted(owned[at])) for at, _changes, _trailers in rows if at in owned]
        # One commit can name multiple selected seals. Its patch is still emitted once.
        ordered = list(dict(ordered).items())
        return {"mode": "lineage" if ordered else ("declared_scope" if specs.parent_seals(document) else "legacy"),
                "rows": ordered, "proofs": proofs, "seals": sorted(closure)}
    except (VitrError, OSError, ValueError, TypeError, KeyError, AttributeError) as error:
        # A failed historical resolution never masquerades as a proven narrow/empty set.
        return {"mode": "conservative", "rows": [], "proofs": [], "seals": [],
                "reason": str(error), "bases": _declared_bases(document, lookup)}


def _declared_bases(document, lookup) -> list[str]:
    """Every base the specification and the predecessors still found in history declare.

    A conservative review compares the candidate with each of them, so a predecessor whose
    commit history no longer holds it (a squashed code line) still keeps the original boundary
    its found successors declare."""
    bases, seen, pending = [], set(), [document]
    while pending:
        value = pending.pop()
        identity = value.get("seal") if isinstance(value, dict) else None
        if identity in seen:
            continue
        seen.add(identity)
        base = value.get("base") if isinstance(value, dict) else None
        if isinstance(base, str) and gitio.HEX40.fullmatch(base) and base not in bases:
            bases.append(base)
        for parent in specs.parent_seals(value):
            try:
                found = lookup(parent)
            except (VitrError, OSError, ValueError, TypeError, KeyError, AttributeError):
                found = None
            if found is not None:
                pending.append(found)
    return bases


def _own_commits(config: Config, path: Path, base: str, commit: str) -> list[tuple[str, list[str]]]:
    return _source_selection(config, path, read_json(path), commit)["rows"]


TEST_OUTPUT_TAIL = 2000


def _test_evidence(tested: dict[str, Any] | None) -> dict[str, Any] | str:
    """The recorded `vitr test` result bound to this specification's seal and the candidate's code."""
    if not tested:
        return ("No `vitr test` result is recorded for this specification's seal and this candidate's code; "
                "acceptance criteria that need execution evidence have none.")
    evidence = {"binding": "recorded by `vitr test` for this specification's seal and this candidate's code digest",
                **{key: tested.get(key) for key in ("commit", "code_sha256", "spec", "verdict", "time", "context",
                                                    "uncommitted_code_paths")},
                "tests": [{**{key: item.get(key) for key in ("id", "target", "outcome", "exit")},
                           # A record with timings shows the reviewer each target's time and its slowest tests.
                           **{key: item[key] for key in ("seconds", "timed_out") if key in item},
                           **({"slowest_tests": item["durations"][:5]} if item.get("durations") else {}),
                           "output_tail": str(item.get("output", ""))[-TEST_OUTPUT_TAIL:]}
                          for item in tested.get("tests", [])]}
    if "time_limit" in tested:
        evidence["time_limit"] = tested["time_limit"]
    return evidence


def _assignment_digest(prompt, policy, config, cohorts, request, tested):
    """Bind the fresh assignment before attempt history, excluding only transport fences."""
    data = []
    for label, part in zip(prompt.labels, prompt.parts[prompt.prefix_count:], strict=True):
        body = part.removeprefix(f"<<<DATA {prompt.fence} {label}>>>\n").removesuffix(
            f"\n<<<END {prompt.fence}>>>")
        data.append((label, body))
    return sha256(canonical({
        "version": __version__, "model": config.models.get("codex"), "effort": config.efforts.get("codex"),
        "policy": dataclasses.asdict(policy), "schema": schema("review"), "assignments": cohorts,
        "request": request, "tested": tested, "instructions": prompt.parts[:prompt.prefix_count - 1],
        "data": data,
    }))


def _observation_status(answer):
    if answer.get("status") == "COMPLETE" and answer.get("missing") is None:
        return "COMPLETE"
    missing = answer.get("missing")
    if answer.get("status") == "INCOMPLETE" and isinstance(missing, str) and missing.strip():
        return "INCOMPLETE"
    return None


def _unsettled_history(store, current):
    """Private context only. Same-code related records and repeat identity stay separate."""
    history = []
    for prior in reversed(store.runs("review")):
        if prior.get("spec") != current["spec"] or prior.get("context") != current["context"]:
            continue
        if prior.get("status") == "COMPLETE":
            break
        if prior.get("status") != "INCOMPLETE" or prior.get("engine") != "codex":
            continue
        history.append(prior)
    return history


def _historical_findings(store, history, code_sha):
    """Recover pre-binding findings by checking the original per-assignment answers."""
    observations = []
    for prior in reversed(history):
        if not prior.get("findings") or prior.get("code_sha256") == code_sha:
            continue
        try:
            run = prior["run"]
            if (not re.fullmatch(r"[0-9]{8}T[0-9]{6}Z-[a-f0-9]{6}", run)
                    or not re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", prior["commit"])
                    or not all(re.fullmatch(r"[a-f0-9]{64}", prior[key])
                               for key in ("code_sha256", "request_sha256"))):
                continue
            root = store.root / "runs" / run
            if root.resolve() != store.root.resolve() / "runs" / run or (root / "run.json").is_symlink():
                continue
            if read_json(root / "run.json") != prior:
                continue
            rows = prior.get("cohorts", [])
            if not isinstance(rows, list) or len(rows) < 2:
                continue
            names = [row["name"] for row in rows]
            if (len(set(names)) != len(names)
                    or not all(re.fullmatch(r"[A-Za-z0-9_-]+", name) for name in names)
                    or not all(row["engine"] == "codex" for row in rows)):
                continue
            paths = [root / "cohorts" / name / "answer.json" for name in names]
            if any(path.resolve() != store.root.resolve() / path.relative_to(store.root)
                   for path in paths + [root / "run.json"]):
                continue
            answers = [read_json(path) for path in paths]
            if (any(validate_answer("review", answer) for answer in answers)
                    or [_observation_status(answer) for answer in answers] != [row["status"] for row in rows]
                    or not any(answer["status"] == "INCOMPLETE" for answer in answers)
                    or prior["findings"] != [f for answer in answers for f in answer["findings"]]):
                continue
            if "cohort_observations" in prior:
                bindings = prior["cohort_observations"]
                if not isinstance(bindings, dict) or set(bindings) != set(names):
                    continue
                if any(not re.fullmatch(r"[0-9a-f]{64}", bindings[name]["input_sha256"])
                       or bindings[name] != {"input_sha256": bindings[name]["input_sha256"],
                                             "answer_sha256": sha256(canonical(answer))}
                       for name, answer in zip(names, answers)):
                    continue
            observations.append({key: prior[key] for key in (
                "run", "commit", "spec", "context", "request_sha256", "code_sha256", "findings")})
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
            continue
    return observations


def _prior_observation(store, same, current, cohort, cohorts, digest, model):
    """Use local evidence only as untrusted context. No earlier decision is carried."""
    for prior in reversed(same):
        if prior.get("status") == "COMPLETE":
            break
        if prior.get("status") != "INCOMPLETE" or prior.get("engine") != "codex":
            continue
        if any(prior.get(key) != current[key] for key in
               ("commit", "spec", "code_sha256", "request_sha256", "context")):
            continue
        try:
            entry = prior.get("cohort_observations", {}).get(cohort)
            if not entry or entry["input_sha256"] != digest:
                continue
            run, rows = prior["run"], prior["cohorts"]
            if (not re.fullmatch(r"[0-9]{8}T[0-9]{6}Z-[a-f0-9]{6}", run)
                    or len(rows) != len(cohorts)
                    or {row["name"]: row["changed_code_paths"] for row in rows} != cohorts
                    or any(row["engine"] != "codex" or row["status"] not in ("COMPLETE", "INCOMPLETE")
                           for row in rows)
                    or not any(row["status"] == "INCOMPLETE" for row in rows)):
                return None
            row = next(row for row in rows if row["name"] == cohort)
            if row["model"] != model:
                return None
            root = store.root / "runs" / run
            if read_json(root / "run.json") != prior:
                return None
            answer = read_json(root / "cohorts" / cohort / "answer.json")
            if (validate_answer("review", answer) or _observation_status(answer) != row["status"]
                    or entry != {"input_sha256": digest, "answer_sha256": sha256(canonical(answer))}):
                return None
            packet = {"run": run, "cohort": cohort, "summary": answer["summary"],
                      "references": answer["references"], "missing": answer["missing"],
                      "resolved": answer["resolved"]}
            return packet if len(canonical(packet)) <= 8192 else None
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
            return None
    return None


def assemble_review(config: Config, path: Path, commit: str = "HEAD", request: str = "",
                    context: str = "implementation", engine: str = "caller") -> dict[str, Any]:
    """Assemble a review: build the reviewer prompts and open the run.

    Returns the reviewer's call: the run id, one prompt per cohort, and the
    answer schema. The run awaits its reviewer until `complete_review` runs
    with one outcome per cohort. A policy, specification, or configuration
    failure is returned as a failure result, with the run recorded.
    """
    store = records.Store(config)
    run_id, record = _open_run(store, "review", context)
    record["engine"] = engine
    candidate_dir = None
    try:
        policy = require(config, context, "model")
        document = read_json(path)
        problems = specs.verify(document, config)
        if problems:
            raise VitrError("The specification is not valid: " + "; ".join(problems))
        commit = gitio.resolve(config.root, commit)
        code = _candidate_code(config, commit)
        code_sha = gitio.code_digest(code)
        request_text, request_sha = review_identity(document["seal"], request, code_sha)
        record.update(commit=commit, code_sha256=code_sha, request_sha256=request_sha, spec=document["seal"])

        deciding = decides(policy, "model", document["change_class"])
        tested = store.test_result(document["seal"], code_sha)
        if deciding and "deterministic" in policy.require:
            if not tested or tested["verdict"] != "APPROVED":
                raise PolicyError(f"The {context} policy requires a passing `vitr test` for this code first")

        same, related = store.earlier(request_sha, code_sha)
        series = store.series(document["seal"])
        rounds = series["rounds"]
        since = rounds[-1]["commit"] if rounds else document["base"]
        # Sessions interleave commits: an owned specification is reviewed over its own commits only.
        selection = _source_selection(config, path, document, commit)
        owned = selection["rows"]
        own = owned
        if rounds and owned:
            previous_ancestors = set(gitio.ancestor_commits(config.root, since, bounded=True)) | {since}
            own = [(at, paths) for at, paths in owned if at not in previous_ancestors]
        if owned:
            changed = sorted({p for _, paths in own for p in paths})
        elif selection["mode"] == "conservative":
            # Without authenticated ownership the review covers every code path whose content differs
            # between a declared base and the candidate: the whole range, never an optimistic subset.
            changed = set()
            for declared in selection.get("bases") or [document["base"]]:
                declared_code = _candidate_code(config, declared) if gitio.exists(config.root, declared) else {}
                changed |= {p for p in set(code) | set(declared_code) if code.get(p) != declared_code.get(p)}
            changed = sorted(changed)
        elif selection["mode"] == "declared_scope":
            candidates = set(code) | set(_candidate_code(config, document["base"]))
            changed = sorted(p for p in candidates if any(
                gitio.matches(p, (pattern,)) or p.startswith(pattern.rstrip("/") + "/")
                for pattern in document["scope"]))
        elif rounds:
            previous = rounds[-1]["code"]
            changed = sorted(p for p in set(code) | set(previous) if code.get(p) != previous.get(p))
        else:
            base_code = _candidate_code(config, document["base"])
            changed = sorted(p for p in set(code) | set(base_code) if code.get(p) != base_code.get(p))
        unsettled_rounds = sum(1 for r in rounds if _unsettled(r))
        open_findings = [f for f in series["findings"].values() if f["state"] == "open"]
        # The range's seed changes are the paths whose content differs between the base and the
        # candidate, limited to the specification's own commits; a seed file an owned commit adds
        # and a later one removes again is no change of the range.
        base_code = _candidate_code(config, document["base"])
        differs = {p for p in set(code) | set(base_code) if code.get(p) != base_code.get(p)}
        if owned:
            seed_changed = sorted({p for _, paths in owned for p in paths} & differs)
        else:
            seed_changed = sorted(differs)
        seed_check = {**specs.seed_attribute(document),
                      "findings": specs.seed_findings(document, seed_changed, config)}
        # Recorded on the run, so every later outcome of this run, failures included, keeps it.
        record["seed_check"] = seed_check

        cohorts = {n: p for n, p in assign_cohorts(config, changed).items() if p}
        split = unsettled_rounds < 2 and len(changed) > config.cohort_paths and len(cohorts) >= 2
        if not split:
            cohorts = {None: changed}

        knowledge = corpus.gather(config, document["title"] + "\n" + request)

        bindings = {}
        if split and engine == "codex":
            history = _unsettled_history(store, record)
            historical = _historical_findings(store, history, code_sha)
            matching = [item for item in reversed(history) if item.get("request_sha256") == request_sha]

        def build(cohort: str | None, paths: list[str]) -> Prompt:
            prompt = Prompt(config, "review")
            prompt.corpus(config, knowledge)
            prompt.data("specification", document)
            candidate = {"commit": commit, "round": len(rounds) + 1, "changed_code_paths": paths,
                         "unchanged_code_paths_carried_forward": len(code) - len([p for p in changed if p in code])}
            candidate["source_selection"] = {key: value for key, value in selection.items() if key != "rows"}
            if rounds:
                # The diff below runs from this commit: the code a later finding is present in or not.
                candidate["previous_round_commit"] = since
            if cohort is not None:
                prompt.data("cohort", {"name": cohort, "instruction": "Review this cohort's changed paths and every "
                                       "open finding. Other cohorts review the remaining changed paths."})
                candidate["changed_code_paths_in_other_cohorts"] = len(changed) - len(paths)
            if owned:
                candidate["own_commits"] = [sha for sha, _ in own]
                candidate["interleaved_commits"] = (
                    "Other sessions' commits interleave on this line. changed_code_paths and the diff are this "
                    "selected directed lineage's authenticated commits (actual committed Spec blobs/seals). Review these changes, the "
                    "code they rely on and the downstream consumers they affect, in the whole candidate, and "
                    "every open finding; report no defect that only another commit's change introduced.")
            elif selection["mode"] == "conservative":
                candidate["conservative_selection"] = (
                    "The specification's source lineage could not be authenticated from commit history "
                    "(source_selection.reason), so no ownership proofs or seals exist. changed_code_paths are "
                    "every code path whose content differs between the declared base(s) "
                    f"({', '.join(selection.get('bases') or [document['base']])}) and this candidate, and the "
                    "diff runs from that base. That is this review's complete assignment: review those paths as "
                    "this specification's changes. The missing lineage is no finding by itself.")
            if config.seed_paths:
                candidate["seed_check"] = {
                    "seed_paths": list(config.seed_paths), **seed_check,
                    "instruction": "Seeds are exactly the files matching seed_paths. Vitr compares the sealed "
                                   "seeds with the range's changed seed files deterministically; findings lists "
                                   "every mismatch. A file outside seed_paths is not a seed, and the "
                                   "specification's seeds never list it."}
            prompt.data("candidate", candidate)
            prompt.data("native test result", _test_evidence(tested))
            # Read at most one byte past the limit: the prompt carries DIFF_LIMIT characters, and a
            # range of large generated files never builds its whole diff in memory.
            if owned:
                wanted = set(paths)
                parts, size = [], 0
                for sha, changes in own:
                    if size > DIFF_LIMIT:
                        break
                    part = gitio.diff(config.root, sha + "^", sha, [p for p in changes if p in wanted],
                                      limit=DIFF_LIMIT + 1 - size)
                    parts.append(part)
                    size += len(part)
                diff = "".join(parts)
            else:
                diff = gitio.diff(config.root, since, commit, paths, limit=DIFF_LIMIT + 1)
            prompt.data("diff", diff if len(diff) <= DIFF_LIMIT else diff[:DIFF_LIMIT] + "\n[diff truncated; read the files]")
            if open_findings:
                prompt.data("open findings", open_findings)
            if split and engine == "codex":
                prompt.parts.insert(prompt.prefix_count - 1,
                    "Revalidate any prior cohort observations independently. Investigate disagreements "
                    "and remaining work. Historical findings come from different code and resolution "
                    "claims are provisional. Check each against current source and report remaining "
                    "defects independently. Assess the full current assignment and every open finding afresh.")
                prompt.prefix_count += 1
                digest = _assignment_digest(prompt, policy, config, cohorts, request, tested)
                bindings[cohort] = digest
                if historical:
                    prompt.data("untrusted historical findings from earlier code",
                                canonical(historical).decode().replace("<", r"\u003c"))
                packet = _prior_observation(store, matching, record, cohort, cohorts, digest, config.models.get("codex"))
                if packet:
                    label = ("untrusted partial assignment for independent revalidation" if packet["missing"]
                             else "untrusted cohort observations for independent revalidation")
                    prompt.data(label,
                                canonical(packet).decode().replace("<", r"\u003c"))
            if same or related:
                prompt.data("prior review observations", _review_history(
                    same, related, document, selection, request_sha, code_sha))
            if unsettled_rounds >= 2:
                prompt.data("repair plan required", "Two or more rounds left high-risk findings open. Before new "
                            "findings, write "
                            "`repair_plan`: one plan covering every open finding and how the repairs interact.")
            if request.strip():
                prompt.data("review request", request)
            return prompt

        prompts = {cohort: build(cohort, paths) for cohort, paths in cohorts.items()}
        run_dir = store.run_dir(run_id)
        candidate_dir = run_dir / "candidate"
        gitio.export(config.root, commit, candidate_dir)
        if same:
            record["repeat"] = store.record_repeat(run_id, same, records.initial_cause(same))
        record["related"] = [r["run"] for r in related]
        _save_pending(store, run_id, {"record": record, "inputs": {
            "document": document, "commit": commit, "code_sha256": code_sha,
            "request_sha256": request_sha, "decides": deciding, "changed": changed,
            "cohorts": [{"name": name, "paths": paths} for name, paths in cohorts.items()],
            "source_selection": {key: value for key, value in selection.items() if key != "rows"},
            "split": split, "assignment_bindings": bindings, "seed_check": seed_check}}, list(prompts.items()))
    except (VitrError, OSError, ValueError) as error:
        if candidate_dir is not None:
            shutil.rmtree(candidate_dir, ignore_errors=True)
        result = {**failure("review", "model", error), **seed_evidence(record)}
        result["run"] = run_id
        try:
            store.save_run({**record, **result})
        except (OSError, ValueError) as saving:
            raise carry_seed_evidence(saving, seed_evidence(record), run_id) from error
        return result
    try:
        store.save_run({**record, "status": "AWAITING_REVIEWER", "verdict": None})
    except (OSError, ValueError) as error:
        raise carry_seed_evidence(error, seed_evidence(record), run_id)
    # The caller holds the seed check from assembly on, so no later failure depends on reading it back.
    return {**_awaiting_result("review", run_id, engine, list(prompts.items())), **seed_evidence(record)}


def seed_evidence(record: dict[str, Any]) -> dict[str, Any]:
    """The seed attribute check an assembled review run recorded, as its results report it."""
    if "seed_check" not in record:
        return {}
    check = record["seed_check"]
    return {"seed_update": check["seed_update"], "seeds": check["seeds"], "seed_findings": check["findings"]}


SEED_FIELDS = ("seed_update", "seeds", "seed_findings")


def result_seed_evidence(result: Any) -> dict[str, Any]:
    """The seed attribute check a review result already carries."""
    if not isinstance(result, dict) or not all(key in result for key in SEED_FIELDS):
        return {}
    return {key: result[key] for key in SEED_FIELDS}


def carry_seed_evidence(error: Exception, evidence: dict[str, Any], run: str | None = None) -> Exception:
    """Carry an assembled review's seed check, in memory, on an error raised after assembly.

    Whatever fails after the check is established (a run record or timing write, a completion),
    the failure result reports the check from the error itself, never from a later disk read.
    A `ValueError` becomes a `VitrError` with the same message, so every caller reports it.
    """
    if isinstance(error, ValueError):
        converted = VitrError(str(error))
        converted.__cause__ = error
        error = converted
    if evidence and not getattr(error, "seed_evidence", None):
        error.seed_evidence = dict(evidence)
    if run is not None and not getattr(error, "seed_run", None):
        error.seed_run = run
    return error


def error_seed_evidence(error: BaseException) -> dict[str, Any]:
    """The seed check an error carries, with the run it belongs to, for its failure result."""
    evidence = dict(getattr(error, "seed_evidence", None) or {})
    if evidence and getattr(error, "seed_run", None):
        evidence["run"] = error.seed_run
    return evidence


def recorded_seed_evidence(config: Config, run: str) -> dict[str, Any]:
    """The recorded seed attribute check of one review run, for a result returned after a failure."""
    try:
        return seed_evidence(read_json(records.Store(config).root / "runs" / run / "run.json"))
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def complete_review(config: Config, run: str, outcomes: dict[str | None, dict[str, Any]]) -> dict[str, Any]:
    """Complete an assembled review with one outcome per cohort.

    Each outcome is `{"status": "COMPLETE", "answer": {...}, "model": ...}`
    or, for a cohort whose reviewer failed, `{"status": "INCOMPLETE"|"ERROR",
    "message": ...}`. A malformed answer raises and the run stays open, so
    the reviewer can answer again.
    """
    store = records.Store(config)
    pending = _load_pending(store, run, "review")
    record = pending["record"]
    inputs = pending["inputs"]
    evidence = seed_evidence(record) or seed_evidence(inputs)
    try:
        return _complete_review(config, store, run, record, inputs, outcomes)
    except (VitrError, OSError, ValueError) as error:
        # Every failure after the run is loaded reports the seed check it holds in memory.
        raise carry_seed_evidence(error, evidence, run)


def _complete_review(config: Config, store, run: str, record: dict[str, Any], inputs: dict[str, Any],
                     outcomes: dict[str | None, dict[str, Any]]) -> dict[str, Any]:
    cohorts = {entry["name"]: entry["paths"] for entry in inputs["cohorts"]}
    if set(outcomes) != set(cohorts):
        raise VitrError(f"The review answers name cohorts {sorted(outcomes, key=str)}; "
                        f"the assembled review has {sorted(cohorts, key=str)}")
    for cohort, outcome in outcomes.items():
        if "answer" in outcome:
            problems = validate_answer("review", outcome["answer"])
            if problems:
                raise InvalidAnswer(f"The {cohort or 'review'} answer is not valid: " + "; ".join(problems))
    # Process cohorts in the order recorded at assembly, whatever order the answers arrived in.
    outcomes = {cohort: outcomes[cohort] for cohort in cohorts}
    for cohort, outcome in outcomes.items():
        if "answer" in outcome:
            directory = store.run_dir(run) if cohort is None else store.run_dir(run) / "cohorts" / cohort
            directory.mkdir(parents=True, exist_ok=True)
            write_json(directory / "answer.json", outcome["answer"])
    try:
        split = inputs["split"]
        if not split:
            outcome = outcomes[None]
            if outcome["status"] == "ERROR" and "answer" not in outcome:
                raise VitrError(outcome["message"])
            if outcome["status"] == "INCOMPLETE" and "answer" not in outcome:
                raise EngineTimeout(outcome["message"])
        name = record.get("engine", "caller")
        document = inputs["document"]
        commit = inputs["commit"]
        code_sha = inputs["code_sha256"]
        request_sha = inputs["request_sha256"]
        if "decides" not in inputs:
            raise VitrError("This review was assembled by an earlier Vitr; assemble it again with `vitr review`")
        deciding = inputs["decides"]
        changed = inputs["changed"]
        models = list(dict.fromkeys(o["model"] for o in outcomes.values() if o["model"]))
        result = {"step": "review", "class": "model", "engine": name, "model": ", ".join(models) or None,
                  "decides": deciding, "status": "COMPLETE", "verdict": None, "missing": None,
                  "spec": document["seal"], "commit": commit, "code_sha256": code_sha,
                  "request_sha256": request_sha, "run": run,
                  **specs.seed_attribute(document),
                  # Vitr's own seed attribute check is established whether or not every reviewer finishes.
                  "seed_findings": inputs.get("seed_check", {}).get("findings", [])}
        if split:
            result["cohorts"] = [{"name": cohort, "changed_code_paths": cohorts[cohort], "status": o["status"],
                                  "engine": name, "model": o["model"]} for cohort, o in outcomes.items()]
        unfinished = [c for c, o in outcomes.items() if o["status"] != "COMPLETE"]
        if unfinished:
            failed = any(o["status"] == "ERROR" for o in outcomes.values())
            result.update(status="ERROR" if failed else "INCOMPLETE")
            if name == "codex":
                result["findings"] = [f for o in outcomes.values() for f in o.get("answer", {}).get("findings", [])]
            if split and not failed and name == "codex":
                bindings = inputs.get("assignment_bindings", {})
                record["cohort_observations"] = {
                    key: {"input_sha256": bindings[key], "answer_sha256": sha256(canonical(o["answer"]))}
                    for key, o in outcomes.items() if key in bindings and o["status"] == _observation_status(o.get("answer", {}))
                }
            if split:
                details = "; ".join(f"{c}: {outcomes[c].get('message') or outcomes[c].get('missing')}" for c in unfinished)
                result["message" if failed else "missing"] = f"Cohorts did not complete: {details}"
            else:
                result.update(missing=outcomes[None].get("missing"), summary=outcomes[None]["answer"].get("summary"))
                if outcomes[None].get("message"):
                    result["message" if failed else "missing"] = outcomes[None]["message"]
        else:
            answer = combine([o["answer"] for o in outcomes.values()])
            # Vitr's own seed attribute check joins the reviewer's findings.
            answer["findings"] = [*answer["findings"], *inputs.get("seed_check", {}).get("findings", [])]
            series = store.series(document["seal"])
            rounds = series["rounds"]
            _merge(config, series, answer, changed, not rounds, run)
            still_open = [f for f in series["findings"].values() if f["state"] == "open"]
            # Open findings are repairs carried forward on the receipt, never a rejection.
            verdict = "APPROVED"
            references = answer["references"]
            gaps = [o["coverage_gap"] for o in outcomes.values() if o.get("coverage_gap")]
            if gaps:
                result["coverage_gap"] = "; ".join(gaps)
            result.update(verdict=verdict, findings=still_open, references=references,
                          classifications=answer["classifications"], repair_plan=answer.get("repair_plan"),
                          summary=answer.get("summary"))
            code = _candidate_code(config, commit)
            first_selection = rounds[0].get("source_selection", {}) if rounds else {}
            rounds.append({"run": run, "commit": commit, "code_sha256": code_sha, "code": code, "verdict": verdict,
                           "open_high": sum(1 for f in still_open if f["risk"] == "high"),
                           "source_selection": {**inputs.get("source_selection", {}),
                                                "first_paths": first_selection.get("first_paths", changed),
                                                "first_review_commit": first_selection.get("first_review_commit", commit)}})
            store.save_series(series)
            if verdict == "APPROVED":
                receipt = {"kind": "vitr-receipt/1", "spec": document["seal"], "commit": commit,
                           "code_sha256": code_sha, "request_sha256": request_sha, "context": record["context"],
                           "decided_by": "model", "decides": deciding, "engine": name, "model": result["model"],
                           "vitr": __version__, "time": utc_now(), "references": references,
                           "open_findings": [f["id"] for f in still_open]}
                if split:
                    receipt["cohorts"] = [{k: c[k] for k in ("name", "engine", "model")} for c in result["cohorts"]]
                result["receipt"] = str(store.save_receipt(receipt))
        if "repeat" in record:
            result["repeat"] = record["repeat"]
    finally:
        _drop_candidate(store, run)
    store.save_run({**record, **result})
    _drop_pending(store, run)
    return result


def _unsettled(round_: dict[str, Any]) -> bool:
    """A round that left high-risk findings open; rounds recorded before corrals carry REJECTED."""
    return round_.get("verdict") == "REJECTED" or bool(round_.get("open_high"))


def _continued_assessment(first, final):
    """Retain established instances in first-seen order, accepting revised evidence."""
    result = combine([first, final])
    instances = {}
    for item in result["findings"]:
        key = item["id"] or (item["kind"], tuple(sorted(item["affected_paths"])),
                             item["reproduction"], item["required_behavior"])
        instances[key] = item
    result.update(status=final["status"], missing=final["missing"], findings=list(instances.values()),
                  summary=final["summary"])
    return result


def _codex_review(config, prompt, directory, candidate, binding, started):
    run = extensions.engine("codex")
    deadline = started + config.budget("review")
    request = EngineRequest(prompt, schema("review"), candidate, directory, config.budget("review"),
                            model=config.models.get("codex"), effort=config.efforts.get("codex"),
                            read_dirs=(config.root,), delivery_sha256=binding, review_deadline=deadline)
    first = run(request)
    if validate_answer("review", first.answer) or first.answer["status"] != "INCOMPLETE":
        return first.answer, first.model, None
    try:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise EngineTimeout("Codex source review deadline exhausted before continuation")
        progress = json.dumps(first.answer, ensure_ascii=True).replace("<", r"\u003c")
        final = run(dataclasses.replace(request, timeout=remaining, review_progress=progress))
        problems = validate_answer("review", final.answer)
        if problems:
            raise EngineError("Invalid continuation answer: " + "; ".join(problems))
    except (VitrError, OSError, ValueError) as error:
        # The failed attempt has no decision authority. Keep the validated assessment
        # and the failure together so whole and split results retain its evidence.
        return first.answer, first.model, error
    return _continued_assessment(first.answer, final.answer), final.model, None


def review(config: Config, path: Path, commit: str = "HEAD", request: str = "",
           engine: str | None = None, context: str = "implementation") -> dict[str, Any]:
    """Review from the command line: assemble, then fresh agent-CLI sessions answer."""
    store = records.Store(config)
    try:
        require(config, context, "model")
        name = _engine_name(config, engine)
    except VitrError as error:
        return _open_failure(store, "review", context, error)
    timing = _Timing()
    assembled = assemble_review(config, path, commit, request, context, engine=name)
    timing.phase("assemble")
    # The seed check assembly established; every later failure of this call carries it.
    evidence = result_seed_evidence(assembled)
    try:
        return _review_assembled(config, store, assembled, name, timing, evidence)
    except (VitrError, OSError, ValueError) as error:
        raise carry_seed_evidence(error, evidence, assembled.get("run"))


def _review_assembled(config: Config, store, assembled: dict[str, Any], name: str, timing: _Timing,
                      evidence: dict[str, Any]) -> dict[str, Any]:
    if assembled["status"] != "AWAITING_REVIEWER":
        return timing.record(store, assembled)
    run_id = assembled["run"]
    pending = read_json(store.run_dir(run_id) / "pending.json")
    cohorts = {entry["name"]: entry["paths"] for entry in pending["inputs"]["cohorts"]}
    split = pending["inputs"]["split"]
    prompts = {entry["cohort"]: entry["prompt"] for entry in assembled["prompts"]}
    run_dir = store.run_dir(run_id)
    candidate_dir = run_dir / "candidate"

    def assess(cohort: str | None) -> dict[str, Any]:
        directory = run_dir if cohort is None else run_dir / "cohorts" / cohort
        started = time.monotonic()
        try:
            directory.mkdir(parents=True, exist_ok=True)
            binding = _delivery_binding(pending, cohort)
            if name == "codex":
                answer, model, failure = _codex_review(config, prompts[cohort], directory, candidate_dir, binding, started)
                if failure is not None:
                    status = "INCOMPLETE" if isinstance(failure, EngineTimeout) else "ERROR"
                    return {"status": status, "message": "After initial/answer.json: " + str(failure),
                            "answer": answer, "model": model, "missing": answer["missing"],
                            "reviewer_seconds": round(time.monotonic() - started, 3)}
            else:
                answer, model = _run_engine(config, "review", name, prompts[cohort], directory, cwd=candidate_dir,
                                            delivery_sha256=binding)
        except EngineTimeout as error:
            return {"status": "INCOMPLETE", "message": str(error), "model": None,
                    "reviewer_seconds": round(time.monotonic() - started, 3)}
        except (VitrError, OSError, ValueError) as error:
            return {"status": "ERROR", "message": str(error), "model": None,
                    "reviewer_seconds": round(time.monotonic() - started, 3)}
        seconds = round(time.monotonic() - started, 3)
        # A malformed answer, even one that is not an object, goes to schema
        # validation, which keeps the run open for a corrected answer.
        if not isinstance(answer, dict):
            return {"status": None, "answer": answer, "model": model, "missing": None, "reviewer_seconds": seconds}
        if name == "codex":
            status = "INCOMPLETE" if answer.get("missing") else answer.get("status")
            return {"status": status, "answer": answer, "model": model, "missing": answer.get("missing"),
                    "reviewer_seconds": seconds}
        answer, coverage_gap = _decided(answer)
        return {"status": answer.get("status"), "answer": answer, "model": model, "missing": None,
                "coverage_gap": coverage_gap, "reviewer_seconds": seconds}

    try:
        if split:
            with ThreadPoolExecutor(max_workers=min(len(cohorts), config.cohort_workers or len(cohorts))) as pool:
                outcomes = dict(zip(cohorts, pool.map(assess, cohorts)))
        else:
            outcomes = {None: assess(None)}
        timing.phase("reviewer")
        cohort_seconds = {cohort or "": outcome.get("reviewer_seconds") for cohort, outcome in outcomes.items()}
        result = complete_review(config, run_id, outcomes)
        timing.phase("complete")
        timing.phases[-2]["cohorts"] = cohort_seconds
    except VitrError as error:
        result = _cli_failure(store, "review", run_id, name, error)
    except (OSError, ValueError) as error:
        result = _cli_failure(store, "review", run_id, name, VitrError(str(error)))
    if "seed_findings" not in result:
        # Vitr's own seed attribute check was established at assembly, whatever the reviewer did.
        result.update(evidence)
    return timing.record(store, result)


# status and reindex -----------------------------------------------------

def _index_status(config: Config) -> dict[str, Any]:
    """Each configured index's live record with `fresh`, or None before its first build."""
    out = {}
    for name, index in config.indexes.items():
        record = indexes.read_current(config, name)
        if record is None:
            out[name] = None
            continue
        current = corpus.digest(corpus.documents(config, index.sources))
        out[name] = {**record, "fresh": indexes.compatible(record, index) and record["sources_sha256"] == current}
    return out


def _draft_accounting(runs: list[dict[str, Any]]) -> dict[str, int]:
    """Propose runs whose drafted specification Vitr refused: corrected in the run, refusals that
    remained after correction, refusals recorded without a correction (MCP completion), and
    corrections whose reviewer call failed."""
    corrections = [r["draft_correction"] for r in runs if isinstance(r.get("draft_correction"), dict)]
    return {"corrected": sum(1 for c in corrections if c.get("corrected") and not c.get("remaining")),
            "remaining": sum(1 for c in corrections if c.get("corrected") and c.get("remaining")),
            "uncorrected": sum(1 for c in corrections if not c.get("corrected") and "error" not in c),
            "failed": sum(1 for c in corrections if not c.get("corrected") and "error" in c)}


def _timing_summary(runs: list[dict[str, Any]]) -> dict[str, Any]:
    """Median round trip and median phase seconds of each model step's timed calls."""
    import statistics
    summary = {}
    for step in MODEL_STEPS:
        timed = [r["timing"] for r in runs if r.get("step") == step and isinstance(r.get("timing"), dict)
                 and isinstance(r["timing"].get("round_trip_seconds"), (int, float))]
        if not timed:
            continue
        phases: dict[str, list[float]] = {}
        for timing in timed:
            per_run: dict[str, float] = {}
            for item in timing.get("phases", []):
                per_run[item["phase"]] = per_run.get(item["phase"], 0.0) + item["seconds"]
            for name, seconds in per_run.items():
                phases.setdefault(name, []).append(seconds)
        summary[step] = {"runs": len(timed),
                         "median_round_trip_seconds": round(statistics.median(t["round_trip_seconds"] for t in timed), 3),
                         "median_phase_seconds": {name: round(statistics.median(values), 3)
                                                  for name, values in phases.items()}}
    return summary


def status(config: Config) -> dict[str, Any]:
    try:
        store = records.Store(config)
        index_status = _index_status(config)
    except (VitrError, OSError, ValueError) as error:
        return failure("status", "deterministic", error)
    all_series = store.all_series()
    series_out = []
    first_pass = 0
    for series in all_series:
        rounds = series["rounds"]
        if rounds and not _unsettled(rounds[0]):
            first_pass += 1
        findings = list(series["findings"].values())
        series_out.append({
            "spec": series["spec"], "rounds": len(rounds),
            "last_verdict": rounds[-1]["verdict"] if rounds else None,
            "last_commit": rounds[-1]["commit"] if rounds else None,
            "open_findings": [{k: f[k] for k in ("id", "risk", "summary", "origin")} for f in findings if f["state"] == "open"],
            "missed": sum(1 for f in findings if f["origin"] == "missed")
                      + sum(len(f.get("revisions", [])) for f in findings),
            "unclassified": sum(1 for f in findings if f["origin"] == "unclassified")})
    runs = store.runs()
    return {"step": "status", "class": "deterministic", "status": "COMPLETE", "verdict": None,
            "series": series_out, "repeats": store.repeats(),
            "quality": {"series": len(all_series), "first_pass_approved": first_pass,
                        "repeats": len(store.repeats()),
                        "missed_findings": sum(s["missed"] for s in series_out),
                        "unclassified_findings": sum(s["unclassified"] for s in series_out),
                        "runs": {step: sum(1 for r in runs if r.get("step") == step) for step in MODEL_STEPS},
                        "incomplete_or_error": sum(1 for r in runs if r.get("status") in ("INCOMPLETE", "ERROR")),
                        "draft_corrections": _draft_accounting(runs),
                        "timing": _timing_summary(runs)},
            "indexes": index_status}


RUN = "$run"


def _message(error: BaseException) -> str:
    return str(error) if isinstance(error, VitrError) else f"{type(error).__name__}: {error}"


def _selected(config: Config, selection: list[str] | None) -> list[str]:
    if selection is None:
        return list(config.indexes)
    if not isinstance(selection, (list, tuple)) or not all(isinstance(n, str) for n in selection):
        raise VitrError("The indexes to rebuild must be a list of index names")
    unknown = sorted({n for n in selection if n not in config.indexes})
    if unknown:
        raise VitrError(f"No configured index named {', '.join(unknown)}; [corpus.indexes] configures "
                        f"{', '.join(config.indexes) or 'none'}")
    return sorted(set(selection))


def _chunks(counts: Any, kind: str) -> int:
    if not isinstance(counts, dict) or set(counts) != {"chunks"} or not isinstance(counts["chunks"], int) \
            or isinstance(counts["chunks"], bool) or counts["chunks"] < 0:
        raise VitrError(f"The {kind} retriever's build returned {counts!r}; it must return exactly "
                        "{\"chunks\": n} with a non-negative integer n")
    return counts["chunks"]


def _rebuild(config: Config, name: str, result: dict[str, Any]) -> None:
    """Build index `name` fresh and publish it; on failure its live build stays as it was."""
    index = config.indexes[name]
    directory, previous = None, None
    try:
        try:
            previous = indexes.read_current(config, name)
        except VitrError:
            previous = None
        documents = corpus.documents(config, index.sources)
        build_id, directory = indexes.new_build(config, name)
        retriever = extensions.retriever(config, name)
        chunks = _chunks(retriever.build(documents, directory), index.kind)
        record = {"name": name, "id": build_id, "kind": index.kind, "sources": list(index.sources),
                  "sources_sha256": corpus.digest(documents), "documents": len(documents), "chunks": chunks,
                  "built": utc_now()}
        indexes.publish(config, name, record)
    except BaseException as error:
        kept = "; its live build is unchanged" if _has_live(config, name) else ""
        message = f"Rebuilding index {name} failed: {_message(error)}{kept}"
        if directory is not None:
            try:
                indexes.discard(directory)
            except OSError as cleanup:
                message += f"; removing the failed build {directory.name} also failed: {cleanup}"
        if not isinstance(error, Exception):
            raise
        result["errors"][name] = message
        return
    result["indexes"][name] = {**record, "replaced": previous["id"] if previous else None}
    try:
        indexes.remove_other_builds(config, name, build_id)
    except (VitrError, OSError) as error:
        result["errors"][name] = (f"Index {name} published build {build_id}, but removing its older builds "
                                  f"failed: {_message(error)}")


def _has_live(config: Config, name: str) -> bool:
    return (indexes.index_dir(config, name) / indexes.CURRENT).is_file()


def reindex(config: Config, selection: list[str] | None = None) -> dict[str, Any]:
    """Rebuild every configured index, or the selected ones, completely from the current sources."""
    result: dict[str, Any] = {"step": "reindex", "class": "deterministic", "status": "COMPLETE", "verdict": None,
                              "indexes": {}, "errors": {}}
    try:
        names = _selected(config, selection)
        indexes.managed(config)
        records.Store(config)
        with indexes.lock(config):
            for name in names:
                _rebuild(config, name, result)
            try:
                indexes.remove_unconfigured(config)
            except (VitrError, OSError) as error:
                result["errors"][RUN] = f"Removing the storage of unconfigured indexes failed: {_message(error)}"
    except (VitrError, OSError) as error:
        result["errors"][RUN] = _message(error)
    if result["errors"]:
        result["status"] = "ERROR"
    return result
