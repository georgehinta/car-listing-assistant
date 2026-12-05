# Mobile Car Posting Agent — Specification (v2)

**Priority:** 1 · **Status:** Spec only · **Target:** Milestone 03 · **Agent folder:** `agents/automotive_sales/`

v2 replaces the typed-input design (v1) with the owner's mobile workflow of 2026-11-17. The v1 rules that still
apply (code renders the template, the model writes only the free-text fields, strict validation) are kept below.

## Goal

From an iPhone, turn **vehicle photos + a dealership listing screenshot + an approved payment** into a
ready-to-post Facebook Marketplace package: ordered photos, a title, and a description in the owner's house format.
The owner reviews, edits, approves, and posts by hand.

## Inputs (only these three)

| # | Input | Notes |
|---|---|---|
| 1 | **Vehicle photos** | Multiple iPhone photos (HEIC or JPEG). Originals are kept unchanged. |
| 2 | **Weekly payment** | Dealership-approved weekly amount, a plain number (e.g. `121`). Printed as `$121` in the template's payment line. |
| 3 | **Listing screenshot** | One image of the dealership inventory page. Reference only; never part of the photo gallery. |

No stock number, VIN, or inventory URL. Contact name, phone, and hours come from `.env` (`LISTING_CONTACT_*`).

## Processing pipeline

1. Receive photos, payment, and screenshot; save them as a new draft (`DATA_DIR/drafts/<draft_id>/`).
2. **Extract** vehicle facts from the screenshot with a local Ollama vision model.
3. **Validate** extraction: types and formats (year, km, price), and confirmed vs. uncertain per field.
4. Unload the vision model (one large model in VRAM at a time).
5. **Process photos** with Pillow: fix EXIF orientation, resize, compress, detect duplicates, suggest an order.
6. **Generate** the title and description with `qwen3:8b` from the confirmed facts only.
7. **Validate** the listing against the extracted facts and the financing rules below.
8. Show the **review screen**; the owner edits, then saves or approves ([decision 0002](../decisions/0002-human-approval-mechanism.md)).
9. **Export** the approved package (photos + text) for posting from the phone.

Every model call is written to the run log with model, prompt version, tokens, and latency.

## Screenshot extraction

The vision model returns JSON (schema-constrained via Ollama `format`). Each field has a value, a status, and
where in the screenshot it came from:

```json
{"year": {"value": 2026, "status": "confirmed", "evidence": "2026 Kia Sportage LX"},
 "kilometres": {"value": 11162, "status": "confirmed", "evidence": "11,162 km"},
 "drivetrain": {"value": null, "status": "missing"}}
```

Fields: year, make, model, trim, kilometres, price, engine, drivetrain, transmission, colour,
Carfax / ownership notes, features (list), selling points (list). `status` is `confirmed` (clearly visible), `uncertain` (partly visible or ambiguous),
or `missing`.

Rules:
- Only what is visible. No specs, history, condition, or financing terms that the screenshot does not show.
- Uncertain fields appear as warnings on the review screen and are **not** used in the listing until the
  owner confirms or corrects them.
- Code cross-checks the model: numbers must parse, and the evidence text must contain the value. A failed
  check downgrades the field to `uncertain`.
- The original screenshot is stored with the draft and shown next to the extracted facts.

**Model choice** is decided by a benchmark on synthetic screenshots (field accuracy, latency, VRAM fit on the
RTX 3070). Candidates to check in the Ollama library: Qwen2.5-VL 7B, Qwen3-VL 8B, Gemma 3 4B, MiniCPM-V.
None is installed; each needs a download first. Pick the smallest model that reaches the accuracy target.

## Photo processing (Pillow)

- Originals are never modified. Processed copies go in the draft folder.
- Allowed changes: rotate to correct orientation, resize (long edge about 2048 px), JPEG compression,
  strip metadata (location) from the processed copies.
- Not allowed: retouching, filters that change colours, cropping out damage, editing the odometer, adding
  or removing anything.
- Duplicates and near-duplicates (perceptual hash) are flagged, not deleted.
- Order: the ad keeps the order the owner selected the photos in (decided 2026-11-18; the earlier
  view-based reordering scrambled the owner's chosen sequence). View labels are shown for reference and
  never reorder the ad; duplicates are flagged in place. The owner can still reorder by hand.
- HEIC: Pillow cannot read HEIC without an extra plugin. The first version asks Safari to upload JPEG
  (iOS converts on upload in most cases); HEIC support is an open item.

## Listing generation

Code renders the template; `qwen3:8b` writes only the title tagline and the 2 to 3 sentence description,
as JSON, from confirmed facts. Same token budget as v1: input ≤ 500 tokens, output ≤ 120 tokens.

The Marketplace **title** is code-built: `Year Make Model Trim` (fields that are missing are left out).

### Template (owner decision 2026-11-17: use the owner's template exactly)

The description always uses the owner's template,
[`marketplace_listing_v1.txt`](../../agents/automotive_sales/templates/marketplace_listing_v1.txt), unchanged.
Golden example: [`tests/fixtures/listings/`](../../tests/fixtures/listings/).

**Fixed lines, printed on every listing character for character:** `CLEAN TITLE!! ✅`, the money bag line,
the international license line, the 0 down payments line, the 6 months no payments line, the financing line,
the contact block (from `.env`), and the closing line. These are owner-approved standing text, not model
claims, so the validator does not treat them as invented facts. No financing disclosure line is added.

**The five fields that change per car:**

| Field | Produced by | Rule |
|---|---|---|
| Model line | Code | `Year Make Model Trim`; trim left out if missing; never invented |
| Tagline | `qwen3:8b` | ALL CAPS, 2 to 4 words, car type or standout trait; code appends ` ✅` |
| Spec line | Code | `11,162 KM \| 2.5L 4-Cyl \| AWD`; `\| Drivetrain` left out if missing; never guessed |
| Description | `qwen3:8b` | Exactly 2 to 3 sentences; colour, trim, key features, ownership and accident history only if confirmed |
| Weekly payment | Code | `⬇️ Payments as low as $[number] with 0 down!` with the owner's weekly amount |

- The extracted price is reference only. It is never printed: the template's money bag line covers price.
- "One owner" only if confirmed. "No reported accidents, per the Carfax report" only if the source says
  the Carfax shows no reported accidents.

## Review screen (mobile-first PWA, iPhone Safari)

**Main screen:** three input areas (Photos, Payment, Listing screenshot) and one large **Generate Ad** button.

**Results screen:**
- Photos in the suggested order (reorderable), duplicates marked
- Editable title and description
- Extracted specs with confirmed/uncertain marks, next to the screenshot
- Weekly payment
- Warnings: missing or uncertain fields, validation failures
- Buttons: **Copy Title**, **Copy Description**, **Download Photos**, **Save Draft**, **Approve**

iPhone notes: the clipboard API and sharing files to the Photos app (Web Share API) both require HTTPS, which
Tailscale Serve provides. "Download Photos" uses the share sheet so the owner can choose **Save Images**.

## Access and security

- Reached from the iPhone only over **Tailscale** (Tailscale Serve, HTTPS on the private tailnet). Never Funnel,
  never port forwarding.
- Ollama, n8n, and drafts stay bound to `127.0.0.1`; the app is the only thing exposed, and only on the tailnet.
- Drafts and photos stay in `data/` and `outputs/` (git-ignored). Tests use synthetic screenshots and photos only.

## Keeping the app current

The app runs from the main checkout. Every 15 minutes the "AI-HQ Car App Update" task
(`scripts/register_car_app_update.ps1`, logic in `app/updater.py`) pulls merged fixes from `main`. It
restarts the app when app code changed and nobody is using it, and starts the app if it is not running.
It never touches a checkout that is on another branch, has uncommitted changes or has local commits. It
waits while a listing is being generated or the app is open. `data/car_app/STOP` pauses it (its own file: the
Development Manager's `data/manager/STOP` does not). Each run writes a line to `logs/car_app_update.log`. Problems reach the owner's ntfy
topic once per commit.

## Strict text rules (from v1, enforced by the validator)

1. No em dash (`—`) or double hyphen (`--`).
2. No invented facts: anything not confirmed in the extraction (or confirmed by the owner) is left out.
3. Forbidden: "Price is always negotiable", "96 months", "++ doc and tax", and any price or stock number line
   in the description.
4. No extra sections, headings, or commentary. Description is 2 to 3 sentences; tagline is ALL CAPS.
5. Canadian spelling (e.g. "Gray" in the source is written "grey"). The phone number is always the configured
   contact number, never one from the screenshot.
6. Blank-line layout matches the template exactly; no trailing blank lines.
7. Fixed lines match the template character for character.
8. The output is the finished description only, with nothing before or after it.

## Posting

Marketplace posting is from the owner's personal account. No official personal-account publishing API is
assumed. The output is a ready-to-post package (individual images + copyable text). Automated posting is out of
scope until the owner confirms a supported route for each destination. The roadmap first builds the
local vehicle form, then reviews Facebook capabilities for personal Marketplace and car-sale groups.

The intended handoff selects the vehicle category and applicable attributes, uses the reviewed title
and description verbatim, and uploads only the approved photos in their final order. Review the list
of eligible groups with the owner before publication. A successful Marketplace listing and each
group share have separate outcomes. Keep a receipt for successful destinations before retrying a
partial delivery. Where Meta provides a manual flow, show the same approved values and photos on
the phone so the owner can complete that destination in Facebook.

Milestone 04 builds this handoff as a package for Muse, who posts in the owner's browser. See
[muse-handoff.md](muse-handoff.md).

## Acceptance test (Milestone 03)

On an iPhone over Tailscale: upload 5 to 10 synthetic vehicle photos, one synthetic listing screenshot, and a
weekly payment. The app extracts the details, generates the formatted listing, optimizes the photos, flags
missing information, and shows the review screen. The owner can copy the description and save the photos
without a desktop computer.

## Open decisions (owner)

Decided 2026-11-17: the owner's template is used exactly as given, all fixed lines on every listing,
weekly payment only, no added disclosure line.

1. **Dependencies.** Pillow 12.0.0 is already installed (MIT-CMU license). Approve its use, plus downloading
   vision-model candidates for the benchmark and installing Tailscale on the PC and iPhone.
2. **Web server.** Standard library `http.server` (no install, more code) or an approved framework.

## Reuse candidates

See [open-source-reuse-audit.md](../open-source-reuse-audit.md).
