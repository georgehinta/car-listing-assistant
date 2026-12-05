# Mobile Car Posting Agent

Turns **vehicle photos + a dealer listing screenshot + a weekly payment** into a ready-to-post Facebook
Marketplace ad in the owner's template. Everything runs locally on Ollama. Nothing is posted automatically.

Spec: [docs/agents/automotive-marketplace-agent.md](../../docs/agents/automotive-marketplace-agent.md)

## Run it

```powershell
pip install -r requirements.txt                  # Pillow only
Copy-Item .env.example .env                      # then set LISTING_CONTACT_NAME and LISTING_CONTACT_PHONE
python -m agents.automotive_sales.app.server     # http://127.0.0.1:8765
```

Keep it running at every Windows logon (per-user task "AI-HQ Car App", log in `logs/car_app.log`):

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install_car_app_autostart.ps1
```

From the iPhone (private, HTTPS, over Tailscale only):

```powershell
tailscale serve --bg 8765                        # https://<pc-name>.<tailnet>.ts.net
```

Open that address in Safari, then Share > **Add to Home Screen**. Never use `tailscale funnel`, which would
make the app public.

Command line (no phone), for testing:

```powershell
python -m agents.automotive_sales.agent SCREENSHOT.png 121 IMG_0001.jpg IMG_0002.jpg ...
```

## How it works

| Step | Code | Model |
|---|---|---|
| Photos: upright, resize to 2048 px, strip EXIF/GPS (colour profile kept), flag duplicates | `photos.py` | none |
| Read the screenshot: fields + transcript; values confirmed only if found in the transcript | `extract.py` | `qwen2.5vl:7b` |
| Label photo views for a suggested order | `agent.py` | `qwen2.5vl:7b` |
| Unload the vision model | `agent.py` | |
| Tagline + 2 to 3 sentence description from confirmed facts; claim validator; one retry | `listing.py` | `qwen3:8b` |
| Render the owner's template (fixed lines, spec line, payment, emoji phone) | `listing.py` | none |
| Draft store, Save Draft, Approve export, approval log | `drafts.py` | none |
| Weekly payment from the screenshot price when the owner leaves it empty (Scotiabank's formula + the owner's rules) | `payments.py` | none |
| Mobile web app | `app/` | |

## Inputs and outputs

- **Inputs:** photos (JPEG/PNG; iPhone Safari converts HEIC to JPEG on upload), one screenshot, weekly payment.
- **Draft:** `data/drafts/<id>/` with `draft.json` ([schema.json](schema.json)), `source/` (screenshot),
  `originals/` (untouched uploads), `photos/` (processed copies).
- **Approved package:** `outputs/listings/<id>/title.txt`, `description.txt`, `01.jpg`, `02.jpg`, ...
- **Muse package (Milestone 04):** `package.json` in the same folder once every checklist item passes
  ([handoff.py](handoff.py), [spec](../../docs/agents/muse-handoff.md)). Posting log: `data/postings.json`.

## Approval points

1. **Review screen:** the owner checks warnings, edits title and description, fixes any `?` (uncertain) detail
   and taps *Update description*, reorders or removes photos.
2. **Approve:** exports the package and logs `approved` (or `edited` if the text changed) for every model run
   of the draft.
3. **Muse package:** the owner fills VIN and fuel type if they are missing (condition is always *Excellent* unless changed), then taps *Copy package
   for Muse* and *Share photos for Muse*. The app never posts.
4. **Posting result:** the owner records *Sent to Muse*, then the live link Muse returns, or a block or duplicate
   flag. A new package is held while another is with Muse or after any Facebook block.

## Guardrails

- Only **confirmed** facts reach the description. A value the model reports but that is not in its own
  transcript of the screenshot is marked uncertain and held back.
- A "view report" history link is never treated as history; "one owner" or "no accidents" need visible text.
- The validator rejects: new / condition / warranty / certified claims, price and payment talk, invented
  numbers, colours or drivetrains not confirmed, low-km claims without a source, em dashes.
- The template's fixed lines are printed exactly (owner decision 2026-11-17) and checked line by line.
- The server binds to 127.0.0.1 only, checks the Host header, requires a custom header on every change,
  sends a strict Content-Security-Policy, and runs one job at a time.

## Prompts

Versioned in [prompts/](prompts/). Change a prompt by adding a new file with a new version and updating
`PROMPT_VERSION` in the module, so the run log shows which prompt produced each draft.

## Price modes and the payment calculator

Each ad shows the **full price** or the **weekly, bi-weekly or monthly payment**. The review screen has a tab
for each; switching recalculates from the confirmed listing price and rewrites the price line, the video and
the Marketplace price. The **Pricing** screen sets the default tab and the rules below; they are saved in
`DATA_DIR/pricing.json` (the defaults are `RULES`). A car under the cash-price limit starts on Full price.

`payments.py` copies the formula from Scotiabank's auto loan calculator script and applies the pricing rules.
The defaults are made-up examples: listing price + $1,500, 12% tax, $0 down, 7% interest, 84/72/60/48 months for model years 2023+/2020-22/2017-19/older, every payment rounded down to the whole dollar. A car
listed under $12,000 starts on the Full price tab, with a warning. Leave the price empty on the upload screen to
use it; the review screen shows the working and lets the owner type a payment or recalculate. The
**Calculator** screen in the app has the full Scotiabank inputs (trade-in, loan owing, down payment) and the
monthly, bi-weekly and weekly results.

## Photo polish

With `PHOTO_POLISH=true` in `.env`, each upload's photos also get a professional edit from darktable
(`polish.py`): lighter shadows, softer highlights, local contrast, natural colour and a light sharpen.
Nothing is painted in or removed, and dark areas keep the original photo's colour, so black paint stays
black. The processed copies stay in `photos/`, and the edits go to `polished/`.

On the review screen, each photo has an **Edited ✓ / Original** switch, and pressing and holding a photo
shows the other version. Whichever version is switched on goes into the approved ad, the Muse package and
the video.

Editing takes 2–5 s per photo on the PC. If darktable is missing or fails, the ad keeps the unedited photos
and shows a warning. `DARKTABLE_CLI` points at `darktable-cli.exe` if it isn't in the standard per-user
install folder.

## Video on upload, fuel type, and straight to Muse (owner, 2026-11-20)

- **Video on upload:** with `VIDEO_ON_UPLOAD=true`, the video starts as soon as the photos and text are
  processed, so it's usually ready before you approve. It is re-made only if the ad changed in between:
  wording, photo order, edited/original photos, payment or facts (`video_key` in `app/server.py`).
- **Fuel type:** taken from the model line or the screenshot first. Known fully electric makes, models and
  Tesla VIN codes come next (`handoff.infer_fuel`). Only after that does the local text model guess
  (`agent.guess_fuel`, prompt `prompts/fuel_type_v1.txt`, benchmark `python -m benchmarks.fuel_type`:
  qwen3:8b scored 8/8 on 2026-11-20). A guess is pre-filled and labelled "AI guess, check it".
- **Straight to Muse:** approving an ad, or a video finishing, triggers the Muse inbox check at once instead of
  waiting for the 1-minute check. The one-car-at-a-time hold still applies.
