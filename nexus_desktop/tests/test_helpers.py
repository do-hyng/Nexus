"""Helpers work beside the main agent. Limits, order, files, delivery and stopping."""
from __future__ import annotations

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
from nexus_terminal import config, crew, planner, team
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

    def test_turning_it_off_leaves_one_waiting_tool(self):
        ConfigStore(self.config).update(lambda d: d.update(parallel=False))
        self.state(codex={"handoffs": [{"together": [side(LOOK), side(LOOK, task="Other")]}]}, agy={"delay": .6})
        self.launch("codex", "agy")
        self.send("찾아줘")
        self.idle()
        tools = self.connections()[0]["tools"]
        self.assertEqual([t["name"] for t in tools], ["delegate"])
        self.assertNotIn("background", json.dumps(tools))
        self.assertTrue(all("working now" not in a["report"] for a in self.answers()))
        self.assertLessEqual(self.overlap(*self.spans("agy").values()), 0)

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
        for state, reason in (({"mode": "noend"}, "공식 CLI 프로그램이 종료됐습니다"), ({"mode": "quota"}, "사용 한도에 도달했습니다")):
            with self.subTest(reason):
                self.state(codex={"handoffs": [DOCS]}, agy=state)
                w = self.launch("codex", "agy")
                self.send("문서 정리해줘")
                self.idle()
                block, = w.thread_view.findChildren(HelperWork)
                self.assertTrue(block.head.verb.text().startswith("중지됨"))
                self.assertIn(reason, block.head.title.full)
                kept, = (e[2] for e in Archive.read(w.session)[0][-1]["events"] if e[1] == "helper")
                self.assertIn(reason, kept["reason"])
                w.close()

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
        self.assertFalse(ok)
        self.assertIn("already had its review", text)
        self.assertEqual(len(self.crew.jobs), 1)  # a refused call starts none of its parts
        for n in range(team.TURN_PARTS - 1):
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
        self.assertIn("every report was delivered", self.call({}, "collect")[0][1])
        self.assertEqual(self.crew.settle(self.clock()), [])

    def test_a_withdrawn_call_still_delivers_its_report(self):
        out = []
        self.crew.call("delegate", LOOK, None, None, lambda *a: out.append(a), "call-1")
        self.crew.drop("call-1")
        self.release(*self.crew.jobs.values())
        self.crew.tick(self.clock())
        self.assertFalse(out)
        self.assertIn("report of", self.crew.settle(self.clock())[0])

    def test_settling_passes_on_a_new_message_first(self):
        self.call(side(LOOK))
        queue = [["more"]]
        self.assertEqual(self.crew.settle(self.clock(lambda close: queue.pop() if queue else [])), ["more"])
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
