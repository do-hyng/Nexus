"""The user's own instructions apply to every chat, every AI and every helper. They never become part of a message."""
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMessageBox

from nexus_desktop import settings
from nexus_desktop.engine import INSTRUCTIONS_LIMIT, edit_preferences, preferences
from nexus_desktop.tests.test_chat_choices import ChoiceFixture
from nexus_desktop.tests.test_helpers import CODE
from nexus_terminal import lead, team
from nexus_terminal.config import PROVIDERS

NOTE = "  한글로 답해줘\n\n {name} & <literal>\u00a0🌱 "


class Instructions(ChoiceFixture):
    def editor(self):
        self.win.open_settings(settings.AGENTS)
        pane = self.win.settings
        pane.edit.click()
        self.assertEqual(pane.stack.currentIndex(), settings.EDITOR)
        return pane

    def write(self, text):
        self.win.save(lambda d: edit_preferences(d, instructions=text))

    def stored(self):
        return preferences(self.win.store.load())["instructions"]

    def test_written_in_the_settings_and_kept_as_typed(self):
        w = self.launch("claude", language="en")
        w.composer.editor.setPlainText("Keep my draft")
        pane = self.editor()
        self.assertEqual(pane.title.text(), "Custom instructions")
        self.assertFalse(pane.apply.isEnabled())
        pane.instructions.setPlainText("x" * (INSTRUCTIONS_LIMIT + 1))
        self.assertFalse(pane.apply.isEnabled())
        pane.instructions.setPlainText(NOTE)
        self.assertTrue(pane.apply.isEnabled())
        pane.apply.click()
        self.assertEqual(self.stored(), NOTE)
        self.assertIs(pane.stack.currentIndex(), settings.AGENTS)
        self.assertEqual(w.composer.editor.toPlainText(), "Keep my draft")
        w.close_settings()
        w = self.restart()
        pane = self.editor()
        self.assertEqual(pane.written(), NOTE)
        pane.instructions.setPlainText(" \n ")  # nothing but blanks is nothing
        pane.apply.click()
        self.assertEqual(self.stored(), "")

    def test_unsaved_words_are_only_dropped_when_the_user_says_so(self):
        self.launch("claude")
        self.write("Earlier words")
        pane = self.editor()
        leave = {"escape": lambda: QTest.keyClick(pane, Qt.Key.Key_Escape), "tab": lambda: pane.tabs[settings.ACCESS].click(),
                 "app": pane.back.click, "shortcut": lambda: self.win.open_settings(settings.ACCESS)}
        for name, go in leave.items():
            with self.subTest(name), patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No) as ask:
                pane.instructions.setPlainText("New words " + name)
                go()
                ask.assert_called_once()
                self.assertEqual((pane.stack.currentIndex(), pane.written()), (settings.EDITOR, "New words " + name))
                self.assertTrue(pane.tabs[settings.AGENTS].isChecked())
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            pane.tabs[settings.ACCESS].click()
        self.assertEqual(pane.stack.currentIndex(), settings.ACCESS)
        pane.tabs[settings.AGENTS].click()
        pane.edit.click()
        self.assertEqual(pane.written(), "Earlier words")
        with patch.object(QMessageBox, "question") as ask:  # nothing changed, so there is nothing to ask
            QTest.keyClick(pane, Qt.Key.Key_Escape)
            self.assertEqual(pane.stack.currentIndex(), settings.AGENTS)
            pane.leave()
            ask.assert_not_called()
        self.assertIsNone(self.win.settings)
        self.assertEqual(self.stored(), "Earlier words")

    def test_a_failed_save_keeps_the_words_in_the_editor(self):
        self.launch("claude")
        pane = self.editor()
        pane.instructions.setPlainText("Do not lose this")
        with patch.object(self.win, "save", return_value=False):
            pane.apply.click()
        self.assertEqual((pane.stack.currentIndex(), pane.written()), (settings.EDITOR, "Do not lose this"))
        self.assertTrue(pane.apply.isEnabled())

    def test_every_ai_follows_them_in_new_and_running_chats_and_hears_when_they_change(self):
        w = self.launch(*PROVIDERS)
        for name, model in (("codex", "gpt-top"), ("claude", "claude-opus-9-9"), ("agy", "gemini-9-pro")):
            with self.subTest(name):
                w.new()
                self.idle()
                self.write("")
                self.pick((name, model), None, "auto")
                self.chat("One")
                self.assertNotIn("<user_instructions>", self.heard(name))
                self.write("Use the winter palette.")
                sid = self.chat("Two")
                self.assertIn("winter palette", self.heard(name))
                w = self.restart()
                w.restore(sid)
                self.idle()
                self.write("Use the summer palette.")
                self.pick((name, model), None, "read")
                self.chat("Three")
                self.assertIn("summer palette", self.heard(name))
                self.assertNotIn("winter palette", self.heard(name))
                self.write("")
                self.chat("Four")
                self.assertNotIn("palette", self.heard(name))
                if name != "agy":  # they keep what it was told, so they have to hear that they are gone
                    self.assertIn("no instructions for every chat any more", self.heard(name))
                turns = self.turns(name)
                self.assertEqual([t["prompt"].partition("\n\n[Nexus]")[0] for t in turns], ["One", "Two", "Three", "Four"])
                self.assertEqual(len({t["sid"] for t in turns}), 1)

    def test_claude_hears_each_change_once_and_goes_by_the_newest_after_a_compaction(self):
        w = self.launch("claude")
        told = lambda: [row[1] for call in self.calls("claude") for row in call.get("injected", ())]
        self.pick(("claude", "claude-opus-9-9"), None, "read")
        self.write("Use the winter palette.")
        sid = self.chat("One")
        self.assertIn(lead.READ_ONLY, self.heard("claude"))
        self.chat("Two")
        self.assertEqual(told(), [])
        self.pick(("claude", "claude-opus-9-9"), None, "auto")  # it started read-only and would still believe so
        self.chat("Three")
        self.chat("Four")
        self.assertEqual(len(told()), 1)
        self.assertIn(lead.WRITABLE, told()[0])
        self.assertIn("winter palette", told()[0])
        self.write("Use the summer palette.")
        self.chat("/compact")  # told by the new system prompt, and nothing else may still be waiting
        self.assertIn("summer palette", self.heard("claude"))
        self.assertNotIn(lead.READ_ONLY, self.heard("claude"))
        w = self.restart()
        w.restore(sid)
        self.idle()
        self.write("Use the autumn palette.")
        self.chat("Five")
        self.assertIn("autumn palette", self.heard("claude"))
        self.assertNotIn(lead.WRITABLE, self.heard("claude"))
        del w.session.journal.links[lead.key_for("claude")]["rules"]  # as saved by 0.4.2
        w.session.pool.close()
        before = len(told())
        self.chat("Six")
        self.chat("Seven")
        self.assertEqual(len(told()), before + 1)
        self.assertEqual({t["sid"] for t in self.turns("claude")}, {self.turns("claude")[0]["sid"]})
        self.assertEqual([t["prompt"] for t in self.turns("claude")], ["One", "Two", "Three", "Four", "/compact", "Five", "Six", "Seven"])

    def test_antigravity_drops_the_instructions_its_conversation_began_with(self):
        w = self.launch("agy")
        self.write("Use the winter palette.")
        self.pick(("agy", "gemini-9-pro"), None, "auto")
        sid = self.chat("One")
        self.write("Use the summer palette.")
        for text in ("Two", "/compact", "Three"):
            w.session.pool.close()
            self.chat(text)
            self.assertIn("summer palette", self.heard("agy"))
            self.assertNotIn("winter palette", self.heard("agy"))
        self.write("Use the winter palette.")  # as at the start, so there is nothing to replace
        self.chat("Four")
        self.assertIn("winter palette", self.heard("agy"))
        self.assertNotIn("changed the Nexus settings", self.heard("agy"))
        w = self.restart()
        w.restore(sid)
        self.idle()
        self.write("")
        self.chat("Five")
        self.assertNotIn("palette", self.heard("agy"))
        # A conversation from 0.4.2 only knows what it was told last, not what it began with.
        self.write("Use the summer palette.")
        self.chat("Six")
        link = w.session.journal.links[lead.key_for("agy")]
        del link["began"]
        link["rules"] = w.session.pool.hot["agy"].lead.rules
        w.session.pool.close()
        self.chat("Seven")
        self.assertIn("summer palette", self.heard("agy"))
        self.assertNotIn("winter palette", self.heard("agy"))
        self.assertEqual({t["sid"] for t in self.turns("agy")}, {self.turns("agy")[0]["sid"]})

    def test_helpers_follow_them_too(self):
        w = self.launch(*PROVIDERS)
        w.save(lambda d: team.set_helper(d, "code", provider="claude"))
        self.write("Keep existing spacing.")
        self.state(codex={"handoffs": [CODE]})
        self.send("Build it", provider="codex")
        self.idle()
        self.assertEqual(self.turns("claude")[0]["prompt"].count("Keep existing spacing."), 1)
        self.assertEqual(self.turns("codex")[0]["prompt"], "Build it")

    def test_a_review_that_is_always_handed_over_is_asked_for_after_the_work(self):
        """With code and documents assigned as well, "hand it over first" made the main AI forget the review, which comes last."""
        w = self.launch(*PROVIDERS)
        for name, model in (("codex", "gpt-top"), ("claude", "claude-opus-9-9"), ("agy", "gemini-9-pro")):
            for policies in (("always", "always", "always"), ("off", "off", "always"), ("always", "always", "auto"), ("always", "always", "off")):
                with self.subTest(name, policies=policies):
                    w.save(lambda d: [team.set_helper(d, role, provider=next(p for p in PROVIDERS if p != name), policy=policy)
                                      for role, policy in zip(("code", "docs", "review"), policies)])
                    w.new()
                    self.idle()
                    self.pick((name, model), None, "auto")
                    self.chat("Go")
                    self.assertEqual("for the review once the work is done" in self.heard(name), policies[-1] == "always")

    def test_a_damaged_setting_is_ignored(self):
        for value in (None, 3, ["x"], "x" * (INSTRUCTIONS_LIMIT + 1), "a\0b"):
            self.assertEqual(preferences({"desktop": {"instructions": value}})["instructions"], "")
