"""Model discovery, local policy and dispatch guard tests using only offline clients."""
import json
import os
from unittest import mock

from nexus_terminal import app, planner, providers, team
from nexus_terminal.config import ConfigStore
from nexus_terminal.tests.test_nexus_terminal import Base


class ModelPolicy(Base):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.dict(os.environ, self.env))
        self.store = ConfigStore(self.config)

    def test_claude_initialize_uses_only_the_matching_model_response(self):
        def response(key, rows):
            return json.dumps({"type": "control_response", "response": {"request_id": key, "subtype": "success",
                               "response": {"models": rows, "other": "private data"}}})
        rows = [{"value": "default"}, {"value": "--bad"}, {"value": "missing space"},
                {"value": "opus", "resolvedModel": "claude-opus-9", "displayName": "Opus 9",
                 "supportedEffortLevels": ["low", "high", "new-level", "high", "bad value"]},
                {"value": "claude-opus-9"}, {"value": "claude-old", "supportsEffort": False,
                                           "supportedEffortLevels": ["medium"]}]
        raw = "invalid\n" + response("other", [{"value": "other"}]) + "\n" + response("nexus-model-list", rows)
        models = providers.parse_claude_catalog(raw)
        self.assertEqual([(m.name, m.efforts) for m in models],
                         [("claude-opus-9", ("low", "high", "new-level")), ("claude-old", ())])
        self.assertNotIn("private data", repr(models))
        self.assertEqual(providers.pick_model("claude", models, "balanced", "medium", "claude-old"),
                         ("claude-old", None))
        with self.assertRaises(ValueError):
            providers.pick_model("claude", models, "quality", "high", "claude-old", "high")
        small = providers.Model("claude-haiku-9", ("low",), family="haiku")
        for wanted in (None, "haiku"):  # the client may replace the short name with another model
            self.assertEqual(providers.pick_model("claude", [*models, small], "economy", "low", wanted), ("claude-haiku-9", "low"))
        with mock.patch.object(providers.process, "capture", return_value=(None, "")):
            fallback = providers.catalog("claude", str(self.project))
        self.assertEqual(fallback, providers.claude_aliases())
        with self.assertRaises(ValueError):
            providers.pick_model("claude", fallback, "quality", "high", allowed=["claude-opus-9"])
        self.assertEqual(self.calls(), [])

    def test_alias_upgrade_does_not_grant_a_new_version(self):
        catalog = [providers.Model("claude-opus-10", ("medium", "high"), family="opus"),
                   providers.Model("claude-opus-9", ("medium", "high"))]
        allowed = ["claude-opus-9"]

        def choose(rows, key=None):
            return providers.pick_model("claude", rows, "quality", "high", key, allowed=allowed)

        self.assertEqual(choose(catalog), ("claude-opus-9", "high"))
        for rows, value in ((catalog, "opus"), (catalog, "claude-opus-10"), (catalog[:1], None), ([], None)):
            with self.assertRaises(ValueError):
                choose(rows, value)

    def test_automatic_model_with_explicit_effort_and_future_level(self):
        models = providers.parse_codex_catalog(json.dumps({"models": [
            {"slug": "gpt-small", "supported_reasoning_levels": [{"effort": "low"}]},
            {"slug": "gpt-new", "supported_reasoning_levels": [{"effort": v} for v in
                   ("medium", "high", "ultra", "persistent", "new-level", "--bad")]},
            {"slug": "hidden", "visibility": "hide", "supported_reasoning_levels": [{"effort": "high"}]}]}))
        self.assertEqual(models[1].efforts, ("medium", "high", "ultra", "persistent", "new-level"))
        for key in ("ultra", "persistent", "new-level"):
            plan = team.make_plan("질문", self.store.load(), ["codex"], lambda _: models, effort=key)
            self.assertEqual((plan.stages[0].model, plan.stages[0].effort), ("gpt-new", key))
        for allowed in (["gpt-small"], ["hidden"], ["gpt-unavailable"], []):
            with self.assertRaises(ValueError):
                providers.pick_model("codex", models, "quality", "high", want_effort="persistent", allowed=allowed)
        self.assertEqual(providers.pick_model("codex", models, "quality", "xhigh", allowed=["gpt-new"]),
                         ("gpt-new", "high"))

    def test_the_main_agent_and_every_helper_enforce_all_three_lists(self):
        catalogs = {p: providers.catalog(p, str(self.project)) for p in ("codex", "claude", "agy")}
        allowed = {"codex": "gpt-mini", "claude": "claude-opus-9-9", "agy": "claude-opus-9"}
        cfg = self.store.load()
        for p, model in allowed.items():
            cfg["providers"][p].update(enabled=True, allowed_models=[model])
        for p in allowed:
            stages = [team.make_plan("질문", cfg, list(allowed), catalogs.__getitem__, provider=p).stages[0]]
            for role in team.HELPERS:
                team.set_helper(cfg, role, provider=p)
                stages += [team.helper_stage(cfg, {"role": role, "model": size}, list(allowed), catalogs.__getitem__, main="codex", write=True)
                           for size in team.SIZES]
            for stage in stages:
                self.assertEqual(stage.provider, p)
                self.assertTrue(providers.model_allowed(p, stage.model, [allowed[p]]))
        for p, bad in (("codex", "gpt-top"), ("claude", "sonnet"), ("agy", "gemini-9-pro-low")):
            with self.assertRaises(planner.PlanError):
                team.make_plan("질문", cfg, list(allowed), catalogs.__getitem__, provider=p, model=bad)
        self.assertFalse(self.turns())

    def test_unsupported_or_malformed_list_is_never_unrestricted(self):
        for value in (None, "all", [None], {}, ["gpt-top", "--bad"], []):
            self.store.update(lambda d: d["providers"]["codex"].update(enabled=True, allowed_models=value))
            self.assertEqual(self.store.load()["providers"]["codex"]["allowed_models"], [])
            self.assertNotEqual(self.cli("run", "질문", "--provider", "codex")[0], 0)
        self.assertFalse(self.turns())

    def test_restricting_after_plan_blocks_both_dispatch_and_resume(self):
        self.store.update(lambda d: d["providers"]["codex"].update(enabled=True))
        session = app.Session(self.store, str(self.project))
        self.addCleanup(session.close)
        plan = team.make_plan("질문", self.store.load(), ["codex"], session.catalog, provider="codex", model="gpt-top",
                              effort="persistent")
        session.last_options = {"provider": "codex", "model": "gpt-top", "effort": "persistent"}
        self.store.update(lambda d: d["providers"]["codex"].update(allowed_models=["gpt-mini"]))
        self.assertEqual(session.execute(plan), app.FAILED)
        second = app.Session(self.store, str(self.project))
        self.addCleanup(second.close)
        second.restore(session.journal.sid)
        self.assertEqual(second.pending[0].stages[0].effort, "persistent")
        self.assertEqual(second.execute(*second.pending), app.FAILED)
        self.assertFalse(self.turns())
