"""The slash menu is a local control, even in a chat with active model workers."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel

from nexus_desktop import exports
from nexus_desktop.commands import PermissionPicker, matches
from nexus_desktop.engine import edit_preferences
from nexus_desktop.permission_ui import FullWarning, ToolPrompt
from nexus_desktop.settings import Settings
from nexus_desktop.tests import test_desktop as td
from nexus_desktop.tests.test_library import seed
from nexus_desktop.tests.test_recent import intercept
from nexus_terminal.config import ConfigStore


class CommandTests(td.DesktopFixture):
    def pick(self, mode, text="/permissions"):
        def choose(box):
            self.assertEqual(list(box.options), ["manual", "ask", "full", "read", "block"])
            self.assertEqual(box.current, exports.mode_for(self.win))
            box.options[mode].click()
            return box.result()
        with intercept(PermissionPicker, choose):
            self.win.composer.editor.setPlainText(text)
            self.win.submit()
        self.idle()
        self.assertEqual(self.win.composer.editor.toPlainText(), "")

    def test_localized_menu_uses_one_english_command_and_five_session_modes(self):
        w = self.launch(language="en")
        editor, menu = w.composer.editor, w.composer.commands
        w.overrides = {"kind": "code", "effort": "high"}
        self.assertFalse(menu.isVisible())
        for text in ("explain /permissions", "/권한", "/tmp/example", "/permissions\nmessage",
                     "/permissions full", "/project", "//server/path"):
            self.assertFalse(matches(text))
        seen = []
        for lang, first in (("en", "Ask for approval"), ("ko", "직접 승인")):
            w.save(lambda cfg: edit_preferences(cfg, language=lang))
            editor.setPlainText("/")
            self.assertTrue(menu.isVisible())
            self.assertEqual([cmd.name for cmd in menu.choices], ["/permissions"])

            def check(box):
                box.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
                box.show()
                QTest.qWait(30)
                self.assertEqual(len(box.options), 5)
                self.assertIn(first, box.options["manual"].accessibleName())
                self.assertEqual([m for m, btn in box.options.items() if btn.isChecked()], ["ask"])
                self.assertIs(box.focusWidget(), box.options["ask"])
                self.assertTrue(all(btn.isVisible() for btn in box.options.values()))
                for btn in box.options.values():
                    self.assertTrue(btn.accessibleDescription())
                    self.assertTrue(all(btn.rect().contains(lab.geometry()) for lab in btn.findChildren(QLabel)))
                QTest.keyClick(box, Qt.Key.Key_Escape)
                seen.append(lang)
                return box.result()

            with intercept(PermissionPicker, check):
                QTest.mouseClick(menu.rows["/permissions"], Qt.MouseButton.LeftButton)
            self.assertFalse(menu.isVisible())
        self.assertEqual(seen, ["en", "ko"])
        self.assertEqual(w.overrides, {"kind": "code", "effort": "high"})
        self.assertEqual(exports.mode_for(w), "ask")
        self.assertFalse(w.active_id or self.turns())

    def test_keyboard_completion_cancel_and_session_override(self):
        w = self.launch()
        editor, menu = w.composer.editor, w.composer.commands
        editor.setPlainText("/p")
        QTest.keyClick(editor, Qt.Key.Key_Escape)
        self.assertFalse(menu.isVisible())
        self.assertEqual(editor.toPlainText(), "/p")
        editor.setPlainText("/per")
        QTest.keyClick(editor, Qt.Key.Key_Tab)
        self.assertEqual(editor.toPlainText(), "/permissions")

        def choose(box):
            box.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
            box.show()
            QTest.keyClick(box.options["ask"], Qt.Key.Key_Up)
            self.assertIs(box.focusWidget(), box.options["manual"])
            QTest.keyClick(box.focusWidget(), Qt.Key.Key_Return)
            return box.result()

        with intercept(PermissionPicker, choose):
            QTest.keyClick(editor, Qt.Key.Key_Return)
        self.idle()
        self.assertEqual(exports.mode_for(w), "manual")
        self.assertEqual(w.composer.access.currentData(), "manual")
        self.assertEqual(exports.default_for(w), "ask")
        w.close()
        w = self.launch()
        self.assertEqual(exports.mode_for(w), "ask")
        self.assertEqual(exports.access_mode(w.cfg, self.project, "unrelated"), "ask")
        dlg = Settings(w, 7)
        self.assertEqual(dlg.tool_mode.currentData(), "ask")
        self.assertEqual(dlg.tool_mode.count(), 5)
        self.assertFalse(dlg.ask_panel.isHidden())
        dlg.close()
        self.pick("block", "/permissioins")
        self.assertEqual(exports.mode_for(w), "block")
        self.pick("read", "/ permissions")
        self.assertEqual(exports.mode_for(w), "read")
        self.assertFalse(self.turns())

    def test_composer_before_first_turn_syncs_with_slash_and_keeps_draft(self):
        folder = self.enterContext(TemporaryDirectory(dir=Path(__file__).resolve().parents[2],
                                                      prefix=".nexus-permission-test-"))
        self.project = Path(folder)
        w = self.launch("claude", language="en")
        editor, combo = w.composer.editor, w.composer.access
        self.assertFalse(hasattr(w, "access_badge"))
        self.assertEqual([combo.itemData(i) for i in range(combo.count())],
                         ["manual", "ask", "full", "read", "block"])
        self.assertEqual(combo.display_text(), "Permissions · Auto")
        editor.setPlainText("Start here")

        def select(mode):
            combo.pick(mode)
            combo.activated.emit(combo.currentIndex())
            self.idle()
            self.assertEqual(editor.toPlainText(), "Start here")

        def click_cancel(box):
            self.assertEqual(combo.currentData(), "manual")
            box.cancel.click()
            return box.result()

        def click_allow(box):
            self.assertEqual(combo.currentData(), "manual")
            self.assertTrue(box.allow.isEnabled())
            box.allow.click()
            return box.result()

        select("manual")
        with intercept(FullWarning, click_cancel, "settings"):
            select("full")
        self.assertEqual(combo.currentData(), "manual")
        self.assertEqual(exports.mode_for(w), "manual")
        with intercept(FullWarning, click_allow, "settings"):
            select("full")
        self.assertTrue(combo.property("fullAccess"))
        self.assertEqual(exports.mode_for(w), "full")
        self.assertEqual(exports.default_for(w), "ask")
        self.assertFalse(w.active_id or self.turns())
        self.pick("read")
        self.assertEqual(combo.currentData(), "read")
        self.assertFalse(combo.property("fullAccess"))
        w.new()
        self.idle()
        self.assertEqual(combo.currentData(), "ask")
        self.assertFalse(self.turns())

    def test_late_startup_restore_does_not_drop_a_new_session_choice(self):
        w = self.launch()
        saved = seed(self.config, self.project, "Existing chat")
        self.pick("read")
        w.reload_list(auto=True)
        self.idle()
        self.assertIn(saved.sid, [item["id"] for item in w.entries])
        self.assertIsNone(w.active_id)
        self.assertEqual(w.composer.access.currentData(), "read")
        self.assertEqual(exports.mode_for(w), "read")
        w.new()
        self.idle()
        w.reload_list(auto=True)
        self.idle()
        self.assertEqual(saved.sid, w.active_id)
        self.assertEqual(w.composer.access.currentData(), "ask")
        self.assertFalse(self.turns())

    def test_numeric_full_needs_confirmation_and_exact_command_never_goes_to_ai(self):
        # Full access rejects AppData, where the default Windows fixture lives.
        folder = self.enterContext(TemporaryDirectory(dir=Path(__file__).resolve().parents[2],
                                                      prefix=".nexus-permission-test-"))
        self.project = Path(folder)
        w = self.launch("codex")
        editor = w.composer.editor
        editor.setPlainText("/permissions")
        QTest.keyClick(editor, Qt.Key.Key_Escape)

        def digit(box):
            QTest.keyClick(box, Qt.Key.Key_3)
            return box.result()

        def cancel(box):
            self.assertTrue(box.allow.isEnabled())
            self.assertFalse(hasattr(box, "check"))
            QTest.keyClick(box, Qt.Key.Key_Escape)
            return box.result()

        with intercept(PermissionPicker, digit), intercept(FullWarning, cancel, "settings"):
            w.composer.send.click()
        self.assertFalse(editor.toPlainText())
        self.assertEqual(exports.mode_for(w), "ask")

        def confirm(box):
            QTest.keyClick(box.allow, Qt.Key.Key_Return)
            return box.result()

        # A different folder at the same path must not inherit the confirmation.
        path, stamp = exports.folder_info(self.project)
        changed = [stamp[0], stamp[1] + 1, *stamp[2:]]
        with intercept(FullWarning, confirm, "settings"), patch.object(
                exports, "folder_info", side_effect=[(path, stamp), (path, changed)]):
            self.pick("full")
        self.assertEqual(exports.mode_for(w), "ask")
        with intercept(FullWarning, confirm, "settings"):
            self.pick("full")
        self.assertEqual(exports.mode_for(w), "full")
        stored = ConfigStore(self.config).load()
        self.assertEqual(exports.access_mode(stored, self.project, w.session.journal.scope), "ask")
        self.pick("ask")
        self.assertEqual(exports.mode_for(w), "ask")
        self.assertFalse(self.turns())

    def test_slash_cannot_become_an_addition_or_change_an_active_run(self):
        w = self.launch("claude")
        with patch.object(w, "add") as add, patch("nexus_desktop.window.PermissionPicker") as picker:
            w.state, w.accept, w.active_id = "running", True, "test"
            try:
                w.composer.editor.setPlainText("/permissions")
                w.submit()
                self.assertIn("진행 중", w.notice_label.text())
                self.assertEqual(w.composer.editor.toPlainText(), "/permissions")
                picker.assert_not_called()
                add.assert_not_called()
                w.composer.editor.setPlainText("Explain /permissions")
                w.submit()
                add.assert_called_once_with("Explain /permissions")
            finally:
                w.state, w.accept, w.active_id = "idle", False, None

    def test_full_warning_only_responds_to_a_fresh_press_in_both_languages(self):
        w = self.launch()
        for language in ("ko", "en"):
            w.save(lambda cfg: edit_preferences(cfg, language=language))
            for persistent in (False, True):
                box = FullWarning(w, persistent=persistent)
                box.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
                box.show()
                QTest.qWait(15)
                self.assertIs(box.focusWidget(), box.allow)
                self.assertFalse(hasattr(box, "check"))
                self.assertTrue(box.allow.isEnabled())
                labels = " ".join(lab.text() for lab in box.findChildren(QLabel))
                if language == "en":
                    self.assertNotRegex(labels, "[가-힣]" if "내 프로젝트" not in labels else "세션|위험|기본값")
                    self.assertIn("New and reopened chats" if persistent else "Only for this session", labels)
                else:
                    self.assertIn("다시 여는 대화" if persistent else "현재 세션에서만", labels)
                held = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier,
                                 "\r", True, 1)
                td.QT.sendEvent(box.allow, held)
                QTest.keyClick(box.allow, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
                self.assertFalse(box.confirmed)
                self.assertTrue(box.isVisible())
                QTest.keyClick(box.allow, Qt.Key.Key_Enter, Qt.KeyboardModifier.KeypadModifier)
                self.assertTrue(box.confirmed)
                self.assertFalse(box.isVisible())
                box.deleteLater()
        box = FullWarning(w)
        box.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        box.show()
        box.cancel.setFocus()
        QTest.keyClick(box.cancel, Qt.Key.Key_Return)
        self.assertFalse(box.isVisible() or box.confirmed)
        box.deleteLater()

    def test_session_mode_survives_turns_but_not_switches_reopen_or_other_windows(self):
        w = self.launch("codex")
        settings = Settings(w, 7)
        settings.tool_mode.pick("manual")
        settings.tool_mode.activated.emit(settings.tool_mode.currentIndex())
        settings.close()
        self.idle()
        self.assertEqual(exports.default_for(w), "manual")
        saved = self.config.read_bytes()
        self.pick("ask")
        self.assertEqual(self.config.read_bytes(), saved)
        self.assertEqual(exports.mode_for(w), "ask")
        for text in ("Implement a small page", "Edit it once"):
            self.send(text, "code", difficulty="easy")
            self.idle()
            self.assertTrue(w.session.pool.hot["codex"].native_review)
        sid = w.active_id
        self.assertIsNotNone(sid)
        self.pick("read")
        self.assertFalse(w.session.pool.hot)
        self.send("Another edit", "code", difficulty="easy")
        self.idle()
        self.assertEqual(len(self.turns()), 2)
        w.composer.editor.clear()
        w.new()
        self.idle()
        self.assertEqual(exports.mode_for(w), "manual")
        self.pick("block")
        w.restore(sid)
        self.idle()
        self.assertEqual(exports.mode_for(w), "manual")
        self.assertIsNone(w.session.access.override)
        self.send("Edit after opening the same chat", "code", difficulty="easy")
        self.idle()
        worker = w.session.pool.hot["codex"]
        self.assertFalse(worker.native_review or worker.full)
        self.assertTrue(worker.interactive)
        self.pick("read")
        other = self.launch()
        self.assertEqual(exports.mode_for(other), "manual")
        self.assertEqual(exports.mode_for(w), "read")

    def test_default_change_leaves_explicit_session_choice_intact(self):
        w = self.launch()
        self.pick("read")
        panel = Settings(w, 7)
        self.assertEqual(panel.tool_mode.currentData(), "ask")
        self.assertFalse(panel.file_mode.isEnabled())
        panel.tool_mode.pick("block")
        panel.tool_mode.activated.emit(panel.tool_mode.currentIndex())
        panel.close()
        self.idle()
        self.assertEqual(exports.default_for(w), "block")
        self.assertEqual(exports.mode_for(w), "read")
        w.new()
        self.idle()
        self.assertEqual(exports.mode_for(w), "block")
        self.assertIsNone(w.session.access.override)
        self.assertFalse(self.turns())

    def test_one_project_choice_routes_requests_from_all_three_clients(self):
        names = ("codex", "claude", "agy")
        self.state(**{name: {"mode": "ask"} for name in names})
        w = self.launch(*names)
        self.pick("manual")
        for name, refusal in zip(names, ("decline", "deny", "no")):
            with self.subTest(name=name):
                self.send("Write a sample page", "code", difficulty="easy", provider=name)
                self.inline(ToolPrompt).no.click()
                self.idle()
                self.assertIn(refusal, [r.get("permission") for r in self.calls(name)])
                worker = w.session.pool.hot[name]
                self.assertTrue(worker.interactive)
                self.assertFalse(worker.native_review or worker.full)
                if name == "codex":
                    self.assertIn("user", [r.get("reviewer") for r in self.calls(name)])
                elif name == "claude":
                    self.assertIn("acceptEdits", self.turns(name)[-1]["args"])
                else:
                    self.assertIn("acp", self.turns(name)[-1]["args"])
        self.pick("block")
        self.assertFalse(w.session.pool.hot or w.permission_grants)
        self.assertEqual(len(self.turns()), 3)
        self.assertTrue(all("/permissions" not in row["prompt"] for row in self.turns()))

    def test_restricted_categories_stay_restricted_when_switching_modes(self):
        w = self.launch("claude")
        self.assertTrue(w.save(lambda cfg: edit_preferences(cfg, ask_command=False)))
        self.pick("manual")
        self.pick("ask")
        box = PermissionPicker(w)
        self.assertIn("중지", box.options["ask"].accessibleDescription())
        self.assertIn(box.options["ask"].accessibleDescription(), w.composer.access.toolTip())
        box.close()
        self.assertFalse(ConfigStore(self.config).load()["desktop"]["ask_command"])
        self.state(claude={"mode": "ask"})
        self.send("Test", "code", difficulty="easy")
        self.idle()
        self.assertIn("deny", [r.get("permission") for r in self.calls("claude")])
        self.assertFalse(w.session.pool.hot["claude"].native_review)
