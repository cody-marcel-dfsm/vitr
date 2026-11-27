"""Run records, review series and the quality record under `.vitr/`."""

from __future__ import annotations

import secrets
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .canonical import read_json, sha256, utc_now, write_json
from .config import Config

REPEAT_CAUSES = ("recommendation_defect", "implementation_deviation", "incomplete",
                 "environment_failure", "undetermined")


def new_run_id() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-") + secrets.token_hex(3)


class Store:
    def __init__(self, config: Config):
        self.root = config.state
        self.root.mkdir(parents=True, exist_ok=True)
        ignore = self.root / ".gitignore"
        if not ignore.exists():
            ignore.write_text("*\n", encoding="utf-8")

    # Runs ---------------------------------------------------------------

    def run_dir(self, run_id: str) -> Path:
        path = self.root / "runs" / run_id
        path.mkdir(parents=True, exist_ok=True)
        return path

    def save_run(self, record: dict[str, Any]) -> None:
        write_json(self.root / "runs" / record["run"] / "run.json", record)

    def runs(self, step: str | None = None) -> list[dict[str, Any]]:
        out = []
        for path in sorted((self.root / "runs").glob("*/run.json")):
            record = read_json(path)
            if step is None or record.get("step") == step:
                out.append(record)
        return out

    # Repeats ------------------------------------------------------------

    def earlier(self, request_sha256: str, code_sha256: str) -> tuple[list[dict], list[dict]]:
        """Earlier review attempts with the same identity, and related ones on the same code."""
        same, related = [], []
        for record in self.runs("review"):
            if record.get("request_sha256") == request_sha256:
                same.append(record)
            elif record.get("code_sha256") == code_sha256:
                related.append(record)
        return same, related

    def record_repeat(self, run_id: str, earlier: list[dict[str, Any]], cause: str) -> dict[str, Any]:
        event = {
            "event": sha256(run_id, "repeat")[:12],
            "run": run_id,
            "earlier": [record["run"] for record in earlier],
            "cause": cause,
            "time": utc_now(),
        }
        write_json(self.root / "repeats" / f"{event['event']}.json", event)
        return event

    def repeats(self) -> list[dict[str, Any]]:
        return [read_json(p) for p in sorted((self.root / "repeats").glob("*.json"))]

    # Review series ------------------------------------------------------

    def series_path(self, spec_seal: str) -> Path:
        return self.root / "series" / f"{spec_seal}.json"

    def series(self, spec_seal: str) -> dict[str, Any]:
        path = self.series_path(spec_seal)
        if path.exists():
            return read_json(path)
        return {"spec": spec_seal, "rounds": [], "findings": {}, "next_finding": 1}

    def save_series(self, series: dict[str, Any]) -> None:
        write_json(self.series_path(series["spec"]), series)

    def all_series(self) -> list[dict[str, Any]]:
        return [read_json(p) for p in sorted((self.root / "series").glob("*.json"))]

    # Tests and receipts -------------------------------------------------

    def save_test(self, result: dict[str, Any]) -> Path:
        path = self.root / "tests" / f"{result['spec']}-{result['code_sha256']}.json"
        write_json(path, result)
        return path

    def test_result(self, spec_seal: str, code_sha256: str) -> dict[str, Any] | None:
        path = self.root / "tests" / f"{spec_seal}-{code_sha256}.json"
        return read_json(path) if path.exists() else None

    def save_receipt(self, receipt: dict[str, Any]) -> Path:
        path = self.root / "receipts" / f"{receipt['request_sha256']}.json"
        write_json(path, receipt)
        return path


def initial_cause(earlier: list[dict[str, Any]]) -> str:
    """Cause known from the earlier attempts alone; the rest waits for evidence."""
    last = earlier[-1]
    if last.get("status") == "INCOMPLETE":
        return "incomplete"
    if last.get("status") == "ERROR":
        return "environment_failure"
    return "undetermined"
