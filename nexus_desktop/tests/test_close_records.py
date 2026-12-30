"""Reopening a chat should not tell whether the user clicked X or pressed Esc first."""

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from nexus_desktop.engine import Archive, edit_preferences
from nexus_desktop.tests.test_delivery import CODE, Chat
from nexus_terminal import app, team

MAINS = ("codex", "claude", "agy")
PARTIAL = "Still writing 3907"


class CloseRecords(Chat):
    def reopen(self, working, escape):
        w = self.win
        sid = w.active_id
        before = len(self.calls(working))
        turns = len(self.turns())
        if escape:
            QTest.keyClick(w.composer.editor, Qt.Key.Key_Escape)
            self.idle()
        w.close()
        self.wait(lambda: w.bus.closed)
        self.assertTrue(any(call.get("cancelled") == working for call in self.calls(working)[before:]))
        self.state()
        w = self.launch()
        w.restore(sid)
        self.idle()
        self.assertEqual(w.active_id, sid)
        self.assertEqual(len(self.turns()), turns)
        self.assertFalse(w.session.retryable)
        self.assertIsNone(w.session.pending)
        self.assertTrue(w.resume.isHidden())
        self.assertEqual(w.session.journal.rounds, 1)
        return w

    def interrupted(self, main, history, escape):
        self.state(**{main: {"mode": "await_interrupt", "partial": PARTIAL}})
        w = self.launch(*MAINS)
        w.save(lambda data: edit_preferences(data, history=history))
        self.send("Check this", provider=main)
        self.wait(lambda: w.chat.draft_panel)
        w = self.reopen(main, escape)
        (row,), missing = Archive.read(w.session)
        saved = list(w.session.history)
        self.assertFalse(missing)
        self.assertTrue(row["stopped"])
        self.assertEqual(row["progress"], "Last progress:\n" + PARTIAL)
        self.assertIn(app.STOPPED_TURN, saved[0][1])
        if history:
            self.assertTrue(row["by_user"])
            self.assertEqual(row["events"], [[0, main, PARTIAL]])
        other = "claude" if main == "codex" else "codex"
        self.send("What happened?", provider=other)
        self.idle()
        prompt = self.turns(other)[-1]["prompt"]
        self.assertEqual(prompt.count(PARTIAL), 1)
        self.assertEqual("stopped by the user" in prompt, history)
        self.assertEqual(w.session.journal.rounds, 2)
        w.close()
        return row, saved, prompt

    def test_close_keeps_the_same_turn_and_tells_the_next_ai_the_same_as_escape(self):
        for main in MAINS:
            for history in (True, False):
                with self.subTest(main=main, history=history):
                    expected = self.interrupted(main, history, True)
                    self.assertEqual(self.interrupted(main, history, False), expected)

    def test_close_while_a_helper_works_keeps_the_answer_edits_and_usage(self):
        self.state(codex={"handoffs": [{"edit": "page.py"}, {**CODE, "background": True}], "text": "First version"},
                   claude={"mode": "await_interrupt"})
        w = self.launch("codex", "claude")
        w.save(lambda data: team.set_helper(data, "code", provider="claude"))
        self.send("Make a page", provider="codex")
        self.wait(lambda: w.accept and (crew := w.session.crew) and crew._idle and not crew.waiters
                  and any(call.get("waiting_for_stop") for call in self.calls("claude")))
        w = self.reopen("claude", False)
        row = Archive.read(w.session)[0][0]
        self.assertTrue(row["by_user"])
        self.assertEqual(row["files"], ["page.py"])
        self.assertEqual([text for _, who, text in row["events"] if who == "codex"], ["First version"])
        self.assertIn({"input": 120, "output": 9, "cached": 90}, [a["usage"] for a in row["helpers"]])
        self.send("Now what?", provider="codex")
        self.idle()
        self.assertIn("this helper was stopped before it was done", self.turns("codex")[-1]["prompt"])
