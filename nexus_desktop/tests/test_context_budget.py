"""Only a reliable last window and a named subject can shorten an otherwise complete handover."""
import copy
import os
from unittest import TestCase, mock

from nexus_desktop import handover
from nexus_desktop.engine import DesktopSession, edit_preferences
from nexus_terminal import providers, team
from nexus_terminal.config import ConfigStore
from nexus_terminal.tests import test_nexus_terminal


def records(count=22, text="Shipment results. "):
    return [{"request": f"Keep clause {i}. Compare the draft shipment list against the warehouse records for this group.", "answers": [
        {"provider": "claude", "text": text * 38 + f"middle{i}|" + text * 38}]} for i in range(count)]


def recap(rows, *, free=100_000, query="Check rules.py", search=True):
    return handover.recap(rows, len(rows), numbers=range(1, len(rows) + 1), search=search,
                          request=query, free_tokens=free)


class ContextBudget(TestCase):
    def test_ignore_missing_invalid_or_different_model_measurements(self):
        for sizes in (None, [], 22, {}, [300, False], [0, 0], [800, 900], [1.5, 1], [10, 0]):
            self.assertIsNone(handover.remaining({"model": "a", "window": sizes}, "a"))
        link = {"model": "a", "window": [100000, 80000]}
        self.assertEqual(handover.remaining(link, "a"), 20000)
        self.assertIsNone(handover.remaining(link, "b"))

    def test_named_task_keeps_the_corrections_and_skips_unrelated_detail(self):
        rows = records()
        rows[3]["request"] = "Update rules.py"
        rows[7]["answers"][0]["text"] += " RULES.PY was corrected."
        rows[10].update(stopped=True, by_user=True, progress="stop here")
        rows[11]["events"] = [(0, "", "Don't deploy.")]
        rows[12]["answers"][0]["files"] = ["fee.py"]
        rows[13]["reports"] = [{"text": "hold", "role": "code"}]
        rows[14]["answers"][0]["author"] = {"provider": "codex", "id": "1"}
        rows[15]["events"] = [(0, "native", {"provider": "codex", "native": {"completed": 1}})]
        before = copy.deepcopy(rows)
        text = recap(rows)
        self.assertEqual(rows, before)
        self.assertLess(len(text), len(recap(rows, free=None)))
        self.assertNotIn("middle1|", text)
        for i in (0, 3, 7, 11, 12, 13, 14, 15, 20, 21):
            self.assertIn(f"middle{i}|", text)
        for i in range(22):
            if i != 3:
                self.assertEqual(text.count(f"Keep clause {i}."), 1)
        self.assertIn("Don't deploy.", text)
        self.assertIn("stop here", text)
        self.assertIn(handover.FOCUSED, text)

    def test_remaining_space_language_and_ambiguity(self):
        rows = records(12)
        rows[2]["request"] = "Use rules.py"
        full = recap(rows, free=None)
        self.assertEqual(recap(rows), full)
        self.assertLess(len(recap(rows, free=20_000)), len(full))
        rows = records(18, "상세한 정산 자료. ")
        rows[1]["request"] = "정산 내역은 정산표.xlsx"
        self.assertNotIn("middle3|", recap(rows, query="정산표.xlsx를 확인해 줘"))
        original = recap(rows, free=None)
        self.assertEqual(recap(rows, query="계속해"), original)
        self.assertEqual(recap(rows, query="unknown.ts"), original)
        self.assertEqual(recap(rows, query="정산표.xlsx", search=False), original)

    def test_keep_an_option_selected_by_a_short_reply_and_skip_ambiguous_topics(self):
        rows = records()
        rows[5]["request"] = "Read rules.py and e.g. the pricing list."
        rows[3]["request"] = "Option 2"
        text = recap(rows)
        self.assertIn("middle2|", text)
        self.assertNotIn("middle1|", text)
        for q in ("Summarize every decision so far, e.g. pricing", "rules.py " + "x" * 4000 + " other.py"):
            self.assertEqual(recap(rows, query=q), recap(rows, free=None))

    def test_a_followup_can_depend_on_a_setting_not_named_again(self):
        rows = records()
        rows[5]["request"] = "Review rules.py"
        for i, setting in enumerate(("batch_limit = 813", "- delivery.mode: local", "마감일: 금요일"), 2):
            answer = rows[i]["answers"][0]
            answer["text"] = answer["text"].replace(f"middle{i}|", f"\n{setting}\n")
        text = recap(rows, free=12_000)
        self.assertNotIn("middle1|", text)
        for i in (2, 3, 4):
            self.assertIn(rows[i]["answers"][0]["text"], text)

    def test_newer_revision_in_the_middle_follows_the_older_value(self):
        rows = [{"request": "original", "answers": [{"provider": "codex", "text": "retry_interval = 100"}]},
                {"request": "revision", "answers": [{"provider": "codex", "text":
                 "notes " * 6000 + "\n\nretry_interval = 200\n\n" + "later " * 6000}]}]
        text = recap(rows, query="Check retry_interval")
        self.assertLess(text.index("retry_interval = 100"), text.index("retry_interval = 200"))
        self.assertEqual(text.count("retry_interval = 200"), 1)

    def test_lone_large_answer_can_recover_the_named_line_inside_a_clipped_section(self):
        rows = [{"request": "keep this", "answers": [{"provider": "codex", "text":
                 "before " * 5000 + "\n\nretry_interval = 48512\n\n" + "later " * 6000}]}]
        text = recap(rows, query="Check retry_interval")
        self.assertIn("retry_interval = 48512", text)
        self.assertLessEqual(len(text), handover.BUDGET)
        self.assertNotIn("48512", recap(rows, query="Check another_file.txt"))

    def test_missing_subject_beyond_the_list_uses_only_the_latest_public_match(self):
        rows = records(200)
        rows[0]["answers"][0]["text"] = "reserve_count = 10010"
        rows[2]["answers"][0]["text"] = "reserve_count = 60177"
        rows[5]["answers"][0].update(text="reserve_count = 82018", private=True)
        rows[6]["reports"] = [{"text": "reserve_count = 70008"}]
        rows[7]["events"] = [(0, "claude", "reserve_count = 40738")]
        stream = reversed(list(enumerate(rows, 1)))
        kept = handover.within(stream)
        numbers, turns = zip(*reversed(kept))
        self.assertGreater(numbers[0], 8)
        text = handover.recap(turns, 200, numbers=numbers, request="Check reserve_count", search=True, tail=stream)
        self.assertIn("[Turn 3, Claude excerpt]", text)
        self.assertEqual(text.count("60177"), 1)
        for word in ("10010", "82018", "70008", "40738"):
            self.assertNotIn(word, text)
        self.assertLessEqual(len(text), handover.BUDGET)

    def test_scan_is_bounded_and_does_not_read_a_later_chat(self):
        rows = records(40)
        def tail():
            for n in reversed(range(2, 162)):
                yield n, rows[0]
            self.fail("Read beyond the 200-turn limit")
        text = handover.recap(rows, 201, numbers=range(162, 202), request="Look at notes.py", search=True, tail=tail())
        self.assertLessEqual(len(text), handover.BUDGET)

    def test_claude_clears_a_stale_sample_on_missing_counters_or_compaction(self):
        for last in ({"type": "assistant", "message": {"model": "a", "content": []}},
                     {"type": "system", "subtype": "compact_boundary"}):
            col = providers.Collector("claude")
            col._claude({"type": "assistant", "message": {"model": "a", "usage": {
                "input_tokens": 10, "cache_read_input_tokens": 20, "cache_creation_input_tokens": 10, "output_tokens": 15}}})
            col._claude(last)
            col._claude({"type": "result", "result": "ok", "subtype": "success",
                         "modelUsage": {"a": {"contextWindow": 1000}}})
            self.assertIsNone(col.window)

    def test_claude_takes_only_the_last_parent_input_and_its_own_window(self):
        col = providers.Collector("claude", "claude-a", None)
        def assistant(n, **fields):
            col._claude({"type": "assistant", "message": {"model": "claude-a", "usage": {
                "input_tokens": n, "cache_creation_input_tokens": 30, "cache_read_input_tokens": 5,
                "output_tokens": 3}}, **fields})
        assistant(9)
        assistant(12)
        assistant(222, parent_tool_use_id="other")
        assistant(333, isReplay=True)
        col._claude({"type": "result", "subtype": "success", "result": "OK", "modelUsage": {
            "claude-a": {"contextWindow": 128000, "inputTokens": 999999}, "claude-b": {"contextWindow": 9988}}})
        self.assertEqual(col.window, (128000, 50))


class ContextSwitch(test_nexus_terminal.Base):
    def test_saved_window_for_every_main_after_a_restart(self):
        self.enterContext(mock.patch.dict(os.environ, self.env))
        store = ConfigStore(self.config)
        session = DesktopSession(store, str(self.project), lambda *args: None)
        self.addCleanup(session.close)
        self.state(**{p: {"window": 128000, "text": "OK"} for p in ("codex", "claude", "agy")})
        for name in ("codex", "claude", "agy"):
            with self.subTest(name):
                def edit(cfg):
                    for row in cfg["providers"].values():
                        row["enabled"] = True
                    edit_preferences(cfg, history=True)
                    team.set_main(cfg, provider=name, model={"claude": "claude-opus-9-9", "codex": "gpt-top",
                                                             "agy": "gemini-9-pro-high"}[name])
                store.update(edit)
                session.reset()
                session.access.select("read", str(self.project))
                plan = session.prepare("First request", {})
                self.assertEqual(session.execute_gui(plan, {}, approved_mode="read"), 0)
                journal = session.journal
                link, = journal.links.values()
                self.assertEqual(link["window"][0], 128000)
                self.assertEqual(link["model"], plan.stages[0].model)
                for n, turn in enumerate(records(), 2):
                    journal.stored_rounds = journal.rounds = n
                    if n == 6:
                        turn["request"] = "Check rules.py"
                    self.assertTrue(session.record_turns(turn, n))
                with journal.own():
                    journal.save("done", session.history, None, session.last_options)
                sid = journal.sid
                session.reset()
                session.open_saved(sid)
                session.access.select("read", str(self.project))
                self.assertEqual(session.execute_gui(session.prepare("Read rules.py", {}), {}, approved_mode="read"), 0)
                prompt = self.turns(name)[-1]["prompt"]
                self.assertIn("middle4|", prompt)
                self.assertNotIn("middle2|", prompt)
                self.assertIn("middle21|", prompt)
