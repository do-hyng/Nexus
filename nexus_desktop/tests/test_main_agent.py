"""One main agent answers every message. Helpers run only when it asks for one."""
from __future__ import annotations

from pathlib import Path
import tempfile
from unittest import mock

from PySide6.QtWidgets import QDialog

from nexus_desktop import modes, window
from nexus_desktop.engine import preferences
from nexus_desktop.organize import DeleteDialog
from nexus_desktop.permission_ui import ToolPrompt
from nexus_desktop.settings import AGENTS, Settings
from nexus_terminal import codex_rpc, config, lead, leftovers, planner, providers, team
from nexus_terminal.config import ConfigStore
from nexus_terminal.sessions import Journal
from nexus_terminal.transport import Interrupted, Refused

from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_desktop.tests.test_recent import intercept

CODE = {"role": "code", "task": "Add a parser for the settings file.", "files": ["settings.py"], "level": "normal"}


class Choices(DesktopFixture):
    def configured(self, *names, **values):
        data = config.defaults()
        for name in names or config.PROVIDERS:
            data["providers"][name]["enabled"] = True
        data.update(values)
        return data

    def test_starting_setup_needs_no_saved_choice(self):
        cfg = self.configured()
        enabled = list(config.PROVIDERS)
        self.assertEqual(team.main_provider(cfg, enabled), "codex")
        self.assertEqual(team.available(cfg, enabled, "codex"),
                         {"code": (("claude",), "auto"), "docs": (("agy",), "auto"),
                          "research": (("agy",), "auto"), "review": (("claude", "agy", "codex"), "auto")})
        self.assertNotIn("assign", team.rules(cfg, enabled, "codex"))
        for main in enabled:
            self.assertEqual([t["name"] for t in team.tools(cfg, enabled, main)], ["delegate", "collect"])
        cfg["parallel"] = False  # Antigravity ends a call after three minutes, so it still needs a way to wait on
        self.assertEqual([len(team.tools(cfg, enabled, main)) for main in ("codex", "claude", "agy")], [2, 1, 2])
        # Codex keeps the tools a conversation starts with. The rules say what applies now, and change with the settings.
        self.assertEqual([team.ONE_BY_ONE in team.rules(cfg, enabled, main) for main in ("codex", "claude", "agy")], [True, False, False])

    def test_a_fixed_choice_is_never_replaced_in_silence(self):
        cfg = self.configured("codex", "agy")
        enabled = ["codex", "agy"]
        team.set_helper(cfg, "code", provider="claude", policy="always")
        team.set_helper(cfg, "docs", provider="agy", policy="always")
        rules = team.rules(cfg, enabled, "codex")
        self.assertRegex(rules, r"helper: docs \(.*Never do it yourself.*comes before")
        self.assertRegex(rules, r"switched off now: code \(.*ask whether you may")
        self.assertIn("ask whether you may do it instead", team.instead(cfg, "code"))
        self.assertEqual(team.missing(cfg, enabled, "codex"), {"code": ("claude", "always")})
        team.set_helper(cfg, "code", policy="auto")
        self.assertNotIn("switched off", team.rules(cfg, enabled, "codex"))
        self.assertEqual(team.instead(cfg, "code"), "Do this part yourself and mention it in your answer.")
        self.assertEqual(team.instead(self.configured(), "review"), "Do this part yourself.")
        team.set_helper(cfg, "code", policy="off")
        self.assertEqual(team.missing(cfg, enabled, "codex"), {})

    def test_the_chat_says_once_that_an_assigned_ai_is_off(self):
        w = self.launch("codex", "agy")
        w.save(lambda d: team.set_helper(d, "code", provider="claude", policy="always"))
        said = []
        w.session.send_event, send = lambda e, d: (said.append(d["text"]) if e == "warning" else None, send(e, d)), w.session.send_event
        for text in ("하나", "둘"):
            self.send(text, provider="codex")
            self.idle()
        self.assertEqual(said, ["코드 작성 역할을 맡긴 Claude이(가) 꺼져 있습니다. 이 일은 메인 AI가 먼저 물어보고 합니다."])
        self.assertIn("switched off now: code", self.connections()[-1]["rules"])

    def test_disabled_services_never_become_helpers(self):
        cfg = self.configured("codex")
        self.assertEqual(team.available(cfg, ["codex"], "codex"), {})
        self.assertEqual(team.tools(cfg, ["codex"], "codex"), ())
        with self.assertRaises(planner.PlanError):
            team.main_provider(cfg, ["codex"], "claude")

    def test_policy_and_damaged_values(self):
        cfg = self.configured()
        enabled = list(config.PROVIDERS)
        team.set_helper(cfg, "docs", policy="always")
        team.set_helper(cfg, "code", policy="off")
        self.assertIn("docs", team.rules(cfg, enabled, "codex"))
        for main in ("claude", "agy", "codex"):
            tool = team.tools(cfg, enabled, main)[0]
            roles = tool["inputSchema"]["properties"]["parts"]["items"]["properties"]["role"]["enum"]
            later = main == "codex"  # its conversation keeps this definition, so it names what can be switched on later
            self.assertEqual(("code" in roles, "- code: " in tool["description"], "(switched off now)" in tool["description"]), (later,) * 3)
            self.assertNotIn("(docs, code", team.rules(cfg, enabled, main))
        cfg["main"] = {"provider": "nobody", "model": "--flag", "effort": 3}
        cfg["helpers"] = {"docs": ["bad"], "code": {"policy": "sometimes", "provider": 7}}
        self.assertEqual(team.main_choice(cfg), {"provider": None, "model": None, "effort": None})
        self.assertEqual(team.helper_choice(cfg, "docs")["policy"], "auto")
        self.assertIsNone(team.helper_choice(cfg, "code")["provider"])

    def test_malformed_calls_are_refused(self):
        for bad in (None, {}, {"role": "admin", "task": "x"}, {"role": "code", "task": " "},
                    {**CODE, "files": "a.py"}, {**CODE, "level": "max"}, {**CODE, "model": "gpt-top"}, {**CODE, "effort": "max"},
                    {**CODE, "service": "gemini"}, {**CODE, "background": "yes"},
                    {"parts": []}, {"parts": CODE}, {"parts": [CODE, None]}, {"parts": [CODE] * 5}):
            with self.assertRaises(planner.PlanError):
                team.arguments(bad)
        read = {k: CODE[k] for k in ("role", "task", "files")} | {"model": "standard"}
        self.assertEqual(team.arguments({"parts": [CODE, CODE], "background": True}), ([read, read], True))
        self.assertEqual(team.arguments(CODE), ([read], False))  # a conversation from before "parts"

    def stage(self, cfg, role, *, main="codex", authors=None, **call):
        catalogs = {"claude": providers.claude_aliases(), "codex": [], "agy": [
            providers.Model(f"gemini-9-{size}-{e}", efforts=(e,), family=f"gemini-9-{size}")
            for size in ("pro", "flash") for e in ("low", "medium", "high")]}
        stage = team.helper_stage(cfg, {"role": role, **call}, list(config.PROVIDERS), catalogs.get, main=main, write=True,
                                  authors=authors)
        return stage

    def test_the_main_agent_picks_what_is_on_automatic(self):
        cfg = self.configured()
        for role in ("research", "code"):
            team.set_helper(cfg, role, provider=None)
        tool = team.tools(cfg, list(config.PROVIDERS), "codex")[0]
        fields = tool["inputSchema"]["properties"]["parts"]["items"]["properties"]
        self.assertEqual(fields["service"]["enum"], ["codex", "claude", "agy"])
        self.assertEqual((fields["model"]["enum"], "level" in fields), (["small", "standard", "top"], False))
        self.assertIn("agy (Antigravity)", tool["description"])
        self.assertEqual(self.stage(cfg, "research").provider, "agy")
        picked = self.stage(cfg, "research", service="claude", model="top", effort="low")
        self.assertEqual((picked.provider, picked.model, picked.effort), ("claude", "opus", "low"))
        self.assertEqual(self.stage(cfg, "research", service="agy", model="small", effort="high").model, "gemini-9-flash-high")
        self.assertEqual(self.stage(cfg, "code", service="codex").provider, "claude")  # never the main agent's own service

    def test_a_saved_choice_wins_over_the_main_agent(self):
        cfg = self.configured()
        team.set_helper(cfg, "code", provider="claude", model="sonnet", effort="high")
        stage = self.stage(cfg, "code", service="agy", model="top", effort="low")
        self.assertEqual((stage.provider, stage.model, stage.effort), ("claude", "sonnet", "high"))
        for role in team.HELPERS:
            team.set_helper(cfg, role, provider="claude", model="sonnet", effort="high")
        for main in config.PROVIDERS:
            fields = team.tools(cfg, list(config.PROVIDERS), main)[0]["inputSchema"]["properties"]["parts"]["items"]["properties"]
            extra = {"service", "model", "effort"} if main == "codex" else set()
            self.assertEqual(set(fields), {"role", "task", "files", "request_turn"} | extra)
        self.assertEqual(self.stage(cfg, "review", authors={"claude": 2}).provider, "claude")

    def test_an_automatic_review_goes_to_someone_who_did_not_write(self):
        cfg = self.configured()
        for authors, wanted, expected in ((None, None, "claude"), (None, "codex", "claude"), ({"claude": 1}, None, "agy"),
                                          ({"claude": 1}, "claude", "agy"), ({"claude": 1}, "codex", "codex"),
                                          ({"claude": 1, "agy": 1}, None, "codex"), ({"codex": 3}, "agy", "agy")):
            with self.subTest(authors=authors, wanted=wanted):
                stage = self.stage(cfg, "review", authors=authors, **({"service": wanted} if wanted else {}))
                self.assertEqual((stage.provider, stage.role, stage.write), (expected, "검토", False))
        everyone = self.stage(cfg, "review", authors={"claude": 5, "agy": 1, "codex": 1}, service="claude")
        self.assertEqual((everyone.provider, everyone.role), ("agy", team.OWN_WORK))


class MainAgent(DesktopFixture):
    def test_any_request_is_one_native_turn_with_the_users_own_words(self):
        w = self.launch("codex")
        text = "바탕화면에 있는 brief.txt 보고 로그인 페이지를 구현하고 검토해줘"
        self.send(text)
        self.idle()
        self.assertEqual([t["prompt"] for t in self.turns()], [text])
        start = self.connections()[0]
        self.assertEqual((start["scope"], start["reviewer"]), ("workspace-write", "auto_review"))
        self.assertEqual(start["cwd"], str(self.project))
        self.assertEqual(list(self.project.iterdir()), [])
        self.send("이어서 버튼도 바꿔줘")
        self.idle()
        self.assertEqual(self.turns()[1]["prompt"], "이어서 버튼도 바꿔줘")
        self.assertEqual(self.turns()[1]["pid"], self.turns()[0]["pid"])
        self.assertEqual(w.session.journal.state, "done")

    def test_claude_keeps_its_own_tools_and_settings(self):
        self.launch("claude")
        self.send("구조 설명해줘")
        self.idle()
        args = self.turns("claude")[0]["args"]
        for flag in ("--tools", "--setting-sources", "--strict-mcp-config", "--disable-slash-commands",
                     "--no-session-persistence"):
            self.assertNotIn(flag, args)
        self.assertEqual(args[args.index("--permission-mode") + 1], "auto")
        self.assertIn("ANTHROPIC_API_KEY", args[args.index("--settings") + 1])

    def test_access_reaches_each_client_and_keeps_the_conversation(self):
        w = self.launch("codex", "claude")
        for mode in ("manual", "auto", "read"):
            w.session.access.select(mode, w.session.cwd)
            self.send("확인", provider="codex")
            self.idle()
        seen = self.connections("codex")
        self.assertEqual([(c["scope"], c["policy"], c["reviewer"]) for c in seen],
                         [lead.CODEX_ACCESS[m] for m in ("manual", "auto", "read")])
        self.assertEqual({c["sid"] for c in seen}, {seen[0]["sid"]})
        self.assertEqual([c["connect"] for c in seen], ["thread/start"] + ["thread/resume"] * 2)
        for mode in ("manual", "auto", "read"):
            w.session.access.select(mode, w.session.cwd)
            self.send("확인", provider="claude")
            self.idle()
        turns = self.turns("claude")
        self.assertEqual([t["args"][t["args"].index("--permission-mode") + 1] for t in turns],
                         [lead.CLAUDE_ACCESS[m] for m in ("manual", "auto", "read")])
        self.assertEqual(len({t["sid"] for t in turns}), 1)

    def test_a_mode_replaces_a_wider_setting_in_the_users_own_client(self):
        for name, native in (("codex", ["danger-full-access", "never", "user"]), ("claude", "bypassPermissions")):
            self.state(**{name: {"native": native}})
            w = self.launch(name)
            self.send("파일 정리해줘", provider=name)
            self.idle()
            self.assertEqual(w.session.journal.state, "done")
            w.close()
        self.assertEqual(self.connections()[0]["scope"], "workspace-write")
        worker = mock.Mock(lead=lead.Lead("auto"))
        with self.assertRaises(Interrupted):
            lead.LeadWorker.observed(worker, {"permissionMode": "bypassPermissions"})

    def test_modes_saved_by_earlier_versions_open_as_the_closest_one(self):
        w = self.launch()
        for old, now in (("ask", "auto"), ("block", "manual"), ("manual", "manual"), ("read", "read"), ("unknown", "auto")):
            cfg = {"desktop": {"workspace_access": {"p": old}}}
            self.assertEqual(modes.access_mode(cfg, w.session.cwd, "p"), now)

    def test_a_saved_default_model_of_an_earlier_version_becomes_the_main_agent(self):
        w = self.launch("codex", "claude")
        w.save(lambda d: d["providers"]["codex"].update(model="gpt-top", effort="high"))
        self.assertEqual(team.main_choice(w.cfg), {"provider": "codex", "model": "gpt-top", "effort": "high"})
        w.save(lambda d: team.set_main(d, provider="claude", model=None, effort=None))
        self.assertEqual(team.main_choice(w.cfg), {"provider": "claude", "model": None, "effort": None})

    def test_a_chosen_model_runs_as_chosen_and_continues_the_same_chat(self):
        w = self.launch("codex")
        ConfigStore(self.config).update(lambda d: team.set_main(d, provider="codex", model="gpt-top", effort="high"))
        w.cfg = w.store.load()
        w.refresh_services()
        self.send("첫 질문")
        self.idle()
        self.send("어려운 작업", provider="codex", model="gpt-prev", effort="xhigh")
        self.idle()
        turns = self.turns()
        self.assertEqual([(t["model"], t["effort"]) for t in turns], [("gpt-top", "high"), ("gpt-prev", "xhigh")])
        self.assertEqual(turns[0]["sid"], turns[1]["sid"])

    def test_another_main_agent_gets_only_what_it_missed(self):
        self.launch("codex", "claude")
        self.send("첫 질문", provider="codex")
        self.idle()
        self.send("둘째 질문", provider="claude")
        self.idle()
        self.assertIn("첫 질문", self.turns("claude")[0]["prompt"])
        self.send("셋째 질문", provider="claude")
        self.idle()
        self.assertEqual(self.turns("claude")[1]["prompt"], "셋째 질문")
        self.send("넷째 질문", provider="codex")
        self.idle()
        back = self.turns("codex")[1]["prompt"]
        self.assertNotIn("첫 질문", back)
        self.assertIn("둘째 질문", back)
        self.assertIn("셋째 질문", back)

    def test_stopping_keeps_the_native_conversation(self):
        self.state(codex={"mode": "await_interrupt"})
        w = self.launch("codex")
        self.send("오래 걸리는 작업")
        self.wait(lambda: any(c.get("waiting_for_stop") for c in self.calls()))
        w.stop()
        self.idle()
        self.assertFalse(w.session.pending)
        self.state()
        self.send("방향을 바꿔서 다시 해줘")
        self.idle()
        first, second = self.turns()
        self.assertEqual(second["prompt"], "방향을 바꿔서 다시 해줘")
        self.assertEqual(first["sid"], second["sid"])

    def test_retry_does_not_send_a_received_request_again(self):
        self.state(codex={"mode": "quota"})
        w = self.launch("codex")
        self.send("보고서 만들어줘")
        self.idle()
        self.assertTrue(w.resume.isVisible())
        self.state()
        w.chat.retry()
        if w.state != "idle":
            self.wait(lambda: w.state == "idle" or w.prompt)
        if w.prompt:
            w.prompt.accept()
        self.idle()
        self.assertEqual(len(self.turns()), 2)
        self.assertNotIn("보고서", self.turns()[1]["prompt"])
        self.assertFalse(w.session.pending)

    def test_client_tools_outside_nexus_can_be_approved(self):
        self.state(claude={"claude_tool": "mcp__calendar__create", "input": {}})
        self.launch("claude")
        self.send("일정 만들어줘")
        card = self.inline(ToolPrompt)
        card.accept()
        self.idle()
        self.assertEqual([c["permission"] for c in self.calls() if "permission" in c], ["allow"])

    def test_codex_server_question_is_shown_and_forms_are_declined(self):
        for fields, expected in (({}, "accept"), ({"code": {"type": "string"}}, "decline")):
            self.state(codex={"mode": "elicit", "fields": fields})
            w = self.launch("codex")
            self.send("일정 만들어줘")
            if not fields:
                self.inline(ToolPrompt).accept()
            self.idle()
            self.assertEqual([c["permission"] for c in self.calls() if "permission" in c][-1], expected)
            w.close()


class Delegation(DesktopFixture):
    def setUp(self):
        # Full access refuses AppData, where the default fixture lives.
        area = tempfile.TemporaryDirectory(prefix=".nexus-permission-test-", dir=Path(__file__).resolve().parents[2])
        self.addCleanup(area.cleanup)
        super().setUp()
        self.project = Path(area.name) / "내 프로젝트"
        self.project.mkdir()

    def handoffs(self):
        return [c for c in self.calls() if "handoff" in c]

    def test_both_main_clients_can_hand_off_and_get_a_report(self):
        for main, helper in (("codex", "claude"), ("claude", "codex")):
            self.state(**{main: {"handoffs": [CODE], "text": "마무리"}, helper: {"text": "파서를 추가했습니다."}})
            w = self.launch("codex", "claude")
            ConfigStore(self.config).update(lambda d, h=helper: team.set_helper(d, "code", provider=h))
            w.cfg = w.store.load()
            before = len(self.turns(helper))
            self.send("설정 기능 만들어줘", provider=main)
            self.idle()
            done = self.handoffs()[-1]
            self.assertTrue(done["handoff"], done)
            self.assertIn("파서를 추가했습니다.", done["report"])
            turn = self.turns(helper)[before]
            self.assertIn(CODE["task"], turn["prompt"])
            excerpt, _, assigned = turn["prompt"].partition("You are taking one part")
            self.assertIn("설정 기능 만들어줘", excerpt)
            self.assertNotIn("설정 기능 만들어줘", assigned)
            self.assertEqual([a["provider"] for a in w.activity.answers], [helper, main])
            self.assertFalse(w.activity.live)
            self.assertIsNone(w.session.crew)
            self.assertEqual(set(w.session.journal.links), {lead.key_for(main)})
            w.close()

    def test_codex_can_choose_helpers_after_a_fixed_choice_in_the_same_thread(self):
        w = self.launch("codex", "claude", "agy")

        def restrict(cfg):
            for role in team.HELPERS:
                team.set_helper(cfg, role, policy="off")
            team.set_helper(cfg, "code", provider="claude", model="sonnet", effort="high", policy="auto")

        w.save(restrict)
        self.send("First")
        self.idle()
        w.save(lambda d: team.set_helper(d, "code", provider=None, model=None, effort=None))
        self.state(codex={"handoffs": [{**CODE, "service": "agy", "model": "small", "effort": "low"}]})
        w.session.pool.close()
        self.send("Choose someone")
        self.idle()
        self.assertEqual(len({t["sid"] for t in self.turns("codex")}), 1)
        old = self.connections("codex")[-1]["tools"][0]
        fields = old["inputSchema"]["properties"]["parts"]["items"]["properties"]
        self.assertTrue({"service", "model", "effort"} <= set(fields))
        self.assertIn("agy", fields["service"]["enum"])
        self.assertIn("claude", fields["service"]["enum"])
        self.assertIn("claude or agy", self.heard("codex"))
        self.assertEqual(len(self.turns("agy")), 1)
        self.assertFalse(self.turns("claude"))

    def test_legacy_codex_with_fixed_fields_gets_the_new_tool_once_when_needed(self):
        w = self.launch("codex", "claude", "agy")
        def fixed(cfg):
            for role in team.HELPERS:
                team.set_helper(cfg, role, policy="off")
            team.set_helper(cfg, "code", provider="claude", model="sonnet", effort="high", policy="auto")

        w.save(fixed)
        tools = team.tools

        def old_tools(*args):
            definitions = tools(*args)
            fields = definitions[0]["inputSchema"]["properties"]["parts"]["items"]["properties"]
            for name in ("service", "model", "effort"):
                fields.pop(name, None)
            return definitions

        with mock.patch.object(team, "tools", old_tools):
            self.send("Keep the green button")
            self.idle()
        w.session.pool.close()
        self.send("Keep the layout")
        self.idle()
        w.save(lambda d: team.set_helper(d, "code", provider=None, model=None, effort=None))
        for text in ("Choose a helper", "Once more"):
            self.send(text)
            self.idle()
        first, fixed_again, automatic, later = self.turns("codex")
        self.assertEqual(first["sid"], fixed_again["sid"])
        self.assertNotEqual(first["sid"], automatic["sid"])
        self.assertIn("green button", automatic["prompt"])
        self.assertEqual(automatic["sid"], later["sid"])
        self.assertEqual(later["prompt"], "Once more")

    def test_an_upgrade_of_optional_helper_fields_waits_until_after_a_retry(self):
        w = self.launch("codex", "claude", "agy")
        tools = team.tools

        def legacy(*args):
            definitions = tools(*args)
            fields = definitions[0]["inputSchema"]["properties"]["parts"]["items"]["properties"]
            fields.pop("effort", None)
            return definitions

        self.state(codex={"mode": "quota"})
        with mock.patch.object(team, "tools", legacy):
            self.send("Keep the report")
            self.idle()
        self.assertTrue(w.session.retryable)
        self.state()
        w.chat.retry()
        self.wait(lambda: w.state == "idle" or w.prompt)
        if w.prompt:
            w.prompt.accept()
        self.idle()
        first, retry = self.turns("codex")
        self.assertEqual(first["sid"], retry["sid"])
        self.assertNotIn("Keep the report", retry["prompt"])
        self.send("Next task")
        self.idle()
        self.assertNotEqual(first["sid"], self.turns("codex")[-1]["sid"])

    def test_a_changed_assignment_reaches_a_codex_conversation_that_continues(self):
        def told():
            return [c["injected"] for c in self.calls("codex") if "injected" in c]
        w = self.launch("codex", "claude")
        self.send("페이지 만들어줘")
        self.idle()
        self.send("계속")
        self.idle()
        self.assertEqual(told(), [])  # nothing changed, so nothing is added
        w.save(lambda d: team.set_helper(d, "code", provider="claude", policy="always"))
        self.send("다시 계속해줘")
        self.idle()
        self.assertEqual([c["connect"] for c in self.connections()], ["thread/start"])
        (role, text), = told()[0]
        self.assertEqual(role, "developer")
        self.assertIn("assign this work to a helper: code (", text)
        self.send("이어서 해줘")
        self.idle()
        self.assertEqual(len(told()), 1)  # once is enough
        w.save(lambda d: team.set_helper(d, "code", provider="claude", policy="auto"))
        self.send("이제 직접 해도 돼")
        self.idle()
        self.assertEqual(len(told()), 2)
        self.assertIn("No work is assigned", told()[1][0][1])
        self.assertEqual(len({t["sid"] for t in self.turns("codex")}), 1)
        self.assertEqual(len({t["pid"] for t in self.turns("codex")}), 1)

    def test_switching_helper_service_updates_hot_codex_once_per_change(self):
        w = self.launch("codex", "claude", "agy")
        for who in ("claude", "agy", "agy", "claude"):
            w.save(lambda d: team.set_helper(d, "code", provider=who, policy="always"))
            self.send("Continue")
            self.idle()
        self.assertEqual(len({t["pid"] for t in self.turns("codex")}), 1)
        told = [c["injected"][0][1] for c in self.calls("codex") if "injected" in c]
        self.assertEqual(len(told), 2)
        self.assertIn("code: agy", told[0])
        self.assertIn("code: claude", told[1])

    def test_codex_restates_a_changed_assignment_after_compaction(self):
        w = self.launch("codex", "claude", "agy")
        w.save(lambda d: team.set_helper(d, "code", provider="claude", policy="always"))
        self.send("Begin")
        self.idle()
        w.save(lambda d: team.set_helper(d, "code", provider="agy", policy="always"))
        for request in ("Continue", "/compact", "After compression", "One more"):
            self.send(request)
            self.idle()
        told = [c["injected"][0][1] for c in self.calls("codex") if "injected" in c]
        self.assertEqual(len(told), 2)
        for rules in told:
            self.assertIn("code: agy", rules)

    def test_a_conversation_from_an_earlier_version_learns_the_assignment(self):
        w = self.launch("codex", "claude")
        self.send("페이지 만들어줘")
        self.idle()
        link = w.session.journal.links[lead.key_for("codex")]
        del link["rules"]
        w.save(lambda d: team.set_helper(d, "code", provider="claude", policy="always"))
        self.send("다시 계속해줘")
        self.idle()
        self.assertEqual(len([c for c in self.calls("codex") if "injected" in c]), 1)
        # Whether an older version had assigned something is unknown, so taking it back is said as well.
        w.save(lambda d: team.set_helper(d, "code", provider="claude", policy="auto"))
        del w.session.journal.links[lead.key_for("codex")]["rules"]
        w.session.pool.close("codex")
        self.send("이제 직접")
        self.idle()
        self.send("한 번 더")
        self.idle()
        told = [c["injected"] for c in self.calls("codex") if "injected" in c]
        self.assertEqual(len(told), 2)
        self.assertIn("No work is assigned", told[1][0][1])

    def test_an_older_codex_that_cannot_be_told_still_goes_on(self):
        w = self.launch("codex")
        self.send("하나")
        self.idle()
        del w.session.journal.links[lead.key_for("codex")]["rules"]
        w.session.pool.close("codex")
        call, asked = codex_rpc.Codex.call, []

        def refuse(rpc, clock, method, params):
            if method == "thread/inject_items":
                asked.append(method)
                raise Refused("unfinished", "unknown method")
            return call(rpc, clock, method, params)

        with mock.patch.object(codex_rpc.Codex, "call", refuse):
            self.send("둘")
            self.idle()
            self.assertEqual((len(asked), w.session.pending, w.session.journal.rounds), (1, None, 2))
            self.assertEqual(self.turns("codex")[-1]["prompt"], "둘")
            w.session.pool.close("codex")
            self.send("셋")  # it was not told yet, so the next connection tries again
            self.idle()
        self.assertEqual(len(asked), 2)

    def test_helper_line_survives_reopening(self):
        self.state(codex={"handoffs": [CODE]})
        w = self.launch("codex", "claude")
        self.send("설정 기능 만들어줘")
        self.idle()
        sid = w.active_id
        turns, _ = w.session.open_saved(sid)
        line, = (text for _, provider, text in turns[-1]["events"] if provider == "helper")
        self.assertEqual((line["provider"], line["role"], line["ok"]), ("claude", "코드 작성", True))

    def test_nothing_made_by_nexus_appears_among_the_users_own_chats(self):
        for main, helper in (("codex", "claude"), ("claude", "codex")):
            with self.subTest(main):
                self.state(**{main: {"handoffs": [CODE]}})
                w = self.launch("codex", "claude")
                ConfigStore(self.config).update(lambda d, h=helper: team.set_helper(d, "code", provider=h))
                w.cfg = w.store.load()
                before = len(self.calls("codex"))
                self.send("설정 기능 만들어줘", provider=main)
                self.idle()
                link, = w.session.journal.links.values()
                self.assertTrue(leftovers.noted(main, link["id"]))  # so it can be tidied up later
                started = {c["brief"]: c["hidden"] for c in self.calls("codex")[before:]
                           if c.get("connect") == "thread/start"}
                self.assertEqual(started, {False: True})  # saved, because Codex starts no subagent without a record, but hidden
                args = [t["args"] for t in self.turns("claude")][-1]
                self.assertEqual("--no-session-persistence" in args, helper == "claude")
                self.assertEqual(len([p for p in leftovers.folder().iterdir() if p.name.startswith(helper)]), 0)
                self.tidying.stop()
                with intercept(DeleteDialog, lambda dialog: QDialog.DialogCode.Accepted), \
                        mock.patch.object(window.leftovers, "sweep") as sweep:
                    w.confirm_removal(w.entries[0])
                    self.idle()
                self.tidying.start()
                self.assertEqual(sweep.call_args.args[1:], (["codex", "claude"], ((main, link["id"]),)))
                w.close()
                for file in leftovers.folder().iterdir():
                    file.unlink()

    def test_helper_never_gets_more_access(self):
        self.state(codex={"handoffs": [CODE, {**CODE, "role": "review"}]})
        w = self.launch("codex", "claude")
        w.session.access.select("read", w.session.cwd)
        self.send("설정 기능 만들어줘")
        self.idle()
        turn, = self.turns("claude")  # nobody writes in a read-only chat, so the first one was not started
        self.assertIn("find the problems", turn["prompt"])
        args = turn["args"]
        self.assertEqual(args[args.index("--permission-mode") + 1], "manual")
        self.assertNotIn("Write", args[args.index("--tools") + 1])

    def test_review_helper_stays_read_only_in_full_access(self):
        self.state(codex={"handoffs": [{**CODE, "role": "review"}]})
        w = self.launch("codex", "claude")
        w.session.access.select("full", w.session.cwd, confirmed=True)
        w.refresh_access()
        self.send("설정 기능 확인해줘")
        self.idle()
        self.assertEqual(self.connections()[0]["scope"], "danger-full-access")
        args = self.turns("claude")[0]["args"]
        self.assertNotIn("bypassPermissions", args)
        self.assertNotIn("Write", args[args.index("--tools") + 1])

    def test_chat_paused_in_an_earlier_version_continues_without_its_old_steps(self):
        stages = [planner.Stage("코드 작성", "code", "claude", "sonnet", "medium", True),
                  planner.Stage("검토", "review", "codex", "gpt-top", "high")]
        written = {"role": "코드 작성", "provider": "claude", "model": "sonnet", "effort": "medium", "text": "페이지를 만들었어요.",
                   "files": [], "denials": [], "usage": {}, "seconds": 1}
        question = {**written, "text": "어떤 배치로 할까요?"}
        for name, index, results, dialog in (
                ("review", 1, [written], []),
                ("question", 0, [], [{"at": 0, "question": question, "answer": None, "multiple": False}])):
            with self.subTest(name):
                plan = planner.Plan("페이지 만들어줘 " + name, "code", "normal", "auto", list(stages), dialog=dialog)
                journal = Journal(self.config, self.project)
                with journal.own():
                    journal.save("waiting" if dialog else "paused", [], (plan, index, results), {})
                w = self.launch("codex", "claude")
                before = len(self.turns())
                w.restore(journal.sid)
                self.idle()
                self.assertEqual(len(self.turns()), before)
                self.assertFalse(w.session.pending or w.resume.isVisible())
                self.send("이어서 해줘")
                self.idle()
                self.assertEqual(len(self.turns()), before + 1)
                last = self.turns()[-1]
                self.assertEqual(last["name"], "codex")
                self.assertIn(plan.request, last["prompt"])
                self.assertIn((question if dialog else written)["text"], last["prompt"])
                self.assertTrue(last["prompt"].endswith("이어서 해줘"))
                w.close()

    def test_unavailable_role_is_returned_to_the_main_agent(self):
        self.state(codex={"handoffs": [{**CODE, "role": "docs"}, {"role": "code"}]})
        w = self.launch("codex", "claude")
        ConfigStore(self.config).update(lambda d: team.set_helper(d, "docs", policy="off"))
        w.cfg = w.store.load()
        self.send("문서 정리해줘")
        self.idle()
        self.assertEqual([h["handoff"] for h in self.handoffs()], [False, False])
        self.assertFalse(self.turns("claude"))
        self.assertEqual(w.session.journal.state, "done")

    def test_failed_helper_does_not_fail_the_request(self):
        self.state(codex={"handoffs": [CODE]}, claude={"mode": "quota"})
        w = self.launch("codex", "claude")
        self.send("설정 기능 만들어줘")
        self.idle()
        self.assertFalse(self.handoffs()[0]["handoff"])
        self.assertEqual(w.session.journal.state, "done")

    def test_stop_reaches_a_running_helper(self):
        self.state(codex={"handoffs": [CODE]}, claude={"mode": "await_interrupt"})
        w = self.launch("codex", "claude")
        self.send("설정 기능 만들어줘")
        self.wait(lambda: any(c.get("waiting_for_stop") for c in self.calls("claude")))
        w.stop()
        self.idle()
        self.assertFalse(w.session.pending)
        self.assertIsNone(w.session.crew)
        self.assertFalse(w.activity.live)

    def test_a_claude_main_that_asks_about_edits_asks_about_a_writing_helper(self):
        self.state(claude={"handoffs": [CODE]})
        w = self.launch("codex", "claude")
        ConfigStore(self.config).update(lambda d: team.set_helper(d, "code", provider="codex"))
        w.session.access.select("manual", w.session.cwd)
        self.send("설정 기능 만들어줘", provider="claude")
        self.inline(ToolPrompt).reject()
        self.idle()
        self.assertFalse(self.handoffs()[0]["handoff"])
        self.assertFalse(self.turns("codex"))


class Pages(DesktopFixture):
    def test_main_and_helper_settings_are_saved(self):
        w = self.launch("codex", "claude")
        w.composer.provider.select_choice(("codex", "gpt-top"))
        pane = Settings(w, AGENTS)
        pane.main_agent.boxes["provider"].pick("claude")
        pane.main_agent.pick("provider")
        self.assertEqual(team.main_choice(w.store.load())["provider"], "claude")
        self.assertIn("Nexus", pane.main_note.text())
        self.assertIn("Claude", pane.main_note.text())
        self.assertEqual(w.composer.provider.choice(), ("codex", "gpt-top"))
        policy, picker, _ = pane.roles["code"]
        policy.pick("off")
        policy.activated.emit(policy.currentIndex())
        self.assertEqual(team.helper_choice(w.store.load(), "code")["policy"], "off")
        self.assertFalse(picker.isVisibleTo(pane))
        pane.close()

    def test_every_access_mode_has_a_name_and_a_client_mapping(self):
        self.assertEqual(set(modes.ACCESS_NAMES), set(lead.ACCESS))
        self.assertEqual(set(lead.CODEX_ACCESS), set(lead.CLAUDE_ACCESS))
        w = self.launch("codex")
        self.assertEqual(modes.mode_for(w), "auto")
        self.assertFalse([k for k in preferences(w.cfg) if k.startswith("ask_")])
        with mock.patch.object(w.session, "prepare") as prepare:
            prepare.side_effect = planner.PlanError("stop")
            self.send("질문")
            self.idle()
        self.assertEqual(prepare.call_args.args, ("질문", {}))
