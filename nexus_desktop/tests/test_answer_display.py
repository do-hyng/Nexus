"""Only progress folds away at the end of a turn, even before a correction or a disconnect. A whole answer stays."""
from PySide6.QtCore import QCoreApplication
from PySide6.QtWidgets import QLabel

from nexus_desktop import room
from nexus_desktop.locales.interface import ui
from nexus_terminal.providers import LABELS
from nexus_desktop.tests.test_finished_answers import Answers, MAINS
from nexus_desktop.tests.test_timeline import said
from nexus_desktop.tests.test_title_and_final import message
from nexus_desktop.timeline import TurnFold
from nexus_desktop.widgets import TextView


class AnswerDisplay(Answers):
    def visible_answers(self):
        return self.texts("답변 본문")

    def texts(self, kind):
        """What can be seen of one kind, by the name a screen reader says."""
        chat = self.win.thread_view
        return [v.toPlainText() for v in chat.findChildren(TextView)
                if v.isVisibleTo(chat) and v.accessibleName().endswith(" · " + ui(kind))]

    def test_the_first_answer_after_progress_survives_disconnect_or_a_correction(self):
        first, second = "Migration succeeded.", "Checks passed."
        for count, correction in ((3, False), (4, True)):
            updates = [f"Step {n}" for n in range(count)]
            events = [said(str(n), text)[0] for n, text in enumerate(updates)] + message(first)
            self.state(codex={"mode": "await_addition" if correction else "noend", "text": second, "events": events})
            w = self.begin()
            self.send("Migrate", provider="codex")
            if correction:
                self.wait(lambda: w.accept and self.shown(first))
                self.send("Verify")
            self.idle()
            for reopen in (False, True):
                if reopen:
                    w = self.reopen()
                with self.subTest(correction=correction, reopen=reopen):
                    self.assertEqual(self.visible_answers(), [first, second] if correction else [first])
                    self.assertEqual(self.shown(first), 1)
                    folds = w.thread_view.findChildren(TurnFold)
                    self.assertEqual(len(folds), int(correction))  # a turn that broke off shows all it did
                    self.assertEqual(self.texts("진행 상황"), [] if folds else updates)
                    if folds:
                        folds[0].head.click()
                        self.assertEqual(self.texts("진행 상황"), updates)
                        self.assertEqual(self.visible_answers(), [first, second])
            self.assertEqual(self.ask("claude").count(first), 1)
            self.win.close()

    def test_a_completion_can_cover_several_messages_across_a_helper(self):
        w = self.begin()
        for main in MAINS:
            events = [(0, main, "Reading"), (0, main, "One"),
                      (0, "helper", {"provider": self.other(main), "ok": True, "helper": "h", "elapsed": 2}),
                      (0, main, "Two"), (0, room.COMPLETE, {"messages": 2})]
            list(w.draw_turns([{"request": "Count", "events": events, "answers": []}]))
        QCoreApplication.processEvents()
        self.assertEqual(self.visible_answers(), ["One", "Two"] * len(MAINS))
        self.assertEqual(self.texts("진행 상황"), ["Reading"] * len(MAINS))
        names = [label.text() for label in w.thread_view.findChildren(QLabel) if label.objectName() == "small" and label.isVisibleTo(w.thread_view)]
        self.assertEqual([n for n in names if n in LABELS.values()], [LABELS[main] for main in MAINS])  # each is named once, also across a helper
