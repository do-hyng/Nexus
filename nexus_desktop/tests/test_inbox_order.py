"""An older instruction stays in front of an answer even if reading the inbox fails."""
import threading
from unittest import mock

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_terminal.config import ConfigError
from nexus_terminal.sessions import Journal


class InboxOrder(DesktopFixture):
    def attempt(self, main, *, stop=False, reopen=False, persistent=False):
        self.state(**{main: {"mode": "native_question"}})
        w = self.launch("codex", "claude")
        ready, release = threading.Event(), threading.Event()
        real, incoming = w.session.send_event, Journal.incoming
        failures = []

        def gated(kind, *args, **kwargs):
            if kind == "inquiry":
                ready.set()
                release.wait(60)
            return real(kind, *args, **kwargs)

        def unavailable(journal, close=False):
            if release.is_set() and (persistent or not failures and not close):
                failures.append(close)
                raise ConfigError("Simulated inbox read failure")
            return incoming(journal, close)

        with mock.patch.object(w.session, "send_event", gated), mock.patch.object(Journal, "incoming", unavailable):
            self.send("Help with choices", provider=main)
            try:
                self.wait(lambda: ready.is_set() and w.accept)
                self.send("Make it plain")
                self.wait(lambda: not w.adding)
            finally:
                release.set()
            self.wait(lambda: w.chat.inquiry is not None)
            QTest.keyClick(w.chat.choices.target(), Qt.Key.Key_Down)
            QTest.keyClick(w.chat.choices.target(), Qt.Key.Key_Return)
            if stop:
                QTest.keyClick(w.composer.editor, Qt.Key.Key_Escape)
            self.idle()
            self.assertTrue(failures)
        self.state()
        if reopen:
            sid = w.active_id
            w.close()
            w = self.launch()
            w.restore(sid)
            self.idle()
        if stop:
            self.send("Continue", provider=main)
        else:
            self.assertTrue(w.session.retryable)
            w.chat.retry()
            self.wait(lambda: w.prompt is not None or w.state == "idle")
            if w.prompt:
                w.prompt.yes.click()
        self.idle()
        prompt = self.turns(main)[-1]["prompt"]
        self.assertEqual((prompt.count("Make it plain"), prompt.count("answered: Bold")), (1, 1))
        self.assertLess(prompt.index("Make it plain"), prompt.index("answered: Bold"))

    def test_answer_after_read_failure_and_stop_survives_reopen(self):
        self.attempt("codex", stop=True, reopen=True)

    def test_retry_after_read_failure(self):
        self.attempt("claude")

    def test_retry_after_repeated_read_failures(self):
        self.attempt("codex", persistent=True)
