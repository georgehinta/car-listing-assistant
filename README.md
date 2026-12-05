# Car Listing Assistant

A phone app that turns car photos and a screenshot of the dealer's listing into a Facebook Marketplace ad, written by AI models that run on my own PC.

![The app with fake data: new ad, review screen, and the facts read from the screenshot](docs/img/app-screens.png)

_All screenshots use made-up data: drawn test photos and a fake listing for a fictional dealer._

## Why I built it

At my car sales job, a big part of the day went to posting ads. For every car I had to pick and fix photos, copy the details off our website, work out a weekly payment and type the same ad layout again. I built this so I could do it from my phone between customers. I use it at work every day, and my manager uses it for their own listings too.

## What it does

1. I pick the car's photos, take a screenshot of its page on the dealer website and type the weekly payment (or leave it empty and the app works it out from the price).
2. A vision model reads the screenshot. The photos are turned upright and their location data is removed.
3. A text model writes a short tagline and a two or three sentence description.
4. The app puts everything into my ad template and shows it for review. I fix anything flagged, reorder photos and approve.
5. The approved ad is the text plus numbered photos, ready to paste. The app never posts anything itself. If it's set up, the ad can go on to Muse, a separate AI agent that posts it from my own browser.

It also has a payment calculator, a pricing screen for the financing rules, a stats page and an optional short video for each car.

## How the AI output is checked

The models are only allowed to use facts that are actually on the listing.

- The vision model returns the fields (year, make, model, kilometres and so on) and also a word for word transcript of the screenshot. A value only counts as **confirmed** if it shows up in that transcript. Anything else is marked "check this" and left out of the ad until I confirm it.
- The description is written from confirmed facts only. A validator then rejects it if it adds something the source doesn't say: condition or warranty claims, price talk, a colour or drivetrain that wasn't confirmed, a number that isn't in the listing, or an em dash. The model gets one retry with the problems listed. If it still fails, I see the warnings.
- The template's fixed lines are compared line by line, so the model can't change the parts of the ad that have to stay the same.

![Checks the app runs before an ad can be handed off](docs/img/muse-checks.png)

## Run it

You need Python and [Ollama](https://ollama.com). I run it on Windows with Python 3.13.

```powershell
git clone https://github.com/georgehinta/car-listing-assistant.git
cd car-listing-assistant
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt                  # Pillow is the only package
Copy-Item .env.example .env                      # then put your contact details in it
ollama pull qwen2.5vl:7b                         # reads the screenshot
ollama pull qwen3:8b                             # writes the text
python -m agents.automotive_sales.app.server     # http://127.0.0.1:8765
```

To try it with fake data, make a set of test photos and use one of the fake listing screenshots:

```powershell
python -m tests.synthetic_fixtures --photos demo-photos
# in the app: pick the photos in demo-photos\ and tests\fixtures\screenshots\kia_sportage_2026.png
```

Or from the command line, without the phone:

```powershell
python -m agents.automotive_sales.agent tests\fixtures\screenshots\kia_sportage_2026.png 121 demo-photos\IMG_0001.jpg demo-photos\IMG_0002.jpg
```

Tests (no Ollama needed):

```powershell
python -m unittest discover -s tests
```

On my phone I reach the app over [Tailscale Serve](https://tailscale.com/kb/1312/serve), which keeps it private to my own devices. The server only listens on 127.0.0.1.

Some parts stay off until you set them up, like the video maker and the photo touch-up. Their settings are in `.env.example`, and [agents/automotive_sales/README.md](agents/automotive_sales/README.md) has the details.

## How the code is laid out

| Folder | What's in it |
|---|---|
| `agents/automotive_sales/` | The listing pipeline, the web server and the phone UI (`app/static/`) |
| `agents/car_video/` | The optional video maker |
| `services/` | Settings, the Ollama client, the run log and phone alerts |
| `tests/` | Unit tests and the fake screenshots they use |
| `benchmarks/` | The model comparisons I ran before picking models |
| `docs/agents/` | The specs I wrote while building it |

Prompts are versioned files in `agents/automotive_sales/prompts/`, and every model run is logged with its prompt version, so I can tell which prompt wrote which ad.

## What broke along the way

- On some real screenshots the model copied the "Total Vehicle Sale Price" line into its transcript but left the price empty. The app now reads the price from that line itself.
- For nine days the card that sends an approved ad on to Muse didn't show up. Two of the page scripts declared the same name, so the browser skipped the second script without an error. There's now a test that catches this.
- I tried an AI background remover for the photos and dropped it. The results looked worse than the originals.

## What I'd do next

Test the screenshot reading on more real listings. The model comparison only had two real screenshots to go on.

## About this copy

This app lives in a private project where I'm building other agents. This is the one I use every day. This repo is a copy of the code I run, without the private history. The only changes are the ones needed to take out personal details and run it on its own: the contact info and dealer number are now settings, and two small shared helpers were copied in. The folder names (`agents/`, `services/`) come from that project, and I kept them so this code stays the same as what I run.

## How AI was used

I built this with Claude Code. I described what I needed, then tested each version on real ads at work. The app itself runs on local models through Ollama: `qwen2.5vl:7b` reads the screenshot and `qwen3:8b` writes the text. The AI part runs on my own PC.

---

Python (standard library and Pillow) · vanilla JavaScript · Ollama · built with Claude Code
