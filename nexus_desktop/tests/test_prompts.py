"""Fixed text for an AI is in English. The user's own words go along unchanged."""
import ast
import json
from pathlib import Path
import re
import unittest
from types import SimpleNamespace

from nexus_desktop import handover, helpers, meeting, questions, room
from nexus_desktop.engine import Archive
from nexus_desktop.locales.interface import activate, ui
from nexus_desktop.locales.notifications import english
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_terminal import agy_acp, app, approvals, inquiries, lead, outbox, planner, steps, team, textutil
from nexus_terminal.config import PROVIDERS, defaults
from nexus_terminal.planner import Stage
from nexus_terminal.providers import Result
from nexus_terminal.workers import Worker

HANGUL = re.compile("[ㄱ-ㆎ가-힣]")


class Wording(unittest.TestCase):
    def english(self, text):
        self.assertTrue(text)
        self.assertIsNone(HANGUL.search(text), text)

    def test_standing_instructions(self):
        cfg = defaults()
        for name in PROVIDERS:
            cfg["providers"][name]["enabled"] = True
        for text in (lead.TITLE, lead.READ_ONLY, app.CONTINUE, app.NEWCOMER, app.STOPPED_TURN, approvals.DECLINED, inquiries.ASK_IN_TEXT, team.changed_rules(""),
                     Worker.follow(None, [{"kind": "message", "text": "x"}]), outbox.LATE, outbox.UNSURE, outbox.EARLIER, team.LOOK_ONLY, str(team.tools(cfg, PROVIDERS, "claude")), str(team.tools(cfg, PROVIDERS, "codex"))):
            self.english(text)
        for role in team.HELPERS:
            team.set_helper(cfg, role, policy="always")
        self.english(team.rules(cfg, PROVIDERS, "claude"))

    def test_a_message_without_the_users_own_words_names_the_language(self):
        for text in (lead.AGY_TITLE, app.CONTINUE):
            self.assertRegex(text, "(?i)language")

    def test_a_helper_gets_the_words_of_the_main_ai_and_no_advice(self):
        """Rules on how to work, on reports and on what not to do stood here once. Permissions decide what a helper may do."""
        for role, name in team.HELPERS.items():
            for who in PROVIDERS:
                for write in (True, False):
                    with self.subTest(role=role, who=who, write=write):
                        stage = Stage(name, role, who, "m", "low", write=write)
                        text = team.helper_prompt(stage, {"task": "한글 과제\n  둘째 줄", "files": ["a.py"]}, ".")
                        place, _, part = text.rpartition("[Your part]\n")
                        self.assertEqual(part, "한글 과제\n  둘째 줄\n\n[Related files]\na.py\n")
                        self.assertEqual(place, team.listing(".") + "\n\n" if who == "agy" and not write else "")
                        self.assertEqual(team.helper_prompt(stage, {"task": "t", "files": []}, ".").rpartition("[Your part]")[2], "\nt\n")
        alone = team.helper_prompt(Stage("코드 작성", "code", "codex", "m", "low", write=True), {"task": "t", "files": [], "final": True}, ".")
        self.assertEqual(alone, "Your answer goes straight to the user.\n\n[Your part]\nt\n")

    def test_nothing_tells_an_ai_how_to_work(self):
        """What has to be prevented is a matter of permissions and code. A sentence only brought results nobody had asked for."""
        cfg = defaults()
        for name in PROVIDERS:
            cfg["providers"][name]["enabled"] = True
        for role in team.HELPERS:
            team.set_helper(cfg, role, policy="always")
        row = {"id": "a", "kind": "report", "text": "r", "state": "waiting"}
        said = [team.rules(cfg, PROVIDERS, name) + json.dumps(team.tools(cfg, PROVIDERS, name)) + team.summary(team.tools(cfg, PROVIDERS, name))
                for name in PROVIDERS]
        said += [app.STOPPED_TURN, app.CONTINUE, app.NEWCOMER, approvals.DECLINED, approvals.LOOK_ONLY, inquiries.ALONE, inquiries.ASK_IN_TEXT,
                 outbox.FINISHED, outbox.LATE, outbox.EARLIER, outbox.words([row]), handover.HEAD, handover.LOOK_UP, handover.LEFT_OUT, handover.FOCUSED,
                 handover.snapshot("", {}, {"request": "x"}), helpers._reminder(["a.py"]), room.HEAD, team.LOOK_ONLY, team.ONE_BY_ONE, team.standing("x"),
                 meeting.PROPOSE, meeting.REVIEW, meeting.RESPOND, meeting.VERIFY, meeting.SUMMARIZE, agy_acp.SANDBOX_HINT, lead.READ_ONLY, lead.WRITABLE,
                 Worker.follow(None, [{"kind": "message", "text": "x"}])]
        advice = re.compile(r"(?i)\b(briefly|check once|verify|as needed|do not (?:repeat|retype|edit|change|commit|delegate|invent)|never (?:poll|guess)|"
                            r"make sure|be careful|you own|build on the report|keep your role)\b")
        for text in said:
            self.assertIsNone(advice.search(text), text)

    def test_what_the_next_ai_reads(self):
        plan = {"id": "p", "kind": "plan", "items": [["done", "a"], ["active", "b"], ["pending", "c"], ["failed", "d"]]}
        turn = {"request": "x" * 9000, "answers": [{"text": "Which?", "asked": True}], "stopped": True, "provider": "codex",
                "stop_reason": "사용 한도에 도달했습니다. 초기화 뒤 다시 시도하거나, 직접 다른 서비스를 선택하세요\n  내용: limit",
                "files": [f"{n}.py" for n in range(60)], "events": [
                    (0, "codex", "said"), (0, "", "more"), (1, "", "that"), (0, "step", {"helper": "", "step": plan}),
                    *((0, "helper", {"provider": "agy", "role": role, "ok": n == 0, "waiting": n == 1, "task": "t"})
                      for n, role in enumerate((*team.HELPERS.values(), team.OWN_WORK)))]}
        text = handover.recap([turn], 5)
        self.english(text)
        self.assertIn("limit", text)
        self.english(handover.recap([{**turn, "by_user": True}], 1))
        self.english(team.recap([("a", "b")]))
        self.english(questions.restated(planner.Plan("Go", "question", "normal", "auto", [], dialog=[{"question": {"text": "Which?"}, "answer": "that"}], added=[])))
        made = planner.Plan("a", "question", "normal", "auto", [Stage("대화", "chat", "codex", "m", "low")])
        planner.add_requests(made, 0, ["b"], turn=1)
        self.english(made.request)
        made.dialog = [{"answer": "yes"}]
        self.english(str(planner.remember_turn([], made, "done")))
        self.english(textutil.clip_middle("x" * 50, 10))

    def test_antigravity_stopping_without_a_word(self):
        self.addCleanup(activate, "ko")
        for language in ("ko", "en"):
            activate(language)
            for said, source in agy_acp.NOTICES.items():
                shown = str(ui(source))
                self.assertEqual(bool(HANGUL.search(shown)), language == "ko")
                self.assertEqual(questions.readable(said), shown)
                text = handover.recap([{"request": "a", "answers": [{"text": shown, "provider": "agy"}]}], 1)
                self.assertIn("Antigravity answered: " + said, text)
                self.english(text)
        for said in agy_acp.NOTICES:
            result = Result(True, "ok", text=said)
            self.english(team.report(Stage("코드 작성", "code", "agy", "m", "low"), result, 1).replace("·", ""))

    def test_a_declined_step_is_recognized_in_both_wordings(self):
        for text in (approvals.DECLINED, "사용자가 이 작업을 승인하지 않았습니다. 같은 요청을 반복하지 마세요."):
            self.assertTrue(steps._REFUSED.match(text))

    def test_the_window_keeps_the_users_language(self):
        self.addCleanup(activate, "ko")
        old = "하나\n\n[작업 중 추가 요청]\n둘\n[사용자 답변]\n셋\n[결과]\n넷\n…[가운데 12자 생략]…\n끝"
        new = ("하나\n\n[Added during the task]\n둘\n[The user's answers]\n셋\n[Result]\n넷\n…[12 characters left out]…\n끝")
        activate("ko")
        self.assertEqual((questions.readable(old), questions.readable(new)), (old, old))
        activate("en")
        shown = questions.readable(new)
        self.assertEqual(questions.readable(old), shown)
        self.assertIsNone(re.search("추가 요청|사용자 답변|결과|생략", shown))
        self.assertEqual(questions.readable("말 중간의 [결과] 는 그대로"), "말 중간의 [결과] 는 그대로")
        own = "로그\n[결과]\n[Result]\nok"  # the user's own lines in a request
        self.assertEqual(questions.readable(own, request=True), own)
        self.assertEqual(questions.readable("a\n\n[작업 중 추가 요청]\nb", request=True), f"a\n\n{planner.ADDED}\nb")

    def test_every_engine_message_has_an_english_text(self):
        """They reach the main AI as well, for example with a helper that failed."""
        known = {app.STOPPED_TURNS[0], steps._REFUSED.pattern, *planner.OLD_MARKS.values()}
        for file in sorted(Path(app.__file__).parent.glob("*.py")):
            tree = ast.parse(file.read_text("utf-8"))
            parts = {id(v) for n in ast.walk(tree) if isinstance(n, ast.JoinedStr) for v in n.values}
            for node in ast.walk(tree):
                if isinstance(node, ast.JoinedStr):
                    text = "".join(v.value if isinstance(v, ast.Constant) else
                                   # A part may bring its own words, like `name or "기본 모델"`.
                                   next((c.value for c in ast.walk(v) if isinstance(c, ast.Constant) and isinstance(c.value, str)
                                         and HANGUL.search(c.value)), "7") for v in node.values)
                elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in parts:
                    text = node.value
                else:
                    continue
                if text not in known and "액세스가? 거부" not in text:
                    self.assertIsNone(HANGUL.search(english(text)), f"{file.name}:{node.lineno} {text}")


class Sent(DesktopFixture):
    def test_claude_answers_in_a_read_only_chat_instead_of_planning(self):
        w = self.launch("claude")
        for mode in ("read", "auto"):
            w.composer.access.pick(mode)
            w.composer.access.activated.emit(w.composer.access.currentIndex())
            self.idle()
            self.send("Question")
            self.idle()
            args = self.turns("claude")[-1]["args"]
            rules = args[args.index("--append-system-prompt") + 1]
            self.assertEqual(args[args.index("--permission-mode") + 1], "plan" if mode == "read" else "auto")  # still enforced
            self.assertEqual("ExitPlanMode" in args, mode == "read")
            self.assertEqual(lead.READ_ONLY in rules, mode == "read")
            self.assertIn(lead.TITLE, rules)

    def test_every_client_gets_the_same_words_and_english_around_them(self):
        w = self.launch(*PROVIDERS)
        self.state(**{who: {"text": "ok"} for who in PROVIDERS})
        for who in (*PROVIDERS, *PROVIDERS):
            self.send("Next step for " + who, provider=who)
            self.idle()
            prompt = self.turns(who)[-1]["prompt"]
            self.assertIsNone(HANGUL.search(prompt), prompt)
            self.assertIn("Next step for " + who, prompt)
        self.assertEqual(w.session.journal.rounds, 6)

    def test_a_chat_stopped_by_an_earlier_version_still_reads_as_stopped(self):
        w = self.launch("codex")
        journal = SimpleNamespace(rounds=2, connect=w.session.journal.connect, sid="none")
        session = SimpleNamespace(journal=journal, history=[(q, s + "\n진행") for q, s in zip("ab", app.STOPPED_TURNS)])
        turns, _ = Archive.turns(session)
        self.assertEqual([(t["stopped"], t["progress"]) for t in turns.values()], [(True, "진행")] * 2)


if __name__ == "__main__":
    unittest.main()
