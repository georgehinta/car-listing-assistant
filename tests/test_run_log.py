"""Tests for services.run_log."""

import json
import tempfile
import unittest
from pathlib import Path

from services.ollama_client import ChatResult
from services.run_log import RunLog


def make_result(**overrides):
    values = dict(
        model="qwen3:8b", text="{}", thinking="", done_reason="stop", prompt_tokens=27, output_tokens=6,
        latency_ms=250.0, total_ms=240.0, load_ms=5.0, prompt_eval_ms=100.0, eval_ms=100.0, raw={},
    )
    values.update(overrides)
    return ChatResult(**values)


class RunLogTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.log = RunLog(Path(self._tmp.name) / "runs")

    def tearDown(self):
        self._tmp.cleanup()

    def files(self):
        return list(self.log.runs_dir.glob("*.jsonl"))

    def test_log_run_writes_one_jsonl_line_with_metrics(self):
        run_id = self.log.log_run(agent="automotive_sales", prompt_version="v1", result=make_result())
        [path] = self.files()
        [line] = path.read_text(encoding="utf-8").splitlines()
        record = json.loads(line)
        self.assertEqual(record["run_id"], run_id)
        self.assertEqual(record["event"], "run")
        self.assertEqual(record["model"], "qwen3:8b")
        self.assertEqual(record["prompt_version"], "v1")
        self.assertEqual((record["prompt_tokens"], record["output_tokens"]), (27, 6))
        self.assertEqual(record["latency_ms"], 250.0)
        self.assertEqual(record["output_tokens_per_second"], 60.0)
        self.assertEqual(record["approval"], "pending")
        self.assertIn("ts", record)

    def test_failed_run_needs_model(self):
        with self.assertRaises(ValueError):
            self.log.log_run(agent="a", prompt_version="v1")
        self.log.log_run(agent="a", prompt_version="v1", model="qwen3:8b", status="error", error="timeout")
        [record] = list(self.log.read())
        self.assertEqual((record["status"], record["error"]), ("error", "timeout"))
        self.assertNotIn("prompt_tokens", record)

    def test_approval_is_appended_and_joined(self):
        first = self.log.log_run(agent="a", prompt_version="v1", result=make_result())
        second = self.log.log_run(agent="a", prompt_version="v1", result=make_result())
        self.log.log_approval(first, "edited", reviewer="owner", note="fixed tagline")
        self.log.log_approval(first, "approved")
        events = list(self.log.read())
        self.assertEqual([e["event"] for e in events], ["run", "run", "approval", "approval"])
        decisions = {r["run_id"]: r["approval"] for r in self.log.runs_with_decisions()}
        self.assertEqual(decisions, {first: "approved", second: "pending"})

    def test_rejects_unknown_decision(self):
        with self.assertRaises(ValueError):
            self.log.log_approval("x", "maybe")

    def test_read_skips_bad_lines_and_missing_dir(self):
        self.assertEqual(list(self.log.read()), [])
        self.log.runs_dir.mkdir(parents=True)
        (self.log.runs_dir / "2026-01-01.jsonl").write_text('{"event":"run","run_id":"a"}\nnot json\n\n', encoding="utf-8")
        self.assertEqual(list(self.log.read()), [{"event": "run", "run_id": "a"}])


if __name__ == "__main__":
    unittest.main()
