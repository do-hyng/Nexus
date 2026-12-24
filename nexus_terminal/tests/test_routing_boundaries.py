"""Regression tests for natural-language routing and stage ownership."""
import unittest

from nexus_terminal import planner


class RoutingBoundaries(unittest.TestCase):
    def test_conversation_continues_the_approved_kind_without_keyword_templates(self):
        def make(text, previous="code", **options):
            return planner.make_plan(text, ["claude", "codex", "agy"], lambda _: [], {},
                                     previous=previous, **options)

        for text in ("다른 색상으로 다시 꾸며서 바탕화면에 저장해줘", "새로 만들어줘", "색만 바꿔줘",
                     "모바일에서도 맞게 해줘", "그걸로", "그림은 여기서 3분의 1만큼 왼쪽으로",
                     "사용량 카드 추가해줘", "다시 만들어줄래?", "그럼 어디에서나 보이게 해줘",
                     "This time, charcoal with a little more breathing room."):
            for kind, name in (("code", "claude"), ("docs", "agy")):
                with self.subTest(text=text, kind=kind):
                    plan = make(text, kind)
                    step = plan.stages[0]
                    self.assertEqual((step.kind, step.provider, step.write, step.role),
                                     (kind, name, True, planner.FOLLOW_UP))
                    self.assertTrue(planner.build_prompt(plan, 0, [], []).endswith(text + "\n"))
        self.assertFalse(make("새로 만들어줘", None).writes)
        self.assertTrue(make("왜 안 되는지 찾아서 고쳐줘").writes)
        self.assertFalse(make("새로 만들어줘", kind="question").writes)
        self.assertEqual(make("다시 만들어줘", provider="codex").stages[0].provider, "codex")
        self.assertEqual(make("README.md 작성해줘").stages[0].kind, "docs")
        self.assertEqual(make("이 코드 리뷰해줘").stages[0].kind, "review")
        self.assertEqual(make("최신 AI 동향 조사해줘").stages[0].kind, "research")

    def test_conditional_edit_is_not_a_question(self):
        edit = "Fix the crash when the list is empty"
        self.assertEqual(planner.classify(edit, previous="code")[0], ["code"])
        for text in ("When does it crash?", "Tell me when to fix the crash", edit + "?",
                     edit + ", do not change any files", "Explain how to fix the crash when offline"):
            with self.subTest(text=text):
                plan = planner.make_plan(text, ["codex", "claude"], lambda _: [], {}, previous="code")
                self.assertFalse(plan.writes)

    def test_followup_explanations_and_explicit_restrictions_remain_read_only(self):
        for request in ("왜 이렇게 했어?", "이걸 어떻게 다시 만들어?", "디자인 변경 방법만 알려줘",
                        "그냥 느낌만 설명해줘", "새로 만드는 법 알려줘", "기존 파일은 건드리지 마",
                        "읽기 전용으로 코드 보여줘", "코드 수정하지 말고 아이디어만 말해줘",
                        "기능을 추가해도 돼?", "이렇게 해도 돼?", "안녕", "그만", "고마워", "사용량은",
                        "no tools, just explain", "Don't edit any files", "Why change the layout?"):
            with self.subTest(request=request):
                plan = planner.make_plan(request, ["codex", "claude"], lambda _: [], {}, previous="code")
                self.assertFalse(plan.writes)

    def test_separate_document_and_implementation(self):
        request = ("작은 파이썬 모듈 scale.py를 구현해줘. 두 배 값을 반환하는 double(x) 함수 하나만 필요해. "
                   "파일을 직접 읽고 코드 리뷰한 뒤 README.md 문서에 double(7) 호출과 반환값을 작성해줘. "
                   "scale.py와 README.md만 생성하고 커밋, 설치, 웹 검색은 하지 마.")
        plan = planner.make_plan(request, ["codex", "claude", "agy"], lambda p: [], {})
        self.assertEqual([s.kind for s in plan.stages], ["code", "review", "code", "review", "docs"])
        self.assertEqual([s.write for s in plan.stages], [True, False, True, False, True])
        self.assertEqual([s.only_if_issues for s in plan.stages], [False, False, True, True, False])
        self.assertFalse(any(s.web for s in plan.stages))
        self.assertIn("문서 파일은 절대로 만들거나 수정하지 않는다", planner.build_prompt(plan, 0, [], []))
        self.assertTrue(planner.build_prompt(plan, 0, [], []).rstrip().endswith(request))

    def test_service_routing(self):
        cases = {
            "웹 만들어줘": ["code"],
            "프론트엔드 디자인 개선해줘": ["code"],
            "모델을 5.6으로 바꿔줘": ["code"],
            "README.md를 작성하고 검토해줘": ["docs", "review"],
            "리드미 작성해줘": ["docs"],
            "새 웹 앱을 설계하고 테스트, 리뷰, 문서까지 만들어줘": ["code", "docs"],
            "기존 코드 수정하지 말고 구현 방법만 설명해줘": ["question"],
            "이 함수 구현 방법이 궁금해": ["question"],
            "앱 개발해줘, 웹 검색 없이": ["code"],
            "현재 코드는 변경하지 마. 웹 디자인 개선 방법을 설명해줘": ["question"],
        }
        for q, kinds in cases.items():
            with self.subTest(q=q):
                self.assertEqual(planner.classify(q)[0], kinds)
        self.assertEqual(planner.classify("로그인 기능 구현해줘. 답변 짧게")[1], "normal")
