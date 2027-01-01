"""A different client takes over a long or partly damaged conversation."""
import sqlite3
import threading
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from nexus_desktop import handover, room
from nexus_desktop.engine import Archive, DesktopSession
from nexus_terminal import outbox, planner, team
from nexus_terminal.sessions import seal


def turn(request, answer):
    return {"request": request, "answers": [{"provider": "claude", "text": answer}]}


class Overflow(TestCase):
    def test_older_stopped_request_stays_marked_after_takeover_and_search(self):
        rows = [turn("Draw the map", "Ready"), dict(turn("Publish it", ""), stopped=True, by_user=True)]
        rows += [turn(f"Page {n}", "History " * 350) for n in range(30)]
        text = handover.recap(rows, len(rows), numbers=range(1, len(rows) + 1), search=True)
        self.assertIn("2: [stopped]", text)
        self.assertEqual(text.count("Publish it"), 1)
        self.assertIn("stopped", room.recall({"turn": 2}, [(2, rows[1])]))

    def test_older_replies_corrections_and_held_words(self):
        rows = [turn("첫 요청", "가" * 1700 + "1번은 14개, 2번은 50개입니다."), turn("2번으로", "accepted"),
                turn("x" * 105 + "keep exactly\nboth lines", "done")]
        rows[1]["events"] = [(0, "", "keep this addition"), (0, "", "delivered separately")]
        rows[2]["answers"].insert(0, {"text": "Which colour?", "asked": True})
        rows[2]["events"] = [(1, "", "indigo"), (1, "", "and white")]
        rows += [turn("다음 " + "나" * 85, "a" * 2200) for _ in range(36)]
        held = [[] for _ in rows]
        outbox.add(held[1], outbox.MESSAGE, "delivered separately", outbox.name(2, 9))
        text = handover.recap(rows, len(rows), held, numbers=range(8, 8 + len(rows)), search=True)
        for words in ("50개입니다.", "2번으로", "keep this addition", handover.HELD, rows[2]["request"],
                      "Which colour?", "indigo", "and white", "answered and decided"):
            self.assertEqual(text.count(words), 1, words)
        self.assertNotIn("delivered separately", text)
        self.assertLess(text.index("50개"), text.index("2번으로"))
        self.assertLess(len(text), 12_000)

    def test_old_summary_does_not_turn_held_replies_into_an_ai_quote(self):
        plan = planner.Plan("first", "question", "normal", "auto", [])
        plan.dialog = [{"question": {"text": "Pick a day?"}, "answer": "Friday"}]
        [(q, a)] = planner.remember_turn([], plan, "Shall I do it weekly?")
        rows = [{}, turn("yes", "done"), *[turn("next", "a" * 3000) for _ in range(28)]]
        held = [[] for _ in rows]
        outbox.add(held[0], outbox.ANSWER, "Pick a day?" + outbox.ANSWERED + "Friday", "legacy")
        for flags in ({"short": True}, {}):  # older records only have the summary role
            rows[0] = {"request": q, "answers": [{"role": "저장된 요약", "text": a}], **flags}
            text = handover.recap(rows, len(rows), held, numbers=range(1, 31), search=True)
            self.assertIn("weekly?", text)
            self.assertEqual(text.count(handover.HELD), 1)
            self.assertNotIn("Friday", text)
            self.assertNotIn(planner.REPLIED, text)

    def test_denial_survives_answer_and_search_without_disclosing_arguments(self):
        row = turn("make it", "partial result")
        row["answers"][0]["denials"] = ["private command"]
        rows = [row] + [turn("next", "x" * 2500)] * 28
        for text in (handover.recap([row], 1), handover.recap(rows, len(rows), numbers=range(1, 30), search=True),
                     *(room.recall(args, [(1, row)]) for args in ({}, {"query": "partial"}, {"turn": 1}))):
            self.assertIn("actions were blocked", text)
            self.assertNotIn("private command", text)

    def test_unreadable_between_turns_compaction_and_different_gaps(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE desktop_turns (sid, round, body)")
        final = dict(turn("last", "done"), events=[None, [0, "", "late correction"]])
        damaged = dict(turn("broken", "discard"), answers=[None], events=[None])
        for n, row in enumerate((turn("first", "ok"), None, turn(planner.COMPACT, ""), damaged, final), 1):
            db.execute("INSERT INTO desktop_turns VALUES ('a', ?, ?)", (n, seal(row) if row else b"broken"))
        session = SimpleNamespace(journal=SimpleNamespace(rounds=5, sid="a", connect=lambda: db), unrecorded=[], last_request="",
                                  preserve=True, cancel=threading.Event(), history=[("fourth", "fragment"), ("last", "done")],
                                  pool=SimpleNamespace(lead=SimpleNamespace(tools=[{"name": team.RECALL}])))
        text = DesktopSession.recap(session, 5)
        self.assertLess(text.index("first"), text.index("[Turn 2]"))
        self.assertLess(text.index("unreadable"), text.index("fourth"))
        self.assertIn("recovery summary", text)
        self.assertNotIn("recall tool", text)
        self.assertNotIn("[Turn 3]", text)
        self.assertNotIn("[Turn 2]", DesktopSession.recap(session, 3))
        self.assertEqual(Archive.turns(session)[0][5]["events"], [[0, "", "late correction"]])
        self.assertIn("unreadable", handover.recap([{"unreadable": True}], 1, numbers=[2]))
        self.assertIn("could not be read", room.recall({"turn": 2}, Archive.searchable(session)))
        self.assertIn("Turn 2 | past | unreadable", room.recall({}, Archive.searchable(session)))

    def test_invalid_events_keep_real_additions_and_empty_answer_status(self):
        row = turn("first", "")
        row["events"] = [None, [0], (0, "", "correction"), ["bad", [], "bogus"]]
        text = handover.recap([row], 1)
        self.assertIn("correction", text)
        self.assertIn("finished without an answer", text)
        self.assertNotIn("bogus", text)
        self.assertEqual(handover.progress(row), "")

    def test_excerpts_are_literal_and_skip_private_fields_and_reports(self):
        rows = [turn("first", "x" * 1400 + "\n\n동기화는 37초.\n\n" + "y" * 1400)]
        rows += [turn("next", "a" * 3000)] * 28
        rows[0]["reports"] = [{"text": "동기화 hidden"}]
        rows[0]["answers"].append({"private": True, "text": "동기화 private"})

        def recap(request):
            return handover.recap(rows, len(rows), numbers=range(7, 36), search=True, request=request)
        with patch.object(handover, "EXCERPTS", 0):
            self.assertNotIn("37초", recap("동기화를 변경"))
        text = recap("동기화를 변경")
        self.assertIn("동기화는 37초.", text)
        self.assertNotIn("동기화 hidden", text)
        self.assertNotIn("동기화 private", text)
        self.assertNotIn("37초", recap("go on"))
        self.assertLessEqual(len(text), handover.BUDGET)

    def test_named_revisions_are_quoted_in_order_only_for_that_setting(self):
        for key in ("shipping_free_minimum", "무료배송기준"):
            rows = [turn("item", "filler " * 200 + "\n\n" + key + ": " + v + "\n\n" + "later " * 200)
                    for v in ("58003", "43187", "37841")]
            rows[-1]["answers"].append({"private": True, "text": key + " = 98709"})
            rows += [turn("next page " + str(i), "later " * 450) for i in range(35)]
            rows[-2]["request"] = "Correction: use 36917"

            def recap(q):
                return handover.recap(rows, len(rows), numbers=range(1, len(rows) + 1), search=True, request=q)
            text = recap("What is " + key + "?")
            self.assertIn("[Turn 3, AI excerpt]", text)
            self.assertLess(text.index("43187"), text.index("37841"))
            self.assertLess(text.index("37841"), text.index("36917"))
            self.assertNotIn("98709", text)
            self.assertNotIn("37841", recap("go on"))
            self.assertLessEqual(len(text), handover.BUDGET)
            fixed = [(n, rows[0]) for n in range(3)]
            self.assertEqual(handover._excerpts(fixed, key, 2000, ""), "")

    def test_six_subjects_keep_sentences_lines_and_tables_under_one_limit(self):
        facts = ["동기화는 37초.", "帳簿設定を保存します。", "- lease_renewal = 19", "| shard_fanout | 13 |",
                 "~~~toml\nmanifest_codec = 'utf-16le'\n~~~", "Archive integrity requires a checksum."]
        rows = []
        for i, fact in enumerate(facts):
            # A fixed-width slice would leave "3" in one passage and "7초" in the next.
            prefix = "a" * (319 - fact.index("37") - 2 if i == 0 else 304)
            boundary = ". " if i in (0, 5) else "。" if i == 1 else "\n"
            rows.append(turn("Review this component", prefix + boundary + fact + "\n\n" + "filler " * 400))
        rows.extend([turn("Next", "filler " * 400)] * 20)

        def recap(request):
            return handover.recap(rows, len(rows), numbers=range(101, 127), request=request, search=True)

        base = recap("")
        text = recap("동기화를 바꿔. 帳簿設定は？ Lease_renewal, shard_fanout, manifest_codec, ARCHIVE integrity?")
        self.assertEqual(text.count("AI excerpt]"), 6)
        self.assertLessEqual(len(text) - len(base), handover.EXCERPTS)
        for fact in facts:
            self.assertEqual(text.count(fact), 1)
        for words in ("Please carry on.", "go on", "이어서 진행해줘", "좋아 계속해", "そのまま続けて。", "Write an unrelated email."):
            self.assertEqual(recap(words), base, words)

    def test_only_distinct_relevant_passages_fit_and_small_gaps_stay_unchanged(self):
        same = "Compression dictionary size is fixed."
        other = "Checksum algorithm remains unchanged."
        rows = [(n, turn("First", same + "\n\n" + other)) for n in range(1, 4)]
        query = "Compression dictionary and checksum algorithm"
        self.assertFalse(handover._excerpts(rows, query, 2000, ""))
        self.assertFalse(handover._excerpts(rows[:1], query, 20, ""))
        text = handover._excerpts(rows[:1], query, 2000, same)
        self.assertIn(other, text)
        self.assertNotIn(same, text)
        self.assertEqual(handover.recap([rows[0][1]], 1, numbers=[1], search=True, request=query),
                         handover.recap([rows[0][1]], 1))

    def test_two_decisions_in_one_answer_survive_beside_a_short_reply(self):
        first = "Lease renewal takes 19 seconds."
        second = "Archive integrity requires a checksum."
        choice = "Keep 14 or 50 backup copies?"
        answer = "\n\n".join((first, first, "details " * 160, second, "details " * 160, choice))
        rows = [turn("Review the release", answer), turn("50", "Agreed.")]
        rows += [turn("Next", "filler " * 400)] * 38
        query = "Check lease renewal, archive integrity and backup copies."
        text = handover.recap(rows, len(rows), numbers=range(7, 47), search=True, request=query)
        self.assertEqual(text.count("[Turn 7, AI excerpt]"), 2)
        self.assertEqual([text.count(fact) for fact in (first, second, choice)], [1, 1, 1])
        self.assertLess(text.index(first), text.index(second))
        self.assertLessEqual(len(text), handover.BUDGET)

    def test_quoted_choice_does_not_pull_in_an_old_proposal_or_a_shared_verb(self):
        choice = "Keep 14 or 50 backup copies?"
        rows = [(7, turn("Backup policy", "Start with 14 backup copies.\n\n" + choice)),
                (9, turn("Layout", "Two forms would double the maintenance.")),
                (12, turn("Connections", "The network timeout is 37 seconds."))]
        text = handover._excerpts(rows, "Double the network timeout and keep the agreed backup copies.", 2000,
                                  choice + "\nUser: 50")
        self.assertIn("37 seconds", text)
        self.assertNotIn("maintenance", text)
        self.assertNotIn("14 backup", text)

    def test_400_turns_and_a_very_long_message_with_and_without_recall(self):
        turns = [turn(f"old {n}", "answer" * 180) for n in range(399)] + [turn("start" + "a" * 90_000 + "end", "ok")]
        for search, limit in ((True, handover.BUDGET), (False, handover.WIDE)):
            rows = handover.within(reversed(list(enumerate(turns, 1))))
            numbers, kept = zip(*reversed(rows))
            text = handover.recap(kept, 400, numbers=numbers, search=search)
            self.assertLessEqual(len(text), limit)
            self.assertIn("[Turn 400]", text)
            self.assertIn("start", text)
            self.assertIn("end", text)
            self.assertEqual("recall tool" in text, search)
