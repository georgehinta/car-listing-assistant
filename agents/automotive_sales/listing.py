"""Build the Marketplace title and description in the owner's template.

Code fills every line it can (model line, spec line, payment, contact block, fixed text).
qwen3:8b writes only the tagline and the 2 to 3 sentence description, from confirmed facts.
A validator rejects unsupported claims and the model gets one retry with the problems listed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from agents.automotive_sales import payments
from services.ollama_client import ChatResult, OllamaClient, OllamaError

TEMPLATE_PATH = Path(__file__).resolve().parent / "templates" / "marketplace_listing_v1.txt"
PROMPT_VERSION = "listing-v2"
KEYCAP = "️⃣"

CANADIAN = [(r"\bgray\b", "grey"), (r"\bGray\b", "Grey"), (r"\bcolor", "colour"), (r"\bColor", "Colour"),
            (r"\bkilometers\b", "kilometres"), (r"\bcenter\b", "centre")]

DRIVETRAINS = {
    "awd": "AWD", "allwheeldrive": "AWD", "fwd": "FWD", "frontwheeldrive": "FWD",
    "rwd": "RWD", "rearwheeldrive": "RWD", "4x4": "4x4", "4wd": "4x4", "fourwheeldrive": "4x4",
}

COLOURS = ["black", "white", "grey", "gray", "silver", "red", "blue", "green", "brown", "beige", "gold",
           "orange", "yellow", "purple", "burgundy", "maroon", "tan", "bronze", "charcoal"]

# Claims the description may only make if the confirmed facts support them: (pattern, required fact text)
CLAIMS = [
    (r"\bone[- ]owner\b", "one owner"),
    (r"\baccident", "accident"),
    (r"\bcarfax\b", "carfax"),
    (r"\blow (km|kms|kilomet|mileage|miles)", "low kilometres"),
]
ALWAYS_FORBIDDEN = [
    r"\bbrand[- ]new\b", r"\bnew\b", r"\bwarrant", r"\bcertified\b", r"\binspect", r"\bmint\b", r"\bperfect\b",
    r"\bflawless\b", r"\bpristine\b", r"\bimmaculate\b", r"\bexcellent\b", r"\blike[- ]new\b",
    r"\bwell[- ]kept\b", r"\bcondition\b", r"\bservice[ds]?\b", r"\bmaintain", r"\brust", r"\$", r"\bprice", r"\bpayment",
    r"\bfinanc", r"\bdown\b", r"\bnegotiable\b", r"\b96 months\b", r"\bdoc and tax\b", r"\bstock\b", r"\bvin\b",
]
DRIVETRAIN_WORDS = r"\b(awd|fwd|rwd|4x4|4wd|all[- ]wheel|front[- ]wheel|rear[- ]wheel|four[- ]wheel)\b"


@dataclass
class VehicleFacts:
    """Confirmed facts only. Anything None is left out of the listing."""
    year: int | None = None
    make: str | None = None
    model: str | None = None
    trim: str | None = None
    kilometres: int | None = None
    engine: str | None = None
    drivetrain: str | None = None
    colour: str | None = None
    body: str | None = None
    history: str | None = None
    features: list[str] = field(default_factory=list)
    badges: list[str] = field(default_factory=list)


@dataclass
class Contact:
    name: str
    phone: str
    hours: str
    dealer_number: str = "00000"   # the dealer licence number printed in the ad (LISTING_DEALER_NUMBER)


@dataclass
class Listing:
    title: str
    description: str
    tagline: str
    body: str
    problems: list[str]
    attempts: int
    results: list[ChatResult] = field(default_factory=list)
    generation_error: str | None = None


# ---- code-built parts ----------------------------------------------------

def canadian(text: str) -> str:
    for pattern, replacement in CANADIAN:
        text = re.sub(pattern, replacement, text)
    return text


def normalize_engine(engine: str | None) -> str | None:
    """'6.4L 8Cyl' / '4 Cylinder Engine 1.5L - 4 cyl.' -> '6.4L 8-Cyl' / '1.5L 4-Cyl'. Others unchanged."""
    if not engine:
        return None
    text = engine.strip()
    litres = re.search(r"(\d+(?:\.\d+)?)\s*L\b", text, re.I)
    cylinders = re.search(r"(\d+)\s*-?\s*cyl", text, re.I)
    if litres and cylinders:
        return f"{litres.group(1)}L {cylinders.group(1)}-Cyl"
    return text


def normalize_drivetrain(drivetrain: str | None) -> str | None:
    if not drivetrain:
        return None
    key = re.sub(r"[^a-z0-9]", "", drivetrain.lower().replace("×", "x"))
    return DRIVETRAINS.get(key, drivetrain.strip())


def model_line(facts: VehicleFacts) -> str:
    return " ".join(str(part) for part in (facts.year, facts.make, facts.model, facts.trim) if part)


def spec_line(facts: VehicleFacts) -> str:
    parts = []
    if facts.kilometres is not None:
        parts.append(f"{facts.kilometres:,} KM")
    for value in (normalize_engine(facts.engine), normalize_drivetrain(facts.drivetrain)):
        if value:
            parts.append(value)
    return " | ".join(parts)


def phone_emoji(phone: str) -> str:
    return "".join(f"{ch}{KEYCAP}" if ch.isdigit() else ch for ch in phone.strip())


def render(facts: VehicleFacts, tagline: str, description: str, price: int | str, contact: Contact,
           template: str | None = None, mode: str = "weekly") -> str:
    """`price` is the number for the ad's price `mode` (agents/automotive_sales/payments.py MODES)."""
    template = template if template is not None else TEMPLATE_PATH.read_text(encoding="utf-8")
    values = {
        "model_line": model_line(facts),
        "tagline": tagline.strip().upper().rstrip(" ✅").strip(),
        "spec_line": spec_line(facts),
        "description": description.strip(),
        "price_line": payments.price_text(mode, price),
        "contact_name": contact.name,
        "contact_phone_emoji": phone_emoji(contact.phone),
        "contact_hours": contact.hours,
        "dealer_number": contact.dealer_number,
    }
    return template.format(**values)


# ---- validation -----------------------------------------------------------

def sentences(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s]


def fact_text(facts: VehicleFacts) -> str:
    parts = [model_line(facts), facts.engine, facts.drivetrain, facts.colour, facts.body, facts.history,
             *facts.features, *facts.badges]
    return canadian(" ".join(str(p) for p in parts if p)).lower()


def validate_fields(facts: VehicleFacts, tagline: str, description: str) -> list[str]:
    """Problems with the model-written fields. Empty list = acceptable."""
    problems = []
    known = fact_text(facts)
    words = tagline.strip().rstrip(" ✅").split()
    if not 2 <= len(words) <= 4:
        problems.append(f"Tagline must be 2 to 4 words, got {len(words)}.")
    if tagline.strip() != tagline.strip().upper():
        problems.append("Tagline must be ALL CAPS.")
    count = len(sentences(description))
    if not 2 <= count <= 3:
        problems.append(f"Description must be 2 to 3 sentences, got {count}.")

    for label, text in (("Tagline", tagline), ("Description", description)):
        lowered = text.lower()
        if "—" in text or "--" in text:
            problems.append(f"{label} contains a dash that is not allowed.")
        for pattern in ALWAYS_FORBIDDEN:
            match = re.search(pattern, lowered)
            if match:
                problems.append(f"{label} must not say \"{match.group(0).strip()}\".")
        for pattern, needed in CLAIMS:
            match = re.search(pattern, lowered)
            if match and needed not in known:
                problems.append(f"{label} says \"{match.group(0)}\" but the source does not.")
        for colour in COLOURS:
            if re.search(rf"\b{colour}\b", lowered) and canadian(colour) not in known:
                problems.append(f"{label} mentions colour \"{colour}\" but the source does not.")
        if re.search(DRIVETRAIN_WORDS, lowered) and not facts.drivetrain:
            problems.append(f"{label} mentions a drivetrain but none was confirmed.")
        for number in re.findall(r"\d[\d,.]*", text):
            plain = number.rstrip(".,").replace(",", "")
            if plain and plain not in known.replace(",", "") and plain != str(facts.kilometres or ""):
                problems.append(f"{label} contains the number {number.rstrip('.,')} which is not in the source.")
    return list(dict.fromkeys(problems))


def validate_rendered(text: str, template: str | None = None) -> list[str]:
    """Check the finished listing against the template layout and fixed lines."""
    template = template if template is not None else TEMPLATE_PATH.read_text(encoding="utf-8")
    problems = []
    t_lines, e_lines = template.split("\n"), text.split("\n")
    if len(t_lines) != len(e_lines):
        return [f"Listing has {len(e_lines)} lines; the template has {len(t_lines)}."]
    for number, (t, e) in enumerate(zip(t_lines, e_lines), start=1):
        if (t == "") != (e == ""):
            problems.append(f"Blank-line layout differs at line {number}.")
        elif "{" not in t and t != e:
            problems.append(f"Fixed line {number} was changed.")
        elif "{" in t and not e.strip():
            problems.append(f"Line {number} is empty.")
    if "—" in text or "--" in text:
        problems.append("Listing contains an em dash or double hyphen.")
    if text.endswith("\n"):
        problems.append("Listing ends with a blank line.")
    return problems


# ---- generation -------------------------------------------------------------

SYSTEM = (Path(__file__).resolve().parent / "prompts" / "listing_system_v2.txt").read_text(encoding="utf-8")


def build_prompt(facts: VehicleFacts, feedback: list[str] | None = None) -> str:
    lines = [f"Vehicle: {model_line(facts)}"]
    if facts.kilometres is not None:
        lines.append(f"Kilometres: {facts.kilometres:,}")
    for label, value in (("Engine", normalize_engine(facts.engine)), ("Drivetrain", normalize_drivetrain(facts.drivetrain)),
                         ("Colour", canadian(facts.colour) if facts.colour else None), ("Body", facts.body),
                         ("History", facts.history)):
        if value:
            lines.append(f"{label}: {value}")
    if facts.features:
        lines.append("Features: " + ", ".join(facts.features))
    if facts.badges:
        lines.append("Highlights: " + ", ".join(facts.badges))
    lines.append(
        'Return JSON: {"tagline": "2 to 4 words, ALL CAPS, the car type or standout trait", '
        '"description": "exactly 2 or 3 sentences using only these facts"}'
    )
    if feedback:
        lines.append("Your last answer had these problems, fix them: " + " ".join(feedback))
    return "\n".join(lines)


SCHEMA = {
    "type": "object",
    "properties": {"tagline": {"type": "string"}, "description": {"type": "string"}},
    "required": ["tagline", "description"],
}


def generate(client: OllamaClient, facts: VehicleFacts, price: int | str, contact: Contact,
             model: str | None = None, max_attempts: int = 3, retry: int = 0, mode: str = "weekly") -> Listing:
    """Ask the model for tagline + description, validate, retry once with feedback, render.

    Generation succeeds only when one reply passes every check. Otherwise ``generation_error`` is set and the
    text shown comes from the last reply that could be read, with that reply's problems, so an earlier
    reply's text never survives a later unreadable one without its problems. ``retry`` counts the owner's
    earlier tries on this draft, so each retry gets fresh seeds instead of repeating the same replies.
    ``price`` is the ad's price in ``mode`` (full price or a payment).
    """
    feedback: list[str] = []
    results: list[ChatResult] = []
    generation_error = None
    tagline = description = ""
    text_problems: list[str] = []  # problems of the text in tagline/description
    passed = False
    for attempt in range(1, max_attempts + 1):
        try:
            result = client.chat(
                [{"role": "user", "content": build_prompt(facts, feedback)}],
                model=model, system=SYSTEM, format=SCHEMA, max_output_tokens=200,
                options={"temperature": 0.4 if attempt > 1 else 0.2, "seed": 7 + attempt + 10 * retry},
            )
        except OllamaError as exc:
            generation_error = f"Text generation failed: {exc}"
            break
        results.append(result)
        try:
            data = result.json()
        except ValueError:
            feedback = ["Return valid JSON with tagline and description."]
            continue
        new_tagline = canadian(str(data.get("tagline", ""))).upper().replace("—", " ").strip()
        new_description = canadian(str(data.get("description", ""))).replace("—", ", ").strip()
        if not new_tagline or not new_description:
            feedback = ["Return both a tagline and a description."]
            continue
        tagline, description = new_tagline, new_description
        text_problems = feedback = validate_fields(facts, tagline, description)
        if not feedback:
            passed = True
            break

    if not passed and not generation_error:
        generation_error = (f"Text generation failed: no reply passed the checks after {len(results)} "
                            f"attempt{'s' if len(results) != 1 else ''}.")
    feedback = [generation_error, *text_problems] if generation_error else []
    body = render(facts, tagline or "PLEASE ADD TAGLINE", description or "Please write a description.",
                  price, contact, mode=mode)
    problems = feedback + validate_rendered(body)
    return Listing(title=model_line(facts), description=body, tagline=tagline, body=description,
                   problems=problems, attempts=len(results), results=results,
                   generation_error=generation_error)
