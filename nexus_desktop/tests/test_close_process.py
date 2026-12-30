"""Closing from the application event loop through interpreter exit, with offline clients."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest


class Shutdown(unittest.TestCase):
    def test_closing_stops_work_and_exits_without_a_dialog(self):
        for case in ("two_chats", "helper", "approval", "compact", "login", "disk_error", "slow_write", "slow_stop", "blocked"):
            # A blocked thread can outlive the child's last chance to tidy its test directory.
            with self.subTest(case=case), tempfile.TemporaryDirectory() as temp:
                child = subprocess.run(
                    [sys.executable, "-B", "-m", "nexus_desktop.tests.test_close_process", case],
                    cwd=Path(__file__).resolve().parents[2],
                    env={**os.environ, "QT_QPA_PLATFORM": "offscreen", "LOCALAPPDATA": temp},
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=40)
                ended = time.monotonic()
                self.assertEqual(child.returncode, 0, child.stderr)
                self.assertIn("hidden", child.stdout)
                if case != "blocked":
                    self.assertIn("checked", child.stdout)
                # Include executor and interpreter shutdown, excluding setup and client startup.
                started = float(child.stdout.split("closing ")[1].splitlines()[0])
                self.assertLess(ended - started, 6)


if __name__ == "__main__":
    import threading
    from unittest.mock import patch

    from PySide6.QtCore import QObject, QTimer, Signal

    from nexus_desktop.__main__ import run_window
    from nexus_desktop.engine import Archive
    from nexus_desktop.tests.test_delivery import CODE, Chat
    from nexus_desktop.tests.test_desktop import QT
    from nexus_terminal import providers
    from nexus_terminal.config import ConfigError
    from nexus_terminal.tests.test_continuity import alive
    from nexus_terminal.transport import Pipe

    class Session(QObject):
        # Only the OS can supply the QSessionManager reference of Qt's native signal.
        end = Signal(object)

    class Close(Chat):
        def close_window(self, *, session=None):
            w = self.win
            pids = [t["pid"] for t in self.turns()]
            self.dialog.reset_mock()

            def press_close():
                print("closing", time.monotonic(), flush=True)
                if session:
                    session.end.emit(session)
                else:
                    self.assertTrue(w.close())
                self.assertFalse(w.isVisible())
                self.dialog.assert_not_called()
                print("hidden", flush=True)

            QT.setQuitOnLastWindowClosed(True)
            QTimer.singleShot(0, press_close)
            QTimer.singleShot(12_000, lambda: QT.exit(91))
            self.assertEqual(run_window(QT, w), 0)
            self.dialog.assert_not_called()
            self.assertTrue(w.bus.closed)
            self.wait(lambda: not any(map(alive, pids)), 1)

        def blocked(self):
            w = self.launch("codex")

            def stuck(*args, **kwargs):
                time.sleep(12)
                raise ConfigError("Unavailable folder")

            with patch.object(w.session, "prepare", side_effect=stuck) as preparing:
                self.send("Still preparing")
                self.wait(lambda: preparing.called)
                self.assertEqual(w.state, "planning")
                self.close_window()
                self.assertFalse(self.turns())

        def slow_write(self):
            w = self.launch("codex")
            record = Archive.record

            def save(*args, **kwargs):
                if not w.closing:
                    raise ConfigError("disk busy")
                time.sleep(2)
                record(*args, **kwargs)

            with patch.object(Archive, "record", save):
                self.send("Slow disk")
                self.idle()
                self.assertTrue(w.session.unstored)
                self.close_window()
                w.chat.lane.shutdown(wait=True)
                self.assertFalse(w.session.unstored)

        def slow_stop(self):
            self.state(codex={"mode": "tree"})
            w = self.launch("codex")
            self.send("Stuck interrupt")
            pid = self.bin / "grandchild.pid"
            self.wait(lambda: pid.exists() and pid.stat().st_size)
            command = int(pid.read_text())
            checked = []

            def stuck(*args):
                time.sleep(1.8)
                checked.append(not alive(command))

            with patch.object(Pipe, "interrupt", stuck):
                self.close_window()
                w.chat.lane.shutdown(wait=True)
                self.assertEqual(checked, [True])
                self.assertFalse(w.session.retryable)

        def two_chats(self):
            self.state(codex={"mode": "tree"}, claude={"mode": "await_interrupt", "partial": "Working"})
            w = self.launch("codex", "claude")
            self.send("Start a command", provider="codex")
            pid = self.bin / "grandchild.pid"
            self.wait(lambda: pid.exists() and pid.stat().st_size)
            command = int(pid.read_text())
            w.new()
            self.access("read")
            self.send("Second task", provider="claude")
            self.wait(lambda: any(c.get("waiting_for_stop") for c in self.calls("claude")))
            self.assertTrue(alive(command))
            # Neither interrupt may have to wait for the other one to finish.
            both = threading.Barrier(2, timeout=1)
            interrupt = Pipe.interrupt

            def stop(pipe, packet, acknowledged):
                both.wait()
                interrupt(pipe, packet, acknowledged)

            with patch.object(Pipe, "interrupt", stop):
                self.close_window()
            self.assertFalse(both.broken)
            self.wait(lambda: not alive(command), 1)
            self.assertTrue(any(c.get("cancelled") for c in self.calls("claude")))

        def helper(self):
            self.state(codex={"handoffs": [CODE]}, claude={"mode": "await_interrupt"})
            self.launch("codex", "claude")
            self.send("Implement it", provider="codex")
            self.wait(lambda: any(c.get("waiting_for_stop") for c in self.calls("claude")))
            self.close_window()
            self.assertTrue(any(c.get("cancelled") for c in self.calls("claude")))

        def approval(self):
            self.state(codex={"mode": "ask"})
            w = self.launch("codex")
            self.send("Edit", provider="codex")
            self.wait(lambda: w.prompt)
            session = Session()
            with patch.object(QT, "commitDataRequest", session.end):
                self.close_window(session=session)

        def compact(self):
            self.state(codex={"compact_delay": 30})
            self.launch("codex")
            self.send("Original", provider="codex")
            self.idle()
            self.send("/compact")
            self.wait(lambda: any(c.get("compact") for c in self.calls("codex")))
            self.close_window()

        def login(self):
            w = self.launch("claude")
            # Model a login waiting in its own console without opening a real console.
            command = [sys.executable, "-B", "-c", "import time; time.sleep(30)"]
            with patch.object(providers, "command", return_value=command), \
                    patch.object(subprocess, "CREATE_NEW_CONSOLE", getattr(subprocess, "CREATE_NO_WINDOW", 0), create=True):
                w.login("claude")
            login = w.login_procs["claude"]
            try:
                self.assertIsNone(login.poll())
                self.close_window()
                self.assertIsNone(login.poll())
            finally:
                if login.poll() is None:
                    login.kill()
                login.wait(5)

        def disk_error(self):
            w = self.launch("codex")
            with patch.object(Archive, "record", side_effect=ConfigError("disk full")) as save:
                self.send("Original", provider="codex")
                self.idle()
                self.assertTrue(w.session.unstored)
                save.reset_mock()
                self.close_window()
                self.assertGreaterEqual(save.call_count, 2)

    result = unittest.TextTestRunner().run(Close(sys.argv[1]))
    print("checked", flush=True)
    sys.exit(not result.wasSuccessful())
