"""Synthetic transcripts only. A completed page must not pull another archived turn."""
import re
from unittest import TestCase

from nexus_desktop import handover, room
from nexus_terminal import outbox, planner


def guarded(*rows):
    yield from rows
    raise AssertionError("read past the page")


class Room(TestCase):
    def test_only_chat_local_selectors_and_strict_types(self):
        for args in (None, [], {"query": None}, {"query": True}, {"query": " \n"}, {"query": "x" * 201},
                     {"turn": True}, {"turn": 0}, {"turn": 2.0}, {"turn": None}, {"offset": -1}, {"offset": False},
                     {"offset": "0"}, {"session": "other"}, {"chat": "other"}, {"query": "x", "path": "."}):
            with self.subTest(args=args):
                self.assertEqual(room.recall(args, guarded()), room.INVALID)

    def test_old_middle_matches_have_context_original_words_and_authors(self):
        body = "시작" * 10_000 + "left [A+]. 안녕 right" + "trailing" * 3000
        row = {"request": body, "answers": [{"provider": "codex", "text": body}],
               "events": [(0, "", "정정 " + body)], "reports": [{"provider": "agy", "text": body}]}
        newer = [(n, {"request": "aaZ 안녕"}) for n in range(203, 3, -1)]
        result = room.recall({"query": "[a+]. 안녕"}, [*newer, (3, row)])
        self.assertEqual(result.count("[Turn 3 | past"), 4)
        self.assertEqual(result.count("left [A+]. 안녕 right"), 4)
        self.assertIn("Codex", result)
        self.assertIn("Antigravity helper report", result)
        self.assertLessEqual(len(result), room.BUDGET)
        self.assertNotIn("aaZ", result)
        self.assertNotIn("left", room.recall({"query": "[a+].", "turn": 4}, guarded(*newer)))
        offset = int(re.findall(r"text position (\d+)", result)[-1])
        page = room.recall({"turn": 3, "offset": offset}, guarded((3, row)))
        self.assertIn("Antigravity helper report", page)
        self.assertIn("left [A+]. 안녕 right", page)

    def test_full_turn_keeps_public_messages_files_and_helper_results_in_order(self):
        added = "second correction"
        row = {"request": "initial\n\n" + planner.ADDED + "\n" + added, "sizes": [len(added)], "added": [1],
               "answers": [{"provider": "claude", "text": "Which?", "asked": True},
                           {"provider": "codex", "text": "Final", "files": ["src/app.py"]}],
               "events": [(0, "claude", "Working"), (0, "", "first correction"), (1, "", "Bold"),
                          (1, "", "third correction"), (1, "helper", {"provider": "agy", "state": "limited",
                           "changed": ["check.py"], "task": "internal task"})],
               "reports": [{"provider": "agy", "text": "Public result"}]}
        text = room.recall({"turn": 2}, guarded((4, {"request": "ignored"}), (2, row)))
        words = ("initial", "Working", "first correction", "Which?", "Bold", added, "third correction",
                 "limited", "check.py", "Final", "src/app.py", "Public result")
        positions = [text.index(word) for word in words]
        self.assertEqual(positions, sorted(positions))
        self.assertEqual(room.recent_user(row), ["initial", "first correction", "Bold", added, "third correction"])
        self.assertNotIn("internal task", text)
        self.assertIn("third correction", room.recall({}, [(2, row)]))

    def test_page_boundaries_reassemble_exact_bodies_and_label_continuations(self):
        user = "continue\n" * 750
        answer = "문장 + words\n" * 1_100
        row = {"request": user, "answers": [{"provider": "codex", "text": answer}]}
        offset, bodies = 0, []
        for _ in range(10):
            result = room.recall({"turn": 8, "offset": offset}, guarded((8, row)))
            self.assertLessEqual(len(result), room.BUDGET)
            text, _, footer = result.partition("\n\nContinue with")
            pieces = re.split(r"\n\n\[Turn 8 \| past \| (?:User|Codex) \| text position \d+\]\n", text)
            self.assertEqual(pieces[0], room.HEAD)
            bodies.extend(pieces[1:])
            if not footer:
                break
            offset = int(re.search(r"offset=(\d+)", footer)[1])
            self.assertEqual(offset, sum(map(len, bodies)))
        self.assertEqual("".join(bodies), user + answer)

    def test_search_and_recent_stop_without_probing_the_next_page(self):
        rows = [(n, {"request": "needle " + str(n), "live": n == 20}) for n in range(20, 0, -1)]
        for args in ({}, {"query": "needle"}):
            result = room.recall(args, guarded(*rows[:8]))
            self.assertIn("Turn 20 | live", result)
            self.assertIn("offset=8", result)
            second = room.recall({**args, "offset": 8}, guarded(*rows[:16]))
            self.assertIn("Turn 12 | past", second)
            self.assertNotIn("Turn 13", second)
        matches = {"live": True, "reports": [{"provider": "claude", "text": f"needle {n}"} for n in range(10)]}
        result = room.recall({"query": "needle", "turn": 9, "offset": 8}, guarded((9, matches)))
        self.assertIn("needle 8", result)
        self.assertNotIn("needle 7", result)
        self.assertIn("Turn 9 | live | Claude helper report", result)

    def test_short_recovery_and_private_fields_never_become_messages(self):
        brief = "\n".join((planner.REPLIED, "Which?", "→ blue", planner.ADDED, "use green", planner.RESULT, "private-note"))
        row = {"short": True, "stopped": True, "progress": brief, "request": "Keep original", "prompt": "private-prompt",
               "answers": [{"role": "system", "text": "private-system"}],
               "events": [(0, "step", {"output": "private-output"}), (0, "thought", "private-thought"),
                          (0, "helper", {"task": "private-task", "changed": ["/private-directory/ok.py"]}),
                          None, (0, "codex", {"text": "private-object"})],
               "reports": [{"private": True, "text": "private-report"},
                           {"provider": "claude", "text": "password=private-synthetic-example"}]}
        self.assertEqual(room.recent_user(row), ["Keep original", "blue", "use green"])
        for args in ({}, {"query": "private-"}, {"turn": 4}):
            text = room.recall(args, [(4, row)])
            self.assertNotIn("private-", text)
        self.assertIn("ok.py", room.recall({"turn": 4}, [(4, row)]))

    def test_full_summary_pages_filter_credentials_before_search_and_clipping(self):
        marker = "private" * 4
        text = "x" * 84 + " Bearer " + marker + " " + "first\n" * 200
        row = {"request": text, "events": [(0, "", text)], "stopped": True,
               "reports": [{"provider": "agy", "text": text}]}
        rows = [(2**63 - i, row) for i in range(1, 9)]
        summary = room.recall({}, guarded(*rows))
        self.assertIn("stopped", summary)
        self.assertLessEqual(len(summary), room.BUDGET)
        self.assertNotIn("private", summary)
        self.assertNotIn("Turn ", room.recall({"query": marker}, rows))
        self.assertNotIn("Turn ", room.recall({"turn": 7}, guarded((7, {"private": True}))))

    def test_lookalike_separator_and_summary_replies_keep_their_speakers(self):
        request = "Quote this\n\n" + planner.ADDED + "\nverbatim"
        self.assertEqual(room.recent_user({"request": request, "sizes": []}), [request])
        brief = "\n".join((planner.REPLIED, "Which?", "→ yes", planner.RESULT, "answer text"))
        row = {"request": "question", "short": True, "answers": [{"text": brief}]}
        self.assertEqual(room.recent_user(row), ["question", "yes"])
        text = room.recall({"turn": 5}, guarded((5, row)))
        self.assertLess(text.index("Which?"), text.index("yes"))
        self.assertLess(text.index("yes"), text.index("answer text"))


class SharedHandover(TestCase):
    @staticmethod
    def turn(request, answer="done", correction=""):
        return {"request": request, "answers": [{"provider": "codex", "text": answer}],
                "events": [(0, "", correction)] if correction else []}

    def test_short_constraints_and_latest_long_request_fit_together(self):
        short = "배포는 내가 말할 때까지 보류"
        latest = "Keep this exactly: " + "한" * 3200 + "end"
        self.assertEqual(len(latest), 3222)
        rows = {n: self.turn(short, "a" * 1000) for n in range(1, 61)}
        rows[61] = self.turn(latest, "a" * 1000, "latest correction")
        text = handover.shared(rows, 61, [], "question")
        self.assertLessEqual(len(text), handover.BUDGET)
        self.assertEqual(text.count(short), 60)
        self.assertLess(text.index("[Turn 1]"), text.index("[Turn 61]"))
        self.assertLess(text.index(latest), text.index("latest correction"))

    def test_middle_match_and_all_short_corrections_with_many_long_turns(self):
        request = "x" * 6000 + " MATCHME important " + "z" * 6000
        turns = {n: self.turn(request, "a" * 15_000, f"correction {n}") for n in range(1, 61)}
        text = handover.shared(turns, 60, [], "matchme")
        self.assertLessEqual(len(text), handover.BUDGET)
        self.assertEqual(text.count("User: correction "), 60)
        self.assertLess(text.index("[Turn 60 | earlier user excerpt]"), text.index("User: correction 60"))
        self.assertIn("MATCHME important", text)

    def test_same_match_position_in_different_messages_and_numbered_held_words(self):
        def body(tag):
            return "x" * 8000 + " MATCHME " + tag + " " + "z" * 8000
        turns = {1: self.turn(body("Z-early"), correction=body("A-later"))}
        text = handover.shared(turns, 1, [], "matchme")
        self.assertLess(text.index("Z-early"), text.index("A-later"))
        pending = outbox.add([], outbox.MESSAGE, body("Z-early"), outbox.name(0, 1))
        text = handover.shared(turns, 1, [pending], "matchme")
        self.assertNotIn("Z-early", text)
        self.assertLess(text.index(handover.HELD), text.index("A-later"))

    def test_held_reports_match_by_job_and_turn_even_when_words_repeat(self):
        reports = [{"job": job, "provider": "agy", "text": "same result"} for job in ("research-1", "research-2")]
        turns = {n: {"request": "check", "reports": reports} for n in (1, 2)}
        row = outbox.add([], outbox.REPORT, "same result", outbox.name("research-1", 2))
        earlier, latest = handover.shared(turns, 2, [row], "").split("[Turn 2]")
        self.assertEqual((earlier.count("same result"), latest.count("same result")), (2, 1))
        text = room.recall({"turn": 2}, [(2, turns[2])])
        self.assertEqual(text.count("same result"), 2)
        self.assertNotIn("research-", text)

    def test_handoff_and_helper_context_use_only_public_fields(self):
        turn = self.turn("password=private-token", "password=private-secret", "updated request")
        turn.update(stopped=True, progress="private-recovery",
                    reports=[{"private": True, "text": "private-report"}, {"provider": "agy", "text": "public report"}])
        turn["events"].extend([(0, "step", {"output": "private-output"}), (0, "tool", "private-args"),
                               (0, "helper", {"provider": "claude", "task": "private-task", "reason": "private-reason"})])
        for text in (handover.shared({1: turn}, 1, [], "private"), handover.snapshot("", {1: turn}, turn)):
            self.assertNotIn("private-", text)
            self.assertIn("updated request", text)
            self.assertIn("public report", text)
