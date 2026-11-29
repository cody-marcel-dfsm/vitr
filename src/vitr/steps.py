"""Vitr's steps. The command line and the MCP server both call these and return the same JSON."""

from __future__ import annotations

import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from . import __version__, corpus, extensions, gitio, indexes, records, spec as specs
from .canonical import read_json, sha256, utc_now, write_json
from .config import Config, Policy
from .engines import EngineRequest
from .errors import (EXIT_APPROVED, EXIT_ERROR, EXIT_INCOMPLETE, EXIT_POLICY, EXIT_REJECTED,
                     EngineTimeout, PolicyError, VitrError)
from .prompt import Prompt, schema

DIFF_LIMIT = 200_000
MODEL_STEPS = ("ask", "propose", "review")


# Policy -----------------------------------------------------------------

def require(config: Config, context: str, determinism: str) -> Policy:
    policy = config.policy(context)
    if determinism not in policy.allow:
        raise PolicyError(f"The {context} policy does not allow {determinism} steps")
    return policy


def gates(policy: Policy, determinism: str, change_class: str | None) -> bool:
    if determinism not in policy.gate:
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
        return EXIT_INCOMPLETE if result.get("gate", True) else EXIT_APPROVED
    if result.get("verdict") == "REJECTED" and result.get("gate", True):
        return EXIT_REJECTED
    return EXIT_APPROVED


def failure(step: str, determinism: str, error: Exception) -> dict[str, Any]:
    status = "POLICY" if isinstance(error, PolicyError) else "INCOMPLETE" if isinstance(error, EngineTimeout) else "ERROR"
    return {"step": step, "class": determinism, "status": status, "verdict": None, "message": str(error)}


def _engine_name(config: Config, engine: str | None) -> str:
    name = engine or config.engines[0]
    if name not in config.engines:
        raise VitrError(f"Engine {name!r} is not listed in [reviewer] engines")
    return name


def _assess(config: Config, step: str, engine: str, prompt: Prompt, run_dir: Path,
            cwd: Path | None = None) -> tuple[dict[str, Any], str]:
    (run_dir / "prompt.md").write_text(prompt.text(), encoding="utf-8")
    run = extensions.engine(engine)
    answer = run(EngineRequest(
        prompt=prompt.text(), schema=schema(step), cwd=cwd or config.root, run_dir=run_dir,
        timeout=config.budget(step), model=config.models.get(engine),
        read_dirs=(config.root,) if cwd else ()))
    write_json(run_dir / "answer.json", answer.answer)
    return answer.answer, answer.model


def _project_checks(config: Config, step: str, data: dict[str, Any]) -> list[dict[str, Any]]:
    found = []
    for check in extensions.checks():
        for problem in check(config, step, data) or []:
            found.append({"id": None, "risk": "high", "summary": str(problem), "reproduction": "Project check",
                          "required_behavior": "The project check passes", "affected_paths": [],
                          "acceptance_checks": [f"`vitr {step}` reports no project-check finding"]})
    return found


# ask --------------------------------------------------------------------

def ask(config: Config, question: str, engine: str | None = None, context: str = "implementation") -> dict[str, Any]:
    store = records.Store(config)
    run_id = records.new_run_id()
    record = {"run": run_id, "step": "ask", "class": "model", "context": context, "time": utc_now(),
              "request_sha256": sha256("vitr-ask/1\0", question)}
    try:
        require(config, context, "model")
        name = _engine_name(config, engine)
        record["engine"] = name
        prompt = Prompt(config, "ask")
        prompt.corpus(config, corpus.gather(config, question))
        prompt.data("question", question)
        answer, model = _assess(config, "ask", name, prompt, store.run_dir(run_id))
        result = {"step": "ask", "class": "model", "status": answer["status"], "verdict": None,
                  "answer": answer["answer"], "references": answer["references"],
                  "missing": answer.get("missing"), "engine": name, "model": model}
    except VitrError as error:
        result = failure("ask", "model", error)
    result["run"] = run_id
    store.save_run({**record, **result})
    return result


# propose ----------------------------------------------------------------

def _number(series: dict[str, Any]) -> str:
    finding_id = f"F{series['next_finding']:03d}"
    series["next_finding"] += 1
    return finding_id


def propose(config: Config, proposal: str, engine: str | None = None, revise: Path | None = None,
            out: Path | None = None, context: str = "implementation") -> dict[str, Any]:
    store = records.Store(config)
    run_id = records.new_run_id()
    record = {"run": run_id, "step": "propose", "class": "model", "context": context, "time": utc_now(),
              "request_sha256": sha256("vitr-propose/1\0", proposal)}
    try:
        policy = require(config, context, "model")
        name = _engine_name(config, engine)
        record["engine"] = name
        if not proposal.strip():
            raise VitrError("The proposal is empty")
        base = gitio.resolve(config.root, "HEAD")
        replaced = read_json(revise) if revise else None
        knowledge = corpus.gather(config, proposal)
        prompt = Prompt(config, "propose")
        prompt.corpus(config, knowledge)
        prompt.data("project rules", {
            "change_classes": {n: {"tests": c.tests, "layers": list(c.layers)} for n, c in config.change_classes.items()},
            "test_layers": config.layers, "test_runner": config.runner,
            "protected_effects": list(config.protected_effects), "base": base})
        if replaced:
            prompt.data("specification being revised", replaced)
        prompt.data("proposal", proposal)
        answer, model = _assess(config, "propose", name, prompt, store.run_dir(run_id))
        stamp = {"vitr": __version__, "engine": name, "model": model, "time": utc_now()}
        result = {"step": "propose", "class": "model", "engine": name, "model": model,
                  "status": answer["status"], "verdict": None, "missing": answer.get("missing"),
                  "gate": gates(policy, "model", answer.get("change_class"))}
        if answer["status"] == "COMPLETE":
            counter = {"next_finding": 1}
            findings = [{**f, "id": _number(counter), "origin": "initial", "state": "open"}
                        for f in [*answer["findings"], *_project_checks(config, "propose", answer)]]
            blocked = any(f["risk"] == "high" for f in findings)
            result.update(verdict="REJECTED" if blocked else "APPROVED", findings=findings,
                          references=answer["references"])
            if not blocked:
                classifications = {k: answer["classifications"][k] for k in ("api_version", "protected_effects", "authentication")}
                if classifications["api_version"] == "change":
                    classifications["api_version_request"] = answer["classifications"].get("api_version_request")
                document = {"kind": specs.KIND, "title": answer["title"], "change_class": answer["change_class"],
                            "base": base, "scope": answer["scope"], "acceptance": answer["acceptance"],
                            "tests": answer["tests"], "data_types": answer["data_types"], "findings": findings,
                            "classifications": classifications, "references": answer["references"],
                            "verdict": "APPROVED", "stamp": stamp}
                if replaced:
                    document["replaces"] = replaced.get("seal")
                document = specs.sealed(document)
                problems = specs.verify(document, config)
                problems += specs.privacy_problems(document, knowledge.private_texts())
                if problems:
                    write_json(store.run_dir(run_id) / "unsealed-spec.json", document)
                    result.update(status="INCOMPLETE", verdict=None, missing="; ".join(problems))
                else:
                    path = out or specs.default_path(config, document["title"])
                    write_json(path, document)
                    result.update(spec=str(path), seal=document["seal"])
    except VitrError as error:
        result = failure("propose", "model", error)
    result["run"] = run_id
    store.save_run({**record, **result})
    return result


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


def _dirty_code(config: Config) -> list[str]:
    pathspecs = [f":(glob){glob}" for glob in config.code_include]
    status = gitio.git(config.root, "status", "--porcelain=v1", "--untracked-files=all", "--", *pathspecs)
    paths = [line[3:] for line in status.splitlines() if line]
    return [p for p in paths if not gitio.matches(p, config.code_exclude)]


def test(config: Config, path: Path, context: str = "implementation") -> dict[str, Any]:
    try:
        require(config, context, "deterministic")
        document = read_json(path)
        problems = specs.verify(document, config)
        if problems:
            raise VitrError("The specification is not valid: " + "; ".join(problems))
        dirty = _dirty_code(config)
        if dirty:
            raise VitrError("Commit the code before testing; uncommitted code paths: " + ", ".join(dirty[:10]))
        if not config.runner:
            raise VitrError("[tests] runner is not set in vitr.toml")
        commit = gitio.resolve(config.root, "HEAD")
        code_sha = gitio.code_digest(_candidate_code(config, commit))
        runner = extensions.runner(config.runner)
        started = time.monotonic()
        outcomes = []
        for item in document["tests"]:
            outcome = runner(config, item["target"])
            outcomes.append({"id": item["id"], "target": item["target"], **outcome})
        passed = all(o["outcome"] == "passed" for o in outcomes)
        result = {"step": "test", "class": "deterministic", "status": "COMPLETE",
                  "verdict": "APPROVED" if passed else "REJECTED", "spec": document["seal"],
                  "commit": commit, "code_sha256": code_sha, "tests": outcomes,
                  "seconds": round(time.monotonic() - started, 3), "time": utc_now(), "context": context}
        records.Store(config).save_test(result)
        return result
    except (VitrError, OSError, ValueError) as error:
        return failure("test", "deterministic", error)


# check ------------------------------------------------------------------

def check(config: Config, base: str, context: str = "implementation") -> dict[str, Any]:
    """The build's gate over a range: code changed from `base` to HEAD needs a changed
    specification, and every changed specification must verify and pass its tests."""
    try:
        require(config, context, "deterministic")
        base = gitio.resolve(config.root, base)
        commit = gitio.resolve(config.root, "HEAD")
        before, after = gitio.tree(config.root, base), gitio.tree(config.root, commit)
        changed = sorted(p for p in set(before) | set(after) if before.get(p) != after.get(p))
        code_paths = [p for p in changed if gitio.matches(p, config.code_include)
                      and not gitio.matches(p, config.code_exclude)]
        directory = config.path(config.specs).resolve().relative_to(config.root.resolve()).as_posix()
        directory = "" if directory == "." else directory + "/"
        spec_paths = [p for p in changed if p in after and p.startswith(directory) and p.endswith(".json")]
        result = {"step": "check", "class": "deterministic", "status": "COMPLETE", "verdict": None,
                  "base": base, "commit": commit, "code_paths": code_paths, "specs": [], "problems": []}
        if code_paths and not spec_paths:
            result["problems"].append("code changed without a specification: " + ", ".join(code_paths))
        for relative in spec_paths:
            path = config.root / relative
            if not path.is_file() or path.read_bytes() != gitio.show(config.root, commit, relative):
                raise VitrError(f"{relative} differs from its content at HEAD; commit it before checking")
        for relative in spec_paths:
            try:
                document = read_json(config.root / relative)
            except ValueError as error:
                result["specs"].append({"path": relative, "seal": None,
                                        "problems": [f"not a readable JSON specification: {error}"], "test": None})
                continue
            problems = specs.verify(document, config)
            entry = {"path": relative, "seal": document.get("seal") if isinstance(document, dict) else None,
                     "problems": problems, "test": None}
            if not problems:
                outcome = test(config, config.root / relative, context)
                if outcome["status"] != "COMPLETE":
                    raise VitrError(f"The tests of {relative} did not complete: {outcome.get('message')}")
                entry["test"] = outcome["verdict"]
            result["specs"].append(entry)
        passed = not result["problems"] and all(not s["problems"] and s["test"] == "APPROVED" for s in result["specs"])
        result["verdict"] = "APPROVED" if passed else "REJECTED"
        return result
    except (VitrError, OSError, ValueError) as error:
        return failure("check", "deterministic", error)


# review -----------------------------------------------------------------

def review_identity(spec_seal: str, request: str, code_sha256: str) -> tuple[str, str]:
    """The review request text and its identity: the request with the candidate's code."""
    text = f"spec {spec_seal}\n{request.strip()}"
    return text, sha256("vitr-request/1\0", text, "\0", code_sha256)


def _summary(record: dict[str, Any]) -> dict[str, Any]:
    return {key: record.get(key) for key in ("run", "time", "status", "verdict", "message", "missing", "commit")} | {
        "findings": [{k: f.get(k) for k in ("id", "risk", "summary", "state")} for f in record.get("findings", [])]}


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
    combined = {
        "api_version": "change" if any(c["api_version"] == "change" for c in items) else "none",
        "protected_effects": list(dict.fromkeys(e for c in items for e in c["protected_effects"])),
        "authentication": "authentication" if any(c["authentication"] == "authentication" for c in items) else "none",
    }
    requests = [c.get("api_version_request") for c in items if c.get("api_version_request")]
    combined["api_version_request"] = "; ".join(dict.fromkeys(requests)) or None
    return combined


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


def _merge(config: Config, series: dict[str, Any], answer: dict[str, Any], changed: list[str],
           first_round: bool, run_id: str) -> None:
    """Fold the combined answer into the series' findings under stable ids."""
    reported = [*answer["findings"], *_project_checks(config, "review", answer)]
    reopened = {f.get("id") for f in reported
                if f.get("id") in series["findings"] and series["findings"][f["id"]]["state"] == "open"}
    for item in answer["resolved"]:
        finding = series["findings"].get(item["id"])
        if finding and finding["state"] == "open" and item["id"] not in reopened:
            finding.update(state="resolved", evidence=item["evidence"], resolved_in=run_id)
    for item in reported:
        if item.get("id") in reopened:
            series["findings"][item["id"]].update({k: v for k, v in item.items() if k != "id"})
            continue
        if first_round:
            origin = "initial"
        elif set(item["affected_paths"]) & set(changed):
            origin = "repair"
        else:
            origin = "missed"
        finding_id = _number(series)
        series["findings"][finding_id] = {**item, "id": finding_id, "origin": origin,
                                          "state": "open", "found_in": run_id}


def review(config: Config, path: Path, commit: str = "HEAD", request: str = "",
           engine: str | None = None, context: str = "implementation") -> dict[str, Any]:
    store = records.Store(config)
    run_id = records.new_run_id()
    record: dict[str, Any] = {"run": run_id, "step": "review", "class": "model", "context": context, "time": utc_now()}
    candidate_dir = None
    try:
        policy = require(config, context, "model")
        name = _engine_name(config, engine)
        record["engine"] = name
        document = read_json(path)
        problems = specs.verify(document, config)
        if problems:
            raise VitrError("The specification is not valid: " + "; ".join(problems))
        commit = gitio.resolve(config.root, commit)
        code = _candidate_code(config, commit)
        code_sha = gitio.code_digest(code)
        request_text, request_sha = review_identity(document["seal"], request, code_sha)
        record.update(commit=commit, code_sha256=code_sha, request_sha256=request_sha, spec=document["seal"])

        gate = gates(policy, "model", document["change_class"])
        if gate and "deterministic" in policy.require:
            tested = store.test_result(document["seal"], code_sha)
            if not tested or tested["verdict"] != "APPROVED":
                raise PolicyError(f"The {context} policy requires a passing `vitr test` for this code first")

        same, related = store.earlier(request_sha, code_sha)
        series = store.series(document["seal"])
        rounds = series["rounds"]
        if rounds:
            previous = rounds[-1]["code"]
            changed = sorted(p for p in set(code) | set(previous) if code.get(p) != previous.get(p))
        else:
            base_code = _candidate_code(config, document["base"])
            changed = sorted(p for p in set(code) | set(base_code) if code.get(p) != base_code.get(p))
        rejected_rounds = sum(1 for r in rounds if r["verdict"] == "REJECTED")
        open_findings = [f for f in series["findings"].values() if f["state"] == "open"]
        since = rounds[-1]["commit"] if rounds else document["base"]

        cohorts = {n: p for n, p in assign_cohorts(config, changed).items() if p}
        split = rejected_rounds < 2 and len(changed) > config.cohort_paths and len(cohorts) >= 2
        if not split:
            cohorts = {None: changed}

        knowledge = corpus.gather(config, document["title"] + "\n" + request)

        def build(cohort: str | None, paths: list[str]) -> Prompt:
            prompt = Prompt(config, "review")
            prompt.corpus(config, knowledge)
            prompt.data("specification", document)
            candidate = {"commit": commit, "round": len(rounds) + 1, "changed_code_paths": paths,
                         "unchanged_code_paths_carried_forward": len(code) - len([p for p in changed if p in code])}
            if cohort is not None:
                prompt.data("cohort", {"name": cohort, "instruction": "Review this cohort's changed paths and every "
                                       "open finding. Other cohorts review the remaining changed paths."})
                candidate["changed_code_paths_in_other_cohorts"] = len(changed) - len(paths)
            prompt.data("candidate", candidate)
            diff = gitio.diff(config.root, since, commit, paths)
            prompt.data("diff", diff if len(diff) <= DIFF_LIMIT else diff[:DIFF_LIMIT] + "\n[diff truncated; read the files]")
            if open_findings:
                prompt.data("open findings", open_findings)
            if same or related:
                prompt.data("earlier attempts at this request", {
                    "repeats": [_summary(r) for r in same], "related_on_same_code": [_summary(r) for r in related],
                    "instruction": "These attempts did not settle the request. Address why."})
            if rejected_rounds >= 2:
                prompt.data("repair plan required", "Two or more rounds were rejected. Before new findings, write "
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

        def assess(cohort: str | None) -> dict[str, Any]:
            directory = run_dir if cohort is None else run_dir / "cohorts" / cohort
            try:
                directory.mkdir(parents=True, exist_ok=True)
                answer, model = _assess(config, "review", name, prompts[cohort], directory, cwd=candidate_dir)
            except EngineTimeout as error:
                return {"status": "INCOMPLETE", "message": str(error), "model": None}
            except (VitrError, OSError, ValueError) as error:
                return {"status": "ERROR", "message": str(error), "model": None}
            return {"status": answer["status"], "answer": answer, "model": model, "missing": answer.get("missing")}

        if split:
            with ThreadPoolExecutor(max_workers=len(cohorts)) as pool:
                outcomes = dict(zip(cohorts, pool.map(assess, cohorts)))
        else:
            outcome = assess(None)
            if outcome["status"] == "ERROR":
                raise VitrError(outcome["message"])
            if outcome["status"] == "INCOMPLETE" and "answer" not in outcome:
                raise EngineTimeout(outcome["message"])
            outcomes = {None: outcome}

        models = list(dict.fromkeys(o["model"] for o in outcomes.values() if o["model"]))
        result = {"step": "review", "class": "model", "engine": name, "model": ", ".join(models) or None,
                  "gate": gate, "status": "COMPLETE", "verdict": None, "missing": None,
                  "spec": document["seal"], "commit": commit, "code_sha256": code_sha, "request_sha256": request_sha}
        if split:
            result["cohorts"] = [{"name": cohort, "changed_code_paths": cohorts[cohort], "status": o["status"],
                                  "engine": name, "model": o["model"]} for cohort, o in outcomes.items()]
        unfinished = [c for c, o in outcomes.items() if o["status"] != "COMPLETE"]
        if unfinished:
            failed = any(o["status"] == "ERROR" for o in outcomes.values())
            result.update(status="ERROR" if failed else "INCOMPLETE")
            if split:
                details = "; ".join(f"{c}: {outcomes[c].get('message') or outcomes[c].get('missing')}" for c in unfinished)
                result["message" if failed else "missing"] = f"Cohorts did not complete: {details}"
            else:
                result.update(missing=outcomes[None].get("missing"), summary=outcomes[None]["answer"].get("summary"))
        else:
            answer = combine([o["answer"] for o in outcomes.values()])
            _merge(config, series, answer, changed, not rounds, run_id)
            still_open = [f for f in series["findings"].values() if f["state"] == "open"]
            verdict = "REJECTED" if any(f["risk"] == "high" for f in still_open) else "APPROVED"
            references = answer["references"]
            result.update(verdict=verdict, findings=still_open, references=references,
                          classifications=answer["classifications"], repair_plan=answer.get("repair_plan"),
                          summary=answer.get("summary"))
            rounds.append({"run": run_id, "commit": commit, "code_sha256": code_sha, "code": code, "verdict": verdict})
            store.save_series(series)
            if verdict == "APPROVED":
                receipt = {"kind": "vitr-receipt/1", "spec": document["seal"], "commit": commit,
                           "code_sha256": code_sha, "request_sha256": request_sha, "context": context,
                           "decided_by": "model", "gate": gate, "engine": name, "model": result["model"],
                           "vitr": __version__, "time": utc_now(), "references": references,
                           "open_findings": [f["id"] for f in still_open]}
                if split:
                    receipt["cohorts"] = [{k: c[k] for k in ("name", "engine", "model")} for c in result["cohorts"]]
                result["receipt"] = str(store.save_receipt(receipt))
        if "repeat" in record:
            result["repeat"] = record["repeat"]
    except (VitrError, OSError, ValueError) as error:
        result = failure("review", "model", error)
    finally:
        if candidate_dir is not None:
            shutil.rmtree(candidate_dir, ignore_errors=True)
    result["run"] = run_id
    store.save_run({**record, **result})
    return result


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
        if rounds and rounds[0]["verdict"] == "APPROVED":
            first_pass += 1
        findings = list(series["findings"].values())
        series_out.append({
            "spec": series["spec"], "rounds": len(rounds),
            "last_verdict": rounds[-1]["verdict"] if rounds else None,
            "last_commit": rounds[-1]["commit"] if rounds else None,
            "open_findings": [{k: f[k] for k in ("id", "risk", "summary", "origin")} for f in findings if f["state"] == "open"],
            "missed": sum(1 for f in findings if f["origin"] == "missed")})
    runs = store.runs()
    return {"step": "status", "class": "deterministic", "status": "COMPLETE", "verdict": None,
            "series": series_out, "repeats": store.repeats(),
            "quality": {"series": len(all_series), "first_pass_approved": first_pass,
                        "repeats": len(store.repeats()),
                        "missed_findings": sum(s["missed"] for s in series_out),
                        "runs": {step: sum(1 for r in runs if r.get("step") == step) for step in MODEL_STEPS},
                        "incomplete_or_error": sum(1 for r in runs if r.get("status") in ("INCOMPLETE", "ERROR"))},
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
