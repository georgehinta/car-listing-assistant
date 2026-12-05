"""Local draft store and approval (decision 0002).

    DATA_DIR/drafts/<id>/
        draft.json          status, price mode and price, extraction, facts, photo list and order, text, warnings
        source/             the listing screenshot as uploaded (reference only, never posted)
        originals/          vehicle photos as uploaded (never modified)
        photos/             processed copies (upright, resized, no metadata)
        polished/           the edited versions (agents/automotive_sales/polish.py)
    DATA_DIR/trash/<id>/    drafts the owner deleted (Recently Deleted); restorable until deleted permanently
    OUTPUT_DIR/listings/<id>/   written on Approve: title.txt, description.txt, 01.jpg, 02.jpg, ...

Approve and reject are logged to the run log against every run of the draft.
"""

from __future__ import annotations

import json
import re
import secrets
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from services.run_log import RunLog

from agents.automotive_sales import payments
from agents.automotive_sales.polish import chosen_file

STATUSES = {"processing", "draft", "approved", "rejected", "error"}
ID_PATTERN = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{6}$")
SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]")
ALLOWED_UPLOADS = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp"}


class DraftError(ValueError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def safe_filename(name: str, index: int) -> str:
    """Keep only a safe basename; fall back to a numbered name."""
    base = SAFE_NAME.sub("_", Path(name or "").name)[:80].lstrip(".")
    suffix = Path(base).suffix.lower()
    if suffix not in ALLOWED_UPLOADS:
        raise DraftError(f"{name!r} is not a supported image type ({', '.join(sorted(ALLOWED_UPLOADS))}).")
    return f"{index:02d}_{base}"


class DraftStore:
    def __init__(self, data_dir: Path, output_dir: Path, run_log: RunLog | None = None):
        self.root = data_dir / "drafts"
        self.trash_root = data_dir / "trash"
        self.output_root = output_dir / "listings"
        self.run_log = run_log

    # ---- paths ---------------------------------------------------------
    def path(self, draft_id: str) -> Path:
        if not ID_PATTERN.match(draft_id or ""):
            raise DraftError("Unknown draft.")
        folder = self.root / draft_id
        if not (folder / "draft.json").is_file():
            raise DraftError("Unknown draft.")
        return folder

    # ---- create / load / save -------------------------------------------
    def create(self, photos: list[tuple[str, bytes]], screenshot: tuple[str, bytes], price: int | None) -> dict:
        """`price` is what the owner typed for the default price mode. None means: calculate it from the
        screenshot's price (agents/automotive_sales/payments.py). Processing sets the price mode."""
        if not photos:
            raise DraftError("Add at least one vehicle photo.")
        if not screenshot or not screenshot[1]:
            raise DraftError("Add the listing screenshot.")
        if price is not None and price <= 0:
            raise DraftError("The price must be a positive amount.")

        draft_id = f"{datetime.now(timezone.utc):%Y%m%d-%H%M%S}-{secrets.token_hex(3)}"
        folder = self.root / draft_id
        (folder / "originals").mkdir(parents=True)
        (folder / "source").mkdir()
        names = []
        for index, (name, data) in enumerate(photos, start=1):
            filename = safe_filename(name, index)
            (folder / "originals" / filename).write_bytes(data)
            names.append(filename)
        shot_name = safe_filename(screenshot[0], 0).replace("00_", "screenshot_", 1)
        (folder / "source" / shot_name).write_bytes(screenshot[1])

        draft = {
            "id": draft_id, "created": _now(), "updated": _now(), "status": "processing",
            "ad_price": price, "price_mode": None, "payment_source": "owner" if price else "calculator",
            "payment_estimate": None, "screenshot": shot_name, "originals": names,
            "photos": [], "photo_order": [], "photo_note": "", "extraction": None, "facts": {},
            "title": "", "description": "", "generated_description": "", "warnings": [], "problems": [],
            "run_ids": [], "timings": {},
        }
        self.save(draft)
        return draft

    def load(self, draft_id: str) -> dict:
        return json.loads((self.path(draft_id) / "draft.json").read_text(encoding="utf-8"))

    def save(self, draft: dict) -> None:
        if draft["status"] not in STATUSES:
            raise DraftError(f"Bad status {draft['status']!r}")
        draft["updated"] = _now()
        folder = self.root / draft["id"]
        tmp = folder / "draft.json.tmp"
        tmp.write_text(json.dumps(draft, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(folder / "draft.json")

    def list(self) -> list[dict]:
        drafts = []
        if self.root.is_dir():
            for folder in sorted(self.root.iterdir(), reverse=True):
                if ID_PATTERN.match(folder.name) and (folder / "draft.json").is_file():
                    d = json.loads((folder / "draft.json").read_text(encoding="utf-8"))
                    row = {k: d.get(k) for k in ("id", "created", "updated", "status", "title")}
                    if d.get("status") == "draft":   # why the list's quick Approve would be refused, if it would
                        try:
                            row["approve_block"] = approve_block(d)
                        except (KeyError, TypeError, ValueError):
                            row["approve_block"] = "Open the ad to check it before approving."
                    drafts.append(row)
        return drafts

    # ---- owner actions ---------------------------------------------------
    def update_text(self, draft_id: str, title: str, description: str, photo_order: list[str] | None) -> dict:
        draft = self.load(draft_id)
        if draft["status"] in {"processing", "approved"}:
            raise DraftError(f"A draft that is {draft['status']} cannot be edited.")
        self._apply_edits(draft, title, description, photo_order)
        self.save(draft)
        return draft

    @staticmethod
    def _apply_edits(draft: dict, title: str, description: str, photo_order: list[str] | None) -> None:
        draft["title"], draft["description"] = title.strip(), description.strip()
        if photo_order is not None:
            known = {p["processed_name"] for p in draft["photos"]}
            if set(photo_order) - known:
                raise DraftError("Photo order contains unknown photos.")
            draft["photo_order"] = photo_order

    def approve(self, draft_id: str, title: str | None, description: str | None,
                photo_order: list[str] | None) -> dict:
        draft = self.load(draft_id)
        if draft["status"] == "error":
            raise DraftError("Processing failed, so this ad cannot be approved. Create the ad again from the photos and screenshot.")
        if draft["status"] != "draft":
            raise DraftError(f"A draft that is {draft['status']} cannot be approved.")
        blocked = approve_block(draft, check_text=False)
        if blocked:
            raise DraftError(blocked)
        if title is None and description is None:   # quick approve from the list: approve the saved ad as it is
            title, description = draft["title"], draft["description"]
        self._apply_edits(draft, title or "", description or "", photo_order)
        if not draft["photo_order"]:
            raise DraftError("Select at least one photo before approving.")
        if not draft["title"] or not draft["description"]:
            raise DraftError("Title and description are required before approving.")
        out = self.output_root / draft_id
        if out.exists():
            shutil.rmtree(out)
        out.mkdir(parents=True)
        (out / "title.txt").write_text(draft["title"], encoding="utf-8")
        (out / "description.txt").write_text(draft["description"], encoding="utf-8")
        folder = self.path(draft_id)
        by_name = {p["processed_name"]: p for p in draft["photos"]}
        for position, name in enumerate(draft["photo_order"], start=1):   # the edited version where it is on
            shutil.copyfile(chosen_file(folder, by_name.get(name, {"processed_name": name})), out / f"{position:02d}.jpg")
        edited = draft["description"] != draft["generated_description"]
        draft["status"] = "approved"
        draft["approved_at"] = _now()
        draft["export_dir"] = str(out)
        self.save(draft)
        self._log_decision(draft, "edited" if edited else "approved")
        return draft

    def reject(self, draft_id: str) -> dict:
        draft = self.load(draft_id)
        draft["status"] = "rejected"
        self.save(draft)
        self._log_decision(draft, "rejected")
        return draft

    def set_photo_polish(self, draft_id: str, name: str, use: bool) -> dict:
        """Switch the edited version of one photo on or off (the review screen's before/after switch)."""
        draft = self.load(draft_id)
        if draft["status"] in {"processing", "approved"}:
            raise DraftError(f"A draft that is {draft['status']} cannot be edited.")
        photo = next((p for p in draft["photos"] if p["processed_name"] == name), None)
        if not photo:
            raise DraftError("Unknown photo.")
        if use and not photo.get("polished"):
            raise DraftError("This photo has no edited version.")
        photo["use_polish"] = bool(use)
        self.save(draft)
        return draft

    def reopen(self, draft_id: str) -> dict:
        """Make an approved draft editable again. The exported package is removed so a stale one is never posted."""
        draft = self.load(draft_id)
        if draft["status"] != "approved":
            raise DraftError("Only an approved draft can be reopened.")
        shutil.rmtree(self.output_root / draft_id, ignore_errors=True)
        draft["status"] = "draft"
        draft.pop("approved_at", None)
        draft.pop("export_dir", None)
        self.save(draft)
        return draft

    # ---- Recently Deleted --------------------------------------------------
    def delete(self, draft_id: str) -> dict:
        """Move a draft to Recently Deleted. Any exported package is removed so it cannot be posted by mistake.

        Refused while the draft is being processed, because a background job is still writing to it.
        """
        draft = self.load(draft_id)
        if draft["status"] == "processing":
            raise DraftError("This ad is still being built. Wait for it to finish, then delete it.")
        folder = self.path(draft_id)
        shutil.rmtree(self.output_root / draft_id, ignore_errors=True)
        draft["status_before_delete"] = draft["status"]
        draft["deleted_at"] = _now()
        draft.pop("export_dir", None)
        self._write(folder, draft)
        self.trash_root.mkdir(parents=True, exist_ok=True)
        shutil.move(str(folder), str(self.trash_root / draft_id))
        return {"id": draft_id, "deleted_at": draft["deleted_at"]}

    def _trash_path(self, draft_id: str) -> Path:
        if not ID_PATTERN.match(draft_id or ""):
            raise DraftError("Unknown deleted ad.")
        folder = self.trash_root / draft_id
        if not (folder / "draft.json").is_file():
            raise DraftError("Unknown deleted ad.")
        return folder

    def list_trash(self) -> list[dict]:
        items = []
        if self.trash_root.is_dir():
            for folder in self.trash_root.iterdir():
                if ID_PATTERN.match(folder.name) and (folder / "draft.json").is_file():
                    d = json.loads((folder / "draft.json").read_text(encoding="utf-8"))
                    items.append({"id": d["id"], "title": d.get("title"), "deleted_at": d.get("deleted_at"),
                                  "status": d.get("status_before_delete") or d.get("status")})
        return sorted(items, key=lambda item: item["deleted_at"] or "", reverse=True)

    def restore(self, draft_id: str) -> dict:
        """Bring a deleted draft back. One that was approved returns as an editable draft (its package was removed)."""
        folder = self._trash_path(draft_id)
        draft = json.loads((folder / "draft.json").read_text(encoding="utf-8"))
        before = draft.pop("status_before_delete", draft["status"])
        draft.pop("deleted_at", None)
        draft["status"] = "draft" if before == "approved" else before
        draft.pop("approved_at", None)
        self.root.mkdir(parents=True, exist_ok=True)
        target = self.root / draft_id
        if target.exists():
            raise DraftError("An ad with this id already exists.")
        shutil.move(str(folder), str(target))
        self.save(draft)
        return draft

    def purge(self, draft_id: str) -> None:
        """Permanently delete one item from Recently Deleted."""
        shutil.rmtree(self._trash_path(draft_id))

    def purge_all(self) -> int:
        """Permanently delete everything in Recently Deleted. Returns how many were removed."""
        count = 0
        for item in self.list_trash():
            shutil.rmtree(self.trash_root / item["id"])
            count += 1
        return count

    @staticmethod
    def _write(folder: Path, draft: dict) -> None:
        tmp = folder / "draft.json.tmp"
        tmp.write_text(json.dumps(draft, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(folder / "draft.json")

    def _log_decision(self, draft: dict, decision: str) -> None:
        if self.run_log:
            for run_id in draft.get("run_ids", []):
                self.run_log.log_approval(run_id, decision, note=f"draft {draft['id']}")

    def file(self, draft_id: str, kind: str, name: str) -> Path:
        """Resolve a stored file for serving. Only known names inside the draft are allowed."""
        draft = self.load(draft_id)
        allowed = {
            "photos": {p["processed_name"] for p in draft["photos"]},
            "polished": {p["processed_name"] for p in draft["photos"] if p.get("polished")},
            "source": {draft["screenshot"]},
        }.get(kind)
        if not allowed or name not in allowed:
            raise DraftError("Unknown file.")
        return self.path(draft_id) / kind / name


# The ad's price line in any mode: "Payments as low as $121 with 0 down" or "Priced at $41,500".
PRICE_LINE = re.compile(r"Payments as low as \$\S*? with 0 down|Priced at \$[\d,?]*")


def set_payment_in_text(text: str, amount: int, mode: str = "weekly") -> str:
    """Put a new price into the ad's price line, in its mode, leaving every other word as the owner left it."""
    return PRICE_LINE.sub(lambda _: payments.price_text(mode, amount), text or "", count=1)


def payment_from_text(text: Any) -> int:
    """Parse '$121', '121', '121.00' into 121. Raises DraftError for anything else."""
    cleaned = str(text or "").strip().replace("$", "").replace(",", "")
    match = re.fullmatch(r"(\d{1,6})(?:\.0{1,2})?", cleaned)
    if not match:
        raise DraftError("Enter the price as a whole number, e.g. 121.")
    return int(match.group(1))


def approve_block(draft: dict, check_text: bool = True) -> str | None:
    """Why a ready draft cannot be approved as saved, or None. Shared by Approve and the list's quick Approve."""
    if not payments.ad_price(draft):
        return "Enter the ad's price before approving."
    if draft.get("rewrite_failed") or any(
        problem.startswith(("Text generation failed:", "Could not rewrite the text:"))
        for problem in draft.get("problems", [])
    ):
        return "The description could not be written. Tap Retry the description, then approve."
    if check_text:
        if not draft.get("photo_order"):
            return "Select at least one photo before approving."
        if not (draft.get("title") or "").strip() or not (draft.get("description") or "").strip():
            return "Title and description are required before approving."
    return None
