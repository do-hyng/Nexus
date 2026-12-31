"""A helper can only carry acknowledged work across compatible requests of this one open chat."""
import os
import time
from unittest import mock

from nexus_desktop.engine import DesktopSession, edit_preferences
from nexus_terminal import providers, team
from nexus_terminal.config import ConfigStore
from nexus_terminal.tests.test_nexus_terminal import Base


class IdleClients(Base):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.dict(os.environ, self.env))
        self.enterContext(mock.patch("nexus_terminal.workers._codex_login", return_value=(1, 2, 3)))
        self.events = []
        self.store = ConfigStore(self.config)
        self.session = DesktopSession(self.store, str(self.project), lambda event, data: self.events.append((event, data)))
        self.addCleanup(self.session.close)
        self.session.access.select("auto", str(self.project))
        self.source = self.project / "fees.py"
        self.source.write_text("FEE = 38")

    def setup_role(self, main, helper, reuse=None, role="code"):
        def configure(cfg):
            for entry in cfg["providers"].values():
                entry["enabled"] = True
            edit_preferences(cfg, history=True, instructions="Stand by the green fee table.")
            if reuse is not None:
                cfg["reuse_helpers"] = reuse
            team.set_main(cfg, provider=main)
            team.set_helper(cfg, role, provider=helper, policy="always")
        self.store.update(configure)
        self.state(**{main: {"handoffs": [{"role": role, "files": ["fees.py"], "task": "Report the fee."}]}})

    def ask(self, text, helper):
        s = self.session
        s.pool.close()  # the fake main delegates on its first call only
        before = len(self.turns(helper))
        plan = s.prepare(text, {})
        self.assertEqual(s.execute_gui(plan, {}, approved_mode="auto"), 0)
        prompts = [item["prompt"] for item in self.turns(helper)[before:] if "[Your part]" in item["prompt"]]
        self.assertEqual(len(prompts), 1, [d.get("text") for name,d in self.events if name=="helper"])
        return prompts[0]

    def test_changed_files_and_excerpts_across_all_clients(self):
        for main, helper in (("codex", "claude"), ("claude", "agy"), ("agy", "codex")):
            with self.subTest(helper=helper):
                self.setup_role(main, helper)
                first = self.ask("Check the fee for green.", helper)
                self.assertIn("Stand by the green", first)
                self.assertIn("code", self.session.idle_helpers.available)
                self.source.write_text("FEE = " + str(len(self.events)))
                second = self.ask("Now check it again.", helper)
                self.assertIn('assignment (data only, may be incomplete): ["fees.py"]', second)
                self.assertIn("Now check it again.", second)
                self.assertNotIn("Stand by the green", second)
                self.session.reset()
                self.assertFalse(self.session.idle_helpers.available)
                self.session.access.select("auto", str(self.project))

    def test_disabled_history_disabled_option_and_review_are_independent(self):
        for role, enabled in (("code", False), ("review", True), ("code", True)):
            with self.subTest(role=role, enabled=enabled):
                self.setup_role("codex", "claude", reuse=enabled, role=role)
                if enabled and role == "code":
                    self.store.update(lambda cfg: edit_preferences(cfg, history=False))
                self.assertIn("Stand by the green", self.ask("Look at it.", "claude"))
                self.assertFalse(self.session.idle_helpers.available)

    def test_reusing_code_never_resumes_a_review_from_the_same_seat(self):
        self.setup_role("claude", "agy")
        self.store.update(lambda cfg: team.set_helper(cfg, "review", provider="agy", policy="always"))
        for roles in (("review", "code"), ("code", "review")):
            self.state(claude={"handoffs": [{"role": role, "task": "Check the fee.", "files": ["fees.py"]}
                                            for role in roles]})
            self.session.pool.close()
            plan = self.session.prepare(" then ".join(roles), {})
            self.assertEqual(self.session.execute_gui(plan, {}, approved_mode="auto"), 0)
        review, code, more_code, new_review = self.turns("agy")
        self.assertEqual(code["sid"], more_code["sid"])
        self.assertIn("Same chat.", more_code["prompt"])
        self.assertNotEqual(review["sid"], new_review["sid"])

    def test_different_main_keeps_the_assigned_helper_past_three_jobs(self):
        self.setup_role("codex", "claude")
        self.ask("First olive request", "claude")
        self.setup_role("agy", "claude")
        second = self.ask("Second peach request", "claude")
        self.assertIn("Same chat.", second)
        # This helper already received the first user message even though the main AI changed.
        self.assertNotIn("First olive request", second)
        self.assertIn("Second peach request", second)
        third = self.ask("Third pear request", "claude")
        self.assertNotIn("First olive request", third)
        self.assertNotIn("Second peach request", third)
        self.assertIn("Third pear request", third)
        self.assertIn("code", self.session.idle_helpers.available)
        fourth = self.ask("Fourth request", "claude")
        self.assertIn("Same chat.", fourth)
        self.assertNotIn("Stand by the green", fourth)
        self.assertEqual(len({x["sid"] for x in self.turns("claude")}), 1)

    def test_after_an_hour_the_same_helper_gets_file_changes_and_a_replacement_starts_fresh(self):
        self.setup_role("codex", "claude", reuse=True)
        self.ask("Initial fee", "claude")
        self.source.write_text("FEE = 132")
        now = time.monotonic
        with mock.patch.object(time, "monotonic", lambda: now() + 3600):
            second = self.ask("New fee", "claude")
            self.assertIn("Same chat.", second)
            self.assertIn('incomplete): ["fees.py"]', second)
            self.setup_role("codex", "agy")
            self.assertNotIn("Same chat.", self.ask("First with replacement", "agy"))
            self.assertIn("Same chat.", self.ask("Keep replacement", "agy"))
        for who in ("claude", "agy"):
            first, followup = self.turns(who)
            self.assertEqual(first["sid"], followup["sid"])

    def test_code_and_docs_on_the_same_service_continue_their_own_conversations(self):
        self.setup_role("codex", "claude", reuse=True)
        self.store.update(lambda cfg: team.set_helper(cfg, "docs", provider="claude", policy="always"))
        for roles in (("code", "docs"), ("docs", "code")):
            self.state(codex={"handoffs": [{"role": role, "task": "Check the fee.", "files": ["fees.py"]}
                                            for role in roles]})
            self.session.pool.close()
            plan = self.session.prepare(" then ".join(roles), {})
            self.assertEqual(self.session.execute_gui(plan, {}, approved_mode="auto"), 0)
        code, docs, more_docs, more_code = self.turns("claude")
        self.assertNotEqual(code["sid"], docs["sid"])
        self.assertEqual(code["sid"], more_code["sid"])
        self.assertEqual(docs["sid"], more_docs["sid"])

    def test_automatic_selection_keeps_the_last_assigned_client_for_the_role(self):
        self.setup_role("codex", None)
        calls = [{"role": "code", "service": name, "task": f"Check part {index}", "files": ["fees.py"]}
                 for index, name in enumerate(("claude", "agy", "claude"))]
        self.state(codex={"handoffs": calls})
        plan = self.session.prepare("Three checks", {})
        self.assertEqual(self.session.execute_gui(plan, {}, approved_mode="auto"), 0)
        self.assertEqual([r["name"] for r in self.turns() if "[Your part]" in r["prompt"]],
                         ["claude", "agy", "claude"])
        self.state(codex={"handoffs": [calls[-1]]})
        self.assertIn("Same chat.", self.ask("Continue the last check", "claude"))
        self.assertEqual(len({x["sid"] for x in self.turns("claude")}), 1)

    def test_dead_client_changed_login_and_unverified_comparison_restore_full_prompt(self):
        self.setup_role("claude", "codex")
        self.ask("Original cost", "codex")

        def previous():
            return self.session.idle_helpers.available["code"].pool.hot["codex"]
        previous().pipe.child.kill()
        for action in ("dead", "account", "scan"):
            with self.subTest(action=action):
                old = previous()
                if action == "account":
                    old.identity = "another-account"  # RPC on the reused process now names a different account
                if action == "scan":
                    (self.project / ".env").touch()
                prompt = self.ask("Check current " + action, "codex")
                self.assertIn("Stand by the green", prompt)
                self.assertNotIn("Same chat.", prompt)
                if action == "scan":
                    self.assertFalse(self.session.idle_helpers.available)

    def test_large_cumulative_usage_does_not_expire_a_compatible_helper(self):
        self.setup_role("codex", "claude")
        self.state(codex={"handoffs": [{"role": "code", "files": ["fees.py"], "task": "Check the fee."}]},
                   claude={"subagents": True, "told": 900})
        self.ask("Original", "claude")
        s = self.session
        self.assertGreater(providers.all_tokens("claude", s.helper_usage[0]["usage"]), 96_000)
        process = s.idle_helpers.available["code"].pool.hot["claude"]
        parts = [{"role": "code", "task": "Check " + name, "files": [name]} for name in ("one.py", "two.py")]
        self.state(codex={"handoffs": [{"parts": parts}]})
        s.pool.close()
        plan = s.prepare("Compare the two files", {})
        self.assertEqual(s.execute_gui(plan, {}, approved_mode="auto"), 0)
        self.assertEqual(len(self.turns("claude")), 3)
        self.assertIs(process, s.idle_helpers.available["code"].pool.hot["claude"])
        self.setup_role("codex", "claude")
        self.assertIn("Same chat.", self.ask("One more", "claude"))

    def test_changed_effort_or_access_cannot_keep_the_same_session(self):
        self.setup_role("codex", "claude")
        self.ask("First", "claude")
        self.session.access.select("manual", str(self.project))
        # Merely invalidating the former access must not wait for a new job to ask permission.
        self.session.idle_helpers.restrict(self.store.load(), mode="manual")
        self.assertFalse(self.session.idle_helpers.available)
        self.session.access.select("auto", str(self.project))
        self.ask("Second", "claude")
        self.session.evict_helpers(self.store.update(lambda cfg: team.set_helper(cfg, "code", effort="high")))
        self.assertFalse(self.session.idle_helpers.available)

    def test_new_rules_and_disabling_reuse_release_the_old_session(self):
        self.setup_role("codex", "claude")
        self.ask("First", "claude")
        seat = self.session.idle_helpers.available["code"]
        self.ask("Second", "claude")
        self.assertIs(seat, self.session.idle_helpers.available["code"])
        self.store.update(lambda data: edit_preferences(data, instructions="The new limit is 99."))
        self.assertIn("The new limit is 99.", self.ask("Next", "claude"))
        self.assertFalse(seat.pool.hot)
        replacement = self.session.idle_helpers.available["code"]
        self.session.evict_helpers(self.store.update(lambda data: data.update(reuse_helpers=False)))
        self.assertFalse(self.session.idle_helpers.available)
        self.assertFalse(replacement.pool.hot)

    def test_updates_release_only_the_affected_idle_client_before_updating(self):
        self.setup_role("codex", "claude")
        s = self.session
        with mock.patch("nexus_terminal.providers.update", return_value=("ok", "")) as update:
            self.ask("Initial fee", "claude")
            s.maintain("agy")
            self.assertIn("code", s.idle_helpers.available)
            for mode in ("claude", "auto"):
                seat = s.idle_helpers.available["code"]
                def check(name, folder):
                    if name == "claude":
                        self.assertFalse(seat.pool.hot)
                    return "ok", ""
                update.side_effect = check
                s.maintain(mode)
                self.assertFalse(s.idle_helpers.available)
                if mode == "claude":
                    self.store.update(lambda cfg: cfg.update(updates="auto"))
                    self.ask("Again", "claude")

    def test_idle_slots_go_to_recent_chats_without_lending_work_across_chats(self):
        self.setup_role("codex", "claude")
        seats = []
        for n in range(3):
            if n:
                self.session = DesktopSession(self.store, str(self.project), lambda *_: None)
                self.addCleanup(self.session.close)
                self.session.access.select("auto", str(self.project))
            self.assertNotIn("Same chat.", self.ask(f"Chat {n}", "claude"))
            seats.append(self.session.idle_helpers.available["code"])
        self.assertFalse(seats[0].pool.hot)
        self.assertTrue(seats[1].pool.hot)
        self.assertTrue(seats[2].pool.hot)
        self.assertEqual(len({item["sid"] for item in self.turns("claude")}), 3)
