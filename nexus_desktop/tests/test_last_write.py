"""Stop on either side of the queue. Only bytes the writer sent reached the official client."""
from contextlib import contextmanager
import os
import queue
import subprocess
import sys
import threading
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from nexus_desktop.engine import edit_preferences
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_terminal import process, providers
from nexus_terminal.tests.test_continuity import alive
from nexus_terminal.transport import Pipe


@contextmanager
def before_write(needle):
    """The command is already queued. Stop before the writer decides whether it may go out."""
    ready, release = threading.Event(), threading.Event()
    original, writer = queue.Queue.get, Pipe._write
    sent = []

    def observed(pipe):
        write = pipe.proc.stdin.write

        def record(data):
            size = write(data)
            if needle in data:
                sent.append(size)
            return size

        with patch.object(pipe.proc.stdin, "write", record):
            writer(pipe)

    def delayed(q, *args, **kwargs):
        item = original(q, *args, **kwargs)
        if isinstance(item, tuple) and item and isinstance(item[0], bytes) and needle in item[0]:
            ready.set()
            release.wait(60)
        return item

    with patch.object(queue.Queue, "get", delayed), patch.object(Pipe, "_write", observed):
        try:
            yield ready, sent
        finally:
            release.set()


class LastWrite(DesktopFixture):
    def test_interrupt_replaces_a_queued_permission_response(self):
        for name, needle in (("claude", b"approval-a"), ("codex", b"approval-b"), ("agy", b'"optionId":"ok"')):
            with self.subTest(name=name):
                self.state(**{name: {"mode": "ask"}})
                w = self.launch(name)
                start = len(self.calls(name))
                with before_write(needle) as (ready, sent):
                    self.send("Check", provider=name)
                    self.wait(lambda: w.prompt)
                    w.prompt.accept()
                    self.wait(ready.is_set)
                    QTest.keyClick(w.composer.editor, Qt.Key.Key_Escape)
                self.idle()
                self.assertFalse(sent)
                self.assertTrue(any(call.get("cancelled") == name for call in self.calls(name)[start:]))
                w.close()
                self.wait(lambda: w.bus.closed)

    def test_close_during_setup_or_resume_never_sends_the_instructions(self):
        for method in (b"thread/start", b"thread/resume", b"thread/inject_items"):
            with self.subTest(method=method):
                w = self.launch("codex")
                if method != b"thread/start":
                    self.send("First", provider="codex")
                    self.idle()
                    sid = w.active_id
                    w.close()
                    self.wait(lambda: w.bus.closed)
                    w = self.launch()
                    w.restore(sid)
                    self.idle()
                w.save(lambda cfg: edit_preferences(cfg, instructions="Keep the headings. " + method.decode()))
                before = len(self.calls("codex"))
                with before_write(b'"method":"' + method + b'"') as (ready, sent):
                    self.send("Next", provider="codex")
                    self.wait(lambda: ready.is_set() or w.state == "idle")
                    self.assertTrue(ready.is_set())
                    w.close()
                self.wait(lambda: w.bus.closed)
                self.assertFalse(sent)
                after = self.calls("codex")[before:]
                self.assertFalse(any("injected" in call or "prompt" in call for call in after))
                if method != b"thread/inject_items":
                    self.assertFalse(any("connect" in call for call in after))

    def test_close_during_claude_replacement_does_not_launch_a_new_client(self):
        w = self.launch("claude")
        self.send("First")
        self.idle()
        w.save(lambda cfg: edit_preferences(cfg, instructions="Change the font."))
        closing, finish = threading.Event(), threading.Event()
        original = Pipe.close

        def delayed(pipe, force=False):
            closing.set()
            finish.wait(60)
            original(pipe, force)

        self.addCleanup(finish.set)
        with patch.object(Pipe, "close", delayed):
            self.send("Second")
            self.wait(closing.is_set)
            with patch.object(process, "Child", wraps=process.Child) as spawned:
                w.close()
                finish.set()
                self.wait(lambda: w.bus.closed)
                self.assertFalse(spawned.called)

    def test_stop_before_compact_leaves_the_writer_keeps_the_whole_command(self):
        command = "/compact   Keep the tests  "
        for name in ("claude", "agy"):
            for now in (False, True):
                with self.subTest(name=name, now=now):
                    w = self.launch(name)
                    editor = w.composer.editor
                    with before_write(b"/compact") as (ready, written):
                        self.send("First", provider=name)
                        self.idle()
                        start = len(self.turns(name))
                        self.send(command)
                        self.wait(lambda: ready.is_set() or w.state == "idle")
                        self.assertTrue(ready.is_set())
                        QTest.keyClicks(editor, "Later")
                        if now:
                            QTest.keyClick(editor, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
                        else:
                            QTest.keyClick(editor, Qt.Key.Key_Escape)
                    self.idle()
                    self.assertFalse(written)
                    sent = self.turns(name)[start:]
                    self.assertEqual([t["prompt"].startswith("Later") for t in sent], [True] if now else [])
                    self.assertEqual(editor.toPlainText(), command if now else command + "\n\nLater")
                    w.close()
                    self.wait(lambda: w.bus.closed)

    def test_finishing_login_leaves_the_browser_running(self):
        w = self.launch("claude")
        mark = self.tmp / "browser.pid"
        code = ("import subprocess, sys, pathlib; "
                "child = subprocess.Popen([sys.executable, '-B', '-c', 'import time; time.sleep(30)'], "
                "creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)); "
                f"pathlib.Path({str(mark)!r}).write_text(str(child.pid))")
        with patch.object(providers, "command", return_value=[sys.executable, "-B", "-c", code]), \
                patch.object(subprocess, "CREATE_NEW_CONSOLE", getattr(subprocess, "CREATE_NO_WINDOW", 0), create=True):
            w.login("claude")
        self.wait(lambda: "claude" not in w.login_procs)
        pid = int(mark.read_text())
        try:
            self.idle()
            self.assertTrue(alive(pid))
            w.close()
            self.wait(lambda: w.bus.closed)
            self.assertTrue(alive(pid))
        finally:
            if alive(pid):
                os.kill(pid, 9)
