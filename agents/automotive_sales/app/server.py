"""Mobile web app for the car posting agent. Standard library HTTP server.

    python -m agents.automotive_sales.app.server

Binds to APP_HOST:APP_PORT (127.0.0.1:8765 by default). Reach it from the iPhone through
Tailscale Serve, which adds HTTPS on the private tailnet:  tailscale serve --bg 8765

Security:
- Never bind to 0.0.0.0. Tailscale Serve proxies to localhost; nothing else is exposed.
- State-changing requests need the X-Car-Agent header (a cross-site page cannot add it without CORS).
- The Host header must be localhost or a Tailscale name (blocks DNS rebinding).
- Ads are built one at a time through a queue, so two large models are never loaded together. Videos have
  their own queue, so a new ad never waits behind another car's video.
"""

from __future__ import annotations

import hashlib
import json
import mimetypes
import queue
import re
import threading
import traceback
from email import policy
from email.parser import BytesParser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from agents.automotive_sales import handoff
from agents.automotive_sales.muse_inbox import MuseInbox, held_reasons, queue as inbox_queue
from agents.automotive_sales.progress import posted_at, progress as ad_progress
from agents.automotive_sales import listing as listing_mod
from agents.automotive_sales.agent import AGENT, contact_from, facts_from, process_draft
from agents.automotive_sales import payments
from agents.automotive_sales.agent import apply_payment_estimate
from agents.automotive_sales.drafts import DraftError, DraftStore, payment_from_text, set_payment_in_text
from services.config import ROOT, Config, load_config
from services.ollama_client import OllamaClient
from services.run_log import RunLog
from agents.car_video import agent as video_agent, builder as video_builder, changes as video_changes
from agents.car_video import voice as video_voice
from agents.car_video.store import VideoStore, VideoError, effective_fields, effective_slots

STATIC = Path(__file__).resolve().parent / "static"
MAX_UPLOAD_BYTES = 250 * 1024 * 1024
MAX_PHOTOS = 30
REQUIRED_HEADER = "X-Car-Agent"
ALLOWED_HOST = re.compile(r"^(localhost|127\.0\.0\.1|\[::1\]|[a-z0-9-]+(\.[a-z0-9-]+)*\.ts\.net)(:\d+)?$", re.I)
EDITABLE_FACTS = ["year", "make", "model", "trim", "kilometres", "engine", "drivetrain", "colour", "body", "history"]


class Jobs:
    """Single worker thread: jobs run one at a time, in order. The app has one for ads and one for videos."""

    def __init__(self):
        self.queue: queue.Queue = queue.Queue()
        threading.Thread(target=self._run, daemon=True).start()

    def submit(self, func, *args) -> None:
        self.queue.put((func, args))

    def _run(self) -> None:
        while True:
            func, args = self.queue.get()
            try:
                func(*args)
            except Exception:  # the job itself records errors in the draft; never kill the worker
                traceback.print_exc()


def inbox_notifier(config: Config):
    """Phone alerts for cars held from Muse: the updater's ntfy topic, with its own once-only state."""
    import os
    from agents.automotive_sales.app import updater
    notifier = updater.notifier_for(ROOT, Path(config.data_dir), os.environ)
    folder = Path(config.data_dir) / "car_app"
    notifier.state_path, notifier.log_path = folder / "inbox_notify_state.json", folder / "inbox_notifications.jsonl"
    return notifier


def video_key(draft: dict) -> str:
    """What the video is made from: wording, photos (and which version of each), price and facts."""
    photos = {p["processed_name"]: bool(p.get("polished") and p.get("use_polish", True)) for p in draft.get("photos") or []}
    data = [draft.get("title"), draft.get("description"), draft.get("photo_order"), payments.ad_price(draft),
            photos, draft.get("facts")]
    if draft.get("price_mode") or draft.get("payment_estimate"):   # older ads keep their key, so no needless re-make
        data += [payments.price_mode(draft), (draft.get("payment_estimate") or {}).get("listing_price")]
    return hashlib.sha1(json.dumps(data, sort_keys=True, default=str).encode("utf-8")).hexdigest()


class App:
    def __init__(self, config: Config, client: OllamaClient | None = None):
        self.config = config
        self.client = client or OllamaClient.from_config(config)
        self.log = RunLog(config.runs_dir)
        self.store = DraftStore(config.data_dir, config.output_dir, self.log)
        self.jobs = Jobs()           # ads: reading the screenshot, photos, writing the text
        self.video_jobs = Jobs()     # videos: several minutes each, so they never hold up the next ad
        self.model_lock = threading.Lock()
        self.videos = VideoStore(config.data_dir)
        self.postings = handoff.PostingLog(config.data_dir)
        self.renderer_factory = lambda: video_agent.renderer_for(config)
        for video_id in self.videos.interrupted():
            self.queue_video(video_id)
        # Off unless MUSE_INBOX_DIR is set; serve() starts its once-a-minute check.
        self.muse_inbox = (MuseInbox(self, Path(config.muse_inbox_dir), notifier=inbox_notifier(config))
                           if config.muse_inbox_dir else None)

    def queue_video(self, video_id):
        self.video_jobs.submit(self.make_video, video_id)

    def make_video(self, video_id):
        video_agent.make_video(self.videos, video_id, self.renderer_factory)
        try:   # the ad changed while this video was being made: make it again from the approved ad
            draft = self.store.load(video_id)
            if draft["status"] == "approved" and self.videos.load(video_id).get("source_key") != video_key(draft):
                self.video_from_ad(draft)
                return
        except (DraftError, VideoError, video_builder.BuildError, OSError):
            pass
        self.kick_inbox()

    def process(self, draft_id):
        """Process an upload, then start its video straight away (VIDEO_ON_UPLOAD)."""
        with self.model_lock:
            draft = process_draft(self.store, draft_id, self.config, self.client)
        if self.config.video_on_upload and draft.get("status") == "draft":
            try:
                self.video_from_ad(draft)
            except (VideoError, video_builder.BuildError, OSError) as exc:
                print(f"Video for {draft_id} could not start: {exc}")

    def kick_inbox(self):
        """Check the Muse inbox now, not at the next minute (an approval or a finished video)."""
        if self.muse_inbox:
            threading.Thread(target=self._tick_inbox, daemon=True).start()

    def _tick_inbox(self):
        try:
            self.muse_inbox.tick()
        except Exception:   # the once-a-minute check tries again
            traceback.print_exc()

    def with_model(self, func, *args):
        with self.model_lock:
            return func(*args)

    def video_from_ad(self, draft):
        """Make the ad's video, unless one is being made or the current one was made from this same ad."""
        if draft['status'] not in ('approved', 'draft'):
            raise VideoError('The ad is not ready for a video yet.')
        key = video_key(draft)
        with self.videos.lock:
            if self.videos.exists(draft['id']):
                video = self.videos.load(draft['id'])
                if video['status'] == 'making' or (video.get('source_key') == key and video['status'] in ('ready', 'check')):
                    return video
            video = self.videos.from_draft(draft, self.store.path(draft['id']), video_agent.contact_of(self.config), key)
            self.queue_video(video['id'])
            return video

    def handoff_state(self, draft: dict, write: bool = False) -> dict:
        """The Muse package view. With write=True also (re)writes or removes package.json for the ad."""
        if write:
            info = handoff.sync(draft, self.config, self.postings, self.store.output_root)
        else:
            info = handoff.state(draft, self.config, self.postings)
        info["inbox_on"] = bool(self.muse_inbox)   # the review screen offers Resend to Muse only then
        return info

    def progress(self, draft: dict) -> dict:
        """The ad's step on its way to Marketplace (agents/automotive_sales/progress.py)."""
        try:
            video = self.videos.load(draft["id"]) if self.videos.exists(draft["id"]) else None
            posting = self.postings.get(draft["id"])
            held, inbox_on = [], bool(self.muse_inbox)
            if draft.get("status") == "approved" and (posting or {}).get("status") in (None, "ready"):
                full = self.store.load(draft["id"])
                # The inbox only takes ads approved after it was switched on (muse_inbox.send_ready).
                inbox_on = inbox_on and (full.get("approved_at") or "") >= self.muse_inbox.on_since()
                if inbox_on:
                    info = self.handoff_state(full)
                    held = held_reasons(info) + list(info.get("holds") or [])
            place = None
            if (posting or {}).get("status") == "sent" and (posting or {}).get("inbox_folder"):
                ids = [e["draft_id"] for e in inbox_queue(self.postings)]
                place = ids.index(draft["id"]) + 1 if draft["id"] in ids else None
            return ad_progress(draft.get("status"), video, posting, held, inbox_on=inbox_on, queue_place=place)
        except (DraftError, VideoError, OSError, ValueError, KeyError):
            return None   # no bar rather than a broken list

    def regenerate(self, draft_id: str) -> None:
        """Rewrite the listing text from the (owner-corrected) facts. Text model only."""
        draft = self.store.load(draft_id)
        try:
            facts = facts_from(draft["extraction"])
            draft["text_tries"] = draft.get("text_tries", 0) + 1  # fresh seeds on every rewrite
            result = listing_mod.generate(self.client, facts, payments.ad_price(draft) or "?", contact_from(self.config),
                                          retry=draft["text_tries"], mode=payments.price_mode(draft))
            for chat in result.results:
                draft["run_ids"].append(self.log.log_run(agent=AGENT, prompt_version=listing_mod.PROMPT_VERSION,
                                                         result=chat, extra={"step": "regenerate", "draft": draft_id}))
            if result.generation_error:
                raise DraftError(result.generation_error)
            draft.update(status="draft", rewrite_failed=False, facts=facts.__dict__,
                         title=result.title, description=result.description,
                         generated_description=result.description, problems=result.problems)
        except Exception as exc:
            draft["status"] = "draft"
            draft["rewrite_failed"] = True
            draft["problems"] = [f"Could not rewrite the text: {exc}"]
        self.store.save(draft)


def parse_multipart(content_type: str, body: bytes) -> tuple[dict[str, str], dict[str, list[tuple[str, bytes]]]]:
    """Return (fields, files) from a multipart/form-data body."""
    message = BytesParser(policy=policy.HTTP).parsebytes(
        f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("latin-1") + body
    )
    if not message.is_multipart():
        raise DraftError("Expected a form upload.")
    fields: dict[str, str] = {}
    files: dict[str, list[tuple[str, bytes]]] = {}
    for part in message.iter_parts():
        name = part.get_param("name", header="content-disposition")
        filename = part.get_filename()
        payload = part.get_payload(decode=True) or b""
        if filename is not None:
            if payload:
                files.setdefault(name, []).append((filename, payload))
        elif name:
            fields[name] = payload.decode("utf-8", errors="replace")
    return fields, files


def _number(query: dict, name: str, default: float | None = None) -> float:
    raw = (query.get(name) or [""])[0].strip().replace(",", "").replace("$", "").replace("%", "")
    if raw == "":
        if default is None:
            raise payments.PaymentError(f"Enter the {name.replace('_', ' ')}.")
        return default
    try:
        return float(raw)
    except ValueError:
        raise payments.PaymentError(f"The {name.replace('_', ' ')} must be a number.") from None


def posted_stats(postings: dict) -> dict:
    """Every ad that went up on Facebook and when, for the Stats tab. Ads deleted later still count."""
    posted = []
    for draft_id, entry in postings.items():
        at = posted_at(entry)
        if at:
            posted.append({"draft_id": draft_id, "at": at, "title": entry.get("title") or "Untitled"})
    return {"posted": sorted(posted, key=lambda p: p["at"]), "daily_limit": 6}


def payment_calculator(query: dict, rules: dict | None = None) -> dict:
    """The calculator screen: Scotiabank's inputs, or the dealer's rules from price and year."""
    try:
        if (query.get("mode") or [""])[0] == "rules":
            year = _number(query, "year", 0)
            return {"estimate": payments.estimate(int(_number(query, "price")), int(year) or None, rules).to_dict()}
        return {"result": payments.calculate(
            _number(query, "price"), _number(query, "tax"), _number(query, "rate"), int(_number(query, "months")),
            _number(query, "down", 0), _number(query, "trade_in", 0), _number(query, "owing", 0))}
    except payments.PaymentError as exc:
        raise DraftError(str(exc)) from None


def set_payment(store: DraftStore, draft_id: str, data: dict, rules: dict | None = None) -> dict:
    """Owner switches the price tab, types the price, or asks for it to be recalculated (optionally from a new
    listing price). A tab switch recalculates from the confirmed price with the current rules."""
    draft = store.load(draft_id)
    if draft["status"] != "draft":
        raise DraftError("Tap Edit again before changing the price.")
    if "mode" in data:
        if data["mode"] not in payments.MODES:
            raise DraftError("Pick full price, weekly, bi-weekly or monthly.")
        draft["price_mode"] = data["mode"]
    if data.get("calculate") or "mode" in data:
        if data.get("price") not in (None, ""):
            price = payment_from_text(data["price"])
            fields = draft["extraction"]["fields"]
            fields["price"] = {"value": price, "status": "confirmed", "note": "set by owner"}
        payments.set_ad_price(draft, None)
        warnings = apply_payment_estimate(draft, rules)
        draft["warnings"] = [w for w in draft.get("warnings", []) if "price" not in w and "cash price" not in w] + warnings
        if not payments.ad_price(draft):
            raise DraftError("There is no confirmed price to calculate from. Enter the listing price.")
    else:
        payments.set_ad_price(draft, payment_from_text(data.get("payment")))
        draft["payment_source"] = "owner"
        draft["warnings"] = [w for w in draft.get("warnings", []) if "price was not calculated" not in w]
    for key in ("description", "generated_description"):
        draft[key] = set_payment_in_text(draft.get(key, ""), payments.ad_price(draft), payments.price_mode(draft))
    store.save(draft)
    return draft


def make_handler(app: App):
    class Handler(BaseHTTPRequestHandler):
        server_version = "CarAgent/1"

        def log_message(self, fmt, *args):  # keep the console quiet; errors still print
            pass

        # ---- helpers ----------------------------------------------------------
        def _send(self, status: int, body: bytes, content_type: str, extra: dict | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; img-src 'self' blob: data:; style-src 'self'; script-src 'self'")
            for key, value in (extra or {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, data, status: int = 200) -> None:
            self._send(status, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8",
                       {"Cache-Control": "no-store"})

        def _error(self, status: int, message: str) -> None:
            self._json({"error": message}, status)

        def _refuse(self, status: int, message: str) -> None:
            # Read a small unread body before refusing. Closing a socket with unread data makes Windows
            # reset the connection, and the client can lose the 403 itself.
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if 0 < length <= 65536:
                self.rfile.read(length)
            elif length:
                self.close_connection = True
            self._error(status, message)

        def _host_ok(self) -> bool:
            return bool(ALLOWED_HOST.match(self.headers.get("Host", "")))

        def _body(self) -> bytes:
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_UPLOAD_BYTES:
                raise DraftError("Upload is too large.")
            return self.rfile.read(length)

        def _json_body(self) -> dict:
            try:
                data = json.loads(self._body() or b"{}")
            except json.JSONDecodeError:
                raise DraftError("Bad request.") from None
            if not isinstance(data, dict):
                raise DraftError("Bad request.")
            return data

        def _file(self, path: Path, cache: str = "no-cache") -> None:
            if not path.is_file():
                return self._error(404, "Not found.")
            content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            if path.suffix == ".webmanifest":
                content_type = "application/manifest+json"
            self._send(200, path.read_bytes(), content_type, {"Cache-Control": cache})

        def _video_file(self, path):
            if not path.is_file():
                return self._error(404, 'Not found.')
            size = path.stat().st_size
            start, end, status = 0, size - 1, 200
            requested = self.headers.get('Range')
            if requested:
                match = re.fullmatch(r'bytes=(\d*)-(\d*)', requested)
                if not match or not any(match.groups()):
                    return self._send(416, b'', 'video/mp4', {'Content-Range': f'bytes */{size}'})
                first, last = match.groups()
                start = int(first) if first else max(0, size - int(last))
                end = min(int(last), size - 1) if first and last else size - 1
                if start > end or start >= size:
                    return self._send(416, b'', 'video/mp4', {'Content-Range': f'bytes */{size}'})
                status = 206
            self.send_response(status)
            self.send_header('Content-Type', mimetypes.guess_type(path.name)[0] or 'application/octet-stream')
            self.send_header('Content-Length', str(end - start + 1))
            self.send_header('Accept-Ranges', 'bytes')
            self.send_header('Cache-Control', 'private, no-cache')
            self.send_header('X-Content-Type-Options', 'nosniff')
            if status == 206:
                self.send_header('Content-Range', f'bytes {start}-{end}/{size}')
            self.end_headers()
            with path.open('rb') as source:
                source.seek(start)
                remaining = end - start + 1
                while remaining:
                    chunk = source.read(min(65536, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)

        # ---- routing ------------------------------------------------------------
        def do_GET(self):
            if not self._host_ok():
                return self._error(403, "Forbidden host.")
            path = urlparse(self.path).path
            try:
                if path == '/api/videos':
                    return self._json(app.videos.list())
                if path == '/api/video-options':
                    return self._json({'fields': video_builder.FIELDS, 'slots': video_builder.SLOTS,
                                       'looks': video_builder.LOOKS, 'default_look': app.videos.default_look(),
                                       'periods': video_builder.PERIODS, 'default_period': app.videos.default_period(),
                                       'sounds': video_voice.SOUNDS, 'default_sound': app.videos.default_sound()})
                if path == '/api/video-trash':
                    return self._json(app.videos.list_trash())
                match = re.fullmatch(r'/api/videos/([\w-]+)(?:/files/([\w.-]+))?', path)
                if match:
                    video_id, name = match.groups()
                    if name:
                        return self._video_file(app.videos.file(video_id, name))
                    video = app.videos.load(video_id)
                    return self._json(dict(video, fields=effective_fields(video), slots=effective_slots(video)))
                if path in ("/", "/index.html"):
                    return self._file(STATIC / "index.html")
                if path == "/sw.js":
                    return self._file(STATIC / "sw.js")
                match = re.fullmatch(r"/static/([A-Za-z0-9_.-]+)", path)
                if match:
                    return self._file(STATIC / match.group(1))
                if path == "/api/drafts":
                    return self._json([dict(d, progress=app.progress(d)) for d in app.store.list()])
                if path == "/api/stats":
                    return self._json(posted_stats(app.postings.all()))
                if path == "/api/payment-calculator":
                    return self._json(payment_calculator(parse_qs(urlparse(self.path).query),
                                                         payments.load_rules(app.config.data_dir)))
                if path == "/api/pricing":
                    return self._json({"rules": payments.load_rules(app.config.data_dir), "modes": payments.MODES})
                if path == "/api/trash":
                    return self._json(app.store.list_trash())
                match = re.fullmatch(r"/api/drafts/([\w-]+)", path)
                if match:
                    draft = app.store.load(match.group(1))
                    return self._json(dict(draft, progress=app.progress(draft)))
                match = re.fullmatch(r"/api/drafts/([\w-]+)/package", path)
                if match:
                    return self._json(app.handoff_state(app.store.load(match.group(1))))
                match = re.fullmatch(r"/api/drafts/([\w-]+)/(photos|polished|source)/([\w.-]+)", path)
                if match:
                    return self._file(app.store.file(*match.groups()), cache="private, max-age=3600")
                return self._error(404, "Not found.")
            except (DraftError, VideoError) as exc:
                return self._error(404, str(exc))
            except (OSError, ValueError) as exc:
                return self._error(500, str(exc))

        def do_POST(self):
            self._mutate("POST")

        def do_PUT(self):
            self._mutate("PUT")

        def do_DELETE(self):
            self._mutate("DELETE")

        def _mutate(self, method: str) -> None:
            if not self._host_ok():
                return self._refuse(403, "Forbidden host.")
            if self.headers.get(REQUIRED_HEADER) != "1":
                return self._refuse(403, "Missing app header.")
            path = urlparse(self.path).path
            try:
                if path.startswith('/api/video'):
                    return self._video_mutate(method, path)
                if method == "POST" and path == "/api/drafts":
                    return self._create()
                if method == "PUT" and path == "/api/pricing":
                    try:
                        rules = payments.save_rules(app.config.data_dir, self._json_body())
                    except payments.PaymentError as exc:
                        raise DraftError(str(exc)) from None
                    return self._json({"rules": rules, "modes": payments.MODES})
                if path == "/api/trash" and method == "DELETE":
                    return self._json({"deleted": app.store.purge_all()})
                match = re.fullmatch(r"/api/trash/([\w-]+)(?:/(restore))?", path)
                if match:
                    trash_id, trash_action = match.groups()
                    if method == "DELETE" and trash_action is None:
                        app.store.purge(trash_id)
                        return self._json({"deleted": trash_id})
                    if method == "POST" and trash_action == "restore":
                        return self._json(app.store.restore(trash_id))
                    return self._error(405, "Not allowed.")
                match = re.fullmatch(r"/api/drafts/([\w-]+)(?:/(approve|reject|reopen|facts|payment|vehicle|posting|resend|duplicate-override|photo-polish))?", path)
                if not match:
                    return self._error(404, "Not found.")
                draft_id, action = match.groups()
                if method == "DELETE" and action is None:
                    return self._json(app.store.delete(draft_id))
                if method == "POST" and action == "reopen":
                    app.videos.mark_ad_changed(draft_id)
                    draft = app.store.reopen(draft_id)
                    if draft.pop("duplicate_override", None):
                        app.store.save(draft)
                    return self._json(draft)
                if method == "PUT" and action is None:
                    data = self._json_body()
                    return self._json(app.store.update_text(draft_id, str(data.get("title", "")),
                                                            str(data.get("description", "")), data.get("photo_order")))
                if method == "POST" and action == "approve":
                    data = self._json_body()
                    if app.videos.exists(draft_id):
                        video = app.videos.load(draft_id)
                        if video['status'] == 'making' and video.get('ad_changed'):
                            raise VideoError('Wait for the current video to finish, then approve the changed ad.')
                    quick = "title" not in data and "description" not in data   # the list's one-tap Approve
                    draft = app.store.approve(draft_id, None if quick else str(data.get("title", "")),
                                              None if quick else str(data.get("description", "")),
                                              data.get("photo_order"))
                    if app.config.video_on_approve:
                        try:
                            app.video_from_ad(draft)
                        except (VideoError, video_builder.BuildError, OSError) as exc:
                            draft = dict(draft, video_error=str(exc))
                    try:  # the ad stays approved even if the Muse package cannot be written yet
                        app.handoff_state(app.store.load(draft_id), write=True)
                    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
                        draft = dict(draft, handoff_error=str(exc))
                    app.kick_inbox()   # straight to the Muse inbox when the video is ready
                    return self._json(draft)
                if method == "POST" and action == "photo-polish":
                    data = self._json_body()
                    return self._json(app.store.set_photo_polish(draft_id, str(data.get("name", "")), bool(data.get("use"))))
                if method == "POST" and action == "reject":
                    return self._json(app.store.reject(draft_id))
                if method == "POST" and action == "facts":
                    return self._correct_facts(draft_id, self._json_body())
                if method == "POST" and action == "payment":
                    return self._json(set_payment(app.store, draft_id, self._json_body(),
                                                  payments.load_rules(app.config.data_dir)))
                if method == "PUT" and action == "vehicle":
                    return self._vehicle(draft_id, self._json_body())
                if method == "POST" and action == "duplicate-override":
                    return self._duplicate_override(draft_id, self._json_body())
                if method == "POST" and action == "posting":
                    return self._posting(draft_id, self._json_body())
                if method == "POST" and action == "resend":
                    if not app.muse_inbox:
                        raise DraftError("The Muse inbox is off (MUSE_INBOX_DIR), so there is nothing to resend to.")
                    app.muse_inbox.resend(draft_id, str(self._json_body().get("note") or ""))
                    return self._json(app.handoff_state(app.store.load(draft_id)))
                return self._error(405, "Not allowed.")
            except (DraftError, VideoError, video_builder.BuildError, video_changes.ChangeError, handoff.HandoffError,
                    ValueError, TypeError) as exc:
                return self._error(400, str(exc))

        def _video_mutate(self, method, path):
            if path == '/api/video-options' and method == 'PUT':
                data = self._json_body()
                if 'look' in data:
                    app.videos.set_default_look(data.get('look'))
                if 'period' in data:
                    app.videos.set_default_period(data.get('period'))
                if 'sound' in data:
                    app.videos.set_default_sound(data.get('sound'))
                return self._json({'default_look': app.videos.default_look(), 'default_period': app.videos.default_period(),
                                   'default_sound': app.videos.default_sound()})
            match = re.fullmatch(r'/api/video-trash/([\w-]+)/restore', path)
            if match and method == 'POST':
                return self._json(app.videos.restore(match[1]))
            match = re.fullmatch(r'/api/videos/([\w-]+)(?:/(make|remake|suggest|decision|version|posted))?', path)
            if not match:
                return self._error(404, 'Not found.')
            video_id, action = match.groups()
            if method == 'DELETE' and action is None:
                return self._json(app.videos.delete(video_id))
            if method != 'POST':
                return self._error(405, 'Not allowed.')
            data = self._json_body()
            with app.videos.lock:
                if action == 'make':
                    return self._json(app.video_from_ad(app.store.load(video_id)), 202)
                video = app.videos.load(video_id)
                if action == 'posted':
                    if not isinstance(data.get('posted'), bool):
                        raise VideoError('Choose posted or not posted.')
                    return self._json(app.videos.set_posted(video_id, data['posted']))
                if action == 'version':
                    return self._json(app.videos.restore_version(video_id, int(data.get('number', 0))))
                if action == 'remake':
                    for key in ('fields', 'slots'):
                        if key in data and not isinstance(data[key], dict):
                            raise VideoError('Invalid edits.')
                    app.videos.update(video_id, data.get('fields'), data.get('slots'), data.get('look'))
                    video = app.videos.start_making(video_id)
                    app.queue_video(video_id)
                    return self._json(video, 202)
                if action == 'suggest':
                    if video['status'] == 'making':
                        raise VideoError('Wait for the video to finish.')
                    result = app.with_model(video_changes.suggest, app.client, video, data.get('request'), app.log).to_dict()
                    app.videos.add_request(video_id, dict(result, decision='pending'))
                    return self._json(result)
                if action == 'decision':
                    entry = next((r for r in video.get('requests', []) if r.get('run_id') == data.get('run_id')), None)
                    if not entry or entry.get('decision') != 'pending':
                        raise VideoError('This suggestion is no longer pending.')
                    decision = data.get('decision')
                    if decision not in ('approved', 'rejected'):
                        raise VideoError('Apply or dismiss the suggestion.')
                    if decision == 'approved':
                        current_values = {**effective_fields(video), **effective_slots(video), 'look': video['look']}
                        if any(current_values.get(c['field']) != c['old'] for c in entry['changes']):
                            raise VideoError('The video changed. Ask for the change again.')
                        edits = {c['field']: c['new'] for c in entry['changes']}
                        app.videos.update(video_id, {k: v for k, v in edits.items() if k in video_builder.FIELD_KEYS},
                                          {k: v for k, v in edits.items() if k in video_builder.SLOT_KEYS}, edits.get('look'))
                    video = app.videos.load(video_id)
                    for request in video['requests']:
                        if request.get('run_id') == entry['run_id']:
                            request['decision'] = decision
                    app.videos.save(video)
                    app.log.log_approval(entry['run_id'], decision, reviewer='owner')
                    if decision == 'approved':
                        video = app.videos.start_making(video_id)
                        app.queue_video(video_id)
                    return self._json(video)
            return self._error(405, 'Not allowed.')

        def _create(self) -> None:
            content_type = self.headers.get("Content-Type", "")
            if not content_type.startswith("multipart/form-data"):
                return self._error(400, "Expected a form upload.")
            fields, files = parse_multipart(content_type, self._body())
            photos = files.get("photos", [])
            screenshots = files.get("screenshot", [])
            if len(photos) > MAX_PHOTOS:
                raise DraftError(f"Up to {MAX_PHOTOS} photos per listing.")
            if len(screenshots) != 1:
                raise DraftError("Add one listing screenshot.")
            typed = (fields.get("payment") or "").strip()
            draft = app.store.create(photos, screenshots[0], payment_from_text(typed) if typed else None)
            app.jobs.submit(app.process, draft["id"])
            return self._json({"id": draft["id"], "status": draft["status"]}, 202)

        def _vehicle(self, draft_id: str, data: dict) -> None:
            """Owner sets package-only details (VIN, stock, fuel, condition, location). The ad text is not touched."""
            draft = app.store.load(draft_id)
            if draft["status"] not in ("draft", "approved"):
                raise DraftError("This ad cannot be changed now.")
            entry = app.postings.get(draft_id) or {}
            if entry.get("status") not in (None, "ready"):
                raise DraftError("This listing was already sent to Muse. Its details are locked.")
            draft["vehicle"] = {**(draft.get("vehicle") or {}), **handoff.clean_vehicle_update(data)}
            app.store.save(draft)
            return self._json(app.handoff_state(draft, write=True))

        def _duplicate_override(self, draft_id: str, data: dict) -> None:
            """The owner says the possible duplicate is a different car or listing. Only they can make that call."""
            draft = app.store.load(draft_id)
            if draft["status"] != "approved":
                raise DraftError("Approve the ad first.")
            if data.get("replace"):     # the same car again: Muse deletes the live listing, then posts this one
                draft["duplicate_override"] = handoff.replacement_override(draft, app.config, app.postings)
                app.store.save(draft)
                app.kick_inbox()
                return self._json(app.handoff_state(draft, write=True))
            reason = str(data.get("reason") or "").strip()
            if not reason:
                raise DraftError("Say why this is not a duplicate.")
            draft["duplicate_override"] = {"reason": reason[:300], "at": handoff._now()}
            app.store.save(draft)
            return self._json(app.handoff_state(draft, write=True))

        def _posting(self, draft_id: str, data: dict) -> None:
            draft = app.store.load(draft_id)
            info = app.handoff_state(draft)
            if data.get("status") == "sent" and not (draft["status"] == "approved" and info["ready"]):
                raise DraftError("The package is not ready to send to Muse yet.")
            handoff.record(draft, app.postings, data, vin=info["package"]["vin"])
            return self._json(app.handoff_state(draft, write=True))

        def _correct_facts(self, draft_id: str, data: dict) -> None:
            """Owner confirms or corrects fields; they become 'confirmed' and the text is rewritten."""
            draft = app.store.load(draft_id)
            if draft["status"] != "draft" or not draft.get("extraction"):
                raise DraftError("This draft cannot be changed now.")
            fields = draft["extraction"]["fields"]
            facts = data.get("facts", {})
            confirm = data.get("confirm", [])
            if not isinstance(facts, dict) or not isinstance(confirm, list):
                raise DraftError("Bad fact update.")
            for name in EDITABLE_FACTS:
                field = fields.get(name, {})
                original = field.get("value")
                original_text = str(original).strip() if original is not None else ""
                explicitly_confirmed = name in confirm and field.get("status") == "uncertain"
                if name not in facts and not explicitly_confirmed:
                    continue
                value = facts.get(name, original)
                text = str(value).strip() if value is not None else ""
                if text == original_text and not explicitly_confirmed:
                    continue
                if name in ("year", "kilometres") and text:
                    digits = re.sub(r"[^\d]", "", text)
                    if not digits:
                        raise DraftError(f"{name.capitalize()} must be a number.")
                    text = int(digits)
                    if text == original and not explicitly_confirmed:
                        continue
                fields[name] = ({"value": text, "status": "confirmed", "note": "set by owner"} if text != ""
                                else {"value": None, "status": "missing", "note": "removed by owner"})
            draft["status"] = "processing"
            draft["warnings"] = [w for w in draft["warnings"] if "uncertain" not in w and "not found" not in w]
            app.store.save(draft)
            app.jobs.submit(app.with_model, app.regenerate, draft_id)
            return self._json({"id": draft_id, "status": "processing"}, 202)

    return Handler


def serve(config: Config | None = None) -> None:
    config = config or load_config()
    if config.app_host not in ("127.0.0.1", "localhost", "::1"):
        raise SystemExit(f"Refusing to bind to {config.app_host}: use 127.0.0.1 and Tailscale Serve.")
    app = App(config)
    if app.muse_inbox:
        app.muse_inbox.start()
        print(f"Muse inbox on: {app.muse_inbox.inbox}")
    server = ThreadingHTTPServer((config.app_host, config.app_port), make_handler(app))
    print(f"Car posting app on http://{config.app_host}:{config.app_port}  (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    serve()
