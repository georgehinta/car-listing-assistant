"""Read vehicle facts from a dealer listing screenshot with a local Ollama vision model.

One model call returns the fields and a transcript of every visible line of text. Code then
cross-checks each value against the transcript and plausibility ranges:

    confirmed  value present and found in the transcript
    uncertain  value present but not found, or implausible -> warning, not used in the listing
    missing    not shown

Nothing is guessed. History (one owner, accidents) is only taken from text on the screenshot;
a "view report" link is not history.
"""

from __future__ import annotations

import base64
import io
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from PIL import Image

from services.ollama_client import ChatResult, InvalidJSONError, OllamaClient, OllamaError

PROMPT_VERSION = "extract-v1"
TARGET_LONG_EDGE = 1280   # keeps tall phone screenshots inside the context window, enlarges small crops
NUM_CTX = 8192

TEXT_FIELDS = ["make", "model", "trim", "engine", "drivetrain", "transmission", "colour", "body", "history"]
NUMBER_FIELDS = ["year", "kilometres", "price"]
LIST_FIELDS = ["features", "badges"]
FIELDS = ["year", "make", "model", "trim", "kilometres", "price", "engine", "drivetrain",
          "transmission", "colour", "body", "history", "features", "badges"]

PROMPTS = Path(__file__).resolve().parent / "prompts"
SYSTEM = (PROMPTS / "extract_system_v1.txt").read_text(encoding="utf-8")
USER = (PROMPTS / "extract_user_v1.txt").read_text(encoding="utf-8")

_STR = {"type": ["string", "null"]}
_NUM = {"type": ["integer", "null"]}
_LIST = {"type": "array", "items": {"type": "string"}}
SCHEMA = {
    "type": "object",
    "properties": {
        "text_lines": _LIST,
        **{name: _NUM for name in NUMBER_FIELDS},
        **{name: _STR for name in TEXT_FIELDS},
        **{name: _LIST for name in LIST_FIELDS},
    },
    "required": ["text_lines", *FIELDS],
}


@dataclass
class Field:
    value: Any
    status: str                 # confirmed | uncertain | missing
    note: str = ""

    def to_dict(self) -> dict:
        return {"value": self.value, "status": self.status, "note": self.note}


@dataclass
class Extraction:
    fields: dict[str, Field]
    text_lines: list[str]
    model: str
    result: ChatResult | None = None
    warnings: list[str] = field(default_factory=list)
    recheck_results: list[ChatResult] = field(default_factory=list)   # logged by the caller like `result`

    def confirmed(self, name: str) -> Any:
        """The value if confirmed, else None. Only confirmed values may reach the listing."""
        item = self.fields.get(name)
        return item.value if item and item.status == "confirmed" else None

    def to_dict(self) -> dict:
        return {
            "model": self.model,
            "prompt_version": PROMPT_VERSION,
            "fields": {k: v.to_dict() for k, v in self.fields.items()},
            "text_lines": self.text_lines,
            "warnings": self.warnings,
        }


def prepare_image(path: Path) -> str:
    """Scale the screenshot so its long edge is TARGET_LONG_EDGE px; return base64 PNG."""
    with Image.open(path) as image:
        image = image.convert("RGB")
        factor = TARGET_LONG_EDGE / max(image.size)
        if abs(factor - 1) > 0.05:
            size = (max(1, round(image.width * factor)), max(1, round(image.height * factor)))
            image = image.resize(size, Image.Resampling.LANCZOS)
        buffer = io.BytesIO()
        image.save(buffer, "PNG")
    return base64.b64encode(buffer.getvalue()).decode("ascii")


# ---- cross-checks -------------------------------------------------------

def _squash(text: str) -> str:
    """Lowercase, unify x/×, drop spaces and punctuation so '6.4L 8 Cyl' matches '6.4l8cyl'."""
    text = text.lower().replace("×", "x")
    return re.sub(r"[^a-z0-9.]", "", text)


def _number_in_text(number: int, text: str) -> bool:
    digits = re.sub(r"[^\d]", " ", text.replace(",", ""))
    return str(number) in digits.split()


def _plausible(name: str, value: int) -> bool:
    limits = {
        "year": (1950, date.today().year + 2),
        "kilometres": (0, 1_500_000),
        "price": (500, 1_000_000),
    }
    low, high = limits[name]
    return low <= value <= high


PRICE_LABEL_RE = re.compile(r"\bprice\b", re.I)
NOT_SALE_PRICE_RE = re.compile(r"financ|lease|/\s*(bw|wk|week|mo|month)", re.I)
DOLLARS_RE = re.compile(r"\$\s?(\d{1,3}(?:,\d{3})+|\d{3,7})(?!\s*/)")
ONLY_DOLLARS_RE = re.compile(r"^\s*\$\s?(\d{1,3}(?:,\d{3})+|\d{3,7})\s*$")


def price_from_lines(lines: list[str]) -> int | None:
    """The sale price from a labelled line, for when the model copied it but left the price field empty.

    For example, the transcript had a line like "Total Vehicle Sale Price $27,350" (an invented amount), or the
    label and amount on two lines, but `price` came back null.
    The amount must sit on the label's line or be the whole next line; payment lines ("/ bw") are skipped.
    """
    for i, line in enumerate(lines):
        if not PRICE_LABEL_RE.search(line) or NOT_SALE_PRICE_RE.search(line):
            continue
        after = line[PRICE_LABEL_RE.search(line).end():]
        match = DOLLARS_RE.search(after)
        if not match and i + 1 < len(lines):
            match = ONLY_DOLLARS_RE.match(lines[i + 1])
        if match:
            value = int(match.group(1).replace(",", ""))
            if _plausible("price", value):
                return value
    return None


HISTORY_WORDS = ("owner", "accident", "damage", "lien", "rebuilt", "salvage", "history")
REPORT_LINK_WORDS = ("carfax", "view report", "autocheck")  # history-report links are not badges or features


def check(raw: dict, model: str = "", result: ChatResult | None = None) -> Extraction:
    """Turn raw model JSON into fields with confirmed/uncertain/missing status."""
    lines = [str(line) for line in raw.get("text_lines") or [] if str(line).strip()]
    transcript = "\n".join(lines)
    squashed = _squash(transcript)
    fields: dict[str, Field] = {}

    for name in NUMBER_FIELDS:
        value = raw.get(name)
        if isinstance(value, str):
            digits = re.sub(r"[^\d]", "", value)
            value = int(digits) if digits else None
        if value is None:
            fields[name] = Field(None, "missing")
        elif not isinstance(value, int) or not _plausible(name, value):
            fields[name] = Field(value, "uncertain", "value looks implausible")
        elif not _number_in_text(value, transcript):
            fields[name] = Field(value, "uncertain", "not found in the screenshot text")
        else:
            fields[name] = Field(value, "confirmed")

    for name in TEXT_FIELDS:
        value = raw.get(name)
        value = value.strip() if isinstance(value, str) else None
        if not value or value.lower() in {"null", "none", "n/a"}:
            fields[name] = Field(None, "missing")
        elif _squash(value) not in squashed:
            fields[name] = Field(value, "uncertain", "not found in the screenshot text")
        elif name == "history" and not any(word in value.lower() for word in HISTORY_WORDS):
            fields[name] = Field(None, "missing", "no history text, only a report link")
        else:
            fields[name] = Field(value, "confirmed")

    # Values already captured in another field (e.g. trim "Sport") are not features or badges.
    taken = {_squash(str(f.value)) for f in fields.values() if f.value is not None}
    for name in LIST_FIELDS:
        items = [str(i).strip() for i in raw.get(name) or [] if i is not None and str(i).strip()]
        items = [i for i in items if i.lower() not in {"none", "null", "n/a"} and _squash(i) not in taken
                 and not any(word in i.lower() for word in REPORT_LINK_WORDS)]
        kept = [i for i in items if _squash(i) in squashed]
        dropped = [i for i in items if i not in kept]
        fields[name] = Field(kept, "confirmed" if kept else "missing",
                             f"not found in the screenshot text: {', '.join(dropped)}" if dropped else "")

    if fields["price"].status == "missing":
        found = price_from_lines(lines)
        if found is not None:
            fields["price"] = Field(found, "confirmed")

    extraction = Extraction(fields=fields, text_lines=lines, model=model, result=result)
    labels = {"kilometres": "Kilometres", "price": "Price"}
    for name in ("year", "make", "model", "kilometres", "engine"):
        item = fields[name]
        label = labels.get(name, name.capitalize())
        if item.status == "missing":
            extraction.warnings.append(f"{label} not found on the screenshot.")
        elif item.status == "uncertain":
            extraction.warnings.append(f"{label} \"{item.value}\" is uncertain ({item.note}). Please check it.")
    for name in ("trim", "drivetrain", "colour", "history"):
        item = fields[name]
        if item.status == "uncertain":
            extraction.warnings.append(f"{name.capitalize()} \"{item.value}\" is uncertain ({item.note}). Please check it.")
    if not lines:
        extraction.warnings.append("The model returned no readable text. Is the screenshot clear?")
    return extraction


MAX_ATTEMPTS = 3
RETRY_OPTIONS = {"repeat_penalty": 1.1}   # only on retries; the first attempt keeps the benchmarked settings


RECHECK_PROMPT_VERSION = "extract-recheck-v1"
RECHECK_LABELS = {"year": "model year", "kilometres": "kilometres (odometer)", "price": "purchase or sale price"}
RECHECK_SCHEMA = {"type": "object", "properties": {"lines": _LIST}, "required": ["lines"]}


def recheck_numbers(client: OllamaClient, image: str, model: str, raw: dict, extraction: Extraction) -> Extraction:
    """Ask again, one field at a time, for numbers the model read but left out of its own transcript.

    The full transcript sometimes skips the dollar lines (the price field was right, but the transcript listed
    only "Purchase Price"), which left the price uncertain and the weekly payment empty. A short
    second read copies just that line; the usual cross-check then decides. Other fields are untouched.
    """
    pending = [name for name in NUMBER_FIELDS
               if extraction.fields[name].status == "uncertain"
               and extraction.fields[name].note == "not found in the screenshot text"]
    if not pending:
        return extraction
    extra_lines: list[str] = []
    results: list[ChatResult] = []
    for name in pending:
        try:
            result = client.chat(
                [{"role": "user", "images": [image],
                  "content": f"Copy, exactly as written, the line or lines on this screenshot that show the vehicle's "
                             f"{RECHECK_LABELS[name]}, with the label and the number. Return an empty list if it is not shown."}],
                model=model, system=SYSTEM, format=RECHECK_SCHEMA, max_output_tokens=120,
                options={"temperature": 0, "seed": 42, "num_ctx": NUM_CTX},
            )
            lines = result.json().get("lines") or []
        except (OllamaError, ValueError, AttributeError):
            continue
        results.append(result)
        extra_lines += [str(line) for line in lines if str(line).strip()]
    if not extra_lines:
        extraction.recheck_results = results
        return extraction
    rechecked = check(dict(raw, text_lines=list(raw.get("text_lines") or []) + extra_lines),
                      model=extraction.model, result=extraction.result)
    rechecked.recheck_results = results
    return rechecked


def extract(client: OllamaClient, screenshot: Path, model: str) -> Extraction:
    """Run the vision model on one screenshot and cross-check the result.

    The first call after a cold model load can fall into a repetition loop in `text_lines` until it hits
    the output cap, leaving cut-off JSON (seen on a real iPhone screenshot, 2026-11-18). That is retried:
    the model is warm by then, and later attempts add a repeat penalty.
    """
    image = prepare_image(screenshot)
    error: InvalidJSONError | None = None
    for attempt in range(MAX_ATTEMPTS):
        options = {"temperature": 0, "seed": 42, "num_ctx": NUM_CTX, **(RETRY_OPTIONS if attempt else {})}
        result = client.chat(
            [{"role": "user", "content": USER, "images": [image]}],
            model=model,
            system=SYSTEM,
            format=SCHEMA,
            max_output_tokens=1200,
            options=options,
        )
        try:
            raw = result.json()
            extraction = check(raw, model=result.model, result=result)
        except InvalidJSONError as exc:
            error = exc
            continue
        return recheck_numbers(client, image, model, raw, extraction)
    raise InvalidJSONError(f"{error} (after {MAX_ATTEMPTS} attempts)", error.result) from None
