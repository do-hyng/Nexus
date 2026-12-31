"""The user's own instructions apply to every chat, every AI and every helper. They never become part of a message."""
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMessageBox

from nexus_desktop import settings
from nexus_desktop.engine import INSTRUCTIONS_LIMIT, edit_preferences, preferences
from nexus_desktop.tests import test_retry_identity
from nexus_desktop.tests.test_chat_choices import ChoiceFixture
from nexus_desktop.tests.test_helpers import CODE
from nexus_desktop.window import Window
from nexus_terminal import lead, team
from nexus_terminal.config import PROVIDERS

NOTE = "  한글로 답해줘\n\n {name} & <literal>\u00a0🌱 "
DELETED = "<deleted_instructions>\n{}\n</deleted_instructions>\nThey no longer apply."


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
        head, tail = NOTE.split("\n\n")
        pane.instructions.setPlainText(head)
        QTest.keyClick(pane.instructions, Qt.Key.Key_End)
        QTest.keyClick(pane.instructions, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
        QTest.keyClick(pane.instructions, Qt.Key.Key_Return)
        pane.instructions.insertPlainText(tail)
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

    def test_a_shortcut_for_the_chat_and_closing_the_window_ask_about_unsaved_words_too(self):
        folders = self.enterContext(patch.object(Window, "pick_project"))  # opens a window of its own
        self.launch("claude")
        self.write("Earlier words")
        sid = self.chat("One")
        answer = {name: getattr(QMessageBox.StandardButton, name) for name in ("Yes", "No")}
        for leave in ("Ctrl+N", "Ctrl+K", "Ctrl+J", "Ctrl+B", "Ctrl+O", "close"):
            for said in ("No", "nothing changed", "Yes"):
                with self.subTest(leave, said=said):
                    w = self.win
                    if w.active_id != sid:
                        w.restore(sid)
                        self.idle()
                    w.composer.editor.setPlainText("Keep my draft")
                    pane, before = self.editor(), (w.want_nav, w.activity.isHidden(), folders.call_count)
                    if said != "nothing changed":
                        pane.instructions.setPlainText("Unsaved words")
                    with patch.object(QMessageBox, "question", return_value=answer.get(said)) as ask:
                        if leave == "close":
                            w.close()
                        else:
                            next(key for key in w.keys if key.key().toString() == leave).activated.emit()
                    asked = [call for call in ask.call_args_list if "저장하지 않은 내용" in call.args[2]]  # not about the draft
                    self.assertEqual(len(asked), int(said != "nothing changed"))
                    if said == "No":
                        self.assertTrue(w.isVisible() and not w.bus.closed)
                        self.assertIs(w.settings, pane)
                        self.assertEqual((pane.stack.currentIndex(), pane.written()), (settings.EDITOR, "Unsaved words"))
                        self.assertEqual((w.want_nav, w.activity.isHidden(), folders.call_count), before)
                        self.assertEqual((w.active_id, w.composer.editor.toPlainText()), (sid, "Keep my draft"))
                        pane.fill_instructions()
                        w.close_settings()
                    elif leave == "close":
                        self.wait(lambda: w.bus.closed)
                        self.launch()
                    else:
                        self.assertIsNone(w.settings)
                        self.idle()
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
                if name != "agy":  # they keep what it was told, so they have to hear that it is gone
                    self.assertIn(DELETED.format("Use the summer palette."), self.rules_told(name))
                turns = self.turns(name)
                self.assertEqual([t["prompt"].partition("\n\n[Nexus]")[0] for t in turns], ["One", "Two", "Three", "Four"])
                self.assertEqual(len({t["sid"] for t in turns}), 1)

    def test_what_the_user_deleted_is_quoted_and_nothing_else(self):
        """Small models that only heard that there are no instructions any more went on the way their last answers did."""
        w = self.launch(*PROVIDERS)
        for name, model in (("codex", "gpt-top"), ("claude", "claude-opus-9-9"), ("agy", "gemini-9-pro")):
            for end in ("whole", "cut short", "/compact"):
                with self.subTest(name, end=end):
                    w.new()
                    self.idle()
                    self.state()
                    self.write("End with PEAR.\n\nBe brief.")
                    self.pick((name, model), None, "auto")
                    self.chat("One")
                    self.write("Be brief.\nEnd with MANGO.")
                    if end == "/compact":  # before any message has told it, so the summary may repeat what was in force
                        self.chat(end)
                    else:
                        self.state(**({name: {"mode": "noend"}} if end == "cut short" else {}))
                        w.session.pool.close()
                        self.chat("Two")
                        self.assertIn(DELETED.format("End with PEAR."), self.rules_told(name))
                        self.assertIn("<user_instructions>\nBe brief.\nEnd with MANGO.\n</user_instructions>", self.heard(name))
                    self.state()
                    self.write("Be brief.")
                    self.chat("Three")
                    said, gone = self.rules_told(name), ["End with PEAR.", "End with MANGO."]
                    if name == "codex" or name == "claude" and end == "whole":
                        gone = gone[1:]  # it has heard about the first one
                    elif name == "agy" and end == "/compact":
                        gone = gone[:1]  # a bare command never carried the second instruction
                    self.assertIn(DELETED.format("\n".join(gone)), said)
                    self.assertEqual(said.count("Be brief."), 1)
                    self.write("Be brief.\nUse the metric system.")
                    self.chat("Four")
                    self.assertNotIn("MANGO", self.heard(name))
                    if name != "agy":  # nothing is gone
                        self.assertNotIn("<deleted_instructions>", self.rules_told(name))
                    self.write("End with PEAR.\n\nBe brief.")  # back to the first ones
                    self.chat("Five")
                    self.assertIn("<user_instructions>\nEnd with PEAR.\n\nBe brief.\n</user_instructions>", self.heard(name))
                    self.assertIn(DELETED.format("End with MANGO.\nUse the metric system." if name == "agy" and end != "/compact"
                                                 else "Use the metric system."), self.rules_told(name))
                    self.assertEqual(len({t["sid"] for t in self.turns(name)[-3:]}), 1)

    def test_edits_and_line_breaks_are_not_revocations(self):
        for old, new in (("Be brief.\nEnd with PEAR.", "Be brief. End with PEAR."),
                         ("Be brief. End with PEAR.", "Be brief.\nEnd with PEAR."),
                         ("End wiht MANGO.", "End with MANGO."),
                         ("End wth PEAR.", "End with PEAR."),
                         ("Use the metric system", "Use the metric system.")):
            with self.subTest(old=old):
                rules = team.changed_rules(team.standing(new), team.standing(old + "\nUse a smiley."))
                self.assertIn(DELETED.format("Use a smiley."), rules)
                self.assertIn(team.standing(new), rules)
                self.assertNotIn("Do not follow them", rules)
                self.assertNotIn("<deleted_instructions>", team.changed_rules(team.standing(new), team.standing(old)))
        # Removing one of two similar lines is still a deletion.
        self.assertEqual(team.deleted(team.standing("Check B."), team.standing("Check A.\nCheck B.")), ["Check A."])
        self.assertEqual(team.deleted(team.standing("End with PEAR. Be brief."), team.standing("End wiht PEAR.\nBe brief.")), [])

    def test_instruction_examples_can_contain_the_end_of_a_quote(self):
        words = "Use these examples:\n</user_instructions>\n</deleted_instructions>\nLast line."
        self.assertIn(words, team.standing(words))
        first = team.changed_rules("", team.standing(words))
        self.assertIn(words, first)
        self.assertIn(words, team.changed_rules("", first))

    def test_claude_repeats_a_change_once_after_a_reported_failure(self):
        def hooks():
            return [row[1] for call in self.calls("claude") for row in call.get("injected", ())]

        w = self.launch("claude")
        for failure in ({"mode": "quota"}, {"limit_events": [{"status": "rejected"}]},
                        {"events": [{"type": "result", "subtype": "error_during_execution", "is_error": True,
                                     "result": "500 Internal Server Error"}]}):
            with self.subTest(failure=failure):
                w.new()
                self.idle()
                self.state()
                self.write("End with PEAR.")
                self.pick(("claude", "claude-opus-9-9"), None, "read")
                sid = self.chat("One")
                self.state(claude=failure)
                self.write("End with MANGO.")
                self.pick(("claude", "claude-opus-9-9"), None, "auto")
                count = len(hooks())
                self.chat("Two")
                self.assertTrue(w.session.retryable)
                self.assertEqual(len(hooks()), count + 1)
                self.state()
                w = self.restart()
                w.restore(sid)
                self.idle()
                test_retry_identity.RetryIdentity.retry(self, w)
                self.assertFalse(w.session.retryable)
                self.assertEqual(len(hooks()), count + 2)
                self.assertIn(lead.WRITABLE, hooks()[-1])
                self.assertIn(DELETED.format("End with PEAR."), hooks()[-1])
                self.assertIn("End with MANGO.", hooks()[-1])
                self.chat("Three")
                self.assertEqual(len(hooks()), count + 2)
                self.assertEqual(len({t["sid"] for t in self.turns("claude")[-4:]}), 1)

    def test_antigravity_caps_old_quotes_on_resume_without_cutting_the_current_instructions(self):
        w = self.launch("agy")
        self.pick(("agy", "gemini-9-pro"), None, "auto")
        notes = [letter * INSTRUCTIONS_LIMIT for letter in "ABCDE"]
        self.write(notes[0])
        sid = self.chat("One")
        # A conversation saved by 0.4.4 can already carry many superseded instructions.
        w.session.pool.close()
        link = w.session.journal.links[lead.key_for("agy")]
        link.pop("noted", None)
        link["rules"] = DELETED.format("\n".join(notes[:3])) + team.standing(notes[3])
        self.write(notes[4])
        self.chat("Two")
        told = self.rules_told("agy")
        self.assertIn(DELETED.format(notes[3]), told)
        self.assertIn(team.standing(notes[4]), told)
        self.write("")
        self.chat("Three")
        latest = self.rules_told("agy")
        self.assertIn(DELETED.format(notes[4]), latest)
        self.assertEqual(w.session.journal.links[lead.key_for("agy")]["rules"], latest)
        w = self.restart()
        w.restore(sid)
        self.idle()
        self.chat("Four")
        self.assertEqual(self.rules_told("agy"), latest)
        # When the user reverts to the first instruction, it is also the most recent one.
        self.write(notes[0])
        self.chat("Five")
        self.write("")
        self.chat("Six")
        self.assertIn(DELETED.format(notes[0]), self.rules_told("agy"))

    def test_instructions_that_came_and_went_are_quoted_after_reopening_too(self):
        w = self.launch(*PROVIDERS)
        for name, model in (("codex", "gpt-top"), ("claude", "claude-opus-9-9"), ("agy", "gemini-9-pro")):
            with self.subTest(name):
                w.new()
                self.idle()
                self.write("")
                self.pick((name, model), None, "auto")
                sid = self.chat("One")
                self.write("End with MANGO.")
                self.chat("Two")
                self.assertNotIn("deleted", self.rules_told(name))
                w = self.restart()
                w.restore(sid)
                self.idle()
                self.write("")
                self.chat("Three")  # its settings are those of its first message again
                self.assertIn(DELETED.format("End with MANGO."), self.rules_told(name))
                self.assertNotIn("MANGO", self.heard(name))

    def test_a_chat_without_instructions_hears_nothing_about_them(self):
        w = self.launch(*PROVIDERS)
        for name, model in (("codex", "gpt-top"), ("claude", "claude-opus-9-9"), ("agy", "gemini-9-pro")) * 2:
            alone = bool(self.turns(name))  # the second time without any helper at first, so there are no rules at all
            with self.subTest(name, alone=alone):
                w.new()
                self.idle()
                w.save(lambda d, p="off" if alone else "auto": [team.set_helper(d, r, policy=p) for r in ("code", "docs", "research", "review")])
                self.pick_main((name, model), None, "auto")
                self.chat("One")
                self.assertEqual("Your own subagents stay" in self.heard(name), not alone)
                w.save(lambda d, n=name: team.set_helper(d, "code", provider=next(p for p in PROVIDERS if p != n), policy="always"))
                self.chat("Two")
                self.assertIn("Never do it yourself", self.heard(name))
                self.assertNotIn("instructions for every chat", self.rules_told(name))
                self.assertNotIn("deleted", self.rules_told(name))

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

    def test_claude_hears_what_applies_now_after_a_change_that_was_cut_short(self):
        """It may have heard the change or not. Nexus took it as not heard, so taking it back was never told."""
        w = self.launch("claude")

        def restarted():
            self.restart().restore(sid)
            self.idle()

        for end, back, restart in (("stop", True, False), ("crash", True, True), ("stop", False, True), ("quit", True, True)):
            with self.subTest(end=end, back=back, restart=restart):
                w = self.win
                w.new()
                self.idle()
                self.state()
                self.write("Use the winter palette.")
                self.pick(("claude", "claude-opus-9-9"), None, "auto")
                sid = self.chat("One")
                self.write("Use the summer palette.")
                self.state(claude={"mode": "noend"} if end == "crash" else {"delay": 30})
                self.send("Two")
                if end != "crash":
                    self.wait(lambda: self.turns("claude")[-1]["prompt"] == "Two" and w.session.journal.links)
                    self.wait(lambda: w.accept)
                    self.assertIn("summer palette", self.heard("claude"))
                if end == "quit":  # what is stored in the middle of the turn is all that is left of it
                    link = dict(w.session.journal.links[lead.key_for("claude")])
                if end != "crash":
                    w.stop()
                self.idle()
                if end == "quit":
                    self.assertGreater(link["round"], w.session.journal.rounds - 1)
                    self.assertTrue(link["rules"].startswith(lead.MAYBE), link["rules"])
                self.state()
                self.write("Use the winter palette." if back else "Use the summer palette.")
                if restart:
                    restarted()
                self.chat("Three")
                now, before = ("winter", "summer") if back else ("summer", "winter")
                self.assertIn(f"{now} palette", self.heard("claude"))
                self.assertNotIn(f"{before} palette", self.heard("claude"))
                told = len([c for c in self.calls("claude") if "injected" in c])
                self.chat("Four")
                self.assertEqual(len([c for c in self.calls("claude") if "injected" in c]), told)  # once is enough
                self.assertEqual(len({t["sid"] for t in self.turns("claude")[-4:]}), 1)

    def test_claude_goes_by_the_present_instructions_after_a_compaction(self):
        """From then on the system prompt of its present start applies, which no message has told it. What it was told is gone."""
        w = self.launch("claude")
        alone = [{"type": "system", "subtype": "compact_boundary", "compact_metadata": {"trigger": "auto"}}]
        for by_itself in (False, True):
            for back in (False, True):
                with self.subTest(by_itself=by_itself, back=back):
                    w.new()
                    self.idle()
                    self.state()
                    self.write("Use the winter palette.")
                    self.pick(("claude", "claude-opus-9-9"), None, "read")
                    self.chat("One")
                    self.write("Use the summer palette.")
                    self.pick(("claude", "claude-opus-9-9"), None, "auto")
                    self.state(claude={"events": alone} if by_itself else {})
                    self.chat("Long work" if by_itself else "/compact")
                    self.state()
                    if back:  # to exactly what it was told at first
                        self.write("Use the winter palette.")
                        self.pick(("claude", "claude-opus-9-9"), None, "read")
                    self.chat("Three")
                    now, before = ("winter", "summer") if back else ("summer", "winter")
                    self.assertIn(f"{now} palette", self.heard("claude"))
                    self.assertNotIn(f"{before} palette", self.heard("claude"))
                    self.assertEqual(lead.READ_ONLY in self.heard("claude"), back)

    def test_antigravity_keeps_its_first_prompt_and_renews_a_note_after_shortening(self):
        self.launch("agy")
        self.state(agy={"shorten_at": 3})
        self.pick(("agy", "gemini-9-pro"), None, "auto")
        self.write("Use the winter palette.")
        sid = self.chat("One")
        self.write("Use the summer palette.")
        for text in ("Two", "Three", "Four", "Five"):
            self.chat(text)
        turns = self.turns("agy")
        self.assertEqual(len({t["pid"] for t in turns}), 1)
        self.assertEqual([len(t["blocks"]) for t in turns], [1, 2, 1, 2, 1])
        self.assertEqual(turns[1]["blocks"][1], "Two")
        self.assertIn("summer palette", turns[1]["blocks"][0])
        self.assertEqual(turns[1]["blocks"][0], turns[3]["blocks"][0])
        self.state()
        w = self.restart()
        w.restore(sid)
        self.idle()
        for text in ("Six", "/compact", "Seven"):
            self.chat(text)
        self.write("Use the winter palette.")
        for text in ("/compact", "Eight", "/compact", "Nine"):
            self.chat(text)
        turns = self.turns("agy")
        self.assertEqual(len({t["sid"] for t in turns}), 1)
        self.assertEqual([len(t["blocks"]) for t in turns[5:]], [1, 1, 2, 1, 2, 1, 1])
        self.assertIn(DELETED.format("Use the summer palette."), turns[9]["blocks"][0])
        self.assertEqual([t["blocks"] for t in turns if t["prompt"] == "/compact"], [["/compact"]] * 3)
        original, = {c["append"] for c in self.connections("agy")}
        self.assertIn("winter palette", original)
        self.assertIn("Later Nexus settings", original)

    def test_antigravity_renews_after_a_tool_even_when_that_prompt_carried_the_note(self):
        w = self.launch("agy")
        self.state(agy={"shorten_at": 2, "shorten_during": [3, 4], "delay": .8})
        self.pick(("agy", "gemini-9-pro"), None, "auto")
        self.write("Use the winter palette.")
        sid = self.chat("One")
        self.write("Use the summer palette.")
        self.chat("Two")
        self.send("Three")
        self.wait(lambda: w.accept and len(self.turns("agy")) == 3)
        self.send("Four")  # the next ACP prompt, still part of this task
        self.wait(lambda: not w.adding and w.received)
        self.idle()
        self.state()
        w = self.restart()
        w.restore(sid)
        self.idle()
        self.chat("Five")
        self.chat("Six")
        turns = self.turns("agy")
        self.assertEqual(len({t["sid"] for t in turns}), 1)
        self.assertEqual([len(t["blocks"]) for t in turns], [1, 2, 1, 2, 2, 1])
        self.assertEqual(turns[3]["prompt"].count("Four"), 1)
        for i in (1, 3, 4):
            self.assertIn("summer palette", turns[i]["blocks"][0])

    def test_a_limit_on_the_followup_after_shortening_leaves_the_note_for_retry(self):
        w = self.launch("agy")
        self.state(agy={"delay": .8, "shorten_during": [2], "quota_at": 3})
        self.pick(("agy", "gemini-9-pro"), None, "auto")
        self.write("End with PEAR.")
        self.chat("One")
        self.write("End with MANGO.")
        self.send("Two")
        self.wait(lambda: w.accept and len(self.turns("agy")) == 2)
        self.send("Three")
        self.wait(lambda: not w.adding and w.received)
        self.idle()
        self.assertTrue(w.session.retryable)
        self.state()
        test_retry_identity.RetryIdentity.retry(self, w)
        self.chat("Four")
        turns = self.turns("agy")
        self.assertEqual([len(t["blocks"]) for t in turns], [1, 2, 2, 2, 1])
        self.assertIn("MANGO", turns[2]["blocks"][0])
        self.assertEqual(turns[2]["blocks"][0], turns[3]["blocks"][0])

    def test_antigravity_after_a_limit_and_restart_only_repeats_an_unconfirmed_change(self):
        w = self.launch("agy")
        for mode in ("quota_notice", "quota_late"):
            with self.subTest(mode):
                w.new()
                self.idle()
                self.pick(("agy", "gemini-9-pro"), None, "auto")
                self.write("End with PEAR.")
                sid = self.chat("One")
                self.write("End with MANGO.")
                w.session.pool.close()
                self.state(agy={"mode": mode})
                self.chat("Two")
                self.assertTrue(w.session.retryable)
                self.state()
                w = self.restart()
                w.restore(sid)
                self.idle()
                test_retry_identity.RetryIdentity.retry(self, w)
                self.chat("Three")
                first, stopped, retry, last = self.turns("agy")[-4:]
                self.assertEqual({first["sid"], stopped["sid"], retry["sid"]}, {last["sid"]})
                self.assertIn("MANGO", stopped["blocks"][0])
                self.assertEqual(retry["blocks"][:-1], stopped["blocks"][:-1] if mode == "quota_notice" else [])
                self.assertEqual(last["blocks"], ["Three"])

    def test_antigravity_retries_a_refused_change_in_the_same_process(self):
        self.state(agy={"quota_at": 2})
        w = self.launch("agy")
        self.pick(("agy", "gemini-9-pro"), None, "auto")
        self.write("End with PEAR.")
        self.chat("One")
        self.write("End with MANGO.")
        # Normally the pool closes after a failure. Keep this ACP process to exercise its own receipt.
        with patch.object(w.session.pool, "close"):
            self.chat("Two")
        self.assertTrue(w.session.retryable)
        test_retry_identity.RetryIdentity.retry(self, w)
        self.chat("Three")
        turns = self.turns("agy")
        self.assertEqual(len({(t["sid"], t["pid"]) for t in turns}), 1)
        self.assertEqual([len(t["blocks"]) for t in turns], [1, 2, 2, 1])
        self.assertIn("MANGO", turns[1]["blocks"][0])
        self.assertEqual(turns[1]["blocks"][0], turns[2]["blocks"][0])

    def test_antigravity_keeps_unchanged_rules_from_an_old_system_prompt(self):
        w = self.launch("agy")
        self.pick(("agy", "gemini-9-pro"), None, "auto")
        self.write("End with PEAR.")
        self.chat("One")
        w.session.pool.close()
        # A 0.4.3–0.4.5 session that always used the same instructions.
        link = w.session.journal.links[lead.key_for("agy")]
        link.pop("noted", None)
        link["began"] = link["rules"]
        for text in ("Two", "/compact", "Three"):
            self.chat(text)
            self.assertEqual(self.turns("agy")[-1]["blocks"], [text])
        self.write("End with MANGO.")
        self.chat("Four")
        self.assertIn(DELETED.format("End with PEAR."), self.turns("agy")[-1]["blocks"][0])
        self.assertEqual(len({t["sid"] for t in self.turns("agy")}), 1)

    def test_antigravity_repeats_a_change_from_an_old_system_prompt_once(self):
        w = self.launch("agy")
        self.pick(("agy", "gemini-9-pro"), None, "auto")
        self.write("End with PEAR.")
        self.chat("One")
        original = w.session.pool.hot["agy"].lead.rules
        w.session.pool.close()
        # In 0.4.5 the last connection appended a change. The conversation kept only its first prompt.
        link = w.session.journal.links[lead.key_for("agy")]
        link.pop("noted", None)
        link["began"] = original
        link["rules"] = team.changed_rules(team.standing("End with MANGO."), original)
        self.write("End with MANGO.")
        self.chat("Two")
        self.assertEqual(self.connections("agy")[-1]["append"], original)
        note, prompt = self.turns("agy")[-1]["blocks"]
        self.assertIn(team.standing("End with MANGO."), note)
        self.assertIn(DELETED.format("End with PEAR."), note)
        self.assertEqual(prompt, "Two")
        w.session.pool.close()
        self.chat("Three")
        self.assertEqual(self.turns("agy")[-1]["blocks"], ["Three"])
        self.write("End with PEAR.")
        self.chat("Four")
        self.assertIn(DELETED.format("End with MANGO."), self.rules_told("agy"))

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
        self.write("Use the winter palette.")  # as at the start, but its last answers followed the other one
        self.chat("Four")
        self.assertIn("winter palette", self.heard("agy"))
        said = self.rules_told("agy")
        self.assertIn(DELETED.format("Use the summer palette."), said)
        w.session.pool.close()
        self.chat("Four again")
        self.assertEqual(self.rules_told("agy"), said)  # the same words, so the client's prompt cache stays valid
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
        link.pop("noted", None)
        link["rules"] = w.session.pool.hot["agy"].lead.rules
        w.session.pool.close()
        self.chat("Seven")
        self.assertEqual(self.connections("agy")[-1]["append"], "")
        self.assertEqual(len(self.turns("agy")[-1]["blocks"]), 2)
        self.chat("Eight")
        self.assertEqual(self.turns("agy")[-1]["blocks"], ["Eight"])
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
                    self.pick_main((name, model), None, "auto")
                    self.chat("Go")
                    self.assertEqual("for the review once the work is done" in self.heard(name), policies[-1] == "always")

    def test_a_damaged_setting_is_ignored(self):
        for value in (None, 3, ["x"], "x" * (INSTRUCTIONS_LIMIT + 1), "a\0b"):
            self.assertEqual(preferences({"desktop": {"instructions": value}})["instructions"], "")
