"""Offline end-to-end checks for the conversation and all three client protocols."""
from pathlib import Path
from unittest import TestCase

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel

from nexus_desktop import exports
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
        self.assertEqual(notes, [NOTE, "commentary"])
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
    def visible_text(self):
        return "\n".join(w.toPlainText() for w in self.win.thread_view.findChildren(TextView) if w.isVisible())

    def updates(self, name, legacy=False):
        self.state(**{name: {"update": NOTE, "text": FINAL, "delay": .85}})
        w = self.launch(name)
        if legacy:
            w.save(lambda cfg: exports.set_access(cfg, w.session.cwd, w.session.journal.scope, "block"))
        self.send("Look at the page", "question")
        self.wait(lambda: NOTE in self.visible_text())
        self.assertEqual(w.state, "running")
        self.assertNotIn(FINAL, self.visible_text())
        self.assertEqual(list(w.stage_updates), [NOTE])
        for value in ("raw-command", "private thought", "hidden reasoning", "foreign conversation", "child text"):
            self.assertNotIn(value, self.visible_text())
        self.idle()
        self.assertEqual(len(self.turns()), 1)
        self.assertEqual(w.activity.answers[0]["usage"]["output"], 9)
        self.assertFalse(w.stage_updates)
        self.assertEqual(self.visible_text().count(NOTE), 1)
        self.assertEqual(self.visible_text().count(FINAL), 1)
        if name != "agy" or legacy:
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

    def test_claude_public_message(self):
        self.updates("claude")

    def test_antigravity_acp_public_message(self):
        self.updates("agy")

    def test_antigravity_stream_json_public_message(self):
        self.updates("agy", legacy=True)

    def test_live_text_is_literal_redacted_and_not_in_compact_history(self):
        note = "<b>hello</b> account@example.com \x1b[31mtest\x1b[0m"
        self.state(claude={"update": note, "delay": .55})
        w = self.launch("claude")
        w.save(lambda cfg: edit_preferences(cfg, history=False))
        self.send("Test", "question")
        self.wait(lambda: "<b>hello</b> <account> test" in self.visible_text())
        self.assertNotIn("account@example", self.visible_text())
        self.idle()
        self.assertNotIn("hello", str(Archive.read(w.session)))
        self.assertNotIn("hello", str(w.session.history))

    def test_followup_order_is_independent_of_ui_and_database_callback_order(self):
        w = self.launch("codex")
        w.set_state("running")
        w.followup(18, "Repeat")
        w.followup(18, "Repeat", received=True)
        w.followup(19, "Repeat", received=True)
        w.followup(19, "Repeat")
        w.set_state("idle")
        self.wait(lambda: self.visible_text().count("Repeat") == 2)
        self.assertEqual(w.received, {18, 19})

    def test_two_followups_and_queued_stop_in_same_antigravity_chat(self):
        self.state(agy={"delay": 1.8})
        w = self.launch("agy")
        self.send("Review the task", "question")
        self.wait(lambda: w.accept and self.turns())
        for n in (1, 2):
            self.send("Make the heading shorter")
            self.wait(lambda: not w.adding and len(w.received) == n)
            self.assertEqual(self.visible_text().count("Make the heading shorter"), n)
        self.assertEqual(len(self.turns()), 1)
        w.composer.stop.click()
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
        self.send("First question", "question")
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
        self.send("Write a page", "code", difficulty="easy")
        card = self.inline(ToolPrompt)
        self.wait(lambda: NOTE in self.visible_text())
        self.assertEqual(len({(b.y(), b.height()) for b in (card.no, card.repeat, card.yes)}), 1)
        sid = w.active_id
        folder = Path(w.session.workdir)
        (folder / "before.txt").write_text("leave me")
        w.composer.editor.setPlainText("Keep this draft")
        w.composer.stop.click()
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
        self.send("New question", "question")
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

    def test_unexpected_disconnect_can_end_without_replaying(self):
        self.state(claude={"mode": "noend"})
        w = self.launch("claude")
        self.send("Write a page", "code", difficulty="easy")
        self.idle()
        sid = w.active_id
        self.assertTrue(w.resume.isVisible())
        self.assertTrue(w.end_paused.isVisible())
        w.new()
        self.idle()
        w.restore(sid)
        self.idle()
        w.end_paused.click()
        self.idle()
        self.assertEqual(len(self.turns()), 1)
        self.assertIsNone(w.session.pending)
        self.assertFalse(w.resume.isVisible())
        self.assertTrue(w.composer.send.isEnabled())
        self.assertFalse(w.notice.isVisible())
        self.assertTrue(Archive.read(w.session)[0][-1]["stopped"])
        self.assertEqual(w.active_id, sid)

    def test_automatic_labels_change_together_without_changing_settings(self):
        w = self.launch("codex", language=None)
        saved = w.cfg["providers"].copy()
        for locale, names in (("ko", ("모델 · 자동", "추론 · 자동")), ("en", ("Model · Auto", "Effort · Auto"))):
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
        self.send("Create a website", "code", difficulty="easy")
        self.wait(lambda: w.live_activity and w.live_activity[0].isVisible())
        self.assertEqual(w.live_activity[0].text(), "Claude · 파일 변경")
        self.assertNotIn("자기소개.html", self.visible_text())
        self.assertTrue((Path(w.session.workdir) / "자기소개.html").is_file())
        QTest.keyClick(w.composer.editor, Qt.Key.Key_Escape)
        self.idle()
        self.assertFalse(w.live_activity)
        self.assertFalse(w.session.pending)
        self.assertTrue(Archive.read(w.session)[0][-1]["stopped"])
        self.assertTrue((Path(w.session.workdir) / "자기소개.html").is_file())

    def test_progress_and_followup_are_in_order_when_reopened(self):
        self.state(claude={"update": NOTE, "delay": 1.0, "text": FINAL})
        w = self.launch("claude")
        self.send("First", "question")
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
