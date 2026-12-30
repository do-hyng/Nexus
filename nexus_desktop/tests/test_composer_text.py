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

    def test_attachment_survives_shift_enter_takeover_and_compact(self):
        w = self.launch("codex", "claude", language="en")
        source = self.project / "Sample\u00a01.png"
        source.write_bytes(b"chosen")
        (self.project / "Sample 1.png").write_bytes(b"different")
        with patch("nexus_desktop.workspace.QFileDialog.getOpenFileNames", return_value=([str(source)], "")):
            w.attach()
        editor = w.composer.editor
        editor.insertPlainText("Compare\u00a0them.")
        QTest.keyClick(editor, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
        editor.insertPlainText("Only read.\u2028First line.\u2029Second line.")
        expected = f"Attached file paths\n{source.name}\n\nCompare\u00a0them.\nOnly read.\nFirst line.\nSecond line."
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
        self.wait(lambda: w.chat.waiting)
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
