"""Baseline model benchmark: latency, tokens/sec and VRAM fit for each local model.

Run from the repository root (needs Ollama running):

    python -m benchmarks.model_baseline                    # both configured models, 3 warm runs
    python -m benchmarks.model_baseline --runs 5 --models qwen3:8b

For each model it unloads everything, makes one cold call (includes model load), then
N warm calls per prompt with fixed seed and temperature 0. It prints a Markdown table and
writes full results to benchmarks/results/ (git-ignored). Each call is also written to the
run log as agent "benchmark".
"""

from __future__ import annotations

import argparse
import json
import platform
import statistics
from datetime import datetime, timezone
from pathlib import Path

from services.config import ROOT, load_config
from services.ollama_client import ChatResult, OllamaClient
from services.run_log import RunLog

PROMPT_VERSION = "baseline-v1"
RESULTS_DIR = ROOT / "benchmarks" / "results"

# Representative of the planned workload: short prompt, small JSON answer.
PROMPTS = {
    "json_ack": {
        "system": None,
        "user": 'Reply with the JSON {"ok": true} and nothing else.',
        "max_output_tokens": 20,
    },
    "listing_fields": {
        "system": (
            "You write car listing copy. Use only facts from the input. Return JSON with keys "
            '"tagline" (ALL CAPS, 2 to 4 words) and "description" (2 to 3 sentences).'
        ),
        "user": (
            "Year: 2026\nMake: Kia\nModel: Sportage\nTrim: LX\nKilometres: 11,162\n"
            "Engine: 2.5L 4-Cyl\nDrivetrain: AWD\nColour: Gray\n"
            "Carfax / ownership notes: One owner, no reported accidents"
        ),
        "max_output_tokens": 200,
    },
}

GENERATION_OPTIONS = {"temperature": 0, "seed": 42}


def _call(client: OllamaClient, model: str, prompt: dict) -> ChatResult:
    return client.chat(
        [{"role": "user", "content": prompt["user"]}],
        model=model,
        system=prompt["system"],
        format="json",
        max_output_tokens=prompt["max_output_tokens"],
        options=GENERATION_OPTIONS,
    )


def _metrics(result: ChatResult) -> dict:
    return {
        "latency_ms": result.latency_ms,
        "load_ms": result.load_ms,
        "prompt_tokens": result.prompt_tokens,
        "output_tokens": result.output_tokens,
        "prompt_tokens_per_second": result.prompt_tokens_per_second,
        "output_tokens_per_second": result.output_tokens_per_second,
        "done_reason": result.done_reason,
    }


def summarize(runs: list[dict]) -> dict:
    """Median of each numeric metric across warm runs."""
    keys = ["latency_ms", "prompt_tokens", "output_tokens", "prompt_tokens_per_second", "output_tokens_per_second"]
    return {key: round(statistics.median(run[key] for run in runs), 1) for key in keys} if runs else {}


def vram_share(loaded: list[dict], model: str) -> dict:
    """Bytes in VRAM vs total for `model` from /api/ps, as a percentage."""
    for entry in loaded:
        if entry.get("name") == model or entry.get("model") == model:
            size, in_vram = entry.get("size", 0), entry.get("size_vram", 0)
            return {
                "size_gb": round(size / 1e9, 2),
                "vram_gb": round(in_vram / 1e9, 2),
                "gpu_percent": round(100 * in_vram / size, 1) if size else 0.0,
                "context_length": entry.get("context_length"),
            }
    return {}


def benchmark_model(client: OllamaClient, log: RunLog | None, model: str, runs: int) -> dict:
    for entry in client.loaded_models():
        client.unload(entry["name"])

    first_prompt = next(iter(PROMPTS.values()))
    cold = _call(client, model, first_prompt)
    vram = vram_share(client.loaded_models(), model)
    if log:
        log.log_run(agent="benchmark", prompt_version=PROMPT_VERSION, result=cold, extra={"phase": "cold"})

    by_prompt = {}
    for name, prompt in PROMPTS.items():
        warm = []
        for _ in range(runs):
            result = _call(client, model, prompt)
            warm.append(_metrics(result))
            if log:
                log.log_run(
                    agent="benchmark", prompt_version=PROMPT_VERSION, result=result,
                    extra={"phase": "warm", "prompt": name},
                )
        by_prompt[name] = {"median": summarize(warm), "runs": warm, "sample_output": result.text}

    client.unload(model)
    return {"model": model, "cold": _metrics(cold), "vram": vram, "prompts": by_prompt}


def markdown_table(results: list[dict]) -> str:
    lines = [
        "| Model | GPU share | Cold load (s) | Prompt | Median latency (ms) | Output tok/s | Prompt tok/s | Output tokens |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for item in results:
        vram = item["vram"]
        share = f"{vram.get('gpu_percent', '?')}% of {vram.get('size_gb', '?')} GB" if vram else "?"
        for name, data in item["prompts"].items():
            m = data["median"]
            lines.append(
                f"| {item['model']} | {share} | {item['cold']['load_ms'] / 1000:.1f} | {name} | "
                f"{m['latency_ms']:.0f} | {m['output_tokens_per_second']:.1f} | "
                f"{m['prompt_tokens_per_second']:.1f} | {m['output_tokens']:.0f} |"
            )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    config = load_config()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--models", nargs="+", default=[config.default_model, config.large_model])
    parser.add_argument("--runs", type=int, default=3, help="warm runs per prompt (default 3)")
    parser.add_argument("--no-log", action="store_true", help="do not write to the run log")
    args = parser.parse_args(argv)

    client = OllamaClient.from_config(config)
    log = None if args.no_log else RunLog(config.runs_dir)
    started = datetime.now(timezone.utc)

    results = []
    for model in args.models:
        print(f"Benchmarking {model} ...", flush=True)
        results.append(benchmark_model(client, log, model, args.runs))

    report = {
        "prompt_version": PROMPT_VERSION,
        "started": started.isoformat(timespec="seconds"),
        "ollama_version": client.version(),
        "platform": platform.platform(),
        "warm_runs": args.runs,
        "options": GENERATION_OPTIONS,
        "results": results,
    }
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    out = RESULTS_DIR / f"baseline-{started:%Y%m%dT%H%M%SZ}.json"
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    print()
    print(markdown_table(results))
    print(f"\nFull results: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
