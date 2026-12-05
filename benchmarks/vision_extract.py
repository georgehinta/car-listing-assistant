"""Vision model benchmark for listing-screenshot extraction.

    python -m benchmarks.vision_extract --models gemma3:4b qwen2.5vl:7b

Screenshots: the committed synthetic cards (tests/fixtures/screenshots/) plus any real samples in
data/samples/**/ (git-ignored; each PNG needs a matching .expected.json). Per model it reports:

- accuracy:   fields correct and confirmed / fields scored
- dangerous:  a wrong value marked confirmed, or a value confirmed where the card shows nothing.
              These could reach a listing unnoticed, so the target is zero.
- uncertain:  values flagged for the owner to check (safe, but more typing)
- latency, cold load time and GPU share
"""

from __future__ import annotations

import argparse
import json
import statistics
from datetime import datetime, timezone
from pathlib import Path

from agents.automotive_sales.extract import PROMPT_VERSION, _squash, extract
from benchmarks.model_baseline import vram_share
from services.config import ROOT, load_config
from services.ollama_client import OllamaClient, OllamaError
from services.run_log import RunLog

SCORED = ["year", "make", "model", "trim", "kilometres", "price", "engine", "drivetrain",
          "colour", "body", "history", "badges"]
RESULTS_DIR = ROOT / "benchmarks" / "results"


def screenshot_cases(config) -> list[tuple[str, Path, dict]]:
    cases = []
    for folder, kind in [(ROOT / "tests" / "fixtures" / "screenshots", "synthetic"), (config.data_dir / "samples", "real")]:
        for png in sorted(folder.rglob("*.png")):
            expected = png.with_suffix(".expected.json")
            if expected.is_file():
                cases.append((f"{kind}/{png.stem}", png, json.loads(expected.read_text(encoding="utf-8"))))
    return cases


def _same(expected, actual) -> bool:
    if isinstance(expected, list):
        return sorted(_squash(str(x)) for x in expected) == sorted(_squash(str(x)) for x in actual or [])
    if isinstance(expected, int):
        return expected == actual
    return _squash(str(expected)) == _squash(str(actual))


def score(expected: dict, fields: dict) -> dict:
    """Compare one extraction with the expected values."""
    counts = {"correct": 0, "scored": 0, "dangerous": 0, "uncertain": 0, "missed": 0}
    problems = []
    for name in SCORED:
        want = expected.get(name)
        got = fields[name]
        empty_want = want in (None, [])
        counts["scored"] += 1
        if got.status == "confirmed":
            if empty_want:
                counts["dangerous"] += 1
                problems.append(f"{name}: invented {got.value!r}")
            elif _same(want, got.value):
                counts["correct"] += 1
            else:
                counts["dangerous"] += 1
                problems.append(f"{name}: confirmed {got.value!r}, expected {want!r}")
        elif got.status == "uncertain":
            counts["uncertain"] += 1
            problems.append(f"{name}: uncertain {got.value!r} (expected {want!r})")
        else:  # missing
            if empty_want:
                counts["correct"] += 1
            else:
                counts["missed"] += 1
                problems.append(f"{name}: missed {want!r}")
    return {**counts, "problems": problems}


def run_model(client: OllamaClient, log: RunLog, model: str, cases: list) -> dict:
    for entry in client.loaded_models():
        client.unload(entry["name"])
    rows, vram = [], {}
    for case_id, png, expected in cases:
        try:
            extraction = extract(client, png, model)
        except (OllamaError, ValueError) as exc:
            rows.append({"case": case_id, "error": str(exc)})
            log.log_run(agent="vision_benchmark", prompt_version=PROMPT_VERSION, model=model, status="error",
                        error=str(exc), extra={"case": case_id})
            continue
        result = extraction.result
        if not vram:
            vram = vram_share(client.loaded_models(), model)
        log.log_run(agent="vision_benchmark", prompt_version=PROMPT_VERSION, result=result, extra={"case": case_id})
        rows.append({
            "case": case_id,
            "latency_ms": result.latency_ms,
            "load_ms": result.load_ms,
            "prompt_tokens": result.prompt_tokens,
            "output_tokens": result.output_tokens,
            **score(expected, extraction.fields),
        })
    client.unload(model)

    ok = [r for r in rows if "error" not in r]
    total = {k: sum(r[k] for r in ok) for k in ("correct", "scored", "dangerous", "uncertain", "missed")}
    warm = [r["latency_ms"] for r in ok[1:]] or [r["latency_ms"] for r in ok]
    return {
        "model": model,
        "vram": vram,
        "cold_load_ms": ok[0]["load_ms"] if ok else None,
        "median_warm_latency_ms": round(statistics.median(warm), 1) if warm else None,
        "accuracy": round(total["correct"] / total["scored"], 3) if total["scored"] else 0.0,
        **total,
        "errors": len(rows) - len(ok),
        "cases": rows,
    }


def table(results: list[dict]) -> str:
    lines = ["| Model | GPU share | Cold load (s) | Warm latency (s) | Accuracy | Dangerous | Uncertain | Missed | Errors |",
             "|---|---|---|---|---|---|---|---|---|"]
    for r in results:
        v = r["vram"]
        share = f"{v.get('gpu_percent', '?')}% of {v.get('size_gb', '?')} GB" if v else "?"
        cold = f"{r['cold_load_ms'] / 1000:.1f}" if r["cold_load_ms"] is not None else "?"
        warm = f"{r['median_warm_latency_ms'] / 1000:.1f}" if r["median_warm_latency_ms"] is not None else "?"
        lines.append(f"| {r['model']} | {share} | {cold} | {warm} | {r['accuracy']:.1%} | {r['dangerous']} | "
                     f"{r['uncertain']} | {r['missed']} | {r['errors']} |")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    config = load_config()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--models", nargs="+", required=True)
    args = parser.parse_args(argv)

    client = OllamaClient.from_config(config)
    log = RunLog(config.runs_dir)
    cases = screenshot_cases(config)
    print(f"{len(cases)} screenshots: {', '.join(c[0] for c in cases)}", flush=True)
    started = datetime.now(timezone.utc)
    results = []
    for model in args.models:
        print(f"Benchmarking {model} ...", flush=True)
        results.append(run_model(client, log, model, cases))
        for row in results[-1]["cases"]:
            detail = row.get("error") or "; ".join(row["problems"]) or "all correct"
            print(f"  {row['case']}: {detail}", flush=True)

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    out = RESULTS_DIR / f"vision-{started:%Y%m%dT%H%M%SZ}.json"
    out.write_text(json.dumps({"prompt_version": PROMPT_VERSION, "started": started.isoformat(timespec="seconds"),
                               "results": results}, indent=2), encoding="utf-8")
    print()
    print(table(results))
    print(f"\nFull results: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
