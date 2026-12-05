"""Tests for the cross-checks in agents.automotive_sales.extract (no model needed)."""

import base64
import io
import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from agents.automotive_sales.extract import MAX_ATTEMPTS, TARGET_LONG_EDGE, check, extract, prepare_image
from services.ollama_client import ChatResult, InvalidJSONError

LINES = [
    "2020 Jeep Grand Cherokee SRT", "SRT 4×4", "VIN: SYNTH0000000000009", "SUV", "6.4L 8Cyl", "Gray",
    "71,240 km", "CARFAX", "VIEW REPORT", "Low Kilometres", "Purchase Price", "$58,450",
]


def raw(**overrides):
    values = {
        "text_lines": LINES, "year": 2020, "make": "Jeep", "model": "Grand Cherokee", "trim": "SRT",
        "kilometres": 71240, "price": 58450, "engine": "6.4L 8 Cyl", "drivetrain": "4x4", "transmission": None,
        "colour": "Gray", "body": "SUV", "history": None, "features": [], "badges": ["Low Kilometres"],
    }
    values.update(overrides)
    return values


class CheckTest(unittest.TestCase):
    def test_values_found_in_text_are_confirmed(self):
        e = check(raw())
        for name in ["year", "make", "model", "trim", "kilometres", "price", "engine", "drivetrain", "colour", "body"]:
            self.assertEqual(e.fields[name].status, "confirmed", name)
        self.assertEqual(e.confirmed("drivetrain"), "4x4", "x and × are treated alike")
        self.assertEqual(e.fields["badges"].value, ["Low Kilometres"])
        self.assertEqual(e.fields["transmission"].status, "missing")
        self.assertEqual(e.warnings, [])

    def test_value_not_in_text_is_uncertain_and_not_usable(self):
        e = check(raw(kilometres=48500, colour="Silver"))
        self.assertEqual(e.fields["kilometres"].status, "uncertain")
        self.assertIsNone(e.confirmed("kilometres"))
        self.assertEqual(e.fields["colour"].status, "uncertain")
        self.assertTrue(any("Kilometres" in w for w in e.warnings))

    def test_implausible_numbers_are_uncertain(self):
        e = check(raw(year=2091, price=12))
        self.assertEqual(e.fields["year"].status, "uncertain")
        self.assertEqual(e.fields["price"].status, "uncertain")

    def test_numbers_given_as_strings_are_parsed(self):
        e = check(raw(kilometres="71,240 km", price="$58,450"))
        self.assertEqual(e.confirmed("kilometres"), 71240)
        self.assertEqual(e.confirmed("price"), 58450)

    def test_missing_price_is_read_from_the_labelled_price_line(self):
        # Invented values: the model copied the price line but left the price field empty.
        same_line = LINES[:-2] + ["Total Vehicle Sale Price $27,350", "Admin Fee", "+$499", "$27,350", "-$1,250"]
        self.assertEqual(check(raw(text_lines=same_line, price=None)).confirmed("price"), 27350)
        next_line = LINES[:-2] + ["Total Vehicle Sale Price", "$47,500", "Admin Fee", "Provincial Levy"]
        self.assertEqual(check(raw(text_lines=next_line, price=None)).confirmed("price"), 47500)

    def test_payment_lines_are_not_taken_as_the_price(self):
        lines = LINES[:-2] + ["Finance from", "$369 / bw", "Lease price $372 / bw"]
        self.assertEqual(check(raw(text_lines=lines, price=None)).fields["price"].status, "missing")

    def test_report_link_is_not_history(self):
        self.assertEqual(check(raw(history="CARFAX VIEW REPORT")).fields["history"].status, "missing")
        lines = LINES + ["One owner, no reported accidents"]
        e = check(raw(text_lines=lines, history="One owner, no reported accidents"))
        self.assertEqual(e.confirmed("history"), "One owner, no reported accidents")

    def test_invented_list_items_and_duplicated_fields_are_dropped(self):
        e = check(raw(features=["Sunroof", "None"], badges=["Low Kilometres", "SRT", None, "null", "CARFAX", "VIEW REPORT"]))
        self.assertEqual(e.fields["features"].status, "missing")
        self.assertIn("Sunroof", e.fields["features"].note)
        self.assertEqual(e.fields["badges"].value, ["Low Kilometres"])

    def test_missing_key_fields_warn(self):
        e = check(raw(make=None, kilometres=None, text_lines=[]))
        self.assertTrue(any("Make" in w for w in e.warnings))
        self.assertTrue(any("Kilometres" in w for w in e.warnings))
        self.assertTrue(any("no readable text" in w for w in e.warnings))

    def test_prepare_image_scales_long_edge(self):
        with tempfile.TemporaryDirectory() as tmp:
            for size in [(365, 730), (1179, 2532)]:
                path = Path(tmp) / f"{size[0]}.png"
                Image.new("RGB", size, "white").save(path)
                with Image.open(io.BytesIO(base64.b64decode(prepare_image(path)))) as out:
                    self.assertEqual(max(out.size), TARGET_LONG_EDGE)


def reply(text, done_reason="stop"):
    return ChatResult("stub", text, "", done_reason, 100, 10, 1.0, 1.0, 0.0, 1.0, 1.0, {})


class RetryClient:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.options = []

    def chat(self, messages, **kwargs):
        self.options.append(kwargs.get("options"))
        return self.replies.pop(0)


class ExtractRetryTest(unittest.TestCase):
    """A cold model can loop in text_lines until the output cap, cutting the JSON off (seen 2026-11-18)."""

    def shot(self, tmp):
        path = Path(tmp) / "shot.png"
        Image.new("RGB", (300, 600), "white").save(path)
        return path

    def test_truncated_output_is_retried_with_repeat_penalty(self):
        good = json.dumps(raw())
        client = RetryClient(reply('{"text_lines": ["$65,89", "$65,89", "$65,', "length"), reply(good))
        with tempfile.TemporaryDirectory() as tmp:
            extraction = extract(client, self.shot(tmp), "stub")
        self.assertEqual(extraction.confirmed("make"), "Jeep")
        self.assertEqual(len(client.options), 2)
        self.assertNotIn("repeat_penalty", client.options[0])      # first attempt keeps the benchmarked settings
        self.assertIn("repeat_penalty", client.options[1])

    def test_gives_up_after_max_attempts(self):
        client = RetryClient(*[reply('{"text_lines": ["x', "length") for _ in range(MAX_ATTEMPTS)])
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(InvalidJSONError) as caught:
            extract(client, self.shot(tmp), "stub")
        self.assertIn(f"after {MAX_ATTEMPTS} attempts", str(caught.exception))
        self.assertEqual(len(client.options), MAX_ATTEMPTS)


class RecheckTest(unittest.TestCase):
    """The transcript can skip the dollar lines while the price field is right."""

    NO_AMOUNTS = [line for line in LINES if line != "$58,450"]

    def run_extract(self, *replies):
        client = RetryClient(reply(json.dumps(raw(text_lines=self.NO_AMOUNTS))), *replies)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "shot.png"
            Image.new("RGB", (300, 600), "white").save(path)
            return extract(client, path, "stub"), client

    def test_price_found_on_recheck_is_confirmed_and_logged(self):
        extraction, client = self.run_extract(reply(json.dumps({"lines": ["Purchase Price $58,450"]})))
        self.assertEqual(extraction.confirmed("price"), 58450)
        self.assertIn("Purchase Price $58,450", extraction.text_lines)
        self.assertEqual(len(extraction.recheck_results), 1)
        self.assertEqual(len(client.options), 2)

    def test_recheck_with_another_number_keeps_price_uncertain(self):
        extraction, _ = self.run_extract(reply(json.dumps({"lines": ["Finance from $345"]})))
        self.assertIsNone(extraction.confirmed("price"))
        self.assertEqual(extraction.fields["price"].status, "uncertain")

    def test_broken_recheck_keeps_price_uncertain(self):
        extraction, _ = self.run_extract(reply('{"lines": ["Purch', "length"))
        self.assertEqual(extraction.fields["price"].status, "uncertain")

    def test_no_recheck_when_everything_is_in_the_transcript(self):
        client = RetryClient(reply(json.dumps(raw())))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "shot.png"
            Image.new("RGB", (300, 600), "white").save(path)
            extraction = extract(client, path, "stub")
        self.assertEqual(extraction.confirmed("price"), 58450)
        self.assertEqual(len(client.options), 1)
        self.assertEqual(extraction.recheck_results, [])


if __name__ == "__main__":
    unittest.main()
