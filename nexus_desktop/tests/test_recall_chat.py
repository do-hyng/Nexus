"""Exercise the same local search through the three main clients and their real desktop adapters."""
from nexus_desktop.engine import Archive, edit_preferences
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_desktop.tests.test_provider_events import read_file
from nexus_terminal import team


class RecallChat(DesktopFixture):
    def ask(self, provider, text):
        self.send(text, provider=provider)
        self.idle()
        self.assertTrue(self.win.session.capture[-1]["ok"])
        return self.turns(provider)[-1]

    def searches(self, provider):
        calls = [c for c in self.calls(provider) if "recall" in c]
        self.assertTrue(all(c["recall"] for c in calls))
        return [c["report"] for c in calls]

    def tools(self, provider):
        return [t["name"] if isinstance(t, dict) else t for t in self.connections(provider)[-1]["tools"]]

    def check_main(self, main, earlier):
        def disable_helpers(cfg):
            for role in team.HELPERS:
                team.set_helper(cfg, role, policy="off")

        w = self.launch(main, earlier)
        w.save(disable_helpers)
        self.ask(earlier, "Color sample in a different chat is red.")
        w.new()
        self.idle()
        w.session.access.select("read", w.session.cwd)
        w.refresh_access()
        padding = "Background notes. " * 600
        target = "Color sample in this chat is turquoise."
        self.ask(earlier, padding + target + padding)
        self.state(**{main: {"handoffs": [{"recall": {"query": "color sample"}},
                                           {"recall": {"turn": 1, "offset": len(padding)}}, {"recall": {}}]}})
        w.session.room = {"enabled": True, "note": "Use the winter palette."}
        turn = self.ask(main, "Check the decision.")
        self.assertEqual(self.tools(main), ["recall"])
        self.assertNotIn(target, turn["prompt"])  # too deep for the summary sent on a switch
        self.assertIn("winter palette", turn["prompt"])
        found, page, recent = self.searches(main)
        self.assertIn(target, found)
        self.assertNotIn("different chat", found)
        self.assertIn(target, page)
        self.assertIn("Check the decision.", recent)
        self.assertFalse(any("handoff" in c for c in self.calls(main)))

        w.session.room["note"] = "Use the summer palette."
        again = self.ask(main, "Continue.")
        self.assertEqual(again["pid"], turn["pid"])
        self.assertIn("summer palette", again["prompt"])
        self.assertNotIn("winter palette", again["prompt"])
        self.state()
        w.session.room["enabled"] = False
        off = self.ask(main, "Check once more.")
        self.assertNotIn("recall", self.tools(main))
        self.assertNotIn("summer palette", off["prompt"])
        if main in ("codex", "agy"):
            self.assertNotEqual(turn["sid"], off["sid"])

    def test_stopped_background_report_goes_once_to_a_different_main(self):
        w = self.launch("codex", "claude", "agy")
        w.save(lambda d: team.set_helper(d, "research", provider="agy"))
        w.session.room = {"enabled": True, "note": ""}
        task = {"role": "research", "task": "Read sample.txt", "files": ["sample.txt"], "background": True}
        self.state(codex={"handoffs": [task], "delay": 8}, agy={"text": "Report awaiting delivery."})
        self.send("Look for notes", provider="codex")
        self.wait(lambda: w.session.pending and any(r["kind"] == "report" for r in w.session.pending[0].stages[0].owed))
        w.stop()
        self.idle()
        self.state(claude={"handoffs": [{"recall": {"query": "awaiting delivery"}}]})
        prompt = self.ask("claude", "Continue.")["prompt"]
        self.assertEqual(prompt.count("Report awaiting delivery."), 1)
        self.assertIn("Report of a helper:", prompt)
        self.assertIn("Report awaiting delivery.", self.searches("claude")[0])

    def test_simultaneous_changes_follow_the_right_report_across_lookups_and_a_switch(self):
        w = self.launch("codex", "claude", "agy")
        w.save(lambda d: team.set_helper(d, "code", provider="claude"))
        w.session.room = {"enabled": True, "note": ""}
        work = {"role": "code", "task": "Set the tile color.", "files": ["app.py"], "background": True}
        next_part = {"role": "code", "task": "Set the menu color.", "files": ["menu.py"]}
        search = {"recall": {"query": "cyan tile"}}
        self.state(codex={"handoffs": [work, {"edit": "app.py"}, {"collect": {}}, search, next_part]},
                   claude={"text": "The cyan tile is complete.", "delay": .6,
                           "then": {"text": "The menu is green."}})
        self.ask("codex", "Update the design.")
        original = [c["report"] for c in self.calls("codex") if "handoff" in c][1]
        self.assertIn("at the same time: app.py.", original)
        self.assertIn("The cyan tile is complete.", self.turns("claude")[1]["prompt"])
        self.state(agy={"handoffs": [search, {"recall": {"query": "menu is green"}}]})
        prompt = self.ask("agy", "Review the earlier design.")["prompt"]
        live, = self.searches("codex")
        past, clean = self.searches("agy")
        for text in (live, past, prompt, self.turns("claude")[1]["prompt"]):
            self.assertIn("Recheck concurrently changed files", text)
            self.assertEqual(text.count("The cyan tile is complete."), 1)
        self.assertIn("The menu is green.", clean)
        self.assertNotIn("Recheck concurrently changed files", clean)

    def test_a_limited_report_can_also_need_a_file_check(self):
        from nexus_desktop import handover, room

        body = {"reports": [{"provider": "codex", "state": "limited", "concurrent": True,
                             "text": "before " * 200 + "late finding"}]}
        result = room.recall({"query": "late finding"}, [(1, body)])
        self.assertIn("Limited by permissions", result)
        self.assertIn("Recheck concurrently changed files", result)
        context = handover.snapshot("", {}, body)
        self.assertIn('"state": "limited"', context)
        self.assertIn("Recheck concurrently changed files", context)

    def test_codex(self):
        self.check_main("codex", "claude")

    def test_claude(self):
        self.check_main("claude", "agy")

    def test_antigravity(self):
        self.check_main("agy", "codex")

    def test_permission_limit_follows_the_report_in_live_search_saved_search_and_the_next_assignment(self):
        w = self.launch("claude", "codex", "agy")
        w.save(lambda d: team.set_helper(d, "research", provider="codex", policy="always"))
        w.session.access.select("read", w.session.cwd)
        w.refresh_access()
        w.session.room = {"enabled": True, "note": ""}
        task = {"role": "research", "task": "Read sample.txt", "files": ["sample.txt"]}
        search = {"recall": {"query": "blue border"}}
        self.state(claude={"handoffs": [task, search, {**task, "task": "Check the spacing"}], "text": "Reviewed."},
                   codex={"events": read_file("Get-Content : Access is denied."), "text": "A blue border.",
                          "then": {"events": [], "text": "The spacing is even."}})
        self.ask("claude", "Review the design.")
        self.state(agy={"handoffs": [search]})
        self.ask("agy", "Find the report.")
        for main, source in (("claude", "live"), ("agy", "past")):
            report, = self.searches(main)
            self.assertIn(source + " | Limited by permissions · Codex helper report", report)
            self.assertIn("A blue border.", report)
            self.assertNotIn("Get-Content", report)
        follow = self.turns("codex")[1]["prompt"]
        self.assertIn("A blue border.", follow)
        self.assertIn('"state": "limited"', follow)
        self.assertNotIn("Get-Content", follow)

    def test_opt_out_omits_report_bodies_even_if_the_turn_had_shared_work(self):
        w = self.launch("claude", "codex")
        w.save(lambda d: team.set_helper(d, "research", provider="codex"))
        task = {"role": "research", "task": "Check sample.txt", "files": ["sample.txt"]}
        self.state(claude={"handoffs": [task]}, codex={"text": "Private helper text."})
        self.ask("claude", "Check the sample.")
        self.assertTrue(self.turns("codex"))
        self.assertNotIn("reports", Archive.read(w.session)[0][-1])
        # A previously shared, interrupted attempt may also be finished with sharing off.
        w.session.turn.reports = [{"provider": "codex", "text": "An earlier report."}]
        self.assertEqual(w.session.shared_reports(), {})

    def check_live_only(self, retry):
        w = self.launch("codex", "claude", "agy")
        w.save(lambda d: team.set_helper(d, "code", provider="claude"))
        w.save(lambda d: edit_preferences(d, history=False))
        w.session.room = {"enabled": True, "note": ""}
        task = {"role": "code", "task": "Update the sample", "files": ["sample.py"]}
        search = {"recall": {"query": "temporary finding"}}
        self.state(codex={"handoffs": [task, search], "mode": "quota"}, claude={"text": "Temporary finding."})
        self.send("Check the sample.", provider="codex")
        self.idle()
        self.assertTrue(w.session.retryable)
        live, = self.searches("codex")
        self.assertIn("Temporary finding.", live)

        w.save(lambda d: edit_preferences(d, history=True))
        self.state()
        if retry:
            w.chat.retry()
            self.wait(lambda: w.prompt is not None or w.state == "idle")
            if w.prompt:
                w.prompt.yes.click()
        else:
            w.chat.finish_paused()
        self.idle()
        self.assertIsNone(w.session.pending)
        self.assertTrue(w.session.preserve)
        first = dict(Archive.searchable(w.session))[1]
        self.assertNotIn("reports", first)
        self.state(agy={"handoffs": [search]})
        prompt = self.ask("agy", "Review the earlier work.")["prompt"]
        later, = self.searches("agy")
        self.assertNotIn("Temporary finding.", prompt + later)

    def test_retry_does_not_save_live_only_reports(self):
        self.check_live_only(True)

    def test_ending_paused_work_does_not_save_live_only_reports(self):
        self.check_live_only(False)

    def test_helper_receives_excerpts_but_only_a_main_can_search_its_report(self):
        w = self.launch("claude", "codex", "agy")
        w.save(lambda d: team.set_helper(d, "code", provider="codex"))
        w.session.access.select("auto", w.session.cwd)
        w.refresh_access()
        self.ask("agy", "The sample needs a border.")
        w.session.room = {"enabled": True, "note": "Keep existing spacing."}
        task = {"role": "code", "task": "Update the sample", "files": ["sample.py"]}
        self.state(claude={"handoffs": [task], "text": "Updated."}, codex={"text": "Applied dotted edging."})
        self.ask("claude", "Make the change.")
        prompt = self.turns("codex")[-1]["prompt"]
        for detail in ("Keep existing spacing.", "needs a border", "Make the change.", "Update the sample"):
            self.assertIn(detail, prompt)
        self.assertNotIn("recall", self.tools("codex"))
        self.state(agy={"handoffs": [{"recall": {"query": "dotted edging"}}]})
        self.ask("agy", "What did the helper do?")
        report, = self.searches("agy")
        self.assertIn("Codex helper report", report)
        self.assertIn("Applied dotted edging.", report)
