"""Configuration loader. Standard library only.

Values come from the process environment first, then from a `.env` file at the
repository root, then from the defaults below. The `.env` file is read but never
written, and `os.environ` is never modified.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

ROOT = Path(__file__).resolve().parent.parent

DEFAULTS = {
    "OLLAMA_BASE_URL": "http://127.0.0.1:11434",
    "OLLAMA_DEFAULT_MODEL": "qwen3:8b",
    "OLLAMA_LARGE_MODEL": "qwen3:14b",
    "OLLAMA_KEEP_ALIVE": "5m",
    "OLLAMA_TIMEOUT_SECONDS": "300",
    "MAX_INPUT_TOKENS": "2000",
    "MAX_OUTPUT_TOKENS": "600",
    "DATA_DIR": "./data",
    "OUTPUT_DIR": "./outputs",
    "REQUIRE_HUMAN_APPROVAL": "true",
    "LISTING_CONTACT_NAME": "Your Name",
    "LISTING_CONTACT_PHONE": "604-555-0123",
    "LISTING_CONTACT_HOURS": "10AM to 6PM",
    "LISTING_LOCATION": "Exampleton, BC",
    "LISTING_DEALER_NUMBER": "00000",
    "MUSE_INBOX_DIR": "",
    "APP_HOST": "127.0.0.1",
    "APP_PORT": "8765",
    "VIDEO_ON_APPROVE": "true",
    "VIDEO_ON_UPLOAD": "false",
    "VIDEO_NODE": "",
    "VIDEO_FFMPEG": "",
    "PHOTO_POLISH": "false",
    "DARKTABLE_CLI": "",
    "VIDEO_HYPERFRAMES": "hyperframes@0.9.70",
    "VIDEO_MOTION": "true",
    "VIDEO_BLENDER": "",
    "VIDEO_DEPTH_MODEL": "",
    "VIDEO_VOICE_PYTHON": "",
    "VIDEO_VOICE_SAMPLE": "",
}


class ConfigError(ValueError):
    """Raised when a configuration value is present but invalid."""


def parse_env_file(text: str) -> dict[str, str]:
    """Parse `.env` text: KEY=VALUE lines, `#` comments, optional `export ` and quotes."""
    values: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        if key:
            values[key] = value
    return values


def _to_int(name: str, value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        raise ConfigError(f"{name} must be an integer, got {value!r}") from None
    if number <= 0:
        raise ConfigError(f"{name} must be positive, got {number}")
    return number


def _to_bool(name: str, value: str) -> bool:
    lowered = value.strip().lower()
    if lowered in {"1", "true", "yes", "on"}:
        return True
    if lowered in {"0", "false", "no", "off"}:
        return False
    raise ConfigError(f"{name} must be true or false, got {value!r}")


def _resolve_path(value: str, root: Path) -> Path:
    path = Path(value)
    return path if path.is_absolute() else (root / path).resolve()


@dataclass(frozen=True)
class Config:
    ollama_base_url: str
    default_model: str
    large_model: str
    keep_alive: str
    timeout_seconds: int
    max_input_tokens: int
    max_output_tokens: int
    data_dir: Path
    output_dir: Path
    require_human_approval: bool
    contact_name: str = ""
    contact_phone: str = ""
    contact_hours: str = "10AM to 6PM"
    listing_location: str = "Exampleton, BC"
    dealer_number: str = "00000"
    muse_inbox_dir: str = ""
    app_host: str = "127.0.0.1"
    app_port: int = 8765
    video_on_approve: bool = True
    video_on_upload: bool = False
    video_node: str = ""
    video_ffmpeg: str = ""
    photo_polish: bool = False
    darktable_cli: str = ""
    video_hyperframes: str = "hyperframes@0.9.70"
    video_motion: bool = True
    video_blender: str = ""
    video_depth_model: str = ""
    video_voice_python: str = ""
    video_voice_sample: str = ""

    @property
    def runs_dir(self) -> Path:
        return self.data_dir / "runs"


def load_config(
    env_file: Path | None = None,
    environ: Mapping[str, str] | None = None,
    root: Path = ROOT,
) -> Config:
    """Build a Config. Precedence: environment > .env file > DEFAULTS. Empty values count as unset."""
    env_file = root / ".env" if env_file is None else env_file
    environ = os.environ if environ is None else environ
    file_values = parse_env_file(env_file.read_text(encoding="utf-8")) if env_file.is_file() else {}

    def get(name: str) -> str:
        for source in (environ, file_values):
            value = source.get(name, "")
            if value.strip():
                return value.strip()
        return DEFAULTS[name]

    return Config(
        ollama_base_url=get("OLLAMA_BASE_URL").rstrip("/"),
        default_model=get("OLLAMA_DEFAULT_MODEL"),
        large_model=get("OLLAMA_LARGE_MODEL"),
        keep_alive=get("OLLAMA_KEEP_ALIVE"),
        timeout_seconds=_to_int("OLLAMA_TIMEOUT_SECONDS", get("OLLAMA_TIMEOUT_SECONDS")),
        max_input_tokens=_to_int("MAX_INPUT_TOKENS", get("MAX_INPUT_TOKENS")),
        max_output_tokens=_to_int("MAX_OUTPUT_TOKENS", get("MAX_OUTPUT_TOKENS")),
        data_dir=_resolve_path(get("DATA_DIR"), root),
        output_dir=_resolve_path(get("OUTPUT_DIR"), root),
        require_human_approval=_to_bool("REQUIRE_HUMAN_APPROVAL", get("REQUIRE_HUMAN_APPROVAL")),
        contact_name=get("LISTING_CONTACT_NAME"),
        contact_phone=get("LISTING_CONTACT_PHONE"),
        contact_hours=get("LISTING_CONTACT_HOURS"),
        listing_location=get("LISTING_LOCATION"),
        dealer_number=get("LISTING_DEALER_NUMBER"),
        muse_inbox_dir=get("MUSE_INBOX_DIR"),
        app_host=get("APP_HOST"),
        app_port=_to_int("APP_PORT", get("APP_PORT")),
        video_on_approve=_to_bool("VIDEO_ON_APPROVE", get("VIDEO_ON_APPROVE")),
        video_on_upload=_to_bool("VIDEO_ON_UPLOAD", get("VIDEO_ON_UPLOAD")),
        video_node=get("VIDEO_NODE"),
        video_ffmpeg=get("VIDEO_FFMPEG"),
        photo_polish=_to_bool("PHOTO_POLISH", get("PHOTO_POLISH")),
        darktable_cli=get("DARKTABLE_CLI"),
        video_hyperframes=get("VIDEO_HYPERFRAMES"),
        video_motion=_to_bool("VIDEO_MOTION", get("VIDEO_MOTION")),
        video_blender=get("VIDEO_BLENDER"),
        video_depth_model=get("VIDEO_DEPTH_MODEL"),
        video_voice_python=get("VIDEO_VOICE_PYTHON"),
        video_voice_sample=get("VIDEO_VOICE_SAMPLE"),
    )
