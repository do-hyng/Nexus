"""File names in messages, from the composer to the next agent's handover."""
from unittest.mock import patch

from PySide6.QtCore import Qt, QUrl
from PySide6.QtTest import QTest

from nexus_desktop.engine import edit_preferences
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_desktop.widgets import TextView


class ComposerText(DesktopFixture):
    def test_indented_code_in_both_directions_after_reopening_with_another_ai(self):
        code = "    if enabled:\n        run()\n    else:\n        return"
        answer = code.replace("run()", "stop()")
        for main, other in (("codex", "claude"), ("claude", "agy"), ("agy", "codex")):
            with self.subTest(main=main):
                self.state(**{main: {"text": "<title>Example</title>\n" + answer + "\n "}})
                w = self.launch(main, other)
                w.save(lambda d: edit_preferences(d, history=main != "claude"))
                self.send(" \t\n\n" + code + "  \n", provider=main)
                self.idle()
                sid = w.active_id
                w.close()
                w = self.launch()
                w.restore(sid)
                self.idle()
                self.send("What changed?", provider=other)
                self.idle()
                self.assertTrue(self.turns(main)[-1]["prompt"].startswith(code))
                prompt = self.turns(other)[-1]["prompt"]
                for part in (code, answer):
                    self.assertEqual(prompt.count(part), 1, prompt)
                w.close()

    def test_a_dropped_file_goes_where_the_user_writes(self):
        """Into the message while the user still writes one. Then into the answer, if the question takes other words."""
        source = self.project / "Sample.txt"
        source.write_text("chosen", encoding="utf-8")
        for name in ("codex", "claude", "agy"):
            with self.subTest(name=name):
                self.state(**{name: {"mode": "native_question"}})
                w = self.launch(name, language="en")
                self.send("Help with choices", provider=name)
                editor = w.composer.editor
                editor.insertPlainText("See also")
                self.wait(lambda: w.chat.inquiry is not None)
                if not w.composer.surface.isHidden() or name == "codex":  # whose first question has only options
                    self.drop(source)
                else:
                    editor.insertPlainText(f' "{source}" ')
                w.chat.choices.rows[1][0].click()
                self.wait(lambda: w.chat.inquiry and w.chat.inquiry.current == 2)
                self.assertTrue(w.composer.surface.isHidden())
                QTest.keyClicks(w.focusWidget(), "As in")
                self.drop(source)
                QTest.keyClick(w.focusWidget(), Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
                self.idle()
                w.close()
                replies, = [c["input_replies"] for c in self.calls(name) if "input_replies" in c]
                self.assertIn(f'As in "{source}"', str(replies).replace("\\\\", "\\"))
                self.assertEqual(editor.toPlainText(), f'See also "{source}" ')

    def test_a_dropped_file_survives_a_question_that_ends(self):
        self.state(claude={"mode": "native_question"})
        w = self.launch("claude", language="en")
        source = self.project / "Sample.txt"
        source.write_text("chosen", encoding="utf-8")
        self.send("Help with choices")
        self.wait(lambda: w.chat.inquiry is not None)
        QTest.keyClicks(w.focusWidget(), "See also")
        self.drop(source)
        w.stop()
        self.idle()
        self.assertEqual(w.composer.editor.toPlainText(), f'See also "{source}" ')
        self.assertFalse(any("input_replies" in c for c in self.calls()))

    def test_attachment_survives_shift_enter_takeover_and_compact(self):
        w = self.launch("codex", "claude", language="en")
        source = self.project / "Sample\u00a01.png"
        source.write_bytes(b"chosen")
        (self.project / "Sample 1.png").write_bytes(b"different")
        self.drop(source)  # no picture, whatever its name says
        editor = w.composer.editor
        editor.insertPlainText("Compare\u00a0them.")
        QTest.keyClick(editor, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
        editor.insertPlainText("Only read.\u2028First line.\u2029Second line.")
        expected = f'"{source}" Compare\u00a0them.\nOnly read.\nFirst line.\nSecond line.'
        w.submit()
        self.idle()
        self.assertEqual(self.turns("codex")[-1]["prompt"], expected)
        self.send("Take over.", provider="claude")
        self.idle()
        self.assertIn(expected, self.turns("claude")[-1]["prompt"])
        command = "/compact Keep " + source.name
        self.send(command)
        self.idle()
        self.assertEqual(self.turns("claude")[-1]["prompt"], command)

    def test_held_message_returns_before_new_draft_and_goes_out_intact(self):
        w = self.launch("codex", "claude")
        self.state(codex={"delay": 30})
        self.send("Working", provider="codex")
        self.wait(lambda: self.turns("codex") and w.accept)
        held, draft = "    Use Sample\u00a01.png", "Also verify\u00a0the size."
        self.send(held, provider="claude")
        self.wait(lambda: w.chat.queue.held)
        w.composer.editor.setPlainText(draft)
        w.chat.take_back()
        expected = held + "\n\n" + draft
        self.assertEqual(w.composer.editor.toPlainText(), expected)
        w.submit_now()
        self.idle()
        self.assertTrue(self.turns("claude")[-1]["prompt"].endswith(expected))

    def test_images_become_file_links_without_opening_or_rewriting_the_answer(self):
        answer = ("📊 ![매출](chart.png) and ![](final%20chart.png) "
                  "![remote](https://example.com/remote.png) `![](literal.png)`")
        self.state(codex={"text": answer})
        w = self.launch("codex", "claude")
        for name in ("chart.png", "final chart.png"):
            (self.project / name).write_bytes(b"fixture")
        with patch("nexus_desktop.widgets.QDesktopServices.openUrl") as opened:
            self.send("Show charts", provider="codex")
            self.idle()
            view, = [v for v in w.thread_view.findChildren(TextView) if v.raw == answer]
            self.assertEqual(view.toPlainText(), "📊 매출 and final chart.png remote ![](literal.png)")
            for label, name in (("매출", "chart.png"), ("final chart.png", "final chart.png")):
                href = view.document().find(label).charFormat().anchorHref()
                with patch.object(view, "offer") as offer:
                    view.anchorClicked.emit(QUrl(href))
                    offer.assert_called_once_with(self.project / name)
            opened.assert_not_called()
        self.send("Take over.", provider="claude")
        self.idle()
        self.assertIn(answer, self.turns("claude")[-1]["prompt"])
