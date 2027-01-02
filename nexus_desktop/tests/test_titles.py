"""The main AI names a new chat with the first line of its first message."""
import unittest

from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_terminal import lead, providers
from nexus_terminal.config import PROVIDERS


class Reading(unittest.TestCase):
    def collect(self, on_title=True):
        self.titles, self.shown, self.drafts = [], [], []
        col = providers.Collector("codex", on_message=lambda p, t: self.shown.append(t) or True,
                                  on_draft=lambda p, t: self.drafts.append(t),
                                  on_title=self.titles.append if on_title else None)
        return col

    def test_the_line_never_shows_while_it_is_written(self):
        col = self.collect()
        text = "<title>달력 앱 만들기</title>\n먼저 구조를 살펴보겠습니다. 그리고"
        for end in range(1, len(text) + 1):
            col._drafted = 0
            col.draft(text[:end], fresh=True)
        self.assertFalse([d for d in self.drafts if "<" in d or "달력" in d])
        self.assertTrue(self.drafts[-1].startswith("먼저"))
        col.message(text)
        self.assertEqual((self.titles, self.shown), (["달력 앱 만들기"], ["먼저 구조를 살펴보겠습니다. 그리고"]))

    def test_a_repeated_title_during_a_draft_or_stop_cannot_rename_the_chat(self):
        col = self.collect()
        col.message("<nexus-title>달력</nexus-title>\n시작합니다.")
        line = "<nexus-title>다른 제목</nexus-title>\n이어서 작성하고 있습니다."
        for part in line:
            col._drafted = 0
            col.draft(part)
        col.keep_draft()
        self.assertEqual(self.titles, ["달력"])
        self.assertTrue(self.drafts)
        self.assertFalse(any("<" in t or "제목" in t for t in self.drafts))
        self.assertEqual(self.shown, ["시작합니다.", "이어서 작성하고 있습니다."])
        self.assertEqual(self.collect(on_title=False).named(line), line)

    def test_other_text_is_left_alone(self):
        col = self.collect()
        for text in ("HTML의 <title>제목</title> 태그를 고쳤습니다.", "<title>\n", "```html\n<title>x</title>\n```"):
            self.assertEqual(col.named(text), text)
        self.assertEqual(self.titles, [])
        col = self.collect()
        col.message("<title>이름</title>\n시작합니다.")
        second = "<title>Home</title>\n이 줄을 넣으세요."
        col.message(second)
        col._drafted = 0
        col.draft(second + " ", fresh=True)
        self.assertEqual((self.titles, self.shown), (["이름"], ["시작합니다.", second]))
        self.assertTrue(self.drafts[-1].startswith("<title>Home</title>"))
        self.assertEqual(col.named("<title>이름</title>\n시작합니다."), "시작합니다.")  # the final text repeats the first message
        self.assertEqual(self.collect(on_title=False).named("<title>a</title>b"), "<title>a</title>b")  # a helper's report


class Naming(DesktopFixture):
    def name(self, sid):
        return next(e["title"] for e in self.win.entries if e["id"] == sid)

    def test_each_main_client_can_name_the_chat(self):
        w = self.launch(*PROVIDERS)
        for who in PROVIDERS:
            with self.subTest(who):
                self.state(**{who: {"update": "<title>할 일 앱 만들기</title>\n시작할게요.", "text": "완성했습니다."}})
                w.new()
                self.idle()
                self.send("음 그 있잖아 할 일 적는 페이지 하나만 만들어줘", provider=who)
                self.idle()
                sid = w.active_id
                self.wait(lambda: self.name(sid) == "할 일 앱 만들기")
                self.assertEqual(w.chat.caption, "할 일 앱 만들기")
                turns, _ = w.session.open_saved(sid)
                self.assertNotIn("<title>", str(turns))
                self.assertIn("시작할게요.", str(turns))
                self.send("다음 질문", provider=who)
                self.idle()
                self.assertEqual(self.turns(who)[-1]["prompt"], "다음 질문")
        self.assertIn(lead.TITLE, self.connections()[0]["rules"])
        self.assertEqual(self.turns("agy")[0]["prompt"], "음 그 있잖아 할 일 적는 페이지 하나만 만들어줘")
        self.assertIn(lead.AGY_TITLE, self.connections("agy")[0]["append"])

    def test_only_the_first_message_of_a_conversation_loses_the_line(self):
        for who in PROVIDERS:
            with self.subTest(who):
                self.state(**{who: {"text": "<title>이름</title>\n첫 답"}})
                w = self.launch(*PROVIDERS)
                self.send("하나", provider=who)
                self.idle()
                self.assertEqual(w.activity.answers[-1]["text"], "첫 답")
                code = "<title>Home</title>\n이 줄을 넣으세요."
                self.state(**{who: {"text": code}})
                w.session.pool.close(who)  # the double reads its lines when it starts
                self.send("HTML 첫 줄은?", provider=who)
                self.idle()
                self.assertEqual(w.activity.answers[-1]["text"], code)
                self.assertFalse(any("untitled" in link for link in w.session.journal.links.values()))
                w.close()

    def test_the_first_name_and_the_users_name_stay(self):
        self.state(codex={"text": "<title>첫 이름</title>\n네."}, claude={"text": "<title>둘째 이름</title>\n네."})
        w = self.launch("codex", "claude")
        self.send("안녕", provider="codex")
        self.idle()
        sid = w.active_id
        self.assertEqual(w.activity.answers[-1]["text"], "네.")
        self.send("이제 네가 해줘", provider="claude")
        self.idle()
        self.wait(lambda: self.name(sid) == "첫 이름")
        w.update_library(lambda lib, v: lib.thread(sid, version=v, title="내가 정한 이름"), "")
        self.wait(lambda: self.name(sid) == "내가 정한 이름")
        w.update_library(lambda lib, v: lib.thread(sid, version=v, title=None), "")
        self.wait(lambda: self.name(sid) == "첫 이름")  # an empty name brings the automatic one back

    def test_a_name_may_hold_angle_brackets(self):
        self.state(codex={"text": "<title>vector<int> 오류</title>\n고쳤습니다."})
        w = self.launch("codex")
        self.send("하나")
        self.idle()
        self.wait(lambda: self.name(w.active_id) == "vector<int> 오류")
        self.assertEqual(w.activity.answers[-1]["text"], "고쳤습니다.")

    def test_an_opened_chat_keeps_its_name_and_a_page_its_title(self):
        page = "<title>Home</title>\n<body>"
        self.state(codex={"text": "답"}, claude={"text": "<title>새 이름</title>\n답"}, agy={"text": page})
        w = self.launch(*PROVIDERS)
        self.send("처음 요청", provider="codex")
        self.idle()
        sid = w.active_id
        w.close()
        w = self.launch()
        w.restore(sid)
        self.idle()
        self.send("이어서", provider="claude")
        self.idle()
        self.assertEqual((self.name(sid), w.activity.answers[-1]["text"]), ("처음 요청", "답"))
        self.send("페이지 줘", provider="agy")  # it was not asked for a title, so the line is part of the answer
        self.idle()
        self.assertEqual(w.activity.answers[-1]["text"], page)

    def test_a_title_that_comes_after_a_stop_is_still_taken_out(self):
        for who in ("codex", "claude"):
            with self.subTest(who):
                self.state(**{who: {"mode": "await_addition", "delay": 20}})
                w = self.launch(*PROVIDERS)
                self.send("하나", provider=who)
                self.wait(lambda: w.accept and w.state == "running" and self.turns(who))
                w.stop()
                self.idle()
                self.state(**{who: {"text": "< title>이름</title>\n이어서 합니다."}})
                self.send("계속", provider=who)
                self.idle()
                self.assertEqual(w.activity.answers[-1]["text"], "이어서 합니다.")
                w.close()

    def test_without_a_name_the_request_stays_the_title(self):
        w = self.launch("codex")
        self.send("보고서 정리")
        self.idle()
        self.wait(lambda: self.name(w.active_id) == "보고서 정리")
