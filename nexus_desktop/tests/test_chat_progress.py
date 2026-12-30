"""Offline end-to-end checks for the conversation and all three client protocols."""
from pathlib import Path
from unittest import TestCase, mock

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QPushButton
from shiboken6 import isValid

from nexus_desktop import modes
from nexus_desktop.engine import Archive, edit_preferences
from nexus_desktop.permission_ui import ToolPrompt
from nexus_desktop.tests.test_desktop import DesktopFixture, QTest
from nexus_desktop.widgets import Request, TextView
from nexus_terminal import providers

NOTE = "Checking the page layout."
FINAL = "The page is ready."


class PublicMessages(TestCase):
    def test_only_public_text_reaches_preview(self):
        notes = []
        col = providers.Collector("claude", on_message=lambda p, s: notes.append(s))
        for extra in ({"parent_tool_use_id": "tool"}, {"isReplay": True},
                      {"isSidechain": True}, {"error": "invalid"}):
            col._claude({"type": "assistant", "message": {"content": [{"type": "text", "text": "nested"}]}, **extra})
        col._claude({"type": "assistant", "message": {"content": [
            {"type": "thinking", "thinking": "hidden"}, {"type": "tool_result", "text": "result"},
            {"type": "redacted_thinking", "data": "private"}, {"type": "text", "text": NOTE}]}})
        self.assertEqual(notes, [NOTE])
        col = providers.Collector("codex", on_message=lambda p, s: notes.append(s))
        for phase in ("commentary", "analysis", "final_answer"):
            col._codex({"type": "item.completed", "item": {"type": "agent_message", "phase": phase, "text": phase}})
        self.assertEqual(notes, [NOTE, "commentary", "final_answer"])
        self.assertEqual(col.text, "final_answer")

    def test_legacy_antigravity_delta_buffers_are_scoped_to_the_step(self):
        notes = []
        col = providers.Collector("agy", on_message=lambda p, s: notes.append(s))
        for step, kind, delta, state in ((1, "agent_response", "First ", "ACTIVE"),
                                         (1, "thinking", "secret", "DONE"),
                                         (2, "agent_response", "Second ", "ACTIVE"),
                                         (2, "agent_response", "update", "DONE"),
                                         (1, "agent_response", "update", "DONE")):
            col._agy({"event": "step_update", "step_update": {"step_type": kind, "step_index": step,
                       "text_delta": delta, "state": state}})
        self.assertEqual(notes, ["Second update", "First update"])
        self.assertFalse(col.text)


class ChatProgress(DesktopFixture):
    def test_moving_progress_releases_the_old_layout_item(self):
        chat = self.launch().chat
        for inside in (True, False, True, False):
            source, target = (chat.home_slot, chat.thread_slot) if inside else (chat.thread_slot, chat.home_slot)
            old = source.itemAt(1)
            self.assertIs(old.widget(), chat.progress)
            chat.show_chat(inside)
            self.assertFalse(isValid(old))
            self.assertEqual(source.indexOf(chat.progress), -1)
            self.assertEqual(target.indexOf(chat.progress), 1)
            self.assertEqual(chat.progress.maximumWidth(), 740 if inside else 730)

    def visible_text(self):
        return "\n".join(w.toPlainText() for w in self.win.thread_view.findChildren(TextView) if w.isVisible())

    def updates(self, name, legacy=False):
        self.state(**{name: {"update": NOTE, "text": FINAL, "delay": .85}})
        w = self.launch(name)
        if legacy:
            w.save(lambda cfg: modes.set_access(cfg, w.session.cwd, w.session.journal.scope, "manual"))
        self.send("Look at the page")
        self.wait(lambda: NOTE in self.visible_text())
        self.assertEqual(w.state, "running")
        self.assertNotIn(FINAL, self.visible_text())
        self.assertEqual(len(w.stage_updates), 1)
        for value in ("raw-command", "private thought", "hidden reasoning", "foreign conversation", "child text"):
            self.assertNotIn(value, self.visible_text())
        self.idle()
        self.assertEqual(len(self.turns()), 1)
        self.assertEqual(w.activity.answers[0]["usage"]["output"], 9)
        self.assertFalse(w.stage_updates)
        self.assertEqual(self.visible_text().count(NOTE), 1)
        self.assertEqual(self.visible_text().count(FINAL), 1)
        self.assertNotIn(NOTE, w.session.history[-1][1])
        sid = w.active_id
        w.new()
        self.idle()
        w.restore(sid)
        self.idle()
        self.assertEqual(self.visible_text().count(NOTE), 1)
        self.assertEqual(self.visible_text().count(FINAL), 1)
        self.assertEqual(len(self.turns()), 1)

    def test_codex_public_message(self):
        self.updates("codex")

    def test_a_web_search_is_a_step_and_never_an_assistant_message(self):
        query = "서울 날씨 오늘 기상청"
        self.state(codex={"query": query, "delay": .7, "text": FINAL})
        w = self.launch("codex")
        self.send("날씨 알려줘")
        self.wait(lambda: w.chat.works)
        step = next(iter(w.chat.works[0].steps.values()))
        self.assertEqual((step["kind"], step["title"], step["state"]), ("web", query, "running"))
        self.wait(lambda: w.phase.full == "Codex · 웹 검색 중")  # the status line has its own event
        self.assertNotIn(query, self.visible_text())
        self.idle()
        self.assertNotIn(query, str(w.session.history))
        self.assertNotIn(query, str(Archive.read(w.session)[0][-1]["answers"]))
        self.assertEqual(len(self.turns()), 1)

    def test_chat_offering_help_has_no_waiting_dot_or_required_reply(self):
        answer = "안녕하세요! 😊 무엇을 도와드릴까요?"
        self.state(codex={"text":answer})
        w = self.launch("codex")
        self.send("안녕")
        self.idle()
        self.assertEqual(w.session.journal.state, "done")
        self.assertFalse(w.session.pending)
        self.assertNotIn("답변하기", w.composer.editor.placeholderText())
        self.assertEqual(self.visible_text().splitlines(), ["안녕", answer])
        self.assertFalse(w.visible_entries()[0].get("unread"))
        self.assertEqual(w.visible_entries()[0]["state"], "done")
        self.assertTrue(w.composer.provider.isEnabled())
        sid = w.active_id
        w.new()
        self.idle()
        w.restore(sid)
        self.idle()
        self.assertFalse(w.session.pending)
        self.assertEqual(w.visible_entries()[0]["state"], "done")

    def test_an_echo_does_not_repeat_the_answer_or_strip_the_result(self):
        reply = "    " + FINAL
        message = {"type": "assistant", "message": {"content": [{"type": "text", "text": FINAL}]}}
        self.state(claude={"events": [message], "plain_end": True, "text": reply})
        w = self.launch("claude")
        self.send("Check the layout.")
        self.idle()
        self.assertEqual(self.visible_text().count(FINAL), 1)
        turn = Archive.read(w.session)[0][-1]
        self.assertFalse([row for row in turn["events"] if row[1] == "claude"])
        self.assertEqual(turn["answers"][-1]["text"], reply)

    def test_model_prose_is_not_summarised_or_deleted_when_quoted_in_the_answer(self):
        text = "I checked the footer. Here is the exact text."
        reply = "I checked the footer. Here is the exact text. The line break is intentional."
        self.state(claude={"update": text, "text": reply})
        w = self.launch("claude")
        self.send("Please check the footer.")
        self.idle()
        self.assertEqual(self.visible_text().splitlines(), ["Please check the footer.", text, reply])
        self.assertEqual(len(self.turns()), 1)
        turn = Archive.read(w.session)[0][-1]
        self.assertEqual([row[-1] for row in turn["events"] if row[1] == "claude"], [text])
        self.assertEqual(turn["answers"][-1]["text"], reply)

    def test_single_button_stays_stop_during_typing_enter_sends_and_click_stops(self):
        self.state(claude={"mode":"await_addition", "hold_after_addition":True})
        w = self.launch("claude")
        c = w.composer
        self.assertEqual(c.send.property("symbol"), "arrow")
        self.send("Make a first pass")
        self.wait(lambda: w.accept and self.turns("claude"))
        self.assertEqual([x for x in c.surface.findChildren(QPushButton) if x is not c.add], [c.send])
        self.assertEqual(c.send.property("symbol"), "stop")
        self.assertIn("중단", c.send.accessibleName())
        self.assertTrue(w.phase_icon.timer.isActive())
        self.assertTrue(w.chat.interrupt_hint.isVisible())
        c.editor.setPlainText("한 줄 더")
        QTest.keyClick(c.editor, Qt.Key.Key_End)
        QTest.keyClick(c.editor, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
        self.assertIn("\n", c.editor.toPlainText())
        self.assertEqual(c.send.property("symbol"), "stop")
        QTest.keyClick(c.editor, Qt.Key.Key_Return)
        self.wait(lambda: w.received and not w.adding)
        self.assertEqual(w.state, "running")
        self.assertEqual(c.send.property("symbol"), "stop")
        self.assertFalse(c.editor.toPlainText())
        c.editor.setPlainText("아직 보내지 않은 내용")
        QTest.mouseClick(c.send, Qt.MouseButton.LeftButton)
        self.idle()
        self.assertEqual(c.send.property("symbol"), "arrow")
        self.assertEqual(c.editor.toPlainText(), "아직 보내지 않은 내용")
        self.assertFalse(w.phase_icon.timer.isActive())
        self.assertEqual(len(self.turns("claude")), 1)

    def test_quick_completion_after_enter_restores_the_arrow(self):
        self.state(claude={"mode":"await_addition"})
        w = self.launch("claude")
        self.send("Make a first pass")
        self.wait(lambda: w.accept and self.turns("claude"))
        self.send("One more detail")
        self.idle()
        self.assertTrue(w.received)
        self.assertEqual(w.composer.send.property("symbol"), "arrow")
        self.assertFalse(w.composer.editor.toPlainText())
        self.assertEqual(len(self.turns("claude")), 1)

    def test_silence_only_changes_status_and_never_polls_a_model(self):
        self.state(codex={"delay":1.3})
        w = self.launch("codex", language="en")
        self.send("Summarize")
        self.wait(lambda: w.accept and self.turns("codex"))
        chat = w.chat
        self.assertEqual(w.composer.send.accessibleName(), "Stop this task")
        self.assertEqual(chat.interrupt_hint.text(), "Esc to stop")
        chat.launch_time -= 165
        chat.tick()
        self.assertIn("2m 4", w.elapsed.text())
        items = w.thread_body.count()
        for seconds in (3, 60, 120):
            chat.check_activity(chat.last_event_at + seconds)
            self.assertEqual(w.thread_body.count(), items)
        self.assertIn("Waiting", w.phase.full)
        self.assertEqual(self.visible_text(), "Summarize")
        self.idle()
        self.assertNotIn("Still waiting", str(w.session.history))
        self.assertEqual(len(self.turns("codex")), 1)

    def test_claude_public_message(self):
        self.updates("claude")

    def test_antigravity_acp_public_message(self):
        self.updates("agy")

    def test_antigravity_stream_json_public_message(self):
        self.updates("agy", legacy=True)

    def test_live_text_is_literal_redacted_and_not_in_compact_history(self):
        note = "<b>hello</b> account@example.com \x1b[31mtest\x1b[0m password=sensitive42"
        self.state(claude={"update": note, "delay": .55})
        w = self.launch("claude")
        w.save(lambda cfg: edit_preferences(cfg, history=False))
        self.send("Test")
        self.wait(lambda: "<b>hello</b> account@example.com test password=<secret>" in self.visible_text())
        self.assertNotIn("sensitive", self.visible_text())
        self.idle()
        self.assertNotIn("hello", str(Archive.read(w.session)))
        self.assertNotIn("hello", str(w.session.history))

    def test_followup_order_is_independent_of_ui_and_database_callback_order(self):
        w = self.launch("codex")
        w.set_state("running")
        w.chat.show_chat(True)
        w.accept = True
        for number in (18, 19):
            with mock.patch.object(w.bus, "submit") as job:
                w.composer.editor.setPlainText("Repeat")
                w.submit()
                store, added = job.call_args.args
            receipt = (w.active_id, number, "chat")
            with mock.patch("nexus_desktop.window.Journal.enqueue",
                            side_effect=lambda text, sid, noted: noted(number) or receipt):
                self.assertEqual(store(), receipt)
            if number == 18:
                added(receipt, None)
            self.assertEqual(len(w.chat.pending_rows), 1)
            w.chat.handle("accepted", {"numbers": [number], "messages": ["Repeat"]})
            if number == 19:
                added(receipt, None)
            self.assertFalse(w.chat.pending_rows)
        w.set_state("idle")
        self.wait(lambda: self.visible_text().count("Repeat") == 2)
        self.assertEqual(w.received, {18, 19})

    def test_two_followups_and_queued_stop_in_same_antigravity_chat(self):
        self.state(agy={"mode": "await_interrupt"})
        w = self.launch("agy")
        self.send("Review the task")
        self.wait(lambda: w.accept and self.turns())
        for n in (1, 2):
            self.send("Make the heading shorter")
            self.wait(lambda: not w.adding and len(w.received) == n)
            self.assertEqual(self.visible_text().count("Make the heading shorter"), n)
        self.assertEqual(len(self.turns()), 1)
        w.composer.send.click()
        self.idle()
        self.assertFalse(w.session.pending)
        self.assertEqual(len(self.turns()), 1)
        self.assertFalse(w.resume.isVisible())
        self.assertFalse(w.notice.isVisible())
        self.assertTrue(w.composer.send.isEnabled())
        with w.session.journal.connect() as db:
            self.assertFalse(db.execute("SELECT seq FROM inbox").fetchall())
        self.assertFalse(w.session.journal.links)
        self.assertEqual(len(w.thread_view.findChildren(Request)), 3)
        sid = w.active_id
        w.new()
        self.idle()
        w.restore(sid)
        self.idle()
        self.assertEqual(self.visible_text().count("Make the heading shorter"), 2)
        self.assertEqual(len([x for x in w.thread_view.findChildren(Request) if x.isVisible()]), 3)
        self.assertEqual(len(self.turns()), 1)

    def test_antigravity_followup_reaches_same_session_next_turn_once(self):
        self.state(agy={"delay": .8})
        w = self.launch("agy")
        self.send("First question")
        self.wait(lambda: w.accept and self.turns())
        self.send("Second question")
        self.wait(lambda: not w.adding and w.received)
        self.assertEqual(self.visible_text().count("Second question"), 1)
        self.idle()
        first, second = self.turns()
        self.assertEqual(first["sid"], second["sid"])
        self.assertNotIn("Second question", first["prompt"])
        self.assertEqual(second["prompt"].count("Second question"), 1)
        self.assertEqual(self.visible_text().count("Second question"), 1)

    def cancel_at_permission(self, service):
        self.state(**{service: {"mode": "ask", "update": NOTE}})
        w = self.launch(service)
        self.send("Write a page")
        card = self.inline(ToolPrompt)
        self.assertFalse(w.phase_icon.timer.isActive())
        self.assertTrue(w.phase_icon.waiting)
        self.assertFalse(w.chat.interrupt_hint.isVisible())
        self.wait(lambda: NOTE in self.visible_text())
        self.assertEqual(len({(b.y(), b.height()) for b in (card.no, card.repeat, card.yes)}), 1)
        sid = w.active_id
        folder = Path(w.session.workdir)
        (folder / "before.txt").write_text("leave me")
        w.composer.editor.setPlainText("Keep this draft")
        w.composer.send.click()
        self.idle()
        self.assertTrue(w.composer.send.isEnabled())
        self.assertFalse(w.resume.isVisible())
        self.assertFalse(w.notice.isVisible())
        self.assertIsNone(w.prompt)
        self.assertFalse(w.permission_grants)
        self.assertFalse(w.session.pending)
        self.assertEqual(w.composer.editor.toPlainText(), "Keep this draft")
        self.assertEqual((folder / "before.txt").read_text(), "leave me")
        self.assertFalse(any(r.get("permission") in ("accept", "allow", "ok") for r in self.calls()))
        self.assertTrue(Archive.read(w.session)[0][-1]["stopped"])
        w.composer.editor.clear()
        w.new()
        self.idle()
        w.restore(sid)
        self.idle()
        self.assertFalse(w.resume.isVisible())
        self.assertEqual(len(self.turns()), 1)
        self.assertIn("응답 중지됨", [x.text() for x in w.thread_view.findChildren(QLabel)])
        self.state(**{service: {"text": "A new response."}})
        self.send("New question")
        self.idle()
        self.assertEqual(len(self.turns()), 2)
        self.assertEqual(w.active_id, sid)
        self.assertEqual(Path(w.session.workdir), folder)
        self.assertEqual(w.session.journal.state, "done")
        self.assertEqual(w.session.journal.rounds, 2)
        self.assertEqual(len(Archive.read(w.session)[0]), 2)

    def test_stop_at_codex_approval(self):
        self.cancel_at_permission("codex")

    def test_stop_at_claude_approval(self):
        self.cancel_at_permission("claude")

    def test_stop_at_antigravity_approval(self):
        self.cancel_at_permission("agy")

    def test_unexpected_disconnect_allows_new_message_without_replaying(self):
        self.state(claude={"mode": "noend"})
        w = self.launch("claude")
        self.send("Write a page")
        self.idle()
        sid = w.active_id
        self.assertFalse(w.progress.isVisible())
        self.assertTrue(w.activity.isAncestorOf(w.resume))
        self.assertFalse(w.notice.isVisible())
        self.assertTrue(w.composer.send.isEnabled())
        self.assertIn("작업 중단", [x.text() for x in w.thread_view.findChildren(QLabel)])
        w.new()
        self.idle()
        w.restore(sid)
        self.idle()
        self.assertEqual(len(self.turns()), 1)
        self.assertTrue(w.composer.send.isEnabled())
        self.assertFalse(w.progress.isVisible())
        self.state(claude={})
        self.send("새 질문입니다")
        self.idle()
        self.assertEqual(len(self.turns()), 2)
        self.assertIn("새 질문입니다", self.turns()[-1]["prompt"])
        self.assertIsNone(w.session.pending)
        self.assertFalse(w.resume.isVisible())
        self.assertTrue(w.composer.send.isEnabled())
        self.assertFalse(w.notice.isVisible())
        self.assertTrue(Archive.read(w.session)[0][-2]["stopped"])
        self.assertEqual(w.active_id, sid)

    def test_automatic_labels_change_together_without_changing_settings(self):
        w = self.launch("codex", language=None)
        saved = w.cfg["providers"].copy()
        for locale, names in (("ko", ("모델 · 자동 · Codex", "추론 · 자동")), ("en", ("Model · Auto · Codex", "Effort · Auto"))):
            w.save(lambda cfg: edit_preferences(cfg, language=locale))
            QTest.qWait(20)
            c = w.composer
            self.assertEqual((c.provider.currentText(), c.effort.currentText()), names)
            self.assertEqual(c.provider.choice(), (None, None))
            self.assertIsNone(c.effort.currentData())
            self.assertEqual(saved, w.cfg["providers"])

    def test_tool_only_events_are_temporary_and_escape_ends_without_rollback(self):
        self.state(claude={"mode": "desktop-copy", "delay": 1.6})
        w = self.launch("claude")
        self.send("Create a website")
        self.wait(lambda: w.phase.full == "Claude · 파일 변경 중")
        self.assertEqual(self.visible_text(), "Create a website")
        self.assertNotIn("Nexus", [v.text() for v in w.thread_view.findChildren(QLabel) if v.isVisible()])
        self.assertNotIn("자기소개.html", self.visible_text())
        self.assertTrue((Path(w.session.workdir) / "자기소개.html").is_file())
        QTest.keyClick(w.composer.editor, Qt.Key.Key_Escape)
        self.idle()
        self.assertFalse(w.session.pending)
        self.assertTrue(Archive.read(w.session)[0][-1]["stopped"])
        self.assertTrue((Path(w.session.workdir) / "자기소개.html").is_file())

    def test_progress_and_followup_are_in_order_when_reopened(self):
        # This case needs an in-flight addition. Give the client the next message before it answers.
        self.state(claude={"update": NOTE, "mode": "await_addition", "text": FINAL})
        w = self.launch("claude")
        self.send("First")
        self.wait(lambda: w.accept and NOTE in self.visible_text())
        self.send("Second")
        self.idle()
        self.assertEqual(len(self.turns()), 1)
        self.assertEqual(len([r for r in self.calls() if "addition" in r]), 1)
        sid = w.active_id
        w.new()
        self.idle()
        w.restore(sid)
        self.idle()
        self.assertEqual(self.visible_text().splitlines(), ["First", NOTE, "Second", FINAL])
        self.assertEqual(len(self.turns()), 1)
