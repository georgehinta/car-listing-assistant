"""Photo polish: the darktable step (faked), dark-colour protection, and the edited version reaching the ad."""

import shutil
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from PIL import Image

from agents.automotive_sales import polish
from agents.automotive_sales.agent import process_draft
from agents.automotive_sales.drafts import DraftError, DraftStore
from services.config import load_config
from services.run_log import RunLog
from tests.synthetic_fixtures import SCREENSHOT_DIR, write_photos
from tests.test_drafts_pipeline import StubClient


class FakeRunner:
    """Stands in for darktable-cli: the first run creates its database with the built-in presets; each run
    writes a bluish copy of the photo (the cast polish must remove from dark areas)."""

    def __init__(self):
        self.commands = []

    def __call__(self, command, **kwargs):
        self.commands.append(command)
        source, target = Path(command[1]), Path(command[2])
        conf = Path(command[command.index("--configdir") + 1])
        database = conf / "data.db"
        if not database.exists():
            with closing(sqlite3.connect(database)) as db, db:
                db.execute("create table presets (name, operation, op_version, op_params, blendop_params, blendop_version)")
                db.execute("create table styles (id integer primary key, name, description, iop_list)")
                db.execute("create table style_items (styleid, num, module, operation, op_params, enabled, "
                           "blendop_params, blendop_version, multi_priority, multi_name, multi_name_hand_edited)")
                for operation, preset in polish.STYLE_ITEMS:
                    db.execute("insert into presets values (?, ?, 1, x'00', x'00', 14)", (preset, operation))
        with Image.open(source) as image:
            r, g, b = image.convert("RGB").split()
            Image.merge("RGB", (r, g, b.point(lambda v: min(255, v + 40)))).save(target, "JPEG")
        return type("Result", (), {"returncode": 0, "stdout": "", "stderr": ""})()


class PolishTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def test_black_paint_keeps_its_colour(self):
        original = Image.new("RGB", (40, 40), (30, 30, 32))
        edited = Image.new("RGB", (40, 40), (24, 28, 70))     # the edit tinted the black blue
        r, g, b = polish.keep_dark_colour(original, edited).getpixel((20, 20))
        self.assertLess(abs(b - r), 8)
        bright = polish.keep_dark_colour(Image.new("RGB", (40, 40), (200, 200, 200)), Image.new("RGB", (40, 40), (190, 200, 240)))
        self.assertGreater(bright.getpixel((20, 20))[2] - bright.getpixel((20, 20))[0], 30)   # bright areas keep the edit

    def test_polisher_builds_the_style_once_and_writes_the_copy(self):
        runner = FakeRunner()
        polisher = polish.Polisher(Path("darktable-cli.exe"), self.root / "conf", runner)
        source = self.root / "in.jpg"
        Image.new("RGB", (64, 48), (120, 90, 60)).save(source)
        polisher.polish(source, self.root / "out" / "a.jpg")
        polisher.polish(source, self.root / "out" / "b.jpg")
        self.assertTrue((self.root / "out" / "a.jpg").is_file())
        self.assertFalse(list((self.root / "out").glob("*.darktable.jpg")))
        with closing(sqlite3.connect(self.root / "conf" / "data.db")) as db:
            self.assertEqual(db.execute("select count(*) from styles where name = ?", (polish.STYLE,)).fetchone()[0], 1)
            self.assertEqual(db.execute("select count(*) from style_items").fetchone()[0], len(polish.STYLE_ITEMS))
        self.assertEqual([c[c.index("--style") + 1] for c in runner.commands if "--style" in c], [polish.STYLE] * 2)

    def test_failures_leave_photos_unedited(self):
        class Broken:
            def polish(self, source, target):
                raise polish.PolishError("darktable failed: boom")
        done, warnings = polish.polish_all(Broken(), self.root, self.root / "p", ["a.jpg", "b.jpg"])
        self.assertEqual((done, len(warnings)), (set(), 2))
        self.assertIn("darktable was not found", polish.polish_all(None, self.root, self.root, ["a.jpg"])[1][0])


class PolishInTheAppTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._photos_tmp = tempfile.TemporaryDirectory()
        cls.photo_paths = write_photos(Path(cls._photos_tmp.name))

    @classmethod
    def tearDownClass(cls):
        cls._photos_tmp.cleanup()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.config = load_config(env_file=root / "none.env", environ={
            "DATA_DIR": str(root / "data"), "OUTPUT_DIR": str(root / "out"), "LISTING_CONTACT_NAME": "Alex",
            "LISTING_CONTACT_PHONE": "555-010-0199", "PHOTO_POLISH": "true"}, root=root)
        self.store = DraftStore(self.config.data_dir, self.config.output_dir, RunLog(self.config.runs_dir))
        self.polisher = polish.Polisher(Path("darktable-cli.exe"), root / "conf", FakeRunner())

    def processed(self):
        photos = [(p.name, p.read_bytes()) for p in self.photo_paths]
        shot = SCREENSHOT_DIR / "kia_sportage_2026.png"
        draft = self.store.create(photos, (shot.name, shot.read_bytes()), 121)
        return process_draft(self.store, draft["id"], self.config, client=StubClient(), polisher=self.polisher)

    def test_every_photo_is_edited_and_the_ad_uses_the_edit_unless_switched_off(self):
        draft = self.processed()
        self.assertEqual(draft["status"], "draft", draft["warnings"])
        self.assertTrue(all(p["polished"] and p["use_polish"] for p in draft["photos"]))
        folder = self.store.path(draft["id"])
        first, second = draft["photo_order"][:2]
        self.assertNotEqual((folder / "polished" / first).read_bytes(), (folder / "photos" / first).read_bytes())
        self.store.set_photo_polish(draft["id"], second, False)
        approved = self.store.approve(draft["id"], draft["title"], draft["description"], draft["photo_order"])
        out = self.store.output_root / approved["id"]
        self.assertEqual((out / "01.jpg").read_bytes(), (folder / "polished" / first).read_bytes())
        self.assertEqual((out / "02.jpg").read_bytes(), (folder / "photos" / second).read_bytes())
        self.assertEqual(self.store.file(draft["id"], "polished", first), folder / "polished" / first)
        with self.assertRaises(DraftError):
            self.store.set_photo_polish(draft["id"], first, False)    # approved: reopen to change it

    def test_off_by_default_and_unknown_photo_refused(self):
        self.assertFalse(load_config(env_file=Path(self._tmp.name) / "none.env", environ={}, root=Path(self._tmp.name)).photo_polish)
        draft = self.processed()
        with self.assertRaises(DraftError):
            self.store.set_photo_polish(draft["id"], "nope.jpg", True)

    def test_video_takes_the_edited_photos(self):
        from agents.car_video.store import VideoStore
        draft = self.processed()
        draft = self.store.approve(draft["id"], draft["title"], draft["description"], draft["photo_order"])
        videos = VideoStore(self.config.data_dir)
        video = videos.from_draft(draft, self.store.path(draft["id"]), {})
        name = draft["photo_order"][0]
        self.assertEqual((videos.path(video["id"]) / "photos" / name).read_bytes(),
                         (self.store.path(draft["id"]) / "polished" / name).read_bytes())


if __name__ == "__main__":
    unittest.main()
