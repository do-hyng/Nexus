"""What stands at the beginning of a Codex conversation, whoever is the main AI. Stand-in clients, no real AI.

Codex puts the definitions of its tools in front of everything else. With Nexus's own among them nothing of a new
conversation came from the cache: 16,200 new tokens for a small request instead of 3,400 in Codex itself.
"""
import json
import unittest
from unittest import mock

from nexus_desktop.engine import edit_preferences
from nexus_desktop.tests.test_chat_choices import ChoiceFixture
from nexus_desktop.tests.test_helpers import CODE
from nexus_terminal import codex_rpc, providers, team

RECALL = {"recall": {}}


class CodexStart(ChoiceFixture):
    def ready(self, **codex):
        self.state(codex={"handoffs": [CODE, RECALL], **codex}, claude={"text": "Parser added."})
        w = self.launch("codex", "claude", "agy")
        w.save(lambda d: team.set_helper(d, "code", provider="claude"))
        return w

    def again(self):
        """Nexus was closed and opened, and the user goes on with the same chat."""
        sid = self.win.active_id
        w = self.restart()
        w.restore(sid)
        self.idle()
        return w

    def begun(self):
        return [c for c in self.connections("codex") if c["connect"] == "thread/start"]

    def spaces(self, start):
        return {tool.get("namespace") for tool in start["tools"]}

    def used(self):
        """Every tool call so far, and whether Nexus answered it."""
        return [c[kind] for c in self.calls("codex") for kind in ("handoff", "recall") if kind in c]

    def test_network_default_is_overridden_on_start_resume_and_delegation(self):
        self.state(codex={"network_default": True})
        self.launch("codex", "claude")
        self.chat("Start")
        w = self.again()
        w.composer.access.pick("manual")
        w.composer.access.activated.emit(w.composer.access.currentIndex())
        self.chat("Resume")
        w.new()
        self.idle()
        self.state(codex={"network_default": True}, claude={"handoffs": [CODE]})
        w.save(lambda d: team.set_helper(d, "code", provider="codex"))
        self.send("Write a parser", provider="claude")
        self.idle()
        opened = [(c["opening"], c["network"]) for c in self.calls("codex") if "opening" in c]
        methods = ["thread/start", "thread/fork", "thread/resume", "thread/start", "thread/fork"]
        self.assertEqual(opened, [(m, False) for m in methods])
        self.assertEqual(len(self.turns("codex")), 3)

    def test_no_message_if_codex_ignores_the_network_override(self):
        self.state(codex={"mode": "network"})
        self.launch("codex")
        self.chat("Build")
        self.assertFalse(self.turns("codex"))

    def test_tools_wait_behind_what_every_conversation_begins_with(self):
        w = self.ready()
        self.pick_main(("codex", "gpt-top"), "high", "auto")
        self.chat("First")
        start, = self.begun()
        self.assertTrue(start["hidden"])
        self.assertEqual(self.spaces(start), {"nexus"})
        self.assertEqual([t["name"] for t in start["tools"]], ["delegate", "collect", "recall"])
        self.assertTrue(all(t["deferLoading"] for t in start["tools"]))
        for name in ("delegate", "collect", "recall"):  # all that its model reads until it opens them
            self.assertIn(name, start["tools"][0]["summary"])
        # The model, its effort, the permission, a helper's settings and a restart: the same conversation can still use them.
        self.pick_main(("codex", "gpt-mini"), "low", "manual")
        self.send("Second")
        self.wait(lambda: w.prompt is not None or w.state == "idle")
        if w.prompt is not None:
            w.prompt.yes.click()
        self.idle()
        w.save(lambda d: team.set_helper(d, "code", provider="agy", policy="always"))
        self.pick_main(("codex", "gpt-mid"), "high", "auto")
        self.chat("Third")
        w = self.again()
        self.chat("Fourth")
        self.assertEqual(len(self.begun()), 1)
        self.assertGreater(len(self.connections("codex")), 2)
        self.assertEqual(self.used(), [True] * 8)
        self.assertEqual((len(self.turns("claude")), len(self.turns("agy"))), (2, 2))

    def test_a_chat_without_helpers_only_names_its_record(self):
        w = self.ready(handoffs=[RECALL])
        w.save(lambda d: [team.set_helper(d, role, policy="off") for role in team.HELPERS])
        self.send("Alone", provider="codex")
        self.idle()
        start, = self.begun()
        self.assertEqual([t["name"] for t in start["tools"]], ["recall"])
        self.assertIn("recall", start["tools"][0]["summary"])
        self.assertNotIn("delegate", start["tools"][0]["summary"])
        self.assertEqual(self.used(), [True])

    def test_full_definitions_when_a_model_could_not_open_them(self):
        """A model without both ways never sees such a tool. The model of a conversation can change, its tools can't."""
        neither = {"supports_search_tool": False, "tool_mode": None}
        for case in ({"listed": {"gpt-mini": neither}}, {"listed": {"gpt-mini": {"supports_search_tool": None, "tool_mode": "direct"}}},
                     {"lists_fail": True}, {"mode": "older"}):
            with self.subTest(case):
                w = self.ready(**case)
                before = len(self.begun()), len(self.used())
                self.send("Work", provider="codex")
                self.idle()
                start, = self.begun()[before[0]:]
                self.assertEqual(self.spaces(start), {None})
                self.assertFalse(any("deferLoading" in t for t in start["tools"]))
                self.assertEqual(self.used()[before[1]:], [True, True])
                self.assertEqual(start["hidden"], "mode" not in case)
                w.close()
                self.wait(lambda w=w: w.bus.closed)

    def test_one_way_to_open_them_is_enough_and_hidden_models_do_not_count(self):
        def able(**changes):
            rows = [{"slug": slug, "visibility": "list", "supports_search_tool": True, "tool_mode": "code_mode_only",
                     **changes.get(slug, {})} for slug in ("one", "two", "new")]
            return providers.open_tools(providers.parse_codex_catalog(json.dumps({"models": rows})))

        neither = {"supports_search_tool": False, "tool_mode": None}
        self.assertTrue(able())
        self.assertTrue(able(new={"supports_search_tool": None}))
        self.assertTrue(able(new={"tool_mode": "direct"}))
        self.assertTrue(able(new={**neither, "visibility": "hide"}))
        self.assertFalse(able(new=neither))
        self.assertFalse(providers.open_tools([]))

    def test_hidden_choice_and_a_new_model_after_restart_need_full_tools(self):
        neither = {"supports_search_tool": False, "tool_mode": None}
        w = self.ready(listed={"gpt-mini": {**neither, "visibility": "hide"}})
        self.pick_main(("codex", "gpt-top"), "high", "auto")
        self.chat("Keep the blue header")
        self.assertEqual(self.spaces(self.begun()[0]), {"nexus"})
        self.assertFalse(providers.open_tools(w.session.catalog("codex"), "gpt-mini"))
        self.state(codex={"listed": {"gpt-mini": neither}, "handoffs": [CODE, RECALL]})
        self.again()
        self.pick_main(("codex", "gpt-mini"), "low", "auto")
        self.chat("Next page")
        self.chat("Once more")
        first, second = self.begun()
        self.assertNotEqual(first["sid"], second["sid"])
        self.assertTrue(second["hidden"])
        self.assertEqual(self.spaces(second), {None})
        self.assertIn("Keep the blue header", self.turns("codex")[1]["prompt"])
        self.assertEqual(self.turns("codex")[2]["prompt"], "Once more")
        self.assertEqual(self.used(), [True, True] * 2)  # each client calls both tools on its first turn

    def test_a_missing_catalog_after_restart_keeps_the_deferred_thread(self):
        self.ready(handoffs=[RECALL])
        self.send("First", provider="codex")
        self.idle()
        self.state(codex={"lists_fail": True, "handoffs": [RECALL]})
        w = self.again()
        self.assertFalse(w.listed("codex"))
        self.chat("Second")
        start, = self.begun()
        self.assertEqual(self.spaces(start), {"nexus"})
        self.assertEqual([t["sid"] for t in self.turns("codex")], [start["sid"]] * 2)
        self.assertEqual(self.turns("codex")[1]["prompt"], "Second")
        self.assertEqual(self.used(), [True, True])

    def test_a_model_leaving_the_list_while_queued_keeps_the_deferred_thread(self):
        self.ready(handoffs=[RECALL])
        self.pick(("codex", "gpt-mid"), "high", "auto")
        self.chat("First")
        w = self.again()
        owner = object()
        self.assertTrue(w.writers.claim(owner, w.session.workdir))
        try:
            self.send("Second")
            self.wait(lambda: w.state == "queued")
            self.state(codex={"catalog": [{"slug": "new", "supports_search_tool": True}], "handoffs": [RECALL]})
            w.refresh_provider("codex", force=True)
            self.wait(lambda: not w.fetching and not w.bus.callbacks)
            self.assertEqual([m.name for m in w.session._catalogs["codex"].models], ["new"])
        finally:
            w.writers.finish(owner)
        self.idle()
        start, = self.begun()
        self.assertEqual(self.spaces(start), {"nexus"})
        self.assertEqual([(t["sid"], t["model"]) for t in self.turns("codex")], [(start["sid"], "gpt-mid")] * 2)
        self.assertEqual(self.turns("codex")[1]["prompt"], "Second")
        self.assertEqual(self.used(), [True, True])

    def test_a_refused_namespace_keeps_the_chat_hidden_and_full_tools_after_restart(self):
        self.ready(mode="no-namespace")
        self.send("First", provider="codex")
        self.idle()
        self.assertTrue(any(c.get("refused_namespace") for c in self.calls("codex")))
        self.state(codex={"listed": {"gpt-mini": {"supports_search_tool": False, "tool_mode": None}},
                          "handoffs": [CODE, RECALL]})
        self.again()
        self.pick_main(("codex", "gpt-mini"), "low", "auto")
        self.chat("Second")
        start, = self.begun()
        self.assertTrue(start["hidden"])
        self.assertEqual(self.spaces(start), {None})
        self.assertEqual(self.used(), [True] * 4)

    def test_wait_for_account_before_loading_skills_and_resume_after_a_switch(self):
        self.ready(handoffs=[], late_account=True)
        self.send("First", provider="codex")
        self.idle()
        self.assertTrue(self.begun()[0]["hidden"])
        self.state(codex={"user": "other", "late_account": True})
        w = self.again()
        self.chat("Private follow-up")
        self.assertFalse(w.session.pending)
        self.assertEqual([c["overlap"] for c in self.calls("codex") if "overlap" in c], [False, False])
        first, second = self.connections("codex")
        self.assertEqual(second["connect"], "thread/resume")
        self.assertEqual(second["sid"], first["sid"])
        self.assertEqual([t["prompt"] for t in self.turns("codex")], ["First", "Private follow-up"])

    def test_no_user_message_when_a_late_account_reply_fails(self):
        w = self.ready(user="", late_account=True)
        self.send("Private first message", provider="codex")
        self.idle()
        self.assertTrue(w.session.pending)
        self.assertFalse(self.begun())
        self.assertFalse(self.turns("codex"))
        w.new()
        self.idle()
        w.save(lambda d: edit_preferences(d, instructions="Private standing instructions"))
        self.send("Another private message", provider="codex")
        self.idle()
        self.assertEqual([c["overlap"] for c in self.calls("codex") if "overlap" in c], [False, False])
        self.assertFalse(self.begun())
        self.assertFalse(self.turns("codex"))

    def test_disable_all_helpers_revokes_an_assignment_without_advertising_delegate(self):
        for provider in ("codex", "claude"):
            with self.subTest(provider):
                w = self.ready(handoffs=[])
                w.save(lambda d: team.set_helper(d, "review", policy="always"))
                self.send("First", provider=provider)
                self.idle()
                self.assertIn("delegate", self.rules_told(provider))
                w.save(lambda d: [team.set_helper(d, role, policy="off") for role in team.HELPERS])
                self.chat("Second")
                self.assertIn("in place of the earlier ones", self.rules_told(provider))
                self.assertNotIn("delegate", self.rules_told(provider))
                w.close()
                self.wait(lambda: w.bus.closed)

    def test_a_conversation_with_full_definitions_goes_on(self):
        """One from 0.4.5 or earlier: Codex keeps the tools that a conversation started with."""
        w = self.ready()
        with mock.patch.object(providers, "open_tools", return_value=False):
            self.send("Before the update", provider="codex")
            self.idle()
        self.assertEqual(self.spaces(self.begun()[0]), {None})
        w = self.again()
        self.chat("After the update")
        self.assertEqual(len(self.begun()), 1)
        self.assertEqual(self.used(), [True] * 4)

    def test_a_tool_of_another_namespace_is_never_ours(self):
        w = self.ready(space="elsewhere")
        self.send("Work", provider="codex")
        self.idle()
        self.assertEqual(self.used(), [False, False])
        self.assertFalse(self.turns("claude"))
        self.assertFalse(w.session.helper_usage)

    def test_codex_never_repeats_the_effort(self):
        """It would do so behind the first message, after each resume and after each change. A small model then only claims the work:
        it took over a stopped task correctly in 5 of 15 runs, and in 7 of 7 without."""
        w = self.ready()
        self.pick_main(("codex", "gpt-mini"), "low", "auto")
        self.chat("First")
        self.pick_main(("codex", "gpt-top"), "xhigh", "read")
        self.chat("Second")
        w.save(lambda d: team.set_helper(d, "code", provider="codex", model="gpt-mini", effort="low"))
        self.state(claude={"handoffs": [CODE]}, codex={"text": "Parser added."})
        w = self.again()
        self.pick_main(("codex", "gpt-mini"), "medium", "auto")
        self.chat("Third")
        self.pick_main(("claude", "claude-sonnet-9-9"), "high", "auto")
        self.chat("Fourth")
        rows = self.connections("codex")
        self.assertEqual({c["connect"] for c in rows}, {"thread/start", "thread/resume"})
        self.assertEqual(len(self.begun()), 2)  # the main AI's conversation and the helper's
        self.assertEqual([c["repeats"] for c in rows], [False] * len(rows))
        for call in self.calls("codex"):  # a Codex that doesn't know the name would refuse to start with it
            self.assertNotIn("reasoning_effort_override", " ".join(call["args"]))


class Offered(unittest.TestCase):
    def test_nothing_is_offered_without_tools(self):
        self.assertEqual(codex_rpc.offer((), True), {})
        self.assertEqual(codex_rpc.offer((), False), {})


if __name__ == "__main__":
    unittest.main()
