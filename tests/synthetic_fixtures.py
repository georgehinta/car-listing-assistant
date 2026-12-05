"""Synthetic test data: dealer inventory-card screenshots and vehicle photos. No real vehicles or customers.

    python -m tests.synthetic_fixtures                # (re)write the screenshots and expected facts
    python -m tests.synthetic_fixtures --photos DIR   # write a set of synthetic vehicle photos to DIR

Screenshots are committed (tests/fixtures/screenshots/) so benchmark scores stay comparable.
Their layout is a generic dealer inventory card, with a fictional dealer, fake VINs and
a 555 phone number. Vehicle photos are generated on demand (large files).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

FIXTURES = Path(__file__).resolve().parent / "fixtures"
SCREENSHOT_DIR = FIXTURES / "screenshots"
DEALER = "Sample Motors, Exampleton, BC"  # fictional
FAKE_PHONE = "+1 555-010-0199"           # fictional (555-01xx range)

# Values exactly as printed on the card. None = not shown. "scale" < 1 mimics small cropped screenshots.
VEHICLES = {
    "kia_sportage_2026": {
        "title": "2026 Kia Sportage LX", "subline": "LX AWD",
        "year": 2026, "make": "Kia", "model": "Sportage", "trim": "LX",
        "kilometres": 11162, "price": 29995, "engine": "2.5L 4Cyl", "drivetrain": "AWD",
        "transmission": None, "colour": "Gray", "body": "SUV", "stock": "SMPL10021A",
        "vin": "SYNTH0000000000001", "fuel": "City: 9.1L/100 km \u2022 Hwy: 7.4L/100 km",
        "history": None, "features": [], "badges": ["Low Kilometres"], "scale": 1.0,
    },
    "honda_civic_2023": {
        "title": "2023 Honda Civic Sport", "subline": "Sport FWD",
        "year": 2023, "make": "Honda", "model": "Civic", "trim": "Sport",
        "kilometres": 45870, "price": None, "engine": "2.0L 4Cyl", "drivetrain": "FWD",
        "transmission": None, "colour": "Blue", "body": "Sedan", "stock": "SMPL20456B",
        "vin": "SYNTH0000000000002", "fuel": "City: 7.9L/100 km \u2022 Hwy: 6.2L/100 km",
        "history": None, "features": [], "badges": [], "scale": 0.31,
    },
    "ford_f150_2021": {
        "title": "2021 Ford F-150 XLT", "subline": "XLT 4x4 SuperCrew",
        "year": 2021, "make": "Ford", "model": "F-150", "trim": "XLT",
        "kilometres": 78305, "price": 38900, "engine": "3.5L 6Cyl", "drivetrain": "4x4",
        "transmission": None, "colour": "White", "body": "Truck", "stock": "SMPL30877C",
        "vin": "SYNTH0000000000003", "fuel": "City: 13.8L/100 km \u2022 Hwy: 10.2L/100 km",
        "history": None, "features": [], "badges": [], "scale": 1.0,
    },
    "toyota_corolla_2019": {
        "title": "2019 Toyota Corolla", "subline": None,
        "year": 2019, "make": "Toyota", "model": "Corolla", "trim": None,
        "kilometres": 92140, "price": 15995, "engine": "1.8L 4Cyl", "drivetrain": None,
        "transmission": None, "colour": "White", "body": "Sedan", "stock": "SMPL41290D",
        "vin": "SYNTH0000000000004", "fuel": None,
        "history": None, "features": [], "badges": ["Low Kilometres"], "scale": 0.31,
    },
}

EXTRACTED_FIELDS = ["year", "make", "model", "trim", "kilometres", "price", "engine", "drivetrain",
                    "transmission", "colour", "body", "history", "features", "badges"]

SWATCHES = {"Gray": (150, 150, 150), "Blue": (40, 70, 150), "White": (250, 250, 250), "Black": (10, 10, 10)}


def _font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    names = ["arialbd.ttf", "DejaVuSans-Bold.ttf"] if bold else ["arial.ttf", "DejaVuSans.ttf"]
    for name in names:
        for folder in ("C:/Windows/Fonts/", ""):
            try:
                return ImageFont.truetype(folder + name, size)
            except OSError:
                continue
    return ImageFont.load_default(size)


def _chip(draw: ImageDraw.ImageDraw, x: float, y: float, text: str, font, swatch=None) -> int:
    """Draw a grey outlined chip; return its right edge."""
    pad = 22
    text_x = x + pad + (50 if swatch else 0)
    right = int(text_x + draw.textlength(text, font=font) + pad)
    draw.rectangle((x, y, right, y + 76), fill=(242, 242, 242), outline=(190, 190, 190), width=2)
    if swatch:
        draw.rounded_rectangle((x + pad, y + 22, x + pad + 34, y + 54), 6, fill=swatch, outline=(90, 90, 90))
    draw.text((text_x, y + 16), text, font=font, fill=(85, 85, 85))
    return right


def render_screenshot(facts: dict) -> Image.Image:
    """Draw a phone-width inventory card for a fictional dealer."""
    width = 1179
    image = Image.new("RGB", (width, 2700), (245, 245, 245))
    draw = ImageDraw.Draw(image)
    dark, grey, red = (25, 25, 25), (90, 90, 90), (200, 16, 60)
    left, right = 50, width - 50
    draw.rounded_rectangle((left, 20, right, 2660), 24, fill="white")

    # Dealer stock-photo area with disclaimer strip
    draw.rectangle((left, 20, right, 840), fill=(205, 208, 214))
    draw.rounded_rectangle((300, 380, 880, 640), 60, fill=(120, 124, 132))
    draw.text((left + 10, 810), "Images may be stock or of the actual vehicle. Options and colours may vary.",
              font=_font(22), fill=(240, 240, 240))

    y = 880
    title_font = _font(64, True)
    line = ""
    for word in facts["title"].split():  # wrap the title
        trial = f"{line} {word}".strip()
        if line and draw.textlength(trial, font=title_font) > right - left - 80:
            draw.text((left + 30, y), line, font=title_font, fill=dark)
            y += 84
            line = word
        else:
            line = trial
    draw.text((left + 30, y), line, font=title_font, fill=dark)
    y += 96
    if facts.get("subline"):
        draw.text((left + 30, y), facts["subline"], font=_font(48), fill=dark)
        y += 70
    draw.text((left + 30, y), f"VIN: {facts['vin']}", font=_font(48), fill=dark)
    y += 90
    if facts.get("fuel"):
        fuel_font = _font(34)
        draw.rounded_rectangle((left + 30, y, left + 110 + draw.textlength(facts["fuel"], font=fuel_font), y + 66),
                               10, fill=(238, 238, 238))
        draw.text((left + 90, y + 14), facts["fuel"], font=fuel_font, fill=grey)
        y += 110

    chip_font = _font(40)
    chips = [(facts["body"], None), (facts["engine"], None), (facts["colour"], SWATCHES.get(facts["colour"] or "")),
             (facts["drivetrain"], None), (f"# {facts['stock']}", None)]
    x = left + 30
    for text, swatch in chips:
        if not text:
            continue
        needed = draw.textlength(text, font=chip_font) + 44 + (50 if swatch else 0)
        if x + needed > right - 30:
            x, y = left + 30, y + 96
        x = _chip(draw, x, y, text, chip_font, swatch) + 16
    y += 110
    _chip(draw, left + 30, y, f"{facts['kilometres']:,} km", _font(42, True))
    y += 120

    # History link only (no history text); optional dealer badge
    draw.rectangle((left + 30, y, left + 300, y + 100), fill="white", outline=(60, 60, 60), width=3)
    draw.text((left + 50, y + 8), "CARFAX", font=_font(40, True), fill=dark)
    draw.text((left + 60, y + 58), "VIEW REPORT", font=_font(28, True), fill=dark)
    for badge in facts["badges"]:
        draw.rectangle((left + 330, y, left + 640, y + 100), fill=(110, 70, 170))
        draw.text((left + 350, y + 26), badge, font=_font(36, True), fill="white")
    y += 200

    draw.text((left + 30, y), DEALER, font=_font(38), fill=red)
    y += 52
    draw.text((left + 30, y), FAKE_PHONE, font=_font(38), fill=red)
    y += 100

    box_top = y
    if facts["price"] is None:
        draw.text((left + 60, y + 30), "Starting Price:", font=_font(40), fill=dark)
        draw.text((left + 60, y + 90), "Please Call for Price", font=_font(64, True), fill=red)
        y += 200
    else:
        y += 30
        for label, amount in [("Admin Fee", "+$499"), ("Documentation Fee", "+$399"),
                              ("Provincial Levy", "+$5")]:
            draw.text((left + 60, y), label, font=_font(38), fill=grey)
            draw.text((right - 200, y), amount, font=_font(38), fill=grey)
            y += 66
        draw.text((left + 60, y + 30), "Purchase Price", font=_font(42), fill=dark)
        draw.text((right - 330, y + 10), f"${facts['price']:,}", font=_font(72, True), fill=red)
        y += 150
    draw.rounded_rectangle((left + 30, box_top, right - 30, y), 20, outline=(220, 220, 230), width=3)
    y += 50
    draw.rounded_rectangle((left + 30, y, right - 30, y + 130), 20, fill=red)
    draw.text((width // 2 - 140, y + 40), "VIEW DETAILS", font=_font(46), fill="white")
    y += 180

    image = image.crop((0, 0, width, y))
    scale = facts.get("scale", 1.0)
    if scale != 1.0:
        image = image.resize((round(image.width * scale), round(image.height * scale)), Image.Resampling.LANCZOS)
    return image


def expected_extraction(facts: dict) -> dict:
    """The fields an extractor should return for this screenshot (None = not on the card)."""
    return {key: facts[key] for key in EXTRACTED_FIELDS}


def write_screenshots(out_dir: Path = SCREENSHOT_DIR) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for name, facts in VEHICLES.items():
        png = out_dir / f"{name}.png"
        render_screenshot(facts).save(png, optimize=True)
        (out_dir / f"{name}.expected.json").write_text(
            json.dumps(expected_extraction(facts), indent=2) + "\n", encoding="utf-8"
        )
        written.append(png)
    return written


# ---- vehicle photos -------------------------------------------------------

PHOTO_SIZE = (4032, 3024)  # iPhone 12 MP, landscape
EXIF_ORIENTATION = 0x0112


def _draw_car(draw: ImageDraw.ImageDraw, view: str, body: tuple, size: tuple) -> None:
    w, h = size
    ground = int(h * 0.72)
    draw.rectangle((0, 0, w, ground), fill=(150, 185, 220))           # sky
    draw.rectangle((0, ground, w, h), fill=(95, 95, 100))             # pavement
    wheel = (25, 25, 25)
    if view == "side":
        draw.rounded_rectangle((w * .15, h * .45, w * .85, h * .68), 60, fill=body)
        draw.polygon([(w * .30, h * .45), (w * .38, h * .30), (w * .62, h * .30), (w * .72, h * .45)], fill=body)
        for cx in (w * .28, w * .72):
            draw.ellipse((cx - h * .08, h * .60, cx + h * .08, h * .76), fill=wheel)
    elif view == "front":
        draw.rounded_rectangle((w * .25, h * .40, w * .75, h * .68), 50, fill=body)
        draw.rectangle((w * .32, h * .30, w * .68, h * .42), fill=body)
        draw.rectangle((w * .40, h * .52, w * .60, h * .60), fill=(40, 40, 40))  # grille
        for cx in (w * .30, w * .70):
            draw.ellipse((cx - h * .04, h * .44, cx + h * .04, h * .50), fill=(250, 250, 210))  # lights
    elif view == "rear":
        draw.rounded_rectangle((w * .25, h * .40, w * .75, h * .68), 50, fill=body)
        draw.rectangle((w * .32, h * .30, w * .68, h * .42), fill=body)
        for cx in (w * .30, w * .70):
            draw.rectangle((cx - h * .05, h * .44, cx + h * .05, h * .49), fill=(200, 30, 30))  # tail lights
    elif view == "interior":
        draw.rectangle((0, 0, w, h), fill=(45, 45, 50))
        draw.ellipse((w * .20, h * .35, w * .45, h * .80), outline=(20, 20, 20), width=60)  # steering wheel
        draw.rectangle((w * .55, h * .30, w * .85, h * .50), fill=(15, 25, 40))           # screen
    elif view == "dash":
        draw.rectangle((0, 0, w, h), fill=(20, 20, 25))
        draw.ellipse((w * .30, h * .20, w * .70, h * .80), outline=(230, 230, 230), width=20)
        draw.text((w * .40, h * .62), "11162 km", font=_font(160, True), fill=(240, 240, 240))


def write_photos(out_dir: Path, body: tuple = (128, 128, 134)) -> list[Path]:
    """Write 8 synthetic iPhone-sized JPEGs in a deliberately scrambled upload order.

    Includes: one photo stored sideways with EXIF orientation 6, one exact duplicate,
    and one near-duplicate (slightly brighter re-shot).
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    plan = [("IMG_0001.jpg", "interior"), ("IMG_0002.jpg", "side"), ("IMG_0003.jpg", "front"),
            ("IMG_0004.jpg", "rear"), ("IMG_0005.jpg", "dash")]
    paths = []
    for filename, view in plan:
        image = Image.new("RGB", PHOTO_SIZE)
        _draw_car(ImageDraw.Draw(image), view, body, PHOTO_SIZE)
        path = out_dir / filename
        if view == "front":
            # Stored rotated, with EXIF telling viewers to rotate it back (as iPhones do).
            exif = Image.Exif()
            exif[EXIF_ORIENTATION] = 6
            image.rotate(90, expand=True).save(path, quality=90, exif=exif)
        else:
            image.save(path, quality=90)
        paths.append(path)

    duplicate = out_dir / "IMG_0006.jpg"
    duplicate.write_bytes(paths[1].read_bytes())                          # exact duplicate of side
    near = Image.open(paths[1]).point(lambda v: min(255, v + 6))
    near.save(out_dir / "IMG_0007.jpg", quality=85)                       # near-duplicate of side
    other = Image.new("RGB", PHOTO_SIZE)
    _draw_car(ImageDraw.Draw(other), "side", (60, 90, 160), PHOTO_SIZE)   # different car colour, same view
    other.save(out_dir / "IMG_0008.jpg", quality=90)
    return paths + [duplicate, out_dir / "IMG_0007.jpg", out_dir / "IMG_0008.jpg"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--photos", type=Path, help="write synthetic vehicle photos to this directory")
    args = parser.parse_args()
    if args.photos:
        for path in write_photos(args.photos):
            print(path)
    else:
        for path in write_screenshots():
            print(path)
