"""Helpers work beside the main agent. Limits, order, files, delivery and stopping."""
from __future__ import annotations

from http.client import HTTPConnection
import json
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock

from nexus_desktop.engine import Archive
from nexus_desktop.permission_ui import ToolPrompt
from nexus_desktop.settings import AGENTS, Settings
from nexus_desktop.timeline import HelperWork
from nexus_terminal import codex_rpc, config, crew, outbox, planner, providers, team
from nexus_terminal.bridge import Bridge
from nexus_terminal.config import ConfigStore
from nexus_terminal.crew import Crew
from nexus_terminal.transport import Clock

from nexus_desktop.tests.test_desktop import DesktopFixture

CODE = {"role": "code", "task": "Add a parser.", "files": ["app.py"], "level": "normal"}
DOCS = {"role": "docs", "task": "Update the guide.", "files": ["guide.md"]}
LOOK = {"role": "research", "task": "Find where settings are read."}
REVIEW = {"role": "review", "task": "Check the parser.", "files": ["app.py"]}
ALL = {"collect": {}}


def side(call, **more):
    return {**call, "background": True, **more}


class SideBySide(DesktopFixture):
    def setUp(self):
        # Full access refuses AppData, where the default fixture lives.
        area = tempfile.TemporaryDirectory(prefix=".nexus-permission-test-", dir=Path(__file__).resolve().parents[2])
        self.addCleanup(area.cleanup)
        super().setUp()
        self.project = Path(area.name) / "내 프로젝트"
        self.project.mkdir()

    def answers(self):
        return [c for c in self.calls() if "handoff" in c]

    def spans(self, name):
        """(start, end) of every turn a fake client worked with a delay."""
        ends = {c["prompt"]: None for c in self.turns(name)}
        ends.update({c["finished"]: c["at"] for c in self.calls(name) if "finished" in c})
        return {c["prompt"]: (c["at"], ends[c["prompt"]]) for c in self.turns(name)}

    def overlap(self, a, b):
        return min(a[1], b[1]) - max(a[0], b[0])

    def test_the_main_agent_keeps_working_and_collects_later(self):
        for main in ("codex", "claude"):
            with self.subTest(main):
                self.state(**{main: {"handoffs": [side(LOOK), {"pause": .2}, ALL]}, "agy": {"text": "app.py:3", "delay": 1}})
                w = self.launch("codex", "claude", "agy")
                before = len(self.answers())
                self.send("설정 구조 정리해줘", provider=main)
                self.wait(lambda: w.chat.helpers)
                line = next(iter(w.chat.helpers.values()))
                self.wait(line.isVisible)
                self.assertIn("Antigravity", line.who.text())
                self.idle()
                started, collected = self.answers()[before:]
                self.assertIn("working now", started["report"])
                self.assertNotIn("app.py:3", started["report"])
                self.assertIn("app.py:3", collected["report"])
                self.assertGreater(collected["at"] - started["at"], .5)
                self.assertFalse(w.chat.helpers or w.activity.open)
                self.assertEqual(len([t for t in self.turns(main)]), 1)  # nothing left to deliver
                w.close()

    def test_lookups_overlap_up_to_the_service_limit(self):
        calls = [side(LOOK, task=f"Question {n}") for n in range(3)]
        self.state(codex={"handoffs": [*calls, ALL]}, agy={"delay": 1.2})
        self.launch("codex", "agy")
        self.send("세 가지를 찾아줘")
        self.idle()
        self.assertIn("Antigravity is busy", self.answers()[2]["report"])
        spans = sorted(self.spans("agy").values())
        self.assertEqual(len(spans), 3)
        self.assertGreater(self.overlap(*spans[:2]), .3)
        self.assertGreaterEqual(spans[2][0], min(s[1] for s in spans[:2]))

    def test_calls_sent_together_run_together(self):
        self.state(claude={"handoffs": [{"together": [LOOK, {**LOOK, "task": "Other"}]}]}, agy={"delay": 1.2})
        w = self.launch("claude", "agy")
        w.session.access.select("auto", w.session.cwd)
        self.send("둘 다 해줘", provider="claude")
        self.idle()
        self.assertEqual([a["handoff"] for a in self.answers()], [True, True])
        self.assertGreater(self.overlap(*self.spans("agy").values()), .3)

    def test_one_call_runs_independent_parts_and_costs_one_step(self):
        self.state(codex={"handoffs": [{"parts": [LOOK, {**LOOK, "task": "Other"}, CODE]}]},
                   agy={"text": "settings.py:3", "delay": 1.2}, claude={"text": "parser added", "delay": 1.2})
        self.launch("codex", "claude", "agy")
        self.send("구현하고 찾아줘")
        self.idle()
        answer, = self.answers()
        self.assertEqual((answer["report"].count("settings.py:3"), answer["report"].count("parser added")), (2, 1))
        self.assertEqual(len(self.turns("codex")), 1)
        spans = [*self.spans("agy").values(), *self.spans("claude").values()]
        self.assertGreater(min(s[1] for s in spans) - max(s[0] for s in spans), .2)

    def test_the_same_files_are_changed_in_turn_and_a_review_waits(self):
        ConfigStore(self.config).update(lambda d: team.set_helper(d, "review", provider="agy"))
        self.state(codex={"handoffs": [side(CODE), side(DOCS, files=["guide.md", "app.py"]), side(REVIEW), side(LOOK), ALL]},
                   claude={"delay": 1}, agy={"delay": .6})
        self.launch("codex", "claude", "agy")
        self.send("구현하고 문서도 정리해줘")
        self.idle()
        reports = [a["report"] for a in self.answers()]
        self.assertIn("works on the same files", reports[1])
        self.assertIn("still being changed", reports[2])
        self.assertIn("working now", reports[3])
        code = next(iter(self.spans("claude").values()))
        rest = self.spans("agy")
        find = lambda call: next(span for prompt, span in rest.items() if call["task"] in prompt)  # noqa: E731
        self.assertGreaterEqual(find(DOCS)[0], code[1])
        self.assertGreaterEqual(find(REVIEW)[0], code[1])
        self.assertLess(find(LOOK)[0], code[1])

    def test_helpers_change_different_files_together(self):
        self.state(codex={"handoffs": [side(CODE), side(DOCS), ALL]}, claude={"delay": 1.2}, agy={"delay": 1.2})
        self.launch("codex", "claude", "agy")
        self.send("구현하고 문서도 정리해줘")
        self.idle()
        self.assertIn("working now", self.answers()[1]["report"])
        code, docs = (next(iter(self.spans(name).values())) for name in ("claude", "agy"))
        self.assertLess(docs[0], code[1])

    def test_an_automatic_review_avoids_the_writer_also_after_reopening(self):
        self.state(codex={"handoffs": [CODE]})
        w = self.launch("codex", "claude", "agy")
        self.send("구현해줘")
        self.idle()
        mine = {name for who, name in w.session.written if who == "claude"}
        self.assertTrue(mine)
        sid = w.active_id
        w.close()
        self.state(codex={"handoffs": [{**REVIEW, "files": sorted(mine), "service": "claude"}]})
        w = self.launch("codex", "claude", "agy")
        w.session.open_saved(sid)
        self.assertEqual({name for who, name in w.session.written if who == "claude"}, mine)
        self.assertEqual(w.session.last_request, "구현해줘")
        crew = Crew(w.session.workdir, w.session.journal, None, None, None, main="codex", written=w.session.written)
        self.assertEqual(crew.authors(sorted(mine)), {"claude": len(mine)})
        w.session.reset()
        self.assertFalse(w.session.written)

    def test_a_review_in_the_same_call_goes_to_someone_else(self):
        self.state(codex={"handoffs": [{"parts": [{**REVIEW, "service": "claude"}, CODE]}]})
        w = self.launch("codex", "claude", "agy")
        self.send("구현하고 검토해줘")
        self.idle()
        self.assertEqual([len([t for t in self.turns(n) if REVIEW["task"] in t["prompt"]]) for n in ("claude", "agy")], [0, 1])
        self.assertIn(CODE["task"], self.turns("claude")[0]["prompt"])
        first, second = w.thread_view.findChildren(HelperWork)
        self.assertTrue(first.using.text() and second.using.text())

    def test_an_uncollected_report_is_delivered_before_the_turn_ends(self):
        self.state(codex={"handoffs": [side(LOOK)]}, agy={"text": "app.py:3", "delay": .8})
        w = self.launch("codex", "agy")
        self.send("설정 구조 정리해줘")
        self.idle()
        first, second = self.turns("codex")
        self.assertEqual(first["sid"], second["sid"])
        self.assertIn("app.py:3", second["prompt"])
        self.assertNotIn("설정 구조 정리해줘", second["prompt"])
        self.assertEqual(w.session.journal.state, "done")
        self.assertIsNone(w.session.crew)

    def test_a_new_message_ends_the_wait_but_not_the_helper(self):
        for main in ("codex", "claude"):
            with self.subTest(main):
                self.state(**{main: {"handoffs": [LOOK, ALL]}, "agy": {"text": "app.py:3", "delay": 2.5}})
                w = self.launch("codex", "claude", "agy")
                before, turns = len(self.answers()), len(self.turns("agy"))
                self.send("설정 구조 정리해줘", provider=main)
                self.wait(lambda: len(self.turns("agy")) > turns)
                self.send("표로 정리해줘")
                self.idle()
                early, late = self.answers()[before:]
                self.assertIn("sent a new message", early["report"])
                self.assertNotIn("app.py:3", early["report"])
                self.assertIn("app.py:3", late["report"])
                self.assertTrue([c for c in self.calls(main) if "표로" in str(c.get("addition"))])
                self.assertEqual(len(self.turns("agy")), turns + 1)
                w.close()

    def test_stop_reaches_every_helper(self):
        self.state(codex={"handoffs": [side(CODE), side(LOOK), side(LOOK, task="Other"), side(DOCS), ALL]},
                   claude={"mode": "await_interrupt"}, agy={"delay": 40})
        w = self.launch("codex", "claude", "agy")
        self.send("전부 해줘")
        self.wait(lambda: len(self.turns("agy")) == 2 and self.turns("claude") and len(w.chat.helpers) == 4)
        begun = time.monotonic()
        w.stop()
        self.idle()
        self.assertLess(time.monotonic() - begun, 10)
        self.assertFalse(w.session.pending or w.chat.helpers or w.activity.open)
        self.assertIsNone(w.session.crew)
        self.assertEqual(len(self.turns("agy")), 2)  # the queued one never started
        self.assertFalse([t for t in threading.enumerate() if t.name.startswith(("code-", "research-", "docs-"))])

    def test_a_failed_main_turn_stops_its_helpers(self):
        self.state(codex={"mode": "quota", "handoffs": [side(LOOK)]}, agy={"delay": 40})
        w = self.launch("codex", "agy")
        self.send("설정 구조 정리해줘")
        self.idle()
        self.assertTrue(w.session.pending)
        self.assertIsNone(w.session.crew)
        self.assertFalse(w.chat.helpers or w.activity.open)

    def test_claude_cannot_edit_a_file_a_helper_is_changing(self):
        ConfigStore(self.config).update(lambda d: team.set_helper(d, "code", provider="codex"))
        self.state(claude={"handoffs": [side(CODE), {"edit": "app.py"}, {"edit": "other.py"}, ALL, {"edit": "app.py"}]},
                   codex={"delay": 1})
        w = self.launch("codex", "claude")
        w.session.access.select("auto", w.session.cwd)
        self.send("구현해줘", provider="claude")
        self.idle()
        edits = [c for c in self.calls("claude") if "edit" in c]
        self.assertEqual([bool(e["answer"]) for e in edits], [True, False, False])
        out = edits[0]["answer"]["hookSpecificOutput"]
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertIn("Codex", out["permissionDecisionReason"])

    def test_edits_to_the_same_file_are_reported(self):
        self.state(codex={"handoffs": [side(CODE), {"edit": "app.py"}, {"edit": "other.py"}, ALL]}, claude={"delay": .6})
        self.launch("codex", "claude")
        self.send("구현해줘")
        self.idle()
        report = self.answers()[-1]["report"]
        self.assertIn("at the same time: app.py.", report)
        self.assertNotIn("other.py", report)

    def test_every_ai_keeps_its_own_subagents(self):
        w = self.launch("codex", "claude")
        w.save(lambda d: team.set_helper(d, "docs", provider="codex"))
        self.state(claude={"handoffs": [DOCS]})
        self.send("해줘", provider="claude")
        self.idle()
        self.state(codex={"handoffs": [CODE]})
        self.send("해줘", provider="codex")
        self.idle()
        self.assertEqual([c["own_helpers"] for c in self.connections()], [[None, None]] * 2)
        helper = next(c for c in self.calls("claude") if "acceptEdits" in c["args"] or "auto" in c["args"] and "--tools" in c["args"])
        self.assertIn("Agent", helper["args"][helper["args"].index("--tools") + 1].split(","))
        self.assertIn("your own subagents", self.turns("codex")[0]["prompt"])
        # What fits a role goes to the service set for it.
        self.assertRegex(self.connections()[-1]["rules"], r"services the user set there.*\(code, docs, research, review\).*not to a subagent")

    def test_the_work_of_a_codex_subagent_belongs_to_the_turn(self):
        w = self.launch("codex", "claude")
        self.state(codex={"subagents": True, "text": "끝"})
        w.session.access.select("manual", w.session.cwd)
        w.refresh_access()
        for turn in (1, 2):
            self.send("나눠서 해줘", provider="codex")
            self.wait(lambda: w.prompt is not None)
            w.prompt.yes.click()
            self.idle()
            answer = w.session.capture[-1]
            self.assertEqual((answer["text"], answer["files"]), ("끝", ["child.py"]))
            # Its own part arrives after the main answer. Later turns count only what is new.
            self.assertEqual(answer["usage"], {"input": 1120, "cached": 890, "output": 59, "own": 1050})
        self.assertEqual([c["child_permission"] for c in self.calls("codex") if "child_permission" in c], ["accept"] * 2)
        self.assertEqual([c["child_handoff"] for c in self.calls("codex") if "child_handoff" in c], [False] * 2)
        self.assertNotIn("only for the main agent", str(w.session.chat_events) + str(w.session.capture))

    def test_claude_answers_after_its_background_subagents(self):
        self.state(claude={"background": 2})
        w = self.launch("claude")
        self.send("둘로 나눠서 해", provider="claude")
        self.idle()
        self.assertEqual(w.session.capture[-1]["text"], "task-1 완료")
        self.assertEqual(w.session.capture[-1]["usage"], {"input": 12, "write": 20, "cached": 90, "output": 11, "unmeasured": 1})

    def test_a_background_server_or_a_silent_subagent_does_not_hold_the_answer(self):
        for state in ({"server": True}, {"background": 1, "silent": True}):
            with self.subTest(state=state):
                self.state(claude=state | {"text": "끝"})
                w = self.launch("claude")
                start = time.monotonic()
                self.send("해줘", provider="claude")
                self.idle()
                self.assertEqual(w.session.capture[-1]["text"], "끝")
                self.assertEqual(bool(w.session.capture[-1]["usage"].get("unmeasured")), "background" in state)
                self.assertLess(time.monotonic() - start, 12)
                w.close()

    def test_a_background_subagent_can_be_stopped(self):
        self.state(claude={"background": 1, "endless": True})
        w = self.launch("claude")
        self.send("해줘", provider="claude")
        self.wait(lambda: w.state == "running" and self.turns("claude"))
        until = time.monotonic() + 1.5
        self.wait(lambda: time.monotonic() > until)
        self.assertEqual(w.state, "running")
        w.stop()
        self.idle()
        self.assertIn("응답 중지됨", w.activity.phase.text())
        self.assertEqual(w.session.capture, [])

    def test_claude_subagents_count_once(self):
        w = self.launch("claude")
        whole = {"input": 15, "write": 20, "cached": 290, "output": 16, "own": 212}
        self.state(claude={"subagents": True})
        for _ in range(2):
            self.send("해줘", provider="claude")
            self.idle()
            self.assertEqual(w.session.capture[-1]["usage"], whole)
            self.assertIn("child.py", w.session.capture[-1]["files"])
        # Another process continues the conversation, and the client goes on counting.
        w.session.pool.close()
        self.state(claude={"subagents": True, "told": 2})
        self.send("더", provider="claude")
        self.idle()
        self.assertEqual(w.session.capture[-1]["usage"], whole)
        # A conversation from an earlier version has no total yet, so its first turn must not count everything again.
        w.session.pool.close()
        next(iter(w.session.journal.links.values()))["total"] = {}
        self.state(claude={"subagents": True, "told": 3})
        self.send("더", provider="claude")
        self.idle()
        self.assertEqual(w.session.capture[-1]["usage"], {"input": 10, "write": 20, "cached": 90, "output": 9, "unmeasured": 1})

    def test_antigravity_hands_work_over_and_goes_on_waiting(self):
        w = self.launch("codex", "claude", "agy")
        w.save(lambda d: team.set_helper(d, "docs", provider="codex", policy="always"))
        self.state(agy={"handoffs": [CODE], "text": "끝"}, claude={"delay": 2.5, "text": "코드 완료"})
        with mock.patch("nexus_terminal.bridge.PATIENCE", 1):
            self.send("만들어줘", provider="agy")
            self.idle()
        seen = self.connections("agy")[-1]
        self.assertEqual((seen["servers"], seen["tools"]), (["nexus"], ["delegate", "collect", "recall"]))
        self.assertIn("helper: docs", seen["rules"])
        reports = [c["report"] for c in self.answers()]
        self.assertGreaterEqual(len(reports), 2)
        self.assertIn("Still working: code-", reports[0])
        self.assertIn("코드 완료", reports[-1])
        self.assertEqual(len(self.turns("claude")), 1)  # never sent twice
        rules = self.turns("agy")[-1]["rules"]
        self.assertEqual([r for r in rules["allow"] if r.startswith("mcp")], ["mcp(nexus/delegate)", "mcp(nexus/collect)", "mcp(nexus/recall)"])
        self.assertTrue(w.session.capture[-1]["ok"])
        self.assertIsNotNone(w.session.pool.hot["agy"].bridge)
        bridge = w.session.pool.hot["agy"].bridge
        w.session.pool.close()
        self.assertTrue(bridge.closed)

    def test_stopping_antigravity_stops_its_helpers(self):
        w = self.launch("claude", "agy")
        self.state(agy={"handoffs": [CODE]}, claude={"delay": 30})
        self.send("만들어줘", provider="agy")
        self.wait(lambda: self.turns("claude"))
        started = time.monotonic()
        w.stop()
        self.idle()
        self.assertLess(time.monotonic() - started, 15)
        self.assertFalse(w.session.pool.hot)
        self.assertFalse(any("finished" in c for c in self.calls("claude")))
        # It was asked for a title and had not written its first message yet, so that comes now.
        self.state(agy={"text": "<title>이름</title>\n멈췄습니다."})
        self.send("무슨 일을 하고 있었어?", provider="agy")
        self.idle()
        self.assertEqual(w.activity.answers[-1]["text"], "멈췄습니다.")

    def test_a_declined_antigravity_helper_did_not_succeed(self):
        w = self.launch("codex", "agy")
        w.save(lambda d: team.set_helper(d, "docs", provider="agy"))
        w.session.access.select("manual", w.session.cwd)
        w.refresh_access()
        self.state(codex={"handoffs": [DOCS]}, agy={"mode": "ask"})
        self.send("해줘", provider="codex")
        self.wait(lambda: w.prompt is not None)
        w.prompt.no.click()
        self.idle()
        self.assertEqual([e[2]["ok"] for e in w.session.chat_events if e[1] == "helper"], [False])
        self.assertFalse(self.answers()[-1]["handoff"])

    def test_turned_off_every_part_is_waited_for_until_it_is_turned_on_again(self):
        def ask(main, name):
            self.state(**{main: {"handoffs": [{"together": [side(LOOK, task=f"part-{name}-{n}") for n in "ab"]}, ALL]}, "agy": {"delay": .6}})
            before = len(self.answers())
            self.send("찾아줘", provider=main)
            self.idle()
            spans = [span for prompt, span in self.spans("agy").items() if f"part-{name}-" in prompt]
            self.assertEqual(len(spans), 2)
            return self.overlap(*spans) > 0, any("working now" in a["report"] for a in self.answers()[before:])

        ConfigStore(self.config).update(lambda d: d.update(parallel=False))
        w = self.launch("codex", "claude", "agy")
        for main in ("claude", "codex"):
            self.assertEqual(ask(main, f"off-{main}"), (False, False), main)
        # Codex keeps the tools a conversation starts with, so its rules say what has no effect now.
        tools = [self.connections(main)[-1]["tools"] for main in ("claude", "codex")]
        self.assertEqual([[t["name"] for t in known] for known in tools], [["delegate", "recall"], ["delegate", "collect", "recall"]])
        self.assertEqual(["background" in json.dumps(known) for known in tools], [False, True])
        self.assertIn(team.ONE_BY_ONE, self.connections("codex")[-1]["rules"])
        w.save(lambda d: d.update(parallel=True))
        self.assertEqual(ask("codex", "on"), (True, True))
        first, second = self.turns("codex")
        self.assertEqual((second["sid"], second["prompt"]), (first["sid"], "찾아줘"))
        (_, told), = [row for call in self.calls("codex") for row in call.get("injected", ())]
        self.assertNotIn(team.ONE_BY_ONE, told)

    def test_antigravity_helpers_resume_with_new_secret_paths(self):
        for part, name in ((LOOK, ".env.local"), (DOCS, "new.pem")):
            with self.subTest(role=part["role"]):
                self.state(codex={"handoffs": [part, {**part, "task": "Check the new settings."},
                                                {**part, "task": "Check again."}]})
                w = self.launch("codex", "agy")
                w.session.access.select("full", w.session.cwd, confirmed=True)
                w.refresh_access()
                before, run = len(self.turns("agy")), w.session.run_helper
                path = self.project / name

                def work(job):
                    run(job)
                    if job.call["task"] == part["task"]:
                        path.touch()  # another change between two assignments in the same turn

                with mock.patch.object(w.session, "run_helper", work):
                    self.send("Check the settings.", provider="codex")
                    self.idle()
                first, changed, again = self.turns("agy")[before:]
                self.assertEqual({t["sid"] for t in (first, changed, again)}, {first["sid"]})
                self.assertNotEqual(first["pid"], changed["pid"])
                self.assertEqual(changed["pid"], again["pid"])
                args = changed["args"]
                rules = json.loads(args[args.index("--settings") + 1])["permissions"]
                self.assertIn(f"read_file({path.as_posix()})", rules["deny"])
                self.assertEqual("write_file(*)" in rules["deny"], part == LOOK)
                self.assertEqual("--dangerously-skip-permissions" in args, part == DOCS)
                w.close()

    def test_research_is_read_only_with_web_access_everywhere(self):
        for who in ("agy", "claude", "codex"):
            with self.subTest(who):
                ConfigStore(self.config).update(lambda d, p=who: team.set_helper(d, "research", provider=p))
                main = "claude" if who == "codex" else "codex"
                self.state(**{main: {"handoffs": [LOOK]}})
                w = self.launch("codex", "claude", "agy")
                w.session.access.select("full", w.session.cwd, confirmed=True)
                w.refresh_access()
                (self.project / "목록 확인.txt").write_text("x", encoding="utf-8")
                (self.project / ".env").write_text("A=1", encoding="utf-8")
                before = len(self.turns(who))
                self.send("찾아줘", provider=main)
                self.idle()
                turn = self.turns(who)[before]
                args = turn["args"]
                if who == "agy":
                    rules = json.loads(args[args.index("--settings") + 1])["permissions"]
                    self.assertNotIn("acp", args)
                    self.assertNotIn("--dangerously-skip-permissions", args)
                    self.assertTrue({"command(*)", "write_file(*)", "mcp(*)", "execute_url(*)"} <= set(rules["deny"]))
                    self.assertIn("read_url(*)", rules["allow"])
                    self.assertIn("subagents", turn["prompt"])
                    self.assertIn("\n목록 확인.txt\n", turn["prompt"])  # it cannot list a folder by itself
                    self.assertNotIn(".env", turn["prompt"])
                elif who == "claude":
                    self.assertNotIn("목록 확인.txt", turn["prompt"])
                    tools = args[args.index("--tools") + 1].split(",")
                    self.assertFalse({"Write", "Edit", "Bash", "PowerShell"} & set(tools))
                    self.assertIn("WebSearch", tools)
                else:
                    self.assertEqual(self.connections("codex")[-1]["scope"], "read-only")
                    self.assertIn('web_search="live"', args)
                w.close()

    def test_two_questions_for_the_user_come_one_after_the_other(self):
        ConfigStore(self.config).update(lambda d: team.set_helper(d, "review", provider="codex"))
        self.state(codex={"handoffs": [side(CODE), {"together": [ALL]}], "mode": "elicit", "fields": {}},
                   claude={"claude_tool": "PowerShell", "input": {"command": "Get-Date"}, "delay": .5})
        w = self.launch("codex", "claude")
        self.send("구현해줘")
        for _ in range(2):
            card = self.inline(ToolPrompt)
            card.accept()
            self.wait(lambda c=card: w.prompt is not c)
        self.idle()
        self.assertEqual(sorted(c["permission"] for c in self.calls() if "permission" in c), ["accept", "allow"])

    def test_the_main_agent_hears_that_a_helper_waits_for_the_user(self):
        self.state(codex={"handoffs": [CODE, ALL]}, claude={"claude_tool": "PowerShell", "input": {"command": "Get-Date"}})
        w = self.launch("codex", "claude")
        with mock.patch.object(crew, "ANSWERING", .3):
            self.send("구현해줘")
            card = self.inline(ToolPrompt)
            line = next(iter(w.chat.helpers.values()))
            self.wait(lambda: "승인 대기 중" in line.head.verb.text())
            self.wait(lambda: self.answers())
            early = self.answers()[0]
            self.assertTrue(early["handoff"])
            self.assertIn("waiting until the user answers", early["report"])
            self.assertIn("Do not stop it", early["report"])
            card.accept()
            self.idle()
        self.assertEqual(len(self.answers()), 2)  # told once, then the report
        self.assertIn("[Claude", self.answers()[1]["report"])
        self.assertEqual(len(self.turns("claude")), 1)

    def test_a_stopped_helper_leaves_its_reason_in_the_conversation(self):
        for state, reason in (({"mode": "noend"}, "공식 CLI 프로그램이 종료됐습니다"),
                              ({"mode": "quota"}, "사용 한도에 도달했습니다"),
                              ({"mode": "quota_notice"}, "사용 한도에 도달했습니다"),
                              ({"mode": "quota_late", "update": "Working"}, "사용 한도에 도달했습니다"),
                              ({"mode": "quota_notice", "notice": "agent executor error: Bad Gateway"}, "공식 CLI가 오류를 보고했습니다"),
                              ({"mode": "quota_late", "notice": "agent executor error: Bad Gateway"}, "공식 CLI가 오류를 보고했습니다")):
            with self.subTest(reason):
                self.state(codex={"handoffs": [DOCS]}, agy=state)
                w = self.launch("codex", "agy")
                self.send("문서 정리해줘")
                self.idle()
                block, = w.thread_view.findChildren(HelperWork)
                self.assertTrue(block.head.verb.text().startswith("끝내지 못함"))
                self.assertIn(reason, block.head.title.full)
                kept, = (e[2] for e in Archive.read(w.session)[0][-1]["events"] if e[1] == "helper")
                self.assertIn(reason, kept["reason"])
                w.close()

    def test_a_helper_says_who_ended_it(self):
        """The main AI ran into its limit or crashed, and the card of its helper said that the user had canceled it."""
        ended, canceled = "메인 AI의 작업이 끝나 중단했습니다", "사용자가 취소했습니다"
        for main in ("codex", "claude"):
            for mode, reason in (("quota", ended), ("noend", ended), (None, canceled)):
                with self.subTest(main, mode=mode):
                    self.state(**{main: {"mode": mode, "handoffs": [side(LOOK), {"pause": 1.5}], "delay": 0 if mode else 30}},
                               agy={"delay": 40})
                    w, before = self.launch(main, "agy"), len(self.turns("agy"))
                    self.send("Go", provider=main)
                    if not mode:
                        self.wait(lambda: w.accept and len(self.turns("agy")) > before)
                        w.stop()
                    self.idle()
                    block, = w.thread_view.findChildren(HelperWork)
                    self.assertIn(reason, block.head.title.full)
                    kept = [e[2] for e in w.session.chat_events if e[1] == "helper"][-1]
                    self.assertEqual((kept["state"], kept["reason"]), ("stopped", reason))
                    w.close()
                    self.wait(lambda: w.bus.closed)

    def test_a_question_disappears_with_the_helper_that_asked(self):
        self.state(codex={"handoffs": [side(CODE)], "mode": "quota"},
                   claude={"claude_tool": "PowerShell", "input": {"command": "Get-Date"}})
        w = self.launch("codex", "claude")
        self.send("구현해줘")
        self.idle()
        self.assertIsNone(w.prompt)
        self.assertIsNone(w.session.crew)

    def test_the_switch_is_saved(self):
        w = self.launch("codex")
        pane = Settings(w, AGENTS)
        self.assertTrue(pane.side.isChecked())
        pane.side.click()
        self.assertFalse(team.parallel(w.store.load()))
        pane.close()


class CodexSubagents(unittest.TestCase):
    """However a subagent ends, the turn must not go on waiting for it."""
    def test_every_way_to_end_counts(self):
        def item(**fields):
            return {"method": "item/completed", "params": {"threadId": "main", "item": fields}}

        for end in (item(type="subAgentActivity", kind="completed", agentThreadId="sub"),
                    item(type="subAgentActivity", kind="interrupted", agentThreadId="sub"),
                    item(type="collabAgentToolCall", tool="wait", agentsStates={"sub": {"status": "errored"}, "other": {"status": "running"}}),
                    {"method": "turn/completed", "params": {"threadId": "sub", "turn": {"id": "t"}}},
                    {"method": "thread/closed", "params": {"threadId": "sub"}},
                    {"method": "thread/status/changed", "params": {"threadId": "sub", "status": {"type": "systemError"}}}):
            with self.subTest(end=end):
                rpc, col = codex_rpc.Codex(SimpleNamespace(remote="main")), providers.Collector("codex")
                for event in (item(type="subAgentActivity", kind="started", agentThreadId="sub"),
                              {"method": "turn/started", "params": {"threadId": "sub", "turn": {"id": "t"}}},
                              item(type="collabAgentToolCall", tool="wait", agentsStates={"sub": {"status": "running"}}),
                              {"method": "thread/status/changed", "params": {"threadId": "sub", "status": {"type": "active"}}}, end):
                    self.assertTrue(event is not end or rpc.children["sub"].busy)
                    rpc.adopt(event)
                    if event["params"]["threadId"] in rpc.children:
                        rpc.child_event(event, col)
                self.assertEqual({k: c.busy for k, c in rpc.children.items()}, {"sub": False})

    def test_a_strangers_thread_is_not_adopted(self):
        rpc = codex_rpc.Codex(SimpleNamespace(remote="main"))
        rpc.adopt({"method": "item/completed", "params": {"threadId": "foreign", "item": {
            "type": "subAgentActivity", "kind": "started", "agentThreadId": "sub"}}})
        self.assertEqual(rpc.children, {})


class Connection(unittest.TestCase):
    """The tool server for Antigravity answers its own client only."""
    def setUp(self):
        self.bridge = Bridge(({"name": "delegate"}, {"name": "collect"}))
        self.addCleanup(self.bridge.close)

    def post(self, body, path="/mcp", **headers):
        http = HTTPConnection(self.bridge.address, timeout=10)
        self.addCleanup(http.close)
        http.request("POST", path, None if body is None else json.dumps(body), {"Authorization": f"Bearer {self.bridge.secret}", **headers})
        answer = http.getresponse()
        return answer.status, json.loads(answer.read() or b"null")

    def call(self, name="delegate", ident=1):
        return self.post({"jsonrpc": "2.0", "id": ident, "method": "tools/call", "params": {"name": name, "arguments": {}}})

    def test_strangers_are_refused(self):
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        self.assertEqual([t["name"] for t in self.post(body)[1]["result"]["tools"]], ["delegate", "collect"])
        # The bridge rejects headers before reading a body. Sending a second packet after
        # the rejection can reset the connection on Windows before the client reads the 403.
        self.assertEqual(self.post(None)[0], 413)
        for bad in ({"Authorization": "Bearer wrong"}, {"Authorization": ""}, {"Origin": "https://example.com"}, {"Host": "example.com"}):
            self.assertEqual(self.post(None, **bad)[0], 403)
        self.assertEqual(self.post(None, path="/")[0], 403)
        self.assertEqual(self.post([1])[0], 400)
        other = Bridge(())
        self.addCleanup(other.close)
        self.assertEqual(self.post(None, Authorization=f"Bearer {other.secret}")[0], 403)
        self.assertIn("error", self.call("shell")[1])

    def test_a_call_nobody_took_was_not_started(self):
        with mock.patch("nexus_terminal.bridge.LIMIT", .2):
            result = self.call()[1]["result"]
        self.assertTrue(result["isError"])
        self.assertIn("Nothing was started", result["content"][0]["text"])
        served = []
        self.bridge.pump(served.append, served.append)
        self.assertEqual(served, [])

    def test_a_call_that_waits_too_long_is_given_back(self):
        dropped, served = [], []
        with mock.patch("nexus_terminal.bridge.LIMIT", .6):
            thread = threading.Thread(target=lambda: served.append(self.call()[1]["result"]))
            thread.start()
            until = time.monotonic() + 5
            while not dropped and time.monotonic() < until:
                self.bridge.pump(lambda call: None, dropped.append)
                time.sleep(.02)
            thread.join(5)
        self.assertEqual(len(dropped), 1)
        self.assertFalse(served[0]["isError"])
        self.assertIn("Call collect", served[0]["content"][0]["text"])

    def test_closing_answers_open_calls(self):
        served = []
        thread = threading.Thread(target=lambda: served.append(self.call()[1]["result"]))
        thread.start()
        until = time.monotonic() + 5
        while not self.bridge.open and time.monotonic() < until:
            time.sleep(.02)
        self.bridge.close()
        thread.join(5)
        self.assertTrue(served[0]["isError"])


class CrewRules(unittest.TestCase):
    """Scheduling without a client process."""
    def setUp(self):
        self.gates, self.log = {}, []
        self.crew = self.new()

    def new(self, **options):
        def begin(raw, clock, worker):
            calls, background = team.arguments(raw)
            who = {"code": "claude", "docs": "agy", "research": "agy", "review": "codex"}
            return [(planner.Stage(c["role"], c["role"], who[c["role"]], None, None, write=c["role"] in ("code", "docs")), c)
                    for c in calls], background

        def work(job):
            if job.call["task"] == "crash":
                raise RuntimeError("boom")
            self.gates.setdefault(job.id, threading.Event()).wait(5)
            job.finish(not job.stop.is_set(), "report of " + job.call["task"], job.call["files"])

        crew = Crew("C:/work", SimpleNamespace(), begin, work, lambda j: self.log.append((j.id, j.state)), **options)
        self.addCleanup(lambda: ([g.set() for g in self.gates.values()], crew.finish()))
        return crew

    def call(self, args, name="delegate"):
        out = []
        self.crew.call(name, args, None, None, lambda ok, text: out.append((ok, text)), object())
        return out

    def release(self, *jobs):
        for job in jobs:
            self.gates.setdefault(job.id, threading.Event()).set()
        end = time.monotonic() + 5
        while any(j.state != "done" for j in jobs) and time.monotonic() < end:
            time.sleep(.01)

    def clock(self, take=lambda close: []):
        clock = Clock(60, lambda text: None, take)
        clock.crew = self.crew
        return clock

    def test_waiting_does_not_use_the_turns_time(self):
        out, clock = self.call(LOOK), self.clock()
        before = clock.deadline
        for _ in range(4):
            time.sleep(.05)
            self.crew.tick(clock)
        self.assertFalse(out)
        self.assertGreater(clock.deadline - before, .15)
        self.release(*self.crew.jobs.values())
        self.crew.tick(clock)
        self.assertEqual(out, [(True, "report of " + LOOK["task"])])

    def test_a_writing_helper_without_named_files_is_waited_for(self):
        self.assertFalse(self.call(side(CODE, files=[])))
        self.assertTrue(self.call(side(LOOK)))

    def test_a_review_of_other_files_does_not_wait(self):
        self.call(side(CODE))
        self.assertIn("working now", self.call(side(REVIEW, files=["docs"]))[0][1])

    def test_one_request_has_a_fixed_budget(self):
        self.assertTrue(self.call(side(REVIEW))[0][0])
        ok, text = self.call({"parts": [LOOK, {**REVIEW, "task": "again"}], "background": True})[0]
        self.assertTrue(ok)
        self.assertIn("already at work", text)
        self.assertEqual([j.stage.kind for j in self.crew.jobs.values()], ["review", "research"])  # one review, and the other part
        for n in range(team.TURN_PARTS - 2):
            self.assertTrue(self.call(side(LOOK, task=f"Question {n}"))[0][0])
        self.assertIn("already used its helpers", self.call(side(LOOK, task="One more"))[0][1])

    def test_the_same_open_work_is_not_started_twice(self):
        self.call(side(LOOK))
        self.call({"parts": [LOOK, LOOK], "background": True})
        self.assertEqual(len(self.crew.jobs), 1)
        self.release(*self.crew.jobs.values())
        self.call(side(LOOK))  # finished work may be asked again after a change
        self.assertEqual(len(self.crew.jobs), 2)

    def test_a_reading_that_became_outdated_is_marked(self):
        self.call({"parts": [CODE, {**LOOK, "task": "read app.py"}, {**LOOK, "task": "read other.py"}], "background": True})
        code, *looks = self.crew.jobs.values()
        self.release(code)
        self.release(*looks)
        text = self.call({}, "collect")[0][1]
        self.assertEqual(text.count("changed while this helper was reading: app.py"), 1)

    def test_a_lost_helper_is_reported_as_failed(self):
        self.call(side(LOOK, task="crash"))
        self.release(*self.crew.jobs.values())
        ok, text = self.call({}, "collect")[0]
        self.assertFalse(ok)
        self.assertIn("RuntimeError", text)

    def test_bad_ids_are_answered_and_reports_come_once(self):
        for bad in ({"ids": "x"}, {"ids": ["code-0000"]}, [1], {"ids": [3]}):
            self.assertFalse(self.call(bad, "collect")[0][0])
        self.call(side(LOOK))
        job, = self.crew.jobs.values()
        self.release(job)
        self.assertIn("report of", self.call({"ids": [job.id]}, "collect")[0][1])
        text = self.call({}, "collect")[0][1]  # nobody knows yet whether it arrived
        self.assertNotIn("every report was delivered", text)
        self.assertIn(job.id, text)
        self.assertIn("report of", self.call({"ids": [job.id]}, "collect")[0][1])
        self.crew.settle(self.clock())
        self.assertEqual([row["state"] for row in self.crew.owed], ["sent"])  # on its way, and not a second time
        self.crew.owed.clear()  # the client went on with it
        self.assertIn("every report was delivered", self.call({}, "collect")[0][1])

    def test_a_withdrawn_call_still_delivers_its_report(self):
        out = []
        self.crew.call("delegate", LOOK, None, None, lambda *a: out.append(a), "call-1")
        self.crew.drop("call-1")
        self.release(*self.crew.jobs.values())
        self.crew.tick(self.clock())
        self.assertFalse(out)
        self.crew.settle(self.clock())
        self.assertEqual([("report of" in row["text"], row["state"]) for row in self.crew.owed], [(True, "waiting")])

    def test_settling_passes_on_a_new_message_first(self):
        self.call(side(LOOK))
        clock = self.clock(lambda close: [outbox.add(clock.owed, outbox.MESSAGE, "more", "m1")])
        self.crew.settle(clock)
        self.assertEqual([row["text"] for row in clock.waiting()], ["more"])
        self.assertEqual(self.crew.active(), list(self.crew.jobs.values()))

    def test_file_claims_cover_folders_patterns_and_brackets(self):
        self.call(side(CODE, files=["src/app", "web/*.css", "pages/[id].tsx"]))
        held = lambda name: self.crew.holder(name) is not None  # noqa: E731
        for name in ("src/app/main.py", "SRC\\app", "C:/work/web/site.css", "pages/[id].tsx"):
            self.assertTrue(held(name), name)
        for name in ("src/apple.py", "pages/index.tsx", "D:/work/src/app"):
            self.assertFalse(held(name), name)

    def test_nothing_starts_after_the_turn_ended(self):
        self.call(side(CODE))
        self.call(side(DOCS))
        for gate in self.crew.jobs.values():
            self.gates.setdefault(gate.id, threading.Event()).set()
        jobs = list(self.crew.jobs.values())
        self.crew.finish()
        self.assertTrue(all(j.state == "done" for j in jobs))
        self.assertFalse(self.call(LOOK)[0][0])

    def test_defaults_and_saved_choice(self):
        cfg = config.defaults()
        for name in config.PROVIDERS:
            cfg["providers"][name]["enabled"] = True
        both = list(config.PROVIDERS)
        self.assertEqual([t["name"] for t in team.tools(cfg, both, "claude")], list(team.TOOLS))
        cfg["parallel"] = False
        self.assertEqual(len(team.tools(cfg, both, "claude")), 1)
        stage = team.helper_stage(cfg, {"role": "research", "model": "small"}, both, lambda p: [], main="codex", write=True)
        self.assertEqual((stage.provider, stage.write, stage.web), ("agy", False, True))

    def test_writers_overlap_only_with_separate_named_files(self):
        self.call(side(CODE))
        self.assertIn("working now", self.call(side(DOCS))[0][1])
        self.assertIn("same files", self.call(side(DOCS, task="Describe the parser.", files=["new.md", "app.py"]))[0][1])
        self.call(side(DOCS, task="Without names.", files=[]))
        self.assertEqual([j.state for j in self.crew.jobs.values()], ["running", "running", "queued", "queued"])

    def test_earlier_work_on_a_file_comes_first_while_it_waits(self):
        self.call(side(CODE))
        self.call(side(CODE, task="Second", files=["web.py"]))  # Claude is busy
        self.assertIn("same files", self.call(side(DOCS, files=["web.py"]))[0][1])

    def test_authors_come_from_finished_open_and_planned_work(self):
        self.crew.main = "codex"
        self.crew.touched("C:/work/main.py")
        self.assertEqual(self.crew.authors(["main.py"]), {"codex": 1})
        self.assertFalse(self.crew.authors(["other.py"]))
        self.call(side(CODE))
        self.assertEqual(self.crew.authors(["app.py"]), {"claude": 1})
        self.release(*self.crew.jobs.values())
        self.assertEqual(self.crew.authors(["app.py"]), {"claude": 1})
        self.assertEqual(self.crew.authors([]), {"codex": 1, "claude": 1})
        plan = [(planner.Stage("docs", "docs", "agy", None, None, write=True), {"files": ["app.py"]})]
        self.assertEqual(self.crew.authors(["app.py"], plan), {"claude": 1, "agy": 1})
