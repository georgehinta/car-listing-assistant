"""Vehicle photo processing with Pillow.

Allowed: rotate upright from EXIF, resize, JPEG-compress, drop metadata (keeps the colour profile).
Not allowed here: anything that changes what the vehicle looks like. Originals are never touched.
The owner's professional edit (light, contrast, colour, sharpness only) is a separate, switchable
copy made by polish.py (owner decision, 2026-11-20); these processed copies stay as they are.
Duplicates are flagged, never deleted. Ordering is a suggestion the owner can change.
"""

from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable

from PIL import Image, ImageOps, ImageStat, UnidentifiedImageError

MAX_EDGE = 2048
JPEG_QUALITY = 85
HASH_SIZE = 16                # dHash grid: 16x16 = 256 bits (8x8 confused front and rear views)
NEAR_DUPLICATE_BITS = 12      # Hamming distance (out of 256) at or below which photos look the same
NEAR_DUPLICATE_COLOUR = 12.0  # and mean RGB difference at or below this (0-255 scale)

# Marketplace-friendly order. Labels come from the vision classifier; unknown labels go last.
VIEW_ORDER = [
    "front_three_quarter", "front", "side", "rear_three_quarter", "rear",
    "interior", "dashboard", "seats", "cargo", "engine", "wheel", "detail", "other",
]


class UnsupportedPhotoError(ValueError):
    pass


@dataclass
class Photo:
    original_name: str
    processed_name: str
    width: int
    height: int
    size_bytes: int
    sha256: str            # of the original file: exact duplicates
    dhash: str             # of the processed image: near duplicates
    mean_rgb: list[float]
    rotated: bool
    duplicate_of: str | None = None
    duplicate_kind: str | None = None   # "exact" or "near"
    view: str | None = None
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def dhash(image: Image.Image, size: int = HASH_SIZE) -> int:
    """Difference hash: compares neighbouring pixels of a tiny greyscale copy."""
    small = image.convert("L").resize((size + 1, size), Image.Resampling.LANCZOS)
    pixels = list(small.getdata())
    bits = 0
    for row in range(size):
        for col in range(size):
            left, right = pixels[row * (size + 1) + col], pixels[row * (size + 1) + col + 1]
            bits = (bits << 1) | (left > right)
    return bits


def hamming(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


def process_photo(source: Path, out_dir: Path, index: int) -> Photo:
    """Write an upright, resized, metadata-free JPEG copy of `source` to `out_dir`."""
    raw = source.read_bytes()
    try:
        with Image.open(source) as opened:
            orientation = opened.getexif().get(0x0112, 1)
            icc = opened.info.get("icc_profile")
            image = ImageOps.exif_transpose(opened)
            image = image.convert("RGB")
    except UnidentifiedImageError:
        raise UnsupportedPhotoError(
            f"{source.name}: not a readable image. HEIC is not supported yet; set the iPhone camera to "
            "'Most Compatible' or share the photo as JPEG."
        ) from None

    image.thumbnail((MAX_EDGE, MAX_EDGE), Image.Resampling.LANCZOS)
    out_dir.mkdir(parents=True, exist_ok=True)
    name = f"photo_{index:02d}.jpg"
    target = out_dir / name
    save_args = {"quality": JPEG_QUALITY, "optimize": True, "progressive": True}
    if icc:
        save_args["icc_profile"] = icc  # keep colours as shot; all other metadata (GPS, EXIF) is dropped
    image.save(target, "JPEG", **save_args)

    return Photo(
        original_name=source.name,
        processed_name=name,
        width=image.width,
        height=image.height,
        size_bytes=target.stat().st_size,
        sha256=hashlib.sha256(raw).hexdigest(),
        dhash=f"{dhash(image):0{HASH_SIZE * HASH_SIZE // 4}x}",
        mean_rgb=[round(v, 1) for v in ImageStat.Stat(image).mean],
        rotated=orientation not in (1, None),
    )


def flag_duplicates(photos: list[Photo]) -> None:
    """Mark later photos that repeat an earlier one. Nothing is removed."""
    for i, photo in enumerate(photos):
        for earlier in photos[:i]:
            if earlier.duplicate_of:
                continue
            if photo.sha256 == earlier.sha256:
                kind = "exact"
            else:
                bits = hamming(int(photo.dhash, 16), int(earlier.dhash, 16))
                colour = max(abs(a - b) for a, b in zip(photo.mean_rgb, earlier.mean_rgb))
                kind = "near" if bits <= NEAR_DUPLICATE_BITS and colour <= NEAR_DUPLICATE_COLOUR else None
            if kind:
                photo.duplicate_of, photo.duplicate_kind = earlier.processed_name, kind
                photo.warnings.append(
                    f"{'Same file as' if kind == 'exact' else 'Looks almost the same as'} {earlier.original_name}"
                )
                break


def suggest_order(photos: list[Photo]) -> tuple[list[Photo], str]:
    """Keep the order the owner selected the photos in.

    The view labels (front, side, interior...) are shown in the review screen but never reorder the ad,
    and duplicates are flagged in place. The owner can still reorder by hand.
    """
    return list(photos), "Photos are in the order you selected them."


def process_all(sources: Iterable[Path], out_dir: Path) -> tuple[list[Photo], list[str]]:
    """Process every source photo. Unreadable files become warnings, not failures."""
    photos, warnings = [], []
    for index, source in enumerate(sources, start=1):
        try:
            photos.append(process_photo(source, out_dir, index))
        except UnsupportedPhotoError as exc:
            warnings.append(str(exc))
    flag_duplicates(photos)
    return photos, warnings
