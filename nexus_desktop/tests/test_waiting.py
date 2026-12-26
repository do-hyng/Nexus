"""A message for another AI waits for the running task, or stops it with Ctrl+Enter."""
import time
import unittest

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from nexus_desktop import modes
from nexus_desktop.engine import edit_preferences
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_desktop.widgets import TextView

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

    def test_it_starts_by_itself_after_the_task(self):
        w = self.start()
        self.type("제목을 바꿔줘")
        self.assertEqual((w.state, w.composer.editor.toPlainText(), self.turns("claude")), ("running", "", []))
        self.wait(lambda: w.chat.waiting.isVisible())
        self.assertEqual(w.chat.waiting.delivery.text(), "Claude 차례 대기 중 · Ctrl+Enter 지금 넘기기 · ↑ 되돌리기")
        note, bubble = w.chat.waiting.delivery, w.chat.waiting.bubble
        self.assertGreaterEqual(note.geometry().top(), bubble.geometry().bottom())
        self.type("색도")
        self.assertEqual(w.chat.waiting.text, "제목을 바꿔줘\n\n색도")
        w.composer.editor.setPlainText("다음에 쓸 말")
        self.wait(lambda: self.turns("claude"))
        self.idle()
        self.assertIsNone(w.chat.waiting)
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

    def test_ctrl_enter_hands_it_over_now(self):
        for waits_first in (False, True):
            with self.subTest(waits_first=waits_first):
                w = self.start(30)
                begun = time.monotonic()
                if waits_first:
                    self.type("이어서 해줘")
                    self.type("", modifier=CTRL)
                else:
                    self.type("이어서 해줘", modifier=CTRL)
                self.wait(lambda: self.turns("claude") and w.state == "idle")
                self.assertLess(time.monotonic() - begun, 15)
                prompt = self.turns("claude")[-1]["prompt"]
                self.assertIn("첫 작업", prompt)
                self.assertIn("끝나기 전에 중단됨", prompt)
                self.assertTrue(prompt.endswith("이어서 해줘"))
                w.close()

    def test_with_ctrl_enter_as_send_key_the_second_press_hands_over(self):
        w = self.start(30)
        w.save(lambda d: edit_preferences(d, send_key="ctrl"))
        self.type("이어서 해줘", modifier=CTRL)
        self.assertEqual((w.state, w.chat.waiting.text), ("running", "이어서 해줘"))
        self.type("", modifier=CTRL)
        self.wait(lambda: self.turns("claude") and w.state == "idle")

    def test_up_and_escape_return_the_words(self):
        w = self.start(30)
        self.type("하나 더")
        self.type("", Qt.Key.Key_Up)
        self.assertEqual((w.chat.waiting, w.composer.editor.toPlainText(), w.state), (None, "하나 더", "running"))
        self.type("")
        w.composer.editor.setPlainText("쓰던 말")
        QTest.keyClick(w.composer.editor, Qt.Key.Key_Escape)
        self.idle()
        QTest.qWait(200)
        self.assertEqual((w.state, w.chat.waiting), ("idle", None))
        self.assertEqual(w.composer.editor.toPlainText(), "하나 더\n\n쓰던 말")
        self.assertFalse(self.turns("claude"))

    def test_a_failed_task_passes_on_too(self):
        w = self.start(1.5, mode="quota")
        self.type("네가 이어서 해줘")
        self.wait(lambda: self.turns("claude"))
        self.idle()
        self.assertEqual(self.order(), ["네가 이어서 해줘"])
        self.assertIsNone(w.chat.waiting)

    def test_the_same_model_still_gets_messages_during_the_task(self):
        for modifier in (Qt.KeyboardModifier.NoModifier, CTRL):
            with self.subTest(modifier=modifier):
                w = self.start(1.5)
                w.composer.provider.select_choice((None, None))
                self.type("이것도", modifier=modifier)
                self.assertIsNone(w.chat.waiting)
                self.idle()
                self.assertFalse(self.turns("claude"))
                self.assertIn("이것도", self.shown())
                w.close()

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
