"""A list in a short record ends before the next part of the conversation."""
from nexus_desktop.engine import edit_preferences
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_desktop.widgets import TextView
from nexus_terminal import planner


class ShortSummary(DesktopFixture):
    def test_result_after_a_list_in_a_reopened_chat(self):
        w = self.launch(language="en")
        options = "1. Minimal\n2. Bold"
        result = "I made the website with a map.\n\nOpen the site in your browser."
        for language, mark in (("en", "[Result]"), ("ko", "[결과]")):
            w.save(lambda cfg: edit_preferences(cfg, language=language, history=False))
            for kind in ("unanswered", "reply", "addition", "plain"):
                with self.subTest(language=language, kind=kind):
                    plan = planner.Plan("Design a site", "question", "normal", "auto", [])
                    if kind != "plain":
                        plan.dialog.append({"question": {"text": "Which style?\n" + options},
                                            "answer": "" if kind == "unanswered" else "Use these:\n" + options})
                    if kind == "addition":
                        planner.add_requests(plan, 0, ["Also try:\n" + options])
                    request, summary = planner.remember_turn([], plan, result)[0]
                    list(w.draw_turns([{"request": request, "short": True,
                                        "answers": [{"role": "저장된 요약", "text": summary}]}]))
                    body = [v for v in w.thread_view.findChildren(TextView) if not v.user][-1]
                    if kind == "plain":
                        self.assertEqual(body.raw, result)
                        continue
                    self.assertTrue(body.raw.startswith("["))
                    self.assertIn("\n\n" + mark, body.raw)
                    if kind == "addition":
                        added = planner.OLD_MARKS[planner.ADDED] if language == "ko" else planner.ADDED
                        self.assertIn("\n\n" + added, body.raw)
                    doc = body.document()
                    self.assertIsNotNone(doc.find("Bold").block().textList())
                    for words in (*result.split("\n\n"), mark):
                        cursor = doc.find(words)
                        self.assertFalse(cursor.isNull(), body.raw)
                        self.assertIsNone(cursor.block().textList(), cursor.block().text())
