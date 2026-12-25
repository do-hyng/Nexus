"""Offline checks for first launch, switching languages and compact Windows layouts."""
import os
from pathlib import Path
from string import Formatter
from unittest import TestCase, mock

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QFontMetricsF, QPalette
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel, QPushButton, QScrollArea

from nexus_desktop.engine import edit_preferences, preferences, strings
from nexus_desktop.locales import resolve
from nexus_desktop.locales.interface import activate, language
from nexus_desktop.locales.interface_en import TEXT
from nexus_desktop.locales.notifications import notice
from nexus_desktop.permission_ui import ToolPrompt
from nexus_desktop.settings import Settings
from nexus_desktop.tests import test_desktop as td
from nexus_desktop.theme import C
from nexus_desktop.widgets import RequestOptions
from nexus_terminal.config import ConfigStore


class InterfaceCopy(TestCase):
    def test_default_and_legacy_choices(self):
        self.assertEqual(preferences({})["language"], "en")
        self.assertEqual(strings({})("deny"), "Deny")
        self.assertEqual(resolve("unsupported").CODE, "en")
        self.assertEqual(preferences({"desktop": {"language": "invalid"}})["language"], "en")
        cfg = {"desktop": {"permission_language": "ko", "font_size": 17}}
        self.assertEqual(preferences(cfg)["language"], "ko")
        edit_preferences(cfg, language="en")
        self.assertEqual(cfg["desktop"], {"language": "en", "font_size": 17})
        self.assertEqual(strings(cfg)("deny"), "Deny")

    def test_formats_keep_all_dynamic_values(self):
        def fields(text):
            return {(name, fmt) for _, name, fmt, _ in Formatter().parse(text) if name}
        for key, value in TEXT.items():
            self.assertEqual(fields(key), fields(value), key)
            self.assertNotRegex(value, "[가-힣]")
        activate("en")
        self.assertEqual(notice("구독 계정 연결됨"), "Connected with a subscription")
        self.assertEqual(notice("결과물 폴더 · 새 대화"), "Output folder · 새 대화")
        self.assertEqual(notice("Codex 제외: 로그인이 필요합니다 (login codex)"),
                         "  Codex · Sign in to connect this account.")


class Languages(td.DesktopFixture):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # Qt's Windows offscreen plugin can start with an empty font database.
        # Use installed UI fonts for real glyph metrics instead of square placeholders.
        if os.name == "nt" and not QFontDatabase.families():
            for name in ("SegUIVar.ttf", "segoeui.ttf", "malgun.ttf"):
                path = Path(os.environ["WINDIR"]) / "Fonts" / name
                if path.is_file():
                    font_id = QFontDatabase.addApplicationFont(str(path))
                    if font_id >= 0:
                        cls.addClassCleanup(QFontDatabase.removeApplicationFont, font_id)

    def panel(self, widget):
        widget.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        widget.show()
        self.addCleanup(widget.deleteLater)
        QTest.qWait(45)
        return widget

    def select(self, dialog, code):
        dialog.language.pick(code)
        dialog.language.activated.emit(dialog.language.currentIndex())
        QTest.qWait(40)

    def test_one_setting_for_every_surface_preserves_work(self):
        w = self.launch("codex", language=None)
        w.composer.provider.select_choice(("codex", "gpt-top"))
        w.composer.effort.pick("persistent")
        w.composer.editor.setPlainText("새 대화")
        w.search.setText("설정")
        w.overrides = {"kind": "code", "strategy": "balanced"}
        original = w.cfg["providers"]
        d = self.panel(Settings(w, 5))
        self.assertEqual(d.title.text(), "Display and input")
        self.assertEqual(d.language.currentData(), "en")
        self.assertFalse(hasattr(d, "permission_language"))
        for code, tab, deny in (("ko", "화면과 입력", "거부"), ("en", "Display and input", "Deny"),
                                ("ko", "화면과 입력", "거부")):
            self.select(d, code)
            self.assertEqual(language(), code)
            self.assertEqual(d.title.text(), tab)
            self.assertEqual(d.stack.currentIndex(), 5)
            self.assertEqual(strings(w.cfg)("deny"), deny)
            self.assertEqual(w.composer.provider.choice(), ("codex", "gpt-top"))
            self.assertEqual(w.composer.effort.currentData(), "persistent")
            self.assertEqual(w.composer.editor.toPlainText(), "새 대화")
            self.assertEqual(w.search.text(), "설정")
            self.assertEqual(w.overrides, {"kind": "code", "strategy": "balanced"})
            self.assertEqual(w.cfg["providers"], original)
            self.assertEqual(preferences(ConfigStore(self.config).load())["language"], code)
        self.assertEqual(w.search.placeholderText(), "대화와 그룹 검색")
        self.assertEqual(w.settings_button.text().strip(), "설정")
        self.assertFalse(self.turns())
        d.accept()
        w.composer.editor.clear()
        w.close()
        self.assertEqual(self.launch(language=None).settings_button.text().strip(), "설정")

    def test_english_and_korean_forms_fit_and_share_one_column(self):
        w = self.launch("codex", "claude", "agy", language=None)
        w.resize(935, 630)
        for code in ("en", "ko"):
            w.save(lambda cfg: edit_preferences(cfg, language=code))
            d = self.panel(Settings(w))
            d.resize(d.minimumSize())
            tab_widths = set()
            for page in range(d.stack.count()):
                d.go(page)
                QTest.qWait(30)
                tab = d.tabs[page]
                tab_widths.add(tab.width())
                font = tab.font()
                font.setWeight(QFont.Weight.DemiBold)
                title_width = QFontMetricsF(font, tab).horizontalAdvance(tab.text().strip())
                self.assertGreaterEqual(tab.width() - tab.iconSize().width() - title_width, 32, tab.text())
                area = d.stack.currentWidget()
                self.assertEqual(area.horizontalScrollBar().maximum(), 0, (code, page))
                for text in area.widget().findChildren(QLabel):
                    if text.isVisible() and text.wordWrap():
                        self.assertGreaterEqual(text.height(), text.heightForWidth(text.width()), text.text())
            self.assertEqual(len(tab_widths), 1)
            d.go(1)
            QTest.qWait(40)
            card_widths = {(model.width(), effort.width()) for _, model, effort, _, _ in d.models.values()}
            self.assertEqual(len(card_widths), 1)
            d.close()
            for name in (None, "codex"):
                w.composer.provider.pick(name)
                opts = self.panel(RequestOptions(w))
                area = opts.findChild(QScrollArea)
                self.assertEqual(area.horizontalScrollBar().maximum(), 0)
                fields = [*opts.prefs.values(), *opts.roles.values(), opts.layout_choice]
                left = {f.mapTo(opts, QPoint()).x() for f in fields}
                self.assertEqual(len(left), 1)
                self.assertEqual(len({f.width() for f in fields}), 1)
                dest = opts.destination
                self.assertIn(dest.combo.mapTo(opts, QPoint()).x(), left)
                browse = dest.findChild(QPushButton)
                self.assertEqual(browse.mapTo(opts, QPoint()).x() + browse.width(),
                                 fields[0].mapTo(opts, QPoint()).x() + fields[0].width())
                actions = [b for b in opts.findChildren(QPushButton) if b.objectName() in ("outline", "primary")]
                self.assertEqual(len({b.height() for b in actions}), 1)
                opts.close()

    def test_composer_follows_the_available_column_in_both_languages(self):
        w = self.launch("codex", "claude", "agy")
        c = w.composer
        for code in ("ko", "en"):
            w.save(lambda cfg: edit_preferences(cfg, language=code))
            for chat in (False, True):
                w.show_chat(chat)
                w.want_nav = True
                w.panel(chat)
                for width in (935, 1169, 1170, 1920, 1170, 1169, 935):
                    with self.subTest(code=code, chat=chat, width=width):
                        w.resize(width, max(630, width * 9 // 16))
                        QTest.qWait(15)
                        x = c.mapTo(w, QPoint()).x()
                        left = x - (w.nav.width() if w.nav.isVisible() else 0)
                        right = w.width() - x - c.width() - (w.activity.width() if chat else 0)
                        self.assertLessEqual(abs(left - right), 1)
                        controls = (c.options, c.provider, c.effort, c.access)
                        self.assertEqual(len({(b.y(), b.height()) for b in controls}), 1)
                        for first, second in zip(controls, controls[1:]):
                            self.assertLess(first.geometry().right(), second.x())
                        for picker in controls[1:]:
                            advance = QFontMetricsF(picker.font(), picker).horizontalAdvance(picker.display_text())
                            self.assertAlmostEqual(picker.width() - advance, picker.RESERVED, delta=1)
        self.assertFalse(self.turns())

    def test_long_model_leaves_space_for_effort_and_session_permissions(self):
        w = self.launch("codex", "claude", "agy")
        c = w.composer
        w.show_chat(True)
        w.want_nav = True
        w.panel(True)
        for code in ("ko", "en"):
            w.save(lambda cfg: edit_preferences(cfg, language=code))
            c.provider.select_choice(("codex", "gpt-top"))
            c.provider.setItemText(c.provider.currentIndex(), "Codex · A long model name with a version")
            c.provider.describe()
            c.effort.pick("persistent")
            self.assertEqual(c.effort.currentData(), "persistent")
            c.access.pick("block")
            c.access.activated.emit(c.access.currentIndex())
            for width in (935, 1170, 1920):
                w.resize(width, 680)
                QTest.qWait(25)
                self.assertEqual(w.width(), width)
                for picker in (c.effort, c.access):
                    self.assertGreaterEqual(picker.width(), picker.sizeHint().width())
                self.assertLess(c.provider.geometry().right(), c.effort.x())
                self.assertLess(c.effort.geometry().right(), c.access.x())
                self.assertLess(c.access.geometry().right(), c.controls.width())
        self.assertFalse(self.turns())

    def test_failed_switch_keeps_active_language(self):
        w = self.launch(language=None)
        d = self.panel(Settings(w, 5))
        with mock.patch.object(w, "save", return_value=False):
            self.select(d, "ko")
        self.assertEqual(language(), "en")
        self.assertEqual(d.language.currentData(), "en")
        self.assertEqual(d.title.text(), "Display and input")
        d.close()

    def test_permission_choice_and_receipt_follow_the_same_language(self):
        self.state(claude={"mode": "ask"})
        w = self.launch("claude", language=None)
        for code, theme, title in (("en", "light", "Deny"), ("ko", "dark", "거부")):
            w.save(lambda cfg: edit_preferences(cfg, language=code, theme=theme))
            self.send("Check the time", "code", difficulty="easy")
            card = self.inline(ToolPrompt)
            self.assertEqual(card.no.text(), title)
            self.assertEqual(card.no.objectName(), "deny")
            visible = [b for b in (card.no, card.repeat, card.yes) if not b.isHidden()]
            self.assertEqual(len({(b.y(), b.height()) for b in visible}), 1)
            self.assertEqual(card.no.palette().color(QPalette.ColorRole.ButtonText), QColor(C.bad))
            card.no.click()
            self.idle()
        replies = [b.text() for b in w.thread_view.findChildren(QLabel) if "Claude · " in b.text()]
        self.assertTrue(any("거부" in text for text in replies), replies)
        self.assertFalse(any("Denied" in text for text in replies), replies)
