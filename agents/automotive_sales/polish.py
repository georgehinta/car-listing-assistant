"""Photo polish: a professional edit of every ad photo, made locally with darktable (GPL-3.0, run as a program).

Owner decision (2026-11-20): every upload gets the "darktable strong" look automatically; the review screen
shows before/after with an on/off switch per photo; originals are kept; the chosen version goes into the
ad, the Muse package and the video.

The look is a darktable style built from darktable's own built-in presets:
    tone equalizer "compress shadows/highlights | EIGF | medium", local contrast "clarity",
    color balance rgb "basic colorfulness | standard", sharpen.
It changes light, contrast, colour and sharpness only. Nothing is painted in or removed.

After darktable, dark areas (black paint, tyres, shadows) take back the original photo's colour balance and
keep only the new brightness, so a black car never picks up a blue cast from the edit.

The polished copy is DRAFT/polished/<processed name>. The processed copy in DRAFT/photos/ stays untouched.
"""

from __future__ import annotations

import os
import sqlite3
from contextlib import closing
import subprocess
import threading
from pathlib import Path

from PIL import Image, ImageFilter

STYLE = "car-polish"
STYLE_ITEMS = [
    ("toneequal", "_builtin_compress shadows/highlights | EIGF | medium"),
    ("bilat", "_builtin_clarity"),
    ("colorbalancergb", "_builtin_basic colorfulness | standard"),
    ("sharpen", "_builtin_sharpen"),
]
TIMEOUT = 180
DARK_FULL = 0.20          # at or below this brightness the original's colour is kept fully
DARK_NONE = 0.40          # above this the edit's colour is kept fully
JPEG_QUALITY = 90
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_lock = threading.Lock()  # darktable locks its config folder: one run at a time


class PolishError(RuntimeError):
    """darktable is missing or failed. The message is safe to show the owner."""


def find_darktable(configured: str = "", environ: dict | None = None) -> Path | None:
    environ = os.environ if environ is None else environ
    candidates = [configured]
    if environ.get("LOCALAPPDATA"):
        candidates.append(str(Path(environ["LOCALAPPDATA"]) / "Programs" / "darktable" / "bin" / "darktable-cli.exe"))
    candidates.append(r"C:\Program Files\darktable\bin\darktable-cli.exe")
    return next((Path(c) for c in candidates if c and Path(c).is_file()), None)


def keep_dark_colour(original: Image.Image, edited: Image.Image) -> Image.Image:
    """Dark pixels get the original's colour (Cb, Cr) with the edit's brightness (Y)."""
    edited = edited.convert("YCbCr")
    original = original.convert("YCbCr").resize(edited.size)
    y, _, _ = edited.split()
    _, cb, cr = original.split()
    kept = Image.merge("YCbCr", (y, cb, cr))
    full, none = DARK_FULL * 255, DARK_NONE * 255
    mask = y.point(lambda v: 255 if v <= full else 0 if v >= none else int(255 * (none - v) / (none - full)))
    return Image.composite(kept, edited, mask.filter(ImageFilter.GaussianBlur(2))).convert("RGB")


class Polisher:
    """Runs darktable-cli with the car style. `runner` is subprocess.run, replaceable in tests."""

    def __init__(self, darktable: Path, config_dir: Path, runner=subprocess.run):
        self.darktable = Path(darktable)
        self.config_dir = Path(config_dir)
        self.runner = runner

    def _run(self, source: Path, target: Path, style: str | None) -> None:
        command = [str(self.darktable), source.as_posix(), target.as_posix()]
        if style:
            command += ["--style", style]
        command += ["--core", "--configdir", self.config_dir.as_posix()]
        try:
            result = self.runner(command, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                 timeout=TIMEOUT, creationflags=NO_WINDOW)
        except subprocess.TimeoutExpired:
            raise PolishError("darktable took too long.") from None
        except OSError as exc:
            raise PolishError(f"darktable could not start: {exc}") from None
        if result.returncode != 0 or not target.is_file():
            lines = [l for l in ((result.stderr or "") + "\n" + (result.stdout or "")).splitlines() if l.strip()]
            raise PolishError(f"darktable failed: {(lines[-1] if lines else result.returncode)}"[:300])

    def ensure_style(self, sample: Path) -> None:
        """Create the car style in darktable's own database, from its built-in presets (once)."""
        database = self.config_dir / "data.db"
        if not database.is_file():   # darktable creates its database, with the presets, on first run
            self.config_dir.mkdir(parents=True, exist_ok=True)
            warm_up = self.config_dir / "first-run.jpg"
            self._run(sample, warm_up, None)
            warm_up.unlink(missing_ok=True)
        with closing(sqlite3.connect(database)) as db, db:   # closed after, so Windows can move the folder
            if db.execute("select 1 from styles where name = ?", (STYLE,)).fetchone():
                return
            style_id = db.execute("insert into styles (name, description, iop_list) values (?, ?, NULL)",
                                  (STYLE, "Car ad polish (agents/automotive_sales/polish.py)")).lastrowid
            for num, (operation, preset) in enumerate(STYLE_ITEMS):
                row = db.execute("select op_version, op_params, blendop_params, blendop_version from presets "
                                 "where operation = ? and name = ? order by op_version desc limit 1",
                                 (operation, preset)).fetchone()
                if not row:
                    raise PolishError(f"darktable has no built-in preset {preset!r}.")
                db.execute("insert into style_items (styleid, num, module, operation, op_params, enabled, blendop_params, "
                           "blendop_version, multi_priority, multi_name, multi_name_hand_edited) "
                           "values (?, ?, ?, ?, ?, 1, ?, ?, 0, '', 0)",
                           (style_id, num, row[0], operation, row[1], row[2], row[3]))

    def polish(self, source: Path, target: Path) -> None:
        """Write the polished copy of `source` to `target` (JPEG)."""
        target.parent.mkdir(parents=True, exist_ok=True)
        raw = target.with_name(target.stem + ".darktable.jpg")
        with _lock:
            self.ensure_style(source)
            raw.unlink(missing_ok=True)
            self._run(source, raw, STYLE)
        try:
            with Image.open(source) as original, Image.open(raw) as edited:
                keep_dark_colour(original, edited).save(target, "JPEG", quality=JPEG_QUALITY, optimize=True,
                                                        progressive=True)
        finally:
            raw.unlink(missing_ok=True)


def polish_all(polisher: Polisher | None, photos_dir: Path, polished_dir: Path, names: list[str]) -> tuple[set[str], list[str]]:
    """Polish every photo. Returns (names polished, warnings). A failure leaves that photo unedited."""
    if polisher is None:
        return set(), ["Photo editing is off: darktable was not found (set DARKTABLE_CLI in .env)."]
    done, warnings = set(), []
    for name in names:
        try:
            polisher.polish(photos_dir / name, polished_dir / name)
            done.add(name)
        except (PolishError, OSError, ValueError, sqlite3.Error) as exc:
            warnings.append(f"Photo {name} was not edited: {exc}")
            if isinstance(exc, PolishError) and "could not start" in str(exc):
                warnings.append("Photo editing stopped for this ad.")
                break
    return done, warnings


def chosen_file(draft_folder: Path, photo: dict) -> Path:
    """The version of a photo that goes into the ad: the polished copy when it exists and is switched on."""
    name = photo["processed_name"]
    polished = Path(draft_folder) / "polished" / name
    if photo.get("polished") and photo.get("use_polish", True) and polished.is_file():
        return polished
    return Path(draft_folder) / "photos" / name
