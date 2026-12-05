"""Tests for agents.automotive_sales.photos using synthetic photos."""

import hashlib
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from agents.automotive_sales.photos import (
    MAX_EDGE, UnsupportedPhotoError, process_all, process_photo, suggest_order,
)
from tests.synthetic_fixtures import write_photos


class PhotoProcessingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls._tmp.name)
        cls.sources = write_photos(cls.root / "originals")
        cls.before = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in cls.sources}
        cls.photos, cls.warnings = process_all(cls.sources, cls.root / "processed")
        cls.by_name = {p.original_name: p for p in cls.photos}

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_originals_unchanged(self):
        after = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in self.sources}
        self.assertEqual(after, self.before)

    def test_resized_and_metadata_stripped(self):
        for photo in self.photos:
            with Image.open(self.root / "processed" / photo.processed_name) as image:
                self.assertLessEqual(max(image.size), MAX_EDGE)
                self.assertEqual(image.format, "JPEG")
                self.assertEqual(len(image.getexif()), 0, "EXIF (incl. GPS) must be removed")
            self.assertLess(photo.size_bytes, (self.root / "originals" / photo.original_name).stat().st_size)

    def test_exif_rotation_applied(self):
        front = self.by_name["IMG_0003.jpg"]
        self.assertTrue(front.rotated)
        self.assertGreater(front.width, front.height, "sideways-stored photo should come out landscape")
        self.assertFalse(self.by_name["IMG_0002.jpg"].rotated)

    def test_duplicates_flagged_not_removed(self):
        self.assertEqual(len(self.photos), 8)
        self.assertEqual(self.by_name["IMG_0006.jpg"].duplicate_kind, "exact")
        self.assertEqual(self.by_name["IMG_0007.jpg"].duplicate_kind, "near")
        self.assertIsNone(self.by_name["IMG_0008.jpg"].duplicate_kind, "different-colour car is not a duplicate")
        self.assertIsNone(self.by_name["IMG_0001.jpg"].duplicate_kind)

    def test_icc_profile_preserved(self):
        icc = Image.new("RGB", (10, 10)).info.get("icc_profile") or b"fake-icc-profile-bytes"
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "p3.jpg"
            Image.new("RGB", (3000, 2000), (200, 30, 30)).save(source, icc_profile=icc)
            photo = process_photo(source, Path(tmp) / "out", 1)
            with Image.open(Path(tmp) / "out" / photo.processed_name) as image:
                self.assertEqual(image.info.get("icc_profile"), icc)

    def test_unreadable_file_becomes_warning(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "IMG_9999.HEIC"
            bad.write_bytes(b"\x00\x00\x00\x18ftypheic not really")
            with self.assertRaises(UnsupportedPhotoError):
                process_photo(bad, Path(tmp) / "out", 1)
            photos, warnings = process_all([bad], Path(tmp) / "out")
            self.assertEqual(photos, [])
            self.assertIn("HEIC", warnings[0])

    def test_suggest_order(self):
        """The ad keeps the owner's selection order, whatever the view labels or duplicates say."""
        photos = [p for p in self.photos]
        uploaded = [p.original_name for p in photos]
        ordered, note = suggest_order(photos)
        self.assertEqual([p.original_name for p in ordered], uploaded)
        views = {"IMG_0001.jpg": "interior", "IMG_0002.jpg": "side", "IMG_0003.jpg": "front_three_quarter",
                 "IMG_0004.jpg": "rear", "IMG_0005.jpg": "dashboard", "IMG_0006.jpg": "side",
                 "IMG_0007.jpg": "side", "IMG_0008.jpg": "side"}
        try:
            for photo in photos:
                photo.view = views[photo.original_name]
            ordered, note = suggest_order(photos)
            self.assertEqual([p.original_name for p in ordered], uploaded)
            self.assertIn("order you selected", note)
        finally:
            for photo in photos:
                photo.view = None


if __name__ == "__main__":
    unittest.main()
