"""Offline interaction tests for the two-level model picker."""
import threading
import time
from unittest.mock import patch

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest

from nexus_desktop.engine import edit_preferences
from nexus_desktop.tests.test_desktop import DesktopFixture, QT
from nexus_desktop.visuals import popup
from nexus_terminal import app, providers, team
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

    def test_model_command_lists_services_and_selects_nexus_directly(self):
        w = self.launch_picker(*PROVIDERS)
        editor, commands, p = w.composer.editor, w.composer.commands, self.picker
        for service, title in zip(PROVIDERS, ("Codex", "Claude", "Antigravity")):
            with self.subTest(service=service):
                editor.setPlainText("/m")
                QTest.keyClick(editor, Qt.Key.Key_Tab)
                self.assertEqual(editor.toPlainText(), "/model")
                QTest.keyClick(editor, Qt.Key.Key_Return)
                self.assertTrue(editor.empty and commands.isHidden())
                self.assertEqual([a.text() for a in p.menu.actions()], ["Nexus", "Codex", "Claude", "Antigravity"])
                sub = self.hover(title)
                self.assertEqual(p.choice(), (None, None))
                first = sub.actions()[0].data()
                self.assertEqual(first[0], service)
                self.click(sub, sub.actions()[0])
                self.assertEqual(p.choice(), first)
                editor.setPlainText("/")
                commands.rows["/model"].click()
                self.assertEqual([a.text() for a in p.menu.actions() if a.isChecked()], [title])
                self.assertFalse(any(a.menu().isVisible() for a in p.menu.actions()[1:]))
                self.click(p.menu, p.menu.actions()[0])
                self.assertEqual(p.choice(), (None, None))
                self.assertIsNone(w.settings)
        self.assertFalse(w.active_id or self.turns())

    def test_model_menu_opens_at_the_selector_after_slash_suggestions_collapse(self):
        w = self.launch_picker("claude")
        p = self.picker
        positions = []
        p.opening.connect(lambda: positions.append(p.mapToGlobal(QPoint())))
        w.resize(938, 635)
        w.composer.editor.setPlainText("/")
        QTest.qWait(50)
        w.composer.commands.rows["/model"].click()
        QTest.qWait(50)
        self.assertEqual(positions, [p.mapToGlobal(QPoint())])
        QTest.keyClick(p.menu, Qt.Key.Key_End)
        QTest.keyClick(p.menu, Qt.Key.Key_Return)
        sub = p.menu.actions()[2].menu()
        self.wait(sub.isVisible, 3)
        QTest.keyClick(sub, Qt.Key.Key_Return)
        self.assertEqual(p.choice()[0], "claude")
        self.assertFalse(self.turns())

    def test_model_command_during_approval_keeps_current_task_and_applies_to_next_request(self):
        self.state(codex={"mode": "ask"})
        w = self.launch_picker("codex", "claude")
        self.send("Start here", provider="codex", model="gpt-top")
        self.wait(lambda: w.prompt)
        card, editor, p = w.prompt, w.composer.editor, self.picker
        before = w.chat.model_choice()
        try:
            editor.setPlainText(" / MODEL ")
            QTest.keyClick(editor, Qt.Key.Key_Return)
            self.assertIsNotNone(p.menu)
            QTest.keyClick(p.menu, Qt.Key.Key_Escape)
            self.assertIs(w.prompt, card)
            self.assertEqual(w.chat.model_choice(), before)
            editor.setPlainText("/model")
            QTest.keyClick(editor, Qt.Key.Key_Escape)
            QTest.keyClick(editor, Qt.Key.Key_Return)
            self.assertFalse(p.menu.actions()[3].isEnabled())
            sub = self.hover("Claude")
            self.click(sub, sub.actions()[0])
            self.assertIs(w.prompt, card)
            self.assertEqual(p.choice()[0], "claude")
            self.assertEqual(w.state, "running")
            self.assertFalse(w.chat.messages.waiting)
        finally:
            card.no.click()
            self.idle()
        self.send("Continue")
        self.idle()
        self.assertEqual([r["name"] for r in self.turns()], ["codex", "claude"])
        self.assertNotIn("/model", self.turns()[-1]["prompt"].lower())

    def test_hover_and_click_route_only_the_selected_model(self):
        w = self.launch_picker(*PROVIDERS)
        p = self.picker
        before = self.calls()
        QTest.mouseClick(p, Qt.MouseButton.LeftButton)
        root = p.menu
        self.assertEqual([a.text() for a in root.actions()], ["Nexus", "Codex", "Claude", "Antigravity"])
        self.assertTrue(all(a.icon().isNull() for a in root.actions()))
        for name in ("Claude", "Antigravity", "Codex"):
            sub = self.hover(name)
            self.assertTrue(all(a.icon().isNull() for a in sub.actions()))
            self.assertTrue(all(a.data()[1] for a in sub.actions()), name)
            self.assertEqual(p.choice(), (None, None))
        chosen = next(a for a in sub.actions() if a.data() == ("codex", "gpt-mini"))
        self.click(sub, chosen)
        self.assertEqual(p.choice(), ("codex", "gpt-mini"))
        self.assertEqual(before, self.calls())
        self.send("간단한 질문")
        self.idle()
        self.assertEqual(len(self.turns()), 1)
        self.assertEqual(w.activity.answers[-1]["provider"], "codex")
        self.assertEqual(w.activity.answers[-1]["model"], "gpt-mini")

    def test_keyboard_open_cancel_default_and_nexus(self):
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
        first = p.choice()
        self.assertEqual(first[0], "claude")
        self.assertTrue(first[1])
        p.showPopup()
        QTest.keyClick(p.menu, Qt.Key.Key_Escape)
        self.assertEqual(p.choice(), first)
        p.showPopup()
        self.click(p.menu, p.menu.actions()[0])
        self.assertEqual(p.choice(), (None, None))
        self.assertEqual(p.currentText(), "Nexus · Claude")
        self.assertEqual(w.composer.editor.toPlainText(), "초안 유지")
        self.assertFalse(self.turns())

    def test_nexus_follows_the_main_agent_saved_in_settings(self):
        w = self.launch_picker("codex", "claude")
        for name, model, effort in (("codex", "gpt-top", "high"), ("claude", "claude-opus-9-9", "low")):
            w.save(lambda d: team.set_main(d, provider=name, model=model, effort=effort))
            self.assertEqual(self.picker.choice(), (None, None))
            self.assertEqual(self.picker.service(), name)
            self.assertEqual(self.picker.currentText(), f"Nexus · {providers.LABELS[name]}")
            self.send("간단한 질문")
            self.idle()
            answer = w.activity.answers[-1]
            self.assertEqual((answer["provider"], answer["model"], answer["effort"]), (name, model, effort))

    def test_a_chat_saved_with_only_a_service_still_runs_there(self):
        w = self.launch_picker("codex", "claude")
        p = self.picker
        p.populate(w.cfg, w.catalogs, ("claude", None))
        self.assertEqual((p.choice(), p.currentText()), (("claude", None), "Nexus · Claude"))
        p.showPopup()
        parent = p.menu.actions()[2]
        self.assertTrue(parent.isChecked())
        self.assertTrue(all(a.data()[1] and not a.isChecked() for a in parent.menu().actions()))
        p.hidePopup()
        self.send("간단한 질문")
        self.idle()
        self.assertEqual([t["name"] for t in self.turns()], ["claude"])
        p.select_choice((None, None))
        w.refresh_services()
        self.assertNotIn(("claude", None), [(p.itemData(i), p.itemData(i, p.MODEL)) for i in range(p.count())])

    def test_child_menu_clears_parent_at_both_screen_edges(self):
        w = self.launch_picker(*PROVIDERS)
        for code in ("ko", "en"):
            w.save(lambda cfg: edit_preferences(cfg, language=code))
            for at_right in (False, True):
                with self.subTest(code=code, at_right=at_right):
                    self.picker.showPopup()
                    root = self.picker.menu
                    self.assertEqual(root.actions()[0].text(), "Nexus")
                    self.assertTrue(root.actions()[0].isChecked())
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
        kept = p.choice()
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
            self.assertEqual(p.choice(), kept)
            codex = self.hover("Codex")
            old = next(a for a in codex.actions() if a.data() == ("codex", "gpt-next"))
            w.save(lambda d: d["providers"]["codex"].update(allowed_models=["gpt-top"]))
            self.assertFalse(old.isEnabled())
            p.select_choice(("codex", "gpt-next"))
            self.assertEqual(p.choice(), kept)
            p.hidePopup()
            p.showPopup()
            codex = p.menu.actions()[1].menu()
            self.assertEqual([a.data() for a in codex.actions()], [("codex", "gpt-top")])
            self.assertEqual(read.call_count, 3)
            self.assertFalse(self.turns())

    def test_a_new_folder_keeps_the_models_usable_while_connections_are_checked(self):
        for busy in (False, True):
            with self.subTest(busy=busy):
                self.send_in_a_new_folder(busy)

    def send_in_a_new_folder(self, busy):
        self.state(codex={"wait_for_release": busy})
        w = self.launch(*PROVIDERS)
        first = w.chat
        if busy:  # the window then opens a second chat instead of reusing this one
            self.send("오래 걸리는 작업", provider="codex")
            self.wait(lambda: self.turns("codex"))
        other = self.project.parent / f"other project {busy}"
        other.mkdir()
        before = {name: list(models) for name, models in w.catalogs.items()}
        gate = threading.Event()
        self.addCleanup(gate.set)
        with patch("nexus_desktop.window.available_models", side_effect=lambda name, *_: (
                gate.wait(60), (w.states[name], before[name], time.monotonic()))[1]):
            w.new(folder=str(other))
            self.wait(lambda: w.state == "idle" and w.session.cwd == str(other.resolve()))
            self.assertTrue(w.fetching)
            self.assertEqual(w.catalogs, before)
            self.send("한 줄로 답해줘", provider="claude", model="claude-opus-9-9")
            self.wait(lambda: self.turns("claude"))
            self.assertFalse(w.notice.isVisible(), w.notice_label.text())
            self.assertEqual(w.chat is first, not busy)
            if busy:
                self.assertEqual(first.state, "running")
            w.switch_chat(first)
            self.assertEqual(w.catalogs, before)
            gate.set()
            if busy:
                (self.bin / "release").touch()
            self.wait(lambda: not w.has_work() and not w.bus.callbacks)
        self.assertIn("claude-opus-9-9", self.turns("claude")[-1]["args"])
        self.assertEqual(w.catalogs, before)
        w.close()
