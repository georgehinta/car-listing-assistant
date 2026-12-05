"""Car Video Agent: make a 24-second vertical video (1080x1920) from an approved car ad.

    python -m agents.car_video.agent DRAFT_ID [--look showroom|red_white|luxury|electric]

The car app calls `make_video` from its job queue after the owner taps Approve, and again for every
"Re-make video". Each run assembles the template with the ad's wording and photos, runs HyperFrames'
check, renders, and keeps a phone copy and a poster frame as a new version. Nothing is posted:
the owner saves the video to the phone and posts it by hand.
"""

from __future__ import annotations

import argparse
import shutil
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from agents.car_video import builder, motion, voice
from agents.car_video.render import Renderer, RenderError, find_tools
from agents.car_video.store import VideoError, VideoStore, effective_fields, effective_slots
from services.config import Config, load_config
from services.run_log import RunLog

AGENT = "car_video"


def contact_of(config: Config) -> dict:
    return {"name": config.contact_name, "phone": config.contact_phone, "hours": config.contact_hours}


def renderer_for(config: Config) -> Renderer:
    tools = find_tools(config.video_node, config.video_ffmpeg, config.video_hyperframes)
    if config.video_motion:
        tools.blender = motion.find_blender(config.video_blender)
        tools.depth_model = motion.find_depth_model(config.video_depth_model)
    sample = Path(config.video_voice_sample) if config.video_voice_sample else config.data_dir / "voice" / "owner_ref.wav"
    if config.video_voice_python and Path(config.video_voice_python).is_file() and sample.is_file():
        tools.voice_python, tools.voice_sample = Path(config.video_voice_python), sample
    return Renderer(tools)


def render_motion(renderer: Renderer, work: Path, master: Path, timings: dict) -> None:
    """The moving-background video: depth maps, Blender shots, transparent overlay, then one composite."""
    started = time.perf_counter()
    shots_dir = work / "motion"
    slots = sorted({slot for slot, _, _, _ in motion.SHOTS})
    photos = [work / "assets" / "photos" / f"{slot}.jpg" for slot in slots]
    maps = motion.depth_maps(photos, shots_dir, renderer.tools.depth_model)
    job = motion.shot_job(work, dict(zip(slots, maps)), dict(zip(slots, motion.photo_sizes(photos))), shots_dir)
    timings["depth_s"] = round(time.perf_counter() - started, 1)
    started = time.perf_counter()
    renderer.blender_shots(motion.SCRIPT, motion.write_job(job, shots_dir / "job.json"))
    timings["shots_s"] = round(time.perf_counter() - started, 1)
    started = time.perf_counter()
    motion.overlay_project(work)
    overlay = work / "overlay.mov"
    renderer.render_overlay(work, overlay)
    timings["render_s"] = round(time.perf_counter() - started, 1)
    started = time.perf_counter()
    shots = [Path(shot["out"]) for shot in job["shots"]]
    renderer.composite(shots, overlay, motion.composite_filter([shot["height"] for shot in job["shots"]]), master)
    timings["composite_s"] = round(time.perf_counter() - started, 1)


def make_video(store: VideoStore, video_id: str, renderer_factory: Callable[[], Renderer]) -> dict:
    """Render the video's current wording, photos and look as a new version. Never raises."""
    try:
        video = store.load(video_id)
        folder = store.path(video_id)
    except VideoError:
        return {}   # deleted while it waited in the queue
    number = store.next_number(video)
    work = folder / "work" / f"v{number}"
    versions = folder / "versions"
    timings: dict[str, float] = {}
    log = RunLog(store.root.parent / 'runs')
    try:
        renderer = renderer_factory()
        fields, slots = effective_fields(video), effective_slots(video)
        started = time.perf_counter()
        builder.assemble(work, fields, slots, video["look"], folder / "photos")
        timings["assemble_s"] = round(time.perf_counter() - started, 1)
        started = time.perf_counter()
        try:
            sound = voice.add_sound(work, fields, store.default_sound(), renderer)
        except Exception as exc:   # the voice failing must not cost the video: keep the music, say why
            sound = dict(voice.add_sound(work, fields, "music", renderer), problem=f"No voice: {exc}"[:300])
        timings["sound_s"] = round(time.perf_counter() - started, 1)
        started = time.perf_counter()
        check = renderer.check(work)
        timings["check_s"] = round(time.perf_counter() - started, 1)

        master = work / "master.mp4"
        moving = {"used": False}
        if renderer.tools.blender and renderer.tools.depth_model:
            try:
                render_motion(renderer, work, master, timings)
                moving = {"used": True}
            except Exception as exc:   # the moving background failing must not cost the video
                moving = {"used": False, "problem": f"Still photos: {exc}"[:300]}
                motion.restore_project(work)
        if not moving["used"]:
            started = time.perf_counter()
            renderer.render(work, master)
            timings["render_s"] = round(time.perf_counter() - started, 1)

        started = time.perf_counter()
        versions.mkdir(parents=True, exist_ok=True)
        out = versions / f"v{number}.mp4"
        renderer.phone_copy(master, out)
        renderer.poster(out, versions / f"v{number}.jpg")
        timings["encode_s"] = round(time.perf_counter() - started, 1)
        result = store.finish(video_id, {
            "number": number, "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "look": video["look"], "fields": fields, "slots": slots, "template": builder.TEMPLATE_VERSION,
            "check": {"ok": check.ok, "problems": check.problems}, "timings": timings, "sound": sound, "motion": moving,
            "size": out.stat().st_size,
        })
        log.log_run(agent=AGENT, prompt_version=builder.TEMPLATE_VERSION, model='deterministic-template',
                    approval='approved', status='ok' if check.ok else 'check',
                    extra={'video': video_id, 'version': number, 'timings': timings, 'prompt_tokens': 0, 'output_tokens': 0})
        return result
    except Exception as exc:
        log.log_run(agent=AGENT, prompt_version=builder.TEMPLATE_VERSION, model='deterministic-template',
                    approval='approved', status='error', error=str(exc), extra={'video': video_id, 'timings': timings})
        for suffix in (".mp4", ".jpg"):
            (versions / f"v{number}{suffix}").unlink(missing_ok=True)
        try:
            return store.fail(video_id, f"The video could not be made: {exc}")
        except VideoError:
            return {}
    finally:
        shutil.rmtree(work, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    from agents.automotive_sales.drafts import DraftError, DraftStore

    parser = argparse.ArgumentParser(description="Make the video for an approved car ad.")
    parser.add_argument("draft_id")
    parser.add_argument("--look", choices=sorted(builder.LOOKS))
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")

    config = load_config()
    drafts = DraftStore(config.data_dir, config.output_dir)
    store = VideoStore(config.data_dir)
    try:
        draft = drafts.load(args.draft_id)
    except DraftError as exc:
        print(f"! {exc}")
        return 1
    if draft["status"] != "approved":
        print("! Approve the ad first: videos use only approved wording.")
        return 1
    try:
        video = store.from_draft(draft, drafts.path(args.draft_id), contact_of(config))
        if args.look:
            video["look"] = args.look
            store.save(video)
    except (VideoError, builder.BuildError) as exc:
        print(f"! {exc}")
        return 1
    video = make_video(store, video["id"], lambda: renderer_for(config))
    current = store.current_version(video)
    print(f"Video {video['id']}: {video['status']}  {video.get('message') or ''}")
    if current:
        print(f"  version {current['number']}: {store.path(video['id']) / 'versions' / ('v%d.mp4' % current['number'])}")
        print(f"  timings {current['timings']}  size {current['size'] / 1e6:.1f} MB")
        for problem in current["check"]["problems"]:
            print(f"  ! {problem}")
    return 0 if video["status"] in ("ready", "check") else 1


if __name__ == "__main__":
    raise SystemExit(main())
