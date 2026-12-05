"""The car app's per-ad progress bar: which step each ad is at."""
import unittest

from agents.automotive_sales.progress import progress


class AdProgressTest(unittest.TestCase):
    def step(self, *args, **kwargs):
        p = progress(*args, **kwargs)
        return p["step"], p["state"]

    def test_each_ad_reports_its_own_step(self):
        self.assertEqual(self.step("processing"), (1, "active"))
        self.assertEqual(self.step("error"), (1, "error"))
        self.assertEqual(self.step("draft", {"status": "making"}), (2, "waiting"))
        self.assertEqual(self.step("rejected"), (2, "error"))
        self.assertEqual(self.step("approved", {"status": "making"}), (3, "active"))
        self.assertEqual(self.step("approved", {"status": "ready"}), (3, "done"))
        self.assertEqual(self.step("approved", {"status": "error"}), (3, "error"))
        self.assertEqual(self.step("approved", None, {"status": "sent"}), (4, "waiting"))
        self.assertEqual(self.step("approved", None, {"status": "live"}), (5, "done"))
        self.assertEqual(self.step("approved", None, {"status": "posted_myself"}), (5, "done"))
        self.assertEqual(self.step("approved", None, {"status": "blocked"}), (4, "error"))

    def test_stage_is_named_in_words(self):
        self.assertEqual(progress("processing")["stage"], "Generating the ad")
        self.assertEqual(progress("draft")["stage"], "Draft · Needs your approval")
        self.assertEqual(progress("approved", {"status": "making"})["stage"], "Approved · Making video")
        self.assertEqual(progress("approved", {"status": "ready"})["stage"], "Approved · Uploading to Dropbox")
        self.assertEqual(progress("approved", None, {"status": "sent"})["stage"], "Uploaded to Dropbox · Waiting for Muse")
        self.assertEqual(progress("approved", None, {"status": "sent"}, queue_place=1)["stage"],
                         "Uploaded to Dropbox · Next for Muse")
        third = progress("approved", None, {"status": "sent"}, queue_place=3)
        self.assertEqual((third["stage"], third["label"]),
                         ("Uploaded to Dropbox · #3 in line", "In Dropbox. Muse posts it after the 2 cars ahead of it."))
        self.assertEqual(progress("approved", None, {"status": "live"})["stage"], "Live on Marketplace")

    def test_held_and_muse_problems_say_why(self):
        p = progress("approved", {"status": "ready"}, None, held=["VIN missing"])
        self.assertEqual((p["step"], p["state"]), (3, "held"))
        self.assertIn("VIN missing", p["label"])
        p = progress("approved", None, {"status": "sent", "result_note": "Facebook asked to log in"})
        self.assertEqual((p["step"], p["state"]), (4, "held"))
        self.assertIn("log in", p["label"])

    def test_inbox_off_means_post_it_yourself(self):
        p = progress("approved", {"status": "ready"}, None, inbox_on=False)
        self.assertEqual((p["step"], p["state"]), (3, "done"))
        self.assertIn("post", p["label"])


class PostedDateTest(unittest.TestCase):
    HISTORY = [{"status": "ready", "at": "2026-11-21T04:52:00+00:00"}, {"status": "sent", "at": "2026-11-21T04:56:00+00:00"},
               {"status": "live", "at": "2026-11-21T05:26:00+00:00"}, {"status": "removed", "at": "2026-11-27T10:00:00+00:00"}]

    def test_the_first_live_time_is_the_posted_date(self):
        for status in ("live", "removed"):
            bar = progress("approved", None, {"status": status, "history": self.HISTORY})
            self.assertEqual(bar["posted_at"], "2026-11-21T05:26:00+00:00", status)

    def test_posted_by_the_owner_counts_too(self):
        bar = progress("approved", None, {"status": "posted_myself",
                                          "history": [{"status": "posted_myself", "at": "2026-11-28T18:00:00+00:00"}]})
        self.assertEqual(bar["posted_at"], "2026-11-28T18:00:00+00:00")

    def test_no_date_before_it_is_posted_or_without_history(self):
        self.assertNotIn("posted_at", progress("approved", None, {"status": "sent", "history": self.HISTORY[:2]}))
        self.assertIsNone(progress("approved", None, {"status": "live"})["posted_at"])


if __name__ == "__main__":
    unittest.main()
