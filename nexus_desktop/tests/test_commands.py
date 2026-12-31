"""The slash menu is a local control, even in a chat with active model workers."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel

from nexus_desktop import modes
from nexus_desktop.commands import PermissionPicker, matches
from nexus_desktop.engine import edit_preferences
from nexus_desktop.permission_ui import FullWarning, ToolPrompt
from nexus_desktop.settings import ACCESS, Settings
from nexus_desktop.tests import test_desktop as td
from nexus_desktop.tests.test_library import seed
from nexus_desktop.tests.test_recent import intercept
from nexus_terminal.config import ConfigStore


class CommandTests(td.DesktopFixture):
    def pick(self, mode, text="/permissions"):
        def choose(box):
            self.assertEqual(list(box.options), ["auto", "manual", "read", "full"])
            self.assertEqual(box.current, modes.mode_for(self.win))
            box.options[mode].click()
            return box.result()
        with intercept(PermissionPicker, choose):
            self.win.composer.editor.setPlainText(text)
            self.win.submit()
        self.idle()
        self.assertEqual(self.win.composer.editor.toPlainText(), "")

    def test_localized_menu_uses_one_english_command_and_every_session_mode(self):
        w = self.launch(language="en")
        editor, menu = w.composer.editor, w.composer.commands
        self.assertFalse(menu.isVisible())
        for text in ("explain /permissions", "/권한", "/tmp/example", "/permissions\nmessage",
                     "/permissions full", "/project", "//server/path"):
            self.assertFalse(matches(text))
        seen = []
        for lang, first in (("en", "Ask for approval"), ("ko", "직접 승인")):
            w.save(lambda cfg: edit_preferences(cfg, language=lang))
            editor.setPlainText("/")
            self.assertTrue(menu.isVisible())
            self.assertEqual([cmd.name for cmd in menu.choices], ["/permissions", "/compact", "/tokens", "/model"])
            title = "Choose Nexus or a model" if lang == "en" else "Nexus 또는 모델 선택"
            self.assertIn(title, menu.rows["/model"].accessibleName())

            def check(box):
                box.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
                box.show()
                QTest.qWait(30)
                self.assertEqual(len(box.options), 4)
                self.assertIn(first, box.options["manual"].accessibleName())
                self.assertEqual([m for m, btn in box.options.items() if btn.isChecked()], ["auto"])
                self.assertIs(box.focusWidget(), box.options["auto"])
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
        self.assertEqual(modes.mode_for(w), "auto")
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
            QTest.keyClick(box.options["auto"], Qt.Key.Key_Down)
            self.assertIs(box.focusWidget(), box.options["manual"])
            QTest.keyClick(box.focusWidget(), Qt.Key.Key_Return)
            return box.result()

        with intercept(PermissionPicker, choose):
            QTest.keyClick(editor, Qt.Key.Key_Return)
        self.idle()
        self.assertEqual(modes.mode_for(w), "manual")
        self.assertEqual(w.composer.access.currentData(), "manual")
        self.assertEqual(modes.default_for(w), "auto")
        w.close()
        w = self.launch()
        self.assertEqual(modes.mode_for(w), "auto")
        self.assertEqual(modes.access_mode(w.cfg, self.project, "unrelated"), "auto")
        dlg = Settings(w, ACCESS)
        self.assertEqual(dlg.tool_mode.currentData(), "auto")
        self.assertEqual(dlg.tool_mode.count(), 4)
        dlg.close()
        self.pick("manual", "/permissioins")
        self.assertEqual(modes.mode_for(w), "manual")
        self.pick("read", " /permissions ")
        self.assertEqual(modes.mode_for(w), "read")
        self.assertFalse(self.turns())

    def test_composer_before_first_turn_syncs_with_slash_and_keeps_draft(self):
        folder = self.enterContext(TemporaryDirectory(dir=Path(__file__).resolve().parents[2],
                                                      prefix=".nexus-permission-test-"))
        self.project = Path(folder)
        w = self.launch("claude", language="en")
        editor, combo = w.composer.editor, w.composer.access
        self.assertFalse(hasattr(w, "access_badge"))
        self.assertEqual([combo.itemData(i) for i in range(combo.count())],
                         ["auto", "manual", "read", "full"])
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

        self.wait(lambda: w.session.checking and w.session.checking[-1].done())
        select("manual")
        with intercept(FullWarning, click_cancel, "settings"):
            select("full")
        self.assertEqual(combo.currentData(), "manual")
        self.assertEqual(modes.mode_for(w), "manual")
        with intercept(FullWarning, click_allow, "settings"):
            select("full")
        self.assertTrue(combo.property("fullAccess"))
        self.assertEqual(modes.mode_for(w), "full")
        self.assertEqual(modes.default_for(w), "auto")
        self.assertFalse(w.active_id or self.turns())
        self.pick("read")
        self.assertEqual(combo.currentData(), "read")
        self.assertFalse(combo.property("fullAccess"))
        w.new()
        self.idle()
        self.assertEqual(combo.currentData(), "auto")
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
        self.assertEqual(modes.mode_for(w), "read")
        w.new()
        self.idle()
        w.reload_list(auto=True)
        self.idle()
        self.assertEqual(saved.sid, w.active_id)
        self.assertEqual(w.composer.access.currentData(), "auto")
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
            QTest.keyClick(box, Qt.Key.Key_4)
            return box.result()

        def cancel(box):
            self.assertTrue(box.allow.isEnabled())
            self.assertFalse(hasattr(box, "check"))
            QTest.keyClick(box, Qt.Key.Key_Escape)
            return box.result()

        with intercept(PermissionPicker, digit), intercept(FullWarning, cancel, "settings"):
            w.composer.send.click()
        self.assertFalse(editor.toPlainText())
        self.assertEqual(modes.mode_for(w), "auto")

        def confirm(box):
            QTest.keyClick(box.allow, Qt.Key.Key_Return)
            return box.result()

        # A different folder at the same path must not inherit the confirmation.
        path, stamp = modes.folder_info(self.project)
        changed = [stamp[0], stamp[1] + 1, *stamp[2:]]
        with intercept(FullWarning, confirm, "settings"), patch.object(
                modes, "folder_info", side_effect=[(path, stamp), (path, changed)]):
            self.pick("full")
        self.assertEqual(modes.mode_for(w), "auto")
        with intercept(FullWarning, confirm, "settings"):
            self.pick("full")
        self.assertEqual(modes.mode_for(w), "full")
        stored = ConfigStore(self.config).load()
        self.assertEqual(modes.access_mode(stored, self.project, w.session.journal.scope), "auto")
        self.pick("auto")
        self.assertEqual(modes.mode_for(w), "auto")
        self.assertFalse(self.turns())

    def test_permissions_during_approval_changes_only_the_next_turn(self):
        self.state(codex={"mode": "ask"})
        w = self.launch("codex")
        self.send("Build", provider="codex")
        self.wait(lambda: w.prompt)
        card = w.prompt
        try:
            for by_key, mode in ((True, "read"), (False, "auto")):
                def choose(box):
                    box.options[mode].click()
                    return box.result()
                with intercept(PermissionPicker, choose):
                    QTest.keyClicks(w.composer.editor, "/permissions")
                    if by_key:
                        QTest.keyClick(w.composer.editor, Qt.Key.Key_Return)
                    else:
                        w.composer.commands.rows["/permissions"].click()
                self.assertEqual(w.composer.editor.toPlainText(), "")
                self.assertIs(w.prompt, card)
                self.assertEqual(w.session.next_access.override, mode)
                self.assertEqual(modes.mode_for(w), "auto")
        finally:
            card.no.click()
            self.idle()

    def test_slash_in_a_running_chat_is_local_and_defers_until_the_boundary(self):
        w = self.launch("claude")
        def select_read(box):
            self.assertFalse(box.settings.isEnabled())
            box.options["read"].click()
            return box.result()
        with patch.object(w.chat, "add") as add, intercept(PermissionPicker, select_read):
            w.state, w.accept, w.active_id = "running", True, "test"
            w.session.planned_mode = modes.mode_for(w)
            try:
                w.composer.editor.setPlainText("/permissions")
                w.submit()
                self.assertEqual(modes.mode_for(w), "auto")
                self.assertEqual(w.session.next_access.override, "read")
                self.assertIn("다음 메시지", w.hint.text())
                self.assertFalse(w.composer.editor.toPlainText())
                add.assert_not_called()
                w.select_session_access(w.composer.access.findData("auto"))
                self.assertEqual(w.session.next_access.override, "auto")
                self.assertIsNone(w.session.access_change)
                w.composer.editor.setPlainText("Explain /permissions")
                w.submit()
                add.assert_called_once_with("Explain /permissions", held=False)
                w.chat.messages.storing = ""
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
                    self.assertIn("chats without their own choice" if persistent else "Only for this chat", labels)
                else:
                    self.assertIn("따로 고르지 않은 대화" if persistent else "이 대화에만", labels)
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

    def test_a_chat_keeps_its_mode_and_never_passes_it_on(self):
        w = self.launch("codex")
        settings = Settings(w, ACCESS)
        settings.tool_mode.pick("manual")
        settings.tool_mode.activated.emit(settings.tool_mode.currentIndex())
        settings.close()
        self.idle()
        self.assertEqual(modes.default_for(w), "manual")
        saved = self.config.read_bytes()
        self.pick("auto")
        self.assertEqual(self.config.read_bytes(), saved)
        self.assertEqual(modes.mode_for(w), "auto")
        for text in ("Implement a small page", "Edit it once"):
            self.send(text)
            self.idle()
            self.assertTrue(w.session.pool.hot["codex"].native_review)
        sid = w.active_id
        self.assertIsNotNone(sid)
        self.pick("read")
        self.assertFalse(w.session.pool.hot)
        self.send("Another edit")
        self.idle()
        self.assertEqual(self.connections()[-1]["scope"], "read-only")
        w.new()
        self.idle()
        self.assertEqual(modes.mode_for(w), "manual")
        self.pick("read")
        w.restore(sid)
        self.idle()
        self.assertEqual(modes.mode_for(w), "read")
        self.pick("manual")
        self.send("Edit after opening the same chat")
        self.idle()
        worker = w.session.pool.hot["codex"]
        self.assertFalse(worker.native_review or worker.full)
        self.assertTrue(worker.interactive)
        self.pick("read")
        other = self.launch()
        self.assertEqual(modes.mode_for(other), "manual")
        self.assertEqual(modes.mode_for(w), "read")

    def test_default_change_leaves_explicit_session_choice_intact(self):
        w = self.launch()
        self.pick("read")
        panel = Settings(w, ACCESS)
        self.assertEqual(panel.tool_mode.currentData(), "auto")
        panel.tool_mode.pick("manual")
        panel.tool_mode.activated.emit(panel.tool_mode.currentIndex())
        panel.close()
        self.idle()
        self.assertEqual(modes.default_for(w), "manual")
        self.assertEqual(modes.mode_for(w), "read")
        w.new()
        self.idle()
        self.assertEqual(modes.mode_for(w), "manual")
        self.assertIsNone(w.session.access.override)
        self.assertFalse(self.turns())

    def test_one_project_choice_routes_requests_from_all_three_clients(self):
        names = ("codex", "claude", "agy")
        self.state(**{name: {"mode": "ask"} for name in names})
        w = self.launch(*names)
        self.pick("manual")
        for name, refusal in zip(names, ("decline", "deny", "no")):
            with self.subTest(name=name):
                self.send("Write a sample page", provider=name)
                self.inline(ToolPrompt).no.click()
                self.idle()
                self.assertIn(refusal, [r.get("permission") for r in self.calls(name)])
                worker = w.session.pool.hot[name]
                self.assertTrue(worker.interactive)
                self.assertFalse(worker.native_review or worker.full)
                if name == "codex":
                    self.assertIn("user", [r.get("reviewer") for r in self.calls(name)])
                elif name == "claude":
                    self.assertIn("manual", self.turns(name)[-1]["args"])
                else:
                    self.assertIn("acp", self.turns(name)[-1]["args"])
        self.pick("read")
        self.assertFalse(w.session.pool.hot or w.permission_grants)
        self.assertEqual(len(self.turns()), 3)
        self.assertTrue(all("/permissions" not in row["prompt"] for row in self.turns()))
