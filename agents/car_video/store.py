"""Video store: one folder per approved ad's video, with every version retained.

    DATA_DIR/videos/<id>/          <id> is the ad's draft id: one video per ad
        video.json                 status, look, wording and photo choices, versions (schema.json)
        photos/                    the ad's processed photos at the time of approval
        versions/v<n>.mp4, v<n>.jpg  each made version and its poster frame
        work/                      a render folder while a version is being made
    DATA_DIR/videos/settings.json  the default look for new videos
    DATA_DIR/video_trash/<id>/     videos the owner deleted (Recently deleted)

The wording is `auto` (built from the approved ad) overlaid with the owner's `overrides`; photo
slots likewise. Re-approving an ad refreshes `auto` and keeps the owner's edits.
"""

from __future__ import annotations

import json
import re
import shutil
import threading
from datetime import datetime, timezone
from pathlib import Path

from agents.automotive_sales.polish import chosen_file
from agents.car_video import builder, voice

ID_PATTERN = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{6}$")
FILE_PATTERN = re.compile(r"^(v\d{1,4}\.(mp4|jpg)|[A-Za-z0-9_.-]{1,100}\.(jpg|jpeg|png))$")
STATUSES = {"making", "ready", "check", "error"}


class VideoError(ValueError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _write(path: Path, data: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def effective_fields(video: dict) -> dict[str, str]:
    return {key: str({**video.get("auto", {}), **video.get("overrides", {})}.get(key, "")) for key in builder.FIELD_KEYS}


def effective_slots(video: dict) -> dict[str, str]:
    return {slot: {**video.get("auto_slots", {}), **video.get("slot_overrides", {})}.get(slot, "")
            for slot in builder.SLOT_KEYS}


class VideoStore:
    def __init__(self, data_dir: Path):
        self.root = data_dir / "videos"
        self.trash_root = data_dir / "video_trash"
        self.lock = threading.RLock()

    # ---- paths and records ------------------------------------------------------------------------------
    def path(self, video_id: str) -> Path:
        if not ID_PATTERN.match(video_id or ""):
            raise VideoError("Unknown video.")
        folder = self.root / video_id
        if not (folder / "video.json").is_file():
            raise VideoError("Unknown video.")
        return folder

    def exists(self, video_id: str) -> bool:
        return bool(ID_PATTERN.match(video_id or "")) and (self.root / video_id / "video.json").is_file()

    def load(self, video_id: str) -> dict:
        video = json.loads((self.path(video_id) / "video.json").read_text(encoding="utf-8"))
        if "auto" in video:
            video["auto"] = builder.upgrade_fields(video["auto"])   # older videos: OAC moves after the payment
        return self._upgrade(video)

    @staticmethod
    def _upgrade(video: dict) -> dict:
        """Videos saved before the 24-second template have no extra shots: pick them, keeping the others."""
        slots = video.get("auto_slots")
        if isinstance(slots, dict) and video.get("photos") and any(k not in slots for k in builder.SLOT_KEYS):
            photos = [{"processed_name": n, "view": (video.get("photo_views") or {}).get(n)} for n in video["photos"]]
            video["auto_slots"] = builder.auto_slots(photos, keep=slots)
        return video

    def save(self, video: dict) -> dict:
        if video["status"] not in STATUSES:
            raise VideoError(f"Bad status {video['status']!r}")
        video["updated"] = _now()
        _write(self.root / video["id"] / "video.json", video)
        return video

    def summary(self, video: dict) -> dict:
        current = self.current_version(video)
        return {
            "id": video["id"], "title": video.get("title"), "status": video["status"], "updated": video.get("updated"),
            "ad_changed": bool(video.get("ad_changed")), "posted": bool(video.get("posted")), "look": video.get("look"),
            "current": current["number"] if current else None,
            "poster": f"v{current['number']}.jpg" if current else None,
        }

    def list(self) -> list[dict]:
        items = []
        if self.root.is_dir():
            for folder in self.root.iterdir():
                if ID_PATTERN.match(folder.name) and (folder / "video.json").is_file():
                    items.append(self.summary(json.loads((folder / "video.json").read_text(encoding="utf-8"))))
        return sorted(items, key=lambda item: item["updated"] or "", reverse=True)

    @staticmethod
    def current_version(video: dict) -> dict | None:
        return next((v for v in video.get("versions", []) if v["number"] == video.get("current")), None)

    # ---- settings -----------------------------------------------------------------------------------------
    def settings(self) -> dict:
        try:
            data = json.loads((self.root / "settings.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        return data if isinstance(data, dict) else {}

    def default_look(self) -> str:
        look = self.settings().get("default_look")
        return look if look in builder.LOOKS else builder.DEFAULT_LOOK

    def default_period(self) -> str:
        period = self.settings().get("default_period")
        return period if period in builder.PERIODS else builder.DEFAULT_PERIOD

    def default_sound(self) -> str:
        sound = self.settings().get("default_sound")
        return sound if sound in voice.SOUNDS else voice.DEFAULT_SOUND

    def set_default_sound(self, sound: str) -> str:
        if sound not in voice.SOUNDS:
            raise VideoError("Unknown sound choice.")
        return self._set_setting("default_sound", sound)

    def _set_setting(self, key: str, value: str) -> str:
        with self.lock:
            self.root.mkdir(parents=True, exist_ok=True)
            _write(self.root / "settings.json", {**self.settings(), key: value})
        return value

    def set_default_look(self, look: str) -> str:
        if look not in builder.LOOKS:
            raise VideoError("Unknown look.")
        return self._set_setting("default_look", look)

    def set_default_period(self, period: str) -> str:
        if period not in builder.PERIODS:
            raise VideoError("Unknown payment period.")
        return self._set_setting("default_period", period)

    # ---- from the approved ad -------------------------------------------------------------------------------
    def from_draft(self, draft: dict, draft_folder: Path, contact: dict, source_key: str = "") -> dict:
        """Create the ad's video, or refresh its wording and photos from the ad (edits are kept). A draft
        that finished processing can have its video made before approval (owner, 2026-11-20).

        The caller queues a render; the video is left in status "making". `source_key` identifies the ad
        content it was made from, so an unchanged ad is not made twice.
        """
        if draft.get('status') not in ('approved', 'draft') or not ID_PATTERN.fullmatch(draft.get('id', '')):
            raise VideoError('The ad is not ready for a video yet.')
        photos = builder.ad_photos(draft)
        auto_slots = builder.auto_slots(photos)
        with self.lock:
            folder = self.root / draft["id"]
            existing = self.exists(draft["id"])
            if existing:
                video = self.load(draft["id"])
                if video["status"] == "making":
                    raise VideoError("This video is being made. Wait for it to finish.")
            else:
                folder.mkdir(parents=True, exist_ok=True)
                video = {
                    "id": draft["id"], "draft_id": draft["id"], "created": _now(), "look": self.default_look(),
                    "overrides": {}, "slot_overrides": {}, "versions": [], "current": None, "posted": False,
                    "posted_at": None, "requests": [], "run_ids": [],
                }
            photo_dir = folder / "photos"
            if photo_dir.exists():
                shutil.rmtree(photo_dir)
            photo_dir.mkdir(parents=True)
            for photo in photos:
                shutil.copyfile(chosen_file(draft_folder, photo), photo_dir / photo["processed_name"])
            names = [p["processed_name"] for p in photos]
            video.update(
                title=draft.get("title") or "Untitled", status="making", making_since=_now(), ad_changed=False,
                source_key=source_key,
                message="",
                template=builder.TEMPLATE_VERSION, auto=builder.auto_fields(draft, contact, self.default_period()), auto_slots=auto_slots,
                photos=names, photo_views={p["processed_name"]: p.get("view") for p in photos},
                slot_overrides={k: v for k, v in video.get("slot_overrides", {}).items() if v in names},
            )
            return self.save(video)

    def mark_ad_changed(self, draft_id: str) -> None:
        with self.lock:
            if self.exists(draft_id):
                video = self.load(draft_id)
                video["ad_changed"] = True
                self.save(video)

    # ---- owner edits ------------------------------------------------------------------------------------------
    def update(self, video_id: str, fields: dict | None = None, slots: dict | None = None,
               look: str | None = None) -> dict:
        """Save edits. Values equal to the ad's wording are stored as "use the ad's wording"."""
        with self.lock:
            video = self.load(video_id)
            if video["status"] == "making":
                raise VideoError("This video is being made. Wait for it to finish, then change it.")
            if fields is not None:
                overrides = dict(video.get("overrides", {}))
                for key, value in fields.items():
                    if key not in builder.FIELD_KEYS:
                        raise VideoError(f"Unknown line {key!r}.")
                    text = re.sub(r"\s+", " ", str(value or "")).strip()
                    if key == "finance.period" and text not in builder.PERIODS:
                        raise VideoError("Choose no period, weekly, every 2 weeks or monthly.")
                    if len(text) > builder.MAX_FIELD_LENGTH:
                        raise VideoError(f"Keep each line under {builder.MAX_FIELD_LENGTH} characters.")
                    if text == video.get("auto", {}).get(key, ""):
                        overrides.pop(key, None)
                    else:
                        overrides[key] = text
                video["overrides"] = overrides
            if slots is not None:
                chosen = dict(video.get("slot_overrides", {}))
                for slot, name in slots.items():
                    if slot not in builder.SLOT_KEYS:
                        raise VideoError(f"Unknown shot {slot!r}.")
                    if name not in video.get("photos", []):
                        raise VideoError("That photo is not part of this ad.")
                    if name == video.get("auto_slots", {}).get(slot):
                        chosen.pop(slot, None)
                    else:
                        chosen[slot] = name
                video["slot_overrides"] = chosen
            if look is not None:
                if look not in builder.LOOKS:
                    raise VideoError("Unknown look.")
                video["look"] = look
            return self.save(video)

    def start_making(self, video_id: str) -> dict:
        with self.lock:
            video = self.load(video_id)
            if video["status"] == "making":
                raise VideoError("This video is already being made.")
            video.update(status="making", message="", making_since=_now())
            return self.save(video)

    def finish(self, video_id: str, version: dict) -> dict:
        """Record a made version and make it current; earlier versions remain recoverable."""
        with self.lock:
            video = self.load(video_id)
            versions = [v for v in video.get("versions", []) if v["number"] != version["number"]] + [version]
            folder = self.path(video_id) / "versions"
            ok = version["check"]["ok"]
            video["last_number"] = max(video.get("last_number", 0), version["number"])
            video.update(versions=versions, current=version["number"], status="ready" if ok else "check",
                         posted=False, posted_at=None,
                         message="" if ok else "HyperFrames found something to check: " + "; ".join(
                             version["check"]["problems"][:2]))
            video.pop("making_since", None)
            return self.save(video)

    def fail(self, video_id: str, message: str) -> dict:
        with self.lock:
            video = self.load(video_id)
            video.update(status="error", message=message[:500])
            video.pop("making_since", None)
            return self.save(video)

    def next_number(self, video: dict) -> int:
        return max([v["number"] for v in video.get("versions", [])] + [video.get("last_number", 0)]) + 1

    def restore_version(self, video_id: str, number: int) -> dict:
        """Make an earlier version current again; its wording, photos and look become the editable ones."""
        with self.lock:
            video = self.load(video_id)
            if video["status"] == "making":
                raise VideoError("This video is being made. Wait for it to finish.")
            version = next((v for v in video.get("versions", []) if v["number"] == number), None)
            if not version:
                raise VideoError("That version is gone.")
            auto, auto_slots = video.get("auto", {}), video.get("auto_slots", {})
            fields = builder.upgrade_fields(version["fields"])
            video["overrides"] = {k: v for k, v in fields.items() if v != auto.get(k, "")}
            video["slot_overrides"] = {k: v for k, v in version["slots"].items()
                                       if v != auto_slots.get(k) and v in video.get("photos", [])}
            video.update(look=version["look"], current=number, status="ready" if version["check"]["ok"] else "check",
                         message="", posted=False, posted_at=None)
            return self.save(video)

    def set_posted(self, video_id: str, posted: bool) -> dict:
        with self.lock:
            video = self.load(video_id)
            video.update(posted=bool(posted), posted_at=_now() if posted else None)
            return self.save(video)

    def add_request(self, video_id: str, entry: dict) -> dict:
        with self.lock:
            video = self.load(video_id)
            video["requests"] = (video.get("requests", []) + [entry])[-10:]
            if entry.get("run_id"):
                video["run_ids"] = (video.get("run_ids", []) + [entry["run_id"]])[-50:]
            return self.save(video)

    def interrupted(self) -> list[str]:
        """Videos left in "making" by an app restart; the caller queues them again."""
        ids = []
        if self.root.is_dir():
            for folder in self.root.iterdir():
                if ID_PATTERN.match(folder.name) and (folder / "video.json").is_file():
                    video = json.loads((folder / "video.json").read_text(encoding="utf-8"))
                    if video.get("status") == "making":
                        ids.append(video["id"])
        return ids

    # ---- files -------------------------------------------------------------------------------------------------
    def file(self, video_id: str, name: str) -> Path:
        """A version's video or poster, or one of the ad's photos. Only names the record knows are served."""
        video = self.load(video_id)
        if not FILE_PATTERN.match(name or ""):
            raise VideoError("Unknown file.")
        folder = self.path(video_id)
        version_files = {f"v{v['number']}.{ext}" for v in video.get("versions", []) for ext in ("mp4", "jpg")}
        if name in version_files:
            return folder / "versions" / name
        if name in video.get("photos", []):
            return folder / "photos" / name
        raise VideoError("Unknown file.")

    # ---- Recently deleted -----------------------------------------------------------------------------------------
    def delete(self, video_id: str) -> dict:
        with self.lock:
            video = self.load(video_id)
            if video["status"] == "making":
                raise VideoError("This video is being made. Wait for it to finish, then delete it.")
            video["deleted_at"] = _now()
            folder = self.path(video_id)
            _write(folder / "video.json", video)
            shutil.rmtree(folder / "work", ignore_errors=True)
            self.trash_root.mkdir(parents=True, exist_ok=True)
            target = self.trash_root / video_id
            if target.exists():
                raise VideoError('A deleted video for this ad already exists. Restore it first.')
            shutil.move(str(folder), str(target))
            return {"id": video_id, "deleted_at": video["deleted_at"]}

    def _trash_path(self, video_id: str) -> Path:
        if not ID_PATTERN.match(video_id or "") or not (self.trash_root / video_id / "video.json").is_file():
            raise VideoError("Unknown deleted video.")
        return self.trash_root / video_id

    def list_trash(self) -> list[dict]:
        items = []
        if self.trash_root.is_dir():
            for folder in self.trash_root.iterdir():
                if ID_PATTERN.match(folder.name) and (folder / "video.json").is_file():
                    video = json.loads((folder / "video.json").read_text(encoding="utf-8"))
                    items.append({"id": video["id"], "title": video.get("title"), "deleted_at": video.get("deleted_at")})
        return sorted(items, key=lambda item: item["deleted_at"] or "", reverse=True)

    def restore(self, video_id: str) -> dict:
        with self.lock:
            folder = self._trash_path(video_id)
            if self.exists(video_id):
                raise VideoError("This ad already has a video. Delete that one first.")
            self.root.mkdir(parents=True, exist_ok=True)
            shutil.move(str(folder), str(self.root / video_id))
            video = self.load(video_id)
            video.pop("deleted_at", None)
            if video["status"] == "making":
                video["status"] = "error"
                video["message"] = "It was deleted while being made. Tap Re-make video."
            return self.save(video)

    def purge(self, video_id: str) -> None:
        with self.lock:
            shutil.rmtree(self._trash_path(video_id))

    def purge_all(self) -> int:
        with self.lock:
            items = self.list_trash()
            for item in items:
                shutil.rmtree(self.trash_root / item["id"])
            return len(items)
