"""End-to-end conversation checks against the local CLI protocol fixtures."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QLabel

from nexus_desktop.engine import Archive
from nexus_desktop.tests.test_desktop import DesktopFixture, QTest


ASK = "Which layout should I use?\n1. Cards\n2. List\n3. Timeline"


class Clarifications(DesktopFixture):
    def test_archived_link_is_replaced_only_on_pre_turn_refusal(self):
        self.state(codex={"text": ASK})
        w = self.launch("codex")
        self.send("Name these layouts")
        self.idle()
        first = self.turns()[0]
        w.session.close()
        self.state(codex={"archived": True})
        self.send("Use the third layout")
        self.idle()
        self.assertEqual(w.session.journal.state, "done", w.activity.logs.toPlainText())
        self.assertEqual(len(self.turns()), 2)
        last = self.turns()[-1]
        self.assertNotEqual(last["sid"], first["sid"])
        self.assertIn("Which layout should I use?", last["prompt"])
        self.assertIn("Use the third layout", last["prompt"])
        self.assertEqual(w.session.capture[-1]["usage"]["input"], 120)
        events = [r for r in self.calls() if "connect" in r]
        self.assertEqual([e["connect"] for e in events], ["thread/start", "thread/resume", "thread/start"])
        self.assertEqual({e["reviewer"] for e in events}, {"auto_review"})
        self.assertIn("보관된 Codex", w.activity.logs.toPlainText())

    def test_unrelated_archive_and_post_start_failures_never_restart(self):
        w = self.launch("codex")
        self.send("First turn")
        self.idle()
        w.session.close()
        self.state(codex={"archived": "different"})
        self.send("Second turn")
        self.idle()
        self.assertEqual(w.session.journal.state, "paused")
        self.assertEqual(len(self.turns()), 1)
        self.assertEqual([r["connect"] for r in self.calls() if "connect" in r], ["thread/start","thread/resume"])
        self.assertTrue(w.composer.send.isEnabled())
        w.new()
        self.idle()
        self.state(codex={"turn_archived": True})
        self.send("Another chat")
        self.idle()
        self.assertEqual(w.session.journal.state, "uncertain")
        self.assertEqual(len(self.turns()), 2)
        self.assertEqual([r["connect"] for r in self.calls() if "connect" in r].count("thread/start"), 2)

    def test_stop_sends_client_cancellation_and_never_opens_recovery(self):
        w = self.launch("codex", "claude", "agy")
        for name in ("codex", "claude", "agy"):
            with self.subTest(name=name):
                w.new()
                self.idle()
                self.state(**{name: {"mode":"await_interrupt"}})
                self.send("Build a site", provider=name)
                self.wait(lambda: any(c.get("waiting_for_stop") for c in self.calls(name)))
                QTest.qWait(150)
                w.composer.send.click()
                self.idle()
                self.assertEqual([c.get("cancelled") for c in self.calls(name) if "cancelled" in c], [name])
                self.assertEqual(len(self.turns(name)), 1)
                self.assertIsNone(w.session.pending)
                self.assertFalse(w.progress.isVisible())
                self.assertFalse(w.resume.isVisible())
                self.assertTrue(w.composer.send.isEnabled())
                labels = [q.text() for q in w.thread_view.findChildren(QLabel)]
                self.assertIn("Nexus", labels)
                self.assertEqual(labels.count("응답 중지됨"), 1)
                self.assertFalse(w.notice.isVisible())

    def native(self, name):
        self.state(**{name:{"mode":"native_question"}})
        w = self.launch(name)
        self.send("Help with choices")
        self.wait(lambda: w.chat.inquiry is not None)
        self.assertEqual(w.visible_entries()[0]["state"], "waiting")
        self.assertTrue(w.visible_entries()[0]["live_wait"])
        row = w.recents.itemWidget(w.recents.show_rows[w.active_id])
        self.assertEqual(len(row.findChildren(QFrame, "waitingDot")), 1)
        self.assertIsNone(w.prompt)
        panel = w.chat.choices
        self.assertIn("1/2", panel.hint.text())
        self.assertFalse(w.progress.isVisible())
        self.assertTrue(w.composer.send.isEnabled())
        # Only the second Codex question allows custom answers.
        self.assertEqual(panel.editor.isVisible(), name != "codex")
        self.assertFalse(w.composer.editor.isReadOnly())
        QTest.keyClicks(w.composer.editor, "Draft")
        self.assertEqual(w.composer.editor.toPlainText(), "Draft")
        self.mouse(panel.rows[1][0])
        self.wait(lambda: w.chat.inquiry and w.chat.inquiry.current == 2)
        self.assertIs(w.chat.choices, panel)
        self.assertTrue(panel.editor.isVisible())
        self.assertEqual(w.composer.editor.toPlainText(), "Draft")
        self.assertEqual(len(self.turns()), 1)
        if name == "codex":
            QTest.keyClicks(panel.editor, "Gallery")
            QTest.keyClick(panel.editor, Qt.Key.Key_Return)
            expected = {"q0":{"answers":["Bold"]},"q1":{"answers":["Gallery"]}}
        else:
            for k in (Qt.Key.Key_Space, Qt.Key.Key_2, Qt.Key.Key_Space, Qt.Key.Key_Return):
                QTest.keyClick(panel.editor, k)
            expected = {"Which style?":"Bold","Which pages?":"About, Home"}
        self.idle()
        self.assertEqual([c["input_replies"] for c in self.calls(name) if "input_replies" in c], [expected])
        self.assertEqual(len(self.turns()), 1)
        self.assertEqual(w.session.journal.state, "done")
        self.assertIsNone(w.chat.choices)
        turn = Archive.read(w.session)[0][-1]
        replies = [e for e in turn["events"] if not e[1]]
        self.assertEqual([e[0] for e in replies], [1, 2])
        self.assertEqual(replies[0][2], "Bold")
        self.assertEqual(len(turn["answers"]), 3)

    def test_question_accepts_slash_and_complete_command_as_literal_answers(self):
        for name, answer in (("codex", "/"), ("claude", "/compact"), ("codex", "    pass"), ("claude", "    run()")):
            with self.subTest(name):
                before = len(self.calls(name))
                self.state(**{name: {"mode": "native_question"}})
                w = self.launch(name)
                w.new()
                self.idle()
                self.send("Choose routes", provider=name)
                self.wait(lambda: w.chat.inquiry)
                w.chat.choices.rows[1][0].click()
                self.wait(lambda: w.chat.inquiry and w.chat.inquiry.current == 2)
                editor = w.chat.choices.editor
                if name == "claude" and answer.startswith(" "):
                    editor.insertPlainText(answer)  # a paste, since Space on an empty field toggles a choice
                else:
                    QTest.keyClicks(editor, answer)
                self.assertTrue(w.composer.commands.isHidden())
                self.assertIsNone(w.composer.commands.current())
                if name == "codex":
                    w.chat.choices.send.click()
                else:
                    QTest.keyClick(editor, Qt.Key.Key_Return)
                self.idle()
                reply, = [c["input_replies"] for c in self.calls(name)[before:] if "input_replies" in c]
                self.assertEqual(reply["q1"]["answers"] if name == "codex" else [reply["Which pages?"]], [answer])
                w.composer.editor.setPlainText("/")
                self.assertTrue(w.composer.commands.isVisible())
                w.close()

    def test_app_server_question(self):
        self.native("codex")

    def test_codex_question_inside_a_message(self):
        reply = "Question: Which style?\nThe user answered: Bold\n\nQuestion: Name?\nThe user answered: Gallery"
        for mode in ("async_question", "async_question_ends"):
            with self.subTest(mode):
                self.state(codex={"mode": mode})
                w = self.launch("codex")
                before = len(self.turns())
                self.send("Help with choices")
                self.wait(lambda: w.chat.inquiry is not None)
                QTest.keyClick(w.chat.choices.target(), Qt.Key.Key_Down)
                QTest.keyClick(w.chat.choices.target(), Qt.Key.Key_Return)
                self.wait(lambda: w.chat.inquiry and w.chat.inquiry.current == 2)
                QTest.keyClicks(w.chat.choices.target(), "Gallery")
                QTest.keyClick(w.chat.choices.target(), Qt.Key.Key_Return)
                self.idle()
                turns = self.turns()[before:]
                if mode == "async_question":  # answered inside the turn that asked
                    self.assertEqual([c["addition"] for c in self.calls() if "addition" in c], [reply])
                    self.assertEqual(len(turns), 1)
                else:  # that turn was already over
                    self.assertEqual(len(turns), 2)
                    self.assertEqual(turns[1]["prompt"], reply)
                self.assertTrue(w.activity.answers[-1]["ok"])
                self.assertIn("답변", w.activity.answers[-1]["text"])
                w.close()

    def test_a_helper_that_asks_is_told_to_decide(self):
        self.state(claude={"handoffs": [{"role": "review", "task": "Check it", "files": ["app.py"]}]},
                   codex={"mode": "async_question"})
        w = self.launch("claude", "codex")
        self.send("검토해줘", provider="claude")
        self.idle()
        self.assertIsNone(w.chat.inquiry)
        said, = [c["addition"] for c in self.calls("codex") if "addition" in c]
        self.assertIn("Choose the most reasonable option yourself", said)
        self.assertTrue(next(c for c in self.calls("claude") if "handoff" in c)["handoff"])

    def test_claude_ask_user_question(self):
        self.native("claude")

    def test_native_question_stop_before_any_reply(self):
        self.state(codex={"mode":"native_question"})
        w = self.launch("codex")
        self.send("Pick a design")
        self.wait(lambda: w.chat.inquiry)
        QTest.keyClick(w.composer.editor, Qt.Key.Key_Escape)
        self.idle()
        self.assertFalse(any("input_replies" in c for c in self.calls()))
        self.assertIsNone(w.chat.inquiry)
        self.assertIsNone(w.session.pending)
        self.assertTrue(w.composer.send.isEnabled())
        self.assertEqual(len(self.turns()), 1)

    def test_reject_cross_session_and_secret_prompts(self):
        w = self.launch("codex","claude")
        for provider, mode in (("codex","foreign_question"), ("codex","secret_question"), ("claude","foreign_question")):
            w.new()
            self.idle()
            self.state(**{provider: {"mode":mode}})
            self.send("Question",provider=provider)
            self.idle()
            self.assertFalse(any(c.get("input_replies") for c in self.calls()))
            self.assertIsNone(w.chat.inquiry)
            self.assertIsNone(w.prompt)
