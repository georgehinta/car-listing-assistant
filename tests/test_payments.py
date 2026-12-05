"""Payment calculator: Scotiabank's formula, the owner's financing rules and the ad's payment line."""

import unittest

from agents.automotive_sales import payments
from agents.automotive_sales.agent import apply_payment_estimate
from agents.automotive_sales.drafts import set_payment_in_text


def amortized(principal, annual_pct, payments_per_year, count):
    """Textbook annuity payment, written independently of the module under test."""
    r = annual_pct / 100 / payments_per_year
    return principal * r / (1 - (1 + r) ** -count)


def draft_with(price=None, price_status="confirmed", year=2022, payment=None):
    fields = {"price": {"value": price, "status": price_status}, "year": {"value": year, "status": "confirmed"}}
    return {"weekly_payment": payment, "extraction": {"fields": fields}}


class ScotiabankFormulaTest(unittest.TestCase):
    def test_matches_the_annuity_formula_for_every_frequency(self):
        result = payments.calculate(32000, 12, 6.36, 84)
        self.assertEqual(result["amount_financed"], 35840.0)
        self.assertAlmostEqual(result["monthly"], amortized(35840, 6.36, 12, 84), places=2)
        self.assertAlmostEqual(result["biweekly"], amortized(35840, 6.36, 26, 84 * 26 / 12), places=2)
        self.assertAlmostEqual(result["weekly"], amortized(35840, 6.36, 52, 84 * 52 / 12), places=2)
        self.assertEqual(result["weekly"], 122.06)
        self.assertAlmostEqual(result["weekly_interest"], amortized(35840, 6.36, 52, 364) * 364 - 35840, places=1)

    def test_trade_in_down_payment_loan_owing_and_zero_rate(self):
        # Scotiabank: (price - trade-in) taxed, minus down payment, plus the loan still owing.
        result = payments.calculate(30000, 12, 0, 60, down=5000, trade_in=10000, owing=2000)
        self.assertAlmostEqual(result["amount_financed"], 20000 * 1.12 - 5000 + 2000, places=2)
        self.assertEqual(result["monthly"], round(19400 / 60, 2))
        self.assertEqual(result["weekly_interest"], 0.0)

    def test_rejects_bad_input(self):
        for kwargs in ({"months": 0}, {"months": 200}, {"price": -1}):
            args = {"price": 30000, "tax_pct": 12, "rate_pct": 6, "months": 60} | kwargs
            with self.assertRaises(payments.PaymentError):
                payments.calculate(**args)


class OwnerRulesTest(unittest.TestCase):
    def test_terms_by_model_year(self):
        cases = {2026: 84, 2023: 84, 2022: 72, 2020: 72, 2019: 60, 2017: 60, 2016: 48, 2015: 48, None: 48}
        for year, months in cases.items():
            self.assertEqual(payments.term_months(year), months, year)

    def test_markup_flat_tax_flat_rate_and_rounding_down_to_the_dollar(self):
        car = payments.estimate(30000, 2022)
        self.assertEqual((car.price, car.tax_pct, car.rate_pct, car.months), (31500, 12.0, 7.0, 72))
        self.assertEqual((car.amount_financed, car.weekly, car.weekly_payment), (35280.0, 138.56, 138))
        self.assertEqual(payments.estimate(27350, 2024).weekly_payment, 112)      # invented: 112.35
        self.assertEqual(payments.estimate(80000, 2025).tax_pct, 12.0)  # no higher tax band any more
        self.assertEqual(payments.dollars_down(139.68), 139)   # owner, 2026-11-28: always round down
        self.assertEqual(payments.dollars_down(139.999999), 140)
        self.assertIn("rounded down to $138", car.explanation)

    def test_new_plug_in_hybrid_example(self):
        # Invented example: a 2026 car listed at $61,250. Scotiabank-style maths gives 244.36.
        car = payments.estimate(61250, 2026)
        self.assertEqual((car.price, car.months, car.weekly, car.weekly_payment), (62750, 84, 244.36, 244))
        self.assertAlmostEqual(car.weekly, amortized(62750 * 1.12, 7, 52, 84 * 52 / 12), places=2)

    def test_cash_price_rule_under_12000(self):
        self.assertTrue(payments.estimate(11999, 2015).cash_price)
        self.assertFalse(payments.estimate(12000, 2015).cash_price)
        self.assertIn("cash price", payments.estimate(9500, 2014).explanation)


class DraftPaymentTest(unittest.TestCase):
    def test_typed_payment_is_kept(self):
        draft = draft_with(price=30000, payment=150)
        self.assertEqual(apply_payment_estimate(draft), [])
        self.assertEqual(draft["weekly_payment"], 150)

    def test_calculated_from_confirmed_price(self):
        draft = draft_with(price=30000)
        self.assertEqual(apply_payment_estimate(draft), [])
        self.assertEqual((draft["ad_price"], draft["payment_source"]), (138, "calculator"))
        self.assertIn("72 months", draft["payment_estimate"]["explanation"])

    def test_uncertain_or_missing_price_asks_the_owner(self):
        for draft in (draft_with(price=30000, price_status="uncertain"), draft_with(price=None, price_status="missing")):
            warnings = apply_payment_estimate(draft)
            self.assertIsNone(payments.ad_price(draft))
            self.assertIn("Enter it", warnings[0])

    def test_cash_price_warning(self):
        warnings = apply_payment_estimate(draft_with(price=9500, year=2014))
        self.assertIn("cash price ($9,500)", warnings[0])

    def test_payment_line_replaced_without_touching_other_text(self):
        text = "Nice car.\n\n⬇️ Payments as low as $? with 0 down!\n\n🚫 Up to 6 months no payments (OAC)"
        self.assertEqual(set_payment_in_text(text, 189),
                         "Nice car.\n\n⬇️ Payments as low as $189 with 0 down!\n\n🚫 Up to 6 months no payments (OAC)")
        self.assertIn("$95 with", set_payment_in_text(set_payment_in_text(text, 189), 95))



class PriceModeTest(unittest.TestCase):
    def test_every_period_is_estimated_and_rounded(self):
        car = payments.estimate(41500, 2022)
        self.assertEqual((car.weekly_payment, car.biweekly_payment, car.monthly_payment), (189, 378, 821))
        saved = car.to_dict()
        self.assertEqual([payments.amount_for(saved, m) for m in payments.MODES], [41500, 189, 378, 821])

    def test_the_dealers_default_mode_is_used(self):
        draft = draft_with(price=41500)
        rules = dict(payments.RULES, default_mode="monthly")
        self.assertEqual(apply_payment_estimate(draft, rules), [])
        self.assertEqual((draft["price_mode"], draft["ad_price"]), ("monthly", 821))

    def test_cash_price_car_shows_the_full_price_and_says_so(self):
        draft = draft_with(price=9500, year=2014)
        warnings = apply_payment_estimate(draft)
        self.assertEqual((draft["price_mode"], draft["ad_price"]), ("full", 9500))
        self.assertIn("full price", warnings[0])

    def test_a_tab_the_owner_picked_is_kept_on_recalculation(self):
        draft = dict(draft_with(price=15000, year=2014), price_mode="weekly")
        self.assertEqual(apply_payment_estimate(draft), [])
        self.assertEqual(draft["price_mode"], "weekly")
        self.assertEqual(draft["ad_price"], payments.estimate(15000, 2014).weekly_payment)

    def test_older_ads_read_as_weekly(self):
        old = {"weekly_payment": 230}
        self.assertEqual((payments.price_mode(old), payments.ad_price(old)), ("weekly", 230))
        payments.set_ad_price(old, 99)
        self.assertEqual(old, {"ad_price": 99})

    def test_price_line_switches_between_full_price_and_payment(self):
        text = "Nice car.\n\n⬇️ Payments as low as $164 with 0 down!\n\nEnd"
        full = set_payment_in_text(text, 41500, "full")
        self.assertEqual(full, "Nice car.\n\n⬇️ Priced at $41,500!\n\nEnd")
        self.assertEqual(set_payment_in_text(full, 328, "biweekly"), text.replace("$164", "$328"))

    def test_settings_are_validated_saved_and_loaded(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            self.assertEqual(payments.load_rules(folder), payments.RULES)
            saved = payments.save_rules(folder, {"rate": "7.5", "tax": "5%", "default_mode": "biweekly",
                                                 "terms": [[2016, 60], [2024, 96]]})
            self.assertEqual((saved["rate"], saved["tax"], saved["terms"][0]), (7.5, 5.0, (2024, 96)))
            loaded = payments.load_rules(folder)
            self.assertEqual((loaded["default_mode"], loaded["price_markup"]), ("biweekly", 1500))
            self.assertEqual(payments.estimate(30000, 2024, loaded).rate_pct, 7.5)
            for bad in ({"rate": "abc"}, {"tax": 90}, {"default_mode": "daily"}, {"terms": [[2024]]}):
                with self.assertRaises(payments.PaymentError):
                    payments.save_rules(folder, bad)
            (folder / payments.SETTINGS_FILE).write_text("{broken", encoding="utf-8")
            self.assertEqual(payments.load_rules(folder), payments.RULES)

if __name__ == "__main__":
    unittest.main()
