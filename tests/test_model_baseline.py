"""Tests for the pure helpers in benchmarks.model_baseline (no Ollama needed)."""

import unittest

from benchmarks.model_baseline import markdown_table, summarize, vram_share


def run(latency, out_tps):
    return {
        "latency_ms": latency, "prompt_tokens": 20, "output_tokens": 10,
        "prompt_tokens_per_second": 500.0, "output_tokens_per_second": out_tps,
    }


class ModelBaselineHelpersTest(unittest.TestCase):
    def test_summarize_uses_median(self):
        median = summarize([run(100, 70), run(300, 10), run(200, 60)])
        self.assertEqual(median["latency_ms"], 200)
        self.assertEqual(median["output_tokens_per_second"], 60)
        self.assertEqual(summarize([]), {})

    def test_vram_share(self):
        loaded = [{"name": "qwen3:14b", "size": 10_000_000_000, "size_vram": 7_500_000_000, "context_length": 4096}]
        self.assertEqual(
            vram_share(loaded, "qwen3:14b"),
            {"size_gb": 10.0, "vram_gb": 7.5, "gpu_percent": 75.0, "context_length": 4096},
        )
        self.assertEqual(vram_share(loaded, "qwen3:8b"), {})

    def test_markdown_table_has_row_per_prompt(self):
        results = [{
            "model": "qwen3:8b",
            "cold": {"load_ms": 10500.0},
            "vram": {"gpu_percent": 100.0, "size_gb": 5.59},
            "prompts": {"a": {"median": summarize([run(100, 70)])}, "b": {"median": summarize([run(200, 60)])}},
        }]
        table = markdown_table(results).splitlines()
        self.assertEqual(len(table), 4)
        self.assertIn("| qwen3:8b | 100.0% of 5.59 GB | 10.5 | a | 100 | 70.0 |", table[2])


if __name__ == "__main__":
    unittest.main()
