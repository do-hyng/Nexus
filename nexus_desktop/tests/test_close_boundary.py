"""Closing at the last possible moment, after planning or an inbox write."""
import threading
from unittest.mock import patch

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMessageBox

from nexus_desktop.engine import Archive
from nexus_desktop.tests.test_delivery import CODE
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_desktop.widgets import TextView
from nexus_terminal import providers
from nexus_terminal.config import ConfigError
from nexus_terminal.sessions import Journal, unseal
from nexus_terminal.transport import Pipe


class CloseBoundary(DesktopFixture):
    def test_close_already_records_a_stop_before_the_client_finishes(self):
        self.state(claude={"mode": "await_interrupt", "partial": "Working on the map"})
        w = self.launch("claude")
        self.send("Change the map", provider="claude")
        self.wait(lambda: w.chat.draft_panel)
        visible = w.chat.draft_panel[1].view.toPlainText()
        self.assertTrue(visible)
        waiting, release = threading.Event(), threading.Event()
        interrupt = Pipe.interrupt

        def slow(*args):
            waiting.set()
            release.wait(60)
            waiting.clear()
            interrupt(*args)

        journal = w.session.journal
        save, attempts = Journal.save, []

        def busy(*args, **kwargs):
            attempts.append(1)
            if len(attempts) == 1:
                raise ConfigError("busy")
            return save(*args, **kwargs)

        def saved():
            with journal.connect() as db:
                row = db.execute("SELECT data FROM sessions WHERE id=?", (journal.sid,)).fetchone()
                if unseal(row[0])["job"] or not Archive.exists(db):
                    return False
                turn = db.execute("SELECT body FROM desktop_turns WHERE sid=? AND round=1", (journal.sid,)).fetchone()
                return turn and unseal(turn[0])["by_user"]

        with patch.object(Pipe, "interrupt", slow), patch.object(Journal, "save", busy):
            try:
                w.close()
                self.wait(waiting.is_set)
                self.wait(saved)
                self.assertTrue(waiting.is_set())
                self.assertGreaterEqual(len(attempts), 2)
                with journal.connect() as db:
                    turn = unseal(db.execute("SELECT body FROM desktop_turns WHERE sid=?", (journal.sid,)).fetchone()[0])
                self.assertIn(visible, turn["progress"])
            finally:
                release.set()
            self.wait(lambda: w.bus.closed)
            w.chat.lane.shutdown(wait=True)
            self.assertFalse(w.session.retryable)
            self.assertIn("Working on the map", Archive.read(w.session)[0][0]["progress"])

    def test_last_keystroke_cannot_launch_a_login_check_behind_the_closed_window(self):
        self.state(codex={"mode": "await_interrupt"})
        w = self.launch("codex")
        self.send("First")
        self.wait(lambda: any(c.get("waiting_for_stop") for c in self.calls("codex")))
        with patch.object(providers, "probe", wraps=providers.probe) as probe:
            QTest.keyClicks(w.composer.editor, "Draft")
            w.close()  # the queued text change still has to run
            self.wait(lambda: w.bus.closed)
            probe.assert_not_called()

    def test_close_during_stop_does_not_wait_for_a_stuck_helper_to_record_the_turn(self):
        self.state(codex={"handoffs": [CODE]})
        w = self.launch("codex", "claude")
        working, release = threading.Event(), threading.Event()
        stop_helpers = w.session.stop_helpers

        def delayed(job):
            working.set()
            release.wait(60)
            working.clear()
            job.halt()

        def delayed_stop():
            stop_helpers()
            if w.session.cancelled():
                release.wait(60)  # The worker has not yet marked its own copy as stopped.

        with patch.object(w.session, "run_helper", delayed), patch.object(w.session, "stop_helpers", delayed_stop):
            try:
                self.send("Edit a page", provider="codex")
                self.wait(working.is_set)
                crew, journal = w.session.crew, w.session.journal
                w.stop()
                self.wait(lambda: crew.closed)
                self.assertEqual(w.state, "stopping")
                w.close()
                self.wait(lambda: w.bus.closed)
                with journal.connect() as db:
                    row = db.execute("SELECT data FROM sessions WHERE id=?", (journal.sid,)).fetchone()
                    self.assertIsNone(unseal(row[0])["job"])
                    turn = db.execute("SELECT body FROM desktop_turns WHERE sid=? AND round=1", (journal.sid,)).fetchone()
                    body = unseal(turn[0])
                self.assertTrue(body["by_user"])
                self.assertEqual(body["request"], "Edit a page")
                self.assertTrue(working.is_set())
            finally:
                release.set()

    def test_initial_request_and_steer_already_built_but_not_sent(self):
        for method in ("turn/start", "turn/steer"):
            with self.subTest(method=method):
                self.state(codex={"mode": "await_interrupt"})
                w = self.launch("codex")
                before = len(self.turns())
                ready, release = threading.Event(), threading.Event()
                send = Pipe.send

                def delayed(pipe, obj):
                    if obj.get("method") == method:
                        ready.set()
                        release.wait(60)
                    return send(pipe, obj)

                with patch.object(Pipe, "send", delayed):
                    try:
                        self.send("First")
                        if method == "turn/steer":
                            self.wait(lambda: w.accept and len(self.turns()) > before)
                            self.send("More")
                        self.wait(ready.is_set)
                        self.dialog.reset_mock()
                        w.close()
                    finally:
                        release.set()
                    self.wait(lambda: w.bus.closed)
                self.assertEqual(len(self.turns()) - before, int(method == "turn/steer"))
                self.assertFalse(any(c.get("addition") for c in self.calls("codex")))
                self.dialog.assert_not_called()

    def test_slow_inbox_write_and_another_message_behind_it(self):
        self.state(codex={"mode": "await_interrupt"})
        w = self.launch("codex")
        self.send("First")
        self.wait(lambda: w.accept and self.turns())
        ready, release = threading.Event(), threading.Event()
        enqueue = Journal.enqueue

        def paused(*args):
            ready.set()
            release.wait(60)
            return enqueue(*args)

        with patch.object(Journal, "enqueue", paused):
            try:
                self.send("Not stored")
                self.wait(ready.is_set)
                self.send("Behind")
                self.dialog.reset_mock()
                w.close()
                self.assertFalse(w.isVisible())
            finally:
                release.set()
            self.wait(lambda: w.bus.closed)
        self.dialog.assert_not_called()
        w.chat.lane.shutdown(wait=True)
        self.assertFalse(any(c.get("addition") for c in self.calls("codex")))
        self.assertEqual(len(self.turns()), 1)
        self.assertFalse(w.session.retryable)
        self.assertFalse(w.session.journal.unread)

    def test_failed_save_retries_while_hidden_and_reopens_last_good_turn(self):
        w = self.launch("codex")
        self.send("Stored before failure")
        self.idle()
        sid = w.active_id
        with patch.object(Archive, "record", side_effect=ConfigError("disk error")) as write:
            self.send("Cannot store transcript")
            self.idle()
            self.assertTrue(w.session.unstored)
            write.reset_mock()
            self.dialog.reset_mock()
            w.close()
            self.assertFalse(w.isVisible())
            self.wait(lambda: w.bus.closed)
            self.dialog.assert_not_called()
            self.assertGreaterEqual(write.call_count, 2)
            w.chat.lane.shutdown(wait=True)
        w = self.launch()
        w.restore(sid)
        self.idle()
        self.assertTrue(any("Stored before failure" in v.toPlainText() for v in w.thread_view.findChildren(TextView)))

    def test_only_unsaved_instructions_can_prevent_closing(self):
        w = self.launch("codex")
        w.open_settings()
        w.settings.edit_instructions()
        w.settings.instructions.setPlainText("Not yet saved")
        self.dialog.reset_mock()
        self.dialog.return_value = QMessageBox.StandardButton.No
        self.assertFalse(w.close())
        self.assertTrue(w.isVisible())
        self.assertFalse(w.closing)
        self.assertEqual(w.settings.written(), "Not yet saved")
        self.dialog.return_value = QMessageBox.StandardButton.Yes
        self.assertTrue(w.close())
        self.wait(lambda: w.bus.closed)
        self.assertEqual(self.dialog.call_count, 2)
