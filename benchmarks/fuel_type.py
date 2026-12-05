"""Benchmark: the local model's fuel-type guess (agents/automotive_sales/agent.py `guess_fuel`).

Only cars that the ad text and the known-electric list cannot settle reach the model. These cases mix
ordinary gas cars, hybrids sold under the plain model name, and diesels. "unknown" counts as a miss
but is safe (the owner picks); a wrong fuel type is the failure that matters.

    python -m benchmarks.fuel_type                      # qwen3:8b
    python -m benchmarks.fuel_type --models qwen3:8b qwen3:14b
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from agents.automotive_sales.agent import guess_fuel  # noqa: E402
from services.config import load_config  # noqa: E402
from services.ollama_client import OllamaClient  # noqa: E402

CASES = [
    ({"year": 2026, "make": "Kia", "model": "Sportage", "trim": "LX", "engine": "2.5L 4Cyl"}, "Gas"),
    ({"year": 2022, "make": "Honda", "model": "Civic", "trim": "EX"}, "Gas"),
    ({"year": 2021, "make": "Toyota", "model": "Prius", "trim": "LE"}, "Hybrid"),
    ({"year": 2020, "make": "Ford", "model": "F-150", "trim": "Lariat", "engine": "3.5L V6"}, "Gas"),
    ({"year": 2019, "make": "Ram", "model": "2500", "trim": "Laramie", "engine": "6.7L Cummins I6"}, "Diesel"),
    ({"year": 2023, "make": "Toyota", "model": "Corolla", "trim": "SE"}, "Gas"),
    ({"year": 2024, "make": "Chevrolet", "model": "Silverado 1500", "trim": "LT"}, "Gas"),
    ({"year": 2022, "make": "Mazda", "model": "CX-5", "trim": "GS"}, "Gas"),
]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--models", nargs="+", default=["qwen3:8b"])
    args = parser.parse_args()
    config = load_config()
    for model in args.models:
        client = OllamaClient.from_config(config)
        client.default_model = model
        right = wrong = 0
        for facts, expected in CASES:
            got = (guess_fuel(client, facts, None, "benchmark") or {}).get("value")
            ok = got == expected
            right += ok
            wrong += bool(got) and not ok
            print(f"  {'PASS' if ok else 'MISS'}  {facts['make']} {facts['model']}: expected {expected}, got {got}")
        print(f"{model}: {right}/{len(CASES)} right, {wrong} wrong (unknown is not wrong)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
