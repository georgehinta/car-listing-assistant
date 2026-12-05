"""Milestone 04: the Muse package for an approved ad, its checklist, and the posting log.

The app never posts. It builds one package per car (JSON + numbered photos) that the owner hands to Muse,
who posts it in the owner's browser. Owner spec: "Marketplace auto listing app", 2026-11-19.

    package    Marketplace form values + the approved description, verbatim. `price` follows the ad's price
               tab: the weekly, bi-weekly or monthly payment, or the full price (owner decision, 2026-11-22;
               before that it was always the weekly payment, 2026-11-19).
    checklist  spec section 10. Every check must pass before package.json is written.
    log        DATA_DIR/postings.json, one entry per ad: VIN, dates, Muse's listing id and URL, status.
               Used for the duplicate check (same VIN, or same model + price + near-identical text) and
               for safety stops (any Facebook block, or a problem Muse reports, stops everything). Several
               packages may wait with Muse at once; Muse posts them one at a time, oldest first
               (owner, 2026-11-27; before that only one package went to Muse at a time).

The log only knows what went through this app. Cars posted elsewhere are invisible to it unless the
owner records them (owner accepted this limit, 2026-11-19).
"""

from __future__ import annotations

import difflib
import json
import re
import threading
from datetime import datetime, timezone
from pathlib import Path

from agents.automotive_sales import listing as listing_mod
from agents.automotive_sales import payments

MUSE_PHOTO_LIMIT = 10                      # Muse accepts at most 10 photos per upload
CONDITIONS = ["Excellent", "Very good", "Good", "Fair", "Poor"]   # Facebook web form options
FUEL_TYPES = ["Gas", "Hybrid", "Plug-in hybrid", "Electric", "Diesel", "Flex"]
VEHICLE_FIELDS = ["vin", "stock_number", "fuel_type", "condition", "location"]
STATUSES = {
    "ready": "Package ready",
    "sent": "Sent to Muse",
    "live": "Live on Marketplace",
    "posted_myself": "Posted by me",
    "duplicate_flagged": "Facebook flagged a duplicate",
    "blocked": "Facebook showed a block or warning",
    "failed": "Posting failed",
    "removed": "Removed / test deleted",
}
ACTIVE = {"sent", "live", "posted_myself"}           # a listing that is (or may be) on Facebook
STOPS = {"blocked"}                                   # stop everything until the owner clears it
NEAR_DUPLICATE_RATIO = 0.9
FORBIDDEN_IN_DESCRIPTION = [r"96 months", r"doc and tax", r"\+\+", r"\bstock\b", r"\bvin\b",
                            r"price is always negotiable"]
VIN_PATTERN = re.compile(r"\b[A-HJ-NPR-Z0-9]{17}\b")
STOCK_PATTERN = re.compile(r"\bstock\s*(?:#|no\.?|number)?\s*[:#]?\s*([A-Z0-9][A-Z0-9-]{2,15})\b", re.I)
LISTING_URL = re.compile(r"^https://(?:www\.|m\.|web\.)?facebook\.com/marketplace/item/(\d{5,25})/?(?:\?.*)?$")


class HandoffError(ValueError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---- facts the package needs that the description does not ---------------------

_VIN_VALUES = {**{str(d): d for d in range(10)}, **dict(zip("ABCDEFGH", range(1, 9))),
               **dict(zip("JKLMN", range(1, 6))), "P": 7, "R": 9, **dict(zip("STUVWXYZ", range(2, 10)))}
_VIN_WEIGHTS = [8, 7, 6, 5, 4, 3, 2, 10, 0, 9, 8, 7, 6, 5, 4, 3, 2]


def vin_ok(vin: str) -> bool:
    """17 characters without I, O, Q, and a valid North American check digit (position 9)."""
    vin = (vin or "").strip().upper()
    if not re.fullmatch(r"[A-HJ-NPR-Z0-9]{17}", vin):
        return False
    total = sum(_VIN_VALUES[c] * w for c, w in zip(vin, _VIN_WEIGHTS))
    check = total % 11
    return vin[8] == ("X" if check == 10 else str(check))


def _transcript(draft: dict) -> str:
    extraction = draft.get("extraction") or {}
    return "\n".join(str(line) for line in extraction.get("text_lines") or [])


def _field(draft: dict, name: str):
    item = ((draft.get("extraction") or {}).get("fields") or {}).get(name) or {}
    return item.get("value") if item.get("status") == "confirmed" else None


def detect_vin(text: str) -> str | None:
    for candidate in VIN_PATTERN.findall(text.upper()):
        if vin_ok(candidate):
            return candidate
    return None


def detect_stock(text: str) -> str | None:
    match = STOCK_PATTERN.search(text)
    return match.group(1).upper() if match else None


def detect_fuel(text: str) -> str | None:
    lowered = text.lower()
    for pattern, fuel in ((r"plug[- ]?in hybrid|\bphev\b", "Plug-in hybrid"), (r"\bhybrid\b|\bhev\b", "Hybrid"),
                          (r"\belectric\b|\bbev\b", "Electric"), (r"\bdiesel\b", "Diesel"),
                          (r"\bflex[- ]?fuel\b", "Flex"), (r"\bgasoline\b|\bgas\b|\bunleaded\b", "Gas")):
        if re.search(pattern, lowered):
            return fuel
    return None


# Fully electric makes and models, and Tesla's VIN maker codes (owner, 2026-11-20: "like duh it's an electric car").
EV_MAKES = {"tesla", "polestar", "rivian", "lucid", "fisker", "vinfast"}
EV_MODELS = re.compile(
    r"\b(model [3sxy]|cybertruck|leaf|bolt( euv| ev)?|ioniq ?[569]|ioniq electric|ev ?[369]|niro ev|kona electric|"
    r"mach-e|lightning|id\.? ?4|id\.? ?buzz|e-tron|taycan|lyriq|hummer ev|blazer ev|equinox ev|silverado ev|"
    r"solterra|bz4x|bz|ariya|prologue|zdx|ex30|ex90|c40|xc40 recharge|mx-30|eq[abces]|i[3457]|ix)\b", re.I)
EV_VIN_PREFIXES = ("5YJ", "7SA", "LRW", "XP7", "7G2")


def infer_fuel(facts: dict, vin: str | None) -> str | None:
    """Electric when the make, the model or the VIN's maker code is a fully electric one; else None."""
    make = str(facts.get("make") or "").strip().lower()
    model = " ".join(str(facts.get(k) or "") for k in ("model", "trim"))
    if make in EV_MAKES or EV_MODELS.search(model) or (vin or "").upper().startswith(EV_VIN_PREFIXES):
        return "Electric"
    return None


def fuel_from_ai(draft: dict, config) -> bool:
    """True when the fuel type shown is the local AI's guess (the owner has not set it, nothing else told)."""
    guess = (draft.get("fuel_guess") or {}).get("value")
    if not guess or (draft.get("vehicle") or {}).get("fuel_type"):
        return False
    known = detected_vehicle(dict(draft, fuel_guess=None), config)["fuel_type"]
    return not known


def history_flags(draft: dict) -> tuple[bool, bool]:
    """(no reported accidents, one owner): only when the screenshot or a confirmed fact says so."""
    facts = draft.get("facts") or {}
    text = " ".join([_transcript(draft), str(facts.get("history") or ""), *map(str, facts.get("badges") or [])]).lower()
    no_accidents = bool(re.search(r"no (reported )?accidents?|accident[- ]free", text))
    one_owner = bool(re.search(r"\b(one|1|single)[- ]owner\b", text))
    return no_accidents, one_owner


def detected_vehicle(draft: dict, config) -> dict:
    """Values the app proposes; the owner can change any of them in `draft["vehicle"]`."""
    text = _transcript(draft)
    facts = draft.get("facts") or {}
    model_text = " ".join(str(facts.get(k) or "") for k in ("model", "trim", "engine"))
    return {
        "vin": detect_vin(text),
        "stock_number": detect_stock(text),
        # the model line first, then known electric models, then the screenshot, then the local AI's guess
        "fuel_type": (detect_fuel(model_text) or infer_fuel(facts, detect_vin(text)) or detect_fuel(text)
                      or (draft.get("fuel_guess") or {}).get("value")),
        "condition": "Excellent",   # owner rule: always the best condition; they can still change it
        "location": getattr(config, "listing_location", "") or None,
    }


def vehicle_values(draft: dict, config) -> dict:
    owner = draft.get("vehicle") or {}
    detected = detected_vehicle(draft, config)
    return {name: (owner[name] if name in owner else detected[name]) or None for name in VEHICLE_FIELDS}


def clean_vehicle_update(data: dict) -> dict:
    """Validate an owner edit of the package-only fields. Empty means 'not known'."""
    if not isinstance(data, dict):
        raise HandoffError("Bad vehicle details.")
    out = {}
    for name in VEHICLE_FIELDS:
        if name not in data:
            continue
        value = str(data[name] or "").strip()
        if name == "vin" and value:
            value = value.upper().replace(" ", "")
            if not vin_ok(value):
                raise HandoffError("That VIN is not valid. Check the 17 characters.")
        if name == "stock_number":
            value = value.upper()
        if name == "condition" and value and value not in CONDITIONS:
            raise HandoffError("Condition must be one of: " + ", ".join(CONDITIONS) + ".")
        if name == "fuel_type" and value and value not in FUEL_TYPES:
            raise HandoffError("Fuel type must be one of: " + ", ".join(FUEL_TYPES) + ".")
        out[name] = value
    return out


# ---- the package ------------------------------------------------------------------

def build_package(draft: dict, config) -> dict:
    facts = draft.get("facts") or {}
    vehicle = vehicle_values(draft, config)
    no_accidents, one_owner = history_flags(draft)
    photos = [f"{i:02d}.jpg" for i in range(1, len(draft.get("photo_order") or []) + 1)]
    trim = facts.get("trim")
    mode = payments.price_mode(draft)
    return {
        "title": draft.get("title") or listing_mod.model_line(listing_mod.VehicleFacts(
            **{k: facts.get(k) for k in ("year", "make", "model", "trim")})),
        "price": payments.ad_price(draft),
        "price_mode": mode,
        "location": vehicle["location"],
        "category": "Vehicle",
        "vehicle_type": "Car/Truck",
        "body_type": facts.get("body"),
        "condition": vehicle["condition"],
        "year": facts.get("year"),
        "make": facts.get("make"),
        "model": facts.get("model"),
        "trim": trim,
        "mileage_km": facts.get("kilometres"),
        "engine": listing_mod.normalize_engine(facts.get("engine")),
        "drivetrain": listing_mod.normalize_drivetrain(facts.get("drivetrain")),
        "exterior_colour": listing_mod.canadian(facts["colour"]) if facts.get("colour") else None,
        "fuel_type": vehicle["fuel_type"],
        "vin": vehicle["vin"],
        "stock_number": vehicle["stock_number"],
        "clean_title": True,
        "carfax_no_accidents": no_accidents,
        "carfax_one_owner": one_owner,
        "weekly_payment": payments.ad_price(draft) if mode == "weekly" else None,
        "description": draft.get("description") or "",
        "photos": photos[:MUSE_PHOTO_LIMIT],
        "photos_after_publish": photos[MUSE_PHOTO_LIMIT:],
        "share_to_groups": [],
        "approved_by_george": draft.get("status") == "approved",
        "muse_notes": [
            "Post only the car in this folder. If several cars are waiting, post them one at a time, oldest "
            "first: QUEUE.txt in the inbox lists the order, and folder names start with the time each car "
            "was queued.",
            ("Price field is the full price above." if mode == "full" else
             f"Price field is the {payments.MODES[mode].lower()} payment above, not a purchase price."),
            f"Location: pick \"{_location_pick(vehicle['location'])}\" from Facebook's suggestion list.",
            "Use the description exactly as given. Photo 01 is the cover.",
            "If Facebook shows any block, warning, verification or duplicate message: stop and report it. Do not retry.",
            "Never use the Facebook CLI 'marketplace listing edit' command. It removes all photos.",
            "Do not share to any group.",
        ] + ([f"After publishing, add photos {', '.join(photos[MUSE_PHOTO_LIMIT:])} in that order."]
             if len(photos) > MUSE_PHOTO_LIMIT else []),
    }


PROVINCES = {"BC": "British Columbia", "AB": "Alberta", "ON": "Ontario", "SK": "Saskatchewan", "MB": "Manitoba",
             "QC": "Quebec", "NS": "Nova Scotia", "NB": "New Brunswick"}


def _location_pick(location: str | None) -> str:
    if not location:
        return "the dealership city"
    city, _, province = location.partition(",")
    province = province.strip()
    return f"{city.strip()}, {PROVINCES.get(province.upper(), province)}" if province else city.strip()


# ---- checklist (spec section 10) --------------------------------------------------

REQUIRED = [("year", "Year"), ("make", "Make"), ("model", "Model"), ("mileage_km", "Kilometres"),
            ("price", "Price"), ("location", "Location"), ("body_type", "Body type"),
            ("condition", "Condition"), ("fuel_type", "Fuel type"), ("exterior_colour", "Exterior colour")]
# VIN is optional: the duplicate check uses it when present (owner, 2026-11-26).


def missing_fields(package: dict) -> list[str]:
    return [label for key, label in REQUIRED if package.get(key) in (None, "")]


def _phone_numbers(text: str) -> list[str]:
    plain = text.replace("️⃣", "").replace("⃣", "").replace("️", "")
    return re.findall(r"\(?\d{3}\)?[-. ]?\d{3}[-. ]?\d{4}", plain)


def checklist(draft: dict, package: dict, config, purchase_price=None) -> list[dict]:
    """Each item: {"label", "ok", "detail"}."""
    description = package["description"]
    lowered = description.lower()
    items = []

    def add(label, ok, detail=""):
        items.append({"label": label, "ok": bool(ok), "detail": "" if ok else detail})

    add("Ad text approved by George", draft.get("status") == "approved", "Approve the ad first.")
    add("Validator found no invented or missing facts", not draft.get("problems"),
        "Fix the items under Please check, then approve again.")
    layout = listing_mod.validate_rendered(description)
    add("Template layout, tagline and spec line", not layout, " ".join(layout[:3]))
    full = package.get("price_mode") == "full"
    line = payments.price_text(package.get("price_mode") or "weekly", package["price"] or "?")
    add("Price line uses the full price" if full else "Payments line uses the ad's payment", line in description,
        f"Expected \"{line}\".")
    strings = json.dumps(package, ensure_ascii=False)
    add("No em dash or double hyphen", "—" not in strings and "--" not in strings,
        "Remove the em dash or double hyphen.")
    phone = re.sub(r"\D", "", getattr(config, "contact_phone", "") or "")
    numbers = {re.sub(r"\D", "", n) for n in _phone_numbers(description)}
    add("Only George's phone number", numbers == {phone} and listing_mod.phone_emoji(config.contact_phone) in description,
        f"The description must show only {config.contact_phone}, in the emoji form.")
    banned = [p for p in FORBIDDEN_IN_DESCRIPTION if re.search(p, lowered)]
    for value in (package.get("vin"), package.get("stock_number")):
        if value and value.lower() in lowered:
            banned.append(value)
    # A payment ad never shows the purchase price; a full-price ad shows it on purpose (owner, 2026-11-22).
    if purchase_price and not full and re.search(rf"\$?{int(purchase_price):,}|\b{int(purchase_price)}\b", description):
        banned.append("the purchase price")
    add("No price, stock number, VIN, 96 months or doc and tax lines", not banned,
        "Remove: " + ", ".join(dict.fromkeys(banned)))
    order = draft.get("photo_order") or []
    known = {p["processed_name"] for p in draft.get("photos") or []}
    add("George's photos only, in order, cover first", order and set(order) <= known,
        "Pick at least one photo.")
    missing = missing_fields(package)
    add("Marketplace form fields filled", not missing, "Missing: " + ", ".join(missing))
    return items


# ---- posting log ------------------------------------------------------------------

class PostingLog:
    """DATA_DIR/postings.json: {draft_id: entry}. Kept after an ad is deleted, so its VIN is still known."""

    def __init__(self, data_dir: Path):
        self.path = Path(data_dir) / "postings.json"
        self.lock = threading.RLock()

    def all(self) -> dict:
        with self.lock:
            if not self.path.is_file():
                return {}
            return json.loads(self.path.read_text(encoding="utf-8"))

    def get(self, draft_id: str) -> dict | None:
        return self.all().get(draft_id)

    def _write(self, entries: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(entries, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)

    def upsert(self, draft_id: str, drop: tuple = (), **values) -> dict:
        """Set values on the ad's entry. Keys in `drop` are removed first."""
        with self.lock:
            entries = self.all()
            entry = entries.get(draft_id) or {"draft_id": draft_id, "created": _now(), "history": []}
            for key in drop:
                entry.pop(key, None)
            if "status" in values and values["status"] != entry.get("status"):
                entry["history"].append({"status": values["status"], "at": _now()})
            entry.update(values, updated=_now())
            entries[draft_id] = entry
            self._write(entries)
            return entry

    def duplicates(self, draft_id: str, package: dict) -> list[str]:
        """Reasons this car may already be on Facebook through another ad in the log."""
        return [reason for _, reason in self.duplicate_matches(draft_id, package)]

    def duplicate_matches(self, draft_id: str, package: dict) -> list[tuple[dict, str]]:
        """(the other ad's entry, the reason) for each ad this car may duplicate."""
        reasons = []
        for other in self.all().values():
            if other["draft_id"] == draft_id or other.get("status") not in ACTIVE:
                continue
            label = f"{other.get('title') or 'another ad'} ({STATUSES[other['status']].lower()})"
            if package.get("vin") and other.get("vin") == package["vin"]:
                reasons.append((other, f"Same VIN as {label}."))
            elif (str(other.get("model") or "").lower() == str(package.get("model") or "").lower()
                  and other.get("price") == package.get("price")
                  and difflib.SequenceMatcher(None, other.get("description") or "",
                                              package["description"]).ratio() >= NEAR_DUPLICATE_RATIO):
                reasons.append((other, f"Same model, same price and nearly the same description as {label}."))
        return reasons

    def holds(self, draft_id: str) -> list[str]:
        """Safety stops that apply to every new package. Cars waiting with Muse do not hold the next one."""
        reasons = []
        for other in self.all().values():
            if other["draft_id"] == draft_id:
                continue
            if other.get("status") in STOPS:
                reasons.append(f"Facebook showed a block on {other.get('title') or 'another ad'}. Stop posting until "
                               "you clear it there.")
            elif other.get("status") == "sent" and other.get("result_note"):
                reasons.append(f"Muse reported a problem posting {other.get('title') or 'another ad'}. Check it "
                               "and record what happened before more cars go.")
        return reasons


def parse_listing_url(url: str) -> str:
    match = LISTING_URL.match((url or "").strip())
    if not match:
        raise HandoffError("Paste the Marketplace link, like https://www.facebook.com/marketplace/item/1234567890123456/")
    return match.group(1)


# ---- state for the phone, and the export -----------------------------------------

def state(draft: dict, config, log: PostingLog) -> dict:
    """Everything the review screen shows about the handoff. Pure: writes nothing."""
    package = build_package(draft, config)
    purchase_price = _field(draft, "price")
    checks = checklist(draft, package, config, purchase_price)
    matches = log.duplicate_matches(draft["id"], package)
    duplicates = [reason for _, reason in matches]
    override = draft.get("duplicate_override")
    holds = log.holds(draft["id"])
    entry = log.get(draft["id"]) or {}
    posted = entry.get("status") not in (None, "ready")
    ready = (all(c["ok"] for c in checks) and (not duplicates or bool(override)) and not holds) or posted
    return {
        "package": package,
        "vehicle": vehicle_values(draft, config),
        "detected": detected_vehicle(draft, config),
        "purchase_price": purchase_price,
        "checks": checks,
        "duplicates": duplicates,
        "duplicate_override": override,
        "replaceable": replaceable(matches),
        "holds": holds,
        "ready": ready,
        "posting": entry or None,
        "statuses": STATUSES,
        "conditions": CONDITIONS,
        "fuel_types": FUEL_TYPES,
        "fuel_from_ai": fuel_from_ai(draft, config),
        "muse_photo_limit": MUSE_PHOTO_LIMIT,
    }


def replaceable(matches: list[tuple[dict, str]]) -> list[dict]:
    """Live listings this ad can replace: the same car posted again, for example with better photos.
    Muse deletes the old listing, then posts this one."""
    seen, out = set(), []
    for other, _ in matches:
        if other.get("status") == "live" and other.get("live_url") and other["draft_id"] not in seen:
            seen.add(other["draft_id"])
            out.append({"draft_id": other["draft_id"], "title": other.get("title") or "the old listing",
                        "live_url": other["live_url"]})
    return out


def replacement_override(draft: dict, config, log: PostingLog) -> dict:
    """The duplicate release for "This replaces the live listing". Raises when there is nothing live to replace."""
    targets = state(draft, config, log)["replaceable"]
    if not targets:
        raise HandoffError("There is no live listing for this car to replace.")
    titles = ", ".join(t["title"] for t in targets)
    return {"reason": f"Replaces the live listing ({titles}).", "replaces": targets, "at": _now()}


def replaces(draft: dict) -> list[dict]:
    """The live listings this ad replaces, from the owner's duplicate release."""
    return list((draft.get("duplicate_override") or {}).get("replaces") or [])


def sync(draft: dict, config, log: PostingLog, export_dir: Path) -> dict:
    """Write or remove package.json for an approved ad, and record it in the log. Returns the state."""
    info = state(draft, config, log)
    target = export_dir / draft["id"] / "package.json"
    if draft.get("status") == "approved" and info["ready"] and target.parent.is_dir():
        target.write_text(json.dumps(info["package"], indent=2, ensure_ascii=False), encoding="utf-8")
        entry = log.get(draft["id"])
        values = dict(vin=info["package"]["vin"], stock_number=info["package"]["stock_number"],
                      title=info["package"]["title"], model=info["package"]["model"],
                      price=info["package"]["price"], purchase_price=info["purchase_price"],
                      description=info["package"]["description"])
        if not entry or entry.get("status") == "ready":
            values.update(status="ready", package_at=_now())
        log.upsert(draft["id"], **values)
        info["posting"] = log.get(draft["id"])
    else:
        target.unlink(missing_ok=True)
    return info


def record(draft: dict, log: PostingLog, data: dict, vin: str | None = None) -> dict:
    """The owner records what happened: sent to Muse, Muse's live link, a block, a removal."""
    status = str(data.get("status") or "")
    if status not in STATUSES or status == "ready":
        raise HandoffError("Pick what happened to this listing.")
    entry = log.get(draft["id"])
    if not entry and status != "posted_myself":
        raise HandoffError("Approve the ad and get its package ready first.")
    values: dict = {"status": status, "note": str(data.get("note") or "").strip()[:500]}
    url = str(data.get("url") or "").strip()
    if url:
        values["listing_id"] = parse_listing_url(url)
        values["live_url"] = f"https://www.facebook.com/marketplace/item/{values['listing_id']}/"
    elif status == "live" and not (entry or {}).get("live_url"):
        raise HandoffError("Paste the live listing link Muse sent back.")
    if status == "sent":
        values["sent_at"] = _now()
    if not entry:
        values.update(vin=vin, title=draft.get("title"), model=(draft.get("facts") or {}).get("model"),
                      price=payments.ad_price(draft), description=draft.get("description"))
    return log.upsert(draft["id"], **values)
