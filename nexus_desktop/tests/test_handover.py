"""One chat, three main AIs: whoever takes over has to know what happened."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel

from nexus_desktop import handover
from nexus_desktop.engine import Archive, edit_preferences
from nexus_desktop.outputs import _legacy_candidates
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_desktop.tests.test_helpers import CODE
from nexus_desktop.widgets import TextView
from nexus_terminal import app
from nexus_terminal.config import PROVIDERS, ConfigError
from nexus_terminal.sessions import Journal


class Recap(unittest.TestCase):
    def test_the_newest_turns_keep_their_detail_and_the_size_is_bounded(self):
        turns = [{"request": f"요청 {n} " + "가" * 5000, "answers": [{"provider": "codex", "text": f"답 {n} " + "나" * 9000}]}
                 for n in range(60)]
        text = handover.recap(turns, 80)
        self.assertLess(len(text), handover.BUDGET + 9000)
        self.assertIn("요청 59 ", text)
        self.assertLess(text.index("요청 55 "), text.index("요청 59 "))
        kept = text.count("User: ")
        self.assertGreater(kept, 8)
        self.assertIn(f"{80 - kept} older turns left out", text)
        self.assertEqual(handover.recap([], 0), "")

    def test_a_cut_off_turn_says_how_far_it_came(self):
        plan = {"id": "p", "kind": "plan", "items": [["done", "구조 잡기"], ["active", "화면 만들기"], ["pending", "테스트"]]}
        turn = {"request": "페이지 만들어줘", "answers": [], "stopped": True, "provider": "codex", "stop_reason": "사용량 한도",
                "files": ["index.html"], "events": [
                    (0, "codex", "구조를 잡았습니다."), (0, "", "색은 파란색으로"), (0, "step", {"helper": "", "step": plan}),
                    (0, "helper", {"provider": "claude", "role": "코드 작성", "ok": True, "changed": ["app.js"], "task": "버튼"}),
                    (0, "helper", {"provider": "agy", "role": "문서 작성", "waiting": True, "task": "설명서"})]}
        text = handover.recap([turn], 1)
        for part in ("페이지 만들어줘", "색은 파란색으로", "Codex was cut off before the end (사용량 한도)", "구조를 잡았습니다.",
                     "- [done] 구조 잡기", "- [in progress] 화면 만들기", "- [open] 테스트", "index.html, app.js",
                     "Claude · code: done · 버튼", "Antigravity · docs: not started · 설명서"):
            self.assertIn(part, text)

    def test_a_reply_follows_its_question_and_long_messages_fit(self):
        turn = {"request": "디자인", "provider": "claude", "stopped": True, "by_user": True, "stop_reason": "", "answers": [
                    {"text": "Which style?", "asked": True}, {"text": "Which pages?", "asked": True}],
                "events": [(0, "", "먼저 추가"), (1, "", "Bold"), (1, "", "나중 추가")]}
        self.assertEqual(handover.recap([turn], 1).split(handover.HEAD)[1].split("\n\n[This request]")[0].strip(), "\n".join((
            "User: 디자인", "Added during the task: 먼저 추가", "Claude asked: Which style?", "The user answered: Bold",
            "Added during the task: 나중 추가", "Claude asked: Which pages?",
            "Status: Claude was cut off before the end (stopped by the user)")))
        for count in (10, 30, 200):
            turn = {"request": "가" * 9000, "answers": [{"text": "질문" * 900, "asked": True}, {"text": "나" * 9000}],
                    "progress": "다" * 9000, "events": [(0, "", f"{n}번 " + "라" * 3000) for n in range(count)]}
            text = handover.recap([turn], 1)
            self.assertLess(len(text), handover.BUDGET)
            self.assertIn(f"{count - 1}번 ", text)
            self.assertEqual("earlier messages left out" in text, count > handover.FOLLOW_UPS)
        whole = handover.recap([{"request": "a", "answers": [{"text": "나" * 3500}]}], 1)
        self.assertIn("나" * 3500, whole)  # a single answer keeps all of its room
        # A follow-up during ordinary work comes before the answer to all of it.
        text = handover.recap([{"request": "a", "answers": [{"text": "끝"}], "events": [(0, "", "하나 더")]}], 1)
        self.assertLess(text.index("Added during the task: 하나 더"), text.index("AI answered: 끝"))

    def test_records_from_other_versions_do_not_break_it(self):
        text = handover.recap([{"request": "x", "stopped": True, "events": [(0, "helper", "?"), (0, "step", {"step": {"a": 1}}), (1,)],
                                "answers": [{"role": "저장된 요약", "text": "요약"}, "?"]}], 1)
        self.assertIn("AI answered: 요약", text)


class Switching(DesktopFixture):
    def setUp(self):
        # Full access refuses AppData, where the default fixture lives.
        area = tempfile.TemporaryDirectory(prefix=".nexus-permission-test-", dir=Path(__file__).resolve().parents[2])
        self.addCleanup(area.cleanup)
        super().setUp()
        self.project = Path(area.name) / "내 프로젝트"
        self.project.mkdir()

    def last(self, name):
        return self.turns(name)[-1]["prompt"]

    def test_all_three_can_take_over_from_each_other_in_one_chat(self):
        w = self.launch(*PROVIDERS)
        order = ("codex", "claude", "agy", "codex", "agy", "claude", "codex")
        seen = {p: 0 for p in PROVIDERS}
        self.state(**{p: {"text": f"{p}의 결과"} for p in PROVIDERS})
        for n, who in enumerate(order):
            self.send(f"요청 {n}번", provider=who)
            self.idle()
            prompt = self.last(who)
            self.assertTrue(prompt.endswith(f"요청 {n}번"), prompt)
            for old in range(n):
                self.assertEqual(f"요청 {old}번" in prompt, old >= seen[who], (n, who, old))
            for other in PROVIDERS:
                self.assertEqual(prompt.count(f"{other}의 결과"), order[seen[who]:n].count(other), (n, who, other))
            seen[who] = n + 1
        self.assertEqual([len({t["sid"] for t in self.turns(p)}) for p in PROVIDERS], [1, 1, 1])
        self.assertEqual(w.session.journal.rounds, len(order))

    def test_a_late_switch_still_brings_the_early_turns(self):
        self.launch("codex", "claude")
        for n in range(7):
            self.send(f"요청 {n}번", provider="codex")
            self.idle()
        self.send("이제 네가 해줘", provider="claude")
        self.idle()
        self.assertTrue(all(f"요청 {n}번" in self.last("claude") for n in range(7)))

    def stopped(self, w):
        self.state(codex={"delay": 30, "handoffs": [CODE], "update": "화면 구조를 잡았습니다."})
        self.send("페이지 만들어줘", provider="codex")
        self.wait(lambda: w.session.helper_usage and w.session.updates)
        w.stop()
        self.idle()

    def test_a_stopped_task_moves_on_with_its_progress(self):
        for keep in (True, False):
            with self.subTest(keep=keep):
                w = self.launch(*PROVIDERS)
                w.save(lambda d, k=keep: edit_preferences(d, history=k))
                self.stopped(w)
                self.assertIn(app.STOPPED_TURN, w.session.history[-1][1])
                self.state()
                for who in ("claude", "agy"):
                    self.send("제목을 더 크게 바꿔줘", provider=who)
                    self.idle()
                    prompt = self.last(who)
                    for part in ("페이지 만들어줘", "cut off before the end", "화면 구조를 잡았습니다.", "Changed files: ", "code: done"):
                        self.assertIn(part, prompt)
                    self.assertTrue(prompt.endswith("\n제목을 더 크게 바꿔줘"))
                w.close()

    def access(self, mode):
        w = self.win
        w.session.access.select(mode, w.session.cwd, confirmed=mode == "full")
        w.refresh_access()

    def used(self, who):
        """The permission the client was really started with, for its latest turn."""
        if who == "codex":
            return {"read-only": "read", "danger-full-access": "full"}.get(self.connections()[-1]["scope"])
        args = self.turns(who)[-1]["args"]
        if who == "claude":
            return {"plan": "read", "bypassPermissions": "full"}.get(args[args.index("--permission-mode") + 1])
        return "full" if "--dangerously-skip-permissions" in args else "read" if "acp" not in args else None

    def test_add_a_message_press_escape_then_change_model_and_permission(self):
        # Whatever the user says next goes out as it is. No wording is special.
        said = ("버튼은 오른쪽으로 옮겨줘", "그거 말고 로그인 화면부터 만들어줘", "왜 멈춘 거야?", "계속해", "README도 써줘")
        models = {"codex": "gpt-mini", "claude": "claude-opus-9-9", "agy": "gemini-9-pro"}
        w = self.launch(*PROVIDERS)
        for n, (first, then) in enumerate((a, b) for a in PROVIDERS for b in PROVIDERS):
            before, after = ("read", "full") if n % 2 else ("full", "read")
            with self.subTest(first=first, then=then, after=after):
                w.new()
                self.idle()
                self.access(before)
                self.state(**{first: {"mode": "await_addition", "hold_after_addition": True, "delay": 30}})
                turns = len(self.turns(first))
                self.send("페이지 만들어줘", provider=first)
                self.wait(lambda: len(self.turns(first)) > turns and w.accept)
                self.assertEqual(self.used(first), before)
                self.send("색은 파란색으로")
                self.wait(lambda: w.composer.editor.toPlainText() == "" and not w.adding)
                if first != "agy":
                    self.wait(lambda: any(c.get("addition") for c in self.calls(first)[-3:]))
                QTest.keyClick(w, Qt.Key.Key_Escape)
                self.idle()
                self.assertFalse(w.session.pending)
                self.access(after)
                self.state()
                message = said[n % len(said)]
                self.send(message, provider=then, model=models[then], effort="low")
                self.idle()
                turn = self.turns(then)[-1]
                self.assertTrue(turn["prompt"].endswith("\n" + message) or turn["prompt"] == message, turn["prompt"])
                self.assertEqual(self.used(then), after)
                if then == "codex":
                    self.assertEqual(turn["effort"], "low")
                elif then == "claude":
                    self.assertEqual(turn["args"][turn["args"].index("--effort") + 1], "low")
                self.assertEqual(w.activity.answers[-1]["effort"], "low")
                self.assertTrue(w.activity.answers[-1]["model"].startswith(models[then]))
                if first == then and first != "agy":
                    self.assertEqual(turn["prompt"], message)  # it remembers the rest itself
                    self.assertEqual(turn["sid"], self.turns(first)[-2]["sid"])
                else:
                    for part in ("페이지 만들어줘", "색은 파란색으로", "cut off before the end"):
                        self.assertEqual(turn["prompt"].count(part), 1, turn["prompt"])

    def test_a_failed_attempt_stays_in_the_record(self):
        w = self.launch("codex", "claude")
        self.state(codex={"update": "화면 구조를 잡았습니다.", "mode": "quota"})
        self.send("페이지 만들어줘", provider="codex")
        self.idle()
        self.state()
        self.send("이어서 해줘", provider="claude")
        self.idle()
        self.assertEqual(self.last("claude").count("화면 구조를 잡았습니다."), 1)
        first = Archive.read(w.session)[0][0]
        self.assertIn("화면 구조를 잡았습니다.", [e[2] for e in first["events"] if e[1] == "codex"])

    def test_a_long_answer_survives_a_failed_record(self):
        answer = "가나다라 " * 600
        self.state(codex={"text": answer})
        w = self.launch("codex", "claude")
        with patch.object(Archive, "record", side_effect=ConfigError("x")):
            self.send("첫 질문", provider="codex")
            self.idle()
        self.state()
        self.send("이어서", provider="claude")
        self.idle()
        for n in range(4):
            self.send(f"질문 {n}")
            self.idle()
        turns, missing = Archive.read(w.session)
        self.assertEqual((len(turns), missing), (6, False))
        self.assertEqual(turns[0]["answers"][0]["text"].strip(), answer.strip())
        Archive.record(w.session.journal, {"answers": []}, "deleted chat", 1)  # leaves nothing behind
        with w.session.journal.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM desktop_turns WHERE sid='deleted chat'").fetchone()[0], 0)

    def test_a_long_answer_survives_when_the_end_of_the_task_is_not_saved(self):
        answer = "가나다라 " * 600
        save = Journal.save

        def fail(journal, state, *args, **more):
            if state == "done":
                raise ConfigError("x")
            return save(journal, state, *args, **more)

        for then in ("go on", "restart"):
            with self.subTest(then=then):
                self.state(codex={"text": answer})
                w = self.launch("codex", "claude")
                with patch.object(Journal, "save", fail):
                    self.send("첫 질문", provider="codex")
                    self.idle()
                sid = w.active_id
                if then == "restart":
                    w.close()
                    w = self.launch()
                    w.restore(sid)
                    self.idle()
                    self.assertIsNone(w.session.pending)
                self.state()
                self.send("이어서", provider="claude")
                self.idle()
                self.assertEqual(self.last("claude").count("가나다라"), 600)
                for n in range(4):
                    self.send(f"질문 {n}")
                    self.idle()
                turns, missing = Archive.read(w.session)
                self.assertEqual((len(turns), missing), (6, False))
                self.assertEqual(turns[0]["answers"][0]["text"].strip(), answer.strip())
                w.close()

    def test_an_update_without_an_answer_goes_along(self):
        for keep in (True, False):
            with self.subTest(keep=keep):
                self.state(codex={"text": "", "update": "고쳤습니다."})
                w = self.launch("codex", "claude")
                w.save(lambda d, k=keep: edit_preferences(d, history=k))
                self.idle()
                self.send("버튼 고쳐줘", provider="codex")
                self.idle()
                self.state()
                self.send("이어서", provider="claude")
                self.idle()
                self.assertEqual(self.last("claude").count("고쳤습니다."), 1)
                w.close()

    def test_a_failed_attempt_is_shown_and_told_once(self):
        for restart in (False, True):
            for retry in (False, True):
                with self.subTest(restart=restart, retry=retry):
                    before = len(self.turns("codex"))
                    self.state(codex={"text": "화면 구조를 잡았습니다.", "delay": 2, "mode": "quota"})
                    w = self.launch("codex", "claude")
                    self.send("페이지 만들어줘", provider="codex")
                    self.wait(lambda: w.accept and len(self.turns("codex")) > before)
                    self.send("색은 파란색으로")
                    self.idle()
                    sid = w.active_id
                    if restart:
                        w.close()
                        w = self.launch()
                        w.restore(sid)
                        self.idle()
                    self.assertEqual(self.shown(w, "화면 구조를 잡았습니다."), 1)
                    with w.session.journal.connect() as db:  # deleting the chat must not take it for one from an older version
                        self.assertFalse(_legacy_candidates(db, Path(w.session.cwd), sid, {"updated": 0}, {}))
                    self.state(codex={"text": ""})
                    if retry:
                        w.chat.retry()
                        self.wait(lambda: w.prompt is not None or w.state == "idle")
                        if w.prompt is not None:
                            w.prompt.yes.click()
                        self.idle()
                        self.assertTrue(w.activity.phase.text().startswith("답변 없이 끝남"), w.activity.phase.text())
                    self.send("이어서", provider="claude")
                    self.idle()
                    prompt = self.last("claude")
                    self.assertEqual((prompt.count("색은 파란색으로"), prompt.count("화면 구조를 잡았습니다.")), (1, 1), prompt)
                    w.close()
                    w = self.launch()
                    w.restore(sid)
                    self.idle()
                    self.assertEqual((self.shown(w, "화면 구조를 잡았습니다."), self.shown(w, "색은 파란색으로")), (1, 1))
                    w.close()

    def shown(self, w, text):
        return sum(v.toPlainText().count(text) for v in w.thread_view.findChildren(TextView))

    def test_answers_to_questions_go_along_without_a_full_record(self):
        for keep in (True, False):
            with self.subTest(keep=keep):
                self.state(codex={"mode": "native_question"})
                w = self.launch("codex", "claude")
                w.save(lambda d, k=keep: edit_preferences(d, history=k))
                self.idle()
                self.send("디자인 해줘", provider="codex")
                self.wait(lambda: w.chat.inquiry is not None)
                QTest.keyClick(w.composer.editor, Qt.Key.Key_Down)
                QTest.keyClick(w.composer.editor, Qt.Key.Key_Return)
                self.wait(lambda: w.chat.inquiry and w.chat.inquiry.current == 2)
                w.stop()
                self.idle()
                self.send("이어서 해", provider="claude")
                self.idle()
                self.assertIn("The user answered: Bold", self.last("claude"))
                w.close()

    def test_no_answer_is_neither_success_nor_failure(self):
        self.state(agy={"text": ""})
        w = self.launch("codex", "claude", "agy")
        self.send("질문", provider="agy")
        self.idle()
        self.assertTrue(w.activity.phase.text().startswith("답변 없이 끝남"), w.activity.phase.text())
        for state, shown in (({"text": ""}, "답변 없이 끝남"), ({"text": "", "update": "고쳤습니다."}, "작업 완료"),
                             ({"mode": "quota"}, "작업 중단"), ({"text": "네"}, "작업 완료")):
            with self.subTest(state):
                self.state(codex=state)
                w.new()
                self.idle()
                before = len(self.turns("codex"))
                self.send("질문", provider="codex")
                self.idle()
                self.assertTrue(w.activity.phase.text().startswith(shown), w.activity.phase.text())
                self.assertEqual(len(self.turns("codex")), before + 1)  # never repeated by itself
                self.assertEqual(bool(w.session.pending), "mode" in state)
                if shown == "답변 없이 끝남":
                    sid = w.active_id
                    self.send("이어서", provider="claude")
                    self.idle()
                    self.assertIn("Status: Codex finished without an answer", self.last("claude"))
                    w.close()
                    w = self.launch()
                    w.restore(sid)
                    self.idle()
                    self.assertIn(shown, [lab.text() for lab in w.thread_view.findChildren(QLabel)])

    def test_a_task_that_failed_moves_on_after_reopening(self):
        w = self.launch("codex", "claude")
        self.state(codex={"handoffs": [CODE], "update": "화면 구조를 잡았습니다.", "mode": "quota"})
        self.send("페이지 만들어줘", provider="codex")
        self.idle()
        self.assertTrue(w.session.pending, w.notice_label.text())
        sid = w.active_id
        w.close()
        self.state()
        w = self.launch("codex", "claude")
        w.restore(sid)
        self.idle()
        self.send("계속해", provider="claude")
        self.idle()
        prompt = self.last("claude")
        for part in ("페이지 만들어줘", "cut off before the end", "화면 구조를 잡았습니다.", "code: done"):
            self.assertIn(part, prompt)
