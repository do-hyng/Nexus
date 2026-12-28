"""A close attempt can be cancelled, and an interrupted chat still has a timeline."""
import re
from unittest.mock import patch

from PySide6.QtWidgets import QMessageBox

from nexus_desktop.engine import Archive
from nexus_desktop.tests import test_sequences
from nexus_desktop.tests.test_chat_choices import ChoiceFixture
from nexus_desktop.tests.test_desktop import QT
from nexus_desktop.tests.test_model_access import choose
from nexus_desktop.widgets import TextView
from nexus_terminal import planner
from nexus_terminal.config import ConfigError


class InterruptedRestore(ChoiceFixture):
    def shown(self):
        return "\n".join(view.toPlainText() for view in self.win.thread_view.findChildren(TextView)
                         if view.isVisibleTo(self.win.thread_view))

    def cancel_close(self, fault):
        w = self.launch("codex")
        first = (("codex", "gpt-top"), "high", "read")
        self.pick(*first)
        target = self.chat("Target one")
        self.chat("Target two")
        w.new()
        self.idle()
        self.dialog.reset_mock()
        self.dialog.return_value = QMessageBox.StandardButton.No
        with patch.object(Archive, fault, side_effect=ConfigError("disk error")):
            self.chat("Other chat")
            if fault == "keep_choices":
                choose(w.composer.access, "manual")
                self.idle()
                self.assertTrue(w.choice_writer.pending())
            else:
                self.assertTrue(w.session.unstored)
            with patch("nexus_desktop.window.SLICE", 0):
                w.restore(target)
                self.wait(lambda: w.active_id == target)
                self.assertEqual(w.state, "loading")
                self.assertFalse(w.thread_area.updatesEnabled())
                with patch.object(w.bus, "submit") as hold:
                    w.usage.sync(force=True)
                    finish = hold.call_args.args[1]
                w.close()
                self.assertTrue(w.closing)
                finish((w.states["codex"], [], None), None)
                self.wait(lambda: not w.closing or w.bus.closed)
                self.assertFalse(w.bus.closed)
                self.idle()
                self.dialog.assert_called_once()
        with self.subTest("usage"):
            self.assertFalse(w.usage.pending)
            self.assertTrue(w.usage.reload.isEnabled())
        with self.subTest("drawing"):
            self.assertTrue(w.thread_area.updatesEnabled())
            self.assertEqual(re.findall("Target one|Target two|Other chat", self.shown()), ["Target one", "Target two"])
        with self.subTest("choices"):
            self.assertEqual(self.look(), (*first, "read"))
        self.chat("Next message")
        sent = self.turns("codex")[-1]
        self.assertEqual(self.connections()[-1]["scope"], "read-only")
        self.assertEqual((sent["model"], sent["effort"]), ("gpt-top", "high"))

    def test_cancel_close_during_restore_after_history_save_failed(self):
        self.cancel_close("record")

    def test_cancel_close_during_restore_after_choice_save_failed(self):
        self.cancel_close("keep_choices")

    def replay(self, ending, resume, history):
        w = self.launch("codex", "agy")
        self.models = w.catalogs
        steps = [["add", False, "shown"], ["ask", [True], True], ["add", False, "shown"],
                 ["ask", [True], True], ["add", False, "shown"], [ending]]
        order = [["codex", "new", steps]]
        if resume:
            order.append(["agy", resume, []])
        test_sequences.Sequences.run_order(self, order, history)
        saved, = Archive(w.store.path, w.session.cwd).list()
        w.restore(saved["id"])
        self.idle()
        expected = ["W1", "W2", "W3", "W4", "W5", "W6"]
        if resume == "new":
            expected.append("W7")
        self.assertEqual(re.findall(r"\bW\d+\b", self.shown()), expected)

    def test_replies_and_additions_after_crash(self):
        self.replay("kill", "", True)

    def test_replies_and_additions_after_failure_and_retry(self):
        self.replay("fail", "retry", True)

    def test_replies_and_additions_in_a_stopped_short_record(self):
        self.replay("stop", "new", False)

    def test_equal_words_on_both_attempts_and_a_literal_addition_marker(self):
        w = self.launch()
        literal = f"Typed\n\n{planner.ADDED}\nby the user"
        question = {"text": "Which?", "asked": True}
        plan = planner.Plan("Start", "question", "normal", "auto", [], sizes=[])
        plan.dialog.append({"question": question, "answer": "Same"})
        planner.add_requests(plan, 0, ["Same", literal])
        turn = {"request": plan.request, "sizes": plan.sizes, "added": plan.added,
                "answers": [question], "events": [(1, "", "Same"), (1, "", "Same")]}
        list(w.draw_turns([turn]))
        QT.processEvents()
        self.assertEqual(self.shown(), "\n".join(("Start", "Which?", "Same", "Same", literal, "Same")))
