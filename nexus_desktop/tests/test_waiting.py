"""A message for the next turn waits for the running task, or stops it with Ctrl+Enter."""
import threading
import unittest
from itertools import product
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtTest import QTest

from nexus_desktop import modes
from nexus_desktop.engine import DesktopSession, edit_preferences
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_desktop.tests.test_failed_lookup import PICKED
from nexus_desktop.tests.test_interface import contrast
from nexus_desktop.visuals import C
from nexus_desktop.widgets import Request, TextView
from nexus_terminal.config import ConfigError
from nexus_terminal.providers import LABELS
from nexus_terminal.sessions import Journal

CTRL = Qt.KeyboardModifier.ControlModifier


class Waiting(DesktopFixture):
    def start(self, delay=2., **more):
        """Codex works. Claude is picked for what comes next."""
        self.state(codex={"text": "코덱스 결과", "delay": delay, **more}, claude={"text": "클로드 결과"})
        w = self.launch("codex", "claude")
        self.send("첫 작업")
        self.wait(lambda: w.accept and self.turns("codex"))
        self.pick("claude")
        return w

    def pick(self, provider, page=None):
        box = (page or self.win).composer.provider
        box.select_choice(next((box.itemData(i), box.itemData(i, box.MODEL)) for i in range(box.count())
                               if box.itemData(i) == provider))

    def type(self, text, key=Qt.Key.Key_Return, modifier=Qt.KeyboardModifier.NoModifier):
        editor = self.win.composer.editor
        if text:
            editor.setPlainText(text)
        QTest.keyClick(editor, key, modifier)

    def shown(self):
        area = self.win.thread_view
        views = [view for view in area.findChildren(TextView) if not view.isHidden()]
        return "\n".join(v.toPlainText() for v in sorted(views, key=lambda v: v.mapTo(area, v.rect().topLeft()).y()))

    def order(self):
        return [t["prompt"].split("\n")[-1] for t in self.turns("claude")]

    def test_enter_as_the_answer_ends(self):
        for main, end in product(PICKED, ("ok", "stop", "quota", "noend")):
            with self.subTest(main=main, end=end):
                self.at_end(main, end)

    def at_end(self, main, end):
        self.state(**{main: {"mode": "ok" if end == "stop" else end, "text": "What should I do next?"}})
        w = self.launch(main)
        self.access("read")
        model, effort = PICKED[main]
        before = len(self.turns(main))
        emit, release = w.session.send_event, threading.Event()

        def closing(kind, data):
            emit(kind, data)
            if kind == "result":
                release.wait(60)  # the window has the result, but the worker has not finished yet

        with patch.object(w.session, "send_event", closing):
            self.send("First task", provider=main, model=model, effort=effort)
            try:
                self.wait(lambda: w.activity.answers)
                self.assertEqual((w.state, w.accept, w.adding), ("running", False, False))
                self.assertEqual(w.activity.answers[-1]["ok"], end in ("ok", "stop"))
                self.state()
                if end == "ok":
                    self.type("/compact")
                    self.assertFalse(w.chat.messages.waiting)
                    self.assertEqual(w.composer.editor.toPlainText(), "/compact")
                self.type("    Next task")
                self.assertEqual(w.composer.editor.toPlainText(), "")
                self.assertEqual(w.chat.messages.waiting, "    Next task")
                self.type("")  # another Enter without text must not send it twice
                if end == "ok":
                    source = self.project / "Notes\u00a01.txt"
                    source.write_text("Private", encoding="utf-8")
                    w.composer.editor.attach([str(source)])
                    self.type("")
                    self.assertIn(source.name, w.chat.messages.waiting)
                expected = w.chat.messages.waiting
                if end == "stop":
                    w.stop()
            finally:
                release.set()
                self.idle()
        self.assertFalse(w.chat.messages.waiting)
        calls = self.turns(main)[before:]
        if end == "stop":
            self.assertEqual(len(calls), 1)
            self.assertEqual(w.composer.editor.toPlainText(), "    Next task")
        else:
            self.assertEqual(len(calls), 2)
            self.assertEqual(sum(t["prompt"].count("Next task") for t in calls), 1)
            self.assertTrue(calls[-1]["prompt"].endswith(expected), calls[-1]["prompt"])
            self.assertEqual((calls[-1]["model"], calls[-1]["effort"]), (model, effort))
            self.assertEqual(w.session.planned_mode, "read")
            self.assertEqual(w.session.journal.rounds, 2)
        w.close()

    def test_inbox_closes_before_the_addition_is_stored(self):
        for main, late in product(PICKED, (False, True)):
            with self.subTest(main=main, callback_after_finish=late):
                w = self.launch(main)
                before = len(self.turns(main))
                incoming, enqueue = Journal.incoming, Journal.enqueue
                closed, finish, store = threading.Event(), threading.Event(), threading.Event()

                def close(journal, close=False):
                    rows = incoming(journal, close)
                    if close and not closed.is_set():
                        closed.set()
                        finish.wait(60)
                    return rows

                def slow(journal, *args):
                    store.wait(60)
                    return enqueue(journal, *args)

                with patch.object(Journal, "incoming", close), patch.object(Journal, "enqueue", slow):
                    self.send("First task", provider=main)
                    try:
                        self.wait(lambda: closed.is_set() and w.accept)
                        self.type("One more thing")
                        self.assertTrue(w.adding)
                        self.type("")
                        self.assertFalse(w.chat.messages.waiting)
                        if late:
                            finish.set()
                            self.wait(lambda: w.state == "idle")
                        store.set()
                        self.wait(lambda: not w.adding)
                    finally:
                        store.set()
                        finish.set()
                        self.idle()
                calls = self.turns(main)[before:]
                self.assertEqual(len(calls), 2)
                self.assertEqual(calls[-1]["prompt"], "One more thing")
                self.assertFalse(w.chat.messages.waiting)
                self.assertEqual(w.composer.editor.toPlainText(), "")
                w.close()

    def test_it_starts_by_itself_after_the_task(self):
        w = self.start(0, wait_for_release=True)
        self.type("제목을 바꿔줘")
        self.assertEqual((w.state, w.composer.editor.toPlainText(), self.turns("claude")), ("running", "", []))
        self.wait(lambda: w.chat.queue.held[0].isVisible())
        self.assert_waits(w.chat.queue.held[-1])
        self.assertEqual(w.hint.text(), "Enter로 Claude · 자동 차례에 예약 · Ctrl+Enter로 지금 넘기기 · ↑로 대기 중인 메시지 되돌리기")
        self.type("색도")
        self.assertEqual(w.chat.messages.waiting, "제목을 바꿔줘\n\n색도")
        w.composer.editor.setPlainText("다음에 쓸 말")
        (self.bin / "release").touch()
        self.wait(lambda: self.turns("claude"))
        self.idle()
        self.assertFalse(w.chat.messages.waiting)
        self.assertEqual(w.composer.editor.toPlainText(), "다음에 쓸 말")
        prompt = self.turns("claude")[-1]["prompt"]
        self.assertIn("코덱스 결과", prompt)
        self.assertTrue(prompt.endswith("제목을 바꿔줘\n\n색도"))
        self.assertEqual([len(self.turns(p)) for p in ("codex", "claude")], [1, 1])
        self.assertEqual(w.session.journal.rounds, 2)
        QTest.qWait(50)
        shown = self.shown()
        self.assertLess(shown.index("코덱스 결과"), shown.index("제목을 바꿔줘"))
        self.assertEqual(shown.count("제목을 바꿔줘"), 1)
        for item in w.thread_view.findChildren(Request):
            self.assert_waits(item, False)

    def test_what_waits_is_faded_in_both_themes_and_gets_its_ink_back_once_it_is_sent(self):
        w = self.start(0, wait_for_release=True)
        file = self.project / "plan.txt"
        file.write_text("x", encoding="utf-8")
        w.composer.editor.setPlainText("Look at ")
        w.composer.editor.moveCursor(QTextCursor.MoveOperation.End)
        self.drop(file)
        self.enter()
        item = w.chat.queue.held[0]
        for name in ("light", "dark", "light"):
            w.save(lambda d: edit_preferences(d, theme=name))
            self.assert_waits(item)
            self.assertIn(f"color:{C.muted};", item.view.styleSheet())
            self.assertGreaterEqual(contrast(C.muted, C.request), 4.5)  # faded, and still easy to read
        (self.bin / "release").touch()
        self.wait(lambda: self.turns("claude"))
        self.idle()
        for name in ("dark", "light"):
            w.save(lambda d: edit_preferences(d, theme=name))
            for sent in w.thread_view.findChildren(Request):
                self.assert_waits(sent, False)
                self.assertIn(f"color:{C.text};", sent.view.styleSheet())

    def test_ctrl_enter_hands_it_over_now(self):
        for waits_first in (False, True):
            with self.subTest(waits_first=waits_first):
                w = self.start(0, mode="await_interrupt")
                if waits_first:
                    self.type("이어서 해줘")
                    self.type("", modifier=CTRL)
                else:
                    self.type("이어서 해줘", modifier=CTRL)
                self.wait(lambda: self.turns("claude") and w.state == "idle")
                prompt = self.turns("claude")[-1]["prompt"]
                self.assertIn("첫 작업", prompt)
                self.assertIn("cut off before the end (stopped by the user)", prompt)
                self.assertTrue(prompt.endswith("이어서 해줘"))
                w.close()

    def test_with_ctrl_enter_as_send_key_the_second_press_hands_over(self):
        w = self.start(30)
        w.save(lambda d: edit_preferences(d, send_key="ctrl"))
        self.type("이어서 해줘", modifier=CTRL)
        self.assertEqual((w.state, w.chat.messages.waiting), ("running", "이어서 해줘"))
        self.type("", modifier=CTRL)
        self.wait(lambda: self.turns("claude") and w.state == "idle")

    def test_up_and_escape_return_the_words(self):
        w = self.start(30)
        self.type("하나 더")
        self.type("", Qt.Key.Key_Up)
        self.assertEqual((w.chat.queue.held, w.composer.editor.toPlainText(), w.state), ([], "하나 더", "running"))
        self.type("")
        w.composer.editor.setPlainText("쓰던 말")
        QTest.keyClick(w.composer.editor, Qt.Key.Key_Escape)
        self.idle()
        QTest.qWait(200)
        self.assertEqual((w.state, w.chat.queue.held), ("idle", []))
        self.assertEqual(w.composer.editor.toPlainText(), "하나 더\n\n쓰던 말")
        self.assertFalse(self.turns("claude"))

    def test_a_failed_task_passes_on_too(self):
        w = self.start(1.5, mode="quota")
        self.type("네가 이어서 해줘")
        self.wait(lambda: self.turns("claude"))
        self.idle()
        self.assertEqual(self.order(), ["네가 이어서 해줘"])
        self.assertFalse(w.chat.messages.waiting)

    def test_the_same_model_still_gets_messages_during_the_task(self):
        for modifier in (Qt.KeyboardModifier.NoModifier, CTRL):
            with self.subTest(modifier=modifier):
                w = self.start(1.5)
                w.composer.provider.select_choice((None, None))
                self.type("이것도", modifier=modifier)
                self.assertFalse(w.chat.messages.waiting)
                self.idle()
                self.assertFalse(self.turns("claude"))
                self.assertIn("이것도", self.shown())
                w.close()

    def test_a_lost_record_keeps_the_permission_and_returns_the_words(self):
        for later in (False, True):
            with self.subTest(later=later):
                w = self.launch("codex", "claude")
                w.save(lambda d: modes.set_access(d, w.session.cwd, w.session.journal.scope, "manual"))
                w.close()
                w = self.start(1.5) if later else None
                if not later:
                    self.state(codex={"text": "a", "delay": 1.5}, claude={"text": "b"})
                    w = self.launch("codex", "claude")
                    w.session.access.select("read", w.session.cwd)
                    self.send("첫 작업")
                    self.wait(lambda: w.accept and self.turns("codex"))
                    self.pick("claude")
                else:
                    w.composer.access.pick("read")
                    w.composer.access.activated.emit(w.composer.access.currentIndex())
                before = len(self.turns("claude"))
                self.type("읽고 알려줘")
                with patch.object(DesktopSession, "_execute", side_effect=None, autospec=True), \
                        patch.object(Journal, "incoming", side_effect=ConfigError("기록 오류")):
                    self.idle()
                self.assertEqual(len(self.turns("claude")), before)
                self.assertEqual(w.composer.editor.toPlainText(), "읽고 알려줘")
                self.assertEqual(modes.mode_for(w), "read")
                w.composer.editor.clear()
                w.close()

    def test_waiting_during_a_question_can_be_recalled_and_handed_over_unless_approval_is_open(self):
        for mode, key in (("native_question", "enter"), ("native_question", "ctrl"), ("ask", "enter"), ("ask", "ctrl")):
            with self.subTest(mode=mode, key=key):
                self.state(codex={"mode": mode}, claude={"text": "b"})
                w = self.launch("codex", "claude")
                w.save(lambda d: edit_preferences(d, send_key=key))
                w.session.access.select("manual", w.session.cwd)
                before = len(self.turns("claude"))
                self.send("첫 작업", provider="codex")
                self.wait(lambda: w.chat.inquiry or w.prompt)
                self.pick("claude")
                w.chat.messages.waiting = "예약"
                w.chat.show_waiting()
                if mode == "ask":
                    self.type("", modifier=CTRL)
                    self.assertIsNotNone(w.prompt)
                    w.chat.take_back()
                    self.assertEqual((w.state, w.chat.messages.waiting, w.composer.editor.toPlainText()), ("running", "예약", ""))
                    w.stop()
                    self.idle()
                    self.assertEqual(w.composer.editor.toPlainText(), "예약")
                    self.assertEqual(len(self.turns("claude")), before)
                else:
                    w.chat.take_back()
                    self.assertEqual(w.composer.editor.toPlainText(), "예약")
                    self.assertFalse(w.chat.messages.waiting)
                    self.assertIsNotNone(w.chat.inquiry)
                    if key == "ctrl":  # The first Ctrl+Enter queues the recalled text.
                        self.type("", modifier=CTRL)
                        self.assertEqual((w.state, w.chat.messages.waiting), ("running", "예약"))
                    self.type("", modifier=CTRL)
                    self.idle()
                    self.assertEqual(len(self.turns("claude")), before + 1)
                    self.assertTrue(self.turns("claude")[-1]["prompt"].endswith("예약"))
                w.close()

    def test_stopping_while_the_folder_is_busy_returns_the_words(self):
        self.state(codex={"text": "a", "delay": 2.5}, claude={"text": "b"})
        w = self.launch("codex", "claude")
        self.private_folder()
        self.send("앞 작업", provider="codex")
        self.wait(lambda: w.accept)
        first = w.chat
        w.new()
        second = w.chat
        self.assertIsNot(first, second)
        self.pick("claude")
        for waited in (False, True):
            with self.subTest(waited=waited):
                if waited:
                    w.launch(second, "예약한 말", waited=True)
                else:
                    self.type("예약한 말")
                self.wait(lambda: second.state == "queued")
                w.composer.editor.setPlainText("쓰던 말")
                w.stop()
                self.assertEqual((second.state, w.composer.editor.toPlainText()), ("idle", "예약한 말\n\n쓰던 말"))
                self.assertFalse([r for r in second.thread_view.findChildren(Request) if not r.isHidden()])
                w.composer.editor.clear()
        self.wait(lambda: first.state == "idle")
        QTest.qWait(200)
        self.assertFalse(self.turns("claude"))

    def test_going_back_to_the_first_model_keeps_the_order(self):
        w = self.start(0, wait_for_release=True)
        self.type("먼저")
        w.composer.provider.select_choice((None, None))
        self.assert_waits(w.chat.queue.held[-1])
        self.assertIn("Codex · 자동 차례에 예약", w.hint.text())
        self.type("나중")
        self.assertEqual(w.chat.messages.waiting, "먼저\n\n나중")
        (self.bin / "release").touch()
        self.wait(lambda: len(self.turns("codex")) == 2)
        self.idle()
        self.assertTrue(self.turns("codex")[-1]["prompt"].endswith("먼저\n\n나중"))
        self.assertFalse(self.turns("claude"))

    def test_a_retry_with_another_model_picked_holds_messages_for_it(self):
        w = self.start(.2, mode="quota")
        self.wait(lambda: w.state == "idle" and w.session.pending)
        self.state(codex={"text": "코덱스 결과", "delay": 2}, claude={"text": "클로드 결과"})
        w.chat.retry()
        self.wait(lambda: w.state == "running" or w.prompt)
        if w.prompt:
            w.prompt.yes.click()
        self.wait(lambda: w.accept)
        self.assertTrue(w.chat.reserves())
        self.type("클로드에게")
        self.assertEqual(w.chat.messages.waiting, "클로드에게")
        self.wait(lambda: self.turns("claude"))
        self.idle()
        self.assertEqual(self.order(), ["클로드에게"])

    def test_the_hint_names_both_the_next_ai_and_the_new_permission(self):
        for current, other in zip(PICKED, ("claude", "agy", "codex")):
            with self.subTest(current=current):
                self.state(**{current: {"delay": 15}})
                w = self.launch(*PICKED)
                self.send("Start", provider=current)
                self.wait(lambda: w.accept and self.turns(current))
                self.pick(other)
                self.access("read")
                self.type("Next")
                line = w.hint.text()
                self.assert_waits(w.chat.queue.held[-1])
                w.stop()
                self.idle()
                w.close()
                self.assertIn(LABELS[other], line)
                self.assertIn("읽기 전용", line)

    def test_the_new_permission_goes_along_and_another_chat_stays_open(self):
        w = self.start()
        page = w.chat
        w.composer.access.pick("read")
        w.composer.access.activated.emit(w.composer.access.currentIndex())
        self.type("읽고 알려줘")
        w.new()
        self.wait(lambda: w.chat is not page)
        w.composer.editor.setPlainText("다른 대화")
        self.wait(lambda: self.turns("claude") and page.state == "idle")
        args = self.turns("claude")[-1]["args"]
        self.assertEqual(args[args.index("--permission-mode") + 1], "plan")
        self.assertIsNot(w.chat, page)
        self.assertEqual(w.composer.editor.toPlainText(), "다른 대화")
        self.assertEqual(page.session.journal.rounds, 2)
        self.assertEqual(page.session.access.override, "read")
        self.assertEqual(modes.mode_for(w), "auto")

    def access(self, mode):
        self.win.composer.access.pick(mode)
        self.win.composer.access.activated.emit(self.win.composer.access.currentIndex())

    def test_a_stricter_permission_never_joins_the_running_task(self):
        for now in (False, True):
            with self.subTest(now=now):
                self.state(codex={"mode": "await_interrupt"} if now else {"text": "결과", "wait_for_release": True})
                w = self.launch("codex")
                before = len(self.connections())
                self.send("첫 작업")
                self.wait(lambda: w.accept and len(self.connections()) > before)
                self.access("read")
                self.assertIn("다음 메시지는 읽기 전용 권한으로", w.hint.text())
                self.type("읽고 알려줘")
                self.assert_waits(w.chat.queue.held[-1])
                self.assertFalse(w.chat.queue.sent)
                if now:
                    self.state(codex={"text": "결과"})
                    self.type("", modifier=CTRL)
                else:
                    (self.bin / "release").touch()
                self.wait(lambda: len(self.connections()) == before + 2)
                self.idle()
                self.assertEqual([c["scope"] for c in self.connections()[before:]], ["workspace-write", "read-only"])
                self.assertEqual((w.session.journal.rounds, w.chat.queue.held), (2, []))
                w.close()

    def test_the_same_permission_again_lets_messages_join(self):
        self.state(codex={"text": "결과", "mode": "await_addition"})
        w = self.launch("codex")
        self.send("첫 작업")
        self.wait(lambda: w.accept and self.turns("codex"))
        self.access("read")
        self.access("auto")
        self.type("    이것도")
        self.assertFalse(w.chat.messages.waiting)
        self.idle()
        self.assertEqual(w.session.journal.rounds, 1)
        self.assertEqual([r["addition"] for r in self.calls("codex") if "addition" in r], ["    이것도"])
        self.assertEqual(w.session.access.override, "auto")

    def test_an_accepted_addition_waits_for_delivery_across_stop_and_restart(self):
        for current, other in zip(PICKED, ("claude", "agy", "codex")):
            with self.subTest(current=current):
                self.state(**{current: {"mode": "queued", "delay": 15}})
                w = self.launch(*PICKED)
                w.save(lambda d: edit_preferences(d, history=current != "agy"))
                before = len(self.turns(current))
                self.send("First", provider=current)
                self.wait(lambda: w.accept and len(self.turns(current)) > before)
                self.type("Keep the blue page")
                self.wait(lambda: w.received and not w.adding)
                item, = w.chat.queue.sent
                w.stop()
                self.idle()
                sid = w.active_id
                self.assert_waits(item)
                w.close()
                self.wait(lambda: w.bus.closed)
                w = self.launch()
                w.restore(sid)
                self.idle()
                self.assertNotIn("Keep the blue page", self.shown())
                shown, = w.chat.queue.sent
                self.assertEqual(shown.view.toPlainText(), "Keep the blue page")
                self.assert_waits(shown)
                self.state(**{other: {"text": "Done"}})
                self.send("Continue", provider=other)
                self.idle()
                self.assertEqual(self.turns(other)[-1]["prompt"].count("Keep the blue page"), 1)
                self.assert_waits(shown, False)
                self.assertTrue(w.thread_view.isAncestorOf(shown))
                w.close()

    def test_a_message_the_stopped_task_never_got_goes_along_with_the_next(self):
        for history in (True, False):
            for who in ("codex", "claude"):
                with self.subTest(history=history, who=who):
                    self.state(codex={"text": "a", "delay": 30}, claude={"text": "b"})
                    w = self.launch("codex", "claude")
                    w.save(lambda d, h=history: edit_preferences(d, history=h))
                    self.idle()
                    before = len(self.turns("codex"))
                    self.send("첫 작업", provider="codex")
                    self.wait(lambda: w.accept and len(self.turns("codex")) > before)
                    with patch.object(DesktopSession, "_take", lambda *_, **__: []):
                        self.type("색은 파란색으로")
                        self.wait(lambda: w.chat.queue.sent and not w.adding)
                        item, = w.chat.queue.sent
                        w.stop()
                        self.idle()
                    self.assert_waits(item)
                    self.state(codex={"text": "a"}, claude={"text": "b"})
                    self.send("이어서", provider=who)
                    self.idle()
                    prompt = self.turns(who)[-1]["prompt"]
                    self.assertEqual(prompt.count("색은 파란색으로"), 1, prompt)
                    self.assertTrue(prompt.endswith("이어서"))
                    self.assert_waits(item, False)
                    w.close()

    def test_a_model_that_is_gone_leaves_the_words_with_the_user(self):
        w = self.start(1.5)
        self.type("네가 해줘")
        w.save(lambda d: d["providers"]["claude"].update(enabled=False))
        self.idle()
        self.assertEqual(w.composer.editor.toPlainText(), "네가 해줘")
        self.assertFalse(self.turns("claude"))
        self.assertTrue(w.notice_label.text())


if __name__ == "__main__":
    unittest.main()
