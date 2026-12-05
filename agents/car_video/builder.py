"""Turn an approved ad into a video's wording, photo slots and look, and assemble a render folder.

Every word comes from the approved ad: the title, the spec line and the template's fixed lines
(payment, licence and credit note, contact block), plus the ad's confirmed facts (drivetrain,
features, history). Nothing is invented; a line with no source stays empty and the scene hides it.

The template (template/) is a HyperFrames project. For each render, `assemble` copies it, writes
the chosen look into the `look` block of index.html, puts each scene's wording in its host's
`data-variable-values`, and copies the chosen photos to assets/photos/slot-1.jpg ... slot-12.jpg.
"""

from __future__ import annotations

import html
import json
import re
import shutil
from pathlib import Path

from agents.automotive_sales import payments

TEMPLATE_DIR = Path(__file__).resolve().parent / "template"
TEMPLATE_VERSION = "car-reel-v3"   # v3: continuous camera, blended shots, no hard cuts; full price shown small
MAX_FIELD_LENGTH = 60

# (key, label, scene). The key is "<scene>.<variable id in compositions/<scene>.html>".
FIELDS = [
    ("hook.title", "Year, make and model", "Opening"),
    ("hook.trim", "Trim", "Opening"),
    ("hook.km", "Kilometres", "Opening"),
    ("drive.feature_1", "Feature 1", "Features"),
    ("drive.feature_2", "Feature 2", "Features"),
    ("history.line_1", "History line 1", "History"),
    ("history.line_2", "History line 2", "History"),
    ("finance.kicker", "Payment intro", "Payment"),
    ("finance.amount", "Payment", "Payment"),
    ("finance.period", "Payment period", "Payment"),
    ("finance.terms", "Payment terms", "Payment"),
    ("finance.down", "Down payment", "Payment"),
    ("finance.full_price", "Full price, bottom corner (shown, not spoken)", "Payment"),
    ("finance.note_1", "Note line 1", "Payment"),
    ("finance.note_2", "Note line 2", "Payment"),
    ("finance.note_3", "Note line 3", "Payment"),
    ("contact.who", "Contact line", "Contact"),
    ("contact.phone", "Phone", "Contact"),
    ("contact.hours", "Hours", "Contact"),
]
FIELD_KEYS = [key for key, _, _ in FIELDS]
# finance.period is a choice, not a text line: it adds its suffix to the payment on screen.
PERIODS = {"": ("No period", ""), "week": ("Weekly", "/WEEK"), "biweekly": ("Every 2 weeks", " BI-WEEKLY"),
           "month": ("Monthly", "/MONTH")}
DEFAULT_PERIOD = ""
# finance.terms follows the payment on the same line, in smaller letters: "PAYMENTS AS LOW AS $200 (OAC)".
# Wording saved before it existed carried OAC on the down tag instead ("$0 DOWN · OAC"); see upgrade_fields.
LEGACY_DOWN_OAC = " · OAC"
SCENES = ["hook", "drive", "gallery", "history", "finance", "contact"]

# (slot, label, scene, preferred photo views in order). slot-1 is always the ad's first photo, the owner's cover.
SLOTS = [
    ("slot-1", "Opening shot", "Opening", []),
    ("slot-2", "Features shot 1", "Features", ["front", "front_three_quarter"]),
    ("slot-3", "Features shot 2", "Features", ["side", "rear_three_quarter", "front_three_quarter"]),
    ("slot-4", "History shot 1", "History", ["rear", "rear_three_quarter"]),
    ("slot-5", "History shot 2", "History", ["rear_three_quarter", "rear", "side"]),
    ("slot-6", "Payment shot 1", "Payment", ["interior", "seats", "dashboard"]),
    ("slot-7", "Payment shot 2", "Payment", ["interior", "seats", "dashboard", "cargo"]),
    ("slot-8", "Payment shot 3", "Payment", ["dashboard", "interior", "detail"]),
    ("slot-9", "Closing shot", "Contact", ["front_three_quarter", "front", "side"]),
    ("slot-10", "Extra shot 1", "Extra shots", ["interior", "seats", "dashboard"]),
    ("slot-11", "Extra shot 2", "Extra shots", ["rear", "rear_three_quarter", "side"]),
    ("slot-12", "Extra shot 3", "Extra shots", ["cargo", "detail", "wheel", "side"]),
]
SLOT_KEYS = [slot for slot, _, _, _ in SLOTS]

# Four looks, matching the style options shown to the owner on 2026-11-19 (A to D).
LOOKS: dict[str, dict] = {
    "showroom": {
        "label": "Showroom", "note": "Yellow on black, tall narrow letters",
        "vars": {
            "ground": "#0b0b0c", "accent": "#ffd60a", "panel": "rgba(12, 12, 12, 0.86)",
            "panel-strong": "rgba(12, 12, 12, 0.88)", "ink": "#ffffff", "muted": "#e6e6e6", "on-accent": "#0b0b0c",
            "font-display": '"League Gothic", sans-serif', "display-weight": "400", "display-scale": "1",
            "display-leading": "0.925", "font-body": '"Inter", sans-serif', "body-heavy": "900", "body-bold": "800",
            "body-scale": "1", "radius-panel": "18px", "radius-chip": "14px", "radius-tag": "12px",
        },
    },
    "red_white": {
        "label": "Red & white", "note": "White boxes with a red accent",
        "vars": {
            "ground": "#111111", "accent": "#e10600", "panel": "rgba(255, 255, 255, 0.94)",
            "panel-strong": "rgba(255, 255, 255, 0.94)", "ink": "#111111", "muted": "#8a8a8a", "on-accent": "#ffffff",
            "font-display": '"Oswald", sans-serif', "display-weight": "700", "display-scale": "0.72",
            "display-leading": "1.08", "font-body": '"Roboto", sans-serif', "body-heavy": "900", "body-bold": "700",
            "body-scale": "1", "radius-panel": "6px", "radius-chip": "6px", "radius-tag": "6px",
        },
    },
    "luxury": {
        "label": "Luxury gold", "note": "Serif letters with gold",
        "vars": {
            "ground": "#0a0a0a", "accent": "#d4af37", "panel": "rgba(8, 8, 8, 0.82)",
            "panel-strong": "rgba(8, 8, 8, 0.82)", "ink": "#f5f1e6", "muted": "#bfb8a6", "on-accent": "#111111",
            "font-display": '"Playfair Display", serif', "display-weight": "700", "display-scale": "0.6",
            "display-leading": "1.12", "font-body": '"Lato", sans-serif', "body-heavy": "900", "body-bold": "700",
            "body-scale": "1", "radius-panel": "2px", "radius-chip": "2px", "radius-tag": "2px",
        },
    },
    "electric": {
        "label": "Electric blue", "note": "Navy rounded boxes, bright blue",
        "vars": {
            "ground": "#08142d", "accent": "#22d3ee", "panel": "rgba(8, 20, 45, 0.88)",
            "panel-strong": "rgba(8, 20, 45, 0.88)", "ink": "#ffffff", "muted": "#b8c7e0", "on-accent": "#04121f",
            "font-display": '"Outfit", sans-serif', "display-weight": "800", "display-scale": "0.62",
            "display-leading": "1.06", "font-body": '"Outfit", sans-serif', "body-heavy": "800", "body-bold": "700",
            "body-scale": "0.95", "radius-panel": "28px", "radius-chip": "46px", "radius-tag": "32px",
        },
    },
}
DEFAULT_LOOK = "showroom"

DRIVETRAIN_LINES = {"awd": "ALL-WHEEL DRIVE", "4x4": "4X4", "4wd": "4X4", "fwd": "FRONT-WHEEL DRIVE",
                    "rwd": "REAR-WHEEL DRIVE"}
FEATURE_LINES = {
    "panoroof": "PANORAMIC ROOF", "panoramicroof": "PANORAMIC ROOF", "panoramicsunroof": "PANORAMIC SUNROOF",
    "panoramicmoonroof": "PANORAMIC MOONROOF", "sunroof": "SUNROOF", "moonroof": "MOONROOF",
    "heatedseats": "HEATED SEATS", "backupcamera": "BACKUP CAMERA", "rearviewcamera": "BACKUP CAMERA",
    "leather": "LEATHER SEATS", "leatherseats": "LEATHER SEATS", "nav": "NAVIGATION", "navigation": "NAVIGATION",
    "carplay": "APPLE CARPLAY", "applecarplay": "APPLE CARPLAY", "remotestart": "REMOTE START",
}
HISTORY_PATTERNS = [
    r"no (?:reported )?accidents?", r"accident[- ]free", r"\b(?:one|1|single)[- ]owner\b",
    r"clean (?:title|history|carfax)", r"\blocal (?:vehicle|car)\b", r"\bno claims\b",
]
SYMBOLS = re.compile(r"[^\w\s$%&'.,:;!?/()+#@-]", re.UNICODE)


class BuildError(ValueError):
    pass


def clean(text: object) -> str:
    """Upper-case one line for the video: no emoji or trademark signs, single spaces."""
    line = SYMBOLS.sub(" ", str(text or "")).replace("_", " ")
    return re.sub(r"\s+", " ", line).strip().upper()


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _find(pattern: str, text: str) -> re.Match | None:
    return re.search(pattern, text, re.I | re.M)


# ---- wording ----------------------------------------------------------------------------------------------

def title_lines(draft: dict) -> tuple[str, str]:
    """Split the approved title into the big line (year make model) and the trim line."""
    facts = draft.get("facts") or {}
    title = (draft.get("title") or "").strip()
    head = " ".join(str(part) for part in (facts.get("year"), facts.get("make"), facts.get("model")) if part)
    if head and title.lower().startswith(head.lower()):
        return clean(title[:len(head)]), clean(title[len(head):])
    if title:
        return clean(title), ""
    return clean(head), clean(facts.get("trim"))


def km_line(draft: dict) -> str:
    """Kilometres from the ad's spec line (the owner may have corrected it), else the confirmed fact."""
    description = draft.get("description") or ""
    match = _find(r"(\d{1,3}(?:,\d{3})+|\d+)\s*KM\b", description)
    kilometres = int(match.group(1).replace(",", "")) if match else (draft.get("facts") or {}).get("kilometres")
    if kilometres in (None, ""):
        return ""
    figure = f"{int(kilometres):,}"
    only = _find(rf"\bonly\s+{re.escape(figure)}\s*km\b", description)
    return f"{'ONLY ' if only else ''}{figure} KM"


def feature_lines(facts: dict) -> list[str]:
    """Up to two selling points from confirmed facts: AWD/4x4 first, then features, engine, other drivetrains."""
    drive = _norm(str(facts.get("drivetrain") or "")).replace("allwheeldrive", "awd").replace("fourwheeldrive", "4wd")
    drive = drive.replace("frontwheeldrive", "fwd").replace("rearwheeldrive", "rwd")
    lines: list[str] = []
    if drive in ("awd", "4x4", "4wd"):
        lines.append(DRIVETRAIN_LINES[drive])
    for feature in facts.get("features") or []:
        lines.append(FEATURE_LINES.get(_norm(str(feature)), clean(feature)))
    engine = facts.get("engine")
    if engine:
        litres = _find(r"(\d+(?:\.\d+)?)\s*L\b", str(engine))
        cylinders = _find(r"(\d+)\s*-?\s*cyl", str(engine))
        lines.append(f"{litres.group(1)}L {cylinders.group(1)}-CYL" if litres and cylinders else clean(engine))
    if drive in ("fwd", "rwd"):
        lines.append(DRIVETRAIN_LINES[drive])
    unique = []
    for line in lines:
        if line and line not in unique:
            unique.append(line)
    return unique[:2]


def history_lines(facts: dict, description: str) -> list[str]:
    """Confirmed history phrases as written, then the ad's own CLEAN TITLE line if there is room."""
    history = str(facts.get("history") or "")
    found: list[tuple[int, str]] = []
    for pattern in HISTORY_PATTERNS:
        for match in re.finditer(pattern, history, re.I):
            found.append((match.start(), clean(match.group(0))))
    lines = [text for _, text in sorted(found)]
    if not lines and history.strip():
        lines = [clean(part) for part in re.split(r"[™®,;|\n]+", history) if clean(part)]
    if _find(r"\bclean title\b", description):
        lines.append("CLEAN TITLE")
    unique = []
    for line in lines:
        if line and line not in unique:
            unique.append(line)
    return unique[:2]


def contact_lines(description: str, contact: dict) -> tuple[str, str, str]:
    """The ad's contact block (name, phone in digit emojis, hours); the configured contact fills any gap."""
    name_match = _find(r"Text/Call\s+([^\n]+)", description)
    name = clean(name_match.group(1)) if name_match else clean(contact.get("name"))
    phone = ""
    if name_match:
        following = description[name_match.end():].lstrip("\r\n").split("\n", 1)[0]
        digits = re.sub(r"\D", "", following)
        if len(digits) == 10:
            phone = f"{digits[:3]}-{digits[3:6]}-{digits[6:]}"
    if not phone:
        digits = re.sub(r"\D", "", str(contact.get("phone") or ""))
        phone = f"{digits[:3]}-{digits[3:6]}-{digits[6:]}" if len(digits) == 10 else clean(contact.get("phone"))
    hours_match = _find(r"Hours:\s*([^\n]+)", description)
    hours = clean(hours_match.group(1)) if hours_match else clean(contact.get("hours"))
    return (f"TEXT/CALL {name}" if name else ""), phone, (f"HOURS: {hours}" if hours else "")


def full_price(draft: dict) -> int | None:
    """The car's listing price: from the app's estimate, else the screenshot's confirmed price."""
    listing = (draft.get("payment_estimate") or {}).get("listing_price")
    if isinstance(listing, int) and listing > 0:
        return listing
    field = ((draft.get("extraction") or {}).get("fields") or {}).get("price") or {}
    value = field.get("value")
    return value if field.get("status") == "confirmed" and isinstance(value, int) and value > 0 else None


def auto_fields(draft: dict, contact: dict, period: str = DEFAULT_PERIOD) -> dict[str, str]:
    """The video's wording for an approved draft. `contact` has name, phone and hours from the config;
    `period` is the owner's default payment period (none unless they chose one)."""
    facts = draft.get("facts") or {}
    description = draft.get("description") or ""
    title, trim = title_lines(draft)
    features = feature_lines(facts) + ["", ""]
    history = history_lines(facts, description) + ["", ""]

    # The ad's price tab (owner, 2026-11-22): a payment, or the full price ("PRICED AT $41,500").
    full = payments.price_mode(draft) == "full"
    found = _find(r"(?:payments as low as|priced at)\s*\$?\s*(\d[\d,]*)", description)
    # The price the app holds for this ad; the ad text is only a fallback.
    number = payments.ad_price(draft) or (int(found.group(1).replace(",", "")) if found else None)
    amount = (f"{number:,}" if full else str(number)) if number else ""
    # The ad's OAC goes right after the payment, "$200 (OAC)", not on the down tag (owner, 2026-11-19).
    terms = "(OAC)" if amount and not full and _find(r"\bOAC\b", description) else ""
    down = "$0 DOWN" if not full and _find(r"(\$?\b0 down\b|no down payment)", description) else ""
    listing = full_price(draft)
    # A payment video also shows the full price, in small letters; the voice never reads it (owner, 2026-11-22).
    full_label = f"FULL PRICE ${listing:,}" if amount and not full and listing else ""
    licence = _find(r"international licen[cs]e", description)
    who, phone, hours = contact_lines(description, contact)
    return {
        "hook.title": title,
        "hook.trim": trim,
        "hook.km": km_line(draft),
        "drive.feature_1": features[0],
        "drive.feature_2": features[1],
        "history.line_1": history[0],
        "history.line_2": history[1],
        "finance.kicker": ("PRICED AT" if full else "PAYMENTS AS LOW AS") if amount else "",
        "finance.amount": f"${amount}" if amount else "",
        "finance.period": period if period in PERIODS else DEFAULT_PERIOD,
        "finance.terms": terms,
        "finance.down": down,
        "finance.full_price": full_label,
        "finance.note_1": "INTERNATIONAL LICENSE" if licence else "",
        "finance.note_2": "OR LOW CREDIT?" if licence and _find(r"low credit", description) else "",
        "finance.note_3": "NO PROBLEM." if licence and _find(r"no problem", description) else "",
        "contact.who": who,
        "contact.phone": phone,
        "contact.hours": hours,
    }


# ---- photos -----------------------------------------------------------------------------------------------

def ad_photos(draft: dict) -> list[dict]:
    """The ad's photos in the owner's order (photos left out of the ad are skipped)."""
    by_name = {p["processed_name"]: p for p in draft.get("photos") or []}
    return [by_name[name] for name in draft.get("photo_order") or [] if name in by_name]


def auto_slots(photos: list[dict], keep: dict[str, str] | None = None) -> dict[str, str]:
    """Pick a photo for each slot: the cover first, then each slot's preferred views, then any unused photo.
    `keep` holds choices already made (a video saved before a slot existed keeps its other shots)."""
    if not photos:
        raise BuildError("The ad has no photos to make a video from.")
    names = [p["processed_name"] for p in photos]
    views = {p["processed_name"]: p.get("view") for p in photos}
    used: list[str] = []
    slots: dict[str, str] = {}
    for slot, _, _, preferred in SLOTS:
        unused = [n for n in names if n not in used]
        choice = (keep or {}).get(slot) if (keep or {}).get(slot) in names else None
        if not choice and slot == "slot-1":
            choice = names[0]
        for view in preferred:
            if choice:
                break
            choice = next((n for n in unused if views.get(n) == view), None)
        if not choice:
            choice = unused[0] if unused else names[len(slots) % len(names)]
        slots[slot] = choice
        used.append(choice)
    return slots


# ---- assembling a render folder -----------------------------------------------------------------------------

def look_block(look: str) -> str:
    if look not in LOOKS:
        raise BuildError(f"Unknown look {look!r}.")
    lines = [f"        --{name}: {value};" for name, value in LOOKS[look]["vars"].items()]
    return "/* look:begin */\n" + "\n".join(lines) + "\n        /* look:end */"


def scene_values(fields: dict[str, str]) -> dict[str, dict[str, str]]:
    values: dict[str, dict[str, str]] = {scene: {} for scene in SCENES}
    for key in FIELD_KEYS:
        if key == "finance.period":
            continue
        scene, name = key.split(".", 1)
        values[scene][name] = str(fields.get(key) or "")[:MAX_FIELD_LENGTH]
    values["gallery"] = {"km": values["hook"].get("km", "")}   # the extra shots repeat the kilometres
    values["finance"].pop("full_price", None)   # not in the payment scene: the corner tag shows it
    amount = values["finance"]["amount"]
    full = values["finance"]["kicker"].startswith("PRICED")
    if amount and not full:   # a full price has no period
        values["finance"]["amount"] = amount + PERIODS.get(fields.get("finance.period") or "", ("", ""))[1]
    elif not amount:
        values["finance"]["terms"] = ""   # the terms qualify the payment; with no payment they go too
    return values


def upgrade_fields(fields: dict) -> dict:
    """Wording saved before finance.terms existed: move OAC from the down tag ("$0 DOWN · OAC") to just
    after the payment ("$200 (OAC)"). Wording that already has finance.terms comes back unchanged."""
    if not isinstance(fields, dict) or "finance.terms" in fields:
        return fields
    upgraded = dict(fields)
    down = str(upgraded.get("finance.down") or "")
    oac = down.endswith(LEGACY_DOWN_OAC)
    if oac:
        upgraded["finance.down"] = down[:-len(LEGACY_DOWN_OAC)]
    upgraded["finance.terms"] = "(OAC)" if oac and upgraded.get("finance.amount") else ""
    return upgraded


def render_index(template: str, fields: dict[str, str], look: str) -> str:
    """index.html with the look and each scene host's data-variable-values filled in."""
    text, count = re.subn(r"/\* look:begin \*/.*?/\* look:end \*/", lambda _: look_block(look), template,
                          count=1, flags=re.S)
    if count != 1:
        raise BuildError("The template's look block is missing.")
    price = html.escape(str(fields.get("finance.full_price") or "")[:MAX_FIELD_LENGTH])
    text, count = re.subn(r'(<p id="price-tag"[^>]*>)</p>', lambda m: f"{m.group(1)}{price}</p>", text, count=1)
    if count != 1:
        raise BuildError("The template has no full-price tag.")
    for scene, values in scene_values(fields).items():
        attribute = html.escape(json.dumps(values, ensure_ascii=False), quote=True)
        pattern = rf'(<div\s+id="{scene}"[^>]*?data-variable-values=)"\{{\}}"'
        text, count = re.subn(pattern, lambda m: f'{m.group(1)}"{attribute}"', text, count=1, flags=re.S)
        if count != 1:
            raise BuildError(f"The template has no host for the {scene} scene.")
    return text


def assemble(project: Path, fields: dict[str, str], slots: dict[str, str], look: str, photos_dir: Path,
             template_dir: Path = TEMPLATE_DIR) -> Path:
    """Write a complete HyperFrames project for one render into `project` (replaced if it exists)."""
    if project.exists():
        shutil.rmtree(project)
    shutil.copytree(template_dir, project)
    index = project / "index.html"
    index.write_text(render_index(index.read_text(encoding="utf-8"), fields, look), encoding="utf-8")
    photo_dir = project / "assets" / "photos"
    photo_dir.mkdir(parents=True, exist_ok=True)
    for slot in SLOT_KEYS:
        name = slots.get(slot)
        source = photos_dir / name if name else None
        if not source or not source.is_file():
            raise BuildError(f"The photo for {slot} ({name}) is missing.")
        shutil.copyfile(source, photo_dir / f"{slot}.jpg")
    return project
