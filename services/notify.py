"""Owner notifications through ntfy.sh (owner decision, 2026-11-17).

Only Tier 3 escalations, blocked tasks and loop halts are sent; routine progress stays in the
dashboard and `latest.md`. Each attention item is sent once per open episode. Messages carry ids,
titles and one-line reasons only, never code, diffs or file contents. The topic name works like a
password, so it lives in `.env` (MANAGER_NTFY_TOPIC) and is never logged.
"""

from __future__ import annotations

import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable

from services.store import append_jsonl, iso, read_json, write_json_atomic

Sender = Callable[[str, bytes, dict], int]
MAX_BODY = 600


def _http_send(url: str, body: bytes, headers: dict) -> int:
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    with urllib.request.urlopen(request, timeout=15) as response:   # noqa: S310 - fixed https server from settings
        return response.status


def _header(text: str) -> str:
    return text.encode("ascii", "replace").decode("ascii")[:200]


class Notifier:
    def __init__(self, server: str, topic: str | None, state_path: Path, log_path: Path, sender: Sender | None = None):
        self.url = f"{server.rstrip('/')}/{topic}" if topic else None
        self.state_path = state_path
        self.log_path = log_path
        self.sender = sender or _http_send

    @property
    def configured(self) -> bool:
        return self.url is not None

    def notify(self, key: str, title: str, message: str, *, priority: str = "high", tags: str = "warning") -> str:
        """Send once per key. Returns sent | duplicate | not_configured | failed."""
        state = read_json(self.state_path, {"sent": {}})
        if key in state["sent"]:
            return "duplicate"
        record = {"at": iso(), "key": key, "title": title}
        if not self.configured:
            outcome = "not_configured"
        else:
            try:
                status = self.sender(self.url, message[:MAX_BODY].encode("utf-8"),
                                     {"Title": _header(title), "Priority": priority, "Tags": tags})
                outcome = "sent" if 200 <= status < 300 else "failed"
            except (urllib.error.URLError, OSError, ValueError) as exc:
                outcome, record["error"] = "failed", type(exc).__name__
        record["outcome"] = outcome
        append_jsonl(self.log_path, record)
        if outcome == "sent":
            state["sent"][key] = record["at"]
            write_json_atomic(self.state_path, state)
        return outcome

    def forget(self, active_keys: set[str]) -> None:
        """Drop keys whose condition cleared, so a new episode notifies again."""
        state = read_json(self.state_path, {"sent": {}})
        kept = {k: v for k, v in state["sent"].items() if k in active_keys}
        if kept != state["sent"]:
            write_json_atomic(self.state_path, {"sent": kept})
