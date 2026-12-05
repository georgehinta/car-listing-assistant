"""Car app updater: real temporary git repositories and a fake app host (no processes are touched)."""

from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from agents.automotive_sales.app.updater import Git, Probe, Result, WindowsHost, report, run_once
from services.notify import Notifier

NOW = datetime(2026, 11, 19, 22, 0, tzinfo=timezone.utc)
APP_COMMAND = "python.exe -m agents.automotive_sales.app.server"
APP_CODE = "agents/automotive_sales/listing.py"


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "commit.gpgsign=false", *args], cwd=cwd, capture_output=True, text=True,
                          check=True).stdout.strip()


class FakeHost:
    def __init__(self, pid: int | None = 4242, command: str = APP_COMMAND, connections: int = 0,
                 healthy: bool = True, import_error: str | None = None):
        self._probe = Probe(pid=pid, command=command if pid else "", connections=connections)
        self._healthy, self._import_error = healthy, import_error
        self.calls: list[tuple] = []

    def probe(self) -> Probe:
        return self._probe

    def stop(self, pid: int) -> None:
        self.calls.append(("stop", pid))

    def start(self) -> None:
        self.calls.append(("start",))

    def healthy(self) -> bool:
        return self._healthy

    def import_error(self) -> str | None:
        self.calls.append(("import",))
        return self._import_error


class UpdaterTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="car-update-", ignore_cleanup_errors=True)
        root = Path(self._tmp.name)
        self.origin, self.dev, self.app = root / "origin.git", root / "dev", root / "app"
        self.data, self.outputs = root / "data", root / "outputs"
        git(root, "init", "-q", "--bare", "-b", "main", str(self.origin))
        git(root, "clone", "-q", str(self.origin), str(self.dev))
        self._identity(self.dev)
        git(self.dev, "symbolic-ref", "HEAD", "refs/heads/main")
        self.merge_on_github("README.md")
        git(root, "clone", "-q", str(self.origin), str(self.app))
        self._identity(self.app)

    def tearDown(self):
        self._tmp.cleanup()

    @staticmethod
    def _identity(repo: Path) -> None:
        git(repo, "config", "user.name", "Test")
        git(repo, "config", "user.email", "test@example.invalid")

    def merge_on_github(self, path: str) -> str:
        """A change to `path` lands on GitHub's main, as a merged pull request would."""
        target = self.dev / path
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as handle:
            handle.write("change\n")
        git(self.dev, "add", "-A")
        git(self.dev, "commit", "-q", "-m", f"change {path}")
        git(self.dev, "push", "-q", "origin", "HEAD:main")
        return git(self.dev, "rev-parse", "HEAD")

    def update(self, host: FakeHost) -> Result:
        return run_once(Git(self.app), host, self.data, self.outputs, NOW)

    def head(self) -> str:
        return git(self.app, "rev-parse", "HEAD")

    def add_draft(self, status: str, updated: datetime) -> None:
        folder = self.data / "drafts" / "20261119-215000-abcdef"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "draft.json").write_text(json.dumps({"status": status, "updated": updated.isoformat()}),
                                           encoding="utf-8")

    # ---- routine runs -------------------------------------------------------------------------------------

    def test_up_to_date_and_running_changes_nothing(self):
        host = FakeHost()
        self.assertEqual(self.update(host).action, "up_to_date")
        self.assertEqual(host.calls, [])

    def test_starts_the_app_when_it_is_not_running(self):
        host = FakeHost(pid=None)
        self.assertEqual(self.update(host).action, "started")
        self.assertEqual(host.calls, [("start",)])

    def test_docs_change_is_pulled_without_a_restart(self):
        new = self.merge_on_github("docs/notes.md")
        host = FakeHost()
        self.assertEqual((self.update(host).action, self.head()), ("updated", new))
        self.assertEqual(host.calls, [])

    def test_app_code_change_is_pulled_and_the_app_restarted(self):
        new = self.merge_on_github(APP_CODE)
        host = FakeHost()
        result = self.update(host)
        self.assertEqual((result.action, result.alert, self.head()), ("restarted", None, new))
        self.assertEqual(host.calls, [("import",), ("stop", 4242), ("start",)])

    def test_offline_still_starts_the_app(self):
        git(self.app, "remote", "set-url", "origin", str(self.origin.parent / "missing.git"))
        host = FakeHost(pid=None)
        result = self.update(host)
        self.assertEqual(result.action, "started")
        self.assertIn("could not check GitHub", result.detail)

    # ---- waiting for the owner ----------------------------------------------------------------------------

    def test_waits_while_a_listing_is_being_generated(self):
        old = self.head()
        self.merge_on_github("services/config.py")
        self.add_draft("processing", NOW - timedelta(minutes=5))
        host = FakeHost()
        self.assertEqual((self.update(host).action, self.head(), host.calls), ("waiting", old, []))
        self.add_draft("processing", NOW - timedelta(hours=2))   # stuck far too long: no longer blocks
        self.assertEqual(self.update(host).action, "restarted")

    def test_waits_while_someone_has_the_app_open(self):
        old = self.head()
        self.merge_on_github(APP_CODE)
        self.assertEqual((self.update(FakeHost(connections=2)).action, self.head()), ("waiting", old))

    # ---- never touching local work ------------------------------------------------------------------------

    def assert_left_alone(self, prepare: Callable[[], object]) -> None:
        new = self.merge_on_github(APP_CODE)
        prepare()
        before = self.head()
        host = FakeHost()
        result = self.update(host)
        self.assertEqual((result.action, result.alert), ("skipped", f"blocked:{new}"))
        self.assertEqual((self.head(), host.calls), (before, []))

    def test_skips_a_folder_on_another_branch(self):
        self.assert_left_alone(lambda: git(self.app, "checkout", "-q", "-b", "fix/testing-on-phone"))
        self.assertEqual(git(self.app, "rev-parse", "--abbrev-ref", "HEAD"), "fix/testing-on-phone")

    def test_skips_a_folder_with_uncommitted_changes(self):
        readme = self.app / "README.md"
        self.assert_left_alone(lambda: readme.write_text("edited\n", encoding="utf-8"))
        self.assertEqual(readme.read_text(encoding="utf-8"), "edited\n")

    def test_skips_main_with_local_commits(self):
        def local_commit():
            (self.app / "local.txt").write_text("x\n", encoding="utf-8")
            git(self.app, "add", "-A")
            git(self.app, "commit", "-q", "-m", "local work")
        self.assert_left_alone(local_commit)
        self.assertEqual(git(self.app, "log", "-1", "--format=%s"), "local work")

    def test_skipped_update_still_starts_a_stopped_app(self):
        self.merge_on_github(APP_CODE)
        git(self.app, "checkout", "-q", "-b", "fix/testing-on-phone")
        host = FakeHost(pid=None)
        result = self.update(host)
        self.assertEqual(result.action, "started")
        self.assertTrue(result.alert.startswith("blocked:"))
        self.assertEqual(host.calls, [("start",)])

    def test_manager_stop_file_does_not_pause_updates(self):
        (self.data / "manager").mkdir(parents=True)
        (self.data / "manager" / "STOP").write_text("", encoding="utf-8")
        self.assertNotEqual(self.update(FakeHost(pid=None)).action, "paused")

    def test_stop_file_pauses_everything(self):
        (self.data / "car_app").mkdir(parents=True)
        (self.data / "car_app" / "STOP").write_text("", encoding="utf-8")
        old = self.head()
        self.merge_on_github(APP_CODE)
        host = FakeHost(pid=None)
        self.assertEqual(self.update(host).action, "paused")
        self.assertEqual((self.head(), host.calls), (old, []))

    # ---- failures ---------------------------------------------------------------------------------------------

    def test_new_code_that_does_not_import_keeps_the_old_app_running(self):
        self.merge_on_github(APP_CODE)
        host = FakeHost(import_error="SyntaxError: invalid syntax")
        result = self.update(host)
        self.assertEqual(result.action, "failed")
        self.assertTrue(result.alert.startswith("import:"))
        self.assertEqual(host.calls, [("import",)])

    def test_alerts_when_the_app_does_not_come_back(self):
        self.merge_on_github(APP_CODE)
        result = self.update(FakeHost(healthy=False))
        self.assertEqual(result.action, "failed")
        self.assertTrue(result.alert.startswith("restart:"))

    def test_leaves_another_program_on_the_port_alone(self):
        old = self.head()
        self.merge_on_github(APP_CODE)
        host = FakeHost(command="node.exe server.js")
        result = self.update(host)
        self.assertEqual((result.action, result.alert, self.head(), host.calls), ("failed", "port-taken", old, []))


class ReportTest(unittest.TestCase):
    def test_one_log_line_per_run_and_one_alert_per_problem(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            titles: list[str] = []
            notifier = Notifier("https://ntfy.example", "topic", root / "state.json", root / "notifications.jsonl",
                                sender=lambda url, body, headers: titles.append(headers["Title"]) or 200)
            log = root / "logs" / "car_app_update.log"
            problem = Result("failed", "the app did not come back after the update", alert="restart:abc")
            report(problem, log, notifier, NOW)
            report(problem, log, notifier, NOW)
            self.assertEqual(titles, ["AI HQ: car app update failed"])
            report(Result("up_to_date", "main is at abc1234"), log, notifier, NOW)
            report(problem, log, notifier, NOW)
            self.assertEqual(len(titles), 2, "a new episode after a healthy run alerts again")
            self.assertEqual(len(log.read_text(encoding="utf-8").splitlines()), 4)


class WindowsHostTest(unittest.TestCase):
    def test_probe_reads_the_powershell_answer(self):
        answers = iter(['{"pid":12,"command":"python -m agents.automotive_sales.app.server","connections":1}',
                        '{"pid":null,"command":"","connections":0}'])

        def fake_run(args, **kwargs):
            self.assertEqual(args[:2], ["powershell.exe", "-NoProfile"])
            return subprocess.CompletedProcess(args, 0, stdout=next(answers), stderr="")

        host = WindowsHost(Path("."), 8765, run=fake_run)
        self.assertEqual(host.probe(), Probe(12, "python -m agents.automotive_sales.app.server", 1))
        self.assertEqual(host.probe(), Probe(None, "", 0))


if __name__ == "__main__":
    unittest.main()
