"""Only local commands can run. A client command never changes a task or its queue."""
from copy import copy
from itertools import product
from unicodedata import normalize
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from nexus_desktop.commands import COMMANDS
from nexus_desktop.engine import edit_preferences
from nexus_desktop.permission_ui import RetryPrompt
from nexus_desktop.tests.test_desktop import DesktopFixture, QT
from nexus_desktop.tests.test_editor import select
from nexus_desktop.tests.test_question_flow import STAGE, question
from nexus_terminal.textutil import trim_message

K, M = Qt.Key, Qt.KeyboardModifier


class CommandBoundary(DesktopFixture):
    def test_first_word_controls_submission_not_paths_or_quoted_commands(self):
        w = self.launch("agy")
        self.activate_window()
        self.enterContext(patch.object(w, "open_permissions"))
        self.enterContext(patch.object(w, "compact"))
        e = w.composer.editor
        ordinary = ("/api/users make this", "/etc/hosts", "/index.html", "//", "/* code */", "/ ",
                    "/ permissions", "/ compact", "/ p", "/ m", "/ model은 뭐야?",
                    "/compact은 뭐야?", "explain /model", "/model은 뭐야?", "/model/file", "Hello\n/clear", "/memberList.do에서 오류",
                    "/a.txt", "/clear?", "/리뷰?", "/사진/2024 정리해줘", "/리뷰？", "/x+y", "/›",
                    "/permissions가 안 열려", normalize("NFD", "/compact은 뭐야?"),
                    normalize("NFD", "/PERMISSIONS가 안 열려"))
        blocked = ("/clear", " \n\n  /ReVIEW this file", "/clear\nKeep this", "/effort\thigh",
                   "/MODEL sonnet", "/ model sonnet", "/ MODEL\nmore", "/9_-:A", "/plugin:review-file_2", "/new", "/reset", "/compactor",
                   "/permissions abc", "/permissioins\nabc", "/com", " /p", "\t/cleaR\u00a0now",
                   "/리뷰", "/리뷰 해줘", "/추론 높게", "/요약", normalize("NFD", " \n /리뷰 하나"),
                   "/리뷰_2:다시-보기", "/レビュー", "/проверка", "/١:تقرير",
                   "/pr리뷰", "/test실행", "/clear가 안돼", "/model\nmore", "/révision", "/permiſſions",
                   normalize("NFD", "/pr리뷰 하나"), "/compact2은", "/permissions_가", "/compactx은",
                   "/समीक्षा", "/รีวิว", normalize("NFD", "/café"), "/123", "/--_9:", "/---", "/한\u200d글",
                   "/⭐", "/∞", " \ufeff/clear", " \n \ufeff \t/รีวิว check", "/compact /review page",
                   "/compact /permissions", "/compact /compact", "/COMPACT\n\ufeff /123")
        for text in (*ordinary, *blocked):
            with self.subTest(text=text), patch.object(w, "launch") as launch, patch.object(w, "run_command") as run:
                e.setPlainText(text)
                if text in ("/com", " /p"):
                    QTest.keyClick(w.windowHandle(), K.Key_Escape)  # decline the menu completion
                QTest.keyClick(w.windowHandle(), K.Key_Return)
                run.assert_not_called()
                if text in ordinary:
                    launch.assert_called_once_with(w.chat, trim_message(text))
                else:
                    launch.assert_not_called()
                    self.assertEqual(e.toPlainText(), text)
                    self.assertTrue(w.notice.isVisible())
        for cmd in COMMANDS:
            for word in (cmd.name, *cmd.aliases):
                with patch.object(w, "run_command") as run:
                    e.setPlainText("\n  \ufeff " + word.upper() + "\n")
                    QTest.keyClick(w.windowHandle(), K.Key_Return)
                    run.assert_called_once_with(cmd.name)

    def test_command_keeps_caret_queued_words_task_and_question(self):
        w = self.launch("codex")
        page = w.chat
        page.show_chat(True)
        for key, language in product(("enter", "ctrl"), ("en", "ko")):
            w.save(lambda d: edit_preferences(d, send_key=key, language=language))
            for state in ("idle", "planning", "queued", "running", "question", "approval", "compact", "adding"):
                page.compacting = state == "compact"
                page.set_state(state if state in ("idle", "planning", "queued") else "running")
                page.accept = state in ("running", "adding")
                if state == "question":
                    page.handle("inquiry", question("other"))
                    page.choices.editor.insertPlainText("/model sonnet")
                if state == "approval":
                    page.present(RetryPrompt(page, STAGE), lambda result: None)
                if state == "adding":
                    page.messages.storing = "First"
                try:
                    for waiting in ("", "Already waiting") if state != "idle" else ("",):
                        page.messages.waiting = waiting
                        page.refresh_controls()
                        methods = ["enter", "ctrl"] if key == "enter" else ["ctrl"]
                        if state == "idle":
                            methods.append("button")
                        for method in methods:
                            with self.subTest(state=state, key=key, language=language, waiting=waiting, method=method):
                                self.reject(page, method, language)
                    if page.inquiry:
                        t = page.inquiry
                        page.choices.send.click()
                        self.assertEqual(t.answer, ["/model sonnet"])
                finally:
                    page.messages.waiting = page.messages.storing = ""
                    page.end_inquiry()
                    if page.prompt:
                        page.prompt.reject()
                    page.set_state("idle")
        self.assertFalse(w.active_id or self.turns())

    def reject(self, page, method, language):
        e = page.composer.editor
        text = "\n  /RevIew this\n  keep spaces  "
        e.setPlainText(text)
        e.setFocus()
        select(e, 9, 4)
        page.tell()
        before = copy(page.messages)
        with patch.object(page, "stop") as stop, patch.object(page, "add") as add, \
                patch.object(page.host, "launch") as launch:
            if method == "button":
                page.composer.send.click()
            else:
                QTest.keyClick(e, K.Key_Return, M.ControlModifier if method == "ctrl" else M.NoModifier)
            launch.assert_not_called()
            add.assert_not_called()
            stop.assert_not_called()
        self.assertEqual(e.toPlainText(), text)
        self.assertEqual((e.textCursor().anchor(), e.textCursor().position()), (9, 4))
        self.assertEqual(page.messages, before)
        self.assertEqual(page.waiting.text if page.waiting else "", before.waiting)
        notice = page.notice_label.text()
        for cmd in COMMANDS:
            self.assertIn(cmd.name, notice)
        self.assertEqual("명령" in notice, language == "ko")

    def test_typing_a_command_does_not_start_a_client_but_rephrasing_does(self):
        w = self.launch("codex", language="en")
        e = w.composer.editor
        for letter in "/review the code":
            QTest.keyClicks(e, letter)
            QT.processEvents()
        self.assertIsNone(w.session.checking)
        w.composer.send.click()
        self.assertTrue(w.notice.isVisible())
        self.assertFalse(w.active_id or w.session.pool.hot)
        QTest.keyClick(e, K.Key_Home)
        QTest.keyClicks(e, "Explain ")
        self.wait(lambda: w.session.pool.hot)
        QTest.keyClick(e, K.Key_Return)
        self.idle()
        self.assertFalse(w.notice.isVisible())
        self.assertIn("Explain /review the code", self.turns()[-1]["prompt"])

    def test_retry_after_reopening_an_old_client_command(self):
        self.retry_blocked("codex", "/review this file")

    def test_retry_of_the_follow_up_to_an_old_compact_cannot_run_a_command(self):
        self.retry_blocked("agy", "/permissions")

    def retry_blocked(self, provider, text):
        self.state(**{provider: {"mode": "quota"}})
        w = self.launch(provider)
        # An older window handed this directly to the planner.
        w.chat.plan_and_run(text, {"provider": provider})
        self.idle()
        sid = w.active_id
        w.close()
        self.wait(lambda: w.bus.closed)
        w = self.launch()
        self.activate_window()
        w.restore(sid)
        self.idle()
        w.resize(1220, 840)
        self.assertTrue(w.session.retryable)
        before = w.session.journal.rev
        QTest.keyClicks(w.composer.editor, "Keep drafting")
        with patch.object(w.chat, "plan_and_run") as plan:
            self.mouse(w.chat.resume)
            plan.assert_not_called()
        self.assertIn("/compact", w.notice_label.text())
        self.assertEqual(w.composer.editor.toPlainText(), "Keep drafting")
        self.assertEqual(w.session.journal.rev, before)
        self.assertTrue(w.session.retryable)
        self.assertEqual(len(self.turns()), 1)
