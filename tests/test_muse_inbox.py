"""The Muse inbox: approved packages reach a synced folder by themselves, queued in order. Synthetic data."""

import copy
import json
import tempfile
import unittest
import unittest.mock
from pathlib import Path
from types import SimpleNamespace

from agents.automotive_sales import handoff, muse_inbox
from services.config import load_config
from tests.test_handoff import OTHER_VIN, VIN, make_draft

LINK = "https://www.facebook.com/marketplace/item/1234567890123456/"


class FakeStore:
    def __init__(self, root: Path):
        self.output_root = root / "outputs" / "listings"
        self.drafts: dict[str, dict] = {}

    def add(self, draft: dict) -> None:
        self.drafts[draft["id"]] = draft
        folder = self.output_root / draft["id"]
        folder.mkdir(parents=True, exist_ok=True)
        for i in range(1, len(draft["photo_order"]) + 1):
            (folder / f"{i:02d}.jpg").write_bytes(b"synthetic photo")

    def list(self):
        return [{"id": d["id"], "status": d["status"]} for d in self.drafts.values()]

    def load(self, draft_id):
        return copy.deepcopy(self.drafts[draft_id])


class FakeVideos:
    def __init__(self, root: Path):
        self.root = root
        self.records: dict[str, dict] = {}

    def exists(self, video_id):
        return video_id in self.records

    def load(self, video_id):
        return self.records[video_id]

    @staticmethod
    def current_version(video):
        return {"number": video["current"]} if video.get("current") else None

    def file(self, video_id, name):
        return self.root / f"{video_id}-{name}"


class MuseInboxTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.config = load_config(env_file=self.root / "none.env", environ={"DATA_DIR": str(self.root)}, root=self.root)
        self.store = FakeStore(self.root)
        self.videos = FakeVideos(self.root)
        self.app = SimpleNamespace(config=self.config, store=self.store, videos=self.videos,
                                   postings=handoff.PostingLog(self.root))
        self.app.handoff_state = lambda draft, write=False: handoff.sync(
            draft, self.config, self.app.postings, self.store.output_root)
        self.inbox_dir = self.root / "Dropbox" / "Muse Inbox"
        self.inbox = muse_inbox.MuseInbox(self.app, self.inbox_dir)
        self.since = self.inbox.on_since()

    def approved(self, draft_id, approved_at, vin=VIN, payment=205):
        draft = make_draft(self.config)
        draft["id"], draft["approved_at"], draft["weekly_payment"] = draft_id, approved_at, payment
        draft["description"] = draft["description"].replace("$205", f"${payment}")
        draft["extraction"]["text_lines"] = [line.replace(VIN, vin) for line in draft["extraction"]["text_lines"]]
        self.store.add(draft)
        return draft

    def entry(self, draft_id):
        return self.app.postings.get(draft_id) or {}

    def folder(self, draft):
        return self.inbox_dir / self.entry(draft["id"])["inbox_folder"]

    def car_folders(self):
        return sorted(p.name for p in self.inbox_dir.iterdir() if p.is_dir())

    def test_sends_a_newly_approved_car_as_one_complete_folder(self):
        self.approved("20261120-090000-aaaaaa", "2000-01-01T00:00:00+00:00")       # approved before: never sent
        draft = self.approved("20261120-100000-bbbbbb", "2999-01-01T00:00:00+00:00")
        self.inbox.tick()
        folders = self.car_folders()
        self.assertEqual(len(folders), 1)
        self.assertRegex(folders[0], r"^\d{8}-\d{6}-" + muse_inbox.folder_name(draft) + "$")
        folder = self.inbox_dir / folders[0]
        self.assertEqual(sorted(p.name for p in folder.glob("*.jpg")), [f"{i:02d}.jpg" for i in range(1, 9)])
        package = json.loads((folder / "package.json").read_text(encoding="utf-8"))
        self.assertEqual((package["price"], package["vin"], package["video"]), (205, VIN, None))
        self.assertEqual((folder / "description.txt").read_text(encoding="utf-8"), draft["description"])
        text = (folder / "INSTRUCTIONS.txt").read_text(encoding="utf-8")
        self.assertIn("Ask the owner to approve it before you publish", text)
        self.assertIn("never share an address", text)
        self.assertNotIn("47,995", text + json.dumps(package))                     # purchase price stays out
        self.assertEqual(self.entry(draft["id"])["status"], "sent")
        self.assertEqual(self.entry("20261120-090000-aaaaaa").get("status"), None)

    def test_several_cars_queue_in_approval_order_and_a_link_in_result_marks_it_live(self):
        second = self.approved("20261120-110000-cccccc", "2999-01-02T00:00:00+00:00", vin=OTHER_VIN, payment=199)
        first = self.approved("20261120-100000-bbbbbb", "2999-01-01T00:00:00+00:00")
        seconds = iter(range(10, 60))
        with unittest.mock.patch.object(handoff, "_now", lambda: f"2026-11-27T17:00:{next(seconds)}+00:00"):
            self.inbox.tick()
        self.assertEqual((self.entry(first["id"])["status"], self.entry(second["id"])["status"]), ("sent", "sent"))
        self.assertEqual(self.car_folders(), [self.entry(first["id"])["inbox_folder"],
                                              self.entry(second["id"])["inbox_folder"]], "names sort in posting order")
        queue = (self.inbox_dir / "QUEUE.txt").read_text(encoding="utf-8")
        self.assertLess(queue.index(f"1. {self.entry(first['id'])['inbox_folder']}"),
                        queue.index(f"2. {self.entry(second['id'])['inbox_folder']}"))
        self.assertIn("one at a time", (self.folder(first) / "INSTRUCTIONS.txt").read_text(encoding="utf-8"))

        first_folder = self.folder(first)
        (first_folder / "RESULT.txt").write_text(f"Live: {LINK}?ref=share", encoding="utf-8")
        self.inbox.tick()
        self.assertEqual((self.entry(first["id"])["status"], self.entry(first["id"])["live_url"]), ("live", LINK))
        self.assertFalse(first_folder.exists())
        queue = (self.inbox_dir / "QUEUE.txt").read_text(encoding="utf-8")
        self.assertIn(f"1. {self.entry(second['id'])['inbox_folder']}", queue)
        self.assertNotIn(first["id"], queue)

    def test_a_car_waiting_for_its_video_keeps_newer_cars_behind_it(self):
        first = self.approved("20261120-100000-bbbbbb", "2999-01-01T00:00:00+00:00")
        second = self.approved("20261120-110000-cccccc", "2999-01-02T00:00:00+00:00", vin=OTHER_VIN, payment=199)
        self.videos.records[first["id"]] = {"status": "making", "current": None}
        self.inbox.tick()
        self.assertEqual(self.car_folders(), [])
        self.assertNotEqual(self.entry(second["id"]).get("status"), "sent")
        self.videos.records[first["id"]] = {"status": "error", "current": None}
        self.inbox.tick()
        self.assertEqual((self.entry(first["id"])["status"], self.entry(second["id"])["status"]), ("sent", "sent"))

    def test_a_problem_muse_reports_holds_the_cars_not_yet_sent(self):
        first = self.approved("20261120-100000-bbbbbb", "2999-01-01T00:00:00+00:00")
        self.inbox.tick()
        (self.folder(first) / "RESULT.txt").write_text("Facebook showed a warning.", encoding="utf-8")
        self.inbox.tick()
        second = self.approved("20261120-110000-cccccc", "2999-01-02T00:00:00+00:00", vin=OTHER_VIN, payment=199)
        self.inbox.tick()
        self.assertNotEqual(self.entry(second["id"]).get("status"), "sent")
        self.assertIn("problem reported", (self.inbox_dir / "QUEUE.txt").read_text(encoding="utf-8"))

    def test_a_message_without_a_link_keeps_the_car_held(self):
        draft = self.approved("20261120-100000-bbbbbb", "2999-01-01T00:00:00+00:00")
        self.inbox.tick()
        folder = self.folder(draft)
        (folder / "RESULT.txt").write_text("Facebook showed a warning about this listing.", encoding="utf-8")
        self.inbox.tick()
        entry = self.entry(draft["id"])
        self.assertEqual(entry["status"], "sent")
        self.assertIn("warning", entry["result_note"])
        self.assertTrue(folder.exists())

    def test_a_duplicate_note_quoting_another_ads_link_keeps_the_car_and_its_folder(self):
        old = self.approved("20261120-090000-aaaaaa", "2999-01-01T00:00:00+00:00", vin=OTHER_VIN, payment=199)
        self.inbox.tick()
        (self.folder(old) / "RESULT.txt").write_text(LINK, encoding="utf-8")
        self.inbox.tick()
        draft = self.approved("20261120-100000-bbbbbb", "2999-01-02T00:00:00+00:00")
        self.inbox.tick()
        folder = self.folder(draft)
        (folder / "RESULT.txt").write_text(f"Duplicate: this car is already live at {LINK}", encoding="utf-8")
        self.inbox.tick()
        entry = self.entry(draft["id"])
        self.assertEqual(entry["status"], "sent")
        self.assertIn("Duplicate", entry["result_note"])
        self.assertNotIn("live_url", entry)
        self.assertTrue((folder / "01.jpg").is_file(), "the photos stay for the replacement")

    def test_a_new_link_next_to_the_old_one_marks_the_car_live(self):
        old = self.approved("20261120-090000-aaaaaa", "2999-01-01T00:00:00+00:00", vin=OTHER_VIN, payment=199)
        self.inbox.tick()
        (self.folder(old) / "RESULT.txt").write_text(LINK, encoding="utf-8")
        self.inbox.tick()
        draft = self.approved("20261120-100000-bbbbbb", "2999-01-02T00:00:00+00:00")
        self.inbox.tick()
        new_link = "https://www.facebook.com/marketplace/item/2222222222222222/"
        (self.folder(draft) / "RESULT.txt").write_text(f"Deleted {LINK}, new listing {new_link}", encoding="utf-8")
        self.inbox.tick()
        self.assertEqual(self.entry(draft["id"])["live_url"], new_link)

    def test_resend_rebuilds_a_lost_folder_and_queues_the_car_again(self):
        draft = self.approved("20261120-100000-bbbbbb", "2999-01-01T00:00:00+00:00")
        self.inbox.tick()
        first = self.entry(draft["id"])["inbox_folder"]
        (self.inbox_dir / first / "RESULT.txt").write_text(LINK, encoding="utf-8")
        self.inbox.tick()
        self.assertEqual(self.car_folders(), [])                      # live: the folder is gone
        with unittest.mock.patch.object(handoff, "_now", lambda: "2026-11-29T23:59:00+00:00"):
            entry = self.inbox.resend(draft["id"], "Delete the old listing first,\nthen post this one.")
        self.assertEqual((entry["status"], entry["previous_url"]), ("sent", LINK))
        self.assertNotIn("live_url", entry)
        self.assertNotEqual(entry["inbox_folder"], first)
        folder = self.folder(draft)
        self.assertEqual(len(list(folder.glob("*.jpg"))), 8)
        self.assertIn("Note from the owner: Delete the old listing first, then post this one.",
                      (folder / "INSTRUCTIONS.txt").read_text(encoding="utf-8"))
        self.assertIn(f"1. {entry['inbox_folder']}", (self.inbox_dir / "QUEUE.txt").read_text(encoding="utf-8"))
        self.inbox.tick()
        self.assertEqual(self.entry(draft["id"])["status"], "sent", "still waiting for Muse")

    def test_a_replacement_tells_muse_to_delete_the_live_listing_then_retires_it(self):
        old = self.approved("20261120-090000-aaaaaa", "2999-01-01T00:00:00+00:00")
        self.inbox.tick()
        (self.folder(old) / "RESULT.txt").write_text(LINK, encoding="utf-8")
        self.inbox.tick()
        new = self.approved("20261120-100000-bbbbbb", "2999-01-02T00:00:00+00:00")   # same VIN: real photos
        self.inbox.tick()
        self.assertNotEqual(self.entry(new["id"]).get("status"), "sent", "held as a duplicate")
        state = handoff.state(new, self.config, self.app.postings)
        self.assertEqual([t["draft_id"] for t in state["replaceable"]], [old["id"]])

        new["duplicate_override"] = handoff.replacement_override(new, self.config, self.app.postings)
        self.store.drafts[new["id"]] = new
        self.inbox.tick()
        entry = self.entry(new["id"])
        self.assertEqual((entry["status"], entry["replaces"]), ("sent", [old["id"]]))
        folder = self.folder(new)
        text = (folder / "INSTRUCTIONS.txt").read_text(encoding="utf-8")
        self.assertIn("REPLACEMENT", text)
        self.assertIn(LINK, text)
        self.assertLess(text.index("delete the old one"), text.index("Listing fields:"))
        self.assertEqual(json.loads((folder / "package.json").read_text(encoding="utf-8"))["replaces_listings"],
                         [LINK])

        new_link = "https://www.facebook.com/marketplace/item/2222222222222222/"
        (folder / "RESULT.txt").write_text(new_link, encoding="utf-8")
        self.inbox.tick()
        self.assertEqual((self.entry(new["id"])["status"], self.entry(new["id"])["live_url"]), ("live", new_link))
        self.assertEqual(self.entry(old["id"])["status"], "removed")
        self.assertIn(new_link, self.entry(old["id"])["note"])

    def test_no_replacement_without_a_live_listing(self):
        old = self.approved("20261120-090000-aaaaaa", "2999-01-01T00:00:00+00:00")
        self.inbox.tick()                                   # sent, not live yet
        new = self.approved("20261120-100000-bbbbbb", "2999-01-02T00:00:00+00:00")
        self.assertEqual(handoff.state(new, self.config, self.app.postings)["replaceable"], [])
        with self.assertRaises(handoff.HandoffError):
            handoff.replacement_override(new, self.config, self.app.postings)
        self.assertEqual(self.entry(old["id"])["status"], "sent")

    def test_resend_refuses_a_car_that_never_went(self):
        draft = self.approved("20261120-100000-bbbbbb", "2000-01-01T00:00:00+00:00")   # before the switch-on
        with self.assertRaises(handoff.HandoffError):
            self.inbox.resend(draft["id"])

    def test_waits_for_a_video_being_made_then_includes_it(self):
        draft = self.approved("20261120-100000-bbbbbb", "2999-01-01T00:00:00+00:00")
        self.videos.records[draft["id"]] = {"status": "making", "current": None}
        self.inbox.tick()
        self.assertEqual(self.car_folders(), [])
        self.videos.records[draft["id"]] = {"status": "ready", "current": 2}
        (self.root / f"{draft['id']}-v2.mp4").write_bytes(b"synthetic video")
        self.inbox.tick()
        folder = self.folder(draft)
        self.assertEqual((folder / "video.mp4").read_bytes(), b"synthetic video")
        self.assertIn("add video.mp4", (folder / "INSTRUCTIONS.txt").read_text(encoding="utf-8"))

    def test_rename_waits_out_a_sync_client_holding_the_folder(self):
        partial, final = self.root / ".car.partial", self.root / "car"
        partial.mkdir()
        real_rename, calls = Path.rename, []

        def busy_twice(path, target):
            calls.append(target)
            if len(calls) <= 2:
                raise PermissionError(32, "The process cannot access the file")
            return real_rename(path, target)

        with unittest.mock.patch.object(Path, "rename", busy_twice):
            muse_inbox.rename_when_free(partial, final, waits=(0, 0, 0))
        self.assertEqual(len(calls), 3)
        self.assertTrue(final.is_dir())
        self.assertFalse(partial.exists())

    def test_rename_gives_up_after_the_waits(self):
        partial = self.root / ".car.partial"
        partial.mkdir()
        with unittest.mock.patch.object(Path, "rename", side_effect=PermissionError(32, "busy")):
            with self.assertRaises(PermissionError):
                muse_inbox.rename_when_free(partial, self.root / "car", waits=(0,))

    def with_alerts(self):
        from services.notify import Notifier
        self.sent = []
        notifier = Notifier("https://ntfy.example", "topic", self.root / "state.json", self.root / "alerts.jsonl",
                            sender=lambda url, body, headers: self.sent.append((headers["Title"], body.decode())) or 200)
        self.inbox = muse_inbox.MuseInbox(self.app, self.inbox_dir, notifier=notifier)

    def test_an_approved_car_missing_a_field_alerts_the_owner_once(self):
        self.with_alerts()
        draft = self.approved("20261120-100000-bbbbbb", "2999-01-01T00:00:00+00:00")
        draft["facts"]["kilometres"] = None
        self.store.drafts[draft["id"]] = draft
        self.inbox.tick()
        self.inbox.tick()
        self.assertEqual(self.car_folders(), [])
        self.assertEqual(len(self.sent), 1)
        title, body = self.sent[0]
        self.assertEqual(title, "Car app: car held from Muse")
        self.assertIn("Kilometres", body)

    def test_queueing_several_cars_sends_no_alert(self):
        self.with_alerts()
        self.approved("20261120-100000-bbbbbb", "2999-01-01T00:00:00+00:00")
        self.approved("20261120-110000-cccccc", "2999-01-02T00:00:00+00:00", vin=OTHER_VIN, payment=199)
        self.inbox.tick()
        self.inbox.tick()
        self.assertEqual(self.sent, [])

    def test_a_block_from_muse_alerts_the_owner(self):
        self.with_alerts()
        draft = self.approved("20261120-100000-bbbbbb", "2999-01-01T00:00:00+00:00")
        self.inbox.tick()
        folder = self.folder(draft)
        (folder / "RESULT.txt").write_text("Facebook showed a warning about this listing.", encoding="utf-8")
        self.inbox.tick()
        self.inbox.tick()
        self.assertEqual([t for t, _ in self.sent], ["Car app: Muse could not post a car"])
        self.assertIn("warning", self.sent[0][1])

    def test_off_unless_configured_and_switch_on_time_is_kept(self):
        self.assertEqual(self.config.muse_inbox_dir, "")
        self.assertEqual(muse_inbox.MuseInbox(self.app, self.inbox_dir).on_since(), self.since)
        on = load_config(env_file=self.root / "none.env",
                         environ={"DATA_DIR": str(self.root), "MUSE_INBOX_DIR": str(self.inbox_dir)}, root=self.root)
        self.assertEqual(Path(on.muse_inbox_dir), self.inbox_dir)


if __name__ == "__main__":
    unittest.main()
