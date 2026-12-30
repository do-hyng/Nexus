"""A worker finishing in this or another chat must leave the next keystroke where the user put it."""
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from nexus_desktop.engine import InputTicket
from nexus_desktop.permission_ui import RetryPrompt
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_terminal import app, inquiries, planner


class Keyboard(DesktopFixture):
    def test_typing_in_search_through_start_and_finish_never_sends_to_the_client(self):
        w = self.launch("codex")
        self.activate_window()
        self.send("Draw a form")
        w.focus_search()
        QTest.keyClicks(w.focusWidget(), "Find")
        self.idle()
        QTest.keyClicks(w.focusWidget(), "Customers")
        QTest.keyClick(w.focusWidget(), Qt.Key.Key_Return)
        self.idle()
        self.assertEqual(w.search.text(), "FindCustomers")
        self.assertEqual(len(self.turns("codex")), 1)

    def test_keyboard_owner_through_each_work_event(self):
        w = self.launch("codex")
        self.activate_window()
        other = w.create_chat(w.session.cwd)
        w.pages.addWidget(other)
        stage = planner.Stage(planner.CHAT, "chat", "codex", None, None)
        question = inquiries.Inquiry("q", "Which page?", (), (), False, True)
        w.focus_search()
        for owner in ("search", "composer", "none", "another chat", "instructions"):
            page = other if owner == "another chat" else w.chat
            field = w.composer.editor
            if owner == "search":
                field = w.search
            if owner == "instructions":
                w.open_settings()
                w.settings.edit_instructions()
                field = w.settings.instructions

            def check(name, callback, fallback=None):
                field.setFocus()
                if owner == "none":
                    field.clearFocus()
                with self.subTest(owner=owner, event=name):
                    self.assert_focus(None if owner == "none" else field)
                    callback()
                    if name == "question" and owner in ("composer", "none"):
                        self.assert_focus(page.choices.editor)
                    else:
                        self.assert_focus(fallback if owner == "none" and fallback else field)

            page.set_state("running")
            page.show_chat(True)
            with patch.object(w.bus, "submit") as job:
                page.messages.storing = "Use blue"
                page.add("Use blue", held=True)
                store, added = job.call_args.args
            with patch("nexus_desktop.window.Journal.enqueue",
                       side_effect=lambda text, sid, noted: noted(1) or (sid, 1, stage.role)):
                receipt = store()
            check("saved", lambda: added(receipt, None))
            page.handle("accepted", {"numbers": [1], "messages": ["Use blue"]})

            card = RetryPrompt(page, stage)
            check("card opens", lambda: page.present(card, lambda answer: None), card.no)
            check("card closes", card.reject)
            check("question", lambda: page.handle("inquiry", InputTicket(stage, question, 1, 1)))
            check("finished", lambda: page.finished(app.CANCELLED, None))

            with patch.object(page, "run_job") as job:
                page.compact({})
                ready = job.call_args.args[1]
                check("compaction over", lambda: ready(None, "Unavailable"))
                page.session.pending = (None, 0, [])
                page.finish_paused()
                done = job.call_args.args[1]
                page.session.pending = None
                check("pause settled", lambda: done(None, None))
            if w.settings:
                w.close_settings()
