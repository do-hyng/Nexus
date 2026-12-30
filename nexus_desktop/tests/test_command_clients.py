"""A client command must not change the running conversation behind the pickers."""
from unicodedata import normalize

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from nexus_desktop.tests.test_desktop import DesktopFixture


class ClientCommands(DesktopFixture):
    def test_korean_project_command_never_runs(self):
        self.check_project_command("리뷰")

    def test_mixed_project_command_never_runs(self):
        self.check_project_command("pr리뷰")

    def test_marks_and_numbers_in_project_commands(self):
        for name in ("समीक्षा", "รีวิว", normalize("NFD", "café"), "123"):
            with self.subTest(name=name):
                self.check_project_command(name)

    def check_project_command(self, name):
        commands = self.project / ".claude" / "commands"
        commands.mkdir(parents=True, exist_ok=True)
        (commands / f"{name}.md").write_text("PELICAN $ARGUMENTS", encoding="utf-8")
        self.state(claude={"command_file": name})
        w = self.launch("claude", language="ko")
        self.activate_window()
        self.send("Start here", provider="claude")
        self.idle()
        before = len(self.calls("claude"))
        command = f"/{name} 하나"
        w.composer.editor.setPlainText(command)
        QTest.keyClick(w.windowHandle(), Qt.Key.Key_Return)
        self.idle()
        calls = self.calls("claude")[before:]
        self.assertEqual([c["expanded"] for c in calls if "expanded" in c], [])
        self.assertFalse(any("prompt" in c for c in calls))
        self.assertEqual(w.composer.editor.toPlainText(), command)
        self.assertIn("/permissions", w.notice_label.text())
        w.close()
        self.wait(lambda: w.bus.closed)

    def test_compact_cannot_turn_a_second_command_into_a_message(self):
        w = self.launch("agy", "codex", "claude")
        self.activate_window()
        for provider in ("agy", "codex", "claude"):
            w.composer.provider.populate(w.cfg, w.catalogs, (provider, None))
            for linked in (False, True):
                if linked:
                    self.send("Start here", provider=provider)
                    self.idle()
                for text in ("/compact /review page", "/compact /permissions", " \ufeff/Compact \n /รีวิว"):
                    with self.subTest(provider=provider, linked=linked, text=text):
                        before = len(self.turns())
                        w.composer.editor.setPlainText(text)
                        self.mouse(w.composer.send)
                        self.idle()
                        self.assertEqual(len(self.turns()), before)
                        self.assertEqual(w.composer.editor.toPlainText(), text)
                        self.assertIn("/permissions", w.notice_label.text())
            w.new()
            self.idle()

    def test_claude_keeps_its_conversation_model_and_effort(self):
        for command in ("/clear", "/model sonnet", "/effort high"):
            with self.subTest(command=command):
                w = self.launch("claude")
                start = len(self.turns())
                self.send("Start here", provider="claude", model="claude-opus-9-9", effort="medium")
                self.idle()
                choice = w.chat.model_choice()
                self.assertEqual(choice, (("claude", "claude-opus-9-9"), "medium"))
                self.send(command)
                self.idle()
                draft = w.composer.editor.toPlainText()
                self.send("Continue")
                self.idle()
                turns = self.turns()[start:]
                for field in ("sid", "pid", "model", "effort"):
                    self.assertEqual(turns[-1][field], turns[0][field], field)
                self.assertEqual([t["prompt"] for t in turns], ["Start here", "Continue"])
                self.assertEqual(draft, command)
                self.assertEqual(w.chat.model_choice(), choice)
                self.assertEqual(w.session.journal.state, "done")
                self.assertEqual(w.session.journal.rounds, 2)
                w.close()
                self.wait(lambda: w.bus.closed)
