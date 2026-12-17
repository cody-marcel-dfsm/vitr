"""Rank alternative proposals for one problem.

Two ranking engines rank the same items against the same criteria:

- `reviewer` (the default): the configured reviewer engine answers the `rank` model step.
- `jev`: the operator's command named in `[ranking.jev] command` receives a Jev rank request as
  JSON on its standard input and writes the Jev rank result to its standard output. The command
  holds the operator's Jev access; Vitr passes, stores and prints no credentials and never
  reproduces the command's standard error.
"""

from __future__ import annotations

import json
import math
import os
import re
import signal
import subprocess
from typing import Any

from .config import Config
from .errors import ConfigError, VitrError

MIN_ITEMS, MAX_ITEMS = 2, 25
MAX_BRIEF_CHARACTERS = 8192
MAX_REQUEST_BYTES = 65536
# A command reports why it failed with one reason from this closed vocabulary, or `http_<status>`.
# Vitr reproduces no other command text, so command output never carries a credential into a
# result or a run record.
REASONS = ("access_unavailable", "unauthorized", "forbidden", "not_found", "rate_limited",
           "service_unavailable", "timeout", "invalid_request", "invalid_response", "unexpected_error")
HTTP_REASON = re.compile(r"http_[1-5][0-9][0-9]")


class RankingError(VitrError):
    """A ranking that could not complete: a refused input, a failed command or a malformed result."""


def items(proposals: list[tuple[str, str]]) -> list[dict[str, str]]:
    """The alternatives as ranked items: id `P1`..`Pn` in the order given, the source and the text."""
    if not MIN_ITEMS <= len(proposals) <= MAX_ITEMS:
        raise RankingError(f"Ranking takes {MIN_ITEMS} through {MAX_ITEMS} alternative proposals; "
                           f"{len(proposals)} were given")
    out = []
    for number, (source, text) in enumerate(proposals, 1):
        if not isinstance(text, str) or not text.strip():
            raise RankingError(f"Alternative {number} ({source}) is empty")
        out.append({"id": f"P{number}", "source": source, "text": text})
    return out


def engine_name(config: Config, ranker: str | None) -> str:
    """The ranking engine for one call: `ranker` when given, else `[ranking] engine`."""
    name = ranker or config.ranking.engine
    if name not in ("reviewer", "jev"):
        raise ConfigError(f"Ranking engine {name!r} is not one of reviewer, jev")
    if name == "jev" and not config.ranking.jev_command:
        raise ConfigError("Ranking with jev needs [ranking.jev] command in vitr.toml: the operator's command "
                          "that reaches Jev")
    return name


def brief(config: Config) -> str:
    return (f"Rank alternative proposals for one change to the project {config.name!r}. Each item is one "
            "complete proposal (problem, cause, recommended change) for the same problem. Prefer the proposal "
            "that best serves the project as its criteria describe.")


def jev_request(config: Config, ranked: list[dict[str, str]]) -> dict[str, Any]:
    """The Jev rank request: items with id and content, the configured criteria and a brief."""
    request = {"items": [{"id": item["id"], "content": item["text"]} for item in ranked],
               "criteria": [dict(criterion) for criterion in config.ranking.criteria],
               "brief": brief(config)[:MAX_BRIEF_CHARACTERS]}
    size = len(json.dumps(request, ensure_ascii=False).encode("utf-8"))
    if size > MAX_REQUEST_BYTES:
        raise RankingError(f"The Jev rank request is {size} UTF-8 bytes; Jev accepts at most {MAX_REQUEST_BYTES}. "
                           "Shorten the alternatives or rank fewer at once")
    return request


def run_jev(config: Config, request: dict[str, Any]) -> list[dict[str, Any]]:
    """Send `request` through the operator's Jev command and return its ranking, best first.

    The command runs in its own process group. When `[ranking.jev] timeout` passes, Vitr kills that
    whole group, reaps the command and returns at once without reading the pipes further, so the
    call stops within the timeout even when a process the command started still holds a pipe.
    """
    command = list(config.ranking.jev_command)
    timeout = config.ranking.jev_timeout
    try:
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, cwd=config.root, start_new_session=True)
    except OSError as error:
        raise RankingError(f"The Jev command could not start: {error.strerror or error}") from None
    try:
        stdout, _ = process.communicate(json.dumps(request).encode("utf-8"), timeout=timeout)
    except subprocess.TimeoutExpired:
        _stop(process)
        raise RankingError(f"The Jev command did not answer within {timeout} seconds") from None
    except BaseException:
        _stop(process)
        raise
    returncode = process.returncode
    reported = _reported_error(stdout)
    if returncode != 0:
        reason = f": {reported}" if reported else "; its standard error is not reproduced"
        raise RankingError(f"The Jev command exited with status {returncode}{reason}")
    if reported:
        raise RankingError(f"The Jev command reported: {reported}")
    try:
        result = json.loads(stdout)
    except ValueError:
        raise RankingError("The Jev command's output is not JSON") from None
    return jev_ranking(result, [item["id"] for item in request["items"]],
                       [criterion["id"] for criterion in request["criteria"]])


def _stop(process: subprocess.Popen) -> None:
    """Kill the command's process group, reap the command and close Vitr's pipe ends unread."""
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    process.wait()
    for pipe in (process.stdin, process.stdout, process.stderr):
        if pipe is not None:
            try:
                pipe.close()
            except OSError:
                pass


def _reported_error(stdout: bytes) -> str | None:
    """The reason in the `{"error": "<reason>"}` a failing command may write to its standard output.

    Only a reason from `REASONS` or `http_<status>` is reproduced; any other error text is withheld.
    """
    try:
        value = json.loads(stdout)
    except ValueError:
        return None
    if not isinstance(value, dict) or "error" not in value:
        return None
    reason = value["error"]
    if isinstance(reason, str) and (reason in REASONS or HTTP_REASON.fullmatch(reason)):
        return reason
    return "its reason is withheld because it is not one of Vitr's Jev reasons"


def _number(value: Any) -> bool:
    """A JSON number that is finite: any integer (never a boolean), or a finite float."""
    if isinstance(value, bool):
        return False
    return isinstance(value, int) or (isinstance(value, float) and math.isfinite(value))


def jev_ranking(result: Any, ids: list[str], criteria: list[str]) -> list[dict[str, Any]]:
    """Check a Jev rank result ranks every submitted id exactly once, with consecutive ranks.

    Each entry is projected to its id, rank, score and one finite score per configured criterion,
    so no other result content reaches a ranking or a run record.
    """
    entries = result.get("items") if isinstance(result, dict) else None
    if not isinstance(entries, list):
        raise RankingError("The Jev result has no items list")
    ranked = []
    for entry in entries:
        item = entry.get("item") if isinstance(entry, dict) else None
        rank = entry.get("rank") if isinstance(entry, dict) else None
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) \
                or not isinstance(rank, int) or isinstance(rank, bool):
            raise RankingError("Each Jev result item needs an integer rank and an item with a string id")
        score = entry.get("score")
        scores = entry.get("criterion_scores")
        if not _number(score) or not isinstance(scores, dict) \
                or not all(_number(scores.get(criterion)) for criterion in criteria):
            raise RankingError("Each Jev result item needs a finite score and a finite score for each configured "
                               f"criterion ({', '.join(criteria)})")
        ranked.append({"id": item["id"], "rank": rank, "score": score,
                       "criterion_scores": {criterion: scores[criterion] for criterion in criteria}})
    _check_permutation([entry["id"] for entry in ranked], ids, "The Jev result")
    ranked.sort(key=lambda entry: entry["rank"])
    if [entry["rank"] for entry in ranked] != list(range(1, len(ids) + 1)):
        raise RankingError("The Jev result's ranks are not consecutive from 1")
    return ranked


def reviewer_ranking(answer: dict[str, Any], ids: list[str]) -> list[dict[str, Any]]:
    """The reviewer's ranking, best first, after checking it ranks every id exactly once."""
    order = [entry["id"] for entry in answer["ranking"]]
    _check_permutation(order, ids, "The reviewer's ranking")
    return [{"id": entry["id"], "rank": number, "rationale": entry["rationale"]}
            for number, entry in enumerate(answer["ranking"], 1)]


def _check_permutation(order: list[Any], ids: list[str], what: str) -> None:
    if sorted(order) != sorted(ids) or len(set(order)) != len(order):
        named = [entry for entry in order if entry in ids]
        raise RankingError(f"{what} must rank each of {', '.join(ids)} exactly once; it ranked "
                           f"{len(order)} entries, of which {', '.join(named) or 'none'} are submitted ids")


def ranked(ranking: list[dict[str, Any]], alternatives: list[dict[str, str]]) -> list[dict[str, Any]]:
    """The ranking with each alternative's source added, best first."""
    sources = {item["id"]: item["source"] for item in alternatives}
    return [{**entry, "source": sources[entry["id"]]} for entry in ranking]
