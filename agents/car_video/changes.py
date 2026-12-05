"""Turn a typed change request ("start with the side photo, payment $189") into video edits.

qwen3:8b maps the request onto the video's fields: its text lines, its nine photo slots and its look.
It answers with JSON in the schema below. Code then checks every edit:
- the field exists, a photo is one of the ad's, a look is one of the four;
- a text line may only make a claim (new, warranty, one owner, no accidents, low kilometres...) that the
  owner's request or the video already contains.
The owner sees the edits and applies or dismisses them; that decision is logged against the run.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from agents.car_video import builder
from agents.car_video.store import effective_fields, effective_slots
from services.ollama_client import OllamaClient, OllamaError
from services.run_log import RunLog

AGENT = "car_video"
PROMPT_VERSION = "video-change-v1"
PROMPT_PATH = Path(__file__).resolve().parent / "prompts" / "change_request_v1.txt"
MAX_REQUEST_LENGTH = 300
MAX_OUTPUT_TOKENS = 800   # room for a full list; unchanged fields are dropped by check_changes
CLAIMS = [
    r"\bbrand[- ]new\b", r"\bnew\b", r"\bwarrant", r"\bcertified\b", r"\binspect", r"\bmint\b", r"\bperfect\b",
    r"\bflawless\b", r"\bpristine\b", r"\bimmaculate\b", r"\bexcellent\b", r"\blike[- ]new\b", r"\bcondition\b",
    r"\bservice[ds]?\b", r"\bmaintain", r"\baccident", r"\bone[- ]owner\b", r"\bcarfax\b", r"\bclean title\b",
    r"\blow (km|kms|kilomet|mileage|miles)", r"\bonly\b",
]
FIELD_NAMES = builder.FIELD_KEYS + builder.SLOT_KEYS + ["look"]
# "not_possible" comes first: the model settles what it cannot do before it lists edits.
SCHEMA = {
    "type": "object",
    "properties": {
        "not_possible": {"type": "string"},
        "changes": {
            "type": "array",
            "maxItems": 26,
            "items": {
                "type": "object",
                "properties": {"field": {"type": "string", "enum": FIELD_NAMES}, "value": {"type": "string"}},
                "required": ["field", "value"],
            },
        },
    },
    "required": ["not_possible", "changes"],
}
LABELS = {key: f"{scene}: {label}" for key, label, scene in builder.FIELDS}
LABELS.update({slot: f"{scene}: {label}" for slot, label, scene, _ in builder.SLOTS})
LABELS["look"] = "Look"


class ChangeError(ValueError):
    pass


@dataclass
class Suggestion:
    changes: list[dict] = field(default_factory=list)   # {field, label, kind, old, new}
    not_possible: str = ""
    dropped: list[str] = field(default_factory=list)    # edits refused by the checks, in plain words
    run_id: str | None = None

    def to_dict(self) -> dict:
        return {"changes": self.changes, "not_possible": self.not_possible, "dropped": self.dropped,
                "run_id": self.run_id}


def prompt_input(video: dict, request: str) -> str:
    """The user message: the video's current state as labelled lines, then the request (small models read
    flat lines more reliably than nested JSON)."""
    fields = effective_fields(video)
    slots = effective_slots(video)
    views = video.get("photo_views", {})
    lines = ["Text lines (field (what it is) = current value):"]
    lines += [f'{key} ({scene}: {label}) = "{fields.get(key, "")}"' for key, label, scene in builder.FIELDS]
    lines += ["", "Photo slots (field (shot) = current photo):"]
    lines += [f"{slot} ({label}) = {slots.get(slot, '')}" for slot, label, _, _ in builder.SLOTS]
    lines += ["", "available_photos (name: view):"]
    lines += [f"{name}: {(views.get(name) or 'photo').replace('_', ' ')}" for name in video.get("photos", [])]
    lines += ["", f"look = {video.get('look')}. looks (id: name): "
              + ", ".join(f"{key}: {look['label']}" for key, look in builder.LOOKS.items())]
    lines += ["", f"Request: {request}"]
    return "\n".join(lines)


def check_changes(video: dict, request: str, proposed: list) -> Suggestion:
    """Keep only valid edits that change something; explain each one that is refused."""
    fields, slots = effective_fields(video), effective_slots(video)
    known_text = (request + " " + " ".join(fields.values())).lower()
    result = Suggestion()
    latest: dict[str, str] = {}
    for item in proposed if isinstance(proposed, list) else []:
        if isinstance(item, dict) and item.get("field") in FIELD_NAMES and isinstance(item.get("value"), str):
            latest[item["field"]] = item["value"]
    for name, value in latest.items():
        label = LABELS[name]
        if name == "look":
            if value not in builder.LOOKS:
                result.dropped.append(f"{label}: there is no look called {value!r}.")
            elif value != video.get("look"):
                result.changes.append({"field": name, "label": label, "kind": "look", "old": video.get("look"),
                                       "new": value})
            continue
        if name in builder.SLOT_KEYS:
            if value not in video.get("photos", []):
                result.dropped.append(f"{label}: {value!r} is not one of this ad's photos.")
            elif value != slots.get(name):
                result.changes.append({"field": name, "label": label, "kind": "photo", "old": slots.get(name),
                                       "new": value})
            continue
        if name == "finance.period":
            period = value.strip().lower()
            if period not in builder.PERIODS:
                result.dropped.append(f"{label}: choose none, week, biweekly or month.")
            elif period != fields.get(name, ""):
                result.changes.append({"field": name, "label": label, "kind": "period", "old": fields.get(name, ""),
                                       "new": period})
            continue
        text = re.sub(r"\s+", " ", value).strip().upper()[:builder.MAX_FIELD_LENGTH]
        unsupported = [p for p in CLAIMS if re.search(p, text, re.I) and not re.search(p, known_text, re.I)]
        if unsupported:
            result.dropped.append(f"{label}: \"{text}\" makes a claim you did not ask for, so it was left out.")
        elif text != fields.get(name, ""):
            result.changes.append({"field": name, "label": label, "kind": "text", "old": fields.get(name, ""),
                                   "new": text})
    return result


def suggest(client: OllamaClient, video: dict, request: str, log: RunLog | None = None,
            model: str | None = None) -> Suggestion:
    """Ask the local model for edits that carry out `request`. Raises ChangeError with a message for the owner."""
    request = re.sub(r"\s+", " ", request or "").strip()
    if not request:
        raise ChangeError("Type what you want changed.")
    if len(request) > MAX_REQUEST_LENGTH:
        raise ChangeError(f"Keep the request under {MAX_REQUEST_LENGTH} characters.")
    system = PROMPT_PATH.read_text(encoding="utf-8")
    try:
        result = client.chat([{"role": "user", "content": prompt_input(video, request)}], system=system,
                             model=model, format=SCHEMA, max_output_tokens=MAX_OUTPUT_TOKENS,
                             options={"temperature": 0})
    except (OllamaError, ValueError) as exc:
        if log:
            log.log_run(agent=AGENT, prompt_version=PROMPT_VERSION, model=model or client.default_model,
                        status='error', error=str(exc), extra={'step': 'change_request', 'video': video['id']})
        raise ChangeError(f"The local model could not answer: {exc}") from None
    run_id = log.log_run(agent=AGENT, prompt_version=PROMPT_VERSION, result=result,
                         extra={"step": "change_request", "video": video["id"]}) if log else None
    try:
        data = result.json()
    except ValueError:
        data = None
    if (not isinstance(data, dict) or not isinstance(data.get('not_possible'), str)
            or not isinstance(data.get('changes'), list) or len(data['changes']) > 26
            or any(not isinstance(item, dict) or item.get('field') not in FIELD_NAMES
                   or not isinstance(item.get('value'), str) for item in data['changes'])):
        raise ChangeError("The local model's answer was not usable. Try saying it another way.")
    suggestion = check_changes(video, request, data.get("changes"))
    suggestion.not_possible = str(data.get("not_possible") or "").strip()[:300]
    suggestion.run_id = run_id
    return suggestion
