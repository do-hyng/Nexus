"""Interface contract: brand mark, contrast, reachable controls and theme changes. Offline and off screen."""
from __future__ import annotations

from unittest import mock

from PySide6.QtCore import QEvent, QEventLoop, QPoint, QPointF, QRect, QSize, Qt
from PySide6.QtGui import (QColor, QDesktopServices, QEnterEvent, QFocusEvent, QImage, QInputMethodEvent, QPalette, QTextCursor,
                           QTextDocument)
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QStyleOptionComboBox, QWidget

from nexus_desktop import __version__, modes, theme
from nexus_desktop.details import Details
from nexus_desktop.engine import edit_preferences, preferences
from nexus_desktop.library import Library
from nexus_desktop.permission_ui import ToolPrompt
from nexus_desktop.settings import ACCESS, AGENTS, GUIDE, PathText, Settings
from nexus_desktop.tests import test_desktop as td
from nexus_desktop.tests.test_library import seed
from nexus_desktop.visuals import C, Elided, MARK, Combo, Switch, apply_style, box, brand_icon, button, tone
from nexus_desktop.widgets import PromptMark, Request, TextView, typeset
from nexus_desktop.workspace import COLUMN, PAD
from nexus_terminal.approvals import ToolRequest
from nexus_terminal.config import ConfigStore, PROVIDERS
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
        # Drain layout requests posted by earlier resizes, including those posted while processing them.
        QApplication.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 3000)

    def test_nothing_explains_itself_in_a_floating_box(self):
        w = self.launch(*PROVIDERS)
        seed(self.config, self.project, "대화 제목")
        w.reload_list()
        self.idle()
        w.append_message({"role": "답변", "provider": "claude", "text": ANSWER})
        w.open_settings(ACCESS)
        w.duties.prepare()
        w.tell("오류 안내")
        self.settle()
        for widget in w.findChildren(QWidget):
            self.assertEqual(widget.toolTip(), "", widget)
        for number in range(w.recents.count()):
            self.assertEqual(w.recents.item(number).toolTip(), "")

    def test_the_start_page_says_what_nexus_is_and_nothing_repeats_it(self):
        w = self.launch(*PROVIDERS)
        w.resize(1280, 800)
        self.settle()
        for language, words in (("en", ("Version " + __version__, "Made by do-hyng", "User guide")),
                                ("ko", ("버전: " + __version__, "제작: do-hyng", "사용 가이드"))):
            w.save(lambda c, language=language: edit_preferences(c, language=language))
            self.settle()
            self.assertTrue(w.chat.about.isVisible())
            for word in words:
                self.assertIn(word, w.chat.about.text())
            self.assertEqual(w.hint.text(), "")
            dialog = Settings(w)
            for place in (w.nav, dialog):
                self.assertFalse([q.text() for q in place.findChildren(QLabel) if __version__ in q.text()])
            dialog.deleteLater()
        self.assertReachable(w.chat.about)
        with mock.patch("nexus_desktop.workspace.QDesktopServices.openUrl") as opened:
            w.chat.about.linkActivated.emit("https://github.com/do-hyng/Nexus/releases")
        self.assertEqual(opened.call_args.args[0].toString(), "https://github.com/do-hyng/Nexus/releases")
        w.resize(935, 430)
        self.settle()
        self.assertFalse(w.chat.about.isVisible() and self.region(w.chat.about).intersects(self.region(w.composer)))
        w.resize(1280, 800)
        self.send("Hello")
        self.idle()
        self.assertFalse(w.chat.about.isVisible())
        self.assertEqual(w.hint.text(), "")

    def test_a_clicked_link_keeps_no_box(self):
        w = self.launch(*PROVIDERS)
        w.resize(1280, 800)
        self.settle()
        text = TextView("[Open the site](http://localhost:8000/) and more", 15)
        text.resize(400, 60)
        text.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        text.show()
        self.addCleanup(text.deleteLater)
        about = w.chat.about
        about.window().activateWindow()
        for view, target in ((text, text.viewport()), (about, about)):
            with mock.patch.object(QDesktopServices, "openUrl") as opened:
                view.setFocus()
                self.settle()
                before = view.grab().toImage()
                spots = [QPoint(x, y) for y in range(4, view.height() - 3, 5) for x in range(4, view.width(), 9)]
                for spot in spots:
                    QTest.mouseClick(target, Qt.MouseButton.LeftButton, pos=spot)
                    if opened.called:
                        break
                self.assertTrue(opened.called)
                view.leaveEvent(QEvent(QEvent.Type.Leave))
                self.settle()
                self.assertEqual(view.grab().toImage(), before)
                QTest.keyClick(view, Qt.Key.Key_Tab)  # the keyboard still shows where it is
                self.settle()
                self.assertNotEqual(view.grab().toImage(), before)
        QTest.mousePress(text.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(3, 10))
        QTest.mouseMove(text.viewport(), QPoint(150, 10))
        QTest.mouseRelease(text.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(150, 10))
        self.assertTrue(text.textCursor().hasSelection())  # selected text stays selected

    def middle(self, b):
        """How far the drawn symbol is from the middle of its button, in screen pixels."""
        shot = b.grab().toImage()
        w, h = shot.width(), shot.height()
        ground = shot.pixelColor(w // 2, int(h * .85))

        def differs(color):  # a button without a surface of its own is transparent there
            return max(abs(color.lightness() - ground.lightness()), abs(color.alpha() - ground.alpha())) > 60

        marks = [(x, y) for y in range(int(h * .15), int(h * .85)) for x in range(int(w * .15), int(w * .85))
                 if differs(shot.pixelColor(x, y))]
        self.assertTrue(marks)
        across, down = zip(*marks)
        return (min(across) + max(across) + 1 - w) / 2, (min(down) + max(down) + 1 - h) / 2

    def test_single_symbols_sit_in_the_middle_of_their_button(self):
        w = self.launch(*PROVIDERS)
        w.append_message({"role": "답변", "provider": "claude", "text": ANSWER})
        self.settle()
        copied = next(b for b in w.thread_view.findChildren(QPushButton) if b.property("symbol") == "copy")
        across, down = self.middle(copied)
        self.assertLessEqual(max(abs(across), abs(down)), .5)
        before = copied.grab().toImage()
        with mock.patch.object(QApplication, "clipboard"):
            copied.click()
        self.assertEqual(copied.property("symbol"), "check")
        self.assertNotEqual(copied.grab().toImage(), before)

    def hover(self, widget, inside=True):
        point = QPointF(5, 5)
        QApplication.sendEvent(widget, QEnterEvent(point, point, point) if inside else QEvent(QEvent.Type.Leave))

    def test_a_long_title_fades_out_and_slides_by_under_the_pointer(self):
        text = "아주 긴 대화 제목이 끝까지 보여야 합니다 " * 4
        apply_style(td.QT, "light")
        row = QWidget()
        self.addCleanup(row.deleteLater)
        row.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        line = Elided(text, "navText", row)
        box(row).addWidget(line)
        row.setFixedSize(180, 34)
        row.show()
        self.settle()
        self.assertEqual((line.text().strip(), line.accessibleName()), (text.strip(), text))
        self.assertGreater(line.hidden_width(), 100)

        def ink(at):
            image = line.grab().toImage()
            scale = image.devicePixelRatio()
            return max(image.pixelColor(x, y).alpha() for x in range(int(at * scale), int((at + 5) * scale)) for y in range(image.height()))

        self.assertLess(ink(line.width() - 5), max(map(ink, range(30, 90, 5))) / 2)  # fades instead of ending in dots
        with mock.patch.object(Elided, "WAIT", 1), mock.patch.object(Elided, "SPEED", 4000):
            self.hover(row)
            self.wait_for(lambda: line.offset == line.hidden_width())
        self.assertLess(ink(0), max(map(ink, range(30, 90, 5))) / 2)  # now the beginning is the hidden side
        self.assertGreater(max(map(ink, range(line.width() - 40, line.width() - 5, 5))), 200)
        line.set_full(text)  # an update with the same text does not start over
        self.assertGreater(line.offset, 0)
        self.hover(row, False)
        self.assertEqual(line.offset, 0)
        line.set_full("짧음")
        self.assertEqual(line.hidden_width(), 0)
        self.hover(row)
        line.start()
        self.assertEqual(line.offset, 0)

    def wait_for(self, condition):
        for _ in range(200):
            if condition():
                return
            QTest.qWait(10)
        self.fail("nothing moved")

    def test_header_panels_open_under_the_pointer_and_close_behind_it(self):
        w = self.launch("codex", "claude")
        for anchor, panel, other in ((w.usage_button, w.usage, w.duties), (w.roles_button, w.duties, w.usage)):
            with self.subTest(panel=type(panel).__name__):
                if panel is w.usage:
                    QTest.mouseClick(anchor, Qt.MouseButton.LeftButton)
                    self.assertFalse(panel.isVisible())  # a click does nothing
                self.hover(anchor)
                self.assertFalse(panel.isVisible())  # passing by is not enough
                self.wait_for(panel.isVisible)
                self.assertFalse(other.isVisible())
                self.assertEqual(anchor.objectName(), "active")
                self.assertTrue(w.rect().contains(self.region(panel)))
                self.assertGreaterEqual(self.region(panel).top(), self.region(anchor).bottom() - 4)
                with mock.patch.object(type(panel), "underMouse", return_value=True):
                    self.hover(anchor, False)
                    QTest.qWait(panel.CLOSE + 80)
                    self.assertTrue(panel.isVisible())  # the pointer is inside the panel
                self.wait_for(panel.isHidden)
                self.assertEqual(anchor.objectName(), "flat")
                QApplication.sendEvent(anchor, QFocusEvent(QEvent.Type.FocusIn, Qt.FocusReason.TabFocusReason))
                self.assertTrue(panel.isVisible())
                QTest.keyClick(anchor, Qt.Key.Key_Escape)
                self.assertFalse(panel.isVisible())
        self.assertEqual(w.usage.reload.focusPolicy(), Qt.FocusPolicy.TabFocus)  # a click must not hold it open

    def test_the_role_panel_shows_who_does_what_in_this_chat(self):
        w = self.launch(*PROVIDERS)
        def choose(data):
            data["main"] = {"provider": "claude", "model": None, "effort": None}
            data["helpers"] = {"code": {"provider": "codex", "model": None, "effort": "high", "policy": "always"},
                               "docs": {"provider": "agy", "model": None, "effort": None, "policy": "auto"},
                               "research": {"provider": "agy", "model": None, "effort": None, "policy": "off"}}
        w.save(choose)

        def texts():
            return [x.text() for x in w.duties.findChildren(QLabel) if x.isVisibleTo(w.duties)]

        w.duties.prepare()
        shown = texts()
        for text in ("메인 AI", "Claude", "코드 작성", "Codex", "항상 맡기기", "문서 작성", "Antigravity", "필요할 때만",
                     "메인 AI가 직접 처리", "동시에 작업 · 켜짐"):
            self.assertIn(text, shown)
        self.assertEqual(shown.count("자동 · 메인 AI가 선택"), 1)  # the review, which was never set
        for mode, closed in (("full", 0), ("read", 2)):  # code and documents; research and reviews stay
            with mock.patch.object(w.session.access, "mode", return_value=mode):
                w.duties.prepare()
            self.assertIn("코드 작성", texts())
            self.assertEqual(texts().count("읽기 전용에서는 맡기지 않음"), closed)

    def region(self, widget):
        return QRect(widget.mapTo(self.win, QPoint()), widget.size())

    def assertReachable(self, *controls):
        """Each control is whole, on top at its center, and clear of the others."""
        inside, seen = self.win.rect(), []
        for control in controls:
            name = control.accessibleName()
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

    def test_services_use_plain_names_across_chat_settings_usage_and_helpers(self):
        w = self.launch(*PROVIDERS)
        settings = Settings(w)
        self.addCleanup(settings.deleteLater)
        picker = w.composer.provider
        self.assertTrue(all(picker.itemIcon(i).isNull() for i in range(picker.count())))
        self.assertFalse(w.emblem.pixmap().isNull())
        self.assertFalse(w.usage_button.icon().isNull())

        def check_names(widget, expected):
            labels = widget.findChildren(QLabel)
            self.assertTrue(any(expected in el.text() for el in labels), expected)
            self.assertFalse(any(el.property("artname") in PROVIDERS for el in labels))

        for key in PROVIDERS:
            with self.subTest(provider=key):
                name = LABELS[key]
                check_names(settings.services[key][0], name)
                check_names(w.usage.cards[key], name)
                index = picker.findData(key)
                self.assertGreaterEqual(index, 0)
                self.assertRegex(picker.itemText(index), rf"^{name}( Code)? · ")
                answer = {"provider": key, "role": "검토", "text": "확인했습니다."}
                chat = w.append_message(answer)
                check_names(chat, name)
                details = Details(w, answer, str(self.project))
                check_names(details, name)
                details.deleteLater()
                req = ToolRequest(key, "read", ".", "{}", "", ("read",))
                prompt = ToolPrompt(w, req)
                check_names(prompt, name)
                prompt.deleteLater()
                helper = w.chat.helper_work(key, key, "검토")
                check_names(helper, name)
                check_names(helper, "검토")
                w.chat.end_helper(key, None)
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
        self.assertEqual(picker.currentText(), title)
        self.assertEqual(picker.choice(), ("agy", "long-model"))

    def test_text_and_focus_contrast_in_both_themes(self):
        for dark in (False, True):
            palette = theme.Colors()
            palette.set(dark)
            for ground in ("page", "nav", "panel", "alt", "request"):
                for ink in ("text", "sub", "muted"):
                    with self.subTest(dark=dark, ink=ink, ground=ground):
                        self.assertGreaterEqual(contrast(getattr(palette, ink), getattr(palette, ground)), 4.5)
            for ink, ground, least in (("on_primary", "primary", 7), ("on_primary", "hover", 7), ("good", "page", 4.5),
                                       ("bad", "page", 4.5), ("bad", "bad_bg", 4.5), ("warn", "warn_bg", 4.5),
                                       ("warn", "nav", 4.5), ("text", "pick", 7), ("text", "select", 4.5),
                                       ("focus", "page", 3), ("focus", "panel", 3), ("nexus_text", "page", 4.5),
                                       ("nexus_text", "panel", 4.5), ("link", "page", 4.5), ("link", "request", 4.5)):
                with self.subTest(dark=dark, ink=ink, ground=ground):
                    self.assertGreaterEqual(contrast(getattr(palette, ink), getattr(palette, ground)), least)

    def test_service_colors_are_readable_and_follow_the_theme(self):
        for dark in (False, True):
            palette = theme.Colors()
            palette.set(dark)
            for name in PROVIDERS:
                for ground in ("page", "panel", "alt"):
                    with self.subTest(dark=dark, service=name, ground=ground):
                        self.assertGreaterEqual(contrast(getattr(palette, name + "_text"), getattr(palette, ground)), 4.5)
                self.assertGreaterEqual(contrast(getattr(palette, name), palette.page), 3)
        w = self.launch(*PROVIDERS)
        titles = {name: card.title for name, card in w.usage.cards.items()}
        for mode in ("light", "dark"):
            w.save(lambda cfg: edit_preferences(cfg, theme=mode))
            for name, title in titles.items():
                self.assertEqual(title.palette().color(QPalette.ColorRole.WindowText), QColor(theme.tone(name + "_text")))
        self.assertEqual(w.composer.provider.service(), "codex")
        w.composer.provider.select_choice(("claude", "claude-opus-9-9"))
        self.assertEqual(w.composer.provider.service(), "claude")

    def test_start_controls_are_reachable_at_every_size(self):
        w = self.launch("codex", "claude")
        c = w.composer
        for width, height in ((935, 630), (1201, 777), (1920, 1040), (2560, 1400)):
            for sidebar in (False, True):
                with self.subTest(width=width, sidebar=sidebar):
                    w.resize(width, height)
                    w.want_nav = sidebar
                    w.arrange()
                    self.settle()
                    self.assertReachable(c.editor, c.provider, c.effort, c.access, w.usage_button, w.project, w.roles_button)
                    if not w.nav.isHidden():
                        self.assertReachable(w.fresh, w.search, w.create_group, w.settings_button)
                    self.assertTrue(w.title.isVisible() and w.emblem.isVisible())
                    self.assertFalse(w.hint.isVisible())
                    self.assertFalse(w.usage.isVisible())
                    self.assertLess(self.region(w.usage_button).right(), self.region(w.roles_button).left())
                    self.assertAlmostEqual(c.width(), min(COLUMN, w.pages.width() - 2 * PAD), delta=1)
                    middle = self.region(c).center().x()
                    self.assertLessEqual(abs(middle - self.region(w.footer).center().x()), 1)
                    self.assertLess(self.region(w.title).bottom(), self.region(c).top())
                    self.assertGreater(self.region(w.footer).top(), self.region(c).bottom())
                    self.assertLess(self.region(c.surface).bottom(), self.region(c.controls).top())
                    self.assertLess(self.region(c.provider).right(), self.region(c.effort).left())
                    self.assertLess(self.region(c.effort).right(), self.region(c.access).left())
                    self.assertLessEqual(self.region(c).right() - self.region(c.access).right(), 12)

    def ink(self, widget):
        """The rows of a part that hold something darker or lighter than its ground."""
        image = widget.grab().toImage()
        scale = image.devicePixelRatio()
        ground = image.pixelColor(image.width() - 1, image.height() // 2)
        return [y / scale for y in range(image.height())
                if any(abs(image.pixelColor(x, y).lightness() - ground.lightness()) > 50
                       or abs(image.pixelColor(x, y).alpha() - ground.alpha()) > 90 for x in range(image.width()))]

    def test_the_input_is_one_prompt_line_that_grows_with_its_text(self):
        w = self.launch()
        c, editor = w.composer, w.composer.editor
        for chat in (False, True):
            with self.subTest(chat=chat):
                w.show_chat(chat)
                w.resize(935, 630)
                editor.clear()
                self.settle()
                empty = c.surface.height(), editor.height()
                editor.setPlainText("한글 입력 🙂")
                editor.moveCursor(QTextCursor.MoveOperation.End)
                self.settle()
                line = editor.fontMetrics().height()
                one, field = c.surface.height(), editor.height()
                self.assertLess(one, 2 * line + 8)
                self.assertFalse(c.surface.findChildren(QPushButton))
                self.assertTrue(editor.focusPolicy() & Qt.FocusPolicy.TabFocus)
                self.assertLessEqual(self.region(c.mark).right(), self.region(editor).left())
                mark = self.ink(c.mark)
                self.assertTrue(mark)
                self.assertLess(max(mark), line + 6)  # beside the first line
                edges = self.ink(c.surface)
                self.assertGreaterEqual(max(edges), one - 2)  # the line below the words
                self.assertGreater(min(edges), 2)  # nothing above them
                self.assertEqual(editor.verticalScrollBar().maximum(), 0)
                QTest.keyClick(editor, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
                editor.insertPlainText("둘째 줄")
                self.settle()
                self.assertEqual(editor.toPlainText(), "한글 입력 🙂\n둘째 줄")
                self.assertGreater(editor.height(), field + line - 4)
                self.assertEqual(self.ink(c.mark), mark)  # it stays at the first line
                self.assertEqual(editor.verticalScrollBar().maximum(), 0)
                self.assertGreater(self.region(c.provider).top(), self.region(c.surface).bottom())
                self.assertReachable(editor, c.effort, c.provider, c.access)
                editor.setPlainText("긴 줄 " * 80)  # wraps by itself
                self.settle()
                self.assertGreater(editor.document().firstBlock().layout().lineCount(), 2)
                self.assertEqual(editor.verticalScrollBar().maximum(), 0)
                editor.selectAll()
                QTest.keyClick(editor, Qt.Key.Key_Backspace)
                self.settle()
                self.assertEqual((c.surface.height(), editor.height()), empty)
        self.assertFalse(self.turns())

    def test_korean_composition_survives_wrapping_and_submit_is_not_triggered(self):
        w = self.launch()
        c, editor = w.composer, w.composer.editor
        editor.setPlainText("한글 " * 44)
        editor.moveCursor(QTextCursor.MoveOperation.End)
        QApplication.sendEvent(editor, QInputMethodEvent("추", []))
        self.settle()
        self.assertTrue(editor.composing)
        self.assertGreater(editor.height(), 2 * editor.fontMetrics().height())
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
        for sidebar in (False, True):
            w.want_nav = sidebar
            w.arrange()
            w.refresh_controls()
            self.settle()
            self.assertReachable(w.composer.editor, w.composer.provider)
            self.assertTrue(w.composer.provider.isEnabled() and w.composer.effort.isEnabled())
        w.state = "idle"
        with mock.patch.object(w.session, "pending", (mock.Mock(waiting=None), 0, None)):
            w.refresh_controls()
            w.chat.stopped_marker("완료 여부가 불확실합니다. 변경된 파일을 확인하세요.")
            self.settle()
            self.assertReachable(w.resume, w.composer.editor)
            self.assertTrue(w.chat.isAncestorOf(w.resume))
            self.assertLess(self.region(w.resume).bottom(), self.region(w.composer).top())
            self.assertTrue(w.composer.editor.isEnabled())
            self.assertFalse(w.progress.isVisible())
            self.assertFalse(w.notice.isVisible())
            self.assertLess(self.region(w.thread_area).bottom(), self.region(w.composer).top())
        w.refresh_controls()
        self.assertTrue(w.composer.editor.isEnabled())

    def test_usage_replaces_switches_and_service_settings_stay_reachable(self):
        from nexus_desktop.visuals import Switch
        w = self.launch()
        w.resize(935, 630)
        self.settle()
        self.assertFalse(w.start.findChildren(Switch))
        self.assertFalse(w.footer.findChildren(Switch))
        self.assertFalse(any(card.isVisible() for card in w.usage.cards.values()))
        with mock.patch.object(w, "open_settings") as opened:
            w.usage.reveal()
            QTest.keyClick(w.usage.manage, Qt.Key.Key_Space)
            self.assertFalse(w.usage.isVisible())
            w.usage.reveal()
            QTest.mouseClick(w.usage.manage, Qt.MouseButton.LeftButton)
            self.assertEqual(opened.call_args_list, [mock.call(0)] * 2)
        settings = Settings(w)
        QTest.keyClick(settings.services["claude"][1], Qt.Key.Key_Space)
        self.idle()
        self.assertEqual([p for p in PROVIDERS if w.enabled(p)], ["claude"])
        w.usage.reveal()
        self.assertTrue(w.usage.cards["claude"].isVisible())
        self.assertFalse(w.usage.findChildren(Switch))
        w.usage.close()
        settings.deleteLater()

    def test_row_menu_takes_the_place_of_the_dot_for_the_pointer_and_the_keyboard(self):
        ids = [seed(self.config, self.project, title).sid for title in ("짧은 제목", "아주 긴 대화 제목 " * 6)]
        Library(self.config, self.project).save_group("긴 그룹 이름을 가진 묶음입니다", ids[:1])
        w = self.launch()
        w.entries[0]["state"] = "uncertain"
        next(e for e in w.entries if e["id"] == ids[0]).update(state="done", unread=True)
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
            self.assertEqual(rows[ids[1]].slot.width(), rows[ids[1]].SLOT if hovered else 0)  # no dot, no gap
            self.hover(rows[ids[0]], hovered)
            self.assertEqual(rows[ids[0]].dot.isHidden(), hovered)
            self.assertEqual(rows[ids[0]].more.icon().isNull(), not hovered)
            self.assertEqual(rows[ids[0]].slot.width(), rows[ids[0]].SLOT)
        w.recents.setCurrentItem(w.recents.show_rows[ids[1]])
        self.assertTrue(more.icon().isNull())  # being open is no reason to show the menu
        w.recents.hold(ids[1], True)
        self.assertFalse(more.icon().isNull())
        w.recents.hold(ids[1], False)
        w.draw_list()  # nothing new: the rows stay, so a title that slides by goes on
        self.assertIs(w.recents.itemWidget(w.recents.show_rows[ids[1]]), rows[ids[1]])
        self.assertNotIn("결과 확인 필요", [x.text() for x in rows[ids[1]].findChildren(QLabel)])
        self.assertIn("결과 확인 필요", w.recents.show_rows[ids[1]].data(Qt.ItemDataRole.AccessibleTextRole))
        title = next(x for x in rows[ids[1]].findChildren(QLabel) if x.objectName() == "navText")
        self.assertEqual(title.text(), w.entries[0]["title"])
        self.assertEqual(title.accessibleName(), w.entries[0]["title"])
        for row in rows.values():
            self.assertTrue(row.rect().contains(row.slot.geometry()))

    def test_answer_actions_follow_the_last_line_without_clipping_or_a_hidden_scroll(self):
        w = self.launch("codex")
        for text in ("안녕하세요! 😊 무엇을 도와드릴까요?",
                     "The first paragraph.\n\nThe second paragraph. " + "A long line with **bold text**. " * 12,
                     "요약\n\n- 결과 1\n- 결과 2"):
            w.append_message({"text":text, "provider":"codex", "role":"답변"})
        for size, width in ((15, 1400), (21, 950), (13, 1150)):
            w.resize(width, 744)
            w.save(lambda data: edit_preferences(data, font_size=size))
            self.settle()
            # Resizing the text posts a second layout request for the actions under it.
            views = w.thread_view.findChildren(TextView)
            self.assertEqual(len(views), 3)

            def aligned(view):
                button = view.parentWidget().findChildren(QPushButton)[0]
                return 0 <= button.y() - view.geometry().bottom() < view.fontMetrics().height()

            self.wait(lambda: all(aligned(view) for view in views), timeout=3)
            for view in views:
                doc = view.document()
                last = doc.documentLayout().blockBoundingRect(doc.lastBlock()).bottom()
                self.assertLessEqual(last, view.viewport().height())
                self.assertLess(view.height() - last, max(6, view.fontMetrics().height() / 2))
                self.assertEqual(view.verticalScrollBar().maximum(), 0)
                copy = view.parentWidget().findChildren(QPushButton)[0]
                self.assertGreaterEqual(copy.y(), view.geometry().bottom())
                self.assertLess(copy.y() - (view.y() + last), view.fontMetrics().height())

    def test_requests_are_bands_across_the_chat_and_copy_the_original(self):
        w = self.launch()
        w.resize(1201, 777)
        long = "여러 줄로 이어지는 긴 요청입니다. " * 20
        for text in ("네, 좋아요", long):
            w.append_message({"text": text}, True)
        w.append_message({"role": "답변", "provider": "claude", "text": ANSWER})
        for name, size in (("light", 15), ("dark", 21)):
            with self.subTest(theme=name, size=size):
                w.save(lambda d: edit_preferences(d, theme=name, font_size=size))
                self.settle()
                short, wide = w.thread_view.findChildren(Request)
                self.assertEqual((short.view.document().blockCount(), short.band.width()), (1, wide.band.width()))
                self.assertGreater(wide.band.height(), 3 * short.band.height())
                for each in (short, wide):
                    self.assertEqual(each.band.width(), each.width())
                    self.assertEqual(each.view.verticalScrollBar().maximum(), 0)
                    mark, copied = each.findChild(PromptMark), each.findChild(QPushButton)
                    self.assertLessEqual(self.region(mark).right(), self.region(each.view).left())
                    self.assertLess(self.region(each.view).right(), self.region(copied).left())
                    self.assertTrue(self.region(each.band).contains(self.region(copied)))
                    self.assertLess(max(self.ink(mark)), 2 * each.view.fontMetrics().height())
                    image = each.band.grab().toImage()
                    self.assertEqual(image.pixelColor(image.width() // 2, 1), QColor(C.request))
        copies = [b for b in w.thread_view.findChildren(QPushButton) if b.accessibleName() == "본문 복사"]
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

    def test_code_in_a_sentence_has_a_color_of_its_own(self):
        """A box with almost the color of the page was all that set it apart."""
        self.addCleanup(C.set, C.dark)

        def light(color):
            part = [c / 12.92 if c <= .04045 else ((c + .055) / 1.055) ** 2.4 for c in QColor(color).getRgbF()[:3]]
            return .2126 * part[0] + .7152 * part[1] + .0722 * part[2]

        for dark in (True, False):
            C.set(dark)
            doc, looks = QTextDocument(), {}
            doc.setMarkdown("`a.py` and [`b.py`](b.py), **`c()`** with words\n\n| `d` | e |\n| --- | --- |\n| f | `g` |\n\n```\nh = 1\n```\n",
                            QTextDocument.MarkdownFeature.MarkdownDialectGitHub)
            typeset(doc, 150)
            block = doc.begin()
            while block.isValid():
                part = block.begin()
                while not part.atEnd():
                    style = part.fragment().charFormat()
                    looks[part.fragment().text().strip()] = style.foreground().color().name().upper() if style.foreground().style().value else None
                    part += 1
                block = block.next()
            for word in ("a.py", "c()", "d", "g"):
                self.assertEqual(looks[word], C.code, word)
            self.assertEqual(looks["b.py"], C.link)  # a file named as code is a link first
            for word in ("with words", "e", "f", "h = 1"):
                self.assertNotEqual(looks[word], C.code, word)
            ends = sorted((light(C.code), light(C.page)))
            self.assertGreater((ends[1] + .05) / (ends[0] + .05), 4.5)
            self.assertEqual(len({C.code, C.text, C.link, C.nexus_text, C.claude_text, C.codex_text, C.agy_text} - {C.agy_text}), 6)

    def test_theme_switch_repaints_without_stale_color(self):
        seed(self.config, self.project, "대화")
        w = self.launch()
        w.append_message({"role": "답변", "provider": "claude", "text": ANSWER})
        def shade(widget):
            image = widget.grab().toImage()
            return image.pixelColor(3, image.height() // 2).lightness()
        w.open_settings(3)
        dialog = w.settings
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
            self.assertIn(C.code.lower(), view.document().toHtml())
            row = w.recents.itemWidget(w.recents.item(0))
            self.assertTrue(row.more.icon().isNull())
        w.close_settings()

    def test_theme_save_keeps_another_window_setting(self):
        w = self.launch()
        ConfigStore(self.config).update(lambda d: edit_preferences(d, send_key="ctrl"))
        dialog = Settings(w, 3)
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
            with mock.patch.object(modes, "mode_for", return_value="full"):
                w.refresh_access()
            self.settle()
            access = w.composer.access
            self.assertTrue(access.property("fullAccess"))
            self.assertReachable(access, w.composer.provider, w.composer.effort, w.usage_button)
            self.assertGreaterEqual(access.width(), access.sizeHint().width())
            self.assertIn("전체 허용", access.display_text())
            image = access.grab().toImage()
            dpi = image.devicePixelRatio()
            self.assertGreater(access.warning_width(), 0)
            self.assertEqual(image.pixelColor(image.width() // 2, 0).alpha(), 0)
            self.assertEqual(image.pixelColor(image.width() // 2, round(3 * dpi)).alpha(), 0)
            start = round((access.INSET + access.warning_width()) * dpi)
            end = image.width() - round((access.INSET + access.ARROW + access.GAP / 2) * dpi)
            colored = {x for x in range(image.width()) for y in range(image.height())
                       if (p := image.pixelColor(x, y)).alpha() > 100 and p.saturation() > 40}
            self.assertTrue(any(x < start for x in colored), "missing warning icon")
            self.assertTrue(any(start <= x < end for x in colored), "missing warning text")
            self.assertTrue(all(x < end for x in colored), "chevron must stay neutral")
            self.assertGreater(contrast(C.bad, C.page), 4.5)
        w.refresh_access()
        self.assertFalse(w.composer.access.property("fullAccess"))
        self.assertEqual(w.composer.access.warning_width(), 0)
        self.assertTrue(w.composer.access.isVisible())

    def test_focus_cue_follows_keyboard_and_disappears_on_same_control_click(self):
        w = self.launch()
        controls = (button("Settings", "nav"), button("Deny", "deny"), button("", "icon", "plus"),
                    Switch(), w.composer.provider, w.composer.effort, w.composer.access, w.recents)
        for widget in controls:
            if not widget.parent():
                self.addCleanup(widget.deleteLater)
            with self.subTest(widget=widget.objectName()):
                for reason in (Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason):
                    QApplication.sendEvent(widget, QFocusEvent(QEvent.Type.FocusIn, reason))
                    self.assertTrue(widget.property("keyboardFocus"))
                    QApplication.sendEvent(widget, QFocusEvent(QEvent.Type.FocusIn, Qt.FocusReason.MouseFocusReason))
                    self.assertFalse(widget.property("keyboardFocus"))
                if isinstance(widget, (QPushButton, Switch)):
                    QApplication.sendEvent(widget, QFocusEvent(QEvent.Type.FocusIn, Qt.FocusReason.TabFocusReason))
                    QTest.mouseClick(widget, Qt.MouseButton.LeftButton)
                    self.assertFalse(widget.property("keyboardFocus"))
                self.assertTrue(widget.focusPolicy() & Qt.FocusPolicy.TabFocus)

    def test_settings_open_in_the_window_and_return_to_the_same_chat(self):
        w = self.launch("codex")
        chat = w.chat
        w.composer.editor.setPlainText("쓰던 글")
        returns = (lambda: w.settings.back.click(), lambda: QTest.keyClick(w.settings.tabs[1], Qt.Key.Key_Escape))
        for go_back in returns:
            QTest.mouseClick(w.settings_button, Qt.MouseButton.LeftButton)
            pane = w.settings
            self.assertTrue(pane.isVisible())
            self.assertIs(pane.window(), w)
            self.assertEqual(pane.size(), w.screens.size())
            self.assertFalse(w.nav.isVisible() or chat.isVisible())
            w.open_settings(ACCESS)
            self.assertIs(w.settings, pane)
            self.assertEqual(pane.stack.currentIndex(), ACCESS)
            go_back()
            self.assertIsNone(w.settings)
            self.assertTrue(w.nav.isVisible() and chat.isVisible())
            self.assertIs(w.chat, chat)
            self.assertEqual(w.composer.editor.toPlainText(), "쓰던 글")

    def test_every_settings_page_keeps_one_left_edge(self):
        w = self.launch("codex", "claude", "agy")
        for size in ((935, 630), (1280, 850)):
            w.resize(*size)
            w.open_settings()
            edges = set()
            for page in range(len(w.settings.tabs)):
                w.settings.go(page)
                self.settle()
                edges.add(w.settings.title.mapTo(w, QPoint()).x())
            self.assertEqual(len(edges), 1, edges)
            w.close_settings()

    def test_chat_shortcuts_leave_settings_and_messages_reach_them(self):
        w = self.launch("codex")
        w.open_settings()
        w.tell("연결하지 못했습니다.")
        self.assertEqual(w.settings.notice.text(), "연결하지 못했습니다.")
        w.from_chat(w.focus_search)()
        self.assertIsNone(w.settings)
        self.assertEqual(w.screens.count(), 1)

    def test_greeting_shows_at_startup_without_resizing_the_window(self):
        w = self.launch("codex")
        self.assertTrue(w.title.isVisible() and w.emblem.isVisible())
        w.open_settings()
        w.close_settings()
        w.new()
        self.idle()
        self.assertTrue(w.title.isVisible() and w.emblem.isVisible())
        for height in (630, 850):
            w.resize(935, height)
            self.settle()
            self.assertTrue(w.title.isVisible(), height)

    def test_menu_text_and_arrow_share_one_center_line(self):
        self.launch()
        for compact in (False, True):
            combo = Combo([(None, "권한 · 자동")], None, compact)
            combo.resize(120, combo.minimumHeight())
            combo.ensurePolished()
            shot = QImage(combo.size(), QImage.Format.Format_RGB32)
            shot.fill(QColor(C.page))
            combo.render(shot)
            inside = range(6, combo.height() - 6)
            ink = {(x, y) for x in range(6, 114) for y in inside if shot.pixelColor(x, y).lightness() < 190}
            split = max(x for x, _ in ink) - 11
            text, arrow = ([y for x, y in ink if (x < split) == before] for before in (True, False))
            self.assertAlmostEqual((min(text) + max(text)) / 2, (min(arrow) + max(arrow)) / 2, delta=.5, msg=compact)

    def test_guide_is_a_settings_page_in_the_chosen_language(self):
        w = self.launch("codex")
        for code, heading in (("ko", "처음 시작하기"), ("en", "Get started")):
            w.save(lambda c: edit_preferences(c, language=code))
            next(k for k in w.keys if k.key().toString() == "F1").activated.emit()
            self.settle()
            pane = w.settings
            self.assertEqual(pane.stack.currentIndex(), GUIDE)
            text = pane.guide.toPlainText()
            self.assertIn(heading, text)
            self.assertFalse(text.startswith("Nexus v"))
            self.assertEqual(text.count("**"), 0)
            column = pane.guide.parentWidget()
            self.wait(lambda: pane.guide.geometry().bottom() < column.height())
            self.assertGreater(pane.stack.currentWidget().verticalScrollBar().maximum(), 0)
            w.close_settings()

    def test_only_the_team_and_guide_open_while_a_task_runs(self):
        self.state(codex={"mode": "ask", "delay": .5})
        w = self.launch("codex")
        w.session.access.select("manual", w.session.cwd)
        self.send("시간 확인")
        self.wait(lambda: w.prompt is not None)
        w.open_settings()
        pane = w.settings
        self.assertEqual(pane.stack.currentIndex(), AGENTS)
        self.assertEqual([i for i, tab in enumerate(pane.tabs) if tab.isEnabled()], [AGENTS, GUIDE])
        self.assertTrue(pane.next_task.isVisible())
        self.assertTrue(pane.main_agent.isEnabled())
        self.assertTrue(pane.roles["code"][0].isEnabled())
        self.assertFalse(pane.edit.isEnabled() or pane.limit.isEnabled())
        self.assertFalse(any(item.isEnabled() for item in pane.access_panels))
        self.assertEqual(pane.notice.text(), "답변이나 승인을 기다리는 대화가 있습니다.")
        QTest.keyClick(pane.back, Qt.Key.Key_Escape)
        self.assertIsNone(w.settings)
        self.assertIsNotNone(w.prompt)  # Leaving the page never answers the request.
        w.open_guide()
        self.assertEqual(w.settings.stack.currentIndex(), GUIDE)
        w.prompt.accept()
        self.idle()
        self.assertTrue(all(tab.isEnabled() for tab in w.settings.tabs))
        self.assertFalse(w.settings.next_task.isVisible())
        self.assertTrue(w.settings.edit.isEnabled() and w.settings.limit.isEnabled())
        self.assertEqual(w.settings.notice.text(), "변경한 설정은 자동으로 저장됩니다.")

    def test_menu_arrows_are_drawn_whole(self):
        for compact in (False, True):
            for ratio in (1.0, 1.25, 1.5, 2.0):
                combo = Combo([(None, "자동")], None, compact)
                combo.resize(120, combo.minimumHeight())
                combo.ensurePolished()
                shot = QImage(round(120 * ratio), round(combo.height() * ratio), QImage.Format.Format_RGB32)
                shot.setDevicePixelRatio(ratio)
                shot.fill(QColor(C.page))
                combo.render(shot)
                # The right part holds only the arrow, inside the frame.
                start = 60 if compact else 96
                span = range(round(start * ratio), round(116 * ratio))
                rows = range(round(8 * ratio), round((combo.height() - 8) * ratio))
                ink = {(x, y): 255 - shot.pixelColor(x, y).lightness() for x in span for y in rows}
                if compact:
                    text = combo.fontMetrics().horizontalAdvance("자동")
                    edge = (120 + text + combo.GAP + combo.ARROW) / 2 - combo.ARROW - 2
                    ink = {(x, y): v for (x, y), v in ink.items() if x >= edge * ratio}
                xs = [x for (x, _), v in ink.items() if v > 60]
                middle = (min(xs) + max(xs)) / 2
                left = sum(v for (x, _), v in ink.items() if x < middle)
                right = sum(v for (x, _), v in ink.items() if x > middle)
                self.assertGreaterEqual((max(xs) - min(xs) + 1) / ratio, 7, (compact, ratio))
                self.assertAlmostEqual(left / right, 1, delta=.2, msg=(compact, ratio))

    def test_settings_pages_fit_and_reopen(self):
        w = self.launch("codex")
        w.resize(w.minimumSize())
        for _ in range(2):
            w.open_settings()
            dialog = w.settings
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
            w.close_settings()

    def test_long_settings_paths_wrap_without_changing_the_copy(self):
        w = self.launch("codex")
        path = str(self.project / ("project-" + "x" * 156))
        with mock.patch.object(w.session, "cwd", path):
            w.resize(w.minimumSize())
            w.open_settings(4)
            dialog = w.settings
            dialog.default_path.setPlainText(path)
            for page, expected in ((4, [path]), (ACCESS, [path])):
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
            w.close_settings()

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
