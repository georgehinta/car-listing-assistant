"""Tests for agents.automotive_sales.listing (no model needed except the stubbed client)."""

import json
import unittest
from pathlib import Path

from agents.automotive_sales.listing import (
    Contact, VehicleFacts, generate, normalize_drivetrain, normalize_engine, phone_emoji, render,
    spec_line, validate_fields, validate_rendered,
)
from services.ollama_client import ChatResult, OllamaError

ROOT = Path(__file__).resolve().parent.parent
GOLDEN = (ROOT / "tests/fixtures/listings/2026_kia_sportage_lx.expected.txt").read_text(encoding="utf-8")
CONTACT = Contact(name="Alex", phone="555-0100-0199", hours="10AM to 6PM")  # synthetic, matches the golden file

KIA = VehicleFacts(year=2026, make="Kia", model="Sportage", trim="LX", kilometres=11162, engine="2.5L 4Cyl",
                   drivetrain="AWD", colour="Gray", body="SUV", history="One owner, no reported accidents")
GOOD_DESCRIPTION = ("Clean grey exterior with one owner and no reported accidents. "
                    "This Sportage LX comes with AWD and only 11,162 km on it.")


def result(payload) -> ChatResult:
    text = payload if isinstance(payload, str) else json.dumps(payload)
    return ChatResult(model="qwen3:8b", text=text, thinking="", done_reason="stop", prompt_tokens=150,
                      output_tokens=60, latency_ms=900.0, total_ms=880.0, load_ms=1.0, prompt_eval_ms=50.0,
                      eval_ms=800.0, raw={})


class StubClient:
    def __init__(self, *payloads):
        self.payloads = list(payloads)
        self.prompts = []

    def chat(self, messages, **kwargs):
        self.prompts.append(messages[-1]["content"])
        return result(self.payloads.pop(0))


class RenderTest(unittest.TestCase):
    def test_reproduces_golden_example_exactly(self):
        text = render(KIA, "Reliable SUV", GOOD_DESCRIPTION, 121, CONTACT)
        self.assertEqual(text, GOLDEN)
        self.assertEqual(validate_rendered(text), [])

    def test_normalizers(self):
        self.assertEqual(normalize_engine("6.4L 8Cyl"), "6.4L 8-Cyl")
        self.assertEqual(normalize_engine("4 Cylinder Engine 1.5L - 4 cyl."), "1.5L 4-Cyl")
        self.assertEqual(normalize_engine("3.5L V6 EcoBoost"), "3.5L V6 EcoBoost")
        self.assertEqual(normalize_drivetrain("4×4"), "4x4")
        self.assertEqual(normalize_drivetrain("All Wheel Drive"), "AWD")
        self.assertIsNone(normalize_drivetrain(None))

    def test_spec_line_leaves_out_missing_parts(self):
        self.assertEqual(spec_line(VehicleFacts(kilometres=92140, engine="1.8L 4Cyl")), "92,140 KM | 1.8L 4-Cyl")

    def test_phone_emoji(self):
        self.assertEqual(phone_emoji("604-5"), "6️⃣0️⃣4️⃣-5️⃣")

    def test_validate_rendered_catches_layout_and_fixed_text_changes(self):
        text = render(KIA, "RELIABLE SUV", GOOD_DESCRIPTION, 121, CONTACT)
        self.assertTrue(validate_rendered(text.replace("CLEAN TITLE!!", "CLEAN TITLE!")))
        self.assertTrue(validate_rendered(text + "\n"))
        self.assertTrue(validate_rendered(text.replace("\n\n💰", "\n💰")))


class ValidateFieldsTest(unittest.TestCase):
    def test_golden_fields_pass(self):
        self.assertEqual(validate_fields(KIA, "RELIABLE SUV", GOOD_DESCRIPTION), [])

    def test_unsupported_claims_are_caught(self):
        bare = VehicleFacts(year=2019, make="Toyota", model="Corolla", kilometres=92140, engine="1.8L 4Cyl",
                            colour="White")
        cases = {
            "This brand new Corolla is one owner. It has AWD.": ["brand new", "one owner", "drivetrain"],
            "A black Corolla with 92,140 km. Priced to sell at $15,995.": ["colour \"black\"", "price", "$"],
            "Great Corolla with a warranty. Accident free and ready.": ["warrant", "accident"],
            "Only one sentence here.": ["2 to 3 sentences"],
            "A white sedan in excellent condition. Low mileage too.": ["excellent", "condition", "low mileage"],
        }
        for description, expected in cases.items():
            problems = " ".join(validate_fields(bare, "RELIABLE SEDAN", description))
            for fragment in expected:
                self.assertIn(fragment, problems, description)

    def test_tagline_rules(self):
        problems = " ".join(validate_fields(KIA, "Reliable family SUV for you", GOOD_DESCRIPTION))
        self.assertIn("2 to 4 words", problems)
        self.assertIn("ALL CAPS", problems)

    def test_invented_numbers_are_caught(self):
        problems = validate_fields(KIA, "RELIABLE SUV", "Gets 30 mpg on the highway. Only 11,162 km.")
        self.assertTrue(any("30" in p for p in problems))


class GenerateTest(unittest.TestCase):
    def test_retries_with_feedback_then_renders(self):
        client = StubClient(
            {"tagline": "BRAND NEW SUV", "description": "A brand new Sportage. Priced right."},
            {"tagline": "reliable suv", "description": GOOD_DESCRIPTION.replace("grey", "gray")},
        )
        listing = generate(client, KIA, 121, CONTACT)
        self.assertEqual(listing.attempts, 2)
        self.assertIn("problems", client.prompts[1])
        self.assertEqual(listing.problems, [])
        self.assertEqual(listing.description, GOLDEN, "tagline uppercased, Canadian spelling applied")
        self.assertEqual(listing.title, "2026 Kia Sportage LX")

    def test_reports_problems_when_retries_fail(self):
        bad = {"tagline": "BRAND NEW", "description": "Brand new. Mint."}
        listing = generate(StubClient(bad, bad), KIA, 121, CONTACT, max_attempts=2)
        self.assertEqual(listing.attempts, 2)
        self.assertTrue(listing.problems)

    def test_failed_checks_on_every_attempt_are_a_generation_failure(self):
        bad = {"tagline": "BRAND NEW", "description": "Brand new. Mint."}
        listing = generate(StubClient(bad, bad), KIA, 121, CONTACT, max_attempts=2)
        self.assertIn("no reply passed the checks", listing.generation_error)

    def test_earlier_text_does_not_survive_a_later_unreadable_reply(self):
        bad = {"tagline": "BRAND NEW", "description": "Brand new. Mint."}
        listing = generate(StubClient(bad, "not json"), KIA, 121, CONTACT, max_attempts=2)
        self.assertEqual(listing.attempts, 2)
        self.assertIsNotNone(listing.generation_error)
        self.assertEqual(listing.problems[0], listing.generation_error)
        self.assertGreater(len(listing.problems), 1, "the first reply's problems are still reported")

    def test_model_error_is_a_generation_failure(self):
        class Down:
            def chat(self, messages, **kwargs):
                raise OllamaError("connection refused")
        listing = generate(Down(), KIA, 121, CONTACT)
        self.assertIn("connection refused", listing.generation_error)

    def test_owner_retry_uses_fresh_seeds(self):
        seeds = []

        class Recorder(StubClient):
            def chat(self, messages, **kwargs):
                seeds.append(kwargs["options"]["seed"])
                return super().chat(messages, **kwargs)

        reply = {"tagline": "reliable suv", "description": GOOD_DESCRIPTION}
        generate(Recorder(reply), KIA, 121, CONTACT, retry=0)
        generate(Recorder(reply), KIA, 121, CONTACT, retry=1)
        self.assertNotEqual(seeds[0], seeds[1])

    def test_passing_reply_has_no_generation_error(self):
        listing = generate(StubClient({"tagline": "reliable suv", "description": GOOD_DESCRIPTION}), KIA, 121, CONTACT)
        self.assertIsNone(listing.generation_error)

    def test_prompt_contains_only_confirmed_facts(self):
        client = StubClient({"tagline": "RELIABLE SEDAN", "description": "One. Two."})
        generate(client, VehicleFacts(year=2019, make="Toyota", model="Corolla", kilometres=92140), 121, CONTACT,
                 max_attempts=1)
        prompt = client.prompts[0]
        self.assertIn("2019 Toyota Corolla", prompt)
        for absent in ("Drivetrain", "Colour", "History", "Engine"):
            self.assertNotIn(absent, prompt)


if __name__ == "__main__":
    unittest.main()
