"""Append-only JSONL run log. Standard library only.

One file per UTC day in `<DATA_DIR>/runs/YYYY-MM-DD.jsonl` (git-ignored). Two event types:

- "run":      one model call by an agent (model, prompt version, tokens, latency, status)
- "approval": the human decision on a run's draft, linked by run_id

Approvals are separate events because they happen later, often in another
process (n8n). Nothing is rewritten; readers join the events by run_id.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from services.ollama_client import ChatResult

APPROVAL_DECISIONS = {"approved", "edited", "rejected"}


def _now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class RunLog:
    runs_dir: Path

    def _path_for(self, moment: datetime) -> Path:
        return self.runs_dir / f"{moment:%Y-%m-%d}.jsonl"

    def _append(self, record: dict[str, Any]) -> dict[str, Any]:
        moment = _now()
        record = {"ts": moment.isoformat(timespec="milliseconds"), **record}
        path = self._path_for(moment)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
        return record

    def log_run(
        self,
        *,
        agent: str,
        prompt_version: str,
        result: ChatResult | None = None,
        model: str | None = None,
        status: str = "ok",
        error: str | None = None,
        approval: str = "pending",
        run_id: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> str:
        """Record one model call and return its run_id. Pass `result`, or `model` and `error` for a failed call."""
        if result is None and model is None:
            raise ValueError("log_run needs a ChatResult or a model name")
        run_id = run_id or uuid.uuid4().hex
        record: dict[str, Any] = {
            "event": "run",
            "run_id": run_id,
            "agent": agent,
            "prompt_version": prompt_version,
            "model": result.model if result else model,
            "status": status,
            "approval": approval,
        }
        if result is not None:
            record.update(
                prompt_tokens=result.prompt_tokens,
                output_tokens=result.output_tokens,
                latency_ms=result.latency_ms,
                load_ms=result.load_ms,
                output_tokens_per_second=result.output_tokens_per_second,
                done_reason=result.done_reason,
            )
        if error:
            record["error"] = error
        if extra:
            record["extra"] = extra
        self._append(record)
        return run_id

    def log_approval(self, run_id: str, decision: str, *, reviewer: str | None = None, note: str | None = None) -> None:
        """Record the human decision for a run: approved, edited, or rejected."""
        if decision not in APPROVAL_DECISIONS:
            raise ValueError(f"decision must be one of {sorted(APPROVAL_DECISIONS)}, got {decision!r}")
        record: dict[str, Any] = {"event": "approval", "run_id": run_id, "decision": decision}
        if reviewer:
            record["reviewer"] = reviewer
        if note:
            record["note"] = note
        self._append(record)

    def read(self) -> Iterator[dict[str, Any]]:
        """Yield every event in date order. Lines that fail to parse are skipped."""
        if not self.runs_dir.is_dir():
            return
        for path in sorted(self.runs_dir.glob("*.jsonl")):
            with path.open(encoding="utf-8") as handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        yield json.loads(line)
                    except json.JSONDecodeError:
                        continue

    def runs_with_decisions(self) -> list[dict[str, Any]]:
        """Run events with `approval` set to the latest decision logged for them."""
        runs: dict[str, dict[str, Any]] = {}
        decisions: dict[str, str] = {}
        for event in self.read():
            if event.get("event") == "run":
                runs[event["run_id"]] = event
            elif event.get("event") == "approval":
                decisions[event["run_id"]] = event["decision"]
        return [dict(run, approval=decisions.get(rid, run.get("approval"))) for rid, run in runs.items()]
