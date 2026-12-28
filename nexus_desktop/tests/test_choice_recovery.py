"""A safe permission for this opening is not a request to change the saved chat."""
from unittest.mock import patch

from PySide6.QtWidgets import QLabel, QMessageBox

from nexus_desktop import engine
from nexus_desktop.engine import Archive
from nexus_desktop.tests import test_shared_chat_ui
from nexus_desktop.tests.test_chat_choices import ChoiceFixture
from nexus_desktop.tests.test_model_access import choose
from nexus_terminal.config import ConfigError


class ChoiceRecovery(ChoiceFixture):
    edit = test_shared_chat_ui.SharedChat.edit
    pin = {"enabled": True, "note": "Keep this instruction"}

    def trouble(self, *, pending=None, blank=False, fresh=False):
        self.enterContext(patch("nexus_desktop.workspace.SAVE_AGAIN", 60_000))
        w = self.launch("codex", "claude")
        if not blank:
            other = self.chat("Other chat")
            w.new()
            self.idle()

        def enable(dialog):
            dialog.share.click()
            dialog.note.setPlainText(self.pin["note"])
            dialog.apply.click()

        self.edit(enable)
        self.pick(("codex", "gpt-top"), None, "auto" if pending == "access" else "manual")
        sid = self.chat("First")
        if pending:
            with patch.object(Archive, "keep_choices", side_effect=ConfigError("temporary write failure")):
                if pending == "model":
                    w.composer.provider.select_choice(("claude", "claude-opus-9-9"))
                else:
                    self.pick(("codex", "gpt-top"), None, "manual")
                self.idle()
            self.assertEqual(list(w.choice_writer.wanted[sid][2]), [pending])
        if blank:
            w.new()
        else:
            w.restore(other)
        self.idle()
        if fresh:
            w = self.restart()
        unseal = engine.unseal

        def unread(raw):
            value = unseal(raw)
            if isinstance(value, dict) and value.get("room") == self.pin and "model" in value:
                raise ConfigError("temporary read failure")
            return value

        with patch.object(engine, "unseal", unread):
            w.restore(sid)
            self.idle()
        self.assertEqual(self.look()[-1], "read")
        self.assertEqual(w.session.room, {"enabled": False, "note": ""})
        self.dialog.reset_mock()
        return w, sid

    def test_model_waiting_does_not_hide_the_read_error_or_replace_the_pin(self):
        w, sid = self.trouble(pending="model")
        self.assertIn("읽기 전용으로 열었습니다", w.notice_label.text())
        self.dialog.return_value = QMessageBox.StandardButton.No
        self.edit(lambda d: d.apply.click())
        self.dialog.assert_called_once()
        self.assertEqual(self.dialog.call_args.args[-1], QMessageBox.StandardButton.No)
        self.restart().restore(sid)
        self.idle()
        self.assertEqual(self.look()[0], ("claude", "claude-opus-9-9"))
        self.assertEqual(self.look()[-1], "manual")
        self.assertEqual(self.win.session.room, self.pin)
        self.chat("Continue")
        self.assertIn(self.pin["note"], self.turns("claude")[-1]["prompt"])

    def test_return_from_an_empty_chat_still_warns_and_allows_an_explicit_opt_out(self):
        w, sid = self.trouble(blank=True)
        warnings = []

        def save(dialog):
            warnings.append(bool(dialog.findChildren(QLabel, "warning")))
            dialog.apply.click()

        self.edit(save)
        self.assertEqual(warnings, [True])
        self.dialog.assert_called_once()
        self.assertEqual(Archive.choices(w.session)["room"], {"enabled": False, "note": ""})
        self.assertEqual(Archive.choices(w.session)["access"], "manual")
        self.assertEqual(self.look()[-1], "read")
        self.edit(lambda d: d.apply.click())
        self.dialog.assert_called_once()
        self.restart().restore(sid)
        self.idle()
        self.assertEqual(self.win.session.room, {"enabled": False, "note": ""})

    def effort(self):
        picker = self.win.composer.effort
        choose(picker, "low")
        picker.activated.emit(picker.currentIndex())
        self.idle()

    def test_an_unreadable_row_survives_an_unrelated_change_and_retry(self):
        w, sid = self.trouble()
        before = Archive.choices(w.session)
        with patch.object(engine, "unseal", side_effect=ConfigError("still unreadable")):
            self.effort()
        self.assertEqual(Archive.choices(w.session), before)
        self.assertIn(sid, w.choice_writer.pending())
        w.choice_writer.repeat(sid)
        self.idle()
        self.assertEqual(Archive.choices(w.session), {**before, "effort": "low"})
        self.assertEqual(self.look()[-1], "read")
        self.assertEqual(w.choice_writer.pending(), [])

    def test_a_pending_permission_is_preserved_without_granting_it_while_unverified(self):
        w, sid = self.trouble(pending="access")
        self.effort()
        self.assertEqual(self.look()[-1], "read")
        self.assertEqual(Archive.choices(w.session)["access"], "manual")
        self.restart().restore(sid)
        self.idle()
        self.assertEqual(self.look()[-1], "manual")

    def select_read(self):
        picker = self.win.composer.access
        picker.pick("read")
        picker.activated.emit(picker.currentIndex())
        self.idle()

    def test_selecting_read_explicitly_persists_it_even_when_already_restricted(self):
        w, sid = self.trouble(pending="model")
        self.select_read()
        self.assertEqual(Archive.choices(w.session)["access"], "read")
        self.restart().restore(sid)
        self.idle()
        self.assertEqual(self.look()[-1], "read")
        self.assertEqual(self.win.session.room, self.pin)

    def first_read_and_save_failed(self):
        w, sid = self.trouble(fresh=True)
        with patch.object(engine, "unseal", side_effect=ConfigError("still unreadable")):
            self.select_read()
        self.assertIn(sid, w.choice_writer.pending())
        self.assertEqual(Archive.choices(w.session)["access"], "manual")
        return w, sid

    def test_explicit_read_survives_a_failed_first_open_and_first_save(self):
        w, sid = self.first_read_and_save_failed()
        w.choice_writer.repeat(sid)
        self.idle()
        self.assertEqual(Archive.choices(w.session)["access"], "read")
        self.assertEqual(Archive.choices(w.session)["room"], self.pin)

    def test_recovered_first_open_respects_a_newer_permission_from_another_window(self):
        w, sid = self.first_read_and_save_failed()
        Archive(w.store.path, w.session.cwd).keep_choices(sid, {"access": "auto"}, {"access"})
        w.new()
        self.idle()
        w.restore(sid)
        self.idle()
        w.choice_writer.repeat(sid)
        self.idle()
        self.assertEqual(Archive.choices(w.session)["access"], "auto")
        self.assertEqual(Archive.choices(w.session)["room"], self.pin)
