"""The slash menu is a local control, even in a chat with active model workers."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel

from nexus_desktop import modes
from nexus_desktop.commands import matches
from nexus_desktop.engine import edit_preferences
from nexus_desktop.permission_ui import ToolPrompt
from nexus_desktop.settings import ACCESS, Settings
from nexus_desktop.tests import test_desktop as td
from nexus_desktop.tests.test_library import seed
from nexus_terminal.config import ConfigStore


class CommandTests(td.DesktopFixture):
    def rows(self, text="/permissions"):
        """Open the list as a command does. It takes the place of the command menu, without a window of its own."""
        w = self.win
        w.composer.editor.setPlainText(text)
        w.submit()
        rows = w.composer.permission_list
        self.assertTrue(rows.isVisible())
        self.assertFalse(w.composer.commands.isVisible() or QApplication.activeModalWidget())
        self.assertEqual(w.composer.editor.toPlainText(), "")
        self.assertEqual(list(rows.rows), ["auto", "manual", "read", "full"])
        return rows

    def pick(self, mode, text="/permissions"):
        rows = self.rows(text)
        self.assertEqual(rows.selected, modes.mode_for(self.win))
        rows.rows[mode].click()
        if mode == "full":
            rows.rows[rows.YES].click()
        self.assertFalse(rows.isVisible())
        self.idle()

    def test_localized_menu_uses_one_english_command_and_every_session_mode(self):
        # Full access rejects AppData, where the default Windows fixture lives.
        self.project = Path(self.enterContext(TemporaryDirectory(dir=Path(__file__).resolve().parents[2],
                                                                 prefix=".nexus-permission-test-")))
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

            QTest.mouseClick(menu.rows["/permissions"], Qt.MouseButton.LeftButton)
            rows = w.composer.permission_list
            self.assertTrue(rows.isVisible() and not menu.isVisible())
            self.assertFalse(QApplication.activeModalWidget())
            self.assertEqual(list(rows.rows), ["auto", "manual", "read", "full"])
            self.assertIn(first, rows.rows["manual"].accessibleName())
            self.assertEqual([m for m, item in rows.rows.items() if item.isChecked()], ["auto"])
            self.assertEqual([bool(item.accessibleDescription()) for item in rows.rows.values()], [True, False, False, False])
            self.assert_focus(editor)
            QTest.qWait(30)
            for page in (rows.ROOT, "full"):  # the second one asks about full access
                if page == "full":
                    rows.rows["full"].click()
                    QTest.qWait(30)
                texts = [lab.text() for lab in rows.findChildren(QLabel) if lab.isVisible()]
                if lang == "en":
                    self.assertNotRegex(" ".join(texts), "[가-힣]")
                for item in rows.rows.values():
                    self.assertTrue(item.isVisible() and item.detail.text())
                    for lab in item.findChildren(QLabel):
                        self.assertTrue(item.rect().contains(lab.geometry()), lab.text())
                        self.assertGreaterEqual(lab.height(), lab.fontMetrics().height(), lab.text())
                    self.assertTrue(rows.area.viewport().rect().contains(
                        item.geometry().translated(item.parentWidget().pos())), item.title.text())
            for _ in range(2):
                QTest.keyClick(editor, Qt.Key.Key_Escape)
            self.assertFalse(rows.isVisible() or menu.isVisible())
            seen.append(lang)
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

        QTest.keyClick(editor, Qt.Key.Key_Return)
        rows = w.composer.permission_list
        self.assertEqual(rows.selected, "auto")
        QTest.keyClick(editor, Qt.Key.Key_Down)
        self.assertEqual(rows.selected, "manual")
        QTest.keyClick(editor, Qt.Key.Key_Return)
        self.assertFalse(rows.isVisible())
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

        self.wait(lambda: w.session.checking and w.session.checking[-1].done())
        select("manual")
        rows = w.composer.permission_list
        for answer in (rows.NO, rows.YES):  # the selector asks with the same list as the command, without a window of its own
            select("full")
            self.assertEqual((rows.isVisible(), rows.page, list(rows.rows), rows.selected), (True, "full", [rows.YES, rows.NO], rows.YES))
            self.assertTrue(rows.warning.isVisible())
            self.assertFalse(QApplication.activeModalWidget() or self.dialog.called)
            self.assertEqual((combo.currentData(), modes.mode_for(w)), ("manual", "manual"))
            rows.rows[answer].click()
            self.assertEqual((rows.isVisible(), modes.mode_for(w)), (False, "full" if answer == rows.YES else "manual"))
        self.assertEqual(editor.toPlainText(), "Start here")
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

    def test_full_access_needs_a_yes_of_its_own_and_the_command_never_goes_to_an_ai(self):
        # Full access rejects AppData, where the default Windows fixture lives.
        folder = self.enterContext(TemporaryDirectory(dir=Path(__file__).resolve().parents[2],
                                                      prefix=".nexus-permission-test-"))
        self.project = Path(folder)
        w = self.launch("codex")
        editor = w.composer.editor
        editor.setPlainText("/permissions")
        QTest.keyClick(editor, Qt.Key.Key_Escape)
        QTest.keyClick(editor, Qt.Key.Key_Return)
        rows = w.composer.permission_list

        def question():
            self.assertEqual((rows.page, list(rows.rows), rows.selected), ("full", [rows.YES, rows.NO], rows.YES))
            self.assertTrue(rows.warning.isVisible())
            self.assertEqual(modes.mode_for(w), "auto")

        def root():
            self.assertEqual((rows.page, rows.selected), (rows.ROOT, "full"))
            self.assertFalse(rows.warning.isVisible())

        held = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier, "\r", True, 1)
        QTest.keyClick(editor, Qt.Key.Key_End)
        for leave in ("escape", "no", "left"):
            with self.subTest(leave):
                QTest.keyClick(editor, Qt.Key.Key_Return)
                td.QT.sendEvent(editor, held)  # the key that opened the question must not answer it too
                question()
                if leave == "no":
                    QTest.keyClick(editor, Qt.Key.Key_Down)
                    self.assertEqual(rows.selected, rows.NO)
                QTest.keyClick(editor, {"escape": Qt.Key.Key_Escape, "no": Qt.Key.Key_Return, "left": Qt.Key.Key_Left}[leave])
                root()
        QTest.keyClick(editor, Qt.Key.Key_Escape)
        self.assertFalse(rows.isVisible() or editor.toPlainText())
        self.assertEqual(modes.mode_for(w), "auto")

        # A different folder at the same path must not inherit the confirmation.
        path, stamp = modes.folder_info(self.project)
        changed = [stamp[0], stamp[1] + 1, *stamp[2:]]
        with patch.object(modes, "folder_info", side_effect=[(path, stamp), (path, changed)]):
            self.pick("full")
        self.assertEqual(modes.mode_for(w), "auto")
        # The page that was open before must not pass on its approval to a folder opened since.
        self.rows().rows["full"].click()
        question()
        rows.hide()
        self.assertEqual(modes.mode_for(w), "auto")
        self.pick("full")
        self.assertEqual(modes.mode_for(w), "full")
        self.assertTrue(w.composer.access.property("fullAccess"))
        stored = ConfigStore(self.config).load()
        self.assertEqual(modes.access_mode(stored, self.project, w.session.journal.scope), "auto")
        self.pick("auto")
        self.assertEqual(modes.mode_for(w), "auto")
        self.assertFalse(self.turns())

    def test_the_list_gives_way_to_the_selector_below_and_to_typing(self):
        w = self.launch("codex")
        rows = self.rows()
        w.composer.access.opening.emit()
        self.assertFalse(rows.isVisible())
        rows = self.rows()
        QTest.keyClicks(w.composer.editor, "text")
        self.assertFalse(rows.isVisible())
        self.assertEqual(w.composer.editor.toPlainText(), "text")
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
                QTest.keyClicks(w.composer.editor, "/permissions")
                if by_key:
                    QTest.keyClick(w.composer.editor, Qt.Key.Key_Return)
                else:
                    w.composer.commands.rows["/permissions"].click()
                w.composer.permission_list.rows[mode].click()
                self.assertEqual(w.composer.editor.toPlainText(), "")
                self.assertIs(w.prompt, card)
                self.assertEqual(w.session.next_access.override, mode)
                self.assertEqual(modes.mode_for(w), "auto")
        finally:
            card.no.click()
            self.idle()

    def test_slash_in_a_running_chat_is_local_and_defers_until_the_boundary(self):
        w = self.launch("claude")
        with patch.object(w.chat, "add") as add:
            w.state, w.accept, w.active_id = "running", True, "test"
            w.session.planned_mode = modes.mode_for(w)
            try:
                self.rows().rows["read"].click()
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

    def test_the_list_from_the_selector_closes_on_every_refusal_and_never_answers_itself(self):
        folder = self.enterContext(TemporaryDirectory(dir=Path(__file__).resolve().parents[2], prefix=".nexus-permission-test-"))
        self.project = Path(folder)
        w = self.launch("codex")
        editor, combo, rows = w.composer.editor, w.composer.access, w.composer.permission_list
        held = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier, "\r", True, 1)
        for language in ("ko", "en"):
            w.save(lambda cfg: edit_preferences(cfg, language=language))
            for leave in ("escape", "no", "left", "back", "another mode"):
                with self.subTest(language=language, leave=leave):
                    combo.pick("full")
                    combo.activated.emit(combo.currentIndex())
                    self.assertEqual((rows.page, rows.selected, combo.currentData()), ("full", rows.YES, "auto"))
                    words = " ".join(x.text() for x in rows.findChildren(QLabel) if x.isVisible())
                    self.assertIn("데이터가 사라지거나 유출" if language == "ko" else "data loss, leaks", words)
                    td.QT.sendEvent(editor, held)  # the key that picked the row must not answer it too
                    self.assertTrue(rows.isVisible())
                    if leave == "back":
                        rows.back.click()
                    elif leave == "no":
                        rows.rows[rows.NO].click()
                    elif leave == "another mode":
                        combo.opening.emit()
                    else:
                        QTest.keyClick(editor, Qt.Key.Key_Escape if leave == "escape" else Qt.Key.Key_Left)
                    self.assertEqual((rows.isVisible(), modes.mode_for(w), combo.currentData()), (False, "auto", "auto"))
        self.rows().rows["full"].click()  # opened by the command, it goes back to its own first page
        rows.rows[rows.NO].click()
        self.assertEqual((rows.isVisible(), rows.page), (True, rows.ROOT))
        self.assertFalse(self.turns())

    def test_full_access_as_the_default_asks_in_the_same_words(self):
        folder = self.enterContext(TemporaryDirectory(dir=Path(__file__).resolve().parents[2], prefix=".nexus-permission-test-"))
        self.project = Path(folder)
        w = self.launch("codex")
        for language, scope, words in (("ko", "따로 고르지 않은 대화", "데이터가 사라지거나 유출"), ("en", "without their own choice", "data loss, leaks")):
            w.save(lambda cfg: edit_preferences(cfg, language=language))
            for answer in (False, True):
                with self.subTest(language=language, answer=answer):
                    settings = Settings(w, ACCESS)
                    self.dialog.reset_mock()
                    self.dialog.return_value = answer
                    settings.tool_mode.pick("full")
                    settings.tool_mode.activated.emit(settings.tool_mode.currentIndex())
                    self.idle()
                    self.dialog.assert_called_once()
                    text = str(self.dialog.call_args.args[3])
                    self.assertIn(scope, text)
                    self.assertIn(words, text)
                    self.assertEqual(self.dialog.call_args.kwargs["lines"], [w.session.cwd])
                    self.assertEqual(modes.default_for(w), "full" if answer else "auto")
                    self.assertEqual(settings.tool_mode.currentData(), "full" if answer else "auto")
                    settings.tool_mode.pick("auto")
                    settings.tool_mode.activated.emit(settings.tool_mode.currentIndex())
                    self.idle()
                    settings.close()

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
