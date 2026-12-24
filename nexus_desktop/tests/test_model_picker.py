"""Offline interaction tests for the two-level model picker."""
import time
from unittest.mock import patch

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest

from nexus_desktop.engine import edit_preferences
from nexus_desktop.tests.test_desktop import DesktopFixture, QT
from nexus_desktop.visuals import popup
from nexus_terminal import app, providers
from nexus_terminal.config import PROVIDERS


class ModelPicker(DesktopFixture):
    def launch_picker(self, *services):
        def hidden(menu):
            menu.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
            return popup(menu)
        self.enterContext(patch("nexus_desktop.widgets.popup", hidden))
        w = self.launch(*services)
        w.save(lambda cfg: edit_preferences(cfg, language="ko"))
        self.picker = w.composer.provider
        self.addCleanup(self.picker.hidePopup)
        return w

    def hover(self, name):
        root = self.picker.menu
        parent = next(a for a in root.actions() if a.text() == name)
        point = root.actionGeometry(parent).center()
        for offset in (-12, -6, 0):
            pos = point + QPoint(offset, 0)
            event = QMouseEvent(QEvent.Type.MouseMove, QPointF(pos), QPointF(root.mapToGlobal(pos)),
                                Qt.MouseButton.NoButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
            QT.sendEvent(root, event)
        self.wait(parent.menu().isVisible, 3)
        return parent.menu()

    def click(self, menu, action):
        QTest.mouseClick(menu, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
                         menu.actionGeometry(action).center())
        self.assertIsNone(self.picker.menu)

    def test_hover_and_click_route_only_the_selected_model(self):
        w = self.launch_picker(*PROVIDERS)
        p = self.picker
        before = self.calls()
        QTest.mouseClick(p, Qt.MouseButton.LeftButton)
        root = p.menu
        self.assertEqual([a.text() for a in root.actions()], ["자동", "Codex", "Claude", "Antigravity"])
        self.assertTrue(all(a.icon().isNull() for a in root.actions()))
        for name in ("Claude", "Antigravity", "Codex"):
            sub = self.hover(name)
            self.assertTrue(all(a.icon().isNull() for a in sub.actions()))
            self.assertEqual(sub.actions()[0].text(), "기본 설정 사용")
            self.assertEqual(p.choice(), (None, None))
        chosen = next(a for a in sub.actions() if a.data() == ("codex", "gpt-mini"))
        self.click(sub, chosen)
        self.assertEqual(p.choice(), ("codex", "gpt-mini"))
        self.assertEqual(before, self.calls())
        self.send("간단한 질문", "question")
        self.idle()
        self.assertEqual(len(self.turns()), 1)
        self.assertEqual(w.activity.answers[-1]["provider"], "codex")
        self.assertEqual(w.activity.answers[-1]["model"], "gpt-mini")

    def test_keyboard_open_cancel_default_and_auto(self):
        w = self.launch_picker("claude")
        w.composer.editor.setPlainText("초안 유지")
        p = self.picker
        QTest.keyClick(p, Qt.Key.Key_Space)
        root = p.menu
        self.assertEqual([a.isEnabled() for a in root.actions()], [True, False, True, False])
        QTest.keyClick(root, Qt.Key.Key_Down)
        QTest.keyClick(root, Qt.Key.Key_Right)
        sub = root.actions()[2].menu()
        self.wait(sub.isVisible, 3)
        QTest.keyClick(sub, Qt.Key.Key_Return)
        self.assertEqual(p.choice(), ("claude", None))
        p.showPopup()
        QTest.keyClick(p.menu, Qt.Key.Key_Escape)
        self.assertEqual(p.choice(), ("claude", None))
        p.showPopup()
        self.click(p.menu, p.menu.actions()[0])
        self.assertEqual(p.choice(), (None, None))
        self.assertEqual(w.composer.editor.toPlainText(), "초안 유지")
        self.assertFalse(self.turns())

    def test_child_menu_clears_parent_at_both_screen_edges(self):
        w = self.launch_picker(*PROVIDERS)
        for code in ("ko", "en"):
            w.save(lambda cfg: edit_preferences(cfg, language=code))
            for at_right in (False, True):
                with self.subTest(code=code, at_right=at_right):
                    self.picker.showPopup()
                    root = self.picker.menu
                    bounds = root.screen().availableGeometry()
                    x = bounds.right() - root.width() - 8 if at_right else bounds.left() + 8
                    root.move(x, bounds.top() + 8)
                    child = self.hover("Codex")
                    self.assertTrue(bounds.contains(child.geometry()))
                    if at_right:
                        self.assertLess(child.geometry().right() + 1, root.geometry().left())
                    else:
                        self.assertLess(root.geometry().right() + 1, child.geometry().left())
                    source = root.actionGeometry(child.menuAction()).top() + root.y()
                    target = child.actionGeometry(child.actions()[0]).top() + child.y()
                    self.assertLessEqual(abs(source - target), 1)
                    self.picker.hidePopup()
        self.assertFalse(self.turns())

    def test_large_catalog_scrolls_to_last_model_above_taskbar(self):
        w = self.launch_picker("codex")
        p = self.picker
        w.resize(935, 630)
        w.show_chat(True)
        w.catalogs["codex"] = [providers.Model(f"gpt-new-{i}") for i in range(130)]
        w.refresh_services()
        p.showPopup()
        sub = self.hover("Codex")
        QTest.keyClick(sub, Qt.Key.Key_End)
        QTest.qWait(50)
        self.assertTrue(p.screen().availableGeometry().contains(sub.geometry()), sub.geometry())
        self.assertTrue(sub.rect().contains(sub.actionGeometry(sub.actions()[-1])))
        QTest.keyClick(sub, Qt.Key.Key_Return)
        self.assertEqual(p.choice(), ("codex", "gpt-new-129"))
        self.assertFalse(self.turns())

    def test_open_menu_receives_new_models_and_honors_restrictions(self):
        w = self.launch_picker(*PROVIDERS)
        p = self.picker
        p.pick("claude")
        future = {"codex": "gpt-next", "claude": "claude-new", "agy": "gemini-next"}
        def lookup(name, *_):
            models = w.catalogs[name] + [providers.Model(future[name], ("medium", "high")),
                                         providers.Model("test-hidden", hidden=True)]
            return w.states[name], models, time.monotonic()
        with patch("nexus_desktop.window.available_models", side_effect=lookup) as read:
            p.showPopup()
            read.assert_not_called()
            p.hidePopup()
            for name in future:
                w.catalog_times[name] -= app.CATALOG_TTL + 1
            p.showPopup()
            root = p.menu
            self.idle()
            self.assertEqual(read.call_count, 3)
            self.assertIs(root, p.menu)
            for service, parent in zip(PROVIDERS, root.actions()[1:]):
                keys = [a.data() for a in parent.menu().actions() if a.isEnabled()]
                self.assertIn((service, future[service]), keys)
                self.assertNotIn((service, "test-hidden"), keys)
            self.assertEqual(p.choice(), ("claude", None))
            codex = self.hover("Codex")
            old = next(a for a in codex.actions() if a.data() == ("codex", "gpt-next"))
            w.save(lambda d: d["providers"]["codex"].update(allowed_models=["gpt-top"]))
            self.assertFalse(old.isEnabled())
            p.select_choice(("codex", "gpt-next"))
            self.assertEqual(p.choice(), ("claude", None))
            p.hidePopup()
            p.showPopup()
            codex = p.menu.actions()[1].menu()
            self.assertEqual([a.data() for a in codex.actions() if not a.isSeparator()],
                             [("codex", None), ("codex", "gpt-top")])
            self.assertEqual(read.call_count, 3)
            self.assertFalse(self.turns())
