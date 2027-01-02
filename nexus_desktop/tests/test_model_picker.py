"""Offline interaction tests for the two-level model picker."""
import threading
import time
from unittest.mock import patch

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel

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

    def test_model_command_lists_services_and_selects_default_from_nexus(self):
        w = self.launch_picker(*PROVIDERS)
        editor, commands, p = w.composer.editor, w.composer.commands, self.picker
        for service in PROVIDERS:
            with self.subTest(service=service):
                editor.setPlainText("/m")
                QTest.keyClick(editor, Qt.Key.Key_Tab)
                self.assertEqual(editor.toPlainText(), "/model")
                QTest.keyClick(editor, Qt.Key.Key_Return)
                self.assertTrue(editor.empty and commands.isHidden())
                self.assertIsNone(p.menu)
                panel = w.composer.model_list
                self.assertTrue(panel.isVisible())
                self.assertEqual(list(panel.rows), [None, *PROVIDERS])
                QTest.mouseClick(panel.rows[service], Qt.MouseButton.LeftButton)
                self.assertEqual(p.choice(), (None, None))
                first = next(iter(panel.rows))
                self.assertEqual(first[0], service)
                QTest.mouseClick(panel.rows[first], Qt.MouseButton.LeftButton)
                self.assertEqual(p.choice(), first)
                self.assertTrue(panel.isHidden())
                editor.setPlainText("/")
                commands.rows["/model"].click()
                self.assertEqual(panel.selected, service)
                panel.rows[None].click()
                self.assertEqual(p.choice(), first)
                self.assertEqual(list(panel.rows), [(None, None), team.MEETING])
                self.assertEqual([item.title.full for item in panel.rows.values()], ["Auto", "Assemble"])
                panel.rows[None, None].click()
                self.assertEqual(p.choice(), (None, None))
                self.assertTrue(panel.isHidden())
                self.assertIsNone(w.settings)
        self.assertFalse(w.active_id or self.turns())

    def test_model_list_replaces_slash_suggestions_above_the_editor(self):
        def marks(item):
            return [q.text() for q in item.findChildren(QLabel) if q.text() in ("✓", "↵", "›")]

        w = self.launch_picker("claude")
        c, p = w.composer, self.picker
        w.resize(938, 635)
        c.editor.setPlainText("/")
        QTest.qWait(50)
        original = c.commands.geometry()
        for cmd, item in c.commands.rows.items():
            self.assertEqual(marks(item), ["›"] if cmd in ("/permissions", "/model") else [], cmd)  # only where a list follows
        c.commands.rows["/model"].click()
        QTest.qWait(50)
        panel = c.model_list
        self.assertEqual(panel.width(), original.width())
        self.assertLess(panel.geometry().bottom(), c.surface.y())
        self.assertIsNone(p.menu)
        for item in panel.rows.values():
            self.assertEqual(marks(item), ["›"])
        QTest.keyClick(c.editor, Qt.Key.Key_Down)
        self.assertEqual(panel.selected, "claude")
        QTest.keyClick(c.editor, Qt.Key.Key_Return)
        self.assertEqual(panel.page, "claude")
        for item in panel.rows.values():
            self.assertEqual(marks(item), [])
        QTest.keyClick(c.editor, Qt.Key.Key_Left)
        self.assertIs(panel.page, panel.ROOT)
        self.assertEqual(panel.selected, "claude")
        QTest.keyClick(c.editor, Qt.Key.Key_Right)
        QTest.keyClick(c.editor, Qt.Key.Key_Return)
        self.assertEqual(p.choice()[0], "claude")
        self.assertTrue(panel.isHidden())
        self.assertFalse(self.turns())

    def test_inline_picker_scrolls_refreshes_and_keeps_a_revoked_choice_inert(self):
        w = self.launch_picker("codex")
        c, p = w.composer, self.picker
        w.resize(938, 635)
        w.catalogs["codex"] = [providers.Model(f"gpt-new-{i}") for i in range(130)]
        w.refresh_services()
        c.editor.setPlainText("/model")
        QTest.keyClick(c.editor, Qt.Key.Key_Return)
        panel = c.model_list
        panel.rows["codex"].click()
        QTest.keyClick(c.editor, Qt.Key.Key_End)
        last = ("codex", "gpt-new-129")
        self.assertEqual(panel.selected, last)
        self.wait(lambda: not panel.rows[last].visibleRegion().isEmpty())
        self.assertLess(panel.geometry().bottom(), c.surface.y())
        w.catalogs["codex"] = [providers.Model("gpt-mini")]
        w.refresh_services()
        self.assertFalse(panel.rows[last].isEnabled())
        QTest.keyClick(c.editor, Qt.Key.Key_Return)
        self.assertEqual(p.choice(), (None, None))
        self.assertTrue(panel.isVisible())
        QTest.keyClick(c.editor, Qt.Key.Key_Down)
        QTest.keyClick(c.editor, Qt.Key.Key_Return)
        self.assertEqual(p.choice(), ("codex", "gpt-mini"))
        self.assertFalse(self.turns())

    def test_inline_picker_in_english_honors_ctrl_enter_and_dismissal(self):
        w = self.launch_picker("codex")
        w.save(lambda cfg: edit_preferences(cfg, language="en"))
        c = w.composer
        c.editor.setPlainText("/model")
        QTest.keyClick(c.editor, Qt.Key.Key_Return)
        panel = c.model_list
        self.assertIn("Auto / Assemble", panel.rows[None].accessibleName())
        QTest.keyClick(c.editor, Qt.Key.Key_Down)
        QTest.keyClick(c.editor, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(panel.page, "codex")
        QTest.keyClick(c.editor, Qt.Key.Key_Left)
        hurried = []
        c.editor.hurried.connect(lambda: hurried.append(True))
        QTest.keyClick(c.editor, Qt.Key.Key_Enter,
                       Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.KeypadModifier)
        self.assertEqual(hurried, [])
        self.assertEqual(panel.page, "codex")
        QTest.keyClick(c.editor, Qt.Key.Key_Escape)
        self.assertTrue(panel.isHidden())
        self.assertEqual(c.provider.choice(), (None, None))
        c.editor.setPlainText("/model")
        QTest.keyClick(c.editor, Qt.Key.Key_Return)
        c.provider.setEnabled(False)
        self.assertTrue(panel.isHidden())
        self.assertFalse(self.turns())

    def test_inline_meeting_tracks_the_lead_and_uses_each_members_own_effort(self):
        w = self.launch_picker(*PROVIDERS)
        w.save(lambda d: team.set_meeting(d, lead="claude", member={
            "provider": "claude", "model": "claude-opus-9-9", "effort": "low"}))
        c, p = w.composer, self.picker
        c.effort.pick("high")
        picked = []
        c.service_change.connect(lambda: picked.append(w.chat.model_choice()))
        c.editor.setPlainText("/model")
        QTest.keyClick(c.editor, Qt.Key.Key_Return)
        panel = c.model_list
        QTest.keyClick(c.editor, Qt.Key.Key_Right)
        self.assertIn("Nexus", panel.caption.text())
        self.assertEqual(panel.selected, (None, None))
        QTest.keyClick(c.editor, Qt.Key.Key_Backspace)
        self.assertIsNone(panel.selected)
        QTest.keyClick(c.editor, Qt.Key.Key_Return)
        QTest.keyClick(c.editor, Qt.Key.Key_Down)
        w.refresh_services()
        self.assertEqual(panel.selected, team.MEETING)
        QTest.keyClick(c.editor, Qt.Key.Key_Enter,
                       Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.KeypadModifier)
        self.assertTrue(panel.isHidden())
        self.assertEqual(w.chat.model_choice(), (team.MEETING, None))
        self.assertEqual(picked, [(team.MEETING, None)])
        self.assertEqual(w.shown_choice(w.chat), {"model": "meeting"})
        self.assertTrue(c.effort.isHidden())
        self.assertEqual((p.currentText(), p.service()), ("Nexus · Assemble", "claude"))
        w.duties.prepare()
        shown = [x.text() for x in w.duties.findChildren(QLabel) if x.isVisibleTo(w.duties)]
        for name in ("메인", "Codex", "Claude", "Antigravity", "Low"):
            self.assertEqual(shown.count(name), 1)
        self.assertEqual(shown.count("참여 AI"), 2)
        self.assertNotIn("High", shown)
        self.assertNotIn("코드 작성", shown)
        w.save(lambda d: team.set_meeting(d, lead="agy"))
        self.assertEqual((p.choice(), p.service()), (team.MEETING, "agy"))
        self.assertIsNone(c.effort.currentData())
        c.editor.setPlainText("/model")
        QTest.keyClick(c.editor, Qt.Key.Key_Return)
        QTest.keyClick(c.editor, Qt.Key.Key_Right)
        self.assertEqual(panel.selected, team.MEETING)
        self.assertTrue(panel.rows[team.MEETING].isChecked())
        self.assertNotIn("✓", [q.text() for q in panel.rows[team.MEETING].findChildren(QLabel)])
        QTest.keyClick(c.editor, Qt.Key.Key_Home)
        QTest.keyClick(c.editor, Qt.Key.Key_Return)
        self.assertEqual(w.chat.model_choice(), ((None, None), "high"))
        self.assertEqual(picked[-1], ((None, None), "high"))
        self.assertTrue(c.effort.isVisible())
        self.assertFalse(self.turns())

    def test_meeting_is_restored_without_the_previous_effort_or_a_new_request(self):
        w = self.launch_picker(*PROVIDERS)
        w.composer.effort.pick("high")
        self.send("First question")
        self.idle()
        sid = w.active_id
        self.picker.select_choice(team.MEETING)
        self.idle()
        w.new()
        self.idle()
        self.assertEqual(w.chat.model_choice(), ((None, None), None))
        self.assertTrue(w.composer.effort.isVisible())
        w.restore(sid)
        self.idle()
        self.assertEqual(w.chat.model_choice(), (team.MEETING, None))
        self.assertTrue(w.composer.effort.isHidden())
        self.assertEqual(len(self.turns()), 1)

    def test_compacting_in_meeting_only_addresses_the_lead_and_restores_chat_effort_on_return(self):
        w = self.launch_picker(*PROVIDERS)
        w.save(lambda d: team.set_meeting(d, lead="claude", member={
            "provider": "claude", "model": "claude-opus-9-9", "effort": "low"}))
        self.picker.select_choice(("claude", "claude-opus-9-9"))
        self.send("First question")
        self.idle()
        self.picker.select_choice((None, None))
        w.composer.effort.pick("high")
        self.picker.select_choice(team.MEETING)
        self.send("/compact")
        self.idle()
        self.assertEqual([t["name"] for t in self.turns()], ["claude", "claude"])
        compact = self.turns()[-1]
        self.assertEqual(compact["prompt"], "/compact")
        self.assertEqual(compact["args"][compact["args"].index("--effort") + 1], "low")
        self.assertEqual(w.chat.model_choice(), (team.MEETING, None))
        self.picker.select_choice((None, None))
        self.assertEqual(w.chat.model_choice(), ((None, None), "high"))

    def test_bottom_nexus_submenu_retranslates_and_keeps_disabled_services_visible_in_roles(self):
        w = self.launch_picker("codex")
        p = self.picker
        p.showPopup()
        sub = self.hover("Nexus")
        default, meeting = sub.actions()
        self.assertEqual([default.text(), meeting.text()], ["Auto", "Assemble"])
        self.assertTrue(default.isChecked())
        w.save(lambda cfg: edit_preferences(cfg, language="en"))
        self.assertEqual([default.text(), meeting.text()], ["Auto", "Assemble"])
        self.click(sub, meeting)
        self.assertEqual((p.choice(), p.currentText()), (team.MEETING, "Nexus · Assemble"))
        w.duties.prepare()
        shown = [x.text() for x in w.duties.findChildren(QLabel) if x.isVisibleTo(w.duties)]
        self.assertEqual(shown.count("Off"), 2)
        self.assertIn("Click to change", shown)
        self.send("Keep this draft")
        self.assertEqual(w.composer.editor.toPlainText(), "Keep this draft")
        self.assertTrue(w.notice.isVisible())
        p.showPopup()
        self.assertTrue(p.menu.actions()[0].isChecked())
        sub = self.hover("Nexus")
        self.assertEqual([a.isChecked() for a in sub.actions()], [False, True])
        self.click(sub, sub.actions()[0])
        self.assertEqual(p.choice(), (None, None))
        self.assertFalse(self.turns())

    def test_inline_picker_returns_or_closes_without_overwriting_a_new_draft(self):
        w = self.launch_picker("codex")
        c = w.composer
        c.editor.setPlainText("/model")
        QTest.keyClick(c.editor, Qt.Key.Key_Return)
        panel = c.model_list
        panel.rows["codex"].click()
        panel.back.click()
        self.assertEqual(panel.selected, "codex")
        c.editor.insertPlainText("keep this draft")
        self.assertTrue(panel.isHidden())
        self.assertEqual(c.editor.toPlainText(), "keep this draft")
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
            panel = w.composer.model_list
            self.assertTrue(panel.isVisible())
            QTest.keyClick(editor, Qt.Key.Key_Escape)
            self.assertTrue(panel.isHidden())
            self.assertIs(w.prompt, card)
            self.assertEqual(w.chat.model_choice(), before)
            editor.setPlainText("/model")
            QTest.keyClick(editor, Qt.Key.Key_Escape)
            QTest.keyClick(editor, Qt.Key.Key_Return)
            self.assertFalse(panel.rows["agy"].isEnabled())
            panel.rows["claude"].click()
            panel.rows[panel.selected].click()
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
        sub = self.hover("Nexus")
        self.click(sub, sub.actions()[0])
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
