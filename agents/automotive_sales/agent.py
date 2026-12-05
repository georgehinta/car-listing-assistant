"""Mobile Car Posting Agent pipeline: screenshot + photos + price -> draft listing.

    python -m agents.automotive_sales.agent SCREENSHOT PAYMENT PHOTO [PHOTO ...]

Order of work keeps one large model in VRAM at a time:
  1. Pillow photo processing (no model)
  2. vision model: read the screenshot, classify photo views; then unload it
  3. qwen3:8b: tagline + description; validate; render the template
"""

from __future__ import annotations

import argparse
import base64
import io
import sys
import time
from pathlib import Path

from PIL import Image

from agents.automotive_sales import extract as extract_mod
from agents.automotive_sales import listing as listing_mod
from agents.automotive_sales import payments
from agents.automotive_sales import polish as polish_mod
from agents.automotive_sales.drafts import DraftStore, payment_from_text
from agents.automotive_sales.photos import VIEW_ORDER, Photo, process_all, suggest_order
from services.config import Config, load_config
from services.ollama_client import OllamaClient, OllamaError
from services.run_log import RunLog

AGENT = "automotive_sales"
VISION_MODEL = "qwen2.5vl:7b"  # chosen by benchmarks/vision_extract.py; see benchmarks/README.md
VIEW_PROMPT_VERSION = "photo-view-v1"
FACT_FIELDS = ["year", "make", "model", "trim", "kilometres", "engine", "drivetrain", "colour", "body", "history"]


def classify_views(client: OllamaClient, photos: list[Photo], folder: Path, model: str, log: RunLog,
                   run_ids: list[str]) -> None:
    """Label each processed photo with a view from VIEW_ORDER. Failures leave the view empty."""
    schema = {"type": "object", "properties": {"view": {"type": "string", "enum": VIEW_ORDER}}, "required": ["view"]}
    for photo in photos:
        with Image.open(folder / photo.processed_name) as image:
            image.thumbnail((512, 512))
            buffer = io.BytesIO()
            image.save(buffer, "JPEG", quality=80)
        try:
            result = client.chat(
                [{"role": "user", "images": [base64.b64encode(buffer.getvalue()).decode("ascii")],
                  "content": "Which view of the vehicle does this photo show? Answer with one of: "
                             + ", ".join(VIEW_ORDER) + "."}],
                model=model, format=schema, max_output_tokens=20, options={"temperature": 0},
            )
            view = result.json().get("view")
            photo.view = view if view in VIEW_ORDER else None
            run_ids.append(log.log_run(agent=AGENT, prompt_version=VIEW_PROMPT_VERSION, result=result,
                                       extra={"step": "photo_view"}))
        except (OllamaError, ValueError):
            photo.view = None


def facts_from(extraction: dict) -> listing_mod.VehicleFacts:
    """Only confirmed values (or values the owner corrected, which are marked confirmed) reach the listing."""
    fields = extraction["fields"]

    def confirmed(name):
        item = fields.get(name) or {}
        return item.get("value") if item.get("status") == "confirmed" else None

    return listing_mod.VehicleFacts(
        **{name: confirmed(name) for name in FACT_FIELDS},
        features=confirmed("features") or [],
        badges=confirmed("badges") or [],
    )


def confirmed_number(extraction: dict, name: str) -> int | None:
    item = (extraction or {}).get("fields", {}).get(name) or {}
    value = item.get("value")
    return value if item.get("status") == "confirmed" and isinstance(value, int) else None


def apply_payment_estimate(draft: dict, rules: dict | None = None) -> list[str]:
    """Fill in the ad's price from the screenshot's confirmed price when the owner left it empty.

    The price mode is the ad's own (the owner switched tabs), else full price for a car under the cash-price
    limit, else the dealer's default. Every period is saved in payment_estimate so a tab switch is instant."""
    rules = rules or payments.RULES
    if payments.ad_price(draft):
        draft.setdefault("price_mode", rules["default_mode"])
        return []
    price = confirmed_number(draft.get("extraction"), "price")
    if not price:
        draft.setdefault("price_mode", rules["default_mode"])
        return ["No confirmed price on the screenshot, so the ad's price was not calculated. Enter it under Price."]
    estimate = payments.estimate(price, confirmed_number(draft.get("extraction"), "year"), rules)
    chosen = draft.get("price_mode") in payments.MODES
    mode = draft["price_mode"] if chosen else ("full" if estimate.cash_price else rules["default_mode"])
    draft["price_mode"] = mode
    payments.set_ad_price(draft, payments.amount_for(estimate.to_dict(), mode))
    draft["payment_source"] = "calculator"
    draft["payment_estimate"] = estimate.to_dict()
    if estimate.cash_price and not chosen:
        return [f"Under ${rules['cash_price_below']:,}: your rule is to post the cash price (${price:,}), "
                "so this ad shows the full price. Switch tabs under Price to show a payment instead."]
    return []


def contact_from(config: Config) -> listing_mod.Contact:
    return listing_mod.Contact(
        name=config.contact_name or "[set LISTING_CONTACT_NAME in .env]",
        phone=config.contact_phone or "000-000-0000",
        hours=config.contact_hours,
        dealer_number=config.dealer_number,
    )


FUEL_PROMPT_VERSION = "fuel-type-v1"
FUEL_PROMPT = Path(__file__).resolve().parent / "prompts" / "fuel_type_v1.txt"


def guess_fuel(client: OllamaClient, facts: dict, log: RunLog | None, draft_id: str) -> dict | None:
    """Ask the local text model for the fuel type when the ad and the known-model list cannot tell.
    Returns {"value", "run_id"} or None. The owner sees it marked as a guess and can change it."""
    from agents.automotive_sales import handoff   # here: handoff imports this module's neighbours
    options = handoff.FUEL_TYPES + ["unknown"]
    car = ", ".join(f"{k}: {facts.get(k)}" for k in ("year", "make", "model", "trim", "engine", "drivetrain") if facts.get(k))
    if not car:
        return None
    try:
        result = client.chat([{"role": "user", "content": f"Vehicle: {car}"}], system=FUEL_PROMPT.read_text(encoding="utf-8"),
                             format={"type": "object", "properties": {"fuel_type": {"type": "string", "enum": options}},
                                     "required": ["fuel_type"]},
                             max_output_tokens=60, options={"temperature": 0})
        value = (result.json() or {}).get("fuel_type")
    except (OllamaError, ValueError, AttributeError, TypeError):
        return None
    run_id = log.log_run(agent=AGENT, prompt_version=FUEL_PROMPT_VERSION, result=result,
                         extra={"step": "fuel_type", "draft": draft_id}) if log else None
    return {"value": value, "run_id": run_id} if value in handoff.FUEL_TYPES else None


def polisher_for(config: Config) -> polish_mod.Polisher | None:
    """The photo polisher, or None when it is switched off or darktable is not installed."""
    if not config.photo_polish:
        return None
    darktable = polish_mod.find_darktable(config.darktable_cli)
    return polish_mod.Polisher(darktable, config.data_dir / "darktable") if darktable else None


def process_draft(store: DraftStore, draft_id: str, config: Config, client: OllamaClient | None = None,
                  vision_model: str = VISION_MODEL, polisher=polisher_for) -> dict:
    """Run the whole pipeline for a stored draft. Never raises: errors end up in the draft."""
    client = client or OllamaClient.from_config(config)
    log = store.run_log or RunLog(config.runs_dir)
    draft = store.load(draft_id)
    folder = store.path(draft_id)
    timings: dict[str, float] = {}
    run_ids: list[str] = []
    warnings: list[str] = []
    try:
        started = time.perf_counter()
        photos, photo_warnings = process_all([folder / "originals" / n for n in draft["originals"]], folder / "photos")
        warnings += photo_warnings
        timings["photos_s"] = round(time.perf_counter() - started, 1)

        started = time.perf_counter()
        polished: set[str] = set()
        if config.photo_polish:   # the owner's professional look on every photo; the processed copy stays
            polished, polish_warnings = polish_mod.polish_all(
                polisher(config) if callable(polisher) else polisher, folder / "photos", folder / "polished",
                [p.processed_name for p in photos])
            warnings += polish_warnings
        timings["polish_s"] = round(time.perf_counter() - started, 1)

        started = time.perf_counter()
        extraction = extract_mod.extract(client, folder / "source" / draft["screenshot"], vision_model)
        run_ids.append(log.log_run(agent=AGENT, prompt_version=extract_mod.PROMPT_VERSION, result=extraction.result,
                                   extra={"step": "extract", "draft": draft_id}))
        for recheck in extraction.recheck_results:
            run_ids.append(log.log_run(agent=AGENT, prompt_version=extract_mod.RECHECK_PROMPT_VERSION, result=recheck,
                                       extra={"step": "extract_recheck", "draft": draft_id}))
        classify_views(client, photos, folder / "photos", vision_model, log, run_ids)
        client.unload(vision_model)
        timings["vision_s"] = round(time.perf_counter() - started, 1)

        ordered, note = suggest_order(photos)
        draft["photos"] = [dict(p.to_dict(), polished=p.processed_name in polished, use_polish=True) for p in photos]
        draft["photo_order"] = [p.processed_name for p in ordered]
        draft["photo_note"] = note
        draft["extraction"] = extraction.to_dict()
        warnings += extraction.warnings
        warnings += [f"Photo {p.original_name}: {w}" for p in photos for w in p.warnings]

        warnings += apply_payment_estimate(draft, payments.load_rules(config.data_dir))
        started = time.perf_counter()
        facts = facts_from(draft["extraction"])
        result = listing_mod.generate(client, facts, payments.ad_price(draft) or "?", contact_from(config),
                                      mode=payments.price_mode(draft))
        for chat in result.results:
            run_ids.append(log.log_run(agent=AGENT, prompt_version=listing_mod.PROMPT_VERSION, result=chat,
                                       extra={"step": "listing", "draft": draft_id}))
        timings["text_s"] = round(time.perf_counter() - started, 1)

        if not config.contact_name or not config.contact_phone:
            warnings.append("Contact name or phone is not set. Add LISTING_CONTACT_NAME and LISTING_CONTACT_PHONE to .env.")
        from agents.automotive_sales import handoff
        if not handoff.detected_vehicle(dict(draft, facts=facts.__dict__), config)["fuel_type"]:
            draft["fuel_guess"] = guess_fuel(client, facts.__dict__, log, draft_id)
        draft.update(
            # Photos and facts are fine, so a failed text step stays a draft the owner can retry,
            # but approval is refused until a rewrite succeeds.
            status="draft", rewrite_failed=bool(result.generation_error),
            facts=facts.__dict__, title=result.title, description=result.description,
            generated_description=result.description, problems=result.problems,
        )
    except Exception as exc:  # keep the draft and say what went wrong
        draft["status"] = "error"
        warnings.append(f"Processing failed: {exc}")
    draft["warnings"] = warnings
    draft["run_ids"] = run_ids
    draft["timings"] = timings
    store.save(draft)
    return draft


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Create a Marketplace draft from a screenshot and photos.")
    parser.add_argument("screenshot", type=Path)
    parser.add_argument("payment", help="the price to show in the default price mode, e.g. 121 a week")
    parser.add_argument("photos", type=Path, nargs="+")
    args = parser.parse_args(argv)

    config = load_config()
    store = DraftStore(config.data_dir, config.output_dir, RunLog(config.runs_dir))
    draft = store.create([(p.name, p.read_bytes()) for p in args.photos],
                         (args.screenshot.name, args.screenshot.read_bytes()), payment_from_text(args.payment))
    draft = process_draft(store, draft["id"], config)
    sys.stdout.reconfigure(encoding="utf-8")
    print(f"Draft {draft['id']}: {draft['status']}  timings {draft['timings']}")
    for warning in draft["warnings"] + draft["problems"]:
        print(f"  ! {warning}")
    print(f"\nTITLE: {draft['title']}\n\n{draft['description']}")
    print("\nPhoto order:", ", ".join(f"{p['original_name']}={p['view']}" for p in
                                       sorted(draft['photos'], key=lambda p: draft['photo_order'].index(p['processed_name']))))
    return 0 if draft["status"] == "draft" else 1


if __name__ == "__main__":
    raise SystemExit(main())
