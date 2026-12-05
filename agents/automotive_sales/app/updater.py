"""Keep the phone's car app on the latest `main`.

The "AI-HQ Car App Update" task (`scripts/register_car_app_update.ps1`) runs this every 15 minutes in the
main checkout, the folder the app runs from. Each run does at most one of these:

- **Pause:** if `data/car_app/STOP` exists, it does nothing. Its own file, so the Development Manager's
  `data/manager/STOP` no longer pauses app updates (owner, 2026-11-26).
- **Update:** when `origin/main` has new commits, it fast-forwards the checkout. It does this only when the
  folder is on `main`, with no uncommitted changes to tracked files and no local commits. It never stashes,
  resets or merges. It waits while a listing is being generated or someone has the app open. Then it
  checks that the new code imports and restarts the app if app code changed.
- **Start:** if the app is not running, it starts it through the "AI-HQ Car App" task.

Each run appends one line to `logs/car_app_update.log`. Problems reach the owner's ntfy topic
(`MANAGER_NTFY_SERVER` / `MANAGER_NTFY_TOPIC` in `.env`) once per commit.
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Mapping, Protocol

from agents.automotive_sales.drafts import DraftStore
from services.notify import Notifier
from services.config import ROOT, load_config, parse_env_file

APP_MODULE = "agents.automotive_sales.app.server"
APP_TASK = "AI-HQ Car App"
# Code the running app has loaded; a change here needs a restart. Static files are read from disk per request.
RESTART_PATHS = ("agents/automotive_sales/", "services/")
STALE_PROCESSING = timedelta(minutes=30)   # a draft stuck in "processing" longer than this stops blocking updates
HEALTHY = {"up_to_date", "updated", "restarted", "started"}
LOG_PATH = Path("logs") / "car_app_update.log"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)   # no console flash on Windows; 0 elsewhere


class UpdateError(RuntimeError):
    """A git or process step failed. The message is safe to log and send."""


@dataclass
class Probe:
    pid: int | None = None   # process listening on the app port, if any
    command: str = ""        # that process's command line
    connections: int = 0     # established connections: someone has the app open


@dataclass
class Result:
    action: str               # paused | offline | up_to_date | waiting | skipped | updated | restarted | started | failed
    detail: str
    alert: str | None = None  # key for one owner notification; None for routine outcomes


class Host(Protocol):
    def probe(self) -> Probe: ...
    def stop(self, pid: int) -> None: ...
    def start(self) -> None: ...
    def healthy(self) -> bool: ...
    def import_error(self) -> str | None: ...


class Git:
    """The few git commands the updater needs, run in the app's checkout."""

    def __init__(self, repo: Path):
        self.repo = repo

    def run(self, *args: str, check: bool = True) -> subprocess.CompletedProcess:
        result = subprocess.run(["git", *args], cwd=self.repo, capture_output=True, text=True, timeout=120,
                                creationflags=NO_WINDOW)
        if check and result.returncode != 0:
            lines = (result.stderr or result.stdout).strip().splitlines()
            raise UpdateError(f"git {args[0]} failed: {lines[-1] if lines else result.returncode}"[:300])
        return result

    def fetch(self) -> str | None:
        """Refresh origin/main. Returns the error instead of raising, so an offline PC still starts the app."""
        try:
            self.run("fetch", "--quiet", "origin", "+refs/heads/main:refs/remotes/origin/main")
        except (UpdateError, subprocess.TimeoutExpired) as exc:
            return str(exc)
        return None

    def rev(self, ref: str) -> str | None:
        return self.run("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", check=False).stdout.strip() or None

    def blocker(self) -> str | None:
        """Why the checkout must not be fast-forwarded, or None when it is safe."""
        branch = self.run("rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
        if branch != "main":
            return "the folder is on a detached commit" if branch == "HEAD" else f"the folder is on {branch}, not main"
        if self.run("status", "--porcelain", "--untracked-files=no").stdout.strip():
            return "the folder has uncommitted changes"
        if self.run("merge-base", "--is-ancestor", "HEAD", "origin/main", check=False).returncode != 0:
            return "main has local commits that are not on GitHub"
        return None

    def changed(self, old: str, new: str) -> list[str]:
        return [p for p in self.run("diff", "--name-only", old, new).stdout.splitlines() if p]

    def fast_forward(self) -> None:
        self.run("merge", "--ff-only", "--quiet", "origin/main")


# ---- one run ----------------------------------------------------------------------------------------------

def run_once(git: Git, host: Host, data_dir: Path, output_dir: Path, now: datetime) -> Result:
    if (data_dir / "car_app" / "STOP").exists():
        return Result("paused", "data/car_app/STOP exists")
    probe = host.probe()
    if probe.pid is not None and APP_MODULE not in probe.command:
        return Result("failed", f"the app's port is held by another program (PID {probe.pid}); nothing changed",
                      alert="port-taken")
    fetch_error = git.fetch()
    head, remote = git.rev("refs/heads/main"), git.rev("refs/remotes/origin/main")
    if fetch_error or not remote:
        outcome = Result("offline", f"could not check GitHub: {fetch_error or 'origin/main is missing'}")
    elif head == remote:
        outcome = Result("up_to_date", f"main is at {remote[:7]}")
    else:
        blocker = git.blocker()
        if not blocker:
            busy = busy_reason(probe, data_dir, output_dir, now) if probe.pid is not None else None
            if busy:
                return Result("waiting", f"the update to {remote[:7]} waits: {busy}")
            return apply_update(git, host, probe, head or "", remote)
        outcome = Result("skipped", f"main has new commits up to {remote[:7]}, but {blocker}; the app was not updated",
                         alert=f"blocked:{remote}")
    return outcome if probe.pid is not None else start_app(host, outcome)


def busy_reason(probe: Probe, data_dir: Path, output_dir: Path, now: datetime) -> str | None:
    if probe.connections:
        return "someone has the app open"
    for path in DraftStore(data_dir, output_dir).root.glob("*/draft.json"):
        try:
            draft = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if draft.get("status") == "processing" and _recent(draft.get("updated"), now):
            return "a listing is being generated"
    return None


def _recent(stamp: object, now: datetime) -> bool:
    try:
        moment = datetime.fromisoformat(str(stamp))
    except ValueError:
        return False   # no usable time: treat as stuck, so it never blocks updates forever
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return now - moment < STALE_PROCESSING


def apply_update(git: Git, host: Host, probe: Probe, head: str, remote: str) -> Result:
    changed = git.changed(head, remote) if head else []
    try:
        git.fast_forward()
    except UpdateError as exc:
        return Result("failed", f"could not fast-forward main to {remote[:7]}: {exc}", alert=f"ff:{remote}")
    summary = f"main {head[:7] or '?'} -> {remote[:7]}, {len(changed)} file(s) changed"
    running = probe.pid is not None
    if running and not any(p.startswith(RESTART_PATHS) for p in changed):
        return Result("updated", f"{summary}; no app code changed, so no restart")
    error = host.import_error()
    if error:
        state = "the app keeps running the previous code" if running else "the app was not started"
        return Result("failed", f"{summary}; the new app code does not import ({error}); {state}",
                      alert=f"import:{remote}")
    if running:
        host.stop(probe.pid)
    host.start()
    if not host.healthy():
        return Result("failed", f"{summary}; the app did not come back after the update", alert=f"restart:{remote}")
    return Result("restarted" if running else "started", summary)


def start_app(host: Host, outcome: Result) -> Result:
    host.start()
    if host.healthy():
        return Result("started", f"the app was not running, so it was started ({outcome.detail})", outcome.alert)
    return Result("failed", f"the app is not running and did not start ({outcome.detail})", alert="start")


# ---- reporting -----------------------------------------------------------------------------------------------

def report(result: Result, log_path: Path, notifier: Notifier, now: datetime) -> None:
    """One log line per run; one owner alert per problem key; clear the keys once things are healthy again."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as log:
        log.write(f"{now.isoformat(timespec='seconds')} {result.action}: {result.detail}\n")
    if result.alert:
        notifier.notify(f"car-app-update:{result.alert}", f"AI HQ: car app update {result.action}", result.detail)
    elif result.action in HEALTHY:
        notifier.forget(set())


def notifier_for(root: Path, data_dir: Path, environ: Mapping[str, str]) -> Notifier:
    """The Development Manager's ntfy settings, with this updater's own once-only state."""
    env_file = root / ".env"
    values = parse_env_file(env_file.read_text(encoding="utf-8")) if env_file.is_file() else {}

    def get(name: str, default: str = "") -> str:
        return (environ.get(name, "").strip() or values.get(name, "").strip() or default)

    server = get("MANAGER_NTFY_SERVER", "https://ntfy.sh")
    topic = get("MANAGER_NTFY_TOPIC") if server.startswith("https://") else ""
    folder = data_dir / "car_app"
    return Notifier(server, topic or None, folder / "notify_state.json", folder / "notifications.jsonl")


# ---- Windows host -------------------------------------------------------------------------------------------

class WindowsHost:
    """Port and process control on the owner's PC. The app is always started by its own scheduled task."""

    def __init__(self, repo: Path, port: int, *, run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
                 sleep: Callable[[float], None] = time.sleep, start_attempts: int = 45, stop_attempts: int = 20,
                 module: str = APP_MODULE, task: str = APP_TASK, script: str = "start_car_app.ps1"):
        self.repo, self.port, self.run, self.sleep = repo, port, run, sleep
        self.module, self.task, self.script = module, task, script
        self.start_attempts, self.stop_attempts = start_attempts, stop_attempts
        console = Path(sys.executable).with_name("python.exe")   # the task runs pythonw.exe
        self.python = str(console) if console.is_file() else sys.executable

    def _powershell(self, script: str) -> str:
        encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
        result = self.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                          capture_output=True, text=True, timeout=60, creationflags=NO_WINDOW)
        if result.returncode != 0:
            raise UpdateError(f"PowerShell failed: {(result.stderr or '').strip()[:200]}")
        return result.stdout.strip()

    def probe(self) -> Probe:
        data = json.loads(self._powershell(f"""
$listen = Get-NetTCPConnection -LocalPort {self.port} -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
$open = @(Get-NetTCPConnection -LocalPort {self.port} -State Established -ErrorAction SilentlyContinue).Count
$id = $null; $command = ''
if ($listen) {{
    $id = [int]$listen.OwningProcess
    $command = [string](Get-CimInstance Win32_Process -Filter "ProcessId = $id").CommandLine
}}
@{{ pid = $id; command = $command; connections = $open }} | ConvertTo-Json -Compress
""") or "{}")
        return Probe(pid=data.get("pid"), command=data.get("command") or "", connections=int(data.get("connections") or 0))

    def stop(self, pid: int) -> None:
        self.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, text=True, timeout=30, creationflags=NO_WINDOW)
        for _ in range(self.stop_attempts):
            if self.probe().pid != pid:
                return
            self.sleep(1)
        raise UpdateError(f"the app (PID {pid}) did not stop")

    def start(self) -> None:
        script = str(self.repo / "scripts" / self.script).replace("'", "''")
        self._powershell(f"""
if (Get-ScheduledTask -TaskName '{self.task}' -ErrorAction SilentlyContinue) {{ Start-ScheduledTask -TaskName '{self.task}' }}
else {{ & '{script}' }}
""")

    def healthy(self) -> bool:
        for _ in range(self.start_attempts):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/", timeout=5) as response:  # noqa: S310
                    if response.status == 200:
                        return True
            except (urllib.error.URLError, OSError):
                pass
            self.sleep(1)
        return False

    def import_error(self) -> str | None:
        result = self.run([self.python, "-c", f"import {self.module}"], cwd=self.repo, capture_output=True, text=True,
                          timeout=120, creationflags=NO_WINDOW)
        if result.returncode == 0:
            return None
        lines = (result.stderr or result.stdout or "").strip().splitlines()
        return (lines[-1] if lines else f"exit code {result.returncode}")[:200]


def main(environ: Mapping[str, str] | None = None) -> int:
    environ = os.environ if environ is None else environ
    config = load_config(environ=environ)
    now = datetime.now(timezone.utc)
    git = Git(ROOT)
    try:
        result = run_once(git, WindowsHost(ROOT, config.app_port), config.data_dir, config.output_dir, now)
    except Exception as exc:  # noqa: BLE001 - always leave a log line and tell the owner
        result = Result("failed", f"{type(exc).__name__}: {exc}"[:300], alert=f"error:{type(exc).__name__}")
    report(result, ROOT / LOG_PATH, notifier_for(ROOT, config.data_dir, environ), now)
    return 1 if result.action == "failed" else 0


if __name__ == "__main__":
    raise SystemExit(main())
