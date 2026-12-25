"""Interface contract: brand mark, contrast, reachable controls and theme changes. Offline and off screen."""
from __future__ import annotations

from unittest import mock

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QSize, Qt
from PySide6.QtGui import QColor, QEnterEvent, QFocusEvent, QInputMethodEvent, QTextCursor, QTextDocument
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QPushButton, QScrollArea, QStyleOptionComboBox

from nexus_desktop import exports, theme
from nexus_desktop.details import Details
from nexus_desktop.engine import edit_preferences, preferences
from nexus_desktop.library import Library
from nexus_desktop.permission_ui import ToolPrompt
from nexus_desktop.settings import PathText, Settings
from nexus_desktop.tests import test_desktop as td
from nexus_desktop.tests.test_library import seed
from nexus_desktop.visuals import C, MARK, Combo, apply_style, brand_icon, tone
from nexus_desktop.widgets import Request, RequestOptions, TextView, typeset
from nexus_terminal.approvals import ToolRequest
from nexus_terminal.config import ConfigStore, PROVIDERS
from nexus_terminal.planner import Stage
from nexus_terminal.providers import LABELS

ANSWER = """정리했습니다.

- 첫 항목과 `코드`

```python
def one():
    return 1
```

| 항목 | 결과 |
|---|---|
| 검사 | 통과 |

끝."""


def contrast(first, second):
    def light(color):
        q = QColor(color)
        parts = [v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4 for v in (q.redF(), q.greenF(), q.blueF())]
        return .2126 * parts[0] + .7152 * parts[1] + .0722 * parts[2]
    high, low = sorted((light(first), light(second)), reverse=True)
    return (high + .05) / (low + .05)


class Interface(td.DesktopFixture):
    def tearDown(self):
        apply_style(td.QT, "light")

    def settle(self):
        QTest.qWait(40)

    def region(self, widget):
        return QRect(widget.mapTo(self.win, QPoint()), widget.size())

    def assertReachable(self, *controls):
        """Each control is whole, on top at its center, and clear of the others."""
        inside, seen = self.win.rect(), []
        for control in controls:
            name = control.accessibleName() or control.toolTip()
            area = self.region(control)
            self.assertTrue(control.isVisible(), name)
            self.assertTrue(inside.contains(area), (name, area, inside))
            hit = self.win.childAt(area.center())
            self.assertTrue(hit is control or control.isAncestorOf(hit), (name, hit))
            self.assertNotEqual(control.focusPolicy(), Qt.FocusPolicy.NoFocus, name)
            for other, taken in seen:
                self.assertFalse(area.intersects(taken), (name, other))
            seen.append((name, area))

    def test_approved_mark_is_the_only_brand_artwork(self):
        self.assertIn('<rect x="3" y="3" width="90" height="90" rx="25" fill="#000000"/>', MARK)
        self.assertEqual(MARK.count('fill="#ffffff"'), 3)
        for size in (16, 24, 32, 48, 64, 128, 256):
            image = brand_icon().pixmap(QSize(size, size), 1.0).toImage()
            self.assertEqual(image.size(), QSize(size, size))
            self.assertEqual(image.pixelColor(0, 0).alpha(), 0, size)
            edge = image.pixelColor(max(1, round(size * .07)), size // 2)
            self.assertGreater(edge.alpha(), 200, size)
            self.assertLess(edge.lightness(), 40, size)
            pixels = [image.pixelColor(x, y) for x in range(0, size, max(1, size // 32))
                      for y in range(0, size, max(1, size // 32))]
            self.assertTrue(any(p.alpha() == 255 and p.lightness() > 225 for p in pixels), size)
            self.assertTrue(all(p.saturation() < 4 for p in pixels if p.alpha() > 200), size)

    def test_services_use_plain_names_across_chat_settings_usage_and_activity(self):
        w = self.launch(*PROVIDERS)
        settings = Settings(w)
        self.addCleanup(settings.deleteLater)
        picker = w.composer.provider
        self.assertTrue(all(picker.itemIcon(i).isNull() for i in range(picker.count())))
        self.assertFalse(w.emblem.pixmap().isNull())
        self.assertFalse(w.composer.add.icon().isNull())
        self.assertFalse(w.usage_button.icon().isNull())

        def check_names(widget, expected):
            labels = widget.findChildren(QLabel)
            self.assertTrue(any(expected in el.text() for el in labels), expected)
            self.assertFalse(any(el.property("artname") in PROVIDERS for el in labels))

        for key in PROVIDERS:
            with self.subTest(provider=key):
                name = LABELS[key]
                check_names(settings.services[key][0], name)
                check_names(settings.models[key][0], name)
                check_names(w.usage.cards[key], name)
                index = picker.findData(key)
                self.assertGreaterEqual(index, 0)
                self.assertEqual(picker.itemText(index), name)
                answer = {"provider": key, "role": "검토", "text": "확인했습니다."}
                chat = w.append_message(answer).itemAt(1).widget()
                check_names(chat, name)
                details = Details(w, answer, str(self.project))
                check_names(details, name)
                details.deleteLater()
                req = ToolRequest(key, "read", ".", "{}", "", ("read",))
                prompt = ToolPrompt(w, req)
                check_names(prompt, name)
                prompt.deleteLater()
                w.activity.step(Stage("검토", "review", key, None, None))
                check_names(w.activity, name + " · 검토")
                w.activity.finish_step("완료")
        self.assertFalse(self.turns())

    def test_text_only_picker_keeps_client_visible_for_long_qualified_models(self):
        w = self.launch("agy")
        picker = w.composer.provider
        title = "Antigravity · Claude " + "long model " * 5 + "5.6"
        picker.addItem(title, "agy")
        i = picker.count() - 1
        picker.setItemData(i, "long-model", picker.MODEL)
        picker.setCurrentIndex(i)
        option = QStyleOptionComboBox()
        picker.initStyleOption(option)
        self.assertTrue(option.currentText.startswith("Antig"), option.currentText)
        self.assertTrue(option.currentText.endswith("5.6"), option.currentText)
        self.assertLessEqual(picker.fontMetrics().horizontalAdvance(option.currentText), picker.width() - 40)
        self.assertEqual(picker.itemText(i), title)
        self.assertTrue(option.currentIcon.isNull())
        self.assertEqual(picker.toolTip(), title)
        self.assertEqual(picker.choice(), ("agy", "long-model"))

    def test_text_and_focus_contrast_in_both_themes(self):
        for dark in (False, True):
            palette = theme.Colors()
            palette.set(dark)
            for ground in ("page", "nav", "panel", "alt", "bubble"):
                for ink in ("text", "sub", "muted"):
                    with self.subTest(dark=dark, ink=ink, ground=ground):
                        self.assertGreaterEqual(contrast(getattr(palette, ink), getattr(palette, ground)), 4.5)
            for ink, ground, least in (("on_primary", "primary", 7), ("on_primary", "hover", 7), ("good", "page", 4.5),
                                       ("bad", "page", 4.5), ("bad", "bad_bg", 4.5), ("warn", "warn_bg", 4.5),
                                       ("warn", "nav", 4.5), ("text", "pick", 7), ("text", "select", 4.5),
                                       ("focus", "page", 3), ("focus", "panel", 3)):
                with self.subTest(dark=dark, ink=ink, ground=ground):
                    self.assertGreaterEqual(contrast(getattr(palette, ink), getattr(palette, ground)), least)

    def test_start_controls_are_reachable_at_every_size(self):
        w = self.launch("codex", "claude")
        c = w.composer
        for width, height in ((935, 630), (1201, 777), (1920, 1040), (2560, 1400)):
            for panel in (False, True):
                with self.subTest(width=width, panel=panel):
                    w.resize(width, height)
                    w.panel(panel)
                    self.settle()
                    self.assertReachable(c.add, c.provider, c.effort, c.access, c.options, c.send, w.usage_button, w.project,
                                         w.roles_button, w.status_button)
                    if not w.nav.isHidden():
                        self.assertReachable(w.fresh, w.search, w.create_group, w.models_button, w.settings_button)
                    self.assertTrue(w.title.isVisible() and w.emblem.isVisible())
                    self.assertFalse(w.hint.isVisible())
                    self.assertFalse(w.usage.isVisible())
                    self.assertLess(self.region(w.usage_button).right(), self.region(w.roles_button).left())
                    self.assertLessEqual(c.width(), 730)
                    middle = self.region(c).center().x()
                    self.assertLessEqual(abs(middle - self.region(w.footer).center().x()), 1)
                    self.assertLess(self.region(w.title).bottom(), self.region(c).top())
                    self.assertGreater(self.region(w.footer).top(), self.region(c).bottom())
                    self.assertLess(self.region(c.surface).bottom(), self.region(c.controls).top())
                    self.assertLess(self.region(c.options).right(), self.region(c.provider).left())
                    self.assertLess(self.region(c.provider).right(), self.region(c.effort).left())
                    self.assertLess(self.region(c.effort).right(), self.region(c.access).left())
                    self.assertLessEqual(self.region(c.options).left() - self.region(c).left(), 12)
                    self.assertLessEqual(self.region(c).right() - self.region(c.access).right(), 12)

    def test_compact_composer_expands_and_collapses_in_both_chat_states(self):
        w = self.launch()
        c, editor = w.composer, w.composer.editor
        for chat in (False, True):
            w.show_chat(chat)
            w.panel(chat)
            w.resize(935, 630)
            editor.setPlainText("한글 입력 🙂")
            editor.moveCursor(QTextCursor.MoveOperation.End)
            self.settle()
            compact_height = c.surface.height()
            self.assertLessEqual(compact_height, 56)
            self.assertFalse(c.expanded)
            self.assertTrue(editor.focusPolicy() & Qt.FocusPolicy.TabFocus)
            self.assertLess(self.region(c.add).right(), self.region(editor).left())
            self.assertLess(self.region(editor).right(), self.region(c.send).left())
            self.assertLessEqual(abs(self.region(editor).center().y() - self.region(c.send).center().y()), 1)
            self.assertEqual(editor.verticalScrollBar().maximum(), 0)
            QTest.keyClick(editor, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
            editor.insertPlainText("둘째 줄")
            self.settle()
            self.assertTrue(c.expanded)
            self.assertEqual(editor.toPlainText(), "한글 입력 🙂\n둘째 줄")
            self.assertLess(self.region(editor).bottom(), self.region(c.add).top())
            self.assertEqual(self.region(c.add).center().y(), self.region(c.send).center().y())
            self.assertEqual(editor.verticalScrollBar().maximum(), 0)
            self.assertGreater(self.region(c.options).top(), self.region(c.surface).bottom())
            self.assertReachable(editor, c.add, c.send, c.options, c.effort, c.provider)
            editor.selectAll()
            QTest.keyClick(editor, Qt.Key.Key_Backspace)
            self.settle()
            self.assertFalse(c.expanded)
            self.assertEqual(c.surface.height(), compact_height)
            self.assertFalse(self.turns())

    def test_wrap_threshold_stays_stable_when_buttons_move_to_their_own_row(self):
        w = self.launch()
        w.resize(935, 630)
        w.panel(True)
        c, editor = w.composer, w.composer.editor
        self.settle()
        advance = editor.fontMetrics().horizontalAdvance("d"*100) / 100
        text = "d" * int((editor.viewport().width() + 20) / advance)
        editor.setPlainText(text)
        self.settle()
        self.assertTrue(c.expanded)
        self.assertEqual(editor.document().firstBlock().layout().lineCount(), 1)
        self.assertFalse(c.reflow.isActive())
        editor.insertPlainText(text)
        self.settle()
        self.assertGreater(editor.document().firstBlock().layout().lineCount(), 1)
        self.assertEqual(editor.verticalScrollBar().maximum(), 0)
        self.assertLess(self.region(editor).bottom(), self.region(c.send).top())
        editor.undo()
        self.settle()
        self.assertEqual(editor.toPlainText(), text)
        w.panel(False)
        w.resize(1340, 790)
        self.settle()
        self.assertFalse(c.expanded)
        self.assertFalse(c.reflow.isActive())

    def test_korean_composition_survives_wrapping_and_submit_is_not_triggered(self):
        w = self.launch()
        c, editor = w.composer, w.composer.editor
        editor.setPlainText("한글 " * 44)
        editor.moveCursor(QTextCursor.MoveOperation.End)
        QApplication.sendEvent(editor, QInputMethodEvent("추", []))
        self.settle()
        self.assertTrue(c.expanded and editor.composing)
        self.assertTrue(editor.document().lastBlock().layout().preeditAreaText())
        commit = QInputMethodEvent()
        commit.setCommitString("추가")
        QApplication.sendEvent(editor, commit)
        self.settle()
        self.assertFalse(editor.composing)
        self.assertEqual(editor.toPlainText(), "한글 " * 44 + "추가")
        self.assertFalse(self.turns())
        self.assertFalse(w.active_id)

    def test_running_and_recovery_controls_fit_with_large_text(self):
        w = self.launch("codex")
        w.save(lambda d: edit_preferences(d, font_size=21))
        w.resize(935, 630)
        w.append_message({"text": "요청"}, True)
        w.append_message({"role": "구현", "provider": "codex", "text": ANSWER})
        w.state, w.accept = "running", True
        for panel in (False, True):
            w.panel(panel)
            w.refresh_controls()
            self.settle()
            self.assertReachable(w.composer.add, w.composer.stop, w.composer.send)
            self.assertFalse(w.composer.provider.isEnabled())
        w.state = "idle"
        with mock.patch.object(w.session, "pending", (mock.Mock(), 0, None)):
            w.refresh_controls()
            w.phase.setText("결과 확인 필요")
            w.tell("완료 여부가 불확실합니다. 변경된 파일을 확인하고 이어서 실행하세요.")
            self.settle()
            self.assertReachable(w.resume)
            self.assertEqual(w.phase_icon.property("artcolor"), "warn")
            self.assertFalse(w.composer.send.isEnabled())
            self.assertEqual(w.notice.objectName(), "alert")
            self.assertLess(self.region(w.notice).bottom(), self.region(w.composer).top())
        w.refresh_controls()
        self.assertTrue(w.composer.send.isEnabled())

    def test_usage_replaces_switches_and_service_settings_stay_reachable(self):
        from nexus_desktop.visuals import Switch
        w = self.launch()
        w.resize(935, 630)
        self.settle()
        self.assertFalse(w.start.findChildren(Switch))
        self.assertFalse(w.footer.findChildren(Switch))
        self.assertFalse(any(card.isVisible() for card in w.usage.cards.values()))
        with mock.patch.object(w, "open_settings") as opened:
            QTest.keyClick(w.usage_button, Qt.Key.Key_Space)
            self.assertTrue(w.usage.isVisible())
            QTest.keyClick(w.usage.manage, Qt.Key.Key_Space)
            QTest.mouseClick(w.usage_button, Qt.MouseButton.LeftButton)
            QTest.mouseClick(w.usage.manage, Qt.MouseButton.LeftButton)
            self.assertEqual(opened.call_args_list, [mock.call(0)] * 2)
        settings = Settings(w)
        QTest.keyClick(settings.services["claude"][1], Qt.Key.Key_Space)
        self.idle()
        self.assertEqual([p for p in PROVIDERS if w.enabled(p)], ["claude"])
        w.usage_button.click()
        self.assertTrue(w.usage.cards["claude"].isVisible())
        self.assertFalse(w.usage.findChildren(Switch))
        w.usage.close()
        settings.deleteLater()

    def test_row_menu_appears_for_hover_selection_and_keyboard(self):
        ids = [seed(self.config, self.project, title).sid for title in ("짧은 제목", "아주 긴 대화 제목 " * 6)]
        Library(self.config, self.project).save_group("긴 그룹 이름을 가진 묶음입니다", ids[:1])
        w = self.launch()
        w.entries[0]["state"] = "uncertain"
        w.draw_list()
        self.settle()
        rows = {sid: w.recents.itemWidget(w.recents.show_rows[sid]) for sid in ids}
        more = rows[ids[1]].findChild(QPushButton)
        self.assertTrue(more.icon().isNull())
        self.assertTrue(more.isVisible() and more.isEnabled())
        QTest.mouseMove(w.fresh)
        for kind, focused in ((QEvent.Type.FocusIn, True), (QEvent.Type.FocusOut, False)):
            with mock.patch.object(more, "hasFocus", return_value=focused):
                QApplication.sendEvent(more, QFocusEvent(kind, Qt.FocusReason.TabFocusReason))
            self.assertEqual(more.icon().isNull(), not focused)
        for kind, hovered in ((QEvent.Type.Enter, True), (QEvent.Type.Leave, False)):
            point = QPointF(5, 5)
            QApplication.sendEvent(rows[ids[1]], QEnterEvent(point, point, point) if hovered else QEvent(kind))
            self.assertEqual(more.icon().isNull(), not hovered)
        w.recents.setCurrentItem(w.recents.show_rows[ids[1]])
        self.assertFalse(more.icon().isNull())
        w.recents.setCurrentItem(w.recents.show_rows[ids[0]])
        self.assertTrue(more.icon().isNull())
        self.assertIn("결과 확인 필요", [x.text() for x in rows[ids[1]].findChildren(QLabel)])
        title = next(x for x in rows[ids[1]].findChildren(QLabel) if x.objectName() == "navText")
        self.assertTrue(title.text().endswith("…"))
        self.assertEqual(title.accessibleName(), w.entries[0]["title"])
        for row in rows.values():
            self.assertTrue(row.rect().contains(row.more.geometry()))

    def test_requests_hug_their_text_and_copy_the_original(self):
        w = self.launch()
        w.resize(1201, 777)
        long = "여러 줄로 이어지는 긴 요청입니다. " * 20
        for text in ("네, 좋아요", long):
            w.append_message({"text": text}, True)
        w.append_message({"role": "답변", "provider": "claude", "text": ANSWER})
        self.settle()
        short, wide = w.thread_view.findChildren(Request)
        self.assertLess(short.bubble.width(), 130)
        self.assertEqual(short.view.document().blockCount(), 1)
        self.assertLessEqual(wide.bubble.width(), int(wide.width() * .8))
        for each in (short, wide):
            self.assertEqual(each.bubble.geometry().right(), each.rect().right())
            self.assertEqual(each.view.verticalScrollBar().maximum(), 0)
        before = short.bubble.width()
        w.save(lambda d: edit_preferences(d, font_size=21))
        self.settle()
        self.assertGreater(short.bubble.width(), before)
        copies = [b for b in w.thread_view.findChildren(QPushButton) if b.toolTip() == "본문 복사"]
        copied = []
        with mock.patch("nexus_desktop.widgets.QApplication.clipboard") as board:
            board.return_value.setText.side_effect = copied.append
            for each in copies:
                each.click()
        self.assertEqual(sorted(copied), sorted(["네, 좋아요", long, ANSWER]))

    def test_typesetting_preserves_words_code_and_tables(self):
        flags = QTextDocument.MarkdownFeature.MarkdownDialectGitHub
        plain, styled = QTextDocument(), QTextDocument()
        for doc in (plain, styled):
            doc.setMarkdown(ANSWER, flags)
        typeset(styled, 150)
        self.assertEqual(styled.toPlainText().split(), plain.toPlainText().split())
        self.assertIn("def one():\n    return 1", styled.toPlainText())
        block, table = styled.begin(), None
        while block.isValid() and not table:
            table = QTextCursor(block).currentTable()
            block = block.next()
        for column, text in enumerate(("항목", "결과")):
            cell = table.cellAt(0, column)
            self.assertEqual(cell.firstCursorPosition().block().text(), text)
            self.assertEqual(cell.firstCursorPosition().block(), cell.lastCursorPosition().block())
        empty = QTextDocument()
        typeset(empty, 150)
        self.assertEqual(empty.toPlainText(), "")

    def test_theme_switch_repaints_without_stale_color(self):
        seed(self.config, self.project, "대화")
        w = self.launch()
        w.append_message({"role": "답변", "provider": "claude", "text": ANSWER})
        def shade(widget):
            image = widget.grab().toImage()
            return image.pixelColor(3, image.height() // 2).lightness()
        dialog = Settings(w, 5)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        dialog.show()
        for name, dark in (("dark", True), ("light", False), ("dark", True)):
            self.assertTrue(dialog.setting("theme", name))
            self.settle()
            self.assertEqual(C.dark, dark)
            for surface in (w.nav, w.composer.parentWidget(), dialog):
                self.assertEqual(shade(surface) < 90, dark, (name, surface))
            self.assertEqual(w.phase_icon.property("artcolor"), "muted")
            self.assertEqual(tone("muted"), C.muted)
            view = w.thread_view.findChild(TextView)
            self.assertIn(C.text, view.styleSheet())
            row = w.recents.itemWidget(w.recents.item(0))
            self.assertTrue(row.more.icon().isNull())
        dialog.close()

    def test_theme_save_keeps_another_window_setting(self):
        w = self.launch()
        ConfigStore(self.config).update(lambda d: edit_preferences(d, send_key="ctrl"))
        dialog = Settings(w, 5)
        self.assertTrue(dialog.setting("theme", "dark"))
        self.assertTrue(dialog.setting("theme", "dark"))
        stored = preferences(ConfigStore(self.config).load())
        self.assertEqual((stored["theme"], stored["send_key"]), ("dark", "ctrl"))
        self.assertEqual(w.composer.editor.key, "ctrl")
        dialog.close()

    def test_full_access_warning_stays_prominent(self):
        w = self.launch()
        w.resize(935, 630)
        for name in ("light", "dark"):
            w.save(lambda d: edit_preferences(d, theme=name))
            with mock.patch.object(exports, "mode_for", return_value="full"):
                w.refresh_access()
            self.settle()
            access = w.composer.access
            self.assertTrue(access.property("fullAccess"))
            self.assertReachable(access, w.composer.provider, w.composer.effort, w.usage_button)
            self.assertGreaterEqual(access.width(), access.sizeHint().width())
            self.assertIn("전체 허용", access.display_text())
            image = access.grab().toImage()
            x = image.width() // 2
            self.assertEqual(image.pixelColor(x, 0).name(), QColor(C.bad).name())
            self.assertEqual(image.pixelColor(x, round(3 * image.devicePixelRatio())).name(), QColor(C.bad_bg).name())
            self.assertGreater(contrast(C.bad, C.bad_bg), 4.5)
        w.refresh_access()
        self.assertFalse(w.composer.access.property("fullAccess"))
        self.assertTrue(w.composer.access.isVisible())

    def test_settings_pages_fit_and_reopen(self):
        w = self.launch("codex")
        for _ in range(2):
            dialog = Settings(w)
            dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
            dialog.resize(dialog.minimumSize())
            dialog.show()
            for page in range(len(dialog.tabs)):
                dialog.go(page)
                self.settle()
                area = dialog.stack.currentWidget()
                body = area.widget()
                self.assertLessEqual(body.width(), area.viewport().width())
                last = max((c.geometry().bottom() for c in body.children() if hasattr(c, "geometry") and c.isWidgetType()
                            and c.isVisible()), default=0)
                self.assertLessEqual(last, body.height())
                for text in body.findChildren(QLabel):
                    if text.isVisible() and text.wordWrap():
                        self.assertGreaterEqual(text.height(), text.heightForWidth(text.width()), text.text())
            dialog.accept()
            self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
            dialog.deleteLater()

    def test_long_settings_paths_wrap_without_changing_the_copy(self):
        w = self.launch("codex")
        path = str(self.project / ("project-" + "x" * 156))
        grant = path + "-export"
        with (mock.patch.object(w.session, "cwd", path),
              mock.patch.object(exports, "grants", return_value=[grant]),
              mock.patch.object(exports, "trusted", return_value=False)):
            dialog = Settings(w, 4)
            dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
            dialog.resize(dialog.minimumSize())
            dialog.show()
            dialog.default_path.setPlainText(path)
            for page, expected in ((4, [path]), (7, [path, path, grant])):
                dialog.go(page)
                self.settle()
                area = dialog.stack.currentWidget()
                self.assertLessEqual(area.widget().width(), area.viewport().width())
                paths = area.widget().findChildren(PathText)
                self.assertCountEqual([view.toPlainText() for view in paths], expected)
                for view in paths:
                    self.assertTrue(view.isVisible() and view.isReadOnly())
                    self.assertGreater(view.document().firstBlock().layout().lineCount(), 1)
                    self.assertEqual(view.horizontalScrollBar().maximum(), 0)
                    self.assertEqual(view.verticalScrollBar().maximum(), 0)
                    view.selectAll()
                    self.assertEqual(view.textCursor().selectedText(), view.toPlainText())
            dialog.accept()
            dialog.deleteLater()

    def test_request_options_fit_and_keep_actions_outside_scroll(self):
        w = self.launch("codex")
        w.resize(935, 630)
        self.assertNotIn("confirm_read", preferences(w.cfg))
        self.assertFalse(w.hint.isVisible())
        for provider in (None, "codex"):
            w.composer.provider.pick(provider)
            dialog = RequestOptions(w)
            dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
            dialog.show()
            self.settle()
            self.assertLess(dialog.height(), w.height())
            area = dialog.findChild(QScrollArea)
            self.assertEqual(area.horizontalScrollBar().maximum(), 0)
            dialog.resize(dialog.width(), 350)
            self.settle()
            if provider is None:
                self.assertGreater(area.verticalScrollBar().maximum(), 0)
                area.ensureWidgetVisible(dialog.roles["question"])
                dialog.roles["question"].pick("codex")
                self.assertEqual(dialog.values()["assign"], {"question": "codex"})
            apply = next(b for b in dialog.findChildren(QPushButton) if b.text() == "적용")
            self.assertTrue(dialog.rect().contains(apply.geometry()))
            self.assertGreater(apply.y(), area.geometry().bottom())
            QTest.mouseClick(apply, Qt.MouseButton.LeftButton)
            self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
            dialog.deleteLater()

    def test_compact_choice_opens_wide_enough(self):
        combo = Combo([(None, "짧음"), ("long", "아주 길게 표시해야 하는 모델 이름")], None, True)
        combo.setFixedWidth(90)
        combo.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        combo.view().window().setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        combo.show()
        combo.showPopup()
        self.assertGreater(combo.view().width(), combo.fontMetrics().horizontalAdvance(combo.itemText(1)))
        last = combo.view().visualRect(combo.model().index(1, 0))
        self.assertTrue(combo.view().viewport().rect().contains(last), (last, combo.view().viewport().rect()))
        combo.hidePopup()
        combo.deleteLater()
