"""The user can answer while the client is dying, before the window hears about it."""
from itertools import product
from threading import Event
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from nexus_desktop import room
from nexus_desktop.engine import Archive
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_desktop.widgets import TextView


class LateReply(DesktopFixture):
    def test_lost_client_during_a_set_of_questions(self):
        for main, when in product(("codex", "claude", "agy"), ("before loss", "before withdrawal", "after withdrawal")):
            with self.subTest(main=main, when=when):
                self.loss(main, when)

    def loss(self, main, when):
        self.state(**{main: {"mode": "native_question"}})
        w = self.launch(main)
        release, done = Event(), Event()
        notify, ask = w.session.send_event, w.session._ask_user

        def show(kind, *args, **kwargs):
            notify(kind, *args, **kwargs)
            if kind == "inquiry" and args[0].current == 2:
                release.wait(60)  # the worker cannot see the loss until released

        def asking(provider, request, n, count):
            try:
                return ask(provider, request, n, count)
            finally:
                if n == 2:
                    done.set()

        late = when == "after withdrawal"
        with patch.object(w.session, "send_event", show), patch.object(w.session, "_ask_user", asking):
            try:
                self.send("Design a page", provider=main)
                QTest.keyClicks(w.composer.editor, "Draft")
                self.wait(lambda: w.chat.inquiry and w.composer.surface.isHidden())
                QTest.keyClick(w.focusWidget(), Qt.Key.Key_Return)
                self.wait(lambda: w.chat.inquiry and w.chat.inquiry.current == 2)
                field = w.chat.choices.editor
                QTest.keyClicks(field, "Gallery")
                proc = w.session.pool.hot[main].pipe.proc
                send = Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier
                if when == "before loss":
                    QTest.keyClick(field, *send)
                proc.kill()
                proc.wait(timeout=5)
                if late:
                    release.set()
                    self.assertTrue(done.wait(16))  # no Qt callbacks until after the key
                if when != "before loss":
                    QTest.keyClick(field, *send)
                self.assertEqual(field.toPlainText(), "Gallery" if late else "")
            finally:
                release.set()
            self.idle()
        draft = w.composer.editor.toPlainText()
        self.assertEqual(draft, "Draft\n\nGallery" if late else "Draft")
        messages = [text for turn in Archive.read(w.session)[0] for who, text in room.messages(turn) if who == "User"]
        self.assertEqual(messages, ["Design a page", "Minimal"] + ([] if late else ["Gallery"]))
        live = [v.toPlainText() for v in w.thread_view.findChildren(TextView) if v.isVisibleTo(w.thread_view)]
        self.assertEqual(live.count("Gallery"), messages.count("Gallery"))
        w.close()
        self.wait(lambda: w.bus.closed)
