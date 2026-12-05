"""Run HyperFrames and FFmpeg for one video: layout check, render, phone copy and poster frame.

HyperFrames 0.9.70 (Apache-2.0) runs through Node's npx, pinned to one version; FFmpeg makes the
phone copy (H.264, `+faststart` so iPhone Safari can start playing before the file has loaded)
and the poster image. Nothing here talks to the network once the npx cache holds the CLI, and
HyperFrames' usage reporting is switched off for every call.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

HYPERFRAMES = "hyperframes@0.9.70"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)   # no console flash on Windows; 0 elsewhere
CHECK_TIMEOUT = 300
RENDER_TIMEOUT = 900
FFMPEG_TIMEOUT = 300
TTS_TIMEOUT = 300
BLENDER_TIMEOUT = 1200
OWNER_VOICE_TIMEOUT = 1200
OWNER_VOICE_SCRIPT = Path(__file__).with_name("owner_voice.py")
# Check findings that hold a video back for the owner's review. Other sections (motion, craft) are advice.
CHECK_SECTIONS = ("lint", "runtime", "layout", "contrast")


class RenderError(RuntimeError):
    """A tool is missing or a step failed. The message is safe to show the owner."""


@dataclass
class Tools:
    node: Path
    npx_cli: Path
    ffmpeg: Path
    hyperframes: str = HYPERFRAMES
    blender: Path | None = None       # with depth_model: the moving background (motion.py); else still photos
    depth_model: Path | None = None
    voice_python: Path | None = None  # with voice_sample: the owner's own voice (owner_voice.py); else Kokoro
    voice_sample: Path | None = None


@dataclass
class CheckResult:
    ok: bool
    problems: list[str] = field(default_factory=list)


def _first(*candidates: str | Path | None) -> Path | None:
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return Path(candidate)
    return None


def find_tools(node: str = "", ffmpeg: str = "", hyperframes: str = HYPERFRAMES,
               environ: dict | None = None) -> Tools:
    """Locate node, npm's npx-cli.js and ffmpeg: the configured paths first, then PATH."""
    environ = os.environ if environ is None else environ
    local = Path(environ.get("LOCALAPPDATA", "")) / "Programs" / "nodejs" / "node.exe"
    node_path = _first(node, shutil.which("node"), local if environ.get("LOCALAPPDATA") else None)
    if not node_path:
        raise RenderError("Node.js was not found. Set VIDEO_NODE in .env to node.exe.")
    npx_cli = node_path.parent / "node_modules" / "npm" / "bin" / "npx-cli.js"
    if not npx_cli.is_file():
        raise RenderError(f"npm's npx-cli.js was not found next to {node_path}.")
    winget = Path(environ.get('LOCALAPPDATA', '')) / 'Microsoft' / 'WinGet' / 'Packages'
    installed = sorted(winget.glob('Gyan.FFmpeg_*/ffmpeg-*/bin/ffmpeg.exe')) if environ.get('LOCALAPPDATA') else []
    ffmpeg_path = _first(ffmpeg, shutil.which("ffmpeg"), *reversed(installed))
    if not ffmpeg_path:
        raise RenderError("FFmpeg was not found. Set VIDEO_FFMPEG in .env to ffmpeg.exe.")
    return Tools(node=node_path, npx_cli=npx_cli, ffmpeg=ffmpeg_path, hyperframes=hyperframes)


Runner = Callable[..., subprocess.CompletedProcess]


class Renderer:
    """Wraps the command lines. `runner` is subprocess.run, replaceable in tests."""

    def __init__(self, tools: Tools, runner: Runner = subprocess.run):
        self.tools = tools
        self.runner = runner

    def _env(self, check: bool = False) -> dict:
        env = dict(os.environ)
        env.update(
            HYPERFRAMES_NO_TELEMETRY="1", HYPERFRAMES_SKIP_SKILLS="1", HYPERFRAMES_NO_UPDATE_CHECK="1",
            npm_config_update_notifier="false", npm_config_fund="false", npm_config_audit="false",
        )
        # The local voice (Kokoro) runs in this Python, which has kokoro-onnx and soundfile installed.
        env.setdefault("HYPERFRAMES_PYTHON", sys.executable)
        if check:
            env["CI"] = "1"   # otherwise `check` leaves a warm Chrome server running for 5 minutes
        folders = [str(self.tools.node.parent), str(self.tools.ffmpeg.parent)]
        env["PATH"] = os.pathsep.join(folders + [env.get("PATH", "")])
        return env

    def _hyperframes(self, args: list[str], project: Path, timeout: int, check: bool = False) -> subprocess.CompletedProcess:
        command = [str(self.tools.node), str(self.tools.npx_cli), "--offline", "--yes", self.tools.hyperframes, *args]
        try:
            return self.runner(command, cwd=project, env=self._env(check), capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=timeout, creationflags=NO_WINDOW)
        except subprocess.TimeoutExpired:
            raise RenderError(f"HyperFrames {args[0]} took longer than {timeout // 60} minutes.") from None
        except OSError as exc:
            raise RenderError(f"HyperFrames could not start: {exc}") from None

    def _ffmpeg(self, args: list[str]) -> None:
        try:
            result = self.runner([str(self.tools.ffmpeg), "-v", "error", "-y", *args], capture_output=True, text=True,
                                 encoding="utf-8", errors="replace", timeout=FFMPEG_TIMEOUT, creationflags=NO_WINDOW)
        except subprocess.TimeoutExpired:
            raise RenderError("FFmpeg took too long.") from None
        except OSError as exc:
            raise RenderError(f"FFmpeg could not start: {exc}") from None
        if result.returncode != 0:
            raise RenderError(f"FFmpeg failed: {_last_line(result)}")

    def check(self, project: Path) -> CheckResult:
        """HyperFrames' own check. Errors, and layout, lint, runtime or contrast warnings, become problems."""
        result = self._hyperframes(["check", ".", "--json"], project, CHECK_TIMEOUT, check=True)
        start = result.stdout.find("{")
        try:
            report = json.loads(result.stdout[start:]) if start >= 0 else None
        except ValueError:
            report = None
        if not isinstance(report, dict):
            raise RenderError(f"HyperFrames check gave no report: {_last_line(result)}")
        problems = []
        for section in CHECK_SECTIONS:
            for finding in (report.get(section) or {}).get("findings") or []:
                if finding.get("severity") in ("error", "warning"):
                    message = str(finding.get("message") or finding.get("code") or "problem").strip()
                    if message not in problems:
                        problems.append(message[:300])
        return CheckResult(ok=result.returncode == 0 and bool(report.get("ok")) and not problems, problems=problems[:10])

    def render(self, project: Path, master: Path) -> None:
        result = self._hyperframes(["render", ".", "-o", str(master), "--quality", "delivery", "--quiet"],
                                   project, RENDER_TIMEOUT)
        if result.returncode != 0 or not master.is_file() or master.stat().st_size == 0:
            raise RenderError(f"HyperFrames render failed: {_last_line(result)}")

    def render_overlay(self, project: Path, overlay: Path) -> None:
        """The template with a transparent background: ProRes 4444 keeps the alpha channel."""
        result = self._hyperframes(["render", ".", "-o", str(overlay), "--format", "mov", "--quality", "delivery",
                                    "--quiet"], project, RENDER_TIMEOUT)
        if result.returncode != 0 or not overlay.is_file() or overlay.stat().st_size == 0:
            raise RenderError(f"HyperFrames overlay render failed: {_last_line(result)}")

    def blender_shots(self, script: Path, job: Path) -> None:
        if not self.tools.blender:
            raise RenderError("Blender was not found. Set VIDEO_BLENDER in .env to blender.exe.")
        command = [str(self.tools.blender), "-b", "--factory-startup", "--python", str(script), "--", str(job)]
        try:
            result = self.runner(command, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                 timeout=BLENDER_TIMEOUT, creationflags=NO_WINDOW)
        except subprocess.TimeoutExpired:
            raise RenderError(f"Blender took longer than {BLENDER_TIMEOUT // 60} minutes.") from None
        except OSError as exc:
            raise RenderError(f"Blender could not start: {exc}") from None
        if result.returncode != 0 or "Traceback" in (result.stdout or "") + (result.stderr or ""):
            raise RenderError(f"Blender failed: {_last_line(result)}")

    def composite(self, shots: list[Path], overlay: Path, filter_graph: str, out: Path) -> None:
        """Dissolve the shots, lay the overlay on top and keep the overlay's sound (if any)."""
        inputs = [arg for shot in shots for arg in ("-i", str(shot))]
        self._ffmpeg([*inputs, "-i", str(overlay), "-filter_complex", filter_graph, "-map", "[v]",
                      "-map", f"{len(shots)}:a?", "-c:v", "libx264", "-preset", "medium", "-crf", "16",
                      "-c:a", "aac", "-b:a", "192k", str(out)])

    def phone_copy(self, master: Path, out: Path) -> None:
        """H.264 at CRF 20 and AAC sound, with the index at the front, about 20-24 MB for 24 s."""
        self._ffmpeg(["-i", str(master), "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p",
                      "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(out)])

    def tts(self, text: str, out: Path, voice: str, speed: float) -> None:
        """Say `text` with a local Kokoro voice into a WAV file (HyperFrames' tts command; no service)."""
        result = self._hyperframes(["tts", text, "--voice", voice, "--speed", f"{speed:g}", "--output", str(out)],
                                   out.parent, TTS_TIMEOUT)
        if result.returncode != 0 or not out.is_file() or out.stat().st_size == 0:
            raise RenderError(f"The voice could not be made: {_last_line(result)}")

    def owner_voice(self, texts: list[str], outs: list[Path], takes: int = 8) -> list[dict]:
        """Say every line in the owner's voice in one run (the model loads once). Returns owner_voice.py's
        check per line: {"out", "exact", "score", "heard"}."""
        if not (self.tools.voice_python and self.tools.voice_sample):
            raise RenderError("The owner's voice is not set up (VIDEO_VOICE_PYTHON, VIDEO_VOICE_SAMPLE).")
        job = outs[0].parent / "owner-voice-job.json"
        job.write_text(json.dumps({"sample": str(self.tools.voice_sample), "takes": takes,
                                   "lines": [{"text": t, "out": str(o)} for t, o in zip(texts, outs)]}),
                       encoding="utf-8")
        try:
            result = self.runner([str(self.tools.voice_python), str(OWNER_VOICE_SCRIPT), str(job)],
                                 capture_output=True, text=True, encoding="utf-8", errors="replace",
                                 timeout=OWNER_VOICE_TIMEOUT, creationflags=NO_WINDOW)
        except subprocess.TimeoutExpired:
            raise RenderError(f"The owner's voice took longer than {OWNER_VOICE_TIMEOUT // 60} minutes.") from None
        except OSError as exc:
            raise RenderError(f"The owner's voice could not start: {exc}") from None
        lines = [line for line in (result.stdout or "").splitlines() if line.startswith('{"lines"')]
        if result.returncode != 0 or not lines:
            raise RenderError(f"The owner's voice failed: {_last_line(result)}")
        checks = json.loads(lines[-1])["lines"]
        if len(checks) != len(outs) or not all(o.is_file() and o.stat().st_size for o in outs):
            raise RenderError("The owner's voice left a line out.")
        return checks

    def retime(self, source: Path, out: Path, tempo: float) -> None:
        """Speed speech up without changing its pitch."""
        self._ffmpeg(["-i", str(source), "-filter:a", f"atempo={tempo:g}", str(out)])

    def poster(self, video: Path, out: Path, at: float = 1.2) -> None:
        self._ffmpeg(["-ss", f"{at:.2f}", "-i", str(video), "-frames:v", "1", "-vf", "scale=540:-2", "-q:v", "3",
                      str(out)])


def _last_line(result: subprocess.CompletedProcess) -> str:
    lines = [line for line in ((result.stderr or "") + "\n" + (result.stdout or "")).splitlines() if line.strip()]
    return (lines[-1] if lines else f"exit code {result.returncode}")[:300]


def timed(step: Callable[[], object]) -> float:
    started = time.perf_counter()
    step()
    return round(time.perf_counter() - started, 1)
