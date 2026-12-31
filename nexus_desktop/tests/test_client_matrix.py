"""Real protocol order for a model refusal, and the same changes of model in all three clients."""
from nexus_desktop.engine import Archive
from nexus_desktop.tests import test_retry_identity
from nexus_desktop.tests.test_chat_choices import ChoiceFixture
from nexus_desktop.timeline import HelperWork
from nexus_terminal import config, providers, team


FABLE = "claude-fable-9-9"
OTHER = "claude-sonnet-9-9"
REASON = ("Fable 9.9 requires usage credits. Switch to another model, or manage usage credits at "
          "https://claude.ai/settings/usage, to continue.")
REJECTED = {"status": "rejected", "resetsAt": 1900000000, "overageDisabledReason": "org_level_disabled",
            "isUsingOverage": False, "errorCode": "credits_required"}
REFUSAL = {"reject_model": FABLE, "refusal": [
    {"type": "rate_limit_event", "rate_limit_info": REJECTED},
    {"type": "assistant", "error": "rate_limit", "message": {
        "model": FABLE, "role": "assistant", "content": [{"type": "text", "text": REASON}]}},
    {"type": "result", "subtype": "success", "is_error": True, "api_error_status": 429, "result": REASON}]}


def option(turn, flag):
    return turn["args"][turn["args"].index(flag) + 1]


class ClaudeSettings(ChoiceFixture):
    def test_live_changes_compaction_stop_then_a_limit_and_explicit_retry(self):
        self.state(claude={"wait_at": 6})
        w = self.launch("claude")
        choices = [(OTHER, "low"), (OTHER, "medium"), (FABLE, "high"), (FABLE, "low"), (OTHER, "medium")]
        for i, (model, effort) in enumerate(choices):
            self.pick(("claude", model), effort, "auto")
            self.chat(f"Step {i}")
        self.chat("/compact")
        self.send("Stop this")
        self.wait(lambda: len(self.turns("claude")) == 7 and w.accept)
        w.stop()
        self.idle()
        self.assertFalse(w.session.retryable)
        self.assertEqual(len(self.connections("claude")), 1)
        turns = self.turns("claude")
        self.assertEqual([(t["model"], t["effort"]) for t in turns], choices + [choices[-1]] * 2)
        self.assertEqual(turns[-2]["prompt"], "/compact")
        self.assertEqual([c["setting"]["subtype"] for c in self.calls("claude") if "setting" in c],
                         ["apply_flag_settings", "set_model", "apply_flag_settings", "apply_flag_settings",
                          "set_model", "apply_flag_settings"])
        self.state(claude={"mode": "quota"})
        self.chat("Next job")
        self.assertTrue(w.session.retryable)
        self.state()
        test_retry_identity.RetryIdentity.retry(self, w)
        self.assertFalse(w.session.pending)
        turns = self.turns("claude")
        self.assertEqual(len({t["sid"] for t in turns}), 1)
        self.assertEqual([(t["model"], t["effort"]) for t in turns[7:]], [choices[-1]] * 2)

    def test_unsupported_partial_or_unanswered_change_resumes_before_sending_once(self):
        w = self.launch("claude")
        for case in ({"mode": "older"}, {"refuse": "apply_flag_settings"}, {"ignore": "set_model"}):
            with self.subTest(case):
                self.state(claude=case)
                w.new()
                self.idle()
                self.pick(("claude", OTHER), "low", "auto")
                self.chat("Before")
                self.pick(("claude", FABLE), "high", "auto")
                self.chat("Edit once")
                self.assertFalse(w.session.pending)
                first, last = self.turns("claude")[-2:]
                self.assertEqual(first["sid"], last["sid"])
                self.assertNotEqual(first["pid"], last["pid"])
                self.assertEqual((last["model"], last["effort"]), (FABLE, "high"))
                calls = [c for c in self.calls("claude") if c.get("sid") == first["sid"]]
                self.assertEqual([c["prompt"] for c in calls if "prompt" in c], ["Before", "Edit once"])
                self.assertEqual([c["setting"]["subtype"] for c in calls if "setting" in c],
                                 ["set_model", "apply_flag_settings"] if "refuse" in case else ["set_model"])

    def test_permission_and_tool_changes_still_restart_before_switching_models(self):
        self.state(claude={"catalog": [
            {"value": "sonnet", "resolvedModel": OTHER, "supportedEffortLevels": ["low", "medium", "high"]},
            {"value": "fable", "resolvedModel": FABLE, "supportedEffortLevels": ["low", "medium", "high"]},
            {"value": "basic", "resolvedModel": "claude-basic-9-9", "supportsEffort": False}]})
        w = self.launch("claude", "codex")
        self.pick_main(("claude", OTHER), "low", "auto")
        self.chat("First")
        self.pick_main(("claude", OTHER), "high", "auto")
        self.chat("Second")
        self.pick_main(("claude", FABLE), "low", "read")
        self.chat("Third")
        w.save(lambda d: [team.set_helper(d, role, policy="off") for role in team.HELPERS])
        self.pick_main(("claude", OTHER), "medium", "read")
        self.chat("Fourth")
        self.pick_main(("claude", "claude-basic-9-9"), None, "read")
        self.chat("No effort flag")
        turns = self.turns("claude")
        self.assertEqual(len({t["sid"] for t in turns}), 1)
        self.assertEqual(len(self.connections("claude")), 4)
        self.assertNotIn("--effort", turns[-1]["args"])
        self.assertEqual([c["setting"]["subtype"] for c in self.calls("claude") if "setting" in c], ["apply_flag_settings"])

    def test_a_successful_control_does_not_excuse_an_unexpected_answering_model(self):
        self.state(claude={"ignore_model_change": True})
        w = self.launch("claude")
        self.pick(("claude", OTHER), "low", "auto")
        self.chat("First")
        self.pick(("claude", FABLE), "medium", "auto")
        self.chat("Next")
        self.assertTrue(w.session.retryable)
        self.assertIn(providers.ADVICE["switched"], w.session.pending[0].stop_reason)
        self.assertEqual(len(self.connections("claude")), 1)
        self.assertEqual([t["prompt"] for t in self.turns("claude")], ["First", "Next"])


class ClaudeRefusal(ChoiceFixture):
    def test_change_model_after_restart_then_a_real_limit_without_a_result(self):
        self.state(claude=REFUSAL)
        w = self.launch("claude")
        self.pick(("claude", FABLE), "low", "auto")
        sid = self.chat("Check the document")
        reason = w.session.pending[0].stop_reason
        self.assertIn(providers.ADVICE["model"], reason)
        self.assertIn(REASON, reason)
        self.state(claude={"reject_model": FABLE, "refusal": [
            {"type": "rate_limit_event", "rate_limit_info": {**REJECTED, "rateLimitType": "five_hour"}}]})
        w = self.restart()
        w.restore(sid)
        self.idle()
        self.pick(("claude", OTHER), "low", "auto")
        self.chat("Check again")
        self.assertFalse(w.session.pending)
        self.assertEqual([option(t, "--model") for t in self.turns("claude")], [FABLE, OTHER])
        self.pick(("claude", FABLE), "low", "auto")
        self.chat("One last check")
        self.assertIn(providers.ADVICE["quota"], w.session.pending[0].stop_reason)

    def test_always_helper_keeps_the_reason_then_runs_another_model_after_restart(self):
        self.state(codex={"handoffs": [{"role": "review", "task": "Check main.py"}]}, claude=REFUSAL)
        w = self.launch("codex", "claude")
        w.save(lambda cfg: team.set_helper(cfg, "review", provider="claude", model=FABLE, policy="always"))
        self.send("Use a reviewer", provider="codex")
        self.idle()
        report, = (c["report"] for c in self.calls("codex") if "handoff" in c)
        self.assertIn(REASON, report)
        self.assertIn(team.instead(w.session.config(), "review"), report)
        card, = w.thread_view.findChildren(HelperWork)
        self.assertIn(REASON, card.head.title.full)
        kept, = (e[2] for e in Archive.read(w.session)[0][-1]["events"] if e[1] == "helper")
        self.assertFalse(kept["ok"])
        self.assertIn(REASON, kept["reason"])
        sid = w.active_id
        w = self.restart()
        w.restore(sid)
        self.idle()
        card, = w.thread_view.findChildren(HelperWork)
        self.assertIn(REASON, card.head.title.full)
        w.save(lambda cfg: team.set_helper(cfg, "review", model=OTHER))
        self.chat("Review again")
        self.assertEqual([option(t, "--model") for t in self.turns("claude")], [FABLE, OTHER])
        kept, = (e[2] for e in Archive.read(w.session)[0][-1]["events"] if e[1] == "helper")
        self.assertTrue(kept["ok"])


# Only new families. Concrete IDs run from 81 to 100 characters including the suffix on Antigravity.
MODELS = {"codex": ("nova-".ljust(81, "x"), "iris-".ljust(100, "y")),
          "claude": ("claude-nova-".ljust(81, "x"), "claude-iris-".ljust(100, "y")),
          "agy": ("gemini-10-nova-".ljust(77, "x"), "gemini-10-iris-".ljust(95, "y"))}
LEVELS = ["low", "high"]
CATALOGS = {
    "codex": {"catalog": [{"slug": name, "supported_reasoning_levels": [{"effort": e} for e in LEVELS],
                           "supports_search_tool": True} for name in MODELS["codex"]]},
    "claude": {"catalog": [{"value": alias, "resolvedModel": name, "supportedEffortLevels": LEVELS}
                           for alias, name in zip(("nova", "iris"), MODELS["claude"])]},
    "agy": {"acp_models": MODELS["agy"], "catalog": [
        f"{name}-{level}\t{name} ({level})" for name in MODELS["agy"] for level in LEVELS]}}


class NewFamilies(ChoiceFixture):
    def test_main_and_every_helper_size_with_and_without_constraints(self):
        self.state(**CATALOGS)
        cfg = config.defaults()
        for service in cfg["providers"].values():
            service["enabled"] = True
        lists = {p: providers.catalog(p, str(self.project)) for p in MODELS}
        for p, (first, second) in MODELS.items():
            self.assertEqual({providers.model_key(p, m) for m in lists[p]}, {first, second})
            for effort in (None, "high"):
                team.set_helper(cfg, "review", provider=p, effort=effort)
                for allowed in (None, [second]):
                    cfg["providers"][p]["allowed_models"] = allowed
                    for size in ("main", *team.SIZES):
                        with self.subTest(p, effort=effort, allowed=allowed, size=size):
                            if size == "main":
                                stage = team.make_plan("Check", cfg, config.PROVIDERS, lists.get,
                                                       provider=p, effort=effort).stages[0]
                            else:
                                stage = team.helper_stage(cfg, {"role": "review", "model": size}, config.PROVIDERS,
                                                          lists.get, main="codex" if p != "codex" else "agy", write=False)
                            if p == "claude" and not allowed and not effort:
                                self.assertEqual((stage.model, stage.effort), (None, None))
                            else:
                                self.assertIn(stage.model, [m.name for m in lists[p] if stage.effort in m.efforts])
                                self.assertTrue(providers.model_allowed(p, stage.model, allowed))
                                if effort:
                                    self.assertEqual(stage.effort, effort)

    def test_antigravity_resumes_before_sending_if_only_the_model_changed_successfully(self):
        a, b = MODELS["agy"]
        self.state(agy=CATALOGS["agy"])
        w = self.launch("agy")
        for failure in ("refused", "different", "silent"):
            with self.subTest(failure):
                self.state(agy={**CATALOGS["agy"], "switch_failure": failure})
                w.new()
                self.idle()
                self.pick(("agy", a), "low", "auto")
                self.chat("Before")
                self.pick(("agy", b), "high", "auto")
                self.chat("Edit once")
                self.pick(("agy", b), "high", "read")
                self.chat("Check")
                turns = self.turns("agy")[-3:]
                self.assertEqual([t["prompt"] for t in turns[1:]], ["Edit once", "Check"])
                self.assertEqual([(t["model"], t["effort"]) for t in turns], [(a, "low"), (b, "high"), (b, "high")])
                self.assertEqual(len({t["sid"] for t in turns}), 1)
                self.assertEqual(len({t["pid"] for t in turns}), 3)
                self.assertEqual([c["model"] for c in self.calls("agy") if "failed_change" in c
                                  and c["failed_change"]["sessionId"] == turns[0]["sid"]], [b])

    def test_seven_messages_in_the_same_remote_session(self):
        self.state(**CATALOGS)
        w = self.launch(*MODELS)
        for p, (a, b) in MODELS.items():
            with self.subTest(p):
                w.new()
                self.idle()
                choices = [(a, "low"), (a, "low"), (a, "high"), (b, "high"), (b, "low"), (a, "low"), (a, "low")]
                messages = [f"Message {i}" for i in range(7)]
                for i, (model, effort) in enumerate(choices):
                    if i == 6:
                        w = self.restart()
                        w.restore(sid)
                        self.idle()
                        self.assertEqual(self.look()[:2], ((p, model), effort))
                    elif not i or choices[i] != choices[i - 1]:
                        self.pick((p, model), effort, "auto")
                    sid = self.chat(messages[i])
                    self.assertFalse(w.session.pending)
                turns = self.turns(p)
                self.assertEqual([t["prompt"].partition("\n\n[Nexus]")[0] for t in turns], messages)
                self.assertEqual([t["prompt"] for t in turns[1:]], messages[1:])
                self.assertEqual(len({t["sid"] for t in turns}), 1)
                self.assertFalse(any("injected" in c for c in self.calls(p)))
                # Claude snapshots its initial system prompt exactly once for an uncompacted chat.
                self.assertEqual([c["snapshot"] for c in self.calls(p) if "snapshot" in c],
                                 [self.connections(p)[0]["rules"]] if p == "claude" else [])
                actual = [(t["model"], t["effort"]) for t in turns]
                self.assertEqual(actual, choices)
                if p in ("claude", "agy"):
                    self.assertEqual(len(self.connections(p)), 2)  # start and restart
                    self.assertEqual(len({t["pid"] for t in turns[:6]}), 1)
                self.assertEqual([t["answers"][-1]["model"] for t in Archive.read(w.session)[0]],
                                 [m + "-" + e if p == "agy" else m for m, e in choices])
