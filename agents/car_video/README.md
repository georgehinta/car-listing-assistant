# Car Video Agent

Makes a 24-second vertical draft video from an approved car ad. The app queues it after Approve;
the owner downloads and posts it manually. See [the spec](../../docs/agents/car-video.md).

The Videos section provides four looks, editable wording and photo slots, a preview of model-suggested
changes, retained versions, posted status and Recently deleted. A failed render keeps the previous
playable version. Reopening the ad marks its video as changed; re-approval refreshes the source while
keeping video overrides. Clearing an override back to the source value resumes following the ad.

Requires the already approved Node.js, cached `hyperframes@0.9.70`, and FFmpeg. No Python dependency
is added. `npx --offline` prevents the app from installing packages. Set `VIDEO_NODE` and `VIDEO_FFMPEG`
in the private `.env` if these executables are not on PATH. Node is also discovered in the standard
per-user Windows installation directory. `VIDEO_HYPERFRAMES` defaults to `hyperframes@0.9.70`;
`VIDEO_ON_APPROVE` defaults to true. Missing tools produce a retryable error in Videos.

Run the existing app normally, or make a video for an already approved ad:

```powershell
python -m agents.car_video.agent DRAFT_ID
```

The CLI uses the same DATA_DIR and configuration as the app. For a separate branch test, use a
separate DATA_DIR and APP_PORT; do not point two app instances at the same store. To bring an older
approved ad into Videos, open it and tap **Make video from approved ad**. The new entry is
generated from the approved ad with this reusable template.

Videos, photo snapshots, versions and render work live under `DATA_DIR/videos/`; soft-deleted videos
live under `DATA_DIR/video_trash/`. Every version is retained; no automatic media pruning. Model runs
and apply/dismiss decisions use the shared JSONL run log. Deterministic renders log template version,
timings and outcomes. Restarting the app requeues interrupted renders.

```powershell
python -m unittest discover -s tests -v
python -m benchmarks.video_change_requests
```

The change helper uses qwen3:8b, a 300-character request limit and an 800-token output cap, with the
shared input budget. `schema.json` describes its structured response; Python checks the structure,
field names and permitted values before showing any changes. Human review remains necessary for
the meaning and accuracy of claims. Music, duration changes and new layouts are outside this template.

The renderer performs HyperFrames layout checks, creates H.264/yuv420p with faststart, and generates
a poster. Warnings hold the result at **check**, not **ready**. The HTTP endpoint supports byte ranges
for Safari. Save/share depends on the phone browser's Web Share support; Download is the fallback.

## Sound

Every video has voice and music unless the owner changes the default on the Videos page (voice and music,
music only, or no sound). `voice.py` writes the script from the video's own wording: a short opener, then
each on-screen fact as a person would say it (AWD is "all-wheel drive", $200 is "two hundred dollars",
OAC is "on approved credit"). Each line plays over its own scene, with no overlaps, and ends by 23.8 s.
If the script runs long, it speeds up to 1.15× with the opener, or to 1.3× without it, before any fact is
left out. The voice is Kokoro af_heart, run locally through `hyperframes tts`. The music is a CC0 trap beat
committed in the template. Licences are in `docs/open-source-reuse-audit.md`, section 7. If the voice
fails, the video is still made with music only, and the version records why.

## Moving background

Since 2026-11-25 the photos move as if filmed (`motion.py`). Each photo gets a depth map
(Depth Anything V2 Small, on the CPU), and Blender moves a camera slowly over it in 3D. A wide photo keeps its full width across
the middle of the screen, so the whole car stays in view, over a blurred, darker copy of itself. The ten
shots dissolve into each other at the scene changes (`motion.SHOTS`; slots 8 and 12 are not used
in this mode). The template renders separately with a transparent background and its photo windows
hidden, so the wording, price, band and sound are unchanged; FFmpeg lays it over the shots. Every
pixel is the real photo, and nothing is invented. A Civic took about 4 minutes in all
(Blender about 105 s).

`VIDEO_MOTION` (default true), `VIDEO_BLENDER` and `VIDEO_DEPTH_MODEL` are in `.env.example`. Missing
Blender or a missing model gives the still-photo video. A motion failure also gives the still-photo
video, and the version's `motion.problem` says why.

**Owner's voice.** With `VIDEO_VOICE_PYTHON` set (the separate Chatterbox environment) and the owner's
12 s recording at `DATA_DIR/voice/owner_ref.wav` (or `VIDEO_VOICE_SAMPLE`), `owner_voice.py` says the
generated script in the owner's own voice (Chatterbox, MIT, local GPU). Nobody records lines per car.
Each line gets up to 8 takes, and local Whisper keeps the first word-perfect one. If any line scores
below 0.9, or the run fails, the standard Kokoro voice is used and the version's `sound.voice_problem`
says why. A 7-line ad took about 2 minutes on an RTX 3070.

The full price on a payment video is a small tag in the bottom-right corner while the payment scene is up
(`#price-tag` in `index.html`, inside the Reels/TikTok safe zone). It is never spoken.

