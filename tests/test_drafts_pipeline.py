"""Tests for the draft store and the end-to-end pipeline with a stubbed Ollama client."""

import json
import tempfile
import unittest
from pathlib import Path

from agents.automotive_sales.agent import VISION_MODEL, process_draft
from agents.automotive_sales.drafts import DraftError, DraftStore, payment_from_text, safe_filename
from services.config import load_config
from services.ollama_client import ChatResult
from services.run_log import RunLog
from tests.synthetic_fixtures import SCREENSHOT_DIR, write_photos

EXTRACTION = {
    "text_lines": ["2026 Kia Sportage LX", "LX AWD", "SUV", "2.5L 4Cyl", "Gray", "AWD", "11,162 km",
                   "CARFAX", "VIEW REPORT", "Low Kilometres", "Purchase Price", "$29,995"],
    "year": 2026, "make": "Kia", "model": "Sportage", "trim": "LX", "kilometres": 11162, "price": 29995,
    "engine": "2.5L 4Cyl", "drivetrain": "AWD", "transmission": None, "colour": "Gray", "body": "SUV",
    "history": None, "features": [], "badges": ["Low Kilometres"],
}
LISTING = {"tagline": "RELIABLE SUV", "description": "An SUV with AWD and low kilometres. A great everyday ride."}
VIEWS = ["interior", "side", "front_three_quarter", "rear", "dashboard", "side", "side", "side"]


def chat_result(payload) -> ChatResult:
    return ChatResult(model="stub", text=json.dumps(payload), thinking="", done_reason="stop", prompt_tokens=10,
                      output_tokens=5, latency_ms=1.0, total_ms=1.0, load_ms=0.0, prompt_eval_ms=1.0,
                      eval_ms=1.0, raw={})


class StubClient:
    def __init__(self):
        self.views = list(VIEWS)
        self.unloaded = []

    def chat(self, messages, **kwargs):
        content = messages[-1]["content"]
        if "Which view" in content:
            return chat_result({"view": self.views.pop(0)})
        if messages[-1].get("images"):
            return chat_result(EXTRACTION)
        return chat_result(LISTING)

    def unload(self, model):
        self.unloaded.append(model)


class DraftPipelineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._photos_tmp = tempfile.TemporaryDirectory()
        cls.photo_paths = write_photos(Path(cls._photos_tmp.name))

    @classmethod
    def tearDownClass(cls):
        cls._photos_tmp.cleanup()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.config = load_config(env_file=root / "none.env", environ={"DATA_DIR": str(root / "data"),
                                  "OUTPUT_DIR": str(root / "out"), "LISTING_CONTACT_NAME": "Alex",
                                  "LISTING_CONTACT_PHONE": "555-010-0199"}, root=root)
        self.log = RunLog(self.config.runs_dir)
        self.store = DraftStore(self.config.data_dir, self.config.output_dir, self.log)

    def tearDown(self):
        self._tmp.cleanup()

    def new_draft(self):
        photos = [(p.name, p.read_bytes()) for p in self.photo_paths]
        shot = SCREENSHOT_DIR / "kia_sportage_2026.png"
        return self.store.create(photos, (shot.name, shot.read_bytes()), 121)

    def test_full_pipeline_then_approve(self):
        draft = self.new_draft()
        client = StubClient()
        draft = process_draft(self.store, draft["id"], self.config, client=client)
        self.assertEqual(draft["status"], "draft", draft["warnings"])
        self.assertEqual(client.unloaded, [VISION_MODEL], "vision model unloaded before text generation")
        self.assertIn("2026 Kia Sportage LX", draft["description"])
        self.assertIn("11,162 KM | 2.5L 4-Cyl | AWD", draft["description"])
        self.assertIn("Payments as low as $121 with 0 down!", draft["description"])
        self.assertEqual(draft["problems"], [])
        self.assertTrue(any("Same file" in w for w in draft["warnings"]))
        uploaded = [p["processed_name"] for p in draft["photos"]]
        self.assertEqual(draft["photo_order"], uploaded, "ad keeps the upload order, not the view labels")
        self.assertEqual(draft["photos"][0]["original_name"].split("_", 1)[1], self.photo_paths[0].name)
        self.assertIsNone(draft["facts"]["history"])

        order = list(reversed(draft["photo_order"]))[:3]
        edited = draft["description"].replace("A great everyday ride.", "Come see it today.")
        approved = self.store.approve(draft["id"], draft["title"], edited, order)
        export = Path(approved["export_dir"])
        self.assertEqual(sorted(p.name for p in export.iterdir()),
                         ["01.jpg", "02.jpg", "03.jpg", "description.txt", "title.txt"])
        self.assertEqual((export / "description.txt").read_text(encoding="utf-8"), edited)
        decisions = {e["decision"] for e in self.log.read() if e["event"] == "approval"}
        self.assertEqual(decisions, {"edited"})
        with self.assertRaises(DraftError):
            self.store.update_text(draft["id"], "x", "y", None)

    def test_pipeline_error_is_kept_in_draft(self):
        class Broken(StubClient):
            def chat(self, messages, **kwargs):
                raise RuntimeError("model crashed")
        draft = process_draft(self.store, self.new_draft()["id"], self.config, client=Broken())
        self.assertEqual(draft["status"], "error")
        self.assertTrue(any("model crashed" in w for w in draft["warnings"]))

    def test_reject_logs_decision(self):
        draft = process_draft(self.store, self.new_draft()["id"], self.config, client=StubClient())
        self.store.reject(draft["id"])
        self.assertEqual(self.store.load(draft["id"])["status"], "rejected")
        self.assertIn("rejected", {e.get("decision") for e in self.log.read()})

    def test_input_validation_and_path_safety(self):
        with self.assertRaises(DraftError):
            self.store.create([], ("s.png", b"x"), 121)
        with self.assertRaises(DraftError):
            self.store.create([("a.jpg", b"x")], ("s.png", b"x"), 0)
        with self.assertRaises(DraftError):
            safe_filename("evil.exe", 1)
        self.assertEqual(safe_filename("../../IMG 1.JPG", 3), "03_IMG_1.JPG")
        for bad in ["../x", "20261118-000000-zzzzzz", ""]:
            with self.assertRaises(DraftError):
                self.store.path(bad)
        draft = self.new_draft()
        with self.assertRaises(DraftError):
            self.store.file(draft["id"], "originals", draft["originals"][0])
        with self.assertRaises(DraftError):
            self.store.file(draft["id"], "source", "../draft.json")
        self.assertEqual([d["id"] for d in self.store.list()], [draft["id"]])

    def test_payment_parsing(self):
        self.assertEqual(payment_from_text("$121"), 121)
        self.assertEqual(payment_from_text(" 1,121.00 "), 1121)
        for bad in ["", "abc", "12.50", "-5"]:
            with self.assertRaises(DraftError):
                payment_from_text(bad)


if __name__ == "__main__":
    unittest.main()
