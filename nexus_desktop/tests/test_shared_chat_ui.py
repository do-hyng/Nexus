"""Sharing and the pinned instruction belong to one chat, even after a switch or restart."""
from unittest.mock import patch

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel

from nexus_desktop import engine
from nexus_desktop.engine import Archive, edit_preferences
from nexus_desktop.tests.test_chat_choices import ChoiceFixture
from nexus_desktop.tests.test_recent import intercept
from nexus_terminal.config import ConfigError


class SharedChat(ChoiceFixture):
    def edit(self, change):
        from nexus_desktop.workspace import RoomDialog

        def run(dialog):
            self.assertEqual(dialog.value(), self.win.session.room)
            change(dialog)
            return dialog.result()

        with intercept(RoomDialog, run, "workspace"):
            self.win.composer.room.click()
        self.idle()

    def test_pin_before_first_message_change_model_restore_and_clear(self):
        w = self.launch("claude", "agy", language="en")
        self.assertFalse(w.session.room["enabled"])
        w.composer.editor.setPlainText("Keep my draft")
        note = "  한글\n\n {name} & <literal>\u00a0".ljust(1999, "🌱") + " "

        def pin(dialog):
            self.assertEqual(dialog.windowTitle(), "Shared chat")
            self.assertIn("search", dialog.history.text())
            self.assertTrue(any("first message" in label.text() for label in dialog.findChildren(QLabel)))
            dialog.share.click()
            dialog.note.setPlainText(note + "!")
            self.assertFalse(dialog.apply.isEnabled())
            dialog.note.setPlainText(note)
            self.assertTrue(dialog.apply.isEnabled())
            dialog.apply.click()

        self.edit(pin)
        self.assertEqual(w.composer.editor.toPlainText(), "Keep my draft")
        self.assertFalse(self.turns())
        self.assertEqual(w.session.room, {"enabled": True, "note": note})
        self.pick(("claude", "claude-opus-9-9"), "max", "read")
        sid = self.chat("First")
        self.assertIn(note, self.turns("claude")[0]["prompt"])
        self.pick(("agy", "gemini-9-pro"), "medium", "read")
        self.assertEqual(Archive.choices(w.session)["room"], w.session.room)
        w.new()
        self.idle()
        self.assertEqual(w.session.room, {"enabled": False, "note": ""})
        w = self.restart()
        w.restore(sid)
        self.idle()
        self.assertEqual(self.look(), (("agy", "gemini-9-pro"), "medium", "read", "read"))
        self.assertEqual(w.session.room, {"enabled": True, "note": note})
        self.edit(lambda dialog: dialog.clear.click())  # dismissed without saving
        self.assertEqual(w.session.room["note"], note)

        def remove(dialog):
            dialog.clear.click()
            dialog.share.click()
            dialog.apply.click()

        self.edit(remove)
        self.assertEqual(Archive.choices(w.session)["room"], {"enabled": False, "note": ""})
        self.assertEqual(len(self.turns()), 1)

    def test_history_off_and_a_failed_choice_write_during_a_model_change(self):
        w = self.launch("claude", "agy")
        w.save(lambda c: edit_preferences(c, history=False))
        self.chat("첫 요청")

        def pin(dialog):
            self.assertEqual(dialog.windowTitle(), "공용 대화")
            self.assertIn("전체 기록", dialog.history.text())
            dialog.share.click()
            dialog.note.setPlainText("  Keep this.\n")
            dialog.apply.click()

        with patch.object(Archive, "keep_choices", side_effect=ConfigError("write failed")):
            self.edit(pin)
            self.assertTrue(w.choice_writer.failed)
        self.pick(("agy", "gemini-9-pro"), "medium", "read")
        self.assertEqual(Archive.choices(w.session)["room"], {"enabled": True, "note": "  Keep this.\n"})
        self.assertFalse(w.choice_writer.failed)

    def test_switching_off_keeps_the_note_private_across_a_restart_and_access_changes(self):
        w = self.launch("claude", "agy")
        self.pick(("claude", "claude-opus-9-9"), "max", "manual")
        sid = self.chat("First")
        note = "Do not send this draft."

        def pin(dialog):
            dialog.note.setPlainText(note)
            dialog.share.click()
            dialog.apply.click()

        self.edit(pin)
        self.assertEqual(self.look()[2:], ("manual", "manual"))
        self.pick(("agy", "gemini-9-pro"), "medium", "read")

        def disable(dialog):
            dialog.share.click()
            dialog.apply.click()

        self.edit(disable)
        w = self.restart()
        w.restore(sid)
        self.idle()
        self.assertEqual(w.session.room, {"enabled": False, "note": note})
        self.assertEqual(self.look()[2:], ("read", "read"))
        self.assertEqual(len(self.turns()), 1)
        self.chat("Next")
        turn, = self.turns("agy")
        self.assertNotIn(note, turn["prompt"])
        self.assertTrue({"command(*)", "write_file(*)"} <= set(turn["rules"]["deny"]))

    def unread_pin(self):
        w = self.launch("codex", "claude")

        def pin(dialog):
            dialog.note.setPlainText("An earlier instruction")
            dialog.share.click()
            dialog.apply.click()

        self.edit(pin)
        sid = self.chat("First")
        w.new()
        self.idle()
        unseal, failed = engine.unseal, []

        def read(raw):
            data = unseal(raw)
            if not failed and isinstance(data, dict) and "room" in data:
                failed.append(True)
                raise ConfigError("temporary read error")
            return data

        with patch.object(engine, "unseal", read):
            w.restore(sid)
            self.idle()
        self.assertTrue(failed)
        self.assertEqual(w.session.room, {"enabled": False, "note": ""})
        return w, sid

    def test_save_off_after_a_transient_read_failure_overrides_the_unread_pin(self):
        w, sid = self.unread_pin()
        self.edit(lambda dialog: dialog.apply.click())
        self.assertEqual(Archive.choices(w.session)["room"], {"enabled": False, "note": ""})
        self.restart().restore(sid)
        self.idle()
        self.send("Next", provider="claude")
        self.idle()
        self.assertNotIn("An earlier instruction", self.turns("claude")[-1]["prompt"])
        self.assertFalse(self.win.session.room["enabled"])

    def test_failed_opt_out_retries_against_the_saved_pin_not_the_read_error_fallback(self):
        w, sid = self.unread_pin()
        with patch("nexus_desktop.workspace.SAVE_AGAIN", 60_000):
            with patch.object(Archive, "keep_choices", side_effect=ConfigError("write failed")):
                self.edit(lambda dialog: dialog.apply.click())
            self.assertTrue(w.choice_writer.failed)
            Archive(w.store.path, w.session.cwd).keep_choices(sid, {"effort": "high"}, {"effort"})
            w.choice_writer.repeat(sid)
            self.idle()
        self.assertFalse(w.choice_writer.failed)
        saved = Archive.choices(w.session)
        self.assertEqual(saved["room"], {"enabled": False, "note": ""})
        self.assertEqual(saved["effort"], "high")
        self.restart().restore(sid)
        self.idle()
        self.chat("Continue")
        self.assertNotIn("An earlier instruction", self.turns()[-1]["prompt"])

    def test_failed_opt_out_does_not_overwrite_a_newer_room_choice(self):
        w, sid = self.unread_pin()
        newer = {"enabled": False, "note": "A newer note"}
        with patch("nexus_desktop.workspace.SAVE_AGAIN", 60_000):
            with patch.object(Archive, "keep_choices", side_effect=ConfigError("write failed")):
                self.edit(lambda dialog: dialog.apply.click())
            Archive(w.store.path, w.session.cwd).keep_choices(sid, {"room": newer}, {"room"})
            w.choice_writer.repeat(sid)
            self.idle()
        self.assertEqual(Archive.choices(w.session)["room"], newer)

    def test_unreadable_baseline_keeps_the_opt_out_pending_until_an_explicit_save(self):
        w, sid = self.unread_pin()
        with patch("nexus_desktop.workspace.SAVE_AGAIN", 60_000):
            with (patch.object(Archive, "choices", return_value={"access": "read"}),
                  patch.object(Archive, "keep_choices", side_effect=ConfigError("write failed"))):
                self.edit(lambda dialog: dialog.apply.click())
            w.choice_writer.repeat(sid)
            self.idle()
            self.assertIn(sid, w.choice_writer.pending())
            self.assertIn("공용 대화", w.notice_label.text())
            w.new()
            self.idle()
            w.restore(sid)
            self.idle()
            self.assertEqual(w.session.room, {"enabled": False, "note": ""})
            self.assertIn(sid, w.choice_writer.pending())
            self.edit(lambda dialog: dialog.apply.click())
        self.assertFalse(w.choice_writer.pending())
        self.assertEqual(Archive.choices(w.session)["room"], {"enabled": False, "note": ""})

    def test_the_current_task_locks_sharing_but_keeps_the_attachment_action(self):
        self.state(agy={"mode": "await_interrupt"})
        w = self.launch("agy")
        w.resize(935, 630)
        self.send("Review")
        self.wait(lambda: any(c.get("waiting_for_stop") for c in self.calls()))
        QTest.qWait(30)
        c = w.composer
        self.assertTrue(c.room.isVisible())
        self.assertFalse(c.room.isEnabled())
        self.assertLess(c.room.geometry().right(), c.provider.x())
        with patch("nexus_desktop.workspace.QFileDialog.getOpenFileNames", return_value=([], "")) as select:
            c.add.click()
            select.assert_called_once()
        w.stop()
        self.idle()
        self.assertTrue(c.room.isEnabled())

    def test_a_late_startup_restore_leaves_a_new_shared_chat_alone(self):
        w = self.launch("claude")
        self.chat("Earlier chat")
        w.new()
        self.idle()

        def enable(dialog):
            dialog.share.click()
            dialog.apply.click()

        w.reload_list(auto=True)
        self.edit(enable)
        self.assertIsNone(w.active_id)
        self.assertEqual(w.session.room, {"enabled": True, "note": ""})
        self.assertEqual(len(self.turns()), 1)
