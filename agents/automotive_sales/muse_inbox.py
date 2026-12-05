"""Muse inbox: the approved car's Muse package reaches Muse through a synced folder, with no hand-off.

MUSE_INBOX_DIR (empty = off) is a folder that a sync client (the owner uses Dropbox) shares with Muse's
file connector. Once a minute the app:

1. Reads RESULT.txt in each car folder it sent. A Marketplace item link there records the listing as live,
   and the folder is removed (the originals stay in outputs/listings/<id>/). A link that already belongs to
   another ad (Muse quoting the old listing in a duplicate note) does not count: the car stays held with the
   note and its folder is kept (otherwise the new car's folder would be removed by mistake).
2. Sends every approved ad whose Muse package is ready, oldest approval first. Each car gets one folder:
   photos in the owner's order, package.json, description.txt, INSTRUCTIONS.txt and the video. The folder
   name starts with the time it was queued, so the folders sort in posting order. It is written under a
   hidden temporary name and renamed when complete, so Muse never sees half a car. The posting log then
   says "Sent to Muse". Several cars may wait at once (owner, 2026-11-27); Muse posts them one at a time,
   oldest first.
3. Rewrites QUEUE.txt in the inbox: the cars waiting for Muse, in the order to post them.

Only ads approved after the inbox was first switched on are sent, so turning it on never sends old ads.
An ad whose video is still being made waits for it; a failed or missing video does not hold the car.
An ad the owner released as a replacement for a live listing tells Muse to delete that listing first; when the
new one is live, the old entry is recorded as removed.
The owner can resend a car that already went (MuseInbox.resend): its folder is rebuilt from the originals and
it joins the end of the queue, with an optional note for Muse.

The owner gets one phone alert (ntfy) when an approved car cannot go because a check fails (a missing VIN or
kilometres) or it looks like a duplicate, and when Muse writes a block or warning instead of a link. Waiting
its turn behind an older car is normal and sends nothing. A problem Muse reports on one car holds the rest.

The app never posts and never talks to Meta. Muse posts in the owner's account after the owner approves
the listing in Muse.
"""

from __future__ import annotations

import json
import re
import shutil
import threading
import time
import traceback
from pathlib import Path

from agents.automotive_sales import handoff

SETTINGS_FILE = "muse_inbox.json"          # in DATA_DIR: {"on_since": "<ISO time>"}
RESULT_FILE = "RESULT.txt"
QUEUE_FILE = "QUEUE.txt"
POLL_SECONDS = 60
RENAME_WAITS = (1, 2, 4, 8, 15)            # seconds; a sync client (Dropbox) briefly locks a folder it is syncing
ITEM_LINK = re.compile(r"https://(?:www\.|m\.|web\.)?facebook\.com/marketplace/item/(\d{5,25})/?")
FORM_FIELDS = ["title", "price", "location", "category", "vehicle_type", "body_type", "condition", "year", "make",
               "model", "trim", "mileage_km", "drivetrain", "exterior_colour", "fuel_type", "vin"]


def folder_name(draft: dict, queued_at: str = "") -> str:
    """A readable, unique folder name: the queue time (so folders sort in posting order), the title as a slug,
    and the ad id."""
    slug = re.sub(r"[^a-z0-9]+", "-", str(draft.get("title") or "car").lower()).strip("-")[:60]
    stamp = re.sub(r"\D", "", queued_at)[:14]
    stamp = f"{stamp[:8]}-{stamp[8:]}-" if len(stamp) == 14 else ""
    return f"{stamp}{slug or 'car'}-{draft['id']}"


def queue(log: handoff.PostingLog) -> list[dict]:
    """Posting-log entries waiting in the inbox for Muse, oldest first."""
    waiting = [e for e in log.all().values() if e.get("status") == "sent" and e.get("inbox_folder")]
    return sorted(waiting, key=lambda e: (e.get("sent_at") or "", e.get("inbox_folder")))


def queue_text(entries: list[dict]) -> str:
    """QUEUE.txt for Muse: the waiting cars in posting order."""
    lines = ["CARS WAITING FOR MUSE, IN POSTING ORDER", "",
             "Post one car at a time, top of the list first. When a car is live, write its Marketplace link "
             f"into {RESULT_FILE} in its folder, then start the next one. If Facebook blocks or warns, write "
             f"that into {RESULT_FILE} and stop.", ""]
    lines += [f"{i}. {e['inbox_folder']}" + ("  (problem reported, waiting for the owner)" if e.get("result_note")
                                            else "") for i, e in enumerate(entries, 1)]
    if not entries:
        lines.append("Nothing waiting.")
    return "\n".join(lines) + "\n"


def instructions(package: dict, has_video: bool, owner_note: str = "", replaced: list[dict] = ()) -> str:
    """The message Muse follows for this car (also in package.json as muse_notes)."""
    lines = ["MARKETPLACE LISTING FOR MUSE", "",
             "Create ONE Facebook Marketplace vehicle listing from this folder. Ask the owner to approve it "
             "before you publish.", ""]
    if replaced:
        lines += ["REPLACEMENT: this car is already on Marketplace. The owner approved replacing it with this "
                  "listing. Before you create the new listing, delete the old one (delete it, do not mark it "
                  "sold):"]
        lines += [f"- {old['title']}: {old['live_url']}" for old in replaced]
        lines += ["Only when the old listing is gone, create the new one below. Write the NEW listing's link into "
                  f"{RESULT_FILE}. If the old listing cannot be deleted, write that into {RESULT_FILE} and stop.",
                  ""]
    if owner_note:
        lines += [f"Note from the owner: {owner_note}", ""]
    lines += ["Listing fields:"]
    lines += [f"- {key}: {package.get(key)}" for key in FORM_FIELDS if package.get(key) not in (None, "")]
    lines += ["", f"Photos: upload {', '.join(package['photos'])} in that order (01.jpg is the cover)."]
    if package.get("photos_after_publish"):
        lines.append(f"After publishing, add {', '.join(package['photos_after_publish'])} in that order.")
    if has_video:
        lines.append("If Marketplace lets you add a video, add video.mp4.")
    lines += ["", "Description: use description.txt exactly as written.", "", "Rules:"]
    lines += [f"- {note}" for note in package.get("muse_notes") or []]
    lines += ["- Never negotiate or accept a price, and never share an address or a pickup time with anyone.",
              f"- When the listing is live, write its Marketplace link into a file named {RESULT_FILE} in this "
              "folder. If Facebook blocks or warns, write that message into it instead."]
    return "\n".join(lines) + "\n"


def write_folder(inbox: Path, draft: dict, package: dict, listing_dir: Path, video: Path | None,
                 queued_at: str = "", owner_note: str = "", replaced: list[dict] = ()) -> str:
    """Write the car's folder complete under a temporary name, then rename it. Returns the folder name."""
    name = folder_name(draft, queued_at)
    final, partial = inbox / name, inbox / f".{name}.partial"
    shutil.rmtree(partial, ignore_errors=True)
    if final.exists():
        shutil.rmtree(final)
    partial.mkdir(parents=True)
    for photo in package["photos"] + package.get("photos_after_publish", []):
        shutil.copyfile(listing_dir / photo, partial / photo)
    if video:
        shutil.copyfile(video, partial / "video.mp4")
    extra = {"video": "video.mp4" if video else None}
    if replaced:
        extra["replaces_listings"] = [old["live_url"] for old in replaced]
    (partial / "package.json").write_text(json.dumps(dict(package, **extra), indent=2, ensure_ascii=False),
                                          encoding="utf-8")
    (partial / "description.txt").write_text(package["description"], encoding="utf-8")
    (partial / "INSTRUCTIONS.txt").write_text(instructions(package, bool(video), owner_note, replaced), encoding="utf-8")
    rename_when_free(partial, final)
    return name


def rename_when_free(partial: Path, final: Path, waits=RENAME_WAITS) -> None:
    """Rename, waiting out a sync client that still holds the new folder (Windows error 32). Rewriting the
    whole folder instead only gives the sync client new files to hold, so the car never got through."""
    for wait in (*waits, None):
        try:
            partial.rename(final)
            return
        except PermissionError:
            if wait is None:
                raise
            time.sleep(wait)


def read_result(folder: Path, taken=frozenset()) -> tuple[str | None, str]:
    """(Marketplace link or None, the text Muse wrote). No file yet gives (None, ""). A link to a listing id in
    `taken` (a listing another ad already owns) is skipped: a duplicate note quoting the old listing is not
    this car going live."""
    try:
        text = (folder / RESULT_FILE).read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None, ""
    for match in ITEM_LINK.finditer(text):
        if match.group(1) not in taken:
            return match.group(0), text
    return None, text


def held_reasons(info: dict) -> list[str]:
    """What the owner must fix before this approved car can go. Waiting for Muse's current car is not listed."""
    reasons = [f"{c['label']}: {c['detail']}" if c.get("detail") else c["label"]
               for c in info.get("checks") or [] if not c["ok"]]
    if info.get("duplicates") and not info.get("duplicate_override"):
        reasons += info["duplicates"]
    return reasons


class MuseInbox:
    """Runs the once-a-minute check for an App (agents/automotive_sales/app/server.py)."""

    def __init__(self, app, inbox: Path, poll_seconds: int = POLL_SECONDS, notifier=None):
        self.app = app
        self.inbox = Path(inbox)
        self.poll_seconds = poll_seconds
        self.notifier = notifier            # services.notify.Notifier, or None for no alerts
        self.lock = threading.Lock()

    # ---- settings -------------------------------------------------------------------------
    def on_since(self) -> str:
        """When the inbox was first switched on. Created on first use."""
        path = Path(self.app.config.data_dir) / SETTINGS_FILE
        try:
            value = json.loads(path.read_text(encoding="utf-8")).get("on_since")
            if value:
                return value
        except (OSError, ValueError, AttributeError):
            pass
        value = handoff._now()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"on_since": value}, indent=2), encoding="utf-8")
        return value

    # ---- one pass -------------------------------------------------------------------------
    def tick(self) -> None:
        with self.lock:
            self.inbox.mkdir(parents=True, exist_ok=True)
            self.collect_results()
            self.send_ready()
            self.write_queue()

    def collect_results(self) -> None:
        log = self.app.postings
        entries = log.all()
        for draft_id, entry in entries.items():
            if entry.get("status") != "sent" or not entry.get("inbox_folder"):
                continue
            folder = self.inbox / entry["inbox_folder"]
            taken = {e["listing_id"] for other, e in entries.items() if other != draft_id and e.get("listing_id")}
            link, text = read_result(folder, taken)
            if link:
                handoff.record({"id": draft_id}, log, {"status": "live", "url": link,
                                                      "note": f"Link from {RESULT_FILE} in the Muse inbox."})
                for old_id in entry.get("replaces") or []:
                    if (entries.get(old_id) or {}).get("status") == "live":
                        log.upsert(old_id, status="removed", note=f"Replaced by {link}")
                shutil.rmtree(folder, ignore_errors=True)
            elif text and "result_note" not in entry:
                # Muse wrote something that is not a link (a block, a warning). Keep the car held for the owner.
                log.upsert(draft_id, result_note=text[:500])
                self.alert(f"muse-result:{draft_id}", "Car app: Muse could not post a car",
                           f"{entry.get('title') or draft_id}: {text[:300]}")

    def write_queue(self) -> None:
        """QUEUE.txt: the posting order for Muse. A sync client holding the file only delays it a minute."""
        text = queue_text(queue(self.app.postings))
        target = self.inbox / QUEUE_FILE
        try:
            if target.is_file() and target.read_text(encoding="utf-8") == text:
                return
            tmp = self.inbox / f".{QUEUE_FILE}.tmp"
            tmp.write_text(text, encoding="utf-8")
            tmp.replace(target)
        except OSError:
            traceback.print_exc()

    def send_ready(self) -> list[str]:
        """Send every approved ad that is ready, oldest approval first. Returns the folder names sent."""
        app, log, since = self.app, self.app.postings, self.on_since()
        candidates = []
        for item in app.store.list():
            if item.get("status") != "approved":
                continue
            draft = app.store.load(item["id"])
            if (draft.get("approved_at") or "") >= since:
                candidates.append(draft)
        sent = []
        for draft in sorted(candidates, key=lambda d: d.get("approved_at") or ""):
            entry = log.get(draft["id"]) or {}
            if entry.get("status") not in (None, "ready"):
                continue
            info = app.handoff_state(draft, write=True)
            if not info["ready"] or (log.get(draft["id"]) or {}).get("status") != "ready":
                reasons = held_reasons(info)
                if reasons:
                    self.alert(f"muse-held:{draft['id']}:{' | '.join(reasons)}", "Car app: car held from Muse",
                               f"{draft.get('title') or draft['id']} is approved but cannot go to Muse: "
                               f"{' '.join(reasons)} Open the ad in the car app to fix it.")
                continue            # a check, duplicate or hold applies; the review screen says which
            video, waiting = self.video_for(draft["id"])
            if waiting:
                break               # a ready car waits for its video, and newer cars wait behind it: order is kept
            queued_at = handoff._now()
            replaced = handoff.replaces(draft)
            name = write_folder(self.inbox, draft, info["package"], app.store.output_root / draft["id"], video,
                                queued_at, replaced=replaced)
            log.upsert(draft["id"], status="sent", sent_at=queued_at, inbox_folder=name,
                       note="Sent to the Muse inbox.", replaces=[old["draft_id"] for old in replaced])
            sent.append(name)
        return sent

    def resend(self, draft_id: str, owner_note: str = "") -> dict:
        """Send a car that already went to Muse again: rebuild its folder from the originals (photos, video,
        current package) and put it at the end of the queue. For a replacement whose folder was lost, or a
        listing to post again. Returns the posting-log entry."""
        with self.lock:
            app, log = self.app, self.app.postings
            draft = app.store.load(draft_id)
            if draft.get("status") != "approved":
                raise handoff.HandoffError("Approve the ad first.")
            entry = log.get(draft_id) or {}
            if entry.get("status") in (None, "ready"):
                raise handoff.HandoffError("This ad has not gone to Muse yet. It goes on its own when it is ready.")
            info = app.handoff_state(draft, write=True)
            failed = [c["label"] for c in info.get("checks") or [] if not c["ok"]]
            if failed:
                raise handoff.HandoffError(f"Fix these first: {', '.join(failed)}.")
            video, waiting = self.video_for(draft_id)
            if waiting:
                raise handoff.HandoffError("The video is still being made. Resend when it is done.")
            self.inbox.mkdir(parents=True, exist_ok=True)
            if entry.get("inbox_folder"):
                shutil.rmtree(self.inbox / entry["inbox_folder"], ignore_errors=True)
            queued_at = handoff._now()
            owner_note = " ".join(str(owner_note or "").split())[:500]
            replaced = handoff.replaces(draft)
            name = write_folder(self.inbox, draft, info["package"], app.store.output_root / draft_id, video,
                                queued_at, owner_note, replaced)
            previous = {"previous_url": entry["live_url"]} if entry.get("live_url") else {}
            entry = log.upsert(draft_id, drop=("result_note", "listing_id", "live_url"), status="sent",
                               sent_at=queued_at, inbox_folder=name,
                               note="Sent to the Muse inbox again by the owner.",
                               replaces=[old["draft_id"] for old in replaced], **previous)
            self.write_queue()
            return entry

    def alert(self, key: str, title: str, message: str) -> None:
        """One phone alert per key. A failed send must not stop the inbox."""
        if self.notifier:
            try:
                self.notifier.notify(key, title, message)
            except Exception:
                traceback.print_exc()

    def video_for(self, draft_id: str) -> tuple[Path | None, bool]:
        """(the current video file or None, still being made?)."""
        videos = self.app.videos
        if not videos.exists(draft_id):
            return None, False
        video = videos.load(draft_id)
        if video["status"] == "making":
            return None, True
        current = videos.current_version(video)
        if not current:
            return None, False
        path = videos.file(draft_id, f"v{current['number']}.mp4")
        return (path if path.is_file() else None), False

    # ---- background ----------------------------------------------------------------------
    def start(self) -> None:
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        while True:
            try:
                self.tick()
            except Exception:   # a bad pass must not stop the next one
                traceback.print_exc()
            time.sleep(self.poll_seconds)
