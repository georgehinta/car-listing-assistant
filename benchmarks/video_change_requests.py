"""Benchmark: car video change requests on local Ollama.

Runs 14 typed requests against a synthetic video (a fictional car) and checks each answer after
`agents.car_video.changes.check_changes`: every expected edit present, no other field touched, and
requests the template cannot do (music, length) answered with no edits and a "not possible" note.
Use it to confirm the smallest model that passes (AGENTS.md rule 4).

    python -m benchmarks.video_change_requests                      # qwen3:8b
    python -m benchmarks.video_change_requests --models qwen3:8b qwen3:14b

Results are printed and appended to benchmarks/results/video_change_requests.jsonl (git-ignored).
Calls are not logged to the run log, because they are not real owner requests.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from agents.car_video import changes  # noqa: E402
from services.config import load_config  # noqa: E402
from services.ollama_client import OllamaClient, OllamaError  # noqa: E402

PHOTOS = {"photo_01.jpg": "front_three_quarter", "photo_02.jpg": "front", "photo_03.jpg": "side",
          "photo_04.jpg": "rear", "photo_05.jpg": "rear_three_quarter", "photo_06.jpg": "interior",
          "photo_07.jpg": "dashboard", "photo_08.jpg": "front_three_quarter"}
VIDEO = {
    "id": "20260101-000000-abcdef", "look": "showroom", "photos": list(PHOTOS), "photo_views": PHOTOS,
    "auto": {
        "hook.title": "2025 SAMPLE CROSSOVER", "hook.trim": "SPORT AWD", "hook.km": "24,500 KM",
        "drive.feature_1": "ALL-WHEEL DRIVE", "drive.feature_2": "SUNROOF", "history.line_1": "NO REPORTED ACCIDENTS",
        "history.line_2": "", "finance.kicker": "PAYMENTS AS LOW AS", "finance.amount": "$99", "finance.period": "",
        "finance.terms": "(OAC)", "finance.down": "$0 DOWN", "finance.note_1": "INTERNATIONAL LICENSE", "finance.note_2": "OR LOW CREDIT?",
        "finance.note_3": "NO PROBLEM.", "contact.who": "TEXT/CALL ALEX", "contact.phone": "555-010-0199",
        "contact.hours": "HOURS: 9AM TO 5PM",
    },
    "auto_slots": {"slot-1": "photo_01.jpg", "slot-2": "photo_02.jpg", "slot-3": "photo_03.jpg",
                   "slot-4": "photo_04.jpg", "slot-5": "photo_05.jpg", "slot-6": "photo_06.jpg",
                   "slot-7": "photo_07.jpg", "slot-8": "photo_07.jpg", "slot-9": "photo_08.jpg"},
    "overrides": {}, "slot_overrides": {},
}
# (request, accepted results: each a {field: value} of the complete edit set, expect "not possible")
CASES = [
    ("start with the side photo", {"slot-1": "photo_03.jpg"}, False),
    ("make the payment $89", {"finance.amount": "$89"}, False),
    ("use the red and white look", {"look": "red_white"}, False),
    ("remove the hours line", {"contact.hours": ""}, False),
    ("change the second feature to heated seats", {"drive.feature_2": "HEATED SEATS"}, False),
    ("add one owner to the history", [{"history.line_2": "ONE OWNER"},
                                      {"history.line_1": "ONE OWNER", "history.line_2": "NO REPORTED ACCIDENTS"}], False),
    ("say TEXT ALEX instead of TEXT/CALL ALEX", {"contact.who": "TEXT ALEX"}, False),
    ("end on the rear photo", [{"slot-9": "photo_04.jpg"}, {"slot-9": "photo_05.jpg"}], False),
    ("electric blue style and payment 75", {"look": "electric", "finance.amount": "$75"}, False),
    ("take out the down payment line", {"finance.down": ""}, False),
    ("show the payment as monthly", {"finance.period": "month"}, False),
    ("take off the OAC", {"finance.terms": ""}, False),
    ("add some music", {}, True),
    ("make the video 30 seconds long", {}, True),
]


def score(suggestion: changes.Suggestion, expected: dict, not_possible: bool) -> tuple[bool, str]:
    got = {c["field"]: c["new"] for c in suggestion.changes}
    if not_possible:
        ok = not got and bool(suggestion.not_possible)
        return ok, "" if ok else f"expected no edits and a note, got {got} / {suggestion.not_possible!r}"
    accepted = expected if isinstance(expected, list) else [expected]
    ok = got in accepted
    return ok, "" if ok else f"expected {accepted[0]}, got {got}"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--models", nargs="+", default=["qwen3:8b"])
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    client = OllamaClient.from_config(load_config())
    results_path = ROOT / "benchmarks" / "results" / "video_change_requests.jsonl"
    results_path.parent.mkdir(parents=True, exist_ok=True)

    for model in args.models:
        rows, latencies, prompt_tokens, output_tokens = [], [], [], []
        changes.suggest(client, VIDEO, CASES[0][0], model=model)   # warm-up: load the model
        for request, expected, not_possible in CASES:
            started = time.perf_counter()
            try:
                suggestion = changes.suggest(client, VIDEO, request, model=model)
                ok, why = score(suggestion, expected, not_possible)
            except (changes.ChangeError, OllamaError) as exc:
                ok, why = False, f"error: {exc}"
            latencies.append(round((time.perf_counter() - started) * 1000))
            rows.append({"request": request, "ok": ok, "why": why})
            print(f"  {'PASS' if ok else 'FAIL'}  {latencies[-1]:>5} ms  {request}  {why}")
        passed = sum(r["ok"] for r in rows)
        row = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "model": model,
               "prompt_version": changes.PROMPT_VERSION, "passed": passed, "cases": len(CASES),
               "median_latency_ms": statistics.median(latencies), "max_latency_ms": max(latencies), "rows": rows}
        print(f"{model}: {passed}/{len(CASES)} passed, median {row['median_latency_ms']} ms, max {row['max_latency_ms']} ms")
        with results_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
