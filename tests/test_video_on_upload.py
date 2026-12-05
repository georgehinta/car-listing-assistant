"""Video on upload, fuel type from known models or the local AI, and the Muse inbox checked on approval."""

import copy
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from agents.automotive_sales import handoff
from agents.automotive_sales.agent import guess_fuel
from agents.automotive_sales.app.server import App, Jobs, video_key
from services.config import load_config
from tests.test_car_video import VideoFixture
from tests.test_drafts_pipeline import chat_result


class SeparateQueuesTest(unittest.TestCase):
    def test_a_new_ad_does_not_wait_behind_a_video(self):
        with tempfile.TemporaryDirectory() as root:
            config = load_config(env_file=Path(root) / "none", environ={"DATA_DIR": root}, root=Path(root))
            app = App(config, client=Mock())
        self.assertIsInstance(app.video_jobs, Jobs)
        self.assertIsNot(app.jobs, app.video_jobs)
        release, ad_done = threading.Event(), threading.Event()
        app.make_video = lambda _id: release.wait(5)        # a long video holds the video worker
        app.queue_video("car-1")
        app.jobs.submit(ad_done.set)                        # the next car's upload
        self.assertTrue(ad_done.wait(2), "the ad waited for the video")
        release.set()


class FuelTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config = load_config(env_file=Path(self.tmp.name) / "none.env", environ={}, root=Path(self.tmp.name))

    def test_known_electric_cars(self):
        self.assertEqual(handoff.infer_fuel({"make": "Tesla", "model": "Model 3"}, None), "Electric")
        self.assertEqual(handoff.infer_fuel({"make": "Hyundai", "model": "IONIQ 5"}, None), "Electric")
        self.assertEqual(handoff.infer_fuel({"make": "Unknown", "model": "X"}, "5YJ3E1EA0SY000001"), "Electric")
        self.assertIsNone(handoff.infer_fuel({"make": "Kia", "model": "Sportage", "trim": "LX"}, None))
        self.assertIsNone(handoff.infer_fuel({"make": "Honda", "model": "Civic", "trim": "EX"}, None))

    def test_tesla_ad_gets_electric_without_asking_the_model(self):
        draft = {"facts": {"make": "Tesla", "model": "Model 3", "trim": "Standard Range Plus"}, "extraction": {"text_lines": []}}
        self.assertEqual(handoff.detected_vehicle(draft, self.config)["fuel_type"], "Electric")
        self.assertFalse(handoff.fuel_from_ai(draft, self.config))

    def test_ai_guess_fills_the_gap_and_is_marked(self):
        draft = {"facts": {"make": "Kia", "model": "Sportage", "trim": "LX"}, "extraction": {"text_lines": []},
                 "fuel_guess": {"value": "Gas"}}
        self.assertEqual(handoff.detected_vehicle(draft, self.config)["fuel_type"], "Gas")
        self.assertTrue(handoff.fuel_from_ai(draft, self.config))
        draft["vehicle"] = {"fuel_type": "Hybrid"}            # the owner's choice wins and is not a guess
        self.assertFalse(handoff.fuel_from_ai(draft, self.config))

    def test_guess_fuel_accepts_only_known_answers(self):
        client = Mock()
        client.chat.return_value = chat_result({"fuel_type": "Gas"})
        self.assertEqual(guess_fuel(client, {"make": "Kia", "model": "Sportage"}, None, "d")["value"], "Gas")
        client.chat.return_value = chat_result({"fuel_type": "unknown"})
        self.assertIsNone(guess_fuel(client, {"make": "Kia", "model": "Sportage"}, None, "d"))
        client.chat.return_value = chat_result({"fuel_type": "Rocket"})
        self.assertIsNone(guess_fuel(client, {"make": "Kia", "model": "Sportage"}, None, "d"))
        self.assertIsNone(guess_fuel(client, {}, None, "d"))


class VideoOnUploadTest(VideoFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        config = load_config(env_file=self.root / "none", environ={"DATA_DIR": str(self.root), "VIDEO_ON_UPLOAD": "true"},
                             root=self.root)
        with patch("agents.automotive_sales.app.server.Jobs"):
            self.app = App(config, client=Mock())
        self.app.videos = self.store
        self.app.store = Mock()
        self.app.store.path.return_value = self.folder
        self.draft["status"] = "draft"
        self.app.store.load.side_effect = lambda _id: copy.deepcopy(self.draft)

    def test_processed_upload_starts_its_video(self):
        with patch("agents.automotive_sales.app.server.process_draft", return_value=copy.deepcopy(self.draft)):
            self.app.process(self.draft["id"])
        video = self.store.load(self.draft["id"])
        self.assertEqual((video["status"], video["source_key"]), ("making", video_key(self.draft)))
        self.app.jobs.submit.assert_called_once()

    def test_failed_processing_makes_no_video(self):
        with patch("agents.automotive_sales.app.server.process_draft", return_value=dict(self.draft, status="error")):
            self.app.process(self.draft["id"])
        self.assertFalse(self.store.exists(self.draft["id"]))

    def test_unchanged_ad_is_not_made_twice_and_a_changed_one_is(self):
        self.app.video_from_ad(self.draft)
        video = self.store.load(self.draft["id"])
        video["status"] = "ready"
        self.store.save(video)
        approved = dict(self.draft, status="approved")
        self.assertEqual(self.app.video_from_ad(approved)["status"], "ready")   # approving alone changes nothing
        self.assertEqual(self.app.jobs.submit.call_count, 1)
        approved["description"] += "\nNew line."
        self.assertEqual(self.app.video_from_ad(approved)["status"], "making")
        self.assertEqual(self.app.jobs.submit.call_count, 2)

    def test_finished_video_checks_the_inbox_or_remakes_a_changed_ad(self):
        self.app.video_from_ad(self.draft)
        self.app.kick_inbox = Mock()
        with patch("agents.car_video.agent.make_video"):
            self.app.make_video(self.draft["id"])
        self.app.kick_inbox.assert_called_once()
        self.draft.update(status="approved", description="Edited after the video started.")
        self.app.kick_inbox.reset_mock()
        with patch("agents.car_video.agent.make_video"):
            video = self.store.load(self.draft["id"])
            video["status"] = "ready"
            self.store.save(video)
            self.app.make_video(self.draft["id"])
        self.assertEqual(self.store.load(self.draft["id"])["status"], "making")   # made again from the approved ad
        self.app.kick_inbox.assert_not_called()

    def test_kick_inbox_runs_a_check_when_the_inbox_is_on(self):
        self.app.muse_inbox = Mock()
        with patch("agents.automotive_sales.app.server.threading.Thread") as thread:
            self.app.kick_inbox()
        thread.assert_called_once()
        self.app.muse_inbox = None
        self.app.kick_inbox()   # off: nothing to do


if __name__ == "__main__":
    unittest.main()
