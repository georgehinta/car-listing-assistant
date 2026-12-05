"""HTTP tests for the mobile app server, with a stubbed model client."""

import http.client
import json
import tempfile
import threading
import time
import unittest
import uuid
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from agents.automotive_sales.app.server import App, make_handler, parse_multipart
from services.config import load_config
from services.ollama_client import OllamaError
from tests.synthetic_fixtures import SCREENSHOT_DIR, write_photos
from tests.test_drafts_pipeline import EXTRACTION, StubClient
from tests.test_handoff import synthetic_vin


def multipart(fields: dict, files: list[tuple[str, str, bytes]]) -> tuple[str, bytes]:
    boundary = uuid.uuid4().hex
    parts = []
    for name, value in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
    for name, filename, data in files:
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'
                     f"Content-Type: image/jpeg\r\n\r\n".encode() + data + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    return f"multipart/form-data; boundary={boundary}", b"".join(parts)


class AppServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        root = Path(cls._tmp.name)
        cls.photos = write_photos(root / "photos")[:3]
        config = load_config(env_file=root / "none.env", environ={
            "DATA_DIR": str(root / "data"), "OUTPUT_DIR": str(root / "out"),
            "VIDEO_ON_APPROVE": "false",
            "LISTING_CONTACT_NAME": "Alex", "LISTING_CONTACT_PHONE": "555-010-0199"}, root=root)
        cls.app = App(config, client=StubClient())
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(cls.app))
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls._tmp.cleanup()

    def request(self, method, path, body=None, headers=None, host=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        all_headers = {"Host": host or f"127.0.0.1:{self.port}", **(headers or {})}
        conn.request(method, path, body=body, headers=all_headers)
        response = conn.getresponse()
        data = response.read()
        conn.close()
        return response.status, response.getheader("Content-Type", ""), data

    def json_request(self, method, path, payload=None):
        body = json.dumps(payload).encode() if payload is not None else None
        status, _, data = self.request(method, path, body, {"X-Car-Agent": "1", "Content-Type": "application/json"})
        return status, json.loads(data)

    def wait_until_done(self, draft_id):
        for _ in range(200):
            status, draft = self.json_request("GET", f"/api/drafts/{draft_id}")
            if draft["status"] != "processing":
                return draft
            time.sleep(0.05)
        self.fail("draft never finished")

    def upload(self, payment="121"):
        shot = SCREENSHOT_DIR / "kia_sportage_2026.png"
        content_type, body = multipart(
            {"payment": payment},
            [("photos", p.name, p.read_bytes()) for p in self.photos] + [("screenshot", shot.name, shot.read_bytes())],
        )
        self.app.client.views = ["side", "front_three_quarter", "rear"]
        status, _, data = self.request("POST", "/api/drafts", body, {"Content-Type": content_type, "X-Car-Agent": "1"})
        return status, json.loads(data)

    def test_static_shell_and_security_headers(self):
        status, content_type, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", content_type)
        self.assertIn(b"Generate Ad", body)
        for path in ["/static/app.js", "/static/style.css", "/static/manifest.webmanifest", "/sw.js",
                     "/static/icon-192.png"]:
            self.assertEqual(self.request("GET", path)[0], 200, path)
        self.assertEqual(self.request("GET", "/static/../server.py")[0], 404)

    def test_rejects_foreign_host_and_missing_header(self):
        self.assertEqual(self.request("GET", "/", host="evil.example.com")[0], 403)
        self.assertEqual(self.request("GET", "/", host="my-pc.tail1234.ts.net")[0], 200)
        status, _, _ = self.request("POST", "/api/drafts", b"x", {"Content-Type": "multipart/form-data; boundary=x"})
        self.assertEqual(status, 403)

    def test_upload_review_correct_and_approve(self):
        status, created = self.upload()
        self.assertEqual(status, 202)
        draft = self.wait_until_done(created["id"])
        self.assertEqual(draft["status"], "draft", draft["warnings"])
        self.assertIn("Payments as low as $121 with 0 down!", draft["description"])
        self.assertEqual(draft["photo_order"][:3], ["photo_01.jpg", "photo_02.jpg", "photo_03.jpg"],
                         "ad keeps the upload order even though photo 2 is the front three-quarter")

        status, _, image = self.request("GET", f"/api/drafts/{draft['id']}/photos/photo_01.jpg")
        self.assertEqual(status, 200)
        self.assertTrue(image.startswith(b"\xff\xd8"))
        status, _, _ = self.request("GET", f"/api/drafts/{draft['id']}/source/{draft['screenshot']}")
        self.assertEqual(status, 200)
        self.assertEqual(self.request("GET", f"/api/drafts/{draft['id']}/photos/..%2Fdraft.json")[0], 404)

        status, corrected = self.json_request("POST", f"/api/drafts/{draft['id']}/facts", {"facts": {"colour": "Silver"}})
        self.assertEqual(status, 202)
        draft = self.wait_until_done(draft["id"])
        self.assertEqual(draft["extraction"]["fields"]["colour"], {"value": "Silver", "status": "confirmed",
                                                                  "note": "set by owner"})
        self.assertEqual(draft["facts"]["colour"], "Silver")

        status, saved = self.json_request("PUT", f"/api/drafts/{draft['id']}",
                                          {"title": "My title", "description": draft["description"],
                                           "photo_order": ["photo_02.jpg", "photo_01.jpg"]})
        self.assertEqual((status, saved["title"]), (200, "My title"))
        status, approved = self.json_request("POST", f"/api/drafts/{draft['id']}/approve",
                                             {"title": "My title", "description": draft["description"],
                                              "photo_order": ["photo_02.jpg", "photo_01.jpg"]})
        self.assertEqual((status, approved["status"]), (200, "approved"))
        export = Path(approved["export_dir"])
        self.assertEqual(sorted(p.name for p in export.iterdir()), ["01.jpg", "02.jpg", "description.txt", "title.txt"])

        status, listing = self.json_request("GET", "/api/drafts")
        self.assertIn(draft["id"], [d["id"] for d in listing])
        bar = next(d for d in listing if d["id"] == draft["id"])["progress"]
        self.assertGreaterEqual(bar["step"], 3)   # approved: past writing and approval
        self.assertEqual(self.json_request("GET", f"/api/drafts/{draft['id']}")[1]["progress"]["step"], bar["step"])

    def upload_with_uncertain_facts(self):
        with patch.dict(EXTRACTION, {"colour": "Blue", "engine": "3.0L", "kilometres": 12345}):
            status, created = self.upload()
            self.assertEqual(status, 202)
            draft = self.wait_until_done(created["id"])
        self.assertEqual(draft["status"], "draft", draft["warnings"])
        for name in ("colour", "engine", "kilometres"):
            self.assertEqual(draft["extraction"]["fields"][name]["status"], "uncertain")
            self.assertIsNone(draft["facts"][name])
        return draft

    def test_unreviewed_uncertain_facts_stay_uncertain(self):
        draft = self.upload_with_uncertain_facts()
        fields = draft["extraction"]["fields"]
        facts = {name: field["value"] for name, field in fields.items() if field["value"]}
        facts["colour"] = "Silver"
        status, _ = self.json_request("POST", f"/api/drafts/{draft['id']}/facts", {"facts": facts})
        self.assertEqual(status, 202)
        updated = self.wait_until_done(draft["id"])

        self.assertEqual(updated["extraction"]["fields"], {
            **fields, "colour": {"value": "Silver", "status": "confirmed", "note": "set by owner"},
        })
        self.assertEqual(updated["facts"]["colour"], "Silver")
        for name in ("engine", "kilometres"):
            self.assertIsNone(updated["facts"][name])

    def test_owner_confirms_uncertain_fact_explicitly(self):
        for include_value in (True, False):
            with self.subTest(include_value=include_value):
                draft = self.upload_with_uncertain_facts()
                fields = draft["extraction"]["fields"]
                engine = fields["engine"]["value"]
                facts = {"engine": engine} if include_value else {}
                status, _ = self.json_request("POST", f"/api/drafts/{draft['id']}/facts",
                                              {"facts": facts, "confirm": ["engine"]})
                self.assertEqual(status, 202)
                updated = self.wait_until_done(draft["id"])

                self.assertEqual(updated["extraction"]["fields"], {
                    **fields, "engine": {"value": engine, "status": "confirmed", "note": "set by owner"},
                })
                self.assertEqual(updated["facts"]["engine"], engine)
                self.assertIsNone(updated["facts"]["colour"])
                self.assertIsNone(updated["facts"]["kilometres"])

    def test_empty_payment_is_calculated_from_the_screenshot_price(self):
        status, created = self.upload(payment="")
        self.assertEqual(status, 202)
        draft = self.wait_until_done(created["id"])
        self.assertEqual(draft["status"], "draft", draft["warnings"])
        self.assertEqual(draft["payment_source"], "calculator")
        # Fixture: 2026, $29,995 -> $31,495, 12% tax, 84 months at 7%: $122.65 -> $122 (rounded down).
        estimate = draft["payment_estimate"]
        self.assertEqual((estimate["price"], estimate["tax_pct"], estimate["months"]), (31495, 12.0, 84))
        self.assertEqual(draft["ad_price"], 122)
        self.assertIn(f"Payments as low as ${draft['ad_price']} with 0 down", draft["description"])

        path = f"/api/drafts/{draft['id']}/payment"
        status, changed = self.json_request("POST", path, {"payment": "189"})
        self.assertEqual((status, changed["ad_price"], changed["payment_source"]), (200, 189, "owner"))
        self.assertIn("Payments as low as $189 with 0 down", changed["description"])
        status, recalculated = self.json_request("POST", path, {"calculate": True, "price": "20000"})
        self.assertEqual(status, 200)
        self.assertEqual(recalculated["payment_estimate"]["price"], 21500)
        self.assertIn(f"${recalculated['ad_price']} with 0 down", recalculated["description"])

    def test_price_tabs_switch_the_ad_and_settings_set_the_default(self):
        status, created = self.upload(payment="")
        draft = self.wait_until_done(created["id"])
        self.assertEqual(draft["price_mode"], "weekly")
        path = f"/api/drafts/{draft['id']}/payment"
        status, full = self.json_request("POST", path, {"mode": "full"})
        self.assertEqual((status, full["price_mode"], full["ad_price"]), (200, "full", 29995))
        self.assertIn("Priced at $29,995!", full["description"])
        self.assertNotIn("Payments as low as", full["description"])
        status, biweekly = self.json_request("POST", path, {"mode": "biweekly"})
        self.assertEqual(biweekly["ad_price"], biweekly["payment_estimate"]["biweekly_payment"])
        self.assertIn(f"Payments as low as ${biweekly['ad_price']} with 0 down", biweekly["description"])
        status, error = self.json_request("POST", path, {"mode": "daily"})
        self.assertEqual(status, 400)

        status, settings = self.json_request("GET", "/api/pricing")
        self.assertEqual((status, settings["rules"]["default_mode"], list(settings["modes"])),
                         (200, "weekly", ["full", "weekly", "biweekly", "monthly"]))
        try:
            status, saved = self.json_request("PUT", "/api/pricing", {"default_mode": "monthly", "rate": "7"})
            self.assertEqual((status, saved["rules"]["default_mode"], saved["rules"]["rate"]), (200, "monthly", 7.0))
            status, error = self.json_request("PUT", "/api/pricing", {"tax": "lots"})
            self.assertEqual(status, 400)
            status, created = self.upload(payment="")
            monthly = self.wait_until_done(created["id"])
            self.assertEqual((monthly["price_mode"], monthly["payment_estimate"]["rate_pct"]), ("monthly", 7.0))
            self.assertEqual(monthly["ad_price"], monthly["payment_estimate"]["monthly_payment"])
        finally:
            (self.app.config.data_dir / "pricing.json").unlink(missing_ok=True)

    def test_missing_price_needs_a_typed_payment_before_approval(self):
        no_price_lines = [line for line in EXTRACTION["text_lines"] if "Price" not in line and "$" not in line]
        with patch.dict(EXTRACTION, {"price": None, "text_lines": no_price_lines}):
            status, created = self.upload(payment="")
            draft = self.wait_until_done(created["id"])
        self.assertIsNone(draft["ad_price"])
        self.assertTrue(any("Enter it" in w for w in draft["warnings"]))
        self.assertIn("Payments as low as $? with 0 down", draft["description"])
        status, error = self.json_request("POST", f"/api/drafts/{draft['id']}/approve",
                                          {"title": draft["title"], "description": draft["description"]})
        self.assertEqual(status, 400)
        self.assertIn("price", error["error"])

    def test_stats_lists_every_posted_ad_with_its_first_live_time(self):
        log = self.app.postings
        log.upsert("ad-a", status="sent", title="2024 Mazda CX-30 GT")
        log.upsert("ad-a", status="live")
        log.upsert("ad-a", status="removed")          # taken down later: still counts on the day it went up
        log.upsert("ad-b", status="sent", title="2026 Honda Civic")   # not up yet: not counted
        log.upsert("ad-c", status="posted_myself", title="2018 Toyota RAV4 LE")
        status, data = self.json_request("GET", "/api/stats")
        self.assertEqual(status, 200)
        self.assertEqual(data["daily_limit"], 6)
        self.assertEqual([p["draft_id"] for p in data["posted"]], ["ad-a", "ad-c"])
        live_at = next(h["at"] for h in log.get("ad-a")["history"] if h["status"] == "live")
        self.assertEqual((data["posted"][0]["at"], data["posted"][0]["title"]), (live_at, "2024 Mazda CX-30 GT"))

    def test_calculator_endpoint(self):
        status, data = self.json_request("GET", "/api/payment-calculator?price=32000&tax=12&rate=6.36&months=84")
        self.assertEqual((status, data["result"]["weekly"], data["result"]["amount_financed"]), (200, 122.06, 35840.0))
        status, data = self.json_request("GET", "/api/payment-calculator?mode=rules&price=30000&year=2022")
        self.assertEqual((status, data["estimate"]["weekly_payment"]), (200, 138))
        status, data = self.json_request("GET", "/api/payment-calculator?mode=rules&price=61250&year=2026")
        self.assertEqual((status, data["estimate"]["weekly"], data["estimate"]["weekly_payment"]), (200, 244.36, 244))
        status, data = self.json_request("GET", "/api/payment-calculator?price=abc&tax=12&rate=6&months=60")
        self.assertEqual(status, 404 if "error" in data and status == 404 else 400)

    def test_approved_package_matches_reviewed_listing(self):
        status, created = self.upload()
        self.assertEqual(status, 202)
        draft = self.wait_until_done(created["id"])
        self.assertEqual(draft["status"], "draft", draft["warnings"])
        path = f"/api/drafts/{draft['id']}"
        photo_order = ["photo_03.jpg", "photo_01.jpg"]
        self.assertNotEqual(photo_order, draft["photo_order"][:2])
        edits = {
            "title": "Low-Kilometre 2026 Kia Sportage LX AWD",
            "description": "Silver AWD SUV with low kilometres.\nAsk about weekly payments.",
            "photo_order": photo_order,
        }
        self.assertNotEqual(edits["title"], draft["title"])
        self.assertNotEqual(edits["description"], draft["description"])
        status, saved = self.json_request("PUT", path, edits)
        self.assertEqual((status, saved["status"]), (200, "draft"))
        status, reviewed = self.json_request("GET", path)
        self.assertEqual(status, 200)
        self.assertEqual({key: reviewed[key] for key in edits}, edits)

        reviewed_photos = []
        for name in reviewed["photo_order"]:
            status, _, image = self.request("GET", f"{path}/photos/{name}")
            self.assertEqual(status, 200, name)
            reviewed_photos.append(image)
        self.assertEqual(len(set(reviewed_photos)), len(photo_order))

        status, approved = self.json_request("POST", f"{path}/approve", edits)
        self.assertEqual((status, approved["status"]), (200, "approved"))
        export = Path(approved["export_dir"])
        self.assertEqual((export / "title.txt").read_text(encoding="utf-8"), reviewed["title"])
        self.assertEqual((export / "description.txt").read_text(encoding="utf-8"), reviewed["description"])
        self.assertEqual(sorted(photo.name for photo in export.glob("*.jpg")), ["01.jpg", "02.jpg"])
        for position, expected in enumerate(reviewed_photos, start=1):
            filename = f"{position:02d}.jpg"
            self.assertEqual((export / filename).read_bytes(), expected, filename)

    def test_approve_requires_a_photo(self):
        status, created = self.upload()
        self.assertEqual(status, 202)
        draft = self.wait_until_done(created["id"])
        self.assertEqual(draft["status"], "draft")
        path = f"/api/drafts/{draft['id']}"
        status, result = self.json_request("POST", f"{path}/approve", {
            "title": draft["title"], "description": draft["description"], "photo_order": [],
        })
        self.assertEqual(status, 400)
        self.assertIn("at least one photo", result["error"])
        self.assertEqual(self.json_request("GET", path)[1], draft)
        self.assertFalse((self.app.store.output_root / draft["id"]).exists())

    def test_quick_approve_from_list_uses_the_saved_ad(self):
        status, created = self.upload()
        self.assertEqual(status, 202)
        draft = self.wait_until_done(created["id"])
        self.assertEqual(draft["status"], "draft", draft["warnings"])
        path = f"/api/drafts/{draft['id']}"
        row = next(d for d in self.json_request("GET", "/api/drafts")[1] if d["id"] == draft["id"])
        self.assertIsNone(row["approve_block"])
        status, approved = self.json_request("POST", f"{path}/approve", {})
        self.assertEqual((status, approved["status"]), (200, "approved"))
        export = Path(approved["export_dir"])
        self.assertEqual((export / "title.txt").read_text(encoding="utf-8"), draft["title"])
        self.assertEqual((export / "description.txt").read_text(encoding="utf-8"), draft["description"])
        self.assertEqual(len(list(export.glob("*.jpg"))), len(draft["photo_order"]))
        row = next(d for d in self.json_request("GET", "/api/drafts")[1] if d["id"] == draft["id"])
        self.assertNotIn("approve_block", row)
        status, reopened = self.json_request("POST", f"{path}/reopen")   # the list's Undo
        self.assertEqual((status, reopened["status"]), (200, "draft"))

    def test_list_says_why_a_draft_cannot_be_quick_approved(self):
        status, created = self.upload()
        draft = self.wait_until_done(created["id"])
        path = f"/api/drafts/{draft['id']}"
        with patch.object(self.app.client, "chat", side_effect=OllamaError("Text model unavailable")):
            self.assertEqual(self.json_request("POST", f"{path}/facts", {"facts": {"colour": "Silver"}})[0], 202)
            self.wait_until_done(draft["id"])
        row = next(d for d in self.json_request("GET", "/api/drafts")[1] if d["id"] == draft["id"])
        self.assertIn("Retry the description", row["approve_block"])
        status, result = self.json_request("POST", f"{path}/approve", {})
        self.assertEqual(status, 400)
        self.assertIn("Retry the description", result["error"])

    def test_approve_refused_after_failed_rewrite(self):
        status, created = self.upload()
        self.assertEqual(status, 202)
        draft = self.wait_until_done(created["id"])
        self.assertEqual(draft["status"], "draft")
        path = f"/api/drafts/{draft['id']}"
        correction = {"facts": {"colour": "Silver"}}
        with patch.object(self.app.client, "chat", side_effect=OllamaError("Text model unavailable")):
            self.assertEqual(self.json_request("POST", f"{path}/facts", correction)[0], 202)
            failed = self.wait_until_done(draft["id"])
        self.assertEqual(failed["status"], "draft")
        self.assertTrue(failed["rewrite_failed"])
        self.assertIn("Text model unavailable", " ".join(failed["problems"]))
        self.assertEqual(failed["description"], draft["description"])
        status, result = self.json_request("POST", f"{path}/approve", draft)
        self.assertEqual(status, 400)
        self.assertIn("Retry the description", result["error"])
        self.assertEqual(self.json_request("GET", path)[1], failed)
        self.assertFalse((self.app.store.output_root / draft["id"]).exists())

        self.assertEqual(self.json_request("POST", f"{path}/facts", correction)[0], 202)
        rewritten = self.wait_until_done(draft["id"])
        self.assertFalse(rewritten["rewrite_failed"])
        self.assertEqual(rewritten["facts"]["colour"], "Silver")
        status, approved = self.json_request("POST", f"{path}/approve", rewritten)
        self.assertEqual((status, approved["status"]), (200, "approved"))
        self.assertTrue(Path(approved["export_dir"]).is_dir())

    def test_approve_refused_after_failed_first_description_until_retry(self):
        chat = self.app.client.chat

        def fail_text_chat(messages, **kwargs):
            if not messages[-1].get("images"):
                raise OllamaError("Text model unavailable")
            return chat(messages, **kwargs)

        with patch.object(self.app.client, "chat", side_effect=fail_text_chat):
            status, created = self.upload()
            self.assertEqual(status, 202)
            draft = self.wait_until_done(created["id"])
        self.assertEqual(draft["status"], "draft")
        self.assertTrue(draft["rewrite_failed"])
        self.assertIn("Text model unavailable", " ".join(draft["problems"]))
        self.assertTrue(draft["photo_order"])
        path = f"/api/drafts/{draft['id']}"
        status, result = self.json_request("POST", f"{path}/approve", {
            "title": "Owner title", "description": "Owner description", "photo_order": draft["photo_order"],
        })
        self.assertEqual(status, 400)
        self.assertIn("Retry the description", result["error"])
        self.assertEqual(self.json_request("GET", path)[1], draft)
        self.assertFalse((self.app.store.output_root / draft["id"]).exists())

        # Retry with no fact changes: the rewrite succeeds and approval works.
        self.assertEqual(self.json_request("POST", f"{path}/facts", {"facts": {}, "confirm": []})[0], 202)
        retried = self.wait_until_done(draft["id"])
        self.assertFalse(retried["rewrite_failed"])
        status, approved = self.json_request("POST", f"{path}/approve", retried)
        self.assertEqual((status, approved["status"]), (200, "approved"))

    def test_approve_refused_after_failed_processing(self):
        with patch("agents.automotive_sales.agent.extract_mod.extract", side_effect=RuntimeError("Vision model unavailable")):
            status, created = self.upload()
            self.assertEqual(status, 202)
            draft = self.wait_until_done(created["id"])
        self.assertEqual(draft["status"], "error")
        self.assertIn("Vision model unavailable", " ".join(draft["warnings"]))
        path = f"/api/drafts/{draft['id']}"
        status, result = self.json_request("POST", f"{path}/approve", {
            "title": "Owner title", "description": "Owner description", "photo_order": draft.get("photo_order", []),
        })
        self.assertEqual(status, 400)
        self.assertIn("Processing failed", result["error"])
        self.assertEqual(self.json_request("GET", path)[1], draft)
        self.assertFalse((self.app.store.output_root / draft["id"]).exists())

    # ---- Milestone 04: vehicle form handoff (the Muse package) ----
    def handoff_draft(self, vin):
        lines = EXTRACTION["text_lines"] + [f"VIN: {vin}", "Stock #: SYN4410"]
        with patch.dict(EXTRACTION, {"text_lines": lines}):
            status, created = self.upload()
            self.assertEqual(status, 202)
            draft = self.wait_until_done(created["id"])
        self.assertEqual(draft["status"], "draft", draft["warnings"])
        self.addCleanup(self.app.postings.upsert, draft["id"], status="removed")
        return draft

    def test_vehicle_handoff_fields(self):
        draft = self.handoff_draft(synthetic_vin("3SYNKXA01SY000001"))
        path = f"/api/drafts/{draft['id']}"
        status, state = self.json_request("GET", f"{path}/package")
        self.assertEqual(status, 200)
        package = state["package"]
        self.assertEqual((package["category"], package["vehicle_type"]), ("Vehicle", "Car/Truck"))
        self.assertEqual((package["year"], package["make"], package["model"], package["trim"]), (2026, "Kia", "Sportage", "LX"))
        self.assertEqual((package["mileage_km"], package["body_type"], package["drivetrain"], package["exterior_colour"]),
                         (11162, "SUV", "AWD", "Grey"))
        self.assertEqual((package["vin"], package["stock_number"]), (synthetic_vin("3SYNKXA01SY000001"), "SYN4410"))
        # Sale price and weekly financing stay apart: the price field is the weekly payment on the Weekly tab (owner, 2026-11-19 and 2026-11-22).
        self.assertEqual((package["price"], package["weekly_payment"], state["purchase_price"]), (121, 121, 29995))
        self.assertNotIn("29995", json.dumps(package))
        self.assertNotIn("29,995", json.dumps(package))
        self.assertFalse(package["approved_by_george"])
        self.assertFalse(state["ready"])
        checks = {c["label"]: c for c in state["checks"]}
        self.assertFalse(checks["Ad text approved by George"]["ok"])
        self.assertIn("Fuel type", checks["Marketplace form fields filled"]["detail"])

        status, state = self.json_request("PUT", f"{path}/vehicle", {"fuel_type": "Gas"})
        self.assertEqual((status, state["package"]["fuel_type"]), (200, "Gas"))
        self.assertTrue({c["label"]: c for c in state["checks"]}["Marketplace form fields filled"]["ok"])
        status, error = self.json_request("PUT", f"{path}/vehicle", {"vin": "NOTAVIN"})
        self.assertEqual(status, 400, error)
        status, draft_after = self.json_request("GET", path)
        self.assertEqual(draft_after["description"], draft["description"], "package details never touch the ad text")

    def test_vehicle_handoff_approved_content(self):
        vin = synthetic_vin("3SYNKXA01SY000002")
        draft = self.handoff_draft(vin)
        path = f"/api/drafts/{draft['id']}"
        self.json_request("PUT", f"{path}/vehicle", {"fuel_type": "Gas"})
        reviewed = {"title": draft["title"], "description": draft["description"],
                    "photo_order": ["photo_03.jpg", "photo_01.jpg"]}
        photos = [self.request("GET", f"{path}/photos/{name}")[2] for name in reviewed["photo_order"]]
        status, approved = self.json_request("POST", f"{path}/approve", reviewed)
        self.assertEqual((status, approved["status"]), (200, "approved"))

        export = Path(approved["export_dir"])
        package = json.loads((export / "package.json").read_text(encoding="utf-8"))
        self.assertEqual(package["description"], reviewed["description"])
        self.assertEqual(package["title"], reviewed["title"])
        self.assertTrue(package["approved_by_george"])
        self.assertEqual(package["photos"], ["01.jpg", "02.jpg"])
        self.assertEqual(sorted(p.name for p in export.glob("*.jpg")), ["01.jpg", "02.jpg"])
        for position, expected in enumerate(photos, start=1):
            self.assertEqual((export / f"{position:02d}.jpg").read_bytes(), expected)
        self.assertNotIn(draft["screenshot"], json.dumps(package))
        self.assertNotIn("photo_02", json.dumps(package), "a photo left out of the ad is not in the package")
        self.assertEqual(self.app.postings.get(draft["id"])["status"], "ready")

        status, state = self.json_request("POST", f"{path}/posting", {"status": "sent"})
        self.assertEqual((status, state["posting"]["status"]), (200, "sent"))
        status, _ = self.json_request("PUT", f"{path}/vehicle", {"condition": "Good"})
        self.assertEqual(status, 400, "details are locked once sent to Muse")

        # The same car again: held as a duplicate (waiting cars with Muse no longer hold it).
        second = self.handoff_draft(vin)
        second_path = f"/api/drafts/{second['id']}"
        self.json_request("PUT", f"{second_path}/vehicle", {"fuel_type": "Gas"})
        status, approved2 = self.json_request("POST", f"{second_path}/approve",
                                              {"title": second["title"], "description": second["description"],
                                               "photo_order": second["photo_order"]})
        self.assertEqual(status, 200)
        status, state2 = self.json_request("GET", f"{second_path}/package")
        self.assertFalse(state2["ready"])
        self.assertTrue(any("Same VIN" in reason for reason in state2["duplicates"]))
        self.assertEqual(state2["holds"], [])
        self.assertFalse((Path(approved2["export_dir"]) / "package.json").exists())
        status, _ = self.json_request("POST", f"{second_path}/posting", {"status": "sent"})
        self.assertEqual(status, 400)

        status, state = self.json_request("POST", f"{path}/posting",
                                          {"status": "live", "url": "https://www.facebook.com/marketplace/item/900000000000001/"})
        self.assertEqual((status, state["posting"]["listing_id"]), (200, "900000000000001"))
        self.assertFalse(state["inbox_on"], "no Resend to Muse button without the inbox")
        status, _ = self.json_request("POST", f"{path}/resend", {"note": "x"})
        self.assertEqual(status, 400)
        status, state2 = self.json_request("GET", f"{second_path}/package")
        self.assertEqual([t["draft_id"] for t in state2["replaceable"]], [draft["id"]])
        status, state2 = self.json_request("POST", f"{second_path}/duplicate-override", {"replace": True})
        self.assertEqual(status, 200)
        self.assertTrue(state2["ready"], state2)
        self.assertEqual([t["live_url"] for t in state2["duplicate_override"]["replaces"]],
                         ["https://www.facebook.com/marketplace/item/900000000000001/"])
        status, state2 = self.json_request("POST", f"{second_path}/duplicate-override", {"reason": "Test listing"})
        self.assertEqual(status, 200)
        self.assertTrue(state2["ready"], state2)
        self.assertTrue((Path(approved2["export_dir"]) / "package.json").exists())

    def test_delete_moves_draft_to_recently_deleted_and_removes_the_exported_package(self):
        _, created = self.upload()
        draft = self.wait_until_done(created["id"])
        path = f"/api/drafts/{draft['id']}"
        status, approved = self.json_request("POST", f"{path}/approve",
                                             {"title": draft["title"], "description": draft["description"],
                                              "photo_order": draft["photo_order"]})
        self.assertEqual(status, 200)
        export = Path(approved["export_dir"])
        self.assertTrue(export.is_dir())

        status, result = self.json_request("DELETE", path)
        self.assertEqual((status, result["id"]), (200, draft["id"]))
        self.assertFalse(export.exists())
        self.assertFalse((self.app.store.root / draft["id"]).exists())
        self.assertTrue((self.app.store.trash_root / draft["id"] / "photos").is_dir())
        self.assertEqual(self.json_request("GET", path)[0], 404)
        self.assertNotIn(draft["id"], [d["id"] for d in self.json_request("GET", "/api/drafts")[1]])
        trash = self.json_request("GET", "/api/trash")[1]
        entry = next(item for item in trash if item["id"] == draft["id"])
        self.assertEqual((entry["title"], entry["status"]), (draft["title"], "approved"))
        self.assertTrue(entry["deleted_at"])
        self.assertEqual(self.json_request("DELETE", path)[0], 400)  # already deleted

    def test_restore_returns_a_deleted_draft_and_reopens_an_approved_one(self):
        _, created = self.upload()
        draft = self.wait_until_done(created["id"])
        path = f"/api/drafts/{draft['id']}"
        self.json_request("POST", f"{path}/approve", {"title": draft["title"], "description": draft["description"],
                                                      "photo_order": draft["photo_order"]})
        self.json_request("DELETE", path)
        status, restored = self.json_request("POST", f"/api/trash/{draft['id']}/restore")
        self.assertEqual((status, restored["status"]), (200, "draft"))  # approved ads return editable
        self.assertNotIn("deleted_at", restored)
        self.assertEqual(self.json_request("GET", path)[1]["title"], draft["title"])
        self.assertNotIn(draft["id"], [item["id"] for item in self.json_request("GET", "/api/trash")[1]])
        status, _, image = self.request("GET", f"{path}/photos/{draft['photo_order'][0]}")
        self.assertEqual(status, 200)
        self.assertTrue(image)
        self.assertEqual(self.json_request("POST", f"/api/trash/{draft['id']}/restore")[0], 400)  # no longer deleted
        self.json_request("DELETE", path)  # leave the shared store clean for other tests
        self.json_request("DELETE", "/api/trash")

    def test_permanent_delete_of_one_and_of_all(self):
        ids = []
        for _ in range(3):
            _, created = self.upload()
            ids.append(self.wait_until_done(created["id"])["id"])
            self.json_request("DELETE", f"/api/drafts/{ids[-1]}")
        in_trash = {item["id"] for item in self.json_request("GET", "/api/trash")[1]}
        self.assertTrue(set(ids) <= in_trash)

        status, result = self.json_request("DELETE", f"/api/trash/{ids[0]}")
        self.assertEqual((status, result), (200, {"deleted": ids[0]}))
        self.assertFalse((self.app.store.trash_root / ids[0]).exists())
        in_trash = {item["id"] for item in self.json_request("GET", "/api/trash")[1]}
        self.assertNotIn(ids[0], in_trash)
        self.assertTrue({ids[1], ids[2]} <= in_trash)
        self.assertEqual(self.json_request("DELETE", f"/api/trash/{ids[0]}")[0], 400)

        status, result = self.json_request("DELETE", "/api/trash")
        self.assertEqual(status, 200)
        self.assertGreaterEqual(result["deleted"], 2)
        self.assertEqual(self.json_request("GET", "/api/trash")[1], [])
        for draft_id in ids:
            self.assertFalse((self.app.store.trash_root / draft_id).exists())

    def test_trash_endpoints_need_the_app_header(self):
        self.assertEqual(self.request("DELETE", "/api/trash")[0], 403)
        self.assertEqual(self.request("POST", "/api/trash/20260101-000000-abcdef/restore")[0], 403)
        self.assertEqual(self.request("DELETE", "/api/trash/20260101-000000-abcdef")[0], 403)

    def test_delete_needs_the_app_header_and_is_refused_while_processing(self):
        _, created = self.upload()
        draft = self.wait_until_done(created["id"])
        path = f"/api/drafts/{draft['id']}"
        self.assertEqual(self.request("DELETE", path)[0], 403)
        self.assertTrue((self.app.store.root / draft["id"]).is_dir())

        stored = self.app.store.load(draft["id"])
        stored["status"] = "processing"
        self.app.store.save(stored)
        status, result = self.json_request("DELETE", path)
        self.assertEqual(status, 400)
        self.assertIn("still being built", result["error"])
        self.assertTrue((self.app.store.root / draft["id"]).is_dir())

        stored["status"] = "draft"
        self.app.store.save(stored)
        self.assertEqual(self.json_request("DELETE", path)[0], 200)
        self.assertEqual(self.json_request("DELETE", "/api/trash")[0], 200)

    def test_reopen_makes_an_approved_draft_editable_and_drops_the_old_package(self):
        _, created = self.upload()
        draft = self.wait_until_done(created["id"])
        path = f"/api/drafts/{draft['id']}"
        self.assertEqual(self.json_request("POST", f"{path}/reopen")[0], 400)  # only approved drafts reopen
        edits = {"title": draft["title"], "description": draft["description"], "photo_order": draft["photo_order"]}
        _, approved = self.json_request("POST", f"{path}/approve", edits)
        export = Path(approved["export_dir"])
        self.assertTrue(export.is_dir())
        self.assertEqual(self.json_request("PUT", path, edits)[0], 400)  # approved drafts are locked

        status, reopened = self.json_request("POST", f"{path}/reopen")
        self.assertEqual((status, reopened["status"]), (200, "draft"))
        self.assertNotIn("export_dir", reopened)
        self.assertFalse(export.exists())
        edits["title"] = "Edited after approval"
        status, saved = self.json_request("PUT", path, edits)
        self.assertEqual((status, saved["title"]), (200, "Edited after approval"))
        status, again = self.json_request("POST", f"{path}/approve", edits)
        self.assertEqual((status, again["status"]), (200, "approved"))
        self.assertEqual((Path(again["export_dir"]) / "title.txt").read_text(encoding="utf-8"), "Edited after approval")

    def test_bad_uploads_are_rejected(self):
        status, data = self.upload(payment="abc")
        self.assertEqual(status, 400)
        self.assertIn("price", data["error"])
        content_type, body = multipart({"payment": "121"}, [("photos", "a.jpg", b"x")])
        status, _, data = self.request("POST", "/api/drafts", body, {"Content-Type": content_type, "X-Car-Agent": "1"})
        self.assertEqual(status, 400)
        self.assertIn("screenshot", json.loads(data)["error"])

    def test_parse_multipart(self):
        content_type, body = multipart({"payment": "99"}, [("photos", "a.jpg", b"\x00\x01"), ("photos", "b.jpg", b"\x02")])
        fields, files = parse_multipart(content_type, body)
        self.assertEqual(fields, {"payment": "99"})
        self.assertEqual(files["photos"], [("a.jpg", b"\x00\x01"), ("b.jpg", b"\x02")])


if __name__ == "__main__":
    unittest.main()
