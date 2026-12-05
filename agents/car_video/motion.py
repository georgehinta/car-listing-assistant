"""Moving background for a car video, so the ad looks filmed instead of slid photos (owner, 2026-11-25).

Each photo gets a depth map (Depth Anything V2 Small, Apache-2.0, ONNX on the CPU), and Blender moves
a camera slowly over it in 3D. The shots dissolve into each other in one continuous flow. Wording,
price, contact and sound still come from the normal template: it is rendered with a transparent
background (photo windows hidden) and laid over the moving shots. Every pixel is the real car;
nothing is invented. Any failure here falls back to the still-photo video.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

WIDTH, HEIGHT, PHOTO_HEIGHT, FPS = 1080, 1920, 1560, 30   # the band below 1560 px stays the template's
DISSOLVE = 0.4
# (slot, start, seconds, move), following the template's scenes: opening, features, extra shots,
# history, payment, contact. Fewer, longer shots than the still template, so it flows.
SHOTS = [
    ("slot-1", 0.0, 3.6, "push"),
    ("slot-2", 3.6, 1.7, "orbit_r"),
    ("slot-3", 5.3, 1.7, "orbit_r"),
    ("slot-10", 7.0, 1.7, "push"),
    ("slot-11", 8.7, 1.7, "orbit_l"),
    ("slot-4", 10.4, 1.7, "rise"),
    ("slot-5", 12.1, 1.7, "orbit_l"),
    ("slot-6", 13.8, 2.4, "push"),
    ("slot-7", 16.2, 2.4, "orbit_r"),
    ("slot-9", 18.6, 5.4, "pull"),
]
SCRIPT = Path(__file__).with_name("motion_blender.py")
OVERLAY_CSS = ('<style id="motion-overlay">html, body, #root { background: transparent !important; } '
               '[id$="-win"] { visibility: hidden !important; }</style>')
DEPTH_SIDE = 518   # model input, long side; a multiple of its 14-pixel patch
CENTRE_Y = 960     # a wide photo sits across the middle of the screen, whole car in view
FILL = "gblur=sigma=40,eq=brightness=-0.12"   # the space above and below: the same shot, blurred and darker


def find_blender(configured: str = "", environ: dict | None = None) -> Path | None:
    if configured:
        return Path(configured) if Path(configured).is_file() else None
    environ = os.environ if environ is None else environ
    root = Path(environ.get("ProgramFiles", r"C:\Program Files")) / "Blender Foundation"
    found = sorted(root.glob("Blender */blender.exe"), key=lambda p: [int(x) if x.isdigit() else 0
                                                                     for x in p.parent.name.split()[-1].split(".")])
    return found[-1] if found else None


def find_depth_model(configured: str = "", environ: dict | None = None) -> Path | None:
    environ = os.environ if environ is None else environ
    path = Path(configured) if configured else (
        Path(environ.get("LOCALAPPDATA", "")) / "ai-hq-models" / "depth-anything-v2-small" / "model.onnx")
    return path if path.is_file() else None


def overlay_project(project: Path) -> None:
    """Hide the photo windows and the page background, so only wording, panels and the band render."""
    index = project / "index.html"
    text = index.read_text(encoding="utf-8")
    if "</head>" not in text:
        raise ValueError("The template's index.html has no </head>.")
    index.write_text(text.replace("</head>", OVERLAY_CSS + "\n  </head>", 1), encoding="utf-8")


def restore_project(project: Path) -> None:
    """Undo overlay_project, for the still-photo fallback."""
    index = project / "index.html"
    text = index.read_text(encoding="utf-8")
    index.write_text(text.replace(OVERLAY_CSS + "\n  ", "", 1), encoding="utf-8")


def depth_maps(photos: list[Path], out_dir: Path, model: Path) -> list[Path]:
    """One .npy depth map per photo (near = 1, top row first)."""
    import numpy as np            # in the app's Python already (the local voice needs them)
    import onnxruntime as ort
    from PIL import Image

    out_dir.mkdir(parents=True, exist_ok=True)
    session = ort.InferenceSession(str(model), providers=["CPUExecutionProvider"])
    name = session.get_inputs()[0].name
    mean = np.array([0.485, 0.456, 0.406], np.float32)
    std = np.array([0.229, 0.224, 0.225], np.float32)
    maps = []
    for photo in photos:
        image = Image.open(photo).convert("RGB")
        scale = DEPTH_SIDE / max(image.size)
        size = tuple(max(14, round(side * scale / 14) * 14) for side in image.size)
        x = (np.asarray(image.resize(size, Image.BICUBIC), np.float32) / 255 - mean) / std
        depth = session.run(None, {name: x.transpose(2, 0, 1)[None]})[0].squeeze()
        depth = (depth - depth.min()) / (depth.max() - depth.min() + 1e-6)
        out = out_dir / f"{photo.stem}.npy"
        np.save(out, depth.astype(np.float32))
        maps.append(out)
    return maps


def photo_sizes(photos: list[Path]) -> list[tuple[int, int]]:
    from PIL import Image
    sizes = []
    for photo in photos:
        with Image.open(photo) as image:
            sizes.append(image.size)
    return sizes


def band_height(size: tuple[int, int]) -> int:
    """The shot's height at full width: the photo's own shape, so nothing is cropped off the sides."""
    width, height = size
    return min(PHOTO_HEIGHT, max(2, round(WIDTH * height / width / 2) * 2))


def shot_job(project: Path, depths: dict[str, Path], sizes: dict[str, tuple[int, int]], out_dir: Path) -> dict:
    """Blender's job: every shot but the last runs DISSOLVE longer, to overlap the next one."""
    shots = []
    for i, (slot, _, seconds, move) in enumerate(SHOTS):
        extra = DISSOLVE if i < len(SHOTS) - 1 else 0.0
        shots.append({"photo": str(project / "assets" / "photos" / f"{slot}.jpg"), "depth": str(depths[slot]),
                      "out": str(out_dir / f"shot_{i + 1:02d}.mp4"), "move": move,
                      "seconds": round(seconds + extra, 2), "width": WIDTH, "height": band_height(sizes[slot])})
    return {"fps": FPS, "shots": shots}


def composite_filter(heights: list[int]) -> str:
    """FFmpeg filter: each shot across the middle over a blurred copy of itself, the shots dissolving at
    each scene start, padded to full height, the overlay on top. Inputs 0..n-1 are the shots (with these
    heights), input n is the transparent overlay."""
    count = len(heights)
    parts = []
    for i, height in enumerate(heights):
        y = min(max(0, CENTRE_Y - height // 2), PHOTO_HEIGHT - height)
        parts.append(f"[{i}:v]split[a{i}][b{i}]")
        parts.append(f"[a{i}]scale={WIDTH}:{PHOTO_HEIGHT}:force_original_aspect_ratio=increase,"
                     f"crop={WIDTH}:{PHOTO_HEIGHT},{FILL}[f{i}]")
        parts.append(f"[f{i}][b{i}]overlay=0:{y},setsar=1[s{i}]")
    last = "s0"
    for i in range(1, count):
        offset = SHOTS[i][1]
        parts.append(f"[{last}][s{i}]xfade=transition=fade:duration={DISSOLVE}:offset={offset:g}[x{i}]")
        last = f"x{i}"
    parts.append(f"[{last}]fps={FPS},pad={WIDTH}:{HEIGHT}:0:0:black,format=yuv420p[bg]")
    parts.append(f"[bg][{count}:v]overlay=format=auto,format=yuv420p[v]")
    return ";".join(parts)


def write_job(job: dict, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(job), encoding="utf-8")
    return path
