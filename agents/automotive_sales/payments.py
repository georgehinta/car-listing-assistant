"""Ad price: Scotiabank's auto loan calculator plus the dealer's financing rules and price mode.

Scotiabank's formula (copied from its calculator script, MonthlyPaymentCalcService, 2026-11-19):
    amount financed = (price - trade-in) * (1 + tax% / 100) - down payment + loan still owing
    payment         = financed * (r + r / ((1 + r) ** n - 1))   with r = rate% / periods / 100
                                                                and n = months * periods / 12
    periods: 12 monthly, 26 bi-weekly, 52 weekly. A 0% rate pays financed / n.

The default rules, in RULES (made-up examples; set real ones on the Pricing screen):
- the price is the screenshot's price plus $1,500, with $0 down
- sales tax 12% on that total
- interest 7% for every car
- term by model year: 2023+ 84 months, 2020-2022 72, 2017-2019 60, older 48
- a car listed under $12,000 is advertised with its cash price instead of a payment
- every payment is rounded down to the whole dollar: $139.68 is $139 (owner, 2026-11-28; was nearest dollar)

Price modes (owner, 2026-11-22): an ad shows the full price, or the weekly, bi-weekly or monthly payment.
Settings holds the default; each ad can switch, and the ad text, the video and the Marketplace price follow
it. Settings can also change the rules above (DATA_DIR/pricing.json), so another dealer can use their own
rate, tax, add-on, terms and cash-price limit.
"""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass
from pathlib import Path

PERIODS = {"monthly": 12, "biweekly": 26, "weekly": 52}
RULES = {
    "price_markup": 1500,
    "tax": 12.0,
    "rate": 7.0,
    "terms": [(2023, 84), (2020, 72), (2017, 60)],   # (from model year, months); older: default_term
    "default_term": 48,
    "cash_price_below": 12000,
    "default_mode": "weekly",
}
# The ad's price modes, in the order the tabs show them. "full" is the listing price, not a payment.
MODES = {"full": "Full price", "weekly": "Weekly", "biweekly": "Bi-weekly", "monthly": "Monthly"}
PAYMENT_MODES = [mode for mode in MODES if mode != "full"]
SETTINGS_FILE = "pricing.json"


class PaymentError(ValueError):
    pass


def amount_financed(price: float, tax_pct: float, down: float = 0, trade_in: float = 0, owing: float = 0) -> float:
    return (price - trade_in) + (price - trade_in) * tax_pct / 100 - down + owing


def payment(financed: float, rate_pct: float, months: int, periods: int) -> float:
    """One payment for `periods` payments a year, as Scotiabank's calculator computes it."""
    nper = months * periods / 12
    if nper <= 0:
        raise PaymentError("The term must be at least one month.")
    if rate_pct == 0:
        return max(0.0, financed) / nper
    rate = rate_pct / periods / 100
    return max(0.0, financed) * (rate + rate / ((1 + rate) ** nper - 1))


def calculate(price: float, tax_pct: float, rate_pct: float, months: int, down: float = 0, trade_in: float = 0,
              owing: float = 0) -> dict:
    """Every result the Scotiabank calculator shows: amount financed, then each payment and its total interest."""
    for name, value in (("price", price), ("tax", tax_pct), ("rate", rate_pct), ("down payment", down),
                        ("trade-in", trade_in), ("loan owing", owing)):
        if not isinstance(value, (int, float)) or value < 0 or math.isnan(value):
            raise PaymentError(f"The {name} must be a number of 0 or more.")
    if not isinstance(months, int) or not 1 <= months <= 120:
        raise PaymentError("The term must be 1 to 120 months.")
    financed = amount_financed(price, tax_pct, down, trade_in, owing)
    result = {"amount_financed": round(financed, 2)}
    for name, periods in PERIODS.items():
        each = payment(financed, rate_pct, months, periods)
        result[name] = round(each, 2)
        result[f"{name}_interest"] = round(each * periods * months / 12 - max(0.0, financed), 2) if rate_pct else 0.0
    return result


def term_months(year: int | None, rules: dict | None = None) -> int:
    rules = rules or RULES
    for from_year, months in rules["terms"]:
        if year and year >= from_year:
            return months
    return rules["default_term"]


# ---- settings (DATA_DIR/pricing.json) ---------------------------------------------------------------

def _number(value, name: str, low: float, high: float) -> float:
    try:
        number = float(str(value).replace(",", "").replace("$", "").replace("%", "").strip())
    except ValueError:
        raise PaymentError(f"The {name} must be a number.") from None
    if math.isnan(number) or not low <= number <= high:
        raise PaymentError(f"The {name} must be from {low:g} to {high:g}.")
    return number


def clean_rules(data: dict) -> dict:
    """Validate a settings update. Keys left out keep the defaults; anything out of range is refused."""
    if not isinstance(data, dict):
        raise PaymentError("Bad pricing settings.")
    rules = dict(RULES)
    if "price_markup" in data:
        rules["price_markup"] = int(_number(data["price_markup"], "add-on", 0, 100000))
    if "tax" in data:
        rules["tax"] = _number(data["tax"], "sales tax", 0, 30)
    if "rate" in data:
        rules["rate"] = _number(data["rate"], "interest rate", 0, 40)
    if "cash_price_below" in data:
        rules["cash_price_below"] = int(_number(data["cash_price_below"], "cash-price limit", 0, 1000000))
    if "default_term" in data:
        rules["default_term"] = int(_number(data["default_term"], "term for older cars", 1, 120))
    if "default_mode" in data:
        if data["default_mode"] not in MODES:
            raise PaymentError("Pick full price, weekly, bi-weekly or monthly.")
        rules["default_mode"] = data["default_mode"]
    if "terms" in data:
        if not isinstance(data["terms"], list):
            raise PaymentError("Terms must be a list of model years and months.")
        terms = []
        for item in data["terms"]:
            if not isinstance(item, (list, tuple)) or len(item) != 2:
                raise PaymentError("Each term needs a model year and a number of months.")
            terms.append((int(_number(item[0], "model year", 1950, 2100)), int(_number(item[1], "term", 1, 120))))
        rules["terms"] = sorted(terms, reverse=True)   # newest model years first, the order term_months reads
    return rules


def load_rules(data_dir: Path | None) -> dict:
    """The dealer's saved rules, or the defaults. A damaged file falls back to the defaults."""
    path = Path(data_dir) / SETTINGS_FILE if data_dir else None
    if not path or not path.is_file():
        return dict(RULES)
    try:
        return clean_rules(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return dict(RULES)


def save_rules(data_dir: Path, data: dict) -> dict:
    """Merge an update into the saved rules and write them. Raises PaymentError for a bad value."""
    rules = clean_rules({**load_rules(data_dir), **data})
    path = Path(data_dir) / SETTINGS_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(rules, indent=2), encoding="utf-8")
    tmp.replace(path)
    return rules


# ---- the price an ad shows ----------------------------------------------------------------------------

def price_mode(draft: dict) -> str:
    """The ad's price mode. Ads made before price modes existed showed the weekly payment."""
    mode = draft.get("price_mode")
    return mode if mode in MODES else "weekly"


def ad_price(draft: dict) -> int | None:
    """The number the ad shows in its price mode. Older ads stored it as weekly_payment."""
    value = draft.get("ad_price", draft.get("weekly_payment"))
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def set_ad_price(draft: dict, amount: int | None) -> None:
    draft["ad_price"] = amount
    draft.pop("weekly_payment", None)


def price_text(mode: str, amount: int | str) -> str:
    """The ad's price line without its emoji and "!". Payments keep the owner's wording, with no period."""
    if mode == "full":
        number = f"{amount:,}" if isinstance(amount, int) else str(amount).strip().lstrip("$")
        return f"Priced at ${number}"
    return f"Payments as low as ${str(amount).strip().lstrip('$')} with 0 down"


@dataclass
class Estimate:
    listing_price: int
    price: int               # listing price + markup, the price financed
    tax_pct: float
    rate_pct: float
    months: int
    amount_financed: float
    weekly: float            # exact, as the calculator shows it
    weekly_payment: int      # rounded down to the whole dollar
    cash_price: bool         # under the cash-price limit: advertise the price, not a payment
    explanation: str
    biweekly: float = 0.0
    biweekly_payment: int = 0
    monthly: float = 0.0
    monthly_payment: int = 0

    def to_dict(self) -> dict:
        return asdict(self)


def dollars_down(amount: float) -> int:
    return math.floor(round(amount, 2))   # cents first, so 139.999999 from float maths still reads as $140


def amount_for(estimate: dict | None, mode: str) -> int | None:
    """The ad's number in `mode`, from a saved estimate (Estimate.to_dict())."""
    if not estimate:
        return None
    if mode == "full":
        return estimate.get("listing_price") or None
    return estimate.get(f"{mode}_payment") or None


def estimate(listing_price: int, year: int | None, rules: dict | None = None) -> Estimate:
    """Every payment for a car listed at `listing_price`, under the dealer's rules (the defaults if None)."""
    rules = rules or RULES
    if not isinstance(listing_price, int) or listing_price <= 0:
        raise PaymentError("The listing price is missing.")
    markup = rules["price_markup"]
    price = listing_price + markup
    tax, rate = rules["tax"], rules["rate"]
    months = term_months(year, rules)
    result = calculate(price, tax, rate, months)
    weekly = result["weekly"]
    rounded = dollars_down(weekly)
    cash = listing_price < rules["cash_price_below"]
    explanation = (f"${listing_price:,} + ${markup:,} = ${price:,}, {tax:g}% tax, $0 down, "
                   f"{months} months at {rate:g}%: ${weekly:,.2f}/week, "
                   f"rounded down to ${rounded}.")
    if cash:
        explanation += f" Listed under ${rules['cash_price_below']:,}: your rule is to post the cash price."
    return Estimate(listing_price, price, tax, rate, months, result["amount_financed"], weekly, rounded, cash,
                    explanation, result["biweekly"], dollars_down(result["biweekly"]), result["monthly"],
                    dollars_down(result["monthly"]))
