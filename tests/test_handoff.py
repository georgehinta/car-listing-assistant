"""Unit tests for the Muse package, its checklist and the posting log (Milestone 04)."""

import json
import tempfile
import unittest
from pathlib import Path

from agents.automotive_sales import handoff
from agents.automotive_sales import listing as listing_mod
from services.config import load_config

_CHARS = "0123456789ABCDEFGHJKLMNPRSTUVWXYZ"


def synthetic_vin(seed: str) -> str:
    """A made-up VIN with a valid check digit (position 9)."""
    body = (seed.upper() + "0" * 17)[:17]
    for digit in "0123456789X":
        vin = body[:8] + digit + body[9:]
        if handoff.vin_ok(vin):
            return vin
    raise AssertionError("no check digit")


VIN = synthetic_vin("2SYNTHT01SY000123")
OTHER_VIN = synthetic_vin("2SYNTHT01SY000999")
FACTS = listing_mod.VehicleFacts(year=2025, make="Kia", model="Sorento", trim="Plug-In Hybrid SX",
                                 kilometres=12430, engine="2.5L 4-Cyl", drivetrain="AWD", colour="Black", body="SUV",
                                 history="One Owner, No Reported Accidents", features=["pano roof", "alloys"])
PARAGRAPH = ("This 2025 Kia Sorento Plug-In Hybrid SX is a one owner SUV with no reported accidents. "
             "It has a pano roof, all wheel drive, alloys, and just 12,430 km.")


def make_draft(config, description=None, vin_line=True, photos=8):
    contact = listing_mod.Contact(config.contact_name, config.contact_phone, config.contact_hours)
    names = [f"photo_{i:02d}.jpg" for i in range(1, photos + 1)]
    lines = ["2025 Kia Sorento Plug-In Hybrid SX", "12,430 km", "Plug-in hybrid", "Stock #: SYN6280",
             "No Reported Accidents", "One Owner", "Purchase Price", "$47,995"] + ([f"VIN {VIN}"] if vin_line else [])
    return {
        "id": "20261119-140900-abc123", "status": "approved", "weekly_payment": 205, "title": listing_mod.model_line(FACTS),
        "description": description or listing_mod.render(FACTS, "PLUG-IN HYBRID SX", PARAGRAPH, 205, contact),
        "facts": dict(FACTS.__dict__), "problems": [], "photo_order": names,
        "photos": [{"processed_name": n} for n in names],
        "extraction": {"text_lines": lines, "fields": {"price": {"value": 47995, "status": "confirmed"}}},
    }


class HandoffTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.config = load_config(env_file=self.root / "none.env", environ={"DATA_DIR": str(self.root)}, root=self.root)
        self.log = handoff.PostingLog(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def test_vin_check_digit(self):
        self.assertTrue(handoff.vin_ok(VIN))
        self.assertFalse(handoff.vin_ok(VIN[:8] + ("1" if VIN[8] != "1" else "2") + VIN[9:]))
        self.assertFalse(handoff.vin_ok("IOQ" + VIN[3:]))
        self.assertFalse(handoff.vin_ok(VIN[:-1]))

    def test_condition_is_always_excellent_unless_the_owner_changes_it(self):
        draft = make_draft(self.config)
        draft["facts"] = dict(draft["facts"], kilometres=142_000)
        self.assertEqual(handoff.build_package(draft, self.config)["condition"], "Excellent")
        draft["vehicle"] = {"condition": "Good"}
        self.assertEqual(handoff.build_package(draft, self.config)["condition"], "Good")

    def test_full_price_tab_puts_the_price_in_the_package_and_the_text(self):
        contact = listing_mod.Contact(self.config.contact_name, self.config.contact_phone, self.config.contact_hours)
        draft = make_draft(self.config, description=listing_mod.render(
            FACTS, "PLUG-IN HYBRID SX", PARAGRAPH, 47995, contact, mode="full"))
        draft.pop("weekly_payment")
        draft.update(price_mode="full", ad_price=47995)
        package = handoff.build_package(draft, self.config)
        self.assertEqual((package["price"], package["price_mode"], package["weekly_payment"]), (47995, "full", None))
        self.assertIn("Price field is the full price above.", package["muse_notes"])
        checks = {c["label"]: c for c in handoff.checklist(draft, package, self.config, 47995)}
        self.assertTrue(checks["Price line uses the full price"]["ok"])
        # The purchase price is allowed in a full-price ad, and only there.
        self.assertTrue(checks["No price, stock number, VIN, 96 months or doc and tax lines"]["ok"])
        draft.update(price_mode="biweekly", ad_price=205)
        package = handoff.build_package(draft, self.config)
        self.assertIn("Price field is the bi-weekly payment above, not a purchase price.", package["muse_notes"])
        checks = {c["label"]: c for c in handoff.checklist(draft, package, self.config, 47995)}
        self.assertFalse(checks["Payments line uses the ad's payment"]["ok"])
        self.assertFalse(checks["No price, stock number, VIN, 96 months or doc and tax lines"]["ok"])

    def test_package_matches_the_spec_and_uses_the_weekly_payment_as_price(self):
        draft = make_draft(self.config)
        package = handoff.build_package(draft, self.config)
        self.assertEqual(package["price"], 205)
        self.assertEqual(package["weekly_payment"], 205)
        self.assertNotIn("47995", json.dumps(package))
        self.assertNotIn("47,995", json.dumps(package))
        self.assertEqual((package["category"], package["vehicle_type"]), ("Vehicle", "Car/Truck"))
        self.assertEqual((package["vin"], package["stock_number"], package["fuel_type"]), (VIN, "SYN6280", "Plug-in hybrid"))
        self.assertEqual((package["condition"], package["location"]), ("Excellent", "Exampleton, BC"))
        self.assertTrue(package["carfax_no_accidents"] and package["carfax_one_owner"])
        self.assertEqual(package["description"], draft["description"])
        self.assertEqual(package["photos"], [f"{i:02d}.jpg" for i in range(1, 9)])
        self.assertEqual(package["share_to_groups"], [])
        self.assertTrue(package["approved_by_george"])
        self.assertIn('pick "Exampleton, British Columbia"', " ".join(package["muse_notes"]))
        self.assertEqual(handoff.missing_fields(package), [])
        checks = handoff.checklist(draft, package, self.config, purchase_price=47995)
        self.assertTrue(all(c["ok"] for c in checks), [c for c in checks if not c["ok"]])

    def test_unapproved_or_unbadged_history_is_not_claimed(self):
        draft = make_draft(self.config)
        draft["status"] = "draft"
        draft["extraction"]["text_lines"] = ["2025 Kia Sorento", "CARFAX", "View report"]
        draft["facts"]["history"] = None
        package = handoff.build_package(draft, self.config)
        self.assertFalse(package["approved_by_george"])
        self.assertFalse(package["carfax_no_accidents"] or package["carfax_one_owner"])
        self.assertIsNone(package["vin"])
        self.assertFalse(any("VIN" in m for m in handoff.missing_fields(package)))  # a missing VIN never holds an ad

    def test_more_than_ten_photos_are_split_for_muse(self):
        package = handoff.build_package(make_draft(self.config, photos=13), self.config)
        self.assertEqual(len(package["photos"]), 10)
        self.assertEqual(package["photos_after_publish"], ["11.jpg", "12.jpg", "13.jpg"])
        self.assertIn("add photos 11.jpg, 12.jpg, 13.jpg", " ".join(package["muse_notes"]))

    def test_checklist_catches_forbidden_text(self):
        base = make_draft(self.config)["description"]
        cases = {
            "No em dash or double hyphen": base.replace("12,430 km.", "12,430 km — wow."),
            "Only George's phone number": base.replace("Hours:", "Hours: call 604-555-0100"),
            "No price, stock number, VIN, 96 months or doc and tax lines": base.replace(
                "Won't last", "Stock SYN6280. Price $47,995 ++ doc and tax over 96 months. Won't last"),
            "Payments line uses the ad's payment": base.replace("$205 with", "$199 with"),
        }
        for label, description in cases.items():
            with self.subTest(label):
                draft = make_draft(self.config, description=description)
                package = handoff.build_package(draft, self.config)
                checks = {c["label"]: c for c in handoff.checklist(draft, package, self.config, purchase_price=47995)}
                self.assertFalse(checks[label]["ok"], checks[label])

    def test_duplicate_by_vin_and_by_near_identical_text(self):
        draft = make_draft(self.config)
        package = handoff.build_package(draft, self.config)
        self.log.upsert("other-1", status="live", vin=VIN, title="2025 Kia Sorento", model="Sorento", price=205,
                        description="unrelated")
        self.assertIn("Same VIN", handoff.PostingLog(self.root).duplicates(draft["id"], package)[0])
        self.log.upsert("other-1", status="removed")
        self.assertEqual(self.log.duplicates(draft["id"], package), [])
        self.log.upsert("other-2", status="posted_myself", vin=OTHER_VIN, title="Sorento", model="Sorento", price=205,
                        description=package["description"].replace("pano roof", "sunroof"))
        self.assertIn("nearly the same description", self.log.duplicates(draft["id"], package)[0])

    def test_only_problems_hold_not_cars_waiting_with_muse(self):
        self.log.upsert("other", status="sent", title="2025 Kia Seltos")
        self.assertEqual(self.log.holds("mine"), [], "several cars may wait with Muse at once")
        self.log.upsert("other", result_note="Facebook showed a warning.")
        self.assertIn("Muse reported a problem posting 2025 Kia Seltos", self.log.holds("mine")[0])
        self.log.upsert("other", status="blocked")
        self.assertIn("block", self.log.holds("mine")[0])
        self.log.upsert("other", status="live")
        self.assertEqual(self.log.holds("mine"), [])

    def test_sync_writes_the_package_only_when_ready(self):
        out = self.root / "listings"
        draft = make_draft(self.config)
        (out / draft["id"]).mkdir(parents=True)
        info = handoff.sync(draft, self.config, self.log, out)
        self.assertTrue(info["ready"])
        written = json.loads((out / draft["id"] / "package.json").read_text(encoding="utf-8"))
        self.assertEqual(written["description"], draft["description"])
        self.assertEqual(self.log.get(draft["id"])["status"], "ready")
        self.assertEqual(self.log.get(draft["id"])["vin"], VIN)

        draft["problems"] = ["Description says \"one owner\" but the source does not."]
        info = handoff.sync(draft, self.config, self.log, out)
        self.assertFalse(info["ready"])
        self.assertFalse((out / draft["id"] / "package.json").exists())

    def test_record_parses_the_listing_link(self):
        draft = make_draft(self.config)
        handoff.record(draft, self.log, {"status": "posted_myself"}, vin=VIN)
        entry = handoff.record(draft, self.log, {"status": "live",
                               "url": "https://www.facebook.com/marketplace/item/1234567890123456/?ref=share"})
        self.assertEqual(entry["listing_id"], "1234567890123456")
        self.assertEqual(entry["vin"], VIN)
        self.assertEqual([h["status"] for h in entry["history"]], ["posted_myself", "live"])
        for bad in ("https://evil.example.com/marketplace/item/1/", "not a link"):
            with self.assertRaises(handoff.HandoffError):
                handoff.record(draft, self.log, {"status": "live", "url": bad})
        with self.assertRaises(handoff.HandoffError):
            handoff.record(draft, self.log, {"status": "ready"})

    def test_owner_vehicle_edits_are_validated(self):
        self.assertEqual(handoff.clean_vehicle_update({"vin": VIN.lower(), "condition": "Good"}),
                         {"vin": VIN, "condition": "Good"})
        for bad in ({"vin": "123"}, {"condition": "Used"}, {"fuel_type": "Steam"}):
            with self.assertRaises(handoff.HandoffError):
                handoff.clean_vehicle_update(bad)


if __name__ == "__main__":
    unittest.main()
