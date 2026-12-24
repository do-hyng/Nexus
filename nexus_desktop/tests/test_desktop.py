"""Qt + offline CLI fixtures. No networking, credentials, real projects or model usage."""
from __future__ import annotations

import os
import sys
import time
from unittest import mock

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from nexus_terminal.config import ConfigStore, PROVIDERS
from nexus_terminal import planner
from nexus_terminal.tests.test_nexus_terminal import Base
from nexus_desktop.engine import Archive, preferences, edit_preferences
from nexus_desktop.settings import Settings
from nexus_desktop.visuals import apply_style
from nexus_desktop.widgets import Editor, RequestOptions, TextView
from nexus_desktop.permission_ui import RetryPrompt
from nexus_desktop.window import Window

QT = QApplication.instance() or QApplication([])
QT.setQuitOnLastWindowClosed(False)


class DesktopFixture(Base):
    def setUp(self):
        super().setUp()
        self.errors = []
        self.windows = []
        self.enterContext(mock.patch.dict(os.environ, self.env))
        self.enterContext(mock.patch.object(sys, "excepthook", lambda k, v, tb: self.errors.append(v)))
        self.dialog = self.enterContext(mock.patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes))
        self.enterContext(mock.patch.object(QMessageBox, "warning", return_value=QMessageBox.StandardButton.Ok))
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
            win.bus.lane.shutdown(wait=True)
            win.bus.info.shutdown(wait=True)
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
        w.usage.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        w.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        w.show()
        self.wait(lambda: not w.fetching and not w.bus.callbacks)
        QTest.qWait(30)
        return w

    def wait(self, condition, timeout=16):
        end = time.monotonic()+timeout
        while not condition():
            QT.processEvents()
            time.sleep(.016)
            if self.errors:
                raise self.errors[0]
            if time.monotonic() > end:
                w = self.win
                self.fail(f"timeout {w.state}, {w.notice_label.text()}, {w.activity.logs.toPlainText()}")

    def send(self, text, kind=None, **deliberate):
        w = self.win
        w.overrides = deliberate
        if kind:
            w.overrides["kind"] = kind
        w.composer.editor.setPlainText(text)
        w.composer.send.click()

    def inline(self, kind):
        self.wait(lambda: isinstance(self.win.prompt, kind))
        card = self.win.prompt
        self.assertFalse(card.isWindow())
        self.assertTrue(card.isVisible())
        self.assertIs(card.window(), self.win)
        self.assertIsNone(QT.activeModalWidget())
        self.assertTrue(self.win.composer.isVisible())
        self.assertTrue(self.win.thread_view.isAncestorOf(card))
        self.assertFalse(self.win.composer.send.isEnabled())
        return card

    def idle(self):
        self.wait(lambda: self.win.state == "idle" and not self.win.bus.callbacks)


class Desktop(DesktopFixture):
    def test_send_echoes_once_and_restores_draft_if_local_checks_fail(self):
        w = self.launch("codex")
        draft = "  기존 프로젝트 확인\n두 번째 줄  "
        with mock.patch.object(w.session, "prepare", side_effect=OSError("local check failed")):
            self.send(draft, "question")
            self.assertEqual(w.thread_body.count(), 2)
            self.assertTrue(w.thread_area.isVisible())
            self.assertFalse(w.composer.editor.toPlainText())
            self.idle()
        self.assertEqual(w.thread_body.count(), 1)
        self.assertTrue(w.start.isVisible())
        self.assertEqual(w.composer.editor.toPlainText(), draft)
        self.assertEqual(w.overrides.get("kind"), "question")
        self.assertFalse(self.turns())
        w.composer.send.click()
        self.idle()
        self.assertEqual(len(self.turns()), 1)
        self.assertEqual(w.thread_body.count(), 3)

    def test_empty_install_is_quiet(self):
        w = self.launch(language=None)
        self.assertFalse(self.config.exists())
        self.assertFalse(any(w.enabled(p) for p in PROVIDERS))
        self.assertEqual(self.calls(), [])
        self.assertTrue(w.start.isVisible())
        self.assertFalse(w.activity.isVisible())
        self.assertIsNone(w.composer.provider.currentData())
        self.assertFalse(w.hint.isVisible())
        self.assertTrue(w.usage_button.isVisible())
        self.assertEqual(w.usage.heading.text(), "No services connected")
        self.assertEqual(w.composer.provider.currentText(), "Model · Auto")
        self.assertEqual(w.composer.effort.currentText(), "Effort · Auto")
        self.assertFalse(w.thread_area.isVisible())
        self.assertFalse(w.resume.isVisible())

    def test_toggle_service_model_roles_and_persist(self):
        w = self.launch()
        dlg = Settings(w)
        for page in range(7):
            dlg.tabs[page].click()
            self.assertEqual(dlg.stack.currentIndex(), page)
        dlg.services["codex"][1].click()
        self.idle()
        self.assertTrue(w.enabled("codex"))
        self.assertTrue(w.states["codex"].ready)
        self.assertFalse(w.enabled("agy"))
        self.assertEqual({r["name"] for r in self.calls()}, {"codex"})
        _, model, effort, *_ = dlg.models["codex"]
        for combo, value in ((model, "gpt-top"), (effort, "high")):
            combo.pick(value)
            combo.activated.emit(combo.currentIndex())
        dlg.go(2)
        owner = dlg.roles["review"][0]
        owner.pick("codex")
        owner.activated.emit(owner.currentIndex())
        dlg.setting("send_key", "ctrl")
        dlg.setting("theme", "dark")
        dlg.setting("timeout", 25)
        self.assertEqual(w.composer.editor.key, "ctrl")
        stored = ConfigStore(self.config).load()
        self.assertEqual(stored["providers"]["codex"], {"enabled": True, "model": "gpt-top", "effort": "high"})
        self.assertEqual(stored["roles"]["review"], "codex")
        self.assertEqual(preferences(stored)["theme"], "dark")
        self.assertEqual(preferences(stored)["timeout"], 25)
        dlg.services["codex"][1].click()
        dlg.go(2)
        self.assertIn("꺼져", dlg.roles["review"][1].text())
        dlg.clear_roles()
        self.assertIsNone(w.cfg["roles"]["review"])
        self.assertFalse(w.enabled("codex"))
        dlg.deleteLater()

    def test_send_starts_file_task_without_a_preview(self):
        w = self.launch("claude")
        self.assertEqual(w.composer.add.property("symbol"), "plus")
        self.assertNotIn("계획", w.composer.send.toolTip())
        with mock.patch.object(QDialog, "exec", side_effect=AssertionError("unexpected dialog")):
            self.send("코드 구현해 줘", "code", difficulty="easy")
            self.idle()
        self.assertIsNone(w.prompt)
        self.assertEqual(w.composer.editor.toPlainText(), "")
        self.assertEqual(len(self.turns()), 1)
        self.assertTrue(w.thread_area.isVisible())

    def test_question_runs_immediately_even_with_legacy_confirmation_setting(self):
        w = self.launch("claude")
        w.save(lambda d: edit_preferences(d, confirm_read=True))
        with mock.patch.object(QDialog, "exec", side_effect=AssertionError("unexpected dialog")):
            self.send("한 문장으로 설명해 줘", "question")
            self.idle()
        self.assertEqual(len(self.turns()), 1)
        self.assertEqual(w.activity.counts[0].text(), "30")
        self.assertEqual(w.activity.counts[1].text(), "90")
        self.assertEqual(w.activity.counts[3].text(), "75.0%")
        self.assertTrue(w.activity.phase.text().startswith("작업 완료"))
        self.assertGreater(w.thread_area.height(), 360)
        self.assertEqual(w.entries[0]["title"], "한 문장으로 설명해 줘")

    def test_api_login_is_rejected(self):
        self.state(codex={"auth": "api"})
        w = self.launch("codex")
        self.assertFalse(w.states["codex"].ready)
        self.send("오늘 할 일 정리", "question")
        self.idle()
        self.assertEqual(self.turns(), [])
        self.assertFalse(w.notice.isHidden())
        self.assertNotIn("abcdefghijk", w.notice_label.text())
        self.assertIn("오늘", w.composer.editor.toPlainText())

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

    def test_review_repair_recheck(self):
        self.state(codex={"verdict": "CHANGES", "final": "PASS", "text": "빈 입력 문제"})
        w = self.launch("codex", "claude", "agy")
        self.send("복잡한 로그인 기능 만들어줘", "code", difficulty="hard")
        self.idle()
        self.assertEqual([r["name"] for r in self.turns()], ["claude", "codex", "claude", "codex"])
        self.assertIn("빈 입력 문제", self.turns("claude")[-1]["prompt"])
        self.assertEqual(w.session.journal.state, "done")
        self.assertEqual(len(w.activity.answers), 4)
        self.assertFalse(w.resume.isVisible())
        self.assertIsNone(w.prompt)


    def test_two_additions_writer_then_review_redirect(self):
        self.state(claude={"delay": 1.25}, codex={"delay": 1.45})
        w = self.launch("claude", "codex")
        self.send("코드 구현", "code", difficulty="hard")
        self.wait(lambda: w.accept and self.turns("claude"))
        self.send("한글 버튼도 넣어줘")
        self.wait(lambda: not w.adding and any("addition" in r for r in self.calls("claude")))
        self.wait(lambda: w.accept and self.turns("codex"))
        self.send("색상도 바꿔줘")
        self.idle()
        self.assertEqual(w.session.journal.state, "done")
        self.assertIn("한글 버튼", next(r["addition"] for r in self.calls("claude") if "addition" in r))
        turns = [r["name"] for r in self.turns()]
        self.assertEqual(turns, ["claude", "codex", "claude", "codex"])
        self.assertIn("색상도", self.turns("claude")[1]["prompt"])
        self.assertNotIn("색상도", self.turns("codex")[0]["prompt"])
        self.assertIn("색상도", self.turns("codex")[1]["prompt"])
        self.assertIn("다시 검토", w.activity.logs.toPlainText())
        self.assertFalse(w.adding)

    def test_hot_session_encrypted_history_and_cold_resume(self):
        w = self.launch("claude")
        self.send("오프라인 테스트 메시지 백두산", "question")
        self.idle()
        self.send("다시 한 줄로", "question")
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
        self.send("이어서 질문", "question")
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

    def test_close_mid_task_uncertain_no_replay_without_approval(self):
        self.state(claude={"mode": "hang"})
        w = self.launch("claude")
        self.send("중단할 작업", "code", difficulty="easy")
        self.wait(lambda: w.accept and self.turns())
        sid = w.active_id
        w.close()
        self.wait(lambda: w.bus.closed)
        w.bus.lane.shutdown(wait=True)
        w = self.launch()
        w.restore(sid)
        self.idle()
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
        self.send("간단한 질문", "question")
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
        self.send("저장될 요청", "question")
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

    def test_one_request_override_and_stored_roles(self):
        w = self.launch("codex", "claude", "agy")
        w.save(lambda d: d["roles"].update(question="agy"))
        w.composer.provider.pick("codex")
        option = RequestOptions(w)
        option.prefs["model"].pick("gpt-top")
        option.prefs["effort"].pick("high")
        self.send("직접 고른 답변자", "question", **option.values())
        option.deleteLater()
        self.idle()
        self.assertEqual(w.activity.answers[0]["model"], "gpt-top")
        self.assertEqual(w.activity.answers[0]["effort"], "high")
        self.assertEqual(w.composer.provider.choice(), ("codex", None))
        self.assertFalse(w.overrides)
        w.composer.provider.pick(None)
        self.send("기본 역할로 복귀", "question")
        self.idle()
        self.assertEqual([t["name"] for t in self.turns()], ["codex", "agy"])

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
        w.panel(True)
        QT.processEvents()
        self.assertTrue(w.nav.isHidden())
        self.assertTrue(w.activity.isVisible())
        self.assertLess(w.composer.width(), w.width() - w.activity.width())
        w.usage_button.click()
        QT.processEvents()
        for tile in w.usage.cards.values():
            self.assertTrue(tile.isVisible())
            self.assertGreater(tile.width(), 160)
        w.usage.close()
        self.assertTrue(w.composer.add.isVisible())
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
        self.assertIn("보고된 단계만", w.activity.caption.text())
        self.assertEqual([x.text() for x in w.activity.counts], ["40", "60", "5", "60.0%"])
        w.activity.reset()
        self.assertEqual([x.text() for x in w.activity.counts], ["—"]*4)

    def test_request_can_override_a_single_role(self):
        w = self.launch("codex", "agy")
        w.save(lambda d: d["roles"].update(question="agy"))
        opt = RequestOptions(w)
        opt.roles["question"].pick("codex")
        self.assertEqual(opt.values(), {"assign": {"question": "codex"}})
        self.send("이번에만 답변", "question", **opt.values())
        self.idle()
        self.assertEqual([t["name"] for t in self.turns()], ["codex"])
        self.assertEqual(w.cfg["roles"]["question"], "agy")
        opt.roles["question"].pick(None)
        self.assertEqual(opt.values(), {"assign": {"question": None}})
        opt.deleteLater()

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
        with mock.patch("nexus_desktop.workspace.QFileDialog.getOpenFileNames", return_value=([str(src)], "")):
            w.attach()
        self.assertIn(src.name, w.composer.editor.toPlainText())
        self.assertNotIn("원문은", w.composer.editor.toPlainText())
        with mock.patch("nexus_desktop.workspace.QFileDialog.getOpenFileNames", return_value=([str(self.bin/"agy.py")], "")):
            w.attach()
        self.assertNotIn("agy.py", w.composer.editor.toPlainText())
        self.assertIn("작업 폴더", w.notice_label.text())
        w.resize(935, 630)
        w.composer.editor.setPlainText("긴 입력\n"*55)
        w.tell("연결 오류. " * 170)
        QTest.qWait(75)
        self.assertLess(w.composer.editor.geometry().bottom(), w.composer.send.geometry().top())
        self.assertLess(w.composer.geometry().bottom(), w.height())
        self.assertGreater(w.composer.editor.verticalScrollBar().maximum(), 0)

    def test_unavailable_manual_role_is_never_reassigned(self):
        w = self.launch("codex")
        w.save(lambda d: d["roles"].update(code="claude"))
        self.send("코드 작업", "code", difficulty="normal")
        self.idle()
        self.assertIn("Claude",w.notice_label.text())
        self.assertFalse(self.turns())
        self.assertIsNone(w.prompt)
        self.assertEqual(w.composer.editor.toPlainText(),"코드 작업")

    def test_open_terminal_checkpoint_and_reuse_same_context(self):
        self.assertEqual(self.cli("enable", "claude")[0], 0)
        self.assertEqual(self.cli("run", "한 문장으로 답변해 줘", "--type", "question", "--yes")[0], 0)
        w = self.launch()
        self.assertEqual(len(w.entries), 1)
        w.restore(w.entries[0]["id"])
        self.idle()
        self.assertEqual(w.session.journal.rounds, 1)
        self.assertEqual(len(self.turns()), 1)
        self.send("다음 질문", "question")
        self.idle()
        self.assertEqual(self.turns()[0]["sid"], self.turns()[1]["sid"])
        self.assertEqual(w.session.journal.rounds, 2)
