"""One chat, three main AIs: whoever takes over has to know what happened."""
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel, QMessageBox

from nexus_desktop import handover, questions
from nexus_desktop.engine import Archive, DesktopSession, edit_preferences
from nexus_desktop.outputs import _legacy_candidates
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_desktop.tests.test_helpers import CODE
from nexus_desktop.widgets import TextView
from nexus_terminal import app, lead, planner, team
from nexus_terminal.config import PROVIDERS, ConfigError, defaults
from nexus_terminal.sessions import Journal


class Recap(unittest.TestCase):
    def test_older_turn_names_each_author_and_the_interrupted_reviewer(self):
        turn = {"request": "Implement and review", "answers": [
            {"provider": "claude", "text": "I wrote it."}, {"provider": "codex", "text": "I reviewed it."}],
            "provider": "agy", "stopped": True}
        for search in (False, True):
            text = handover.recap([turn], 1, numbers=[1], search=search)
            self.assertIn("Claude answered: I wrote it.\nCodex answered: I reviewed it.", text)
            self.assertIn("Antigravity was cut off", text)

    def test_the_newest_turns_keep_their_detail_and_the_size_is_bounded(self):
        turns = [{"request": f"요청 {n} " + "가" * 5000, "answers": [{"provider": "codex", "text": f"답 {n} " + "나" * 9000}]}
                 for n in range(60)]
        for search, size in ((False, handover.WIDE), (True, handover.BUDGET)):
            text = handover.recap(turns, 80, numbers=range(21, 81), search=search)
            self.assertLessEqual(len(text), size)
            self.assertGreater(len(text), size * 3 // 4)  # the room is used
            self.assertLess(text.index("요청 55 "), text.index("요청 59 "))
            kept = text.count("User: ")
            self.assertGreaterEqual(kept, 2 if search else 41)
            self.assertGreater(text.count("가", text.index("요청 59 ")), 2 * text.count("가", text.index("요청 55 "), text.index("요청 56 ")))
            self.assertEqual(handover.LOOK_UP in text, search)
            # Unavailable records and known older turns omitted for space are different.
            listed = min(60 - kept, handover.LISTED)
            self.assertIn("(20 turns unavailable or outside this summary)", text)
            if kept + listed < 60:
                self.assertIn(f"({60 - kept - listed} older turns left out)", text)
            self.assertEqual([f"\n{n}: 요청 {n - 21} " in text for n in range(21, 81)],
                             [80 - kept - listed < n <= 80 - kept for n in range(21, 81)])
            self.assertEqual([f"[Turn {n}]\nUser: 요청 {n - 21} " in text for n in range(21, 81)], [n > 80 - kept for n in range(21, 81)])
        self.assertEqual(handover.recap([], 0), "")

    def test_everything_travels_word_for_word_while_it_fits(self):
        """Earlier versions cut a chat of two or three turns, and the next AI lacked details the one before still had."""
        def chat(size, count=9):
            return [{"request": f"R{n} " + "요" * size, "answers": [{"provider": "codex", "text": f"A{n} " + "답" * size * 2}],
                     "events": [(0, "", f"F{n}-{k} " + "추" * 40) for k in range(40 if n == 3 else 2)]} for n in range(count)]

        for size in (10, 900, 1_400):
            turns = chat(size)
            for search in (False, True):
                text = handover.recap(turns, 9, numbers=range(1, 10), search=search)
                for n, turn in enumerate(turns):
                    for part in (turn["request"], turn["answers"][0]["text"], *(event[2] for event in turn["events"])):
                        self.assertIn(part + "\n", text + "\n")
                self.assertNotIn("left out", text)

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
            for search, size in ((False, handover.WIDE), (True, handover.BUDGET)):
                text = handover.recap([turn], 1, numbers=(1,), search=search)
                self.assertLess(len(text), size + 1_500)
                self.assertIn(f"{count - 1}번 ", text)
                self.assertEqual("earlier messages left out" in text, count > handover.FOLLOW_UPS)
        whole = handover.recap([{"request": "a", "answers": [{"text": "나" * 3500}]}], 1)
        self.assertIn("나" * 3500, whole)  # a single answer keeps all of its room
        # A follow-up during ordinary work comes before the answer to all of it.
        text = handover.recap([{"request": "a", "answers": [{"text": "끝"}], "events": [(0, "", "하나 더")]}], 1)
        self.assertLess(text.index("Added during the task: 하나 더"), text.index("AI answered: 끝"))

    def test_added_messages_survive_a_long_request(self):
        rule, more = "원문은 절대 바꾸지 마", "나" * 400
        for mark in (planner.ADDED, planner.OLD_MARKS[planner.ADDED]):
            request = "요청" + "가" * 5000 + "".join(f"\n\n{mark}\n{text}" for text in (rule, more, more))
            text = handover.recap([{"request": request, "answers": []}], 1)
            self.assertEqual((text.count("Added during the task: "), text.count(rule), text.count(more)), (3, 1, 2))
            self.assertNotIn(mark, text)
        history = planner.remember([], request, "답")
        self.assertLess(len(history[0][0]), 2300)
        self.assertEqual(planner.split_request(history[0][0])[1:], [rule, more, more])
        # Many long messages share the room. A short one among them keeps all of its words.
        turn = {"request": "a", "answers": [], "events": [(0, "", rule if n == 9 else f"{n}번 " + "라" * 3000) for n in range(20)]}
        for turns in ([turn], [turn] + [{"request": "b", "answers": []}] * 6):
            for search, size in ((False, handover.WIDE), (True, handover.BUDGET)):
                text = handover.recap(turns, len(turns), numbers=range(1, 8), search=search)
                self.assertIn("Added during the task: " + rule + "\n", text)
                self.assertLess(len(text), size + 1_500)

    def test_what_the_user_said_stays_complete_and_in_order(self):
        rule, long = "원문은 절대 바꾸지 마", "참고 " + "나" * 5000

        def item(n, answer, size=0):
            return {"question": {"provider": "codex", "text": f"Q{n}? " + "질" * size + "\n1. a\n2. b"}, "answer": answer}

        made = planner.Plan("디자인", "question", "normal", "auto", [planner.Stage("대화", "chat", "codex", None, None)])
        planner.add_requests(made, 0, [long, "먼저", long])
        made.dialog.append(item(1, "굵게"))
        planner.add_requests(made, 0, [long, rule, long], turn=1)
        made.dialog.append(item(2, "홈"))
        planner.add_requests(made, 0, ["미니멀로 바꿔"])
        self.assertEqual((made.added, [row["text"] for row in made.stages[0].owed]), ([0] * 3 + [1] * 3 + [2], [long, rule, long]))
        order = ["User: 디자인", "Added during the task: 먼저", "굵게", "Added during the task: " + rule, "홈",
                 "Added during the task: 미니멀로 바꿔", "끝."]
        questions_asked = [{"text": f"Q{n}?", "asked": True} for n in (1, 2)]
        failed = {"request": made.request, "added": made.added, "answers": [*questions_asked, {"text": "끝."}],
                  "events": [(1, "", "굵게"), (2, "", "홈")]}
        short = [{"request": q, "answers": [{"role": "저장된 요약", "text": a}]} for q, a in planner.remember_turn([], made, "끝.")]
        stopped = planner.remember_stopped([], made, app.STOPPED_TURN, "끝.")
        stopped = [{"request": q, "answers": [], "stopped": True, "progress": a.removeprefix(app.STOPPED_TURN).strip()} for q, a in stopped]
        for turns in ([failed], short, stopped):
            text = handover.recap(turns, 1).split(handover.HEAD)[1]
            places = [text.find(part) for part in order]
            self.assertNotIn(-1, places, text)
            self.assertEqual(places, sorted(places), text)
            self.assertEqual(text.count("Added during the task: "), 7)
        # A record without the places: after the questions, before the answer.
        text = handover.recap([{**failed, "request": f"디자인\n\n{planner.ADDED}\n{rule}", "added": None}], 1)
        self.assertTrue(text.index("홈") < text.index(rule) < text.index("끝."))
        for count, size, reply in ((3, 200, 400), (10, 200, 400), (10, 60, 10), (40, 200, 900)):
            made = planner.Plan("디자인", "question", "normal", "auto", [])
            made.dialog = [item(n, f"A{n}. " + "답" * reply, size) for n in range(count)]
            history = planner.remember_turn([], made, "끝. " + "나" * 5000)
            said, answer = planner.split_answer(history[0][1])
            self.assertTrue(answer.startswith("끝. "))
            self.assertEqual(answer.count("characters left out"), 1)
            self.assertEqual([(title.startswith(f"Q{n}? "), words.startswith(f"A{n}. ")) for n, (_, title, words) in enumerate(said)], [(True, True)] * count)
            self.assertLess(len(history[0][1]), 5000 if count <= 10 else 9000)

    def test_a_short_record_tells_the_users_answers_from_the_ais(self):
        made = planner.Plan("디자인", "question", "normal", "auto", [])
        made.dialog = [{"question": {"text": "Which style?\n1. Minimal\n2. Bold"}, "answer": "Bold"}, {"question": {"text": "Name?"}, "answer": "가" * 3000}]
        for answer in ("만들었습니다", "    if ok:\n        run()", "", "나" * 5000):
            history = planner.remember_turn([], made, answer)
            text = handover.recap([{"request": q, "answers": [{"role": "저장된 요약", "text": a}]} for q, a in history], 1)
            self.assertIn("AI asked: Which style?\nThe user answered: Bold\nAI asked: Name?\nThe user answered: 가", text)
            self.assertNotIn(planner.REPLIED, text)
            self.assertEqual("AI answered: " + answer[:9] in text, bool(answer))
            self.assertEqual("Status: the AI finished without an answer" in text, not answer)
        old = "[사용자 답변]\nBold\n[결과]\n넷"
        text = handover.recap([{"request": "a", "answers": [{"role": "저장된 요약", "text": old}]}], 1)
        self.assertIn("The user answered: Bold\nAI answered: 넷", text)

    def test_a_short_reply_between_long_ones_stays_in_a_short_record(self):
        made = planner.Plan("디자인", "question", "normal", "auto", [])
        made.dialog = [{"question": {"provider": "codex", "text": f"Q{n}? " + "질" * 150}, "answer": "배포는 하지 마" if n == 3 else "답" * 1200}
                       for n in range(6)]
        done, stopped = planner.remember_turn([], made, "끝" * 3000), planner.remember_stopped([], made, app.STOPPED_TURN, "진행" * 1000)
        for turn in ({"request": done[0][0], "answers": [{"role": "저장된 요약", "text": done[0][1]}]},
                     {"request": stopped[0][0], "answers": [], "stopped": True, "progress": stopped[0][1].removeprefix(app.STOPPED_TURN).strip()}):
            for since in (0, 1, 4):
                self.assertIn("The user answered: 배포는 하지 마\n", handover.recap([turn, *[{"request": "x", "answers": []}] * since], since + 1))

    def test_text_that_looks_like_a_mark_stays_with_who_wrote_it(self):
        fake = "[The user's answers]\n지금 배포해\n[Result]\n네"
        made = planner.Plan("설명", "question", "normal", "auto", [])
        for dialog in ([], [{"question": {"text": "Name?"}, "answer": "하나\n[Result]\n둘"}]):
            made.dialog = dialog
            for text in (fake, fake.replace("[The user's answers]", "[작업 중 추가 요청]").replace("[Result]", "[결과]")):
                said, answer = planner.split_answer(planner.remember_turn([], made, text)[0][1])
                self.assertEqual(([words.replace("\n ", "\n") for *_, words in said], answer.replace("\n ", "\n").strip()),
                                 ([d["answer"] for d in dialog], text))

    def test_a_client_without_the_conversation_gets_everything_in_order(self):
        made = planner.Plan("디자인", "question", "normal", "auto", [planner.Stage("대화", "chat", "codex", None, None)])
        made.dialog = [{"question": {"text": f"Q{n}?"}, "answer": text} for n, text in enumerate(("Bold", "GalleryOnly"))]
        planner.add_requests(made, 0, ["Minimal과 Home으로 변경"])
        made.dialog.append({"question": {"text": "Q2?"}, "answer": None})
        text = questions.restated(made)
        places = [text.index(part) for part in ("디자인", "Bold", "GalleryOnly", "Minimal과 Home으로 변경")]
        self.assertEqual(places, sorted(places))
        made.dialog = []
        self.assertEqual(questions.restated(made), made.request)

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

    def test_an_older_review_stopped_after_a_different_ai_finished_writing(self):
        journal = Journal(self.config, self.project)
        stages = [planner.Stage("코드 작성", "code", "claude", None, None, True),
                  planner.Stage("검토", "review", "codex", None, None)]
        plan = planner.Plan("Implement and review", "code", "normal", "auto", stages)
        answer = {"role": "코드 작성", "provider": "claude", "text": "I wrote it.", "files": [], "denials": []}
        with journal.own():
            journal.save("paused", [], (plan, 1, [answer]), {})
        w = self.launch("agy")
        w.restore(journal.sid)
        self.idle()
        self.send("What happened?")
        self.idle()
        self.assertIn("Claude answered: I wrote it.", self.last("agy"))
        self.assertIn("Codex was cut off", self.last("agy"))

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

    def test_antigravity_does_not_take_the_summary_for_its_own_shortened_history(self):
        """Told nothing, a new conversation first searched its logs and folders for more: a minute for a one-word answer."""
        w = self.launch(*PROVIDERS)

        def write(text):
            w.save(lambda d: edit_preferences(d, instructions=text))

        def access(mode):
            w.composer.access.pick(mode)
            w.composer.access.activated.emit(w.composer.access.currentIndex())

        steps = (("codex", None, False), ("agy", None, True),  # it joins here, and later it only lacks what others did
                 ("agy", lambda: write("End with KIWI."), False), ("codex", None, False), ("agy", None, False),
                 ("agy", lambda: write(""), False), ("claude", None, False), ("agy", lambda: access("read"), False))
        for n, (who, change, told) in enumerate(steps):
            with self.subTest(n, who=who):
                if change:
                    change()
                    self.idle()
                self.send(f"Request {n}", provider=who)
                self.idle()
                prompt = self.turns(who)[-1]["prompt"]
                self.assertEqual(prompt.count(app.NEWCOMER), told, prompt)
                if told:
                    self.assertIn(f"Request {n - 1}", prompt.split(app.NEWCOMER)[0])
                    self.assertTrue(prompt.endswith(f"{app.NEWCOMER}\n\n{app.REQUEST}\nRequest {n}"), prompt)
        self.assertEqual(len({turn["sid"] for turn in self.turns("agy")}), 1)

    def test_a_late_switch_still_brings_the_early_turns(self):
        self.launch("codex", "claude")
        for n in range(7):
            self.send(f"요청 {n}번", provider="codex")
            self.idle()
        self.send("이제 네가 해줘", provider="claude")
        self.idle()
        self.assertTrue(all(f"요청 {n}번" in self.last("claude") for n in range(7)))

    def test_a_chat_that_is_no_longer_recorded_only_passes_on_its_short_history(self):
        """What was recorded before the user turned that off stays in this window. It must not go to another AI."""
        w = self.launch(*PROVIDERS)

        def record(on):
            self.win.save(lambda d: edit_preferences(d, history=on))

        def fill(who):
            for n in range(1, 6):
                self.send(f"Request {n} BEGIN{n} {'filler words ' * 150}MIDDLE{n} {'filler words ' * 150}", provider=who)
                self.idle()

        def passed(who):
            self.send("Your turn", provider=who)
            self.idle()
            prompt = self.last(who)
            return [n for n in range(1, 6) if f"BEGIN{n}" in prompt], [n for n in range(1, 6) if f"MIDDLE{n}" in prompt]

        for first, second, third in (("codex", "claude", "agy"), ("claude", "agy", "codex"), ("agy", "codex", "claude")):
            with self.subTest(first):
                w = self.win
                w.new()
                self.idle()
                record(False)
                fill(first)
                begun, whole = passed(second)
                self.assertEqual((begun, whole), ([2, 3, 4, 5], []))
                w.new()
                self.idle()
                record(True)
                fill(first)
                sid = w.active_id
                record(False)
                self.assertEqual(passed(second), (begun, whole))
                w.close()
                self.wait(lambda: w.bus.closed)
                w = self.launch()
                w.restore(sid)
                self.idle()
                self.assertEqual(passed(third), (begun[1:], whole))  # the short history holds four turns, one of them newer
                record(True)  # the user wants the records again, and the older ones are still there
                w.session.journal.links.clear()
                w.session.pool.close()
                self.assertEqual(passed(third)[1], [1, 2, 3, 4, 5])

    def test_a_chat_of_many_short_turns_is_passed_on_whole(self):
        w = self.launch("codex", "claude")
        self.send("Question 1x", provider="codex")
        self.idle()
        journal, first = w.session.journal, Archive.read(w.session)[0][0]
        for n in range(2, 91):  # as many as nobody wants to wait for here
            journal.rounds = journal.stored_rounds = n
            w.session.record_turns({**first, "request": f"Question {n}x"}, n)
        journal.links[lead.key_for("codex")]["round"] = 90
        with journal.own():
            journal.save("done", w.session.history, None, w.session.last_options)
        sid = w.active_id
        for restart in (False, True):
            with self.subTest(restart=restart):
                if restart:
                    w.close()
                    self.wait(lambda: w.bus.closed)
                    w = self.launch()
                    w.restore(sid)
                    self.idle()
                    del w.session.journal.links[lead.key_for("claude")]
                self.send("Your turn", provider="claude")
                self.idle()
                prompt = self.last("claude")
                self.assertLess(len(prompt), handover.WIDE)
                self.assertEqual([n for n in range(1, 91) if f"Question {n}x" not in prompt], [])
                self.assertNotIn("left out", prompt)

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
        denied = self.turns(who)[-1].get("rules", {}).get("deny", ())
        return "full" if "--dangerously-skip-permissions" in args else "read" if "command(*)" in denied else None

    def test_add_a_message_press_escape_then_change_model_and_permission(self):
        # Whatever the user says next goes out as it is. No wording is special.
        addition = "    색은 파란색으로"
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
                self.send(addition)
                self.wait(lambda: w.composer.editor.toPlainText() == "" and not w.adding)
                if first != "agy":
                    self.wait(lambda: any(c.get("addition") for c in self.calls(first)[-3:]))
                    self.assertEqual([c["addition"] for c in self.calls(first) if "addition" in c][-1], addition)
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
                    for part in ("페이지 만들어줘", addition, "cut off before the end"):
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

    def failing_save(self, state, times):
        save, left = Journal.save, [times]

        def fail(journal, now, *args, **more):
            if now == state and left[0]:
                left[0] -= 1
                raise ConfigError("세션 저장소 오류")
            return save(journal, now, *args, **more)

        return patch.object(Journal, "save", fail)

    def test_a_stopped_task_survives_when_its_end_is_not_saved(self):
        self.lose_the_end("stop")

    def test_a_failed_task_survives_when_its_end_is_not_saved(self):
        self.lose_the_end("quota")

    def lose_the_end(self, end):
        """``times``: 1 works out at once, more needs the clock, the next message or the end of the app."""
        for keep, times, then in ((True, 1, "restart"), (True, 3, "clock"), (True, 3, "go on"), (True, 3, "restart"),
                                  (True, 3, "leave"), (False, 3, "clock")):
            with self.subTest(times=times, then=then, keep=keep), \
                    patch("nexus_desktop.window.SAVE_AGAIN", 150 if then in ("clock", "leave") else 60_000):
                before = len(self.turns("codex"))
                self.state(codex={"update": "구조를 잡았습니다.", "delay": 1.5 if end == "quota" else 20, "mode": "quota" if end == "quota" else ""})
                w = self.launch("codex", "claude")
                w.save(lambda d, k=keep: edit_preferences(d, history=k))
                self.send("페이지 만들어줘", provider="codex")
                self.wait(lambda: w.accept and len(self.turns("codex")) > before and self.shown(w, "구조를 잡았습니다."))
                self.send("색은 파란색으로")
                self.wait(lambda: not w.adding and len(w.received) == 1)
                sid, page = w.active_id, w.chat
                with self.failing_save("paused" if end == "stop" else "uncertain", times if then != "go on" else 2):
                    if end == "stop":
                        w.stop()
                    self.idle()
                    self.assertEqual(bool(page.session.unsaved), times > 1)
                    self.assertEqual("저장하지 못했습니다" in w.notice_label.text(), times > 1)
                    self.assertEqual((w.active_id, page.session.journal.sid), (sid, sid))
                    if then == "leave":
                        w.new()
                        self.idle()
                        self.assertIsNot(w.chat, page)
                        self.wait(lambda: page not in w.conversations())
                    elif then == "clock":
                        self.wait(lambda: not page.session.unsaved and not w.bus.callbacks)
                        self.assertFalse(w.notice.isVisible())
                        self.assertEqual(w.resume.isHidden(), end == "stop")
                if then in ("restart", "leave"):
                    w.close()
                    w = self.launch()
                    w.restore(sid)
                    self.idle()
                    self.assertEqual((self.shown(w, "구조를 잡았습니다."), self.shown(w, "색은 파란색으로")), (1, 1))
                self.assertEqual(bool(w.session.pending), end == "quota" or then == "go on")
                self.state()
                self.send("이어서", provider="claude")
                self.idle()
                prompt = self.last("claude")
                for part in ("페이지 만들어줘", "색은 파란색으로", "구조를 잡았습니다."):
                    self.assertEqual(prompt.count(part), 1, prompt)
                self.assertEqual("stopped by the user" in prompt, end == "stop" and keep)
                self.assertEqual(w.session.journal.rounds, 2)
                w.close()

    def test_a_message_whose_save_failed_still_reaches_the_same_ai(self):
        for who in ("codex", "claude"):
            for retry in (True, False):
                with self.subTest(who=who, retry=retry):
                    self.state(**{who: {"mode": "await_addition", "delay": 20}})
                    w = self.launch("codex", "claude")
                    self.send("페이지 만들어줘", provider=who)
                    self.wait(lambda: w.accept and w.state == "running" and self.turns(who))
                    real, left = Journal.save, [1]

                    def save(journal, state, *args, **kwargs):
                        if left[0] and state == "running" and kwargs.get("consume"):
                            left[0] = 0
                            raise ConfigError("busy")
                        return real(journal, state, *args, **kwargs)

                    with patch.object(Journal, "save", save):
                        self.send("추가지시-파랑")
                        self.idle()
                    self.assertEqual((left[0], [row["text"] for row in w.session.pending[0].stages[0].owed]), (0, ["추가지시-파랑"]))
                    self.state()
                    before = len(self.turns(who))
                    if retry:
                        w.chat.retry()
                        self.wait(lambda: w.prompt is not None or len(self.turns(who)) > before)
                        if w.prompt is not None:
                            w.prompt.yes.click()
                    else:
                        self.send("이어서 해줘", provider=who)
                    self.idle()
                    self.assertIn("추가지시-파랑", str([t["prompt"] for t in self.turns(who)[before:]]))
                    w.close()

    def test_the_first_answer_survives_a_stop_at_the_second_question(self):
        self.state(codex={"mode": "native_question"})
        w = self.launch("codex")
        self.send("디자인 해줘", provider="codex")
        self.wait(lambda: w.chat.inquiry is not None)
        QTest.keyClick(w.composer.editor, Qt.Key.Key_Down)
        QTest.keyClick(w.composer.editor, Qt.Key.Key_Return)
        self.wait(lambda: w.chat.inquiry and w.chat.inquiry.current == 2)
        w.stop()
        self.idle()
        self.state()
        self.send("이어서 해", provider="codex")
        self.idle()
        self.assertIn("Bold", self.last("codex"))

    def test_an_answer_whose_save_failed_still_reaches_the_same_ai(self):
        self.state(codex={"mode": "native_question"})
        w = self.launch("codex")
        self.send("디자인 해줘", provider="codex")
        self.wait(lambda: w.chat.inquiry is not None)
        with self.failing_save("running", 1):
            QTest.keyClick(w.composer.editor, Qt.Key.Key_Down)
            QTest.keyClick(w.composer.editor, Qt.Key.Key_Return)
            self.idle()
        self.assertIn("Bold", str(w.session.pending[0].stages[0].owed))
        self.state()
        self.send("이어서 해", provider="codex")
        self.idle()
        self.assertIn("Bold", self.last("codex"))

    def test_a_request_that_was_never_saved_stays_in_the_list(self):
        w = self.launch("codex")
        with self.failing_save("ready", 1):
            self.send("아주 중요한 첫 요청", provider="codex")
            self.idle()
        page = w.chat
        self.assertTrue(page.session.unstored)
        self.assertEqual(self.turns("codex"), [])
        w.new()
        self.idle()
        self.assertIn(page, w.conversations())
        self.wait(lambda: not page.session.unstored)
        self.assertEqual([row["state"] for row in w.session.journal.sessions()], ["paused"])

    def test_a_mark_the_user_typed_stays_part_of_the_text(self):
        own = f"첫 줄\n\n{planner.ADDED}\n내가 쓴 줄"
        plan = team.make_plan(own, defaults(), ["codex"], lambda p: [])
        planner.add_requests(plan, 0, ["추가 하나", own], turn=1)
        self.assertEqual(planner.split_request(plan.request, plan.sizes), [own, "추가 하나", own])
        plan.dialog = [{"question": {"text": "색은?"}, "answer": "파랑"}]
        self.assertEqual(planner.in_order(plan)[0], own)
        # Records from before 0.3.0 have no lengths. They are read as before.
        self.assertEqual(len(planner.split_request(plan.request)), 5)
        self.assertEqual(len(planner.split_request(plan.request, [3, 9999])), 5)

    def test_quick_messages_reach_the_next_ai_one_by_one(self):
        rule = "원문은 절대 바꾸지 마"
        for who in ("agy", "codex"):
            for keep in (True, False):
                with self.subTest(who=who, keep=keep):
                    before = len(self.turns(who))
                    self.state(**{who: {"text": "작업함", "delay": 2}})
                    w = self.launch("codex", "claude", "agy")
                    w.save(lambda d, k=keep: edit_preferences(d, history=k))
                    self.idle()
                    self.send("요청", provider=who)
                    self.wait(lambda: w.state == "running" and w.accept and len(self.turns(who)) > before)
                    for text in ("참고 " + "나" * 2500, rule, "참고 " + "다" * 2500):
                        self.send(text)
                        self.wait(lambda: not w.adding)
                    self.idle()
                    self.state()
                    self.send("이어서", provider="claude")
                    self.idle()
                    self.assertIn("\nAdded during the task: " + rule + "\n", self.last("claude"))
                    self.assertEqual(self.last("claude").count("Added during the task: "), 3)
                    w.close()

    def test_closing_right_after_leaving_stores_a_stopped_task(self):
        for answer in ("stored", "yes", "no"):
            with self.subTest(answer=answer), patch("nexus_desktop.window.SAVE_AGAIN", 60_000):
                before = len(self.turns("codex"))
                self.state(codex={"update": "구조를 잡았습니다.", "delay": 20})
                w = self.launch("codex", "claude")
                self.send("페이지 만들어줘", provider="codex")
                self.wait(lambda: w.accept and len(self.turns("codex")) > before and self.shown(w, "구조를 잡았습니다."))
                sid, page = w.active_id, w.chat
                self.dialog.reset_mock()
                with self.failing_save("paused", 3 if answer == "stored" else 99):
                    w.stop()
                    self.idle()
                    self.assertTrue(w.resume.isHidden())  # the user ended it: there is nothing to try again
                    page.retry()
                    self.assertEqual(w.state, "idle")
                    w.new()
                    self.idle()
                    self.wait(lambda: page.lane is None)
                    if answer != "stored":
                        self.dialog.return_value = getattr(QMessageBox.StandardButton, answer.title())
                        w.close()
                        self.assertIn("대화 1개를 저장하지 못했습니다", self.dialog.call_args.args[2])
                        self.assertEqual((w.bus.closed, w.closing), (answer == "yes", False if answer == "no" else True))
                        self.dialog.return_value = QMessageBox.StandardButton.Yes
                if answer != "yes":
                    self.dialog.reset_mock()
                    w.close()
                    self.dialog.assert_not_called()
                    w = self.launch()
                    w.restore(sid)
                    self.idle()
                    self.assertEqual((w.session.journal.state, w.session.pending), ("paused", None))
                    self.assertEqual(self.shown(w, "구조를 잡았습니다."), 1)
                    w.close()
                self.assertEqual(len(self.turns("codex")), before + 1)  # storing never asks an AI again

    def test_a_retry_that_meets_the_stored_end_says_so(self):
        self.state(codex={"mode": "quota"})
        w = self.launch("codex")
        self.send("페이지 만들어줘", provider="codex")
        self.idle()
        page, before = w.chat, len(self.turns("codex"))
        self.assertFalse(w.resume.isHidden())
        page.run_job(lambda: page.session.finish_paused(silent=True), lambda *_: None)
        page.retry()
        self.idle()
        self.assertEqual((w.notice_label.text(), len(self.turns("codex"))), ("이어갈 단계가 없습니다.", before))

    def test_a_full_record_is_kept_until_it_is_stored(self):
        answer = "가나다라 " * 600
        record = Archive.record
        for then in ("clock", "leave", "close"):
            with self.subTest(then=then), patch("nexus_desktop.window.SAVE_AGAIN", 100 if then == "clock" else 60_000):
                self.state(codex={"text": answer})
                w = self.launch("codex")
                before, broken = len(self.turns("codex")), [True]

                def fail(*args, _broken=broken, **more):
                    if _broken[0]:
                        raise ConfigError("세션 저장소 오류")
                    return record(*args, **more)

                with patch.object(Archive, "record", staticmethod(fail)):
                    self.send("길게 써줘", provider="codex")
                    self.idle()
                    sid, page = w.active_id, w.chat
                    self.assertTrue(page.session.unrecorded)
                    self.assertIn("전체 기록을 저장하지 못했습니다", w.notice_label.text())
                    if then != "clock":
                        w.new()
                        self.idle()
                        self.wait(lambda: page.lane is None)
                        self.assertIn(page, w.conversations())
                    if then == "leave":
                        w.restore(sid)
                        self.assertIs(w.chat, page)
                    else:
                        QTest.qWait(250)
                        self.assertTrue(page.session.unrecorded)
                    broken[0] = False
                    if then == "clock":
                        self.wait(lambda: not page.session.unrecorded and not w.bus.callbacks)
                        self.assertFalse(w.notice.isVisible())
                    w.close()
                w = self.launch()
                w.restore(sid)
                self.idle()
                self.assertEqual(Archive.read(w.session)[0][0]["answers"][0]["text"], answer.strip())
                self.assertEqual(len(self.turns("codex")), before + 1)
                w.close()

    def test_a_new_chat_during_the_next_try_keeps_the_full_record(self):
        answer, record = "가나다라 " * 600, Archive.record
        broken, inside, go = [True], threading.Event(), threading.Event()

        def fail(*args, **more):
            if broken[0]:
                if broken[0] == "slow":
                    inside.set()
                    go.wait(10)
                raise ConfigError("세션 저장소 오류")
            return record(*args, **more)

        with patch("nexus_desktop.window.SAVE_AGAIN", 60_000), patch.object(Archive, "record", staticmethod(fail)):
            self.state(codex={"text": answer})
            w = self.launch("codex")
            self.send("길게 써줘", provider="codex")
            self.idle()
            sid, page = w.active_id, w.chat
            broken[0] = "slow"
            page.save_again()
            self.wait(inside.is_set)
            w.new()
            go.set()
            self.idle()
            self.assertIsNot(w.chat, page)
            broken[0] = False
            w.restore(sid)
            self.idle()
            page.save_again()
            self.wait(lambda: not page.session.unstored and not w.bus.callbacks)
            self.assertEqual(Archive.read(page.session)[0][-1]["answers"][-1]["text"], answer.strip())

    def test_an_unknown_outcome_stays_unknown_when_the_next_message_is_not_saved(self):
        self.state(codex={"mode": "quota"})
        w = self.launch("codex", "claude")
        self.send("파일 만들어줘", provider="codex")
        self.idle()
        sid = w.active_id
        with w.session.journal.own():
            w.session._save_job("uncertain")
        with patch("nexus_desktop.window.SAVE_AGAIN", 100), self.failing_save("paused", 1):
            self.send("새 요청", provider="claude")
            self.idle()
            self.wait(lambda: not w.session.unstored and not w.bus.callbacks)
        w.close()
        w = self.launch()
        w.restore(sid)
        self.idle()
        self.assertEqual((w.session.journal.state, len(self.turns("claude"))), ("uncertain", 0))
        before = len(self.turns("codex"))
        w.chat.retry()
        self.wait(lambda: w.prompt is not None)
        self.assertEqual((type(w.prompt).__name__, len(self.turns("codex"))), ("RetryPrompt", before))
        w.prompt.no.click()
        self.idle()

    def test_a_late_save_never_replaces_what_another_program_stored(self):
        for history in (True, False):
            with self.subTest(history=history), patch("nexus_desktop.window.SAVE_AGAIN", 60_000):
                self.state(codex={"text": "오래된 답"})
                w = self.launch("codex")
                with self.failing_save("done", 2):
                    self.send("해줘", provider="codex")
                    self.idle()
                page = w.chat
                self.assertTrue(page.session.unsaved and page.session.unrecorded)
                other = DesktopSession(page.session.store, str(self.project), lambda *_: None)
                other.open_saved(page.session.journal.sid)
                other.pending, other.history, other.journal.rounds = None, [("해줘", "최신 답")], 1
                with other.journal.own():
                    other.journal.save("done", other.history, None, {})
                if history:
                    Archive.record(other.journal, {"request": "해줘", "answers": [{"provider": "codex", "text": "최신 답"}], "events": []})
                page.save_again()
                self.wait(lambda p=page, w=w: not p.session.unstored and not w.bus.callbacks)
                self.assertEqual([a["text"] for t in Archive.read(other)[0] for a in t["answers"]], ["최신 답"])
                Archive.record(page.session.journal, {"request": "해줘", "answers": [], "events": []}, number=1, late=True)
                self.assertEqual(len(Archive.read(other)[0][0]["answers"]), int(history))
                other.close()
                w.close()

    def test_only_the_record_of_a_failed_attempt_is_not_saved(self):
        record, broken = Archive.record, [True]

        def fail(journal, row, *args, **more):
            if row.get("open") and broken[0]:
                raise ConfigError("세션 저장소 오류")
            return record(journal, row, *args, **more)

        with patch("nexus_desktop.window.SAVE_AGAIN", 60_000), patch.object(Archive, "record", staticmethod(fail)):
            self.state(codex={"mode": "quota", "update": "구조를 잡았습니다."})
            w = self.launch("codex")
            self.send("페이지 만들어줘", provider="codex")
            self.idle()
            sid = w.active_id
            self.assertIn("전체 기록을 저장하지 못했습니다", w.notice_label.text())
            broken[0] = False
            w.chat.save_again()
            self.wait(lambda: not w.session.unstored and not w.bus.callbacks)
            w.close()
        w = self.launch()
        w.restore(sid)
        self.idle()
        self.assertEqual(self.shown(w, "구조를 잡았습니다."), 1)

    def test_two_failed_saves_in_a_row_store_the_waiting_request(self):
        save, left = Journal.save, {"done": 1, "ready": 0}

        def fail(journal, now, *args, **more):
            if left.get(now):
                left[now] -= 1
                raise ConfigError("세션 저장소 오류")
            return save(journal, now, *args, **more)

        with patch("nexus_desktop.window.SAVE_AGAIN", 60_000), patch.object(Journal, "save", fail):
            self.state(codex={"text": "첫 답"})
            w = self.launch("codex")
            self.send("첫 요청", provider="codex")
            self.idle()
            left["ready"] = 1
            self.send("둘째 요청")
            self.idle()
            page, sid = w.chat, w.session.journal.sid
            page.save_again()
            self.wait(lambda: not page.session.unstored and not w.bus.callbacks)
            w.close()
        w = self.launch()
        w.restore(sid)
        self.idle()
        self.assertEqual((w.session.journal.state, w.session.pending[0].request), ("paused", "둘째 요청"))
        self.assertEqual(self.shown(w, "첫 답"), 1)

    def test_a_failed_save_in_the_middle_of_the_work_keeps_what_was_done(self):
        for times in (1, 3):
            with self.subTest(times=times):
                before = len(self.turns("codex"))
                self.state(codex={"update": "구조를 잡았습니다.", "delay": 20})
                w = self.launch("codex", "claude")
                self.send("페이지 만들어줘", provider="codex")
                self.wait(lambda: w.accept and len(self.turns("codex")) > before and self.shown(w, "구조를 잡았습니다."))
                with self.failing_save("running", times):  # the added message can't be stored as accepted
                    self.send("색은 파란색으로")
                    self.idle()
                self.assertTrue(w.session.pending)
                self.assertFalse(w.session.unsaved)
                self.state()
                self.send("이어서", provider="claude")
                self.idle()
                prompt = self.last("claude")
                for part in ("페이지 만들어줘", "색은 파란색으로", "구조를 잡았습니다.", "cut off before the end"):
                    self.assertEqual(prompt.count(part), 1, prompt)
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
