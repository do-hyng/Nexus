"""Reading an earlier line while the chat and the editors change size."""
from itertools import product

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest

from nexus_desktop.engine import edit_preferences
from nexus_desktop.tests.test_desktop import DesktopFixture, QT
from nexus_desktop.tests.test_question_flow import question
from nexus_desktop.tests.test_question_geometry import paste, settle


class DraftScroll(DesktopFixture):
    def read_earlier(self, editor, text, wheel):
        editor.setFocus()
        editor.clear()
        paste(editor, text)
        settle()
        bar = editor.verticalScrollBar()
        self.assertGreater(bar.maximum(), 20)
        if wheel:
            view = editor.viewport()
            point = view.rect().center()
            for _ in range(8):
                QT.sendEvent(view, QWheelEvent(point, view.mapToGlobal(point), QPoint(), QPoint(0, 120),
                             Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False))
        else:
            bar.setValue(bar.maximum() // 2)
        self.assertFalse(editor.viewport().rect().intersects(editor.cursorRect()))
        return editor.firstVisibleBlock().blockNumber()

    def test_selecting_and_copying_a_long_draft_keeps_the_first_line_in_view(self):
        w = self.launch("codex", language="en")
        self.activate_window()
        w.resize(1090, 780)
        editor = w.composer.editor
        editor.setFocus()
        text = "\n".join(f"Line {n} short text" for n in range(60))
        paste(editor, text)
        settle()
        handle = w.windowHandle()
        view = editor.viewport()
        bar = editor.verticalScrollBar()
        self.assertGreater(bar.maximum(), 20)
        bar.setValue(0)
        self.mouse(view, QPoint(60, 36))
        QT.clipboard().clear()
        for key in (Qt.Key.Key_A, Qt.Key.Key_C):
            QTest.keyClick(handle, key, Qt.KeyboardModifier.ControlModifier)
            settle()
            with self.subTest(key=key):
                self.assertEqual(editor.firstVisibleBlock().blockNumber(), 0)
        self.assertEqual(QT.clipboard().text(), text)

        bar.setValue(1)
        self.mouse(view, QPoint(60, 36))
        start = view.mapTo(w, QPoint(60, 12))
        end = view.mapTo(w, QPoint(140, view.height() - 1))
        QTest.mousePress(handle, Qt.MouseButton.LeftButton, pos=start)
        for step in range(1, 9):
            QTest.mouseMove(handle, start + (end - start) * step / 8)
            QTest.qWait(15)
        QTest.mouseRelease(handle, Qt.MouseButton.LeftButton, pos=end)
        settle()
        self.assertIn("\u2029", editor.textCursor().selectedText())
        self.assertLess(editor.textCursor().selectionEnd(), len(text))
        self.assertEqual(editor.firstVisibleBlock().blockNumber(), 1)

    def test_scroll_in_both_editors_survives_updates_and_reflow(self):
        w = self.launch("claude", language="en")
        self.activate_window()
        w.resize(1090, 780)
        p = w.chat
        p.show_chat(True)
        self.addCleanup(p.set_state, "idle")
        draft = p.composer.editor
        for lines, wheel in product((24, 80), (False, True)):
            text = "\n".join(f"Line {n}" + (" Some example text." * 10 if lines == 24 else "") for n in range(lines))
            reading = {draft: self.read_earlier(draft, text, wheel)}

            def check(event):
                settle()
                for editor, line in reading.items():
                    with self.subTest(lines=lines, wheel=wheel, event=event, reply=editor is not draft):
                        self.assertEqual(editor.firstVisibleBlock().blockNumber(), line)

            p.set_state("running")
            check("start")
            p.handle("draft", {"provider": "claude", "text": "I will check."})
            check("writing")
            p.handle("inquiry", question("other"))
            check("question")
            reply = p.choices.editor
            reading[reply] = self.read_earlier(reply, text, wheel)
            p.refresh_controls()
            check("refresh")
            for side in (True, False):
                w.panel(side)
                check("activity")
            for theme, font in (("dark", 21), ("light", 13), ("dark", 15)):
                positions = [editor.cursorForPosition(QPoint()).position() for editor in reading]
                w.save(lambda data: edit_preferences(data, theme=theme))
                check("theme")
                self.assertEqual([editor.cursorForPosition(QPoint()).position() for editor in reading], positions)
                w.save(lambda data: edit_preferences(data, font_size=font))
                check("font")
            del reading[reply]
            reply.take()
            p.set_state("idle")
            check("end")
