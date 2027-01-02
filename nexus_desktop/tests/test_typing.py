"""Enter and typing belong to the chat on screen, even while earlier work is settling."""
import threading
from unittest.mock import patch

from PySide6.QtCore import QCoreApplication, Qt
from PySide6.QtGui import QGuiApplication, QInputMethodEvent
from PySide6.QtTest import QTest

from nexus_desktop.tests import test_waiting
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_desktop.widgets import Request
from nexus_terminal import providers, workers
from nexus_terminal.config import ConfigError, PROVIDERS
from nexus_terminal.sessions import Journal, writing


class Typing(DesktopFixture):
    access = test_waiting.Waiting.access
    pick = test_waiting.Waiting.pick
    shown = test_waiting.Waiting.shown

    def enter(self, text="", *, send=True):
        editor = self.win.composer.editor
        QTest.keyClicks(editor, text)
        if send:
            QTest.keyClick(editor, Qt.Key.Key_Return)

    def pause(self, owner, method, *, fail=False):
        original = getattr(owner, method)
        gate = threading.Event()
        self.addCleanup(gate.set)

        def slow(*args, **kwargs):
            if not gate.wait(60) or fail:
                raise ConfigError("Simulated failure")
            return original(*args, **kwargs)

        self.enterContext(patch.object(owner, method, slow))
        return gate

    def test_enter_during_preparation_joins_once_and_keeps_the_next_draft(self):
        for main in PROVIDERS:
            with self.subTest(main=main):
                self.state(**{main: {} if main == "agy" else {"mode": "await_addition"}})
                w = self.launch(*PROVIDERS)
                before = len(self.turns(main))
                gate = self.pause(w.session, "prepare")
                if main == "agy":
                    turn = self.pause(workers.Worker, "turn")
                self.send("First", provider=main)
                self.enter("Second")
                self.enter("Third", send=False)
                gate.set()
                if main == "agy":  # ACP takes the addition only after the first reply.
                    self.wait(lambda: w.accept and not w.adding)
                    turn.set()
                self.idle()
                self.assertEqual(w.composer.editor.toPlainText(), "Third")
                self.assertEqual(self.shown().count("Second"), 1)
                self.assertEqual(w.session.journal.rounds, 1)
                self.assertEqual(len(self.turns(main)) - before, 2 if main == "agy" else 1)
                self.assertIn("Second", self.turns(main)[-1]["prompt"] if main == "agy" else
                              next(c["addition"] for c in self.calls(main) if "addition" in c))
                w.close()

    def test_a_pending_and_an_applied_permission_agree_while_the_insert_is_late(self):
        w = self.launch("codex")
        gate = self.pause(Journal, "enqueue")
        turn = self.pause(workers.Worker, "turn")
        self.send("First")
        self.wait(lambda: w.accept)
        self.enter("Second")
        self.enter("Third")
        self.access("read")
        self.enter("Draft", send=False)
        self.assertFalse(w.chat.routing().same)
        turn.set()
        self.wait(lambda: w.state == "idle")
        self.assertTrue(w.adding)
        self.assertFalse(w.chat.routing().same)
        gate.set()
        self.idle()
        self.assertEqual(w.composer.editor.toPlainText(), "Second\n\nThird\n\nDraft")
        self.assertEqual(len(self.turns("codex")), 1)

    def test_question_enter_while_writing_does_not_accept_the_default(self):
        for name in ("codex", "claude"):
            self.state(**{name: {"mode": "native_question"}})
            w = self.launch(name)
            gate = self.pause(w.session, "execute_gui")
            self.send("Choose", provider=name)
            self.wait(lambda: w.state == "running")
            self.enter("My draft", send=False)
            gate.set()
            self.wait(lambda: w.chat.inquiry is not None)
            ticket = w.chat.inquiry
            self.enter()
            self.assertIsNone(ticket.answer)
            self.assertEqual(w.chat.messages.waiting, "My draft")
            self.assertEqual(w.composer.editor.toPlainText(), "")
            self.assertTrue(w.chat.messages.early)
            w.stop()
            self.idle()
            self.assertEqual(w.composer.editor.toPlainText(), "My draft")
            w.close()

    def test_a_message_before_a_retry_confirmation_stays_with_that_task_after_a_switch(self):
        self.state(codex={"mode": "noend", "text": ""})
        w = self.launch("codex", "claude", language="en")
        self.send("Draw a page", provider="codex")
        self.idle()
        self.state(codex={"mode": "await_addition"})
        gate = self.pause(w.session, "prepare")
        w.chat.retry()
        self.enter("Use blue")
        gate.set()
        self.wait(lambda: w.prompt)
        self.pick("claude")
        self.assert_waits(w.chat.queue.held[-1])
        hint = w.hint.text()
        w.prompt.yes.click()
        self.idle()
        self.assertEqual(hint, "Respond to this request before sending a message.")
        self.assertEqual([c["addition"] for c in self.calls("codex") if "addition" in c], ["Use blue"])
        self.assertFalse(self.turns("claude"))

    def test_stopping_does_not_promise_the_waiting_message_to_the_next_ai(self):
        w = self.launch("codex", "claude", language="en")
        gate = self.pause(w.session, "prepare")
        self.send("Draw", provider="codex")
        self.pick("claude")
        self.enter("Use blue")
        w.stop()
        self.assert_waits(w.chat.queue.held[-1])
        hint = w.hint.text()
        gate.set()
        self.idle()
        self.assertNotIn("Claude", hint)
        self.assertEqual(w.composer.editor.toPlainText(), "Draw\n\nUse blue")

    def test_no_handover_shortcut_during_a_save_and_permission_always_named(self):
        self.state(codex={"mode": "slow_steer", "taken": True})
        w = self.launch("codex", "claude", language="en")
        gate = self.pause(Journal, "enqueue")
        self.send("First")
        self.wait(lambda: w.accept)
        self.enter("Second")
        self.pick("claude")
        self.access("read")
        self.enter("Third")
        tip = w.hint.text()
        self.assert_waits(w.chat.queue.held[-1])
        gate.set()
        self.wait(lambda: not w.adding and any(c.get("waiting_for_stop") for c in self.calls("codex")))
        self.assertIn("Ctrl+Enter", w.hint.text())
        w.stop()
        self.idle()
        self.assertNotIn("Ctrl+Enter", tip)
        self.assertIn("Read-only", tip)
        self.assertIn("Claude", tip)

    def test_ctrl_enter_twice_before_the_first_checkpoint_never_stops_the_task(self):
        self.state(codex={"mode": "await_addition"})
        w = self.launch("codex", "claude", language="en")
        gate = self.pause(w.session, "execute_gui")
        self.send("First", provider="codex")
        self.wait(lambda: w.state == "running")
        self.enter("Second", send=False)
        for _ in range(2):
            QTest.keyClick(w.composer.editor, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
        state = w.state
        line = w.hint.text()
        self.assertTrue(w.chat.messages.early)
        self.assert_waits(w.chat.queue.held[-1])
        self.pick("claude")
        self.access("read")
        self.assertTrue(w.chat.messages.early)  # it still joins the task it was written for
        gate.set()
        self.idle()
        self.assertEqual(state, "running")
        self.assertNotIn("Ctrl", line)
        self.assertEqual([c["addition"] for c in self.calls("codex") if "addition" in c], ["Second"])
        self.assertFalse(self.turns("claude"))
        self.assertEqual(w.session.journal.rounds, 1)

    def test_permission_hint_predicts_the_next_enter_with_an_early_message(self):
        w = self.launch("codex", language="en")
        gate = self.pause(w.session, "execute_gui")
        self.send("First")
        self.wait(lambda: w.state == "running")
        self.enter("Second")
        before = w.hint.text()
        self.access("read")
        after = w.hint.text()
        self.assertTrue(w.chat.messages.early)
        self.assert_waits(w.chat.queue.held[-1])
        self.enter("Third")
        gate.set()
        self.idle()
        self.assertEqual(before, "↑ to edit the waiting message")
        self.assertIn("after this task with Read-only", after)
        self.assertEqual(self.turns()[-1]["prompt"], "Second\n\nThird")
        self.assertEqual([c["scope"] for c in self.connections()], ["workspace-write", "read-only"])

    def test_a_new_choice_joins_the_early_text_and_both_follow_the_last_pick(self):
        w = self.launch(*PROVIDERS, language="en")
        gate = self.pause(w.session, "prepare")
        self.send("First", provider="codex")
        tip = w.hint.text()
        self.enter("Second")
        self.pick("claude")
        self.enter("Third")
        self.pick("agy")
        self.assert_waits(w.chat.queue.held[-1])
        line = w.hint.text()
        self.enter("Another draft", send=False)
        gate.set()
        self.idle()
        self.assertEqual(w.composer.editor.toPlainText(), "Another draft")
        self.assertIn("↑", line)
        self.assertEqual(tip, "")  # Enter does what it always does, so nothing has to be said about it
        self.assertFalse(self.turns("claude"))
        self.assertIn("Second\n\nThird", self.turns("agy")[-1]["prompt"])
        self.assertEqual(w.session.journal.rounds, 2)

    def test_a_failed_start_keeps_retry_and_returns_an_early_message_before_new_typing(self):
        w = self.launch("codex")
        gate = self.pause(w.session, "prepare")
        with patch.object(w.session, "_probe", return_value=providers.Status("codex", "login", "Sign in")):
            self.send("First")
            self.enter("Second")
            self.enter("Third", send=False)
            gate.set()
            self.idle()
        self.assertTrue(w.session.retryable)
        self.assertEqual(w.session.pending[0].request, "First")
        self.assertEqual(w.composer.editor.toPlainText(), "Second\n\nThird")
        self.assertFalse(self.turns())
        w.chat.retry()
        self.idle()
        self.assertEqual(self.turns()[-1]["prompt"], "First")
        self.assertEqual(w.composer.editor.toPlainText(), "Second\n\nThird")

    def test_an_early_addition_keeps_its_destination_and_the_draft_after_two_questions(self):
        self.state(codex={"mode": "native_question", "await_addition_at": [1]})
        w = self.launch("codex", "claude")
        gate = self.pause(w.session, "prepare")
        self.send("Choose a style", provider="codex")
        self.enter("Keep the logo")
        self.pick("claude")
        self.access("read")
        self.enter("New draft", send=False)
        gate.set()
        self.wait(lambda: w.chat.inquiry is not None)
        self.assertEqual(w.composer.editor.toPlainText(), "New draft")
        self.mouse(w.chat.choices.rows[1][0])
        self.wait(lambda: w.chat.inquiry and w.chat.inquiry.current == 2)
        QTest.keyClicks(w.chat.choices.editor, "Gallery")
        QTest.keyClick(w.chat.choices.editor, Qt.Key.Key_Return)
        self.idle()
        self.assertEqual(w.composer.editor.toPlainText(), "New draft")
        self.assertEqual(self.shown().count("Keep the logo"), 1)
        self.assertFalse(self.turns("claude"))
        self.assertEqual(w.session.journal.rounds, 1)

    def test_a_long_addition_stays_in_the_editor_and_up_works_before_start(self):
        w = self.launch("codex")
        gate = self.pause(w.session, "prepare")
        self.send("First")
        self.enter("Second")
        QTest.keyClick(w.composer.editor, Qt.Key.Key_Up)
        self.assertEqual(w.composer.editor.toPlainText(), "Second")
        self.enter()
        with patch("nexus_desktop.messages.MAX_REQUEST", 10):
            self.enter("Third")
        self.assertEqual(w.composer.editor.toPlainText(), "Third")
        self.assertEqual(w.chat.messages.waiting, "Second")
        w.stop()
        gate.set()
        self.idle()
        self.assertEqual(w.composer.editor.toPlainText(), "First\n\nSecond\n\nThird")
        self.assertFalse(self.turns())

    def test_loading_uses_the_destination_for_early_start_and_keeps_keys(self):
        w = self.launch("codex", "claude", language="en")
        self.send("First", provider="claude", model="claude-sonnet-9-9")
        self.idle()
        sid = w.active_id
        for method, name in (("reset", "codex"), ("open_saved", "claude")):
            with self.subTest(method=method):
                self.state(**{name: {"opening": "ok"}})
                before = len(self.turns())
                gate = self.pause(w.session, method)
                if method == "reset":
                    w.new()
                else:
                    w.restore(sid)
                self.assertEqual(w.state, "loading")
                self.enter("Immediately")
                QTest.qWait(30)
                self.assertIn("moment", w.hint.text())
                gate.set()
                self.idle()
                self.assertEqual(w.composer.editor.toPlainText(), "Immediately")
                self.wait(lambda: name in w.session.pool.hot)
                self.assertEqual(w.composer.provider.service(), name)
                self.assertEqual(len(self.turns()), before)
                self.enter()
                self.idle()
                self.assertEqual(self.turns(name)[-1]["prompt"], "Immediately")

    def test_failed_open_returns_the_old_draft_before_new_typing(self):
        w = self.launch("codex")
        self.enter("Older", send=False)
        gate = self.pause(w.session, "open_saved", fail=True)
        w.restore("missing")
        self.enter("Newer")
        gate.set()
        self.idle()
        self.assertEqual(w.composer.editor.toPlainText(), "Older\n\nNewer")
        self.assertFalse(self.turns())

    def test_preparation_failure_and_failed_lock_return_all_three_messages(self):
        for failed in ("prepare", "lock"):
            with self.subTest(failed=failed):
                w = self.launch("codex")
                gate = self.pause(w.session, "prepare", fail=failed == "prepare")
                self.send("First")
                self.enter("Second")
                self.enter("Third", send=False)
                with writing(w.session.cwd):
                    gate.set()
                    self.idle()
                self.assertEqual(w.composer.editor.toPlainText(), "First\n\nSecond\n\nThird")
                self.assertFalse(w.chat.messages.waiting or self.turns())
                w.close()

    def test_folder_queue_permissions_and_escape_with_new_typing(self):
        self.state(codex={"mode": "ask"})
        w = self.launch("codex", "claude", language="en")
        self.private_folder()
        self.send("Writer", provider="codex")
        first = w.chat
        self.wait(lambda: first.prompt)
        w.new()
        self.send("First", provider="codex")
        self.wait(lambda: w.state == "queued")
        self.pick("claude")
        self.access("manual")
        self.enter("Second")
        hint = w.hint.text()
        self.assert_waits(w.chat.queue.held[-1])
        self.enter("Third", send=False)
        QTest.keyClick(w.composer.editor, Qt.Key.Key_Escape)
        first.prompt.no.click()
        self.wait(lambda: not w.has_work())
        self.assertIn("waiting to start", hint)
        self.assertIn("↑", hint)
        self.assertNotIn("Ctrl+Enter", hint)
        self.assertEqual(w.composer.editor.toPlainText(), "First\n\nSecond\n\nThird")
        self.assertEqual(len(self.turns()), 1)

    def test_permission_change_during_preparation(self):
        w = self.launch("codex", "claude", language="en")
        self.access("read")
        gate = self.pause(w.session, "prepare")
        self.send("First", provider="codex")
        self.pick("claude")
        self.access("auto")
        hint = w.hint.text()
        gate.set()
        self.idle()
        self.assertIn("waiting to start", hint)
        self.assertEqual(self.connections()[-1]["scope"], "workspace-write")
        self.assertFalse(self.turns("claude"))

    def test_close_cancels_a_request_and_its_early_follow_up(self):
        w = self.launch("codex", language="en")
        gate = self.pause(w.session, "prepare")
        self.send("Still preparing")
        self.enter("Second")
        self.dialog.reset_mock()
        w.close()
        gate.set()
        self.wait(lambda: w.bus.closed)
        self.dialog.assert_not_called()
        self.assertFalse(self.turns())

    def test_stopping_during_retry_or_compact_preparation_keeps_both_drafts(self):
        for retry in (False, True):
            with self.subTest(retry=retry):
                self.state(codex={"mode": "quota" if retry else "ok"})
                w = self.launch("codex", language="en")
                self.send("First")
                self.idle()
                before = len(self.turns())
                gate = self.pause(w.session, "prepare")
                if retry:
                    w.chat.retry()
                else:
                    self.enter("/compact")
                self.assertEqual(w.state, "planning")
                self.enter("Second")
                w.stop()
                with patch.object(w, "open_permissions") as picker:
                    self.enter("/permissions")
                    picker.assert_not_called()
                hint = w.hint.text()
                gate.set()
                self.idle()
                self.assertEqual(w.composer.editor.toPlainText(), "Second\n\n/permissions")
                self.assertIn("moment", hint)
                self.assertFalse(w.chat.messages.waiting)
                self.assertEqual(len(self.turns()), before)
                w.close()

    def test_stop_with_an_early_message_clears_the_followup_hint(self):
        w = self.launch("codex", language="en")
        gate = self.pause(w.session, "execute_gui")
        self.send("First")
        self.wait(lambda: w.state == "running")
        self.enter("Second")
        self.assertEqual(w.hint.text(), "↑ to edit the waiting message")
        w.stop()
        self.enter("Third", send=False)
        gate.set()
        self.idle()
        self.assertEqual(w.composer.editor.toPlainText(), "Second\n\nThird")
        self.assertEqual(w.hint.text(), "")

    def test_a_followup_that_misses_a_failed_task_leaves_retry_on_the_original_request(self):
        for main in PROVIDERS:
            for late, mode in ((True, "quota"), (False, "noend")):
                with self.subTest(main=main, late=late):
                    self.missed_failure(main, late, mode)

    def missed_failure(self, main, late, mode):
        self.state(**{main: {"mode": mode, "text": ""}})
        w = self.launch(*PROVIDERS)
        before = len(self.turns(main))
        start = self.pause(w.session, "prepare")
        store = self.pause(Journal, "enqueue")
        # The task has closed its inbox. Its completion can reach the window before or after the save.
        finish = self.pause(w.session, "keep_attempt")
        self.send("First", provider=main)
        self.enter("Second")
        self.enter("Third", send=False)
        start.set()
        self.wait(lambda: w.adding)
        if late:
            finish.set()
            self.wait(lambda: w.state == "idle")
        else:
            self.wait(lambda: w.session.journal.state in ("paused", "uncertain"))
        store.set()
        self.wait(lambda: not w.adding)
        finish.set()
        self.idle()
        self.assertEqual(w.session.pending[0].request, "First")
        self.assertTrue(w.resume.isVisible())
        self.assertEqual(w.composer.editor.toPlainText(), "Second\n\nThird")
        self.assertEqual(len(self.turns(main)) - before, 1)
        w.close()

    def test_failed_store_restores_followups_before_a_newer_draft(self):
        self.state(claude={"mode": "await_interrupt"})
        w = self.launch("claude")
        self.send("First")
        self.wait(lambda: w.accept and self.turns("claude"))
        gate = self.pause(Journal, "enqueue", fail=True)
        self.enter("Second")
        self.assertTrue(w.adding)
        self.enter("Third")
        self.enter("Fourth", send=False)
        gate.set()
        self.wait(lambda: not w.adding)
        w.stop()
        self.idle()
        self.assertEqual(w.composer.editor.toPlainText(), "Second\n\nThird\n\nFourth")
        self.assertNotIn("Second", self.shown())
        self.assertEqual(len(self.turns()), 1)

    def test_closed_inbox_never_redirects_a_message_or_clears_new_keys(self):
        for late in (False, True):
            for change in ("permission", "model", "same"):
                with self.subTest(late=late, change=change):
                    self.inbox_closed(late, change)

    def inbox_closed(self, late, change):
        w = self.launch("codex", "claude")
        self.access("read")
        before = len(self.turns())
        closed, finish = threading.Event(), threading.Event()
        incoming = Journal.incoming

        def close(journal, close=False):
            rows = incoming(journal, close)
            if close and not closed.is_set():
                closed.set()
                finish.wait(60)
            return rows

        store = self.pause(Journal, "enqueue")
        with patch.object(Journal, "incoming", close):
            try:
                self.send("First", provider="codex")
                self.wait(lambda: closed.is_set() and w.accept)
                self.enter("Second")
                if late:
                    finish.set()
                    self.wait(lambda: w.state == "idle")
                if change == "permission":
                    self.access("auto")
                elif change == "model":
                    self.pick("claude")
                if change != "same":
                    self.enter("One more")
                self.enter("Third", send=False)
                store.set()
                self.wait(lambda: not w.adding)
            finally:
                store.set()
                finish.set()
                self.idle()
        self.assertEqual(len(self.turns()) - before, 2 if change == "same" else 1)
        self.assertEqual(w.composer.editor.toPlainText(), "Third" if change == "same" else "Second\n\nOne more\n\nThird")
        visible = [item.view.toPlainText() for item in w.thread_view.findChildren(Request) if item.isVisible()]
        self.assertEqual(visible.count("Second"), int(change == "same"))
        w.close()

    def test_undo_after_up_or_stop_keeps_the_returned_message(self):
        for up in (True, False):
            with self.subTest(up=up):
                w = self.launch("codex")
                editor = w.composer.editor
                gate = self.pause(w.session, "execute_gui")
                self.send("First")
                self.wait(lambda: w.state == "running")
                self.enter("Second")
                if up:
                    QTest.keyClick(editor, Qt.Key.Key_Up)
                    self.assertEqual(editor.toPlainText(), "Second")
                w.stop()
                gate.set()
                self.idle()
                self.enter(" message", send=False)
                self.assertEqual(editor.toPlainText(), "Second message")
                QTest.keyClick(editor, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
                result = editor.toPlainText()
                w.close()
                self.assertEqual(result, "Second")

    def test_a_question_keeps_the_last_korean_syllable_with_the_draft(self):
        self.state(claude={"mode": "native_question"})
        w = self.launch("claude")
        editor = w.composer.editor
        gate = self.pause(w.session, "execute_gui")
        self.send("Choose a style")
        self.wait(lambda: w.state == "running")
        event = QInputMethodEvent("인", [])
        event.setCommitString("로그")
        QCoreApplication.sendEvent(editor, event)

        def windows_reset():
            commit = QInputMethodEvent()
            commit.setCommitString(editor.textCursor().block().layout().preeditAreaText())
            QCoreApplication.sendEvent(editor, commit)

        with patch.object(QGuiApplication.inputMethod(), "reset", windows_reset):
            gate.set()
            self.wait(lambda: w.chat.inquiry is not None)
        self.assertEqual(editor.toPlainText(), "로그")
        self.assertTrue(editor.composing)
        self.assertEqual(w.chat.choices.editor.toPlainText(), "")
        self.assertFalse(w.composer.surface.isHidden())
        windows_reset()  # the syllable is complete before the list takes the place of the input
        self.wait(lambda: w.composer.surface.isHidden(), 3)
        QTest.keyClick(w.focusWidget(), Qt.Key.Key_Down)
        QTest.keyClick(w.focusWidget(), Qt.Key.Key_Return)
        self.wait(lambda: w.chat.inquiry and w.chat.inquiry.current == 2)
        QTest.keyClicks(w.focusWidget(), "Gallery")
        QTest.keyClick(w.focusWidget(), Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
        self.idle()
        self.assertEqual(editor.toPlainText(), "로그인")

    def test_stop_returns_both_messages_while_korean_is_being_composed(self):
        w = self.launch("codex")
        editor = w.composer.editor
        steps = [("ㅇ", ""), ("아", ""), ("안", ""), ("ㄴ", "안"), ("녀", ""), ("녕", ""), ("", "녕")]

        def type_korean(sequence):
            for preedit, committed in sequence:
                event = QInputMethodEvent(preedit, [])
                if committed:
                    event.setCommitString(committed)
                QCoreApplication.sendEvent(editor, event)

        for at in (1, 3, 4, 6, 7):
            with self.subTest(at=at):
                gate = self.pause(w.session, "prepare")
                self.send("First")
                self.enter("Second")
                w.stop()
                type_korean(steps[:at])
                gate.set()
                self.idle()
                pending = editor.textCursor().block().layout().preeditAreaText()
                type_korean(steps[at:])
                self.assertEqual(editor.toPlainText(), "First\n\nSecond\n\n안녕")
                self.assertEqual(pending, steps[at - 1][0])
                self.assertFalse(editor.document().firstBlock().layout().preeditAreaText())
        self.assertFalse(self.turns())

    def test_failed_preparation_keeps_the_caret_and_undo_in_a_new_draft(self):
        w = self.launch("codex")
        editor = w.composer.editor
        gate = self.pause(w.session, "prepare", fail=True)
        self.send("First")
        self.enter("Newer", send=False)
        QTest.keyClick(editor, Qt.Key.Key_Left)
        gate.set()
        self.idle()
        self.assertEqual(editor.textCursor().position(), len("First\n\nNewe"))
        editor.undo()
        self.assertEqual(editor.toPlainText(), "Newer")
        editor.undo()
        self.assertEqual(editor.toPlainText(), "")
