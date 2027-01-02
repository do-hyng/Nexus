"""Qt + offline CLI fixtures. No networking, credentials, real projects or model usage."""
from __future__ import annotations

import os
import re
import sys
import time
from pathlib import Path
from unittest import mock

from PySide6.QtCore import QMimeData, QPointF, Qt, QUrl
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QLabel

from nexus_terminal.config import ConfigStore, PROVIDERS
from nexus_terminal import team
from nexus_terminal.tests.test_nexus_terminal import Base, result_folder
from nexus_desktop.engine import Archive, preferences, edit_preferences
from nexus_desktop.settings import AGENTS, Settings
from nexus_desktop.visuals import Question, apply_style
from nexus_desktop.widgets import Editor, TextView
from nexus_desktop.permission_ui import RetryPrompt
from nexus_desktop.window import Window

QT = QApplication.instance() or QApplication([])
ASK = Question.__dict__["ask"]  # for tests that look at the question itself
QT.setQuitOnLastWindowClosed(False)


class DesktopFixture(Base):
    def setUp(self):
        super().setUp()
        self.errors = []
        self.windows = []
        self.enterContext(mock.patch.dict(os.environ, self.env))
        self.enterContext(mock.patch.object(sys, "excepthook", lambda k, v, tb: self.errors.append(v)))
        self.dialog = self.enterContext(mock.patch.object(Question, "ask", return_value=True))
        self.enterContext(mock.patch.object(Question, "tell"))
        self.animated = self.enterContext(mock.patch("nexus_desktop.window.animated", return_value=False))  # everything is in its place at once
        self.tidying = mock.patch.object(Window, "tidy_records")  # it would look into the real home
        self.tidying.start()
        self.addCleanup(self.tidying.stop)
        self.addCleanup(self.shutdown)

    def shutdown(self):
        for win in self.windows:
            if not win.bus.closed:
                if win.state in ("running", "planning"):
                    win.stop()
                if win.prompt is not None:
                    win.prompt.reject()
                self.wait(lambda: win.state == "idle" and not win.adding, 12)
                win.close()
                # A background chat can still need Qt callbacks before the close completes.
                self.wait(lambda: win.bus.closed or not win.closing, 12)
            win.bus.lane.shutdown(wait=True)
            win.bus.info.shutdown(wait=True)
            # Each chat closes its client on a separate executor. Drain it before destroying its window.
            for chat in win.conversations():
                if chat.lane is not None:
                    chat.lane.shutdown(wait=True)
            win.deleteLater()
        QTest.qWait(30)
        self.assertEqual(self.errors, [])

    def launch(self, *names, language="ko"):
        # Existing interaction tests assert Korean labels. Pass None for a fresh install.
        if names or language is not None and "language" not in ConfigStore(self.config).load().get("desktop", {}):
            def configure(data):
                if language is not None and "language" not in data.get("desktop", {}):
                    edit_preferences(data, language=language)
                for p in names:
                    data["providers"][p]["enabled"] = True
            ConfigStore(self.config).update(configure)
        apply_style(QT, preferences(ConfigStore(self.config).load())["theme"])
        self.win = w = Window(self.config, str(self.project))
        self.windows.append(w)
        w.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        w.activateWindow = lambda: None  # an invisible window must not take the keyboard from whoever works on this PC
        w.show()
        self.wait(lambda: not w.fetching and not w.bus.callbacks)
        QTest.qWait(30)
        return w

    def activate_window(self):
        """Exercise real Qt focus changes and shortcuts without ever showing a desktop window."""
        w = self.win
        if QT.platformName() == "offscreen":
            w.hide()
            w.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, False)
            w.show()
            w.windowHandle().requestActivate()
            self.wait(w.isActiveWindow)
        return w

    def assert_focus(self, field):
        self.assertIs(self.win.focusWidget(), field)
        if QT.platformName() == "offscreen":
            self.assertIs(QT.focusWidget(), field)
            if field is not None:
                self.assertTrue(field.hasFocus())
                self.assertIs(QT.focusObject(), field)

    def wait(self, condition, timeout=16):
        end = time.monotonic()+timeout
        while not condition():
            QT.processEvents()
            time.sleep(.016)
            if self.errors:
                raise self.errors[0]
            if time.monotonic() > end:
                w = self.win
                self.fail(f"timeout {w.state}, {w.notice_label.text()}, {w.activity.log}")

    def mouse(self, widget, pos=None):
        w = self.win
        QT.processEvents()
        point = widget.mapTo(w, pos or widget.rect().center())
        hit = w.childAt(point)
        self.assertTrue(hit is widget or widget.isAncestorOf(hit))
        QTest.mouseClick(w.windowHandle(), Qt.MouseButton.LeftButton, pos=point)
        QT.processEvents()

    def choose(self, provider, model=None, effort=None):
        w = self.win
        w.composer.provider.populate(w.cfg, w.catalogs, (provider, model))
        w.refresh_efforts(restore=effort)

    def send(self, text, *, provider=None, model=None, effort=None):
        if provider or model or effort:
            self.choose(provider, model, effort)
        self.win.composer.editor.setPlainText(text)
        self.enter()

    def enter(self):
        """Send with the key the user chose."""
        editor = self.win.composer.editor
        QTest.keyClick(editor, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier if editor.key == "ctrl"
                       else Qt.KeyboardModifier.NoModifier)

    def escape(self):
        QTest.keyClick(self.win.chat.field, Qt.Key.Key_Escape)

    def drop(self, *files, data=None):
        """Drop files on the conversation. Like Qt, give the event to the first part there that takes drops."""
        if data is None:
            data = QMimeData()
            data.setUrls([QUrl.fromLocalFile(str(name)) for name in files])
        w = self.win
        target = w.childAt(w.chat.mapTo(w, w.chat.rect().center()))
        while not target.acceptDrops():
            target = target.parentWidget()
        at = QPointF(target.rect().center())
        copy, left, plain = Qt.DropAction.CopyAction, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
        for event in (QDragEnterEvent(at.toPoint(), copy, data, left, plain), QDropEvent(at, copy, data, left, plain)):
            event.ignore()
            QApplication.sendEvent(target, event)
            self.assertTrue(event.isAccepted())

    def assert_waits(self, item, waits=True):
        """A message that the AI doesn't have yet is faded. It says nothing about it in words."""
        self.assertEqual((item.waiting, item.view.faded, item.problem.isHidden()), (waits, waits, True))

    def connections(self, name="codex"):
        return [c for c in self.calls(name) if "connect" in c]

    def heard(self, name):
        """The rules this client goes by in its last conversation: those of its start or its last compaction, or told in between."""
        return re.sub("<deleted_instructions>.*</deleted_instructions>", "<deleted>", self.rules_told(name), flags=re.S)

    def rules_told(self, name):
        """The same with the instructions that it was asked to forget."""
        sid = self.turns(name)[-1]["sid"]
        for call in reversed(self.calls(name)):
            if call.get("sid") == sid and ("injected" in call or "snapshot" in call):
                return call["injected"][-1][1] if "injected" in call else call["snapshot"]
        return next(c["rules"] for c in reversed(self.connections(name)) if c["sid"] == sid) or ""

    def private_folder(self):
        """A chat from an earlier version keeps the result folder it was given then."""
        session = self.win.session
        session.journal.output = result_folder(session.cwd)
        session.pool.close()
        session.journal.links.clear()
        return Path(session.workdir)

    def assert_no_hint(self, chat=None):
        """Below the input there are only the selectors, whatever the chat is doing."""
        controls = (chat or self.win.chat).composer.controls
        self.assertEqual([x.text() for x in controls.findChildren(QLabel) if x.isVisibleTo(controls) and x.text()], [])

    def inline(self, kind):
        self.wait(lambda: isinstance(self.win.prompt, kind))
        card = self.win.prompt
        self.assertFalse(card.isWindow())
        self.assertTrue(card.isVisible())
        self.assertIs(card.window(), self.win)
        self.assertIsNone(QT.activeModalWidget())
        self.assertTrue(self.win.composer.isVisible())
        self.assertTrue(self.win.thread_view.isAncestorOf(card))
        return card

    def idle(self):
        self.wait(lambda: self.win.state == "idle" and not self.win.bus.callbacks)


class Desktop(DesktopFixture):
    def test_send_echoes_once_and_restores_draft_if_local_checks_fail(self):
        w = self.launch("codex")
        draft = "  기존 프로젝트 확인\n두 번째 줄  "
        with mock.patch.object(w.session, "prepare", side_effect=OSError("local check failed")):
            self.send(draft)
            self.assertEqual(w.thread_body.count(), 3)  # the message, the live status and the space below
            self.assertTrue(w.thread_area.isVisible())
            self.assertFalse(w.composer.editor.toPlainText())
            self.idle()
        self.assertEqual(w.thread_body.count(), 2)
        self.assertTrue(w.start.isVisible())
        self.assertEqual(w.composer.editor.toPlainText(), draft)
        self.assertFalse(self.turns())
        self.enter()
        self.idle()
        self.assertEqual(len(self.turns()), 1)
        self.assertEqual(w.thread_body.count(), 4)

    def test_empty_install_is_quiet(self):
        w = self.launch(language=None)
        self.assertFalse(self.config.exists())
        self.assertFalse(any(w.enabled(p) for p in PROVIDERS))
        self.assertEqual(self.calls(), [])
        self.assertTrue(w.start.isVisible())
        self.assertFalse(hasattr(w, "status_button"))
        self.assertIsNone(w.composer.provider.currentData())
        self.assert_no_hint()
        self.assertTrue(w.usage_button.isVisible())
        self.assertEqual(w.usage.heading.text(), "No services connected")
        self.assertEqual(w.composer.provider.currentText(), "Nexus")
        self.assertEqual(w.composer.effort.currentText(), "Effort · Auto")
        self.assertFalse(w.thread_area.isVisible())
        self.assertFalse(w.resume.isVisible())

    def test_toggle_service_model_roles_and_persist(self):
        w = self.launch()
        dlg = Settings(w)
        for page in range(len(dlg.tabs)):
            dlg.tabs[page].click()
            self.assertEqual(dlg.stack.currentIndex(), page)
        dlg.services["codex"][1].click()
        self.idle()
        self.assertTrue(w.enabled("codex"))
        self.assertTrue(w.states["codex"].ready)
        self.assertFalse(w.enabled("agy"))
        self.assertEqual({r["name"] for r in self.calls()}, {"codex"})
        dlg.go(AGENTS)
        for key, value in (("provider", "codex"), ("model", "gpt-top"), ("effort", "high")):
            combo = dlg.main_agent.boxes[key]
            combo.pick(value)
            combo.activated.emit(combo.currentIndex())
        owner = dlg.roles["review"][1].boxes["provider"]
        owner.pick("codex")
        owner.activated.emit(owner.currentIndex())
        dlg.setting("send_key", "ctrl")
        dlg.setting("theme", "dark")
        dlg.setting("timeout", 25)
        self.assertEqual(w.composer.editor.key, "ctrl")
        stored = ConfigStore(self.config).load()
        self.assertEqual(stored["main"], {"provider": "codex", "model": "gpt-top", "effort": "high"})
        self.assertEqual(stored["helpers"]["review"]["provider"], "codex")
        self.assertEqual(preferences(stored)["theme"], "dark")
        self.assertEqual(preferences(stored)["timeout"], 25)
        dlg.services["codex"][1].click()
        dlg.go(AGENTS)
        self.assertIn("꺼져", dlg.roles["review"][2].text())
        self.assertFalse(w.enabled("codex"))
        dlg.deleteLater()

    def test_send_starts_file_task_without_a_preview(self):
        w = self.launch("claude")
        w.resize(1500, 900)
        with mock.patch.object(QDialog, "exec", side_effect=AssertionError("unexpected dialog")):
            self.send("코드 구현해 줘")
            self.idle()
        self.assertNotIn("Ctrl+J", [key.key().toString() for key in w.keys])
        self.assertIsNone(w.prompt)
        self.assertEqual(w.composer.editor.toPlainText(), "")
        self.assertEqual(len(self.turns()), 1)
        self.assertTrue(w.thread_area.isVisible())
        ConfigStore(self.config).update(lambda d: edit_preferences(d, show_activity=True))
        w.cfg = w.store.load()
        self.send("한 번 더")
        self.idle()
        self.assertFalse(hasattr(w, "panel"))  # the legacy preference cannot bring it back

    def test_question_runs_immediately_even_with_legacy_confirmation_setting(self):
        w = self.launch("claude")
        w.save(lambda d: edit_preferences(d, confirm_read=True))
        with mock.patch.object(QDialog, "exec", side_effect=AssertionError("unexpected dialog")):
            self.send("한 문장으로 설명해 줘")
            self.idle()
        self.assertEqual(len(self.turns()), 1)
        self.assertIn("신규 입력 30 · 캐시 읽기 90 (75.0%)", w.activity.report())
        self.assertTrue(w.activity.summary.startswith("작업 완료"))
        self.assertGreater(w.thread_area.height(), 360)
        self.assertEqual(w.entries[0]["title"], "한 문장으로 설명해 줘")

    def test_api_login_is_rejected(self):
        self.state(codex={"auth": "api"})
        w = self.launch("codex")
        self.assertFalse(w.states["codex"].ready)
        self.send("오늘 할 일 정리")
        self.idle()
        self.assertEqual(self.turns(), [])
        self.assertIn("API 키", w.chat.stopped_reason)
        self.assertNotIn("abcdefghijk", w.chat.stopped_reason + w.activity.log)
        self.assertEqual(self.connections(), [])

    def test_subscription_login_uses_external_cli(self):
        w = self.launch("claude")
        with mock.patch("nexus_desktop.window.subprocess.Popen") as process:
            process.return_value.poll.return_value = None
            w.login("claude")
            args, options = process.call_args
            self.assertEqual(args[0][-3:], ["auth", "login", "--claudeai"])
            self.assertFalse(options["shell"])
            self.assertNotIn("OPENAI_API_KEY", options["env"])
            self.assertIn("claude", w.login_procs)
        process.return_value.poll.return_value = 0
        w.follow_logins()
        self.idle()
        self.assertFalse(w.login_procs)

    def test_hot_session_encrypted_history_and_cold_resume(self):
        w = self.launch("claude")
        self.send("오프라인 테스트 메시지 백두산")
        self.idle()
        self.send("다시 한 줄로")
        self.idle()
        self.assertEqual(len(w.entries), 1)
        self.assertEqual(len(self.turns()), 2)
        self.assertEqual(self.turns()[0]["pid"], self.turns()[1]["pid"])
        self.assertEqual(w.session.journal.rounds, 2)
        if os.name == "nt":
            self.assertNotIn("백두산".encode(), w.session.journal.db.read_bytes())
        w.save(lambda cfg: edit_preferences(cfg, restore=True))
        w.close()
        w.bus.lane.shutdown(wait=True)
        w = self.launch()
        self.assertEqual(len(self.turns()), 2)
        self.assertEqual(w.active_id, w.entries[0]["id"])
        self.assertEqual(len(w.thread_view.findChildren(TextView)), 4)
        self.send("이어서 질문")
        self.idle()
        self.assertEqual(len(self.turns()), 3)
        self.assertNotEqual(self.turns()[1]["pid"], self.turns()[2]["pid"])
        self.assertEqual(self.turns()[1]["sid"], self.turns()[2]["sid"])
        self.assertEqual(w.session.journal.rounds, 3)
        self.assertEqual(len(Archive.read(w.session)[0]), 3)
        w.search.setText("없는단어")
        self.assertEqual(w.recents.count(), 0)
        w.search.clear()
        self.assertEqual(w.recents.count(), 1)
        w.new()
        self.idle()
        self.assertIsNone(w.active_id)
        self.assertTrue(w.start.isVisible())
        self.assertEqual(len(w.entries), 1)

    def test_lost_connection_mid_task_uncertain_no_replay_without_approval(self):
        self.state(claude={"mode": "noend", "text": ""})
        w = self.launch("claude")
        self.send("중단할 작업")
        self.idle()
        sid = w.active_id
        w.close()
        self.wait(lambda: w.bus.closed)
        w.bus.lane.shutdown(wait=True)
        w = self.launch()
        w.restore(sid)
        self.idle()
        self.assertFalse(w.progress.isVisible())
        self.assertTrue(w.composer.editor.isEnabled())
        self.assertTrue(w.chat.isAncestorOf(w.resume))
        self.assertTrue(w.resume.isVisible())
        self.assertEqual(w.session.journal.state, "uncertain")
        self.assertEqual(len(self.turns()), 1)
        w.resume.click()
        self.inline(RetryPrompt).no.click()
        self.idle()
        self.assertEqual(len(self.turns()), 1)
        self.state(claude={})
        w.resume.click()
        self.inline(RetryPrompt).yes.click()
        self.idle()
        self.assertEqual(w.session.journal.state, "done")
        self.assertFalse(w.resume.isVisible())
        self.assertEqual(len(self.turns()), 2)

    def test_disabled_full_history_uses_only_cli_checkpoint(self):
        w = self.launch("agy")
        w.save(lambda d: edit_preferences(d, history=False))
        self.send("간단한 질문")
        self.idle()
        self.assertEqual(w.session.journal.state, "done")
        with w.session.journal.connect() as db:
            self.assertFalse(Archive.exists(db))
        answer = Archive.read(w.session)[0][0]["answers"][0]
        self.assertEqual(answer["role"], "저장된 요약")
        self.assertIn("agy", answer["text"])

    def test_switch_folder_and_reopen_own_sessions(self):
        second = self.tmp / "다른 프로젝트"
        second.mkdir()
        w = self.launch("codex")
        self.send("저장될 요청")
        self.idle()
        w.new(folder=str(second))
        self.idle()
        self.assertEqual(w.entries, [])
        self.assertFalse(w.session.history)
        self.assertEqual(preferences(w.cfg)["folder"], str(second.resolve()))
        w.new(folder=str(self.project))
        self.idle()
        self.assertEqual(len(w.entries), 1)
        self.assertEqual(len(self.turns()), 1)

    def test_input_shortcuts_and_ime(self):
        editor = Editor()
        editor.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        editor.show()
        sent = []
        editor.submitted.connect(lambda: sent.append(editor.toPlainText()))
        editor.setPlainText("한글")
        QTest.keyClick(editor, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
        self.assertEqual(sent, [])
        QTest.keyClick(editor, Qt.Key.Key_Return)
        self.assertEqual(len(sent), 1)
        editor.key = "ctrl"
        QTest.keyClick(editor, Qt.Key.Key_Return)
        self.assertEqual(len(sent), 1)
        QTest.keyClick(editor, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(len(sent), 2)
        editor.composing = True
        QTest.keyClick(editor, Qt.Key.Key_Return)
        self.assertEqual(len(sent), 2)
        editor.close()

    def test_small_layout_and_theme(self):
        w = self.launch(*PROVIDERS)
        w.resize(935, 630)
        QT.processEvents()
        self.assertTrue(w.nav.isVisible())
        self.assertLess(w.composer.width(), w.width() - w.nav.width())
        w.usage.reveal()
        QT.processEvents()
        for tile in w.usage.cards.values():
            self.assertTrue(tile.isVisible())
            self.assertGreater(tile.width(), 160)
        w.usage.hide()
        self.assertTrue(w.composer.editor.isVisible())
        w.append_message({"text": "답변 **확인**"})
        for key in ("dark", "light", "system"):
            w.save(lambda d: edit_preferences(d, theme=key))
            QT.processEvents()
            self.assertTrue(w.thread_area.isVisible())
            self.assertGreater(w.thread_area.height(), 290)
            self.assertTrue(w.grab().width() >= w.width())


    def test_detailed_usage_and_unknown_usage(self):
        from nexus_desktop.details import Details
        w = self.launch()
        reply = {"role": "구현", "provider": "claude", "elapsed": 2.13, "model": "opus", "effort": "high",
                 "usage": {"input": 10, "cached": 60, "write": 30, "output": 5},
                 "files": ["index.html"], "denials": ["Shell"]}
        w.activity.count(reply)
        dlg = Details(w, reply, w.session.cwd)
        self.assertEqual(dlg.values["전체 입력"], "100")
        self.assertEqual(dlg.values["신규 입력"], "40")
        self.assertEqual(dlg.values["신규 입력 중 캐시 쓰기"], "30")
        self.assertEqual(dlg.values["캐시 읽기 비율"], "60.0%")
        self.assertEqual(dlg.values["출력"], "5")
        dlg.deleteLater()
        w.activity.count({"provider": "agy", "usage": {}})
        self.assertIn("일부 정보 없음", w.activity.report())
        self.assertIn("↑ 100 · ↓ 5 토큰 · 신규 입력 40 · 캐시 읽기 60 (60.0%)", w.activity.report())
        w.activity.reset()
        self.assertEqual(w.activity.tokens, "")

    def test_failure_to_save_setting_reverts_controls(self):
        from nexus_desktop.visuals import Switch
        from nexus_terminal.config import ConfigError
        w = self.launch()
        dlg = Settings(w)
        flag = next(s for s in dlg.findChildren(Switch) if s.accessibleName()=="앱에서 전체 대화 보관")
        self.assertTrue(flag.isChecked())
        with mock.patch.object(w.store, "update", side_effect=ConfigError("권한 없음")):
            flag.click()
            self.assertTrue(flag.isChecked())
            dlg.services["agy"][1].click()
            self.assertFalse(dlg.services["agy"][1].isChecked())
            self.assertFalse(w.enabled("agy"))
        self.assertEqual(self.calls(), [])
        dlg.deleteLater()

    def test_settings_switches_do_not_enable_other_services(self):
        w = self.launch()
        settings = Settings(w)
        for p in PROVIDERS:
            settings.services[p][1].click()
            self.idle()
            self.assertTrue(w.enabled(p))
            self.assertTrue(w.states[p].ready)
            self.assertEqual([name for name in PROVIDERS if w.enabled(name)], [p])
            self.assertFalse(w.usage.cards[p].isHidden())
            settings.services[p][1].click()
            self.idle()
            self.assertFalse(w.enabled(p))
            self.assertTrue(w.usage.cards[p].isHidden())
            self.assertNotIn(p, w.states)
            self.assertNotIn(p, w.catalogs)
        self.assertFalse(self.turns())
        settings.deleteLater()

    def test_restrict_input_size_and_attachment_scope(self):
        w = self.launch()
        src = self.project / "경로.txt"
        src.write_text("원문은 입력되지 않음", encoding="utf8")
        self.drop(src, self.bin / "agy.py")  # the second one lies outside the work folder
        self.assertEqual(w.composer.editor.toPlainText(), f'"{src}" "{self.bin / "agy.py"}" ')
        w.resize(935, 630)
        w.composer.editor.setPlainText("긴 입력\n"*55)
        w.tell("연결 오류. " * 170)
        QTest.qWait(75)
        self.assertLess(w.composer.geometry().bottom(), w.height())
        self.assertGreater(w.composer.editor.verticalScrollBar().maximum(), 0)

    def test_unavailable_main_agent_is_never_replaced(self):
        w = self.launch("codex")
        w.save(lambda d: team.set_main(d, provider="claude"))
        self.send("코드 작업")
        self.idle()
        self.assertIn("Claude",w.notice_label.text())
        self.assertFalse(self.turns())
        self.assertIsNone(w.prompt)
        self.assertEqual(w.composer.editor.toPlainText(),"코드 작업")

    def test_a_chat_from_a_narrower_client_continues_with_its_context(self):
        self.assertEqual(self.cli("enable", "claude")[0], 0)
        self.assertEqual(self.cli("run", "한 문장으로 답변해 줘")[0], 0)
        w = self.launch()
        self.assertEqual(len(w.entries), 1)
        w.restore(w.entries[0]["id"])
        self.idle()
        self.assertEqual(w.session.journal.rounds, 1)
        self.assertEqual(len(self.turns()), 1)
        self.send("다음 질문")
        self.idle()
        # A client session with narrower settings is not reused. The app starts its own and passes the context on.
        self.assertNotEqual(self.turns()[0]["sid"], self.turns()[1]["sid"])
        self.assertIn("한 문장으로 답변해 줘", self.turns()[1]["prompt"])
        self.assertTrue(self.turns()[1]["prompt"].endswith("다음 질문"))
        self.assertEqual(w.session.journal.rounds, 2)
