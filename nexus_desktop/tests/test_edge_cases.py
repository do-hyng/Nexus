"""Rare situations around stopping, permissions, helpers and stored chats that once went wrong."""
from __future__ import annotations

from contextlib import closing
import os
import sqlite3
import threading
from types import SimpleNamespace
from unittest import TestCase, mock

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QFrame

from nexus_desktop.engine import Archive, edit_preferences
from nexus_desktop.outputs import Capture, Removal
from nexus_desktop.permission_ui import RetryPrompt, ToolPrompt
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_desktop.writers import Writers
from nexus_terminal import agy_acp, approvals, codex_rpc, inquiries, lead, planner, team, workers
from nexus_terminal.config import ConfigError, file_lock
from nexus_terminal.crew import Crew
from nexus_terminal.sessions import workspace_lock, writing
from nexus_terminal.transport import Clock, Interrupted

CODE = {"role": "code", "task": "Fix it.", "files": ["app.py"]}


class Delivery(DesktopFixture):
    def retry(self):
        w = self.win
        w.chat.retry()
        self.wait(lambda: w.prompt is not None or w.state == "idle")
        if isinstance(w.prompt, RetryPrompt):
            w.prompt.yes.click()
        self.idle()

    def kill(self, name):
        self.win.session.pool.hot[name].pipe.proc.kill()
        self.idle()

    def test_a_request_the_client_never_took_is_sent_again_in_full(self):
        w = self.launch("codex")
        self.send("첫째")
        self.idle()
        with mock.patch.object(codex_rpc.Codex, "turn", side_effect=Interrupted("network", "refused before receipt")):
            self.send("둘째 요청 원문")
            self.idle()
        self.assertTrue(w.session.pending)
        self.retry()
        self.assertEqual([c["prompt"] for c in self.turns("codex")], ["첫째", "둘째 요청 원문"])

    def test_a_received_request_is_continued_instead_of_repeated(self):
        for name in ("codex", "agy"):
            with self.subTest(name):
                # Antigravity has no receipt of its own. Its first sign of work counts as one.
                self.state(**{name: {"mode": "hang", **({"update": "시작합니다."} if name == "agy" else {})}})
                w = self.launch(name)
                self.send("보고서를 메일로 보내", provider=name)
                self.wait(lambda: w.accept and self.turns(name))
                QTest.qWait(250)
                self.kill(name)
                self.state(**{name: {}})
                self.retry()
                first, second = self.turns(name)
                self.assertEqual(first["sid"], second["sid"])
                self.assertNotIn("보고서를 메일로 보내", second["prompt"])
                w.close()

    def test_a_follow_up_without_a_receipt_survives_a_crash(self):
        self.state(codex={"mode": "hang"})
        w = self.launch("codex")
        self.send("첫 요청")
        self.wait(lambda: w.accept and self.turns())
        QTest.qWait(150)
        self.send("꼭 필요한 추가")
        self.wait(lambda: w.received)
        self.kill("codex")
        self.assertEqual([row["text"] for row in w.session.pending[0].stages[0].owed], ["꼭 필요한 추가"])
        self.state(codex={})
        self.retry()
        self.assertIn("꼭 필요한 추가", self.turns()[-1]["prompt"])

    def lose_second_turn(self):
        """The connection ends after the client took the follow-up and worked on it."""
        real, count = agy_acp.Antigravity.turn, []
        def turn(rpc, prompt, clock, col):
            count.append(prompt)
            result = real(rpc, prompt, clock, col)
            if len(count) == 2:
                raise Interrupted("network", "lost")
            return result
        return mock.patch.object(agy_acp.Antigravity, "turn", turn)

    def ask_twice(self):
        self.state(agy={"delay": 1})
        w = self.launch("agy")
        self.send("첫 요청", provider="agy")
        self.wait(lambda: w.accept and self.turns("agy"))
        QTest.qWait(150)
        self.send("추가 원문")
        self.idle()
        return w

    def test_a_follow_up_the_client_took_is_not_sent_twice(self):
        with self.lose_second_turn():
            w = self.ask_twice()
        self.assertEqual(len(self.turns("agy")), 2)
        self.assertEqual(w.session.pending[0].stages[0].owed, [])
        self.state(agy={})
        self.retry()
        self.assertNotIn("추가 원문", self.turns("agy")[-1]["prompt"])

    def test_a_follow_up_survives_the_app_closing_before_it_was_sent(self):
        real, saved = agy_acp.Antigravity.turn, []
        copy = self.project / "journal-copy.db"
        def turn(rpc, prompt, clock, col):
            saved.append(prompt)
            if len(saved) == 2:
                with closing(sqlite3.connect(self.win.session.journal.db)) as source, closing(sqlite3.connect(copy)) as target:
                    source.backup(target)
            return real(rpc, prompt, clock, col)
        with mock.patch.object(agy_acp.Antigravity, "turn", turn):
            w = self.ask_twice()
        sid, db = w.session.journal.sid, w.session.journal.db
        w.close()
        with closing(sqlite3.connect(copy)) as source, closing(sqlite3.connect(db)) as target:
            source.backup(target)
        self.state(agy={})
        w = self.launch()
        w.restore(sid)
        self.idle()
        self.retry()
        self.assertIn("추가 원문", self.turns("agy")[-1]["prompt"])

    def test_what_the_client_took_is_not_sent_again_after_nexus_itself_was_cut_off(self):
        for name in ("codex", "claude"):
            with self.subTest(name):
                self.state(**{name: {"mode": "await_addition"}})
                w = self.launch(name)
                self.send("메일을 보내", provider=name)
                self.wait(lambda: w.accept and self.turns(name))
                copy, db, sid = self.project / f"{name}.db", w.session.journal.db, w.session.journal.sid
                received = Clock.received

                def snapshot(clock, rows):
                    # The in-memory list empties before the receipt is committed. Copy after that save, before the answer.
                    received(clock, rows)
                    if any(row["text"] == "참조도 넣어" for row in rows):
                        with closing(sqlite3.connect(db)) as source, closing(sqlite3.connect(copy)) as target:
                            source.backup(target)

                with mock.patch.object(Clock, "received", snapshot):
                    self.send("참조도 넣어")
                    self.idle()
                self.assertTrue(copy.exists())
                w.close()
                with closing(sqlite3.connect(copy)) as source, closing(sqlite3.connect(db)) as target:
                    source.backup(target)
                self.state(**{name: {}})
                w = self.launch()
                w.restore(sid)
                self.idle()
                self.assertIn("참조도 넣어", w.session.pending[0].request)
                self.retry()
                last = self.turns(name)[-1]
                self.assertNotIn("메일을 보내", last["prompt"])
                self.assertNotIn("참조도 넣어", last["prompt"])
                self.assertEqual(last["sid"], self.turns(name)[0]["sid"])
                w.close()

    def test_a_request_stopped_before_it_left_is_sent_in_full(self):
        self.launch("codex")
        self.send("첫 요청")
        self.idle()
        real = workers.Pool.run
        def run(pool, *args, **kw):
            pool.validate_access = lambda: False
            return real(pool, *args, **kw)
        with mock.patch.object(workers.Pool, "run", run):
            self.send("둘째 원문")
            self.idle()
        self.assertEqual(len(self.turns()), 1)
        self.retry()
        self.assertEqual(self.turns()[-1]["prompt"], "둘째 원문")

    def test_tokens_of_an_unfinished_turn_return_with_the_chat(self):
        self.state(codex={"mode": "quota"})
        w = self.launch("codex")
        self.send("하나")
        self.idle()
        used, sid = w.activity.answers[-1]["usage"], w.session.journal.sid
        self.assertTrue(used)
        w.new()
        self.idle()
        w.restore(sid)
        self.idle()
        self.assertEqual([a["usage"] for a in w.activity.answers], [used])
        self.state(codex={})
        self.retry()
        self.assertEqual([a["usage"] for a in Archive.read(w.session)[0][-1]["helpers"]], [used])

    def test_an_unreadable_hand_off_is_refused_without_ending_the_chat(self):
        self.state(codex={"handoffs": [{"parts": [{"role": ["code"], "task": "x"}]}]})
        w = self.launch("codex", "claude")
        self.send("x", provider="codex")
        self.idle()
        self.assertFalse(w.session.pending)
        for raw in ({"role": "code", "task": "x", "level": ["strong"]}, {"role": {}, "task": "x"}):
            with self.assertRaises(planner.PlanError):
                team.arguments(raw)

    def test_tokens_of_a_stopped_turn_are_counted(self):
        w = self.launch("codex")
        self.send("하나")
        self.idle()
        used = w.activity.answers[-1]["usage"]
        self.assertEqual(next(iter(w.session.journal.links.values()))["total"], used)

    def test_a_codex_chat_without_helpers_gets_them_in_a_new_session(self):
        """Codex only takes tools when a session starts. The chat goes on, and the user hears why once."""
        w = self.launch("codex")
        for text in ("하나", "하나 더"):
            self.send(text)
            self.idle()
        self.assertEqual([[t["name"] for t in c["tools"]] for c in self.connections()], [["recall"]])
        self.assertEqual(self.connections()[0]["rules"], lead.TITLE)
        w.save(lambda d: d["providers"]["claude"].update(enabled=True))
        w.refresh_provider("claude", True)
        self.idle()
        self.state(codex={"handoffs": [CODE]})
        for text, told in (("둘", True), ("셋", False)):
            self.send(text)
            self.idle()
            self.assertEqual("새 Codex 세션에서 이어갑니다" in w.notice_label.text(), told)
        first, again, second, third = self.turns("codex")
        self.assertEqual((first["sid"], second["sid"]), (again["sid"], third["sid"]))
        self.assertNotEqual(first["sid"], second["sid"])
        self.assertTrue("하나 더" in second["prompt"] and second["prompt"].endswith("둘"), second["prompt"])
        self.assertEqual(third["prompt"], "셋")
        self.assertEqual([c["handoff"] for c in self.calls() if "handoff" in c], [True])
        self.assertEqual(len(self.turns("claude")), 1)

    def test_a_codex_chat_uses_a_role_that_is_switched_on_later(self):
        w = self.launch("codex", "claude")
        w.save(lambda d: d.update(parallel=False, helpers={
            r: {"provider": "claude", "policy": "off"} for r in ("docs", "research", "review")}))
        docs = {"role": "docs", "task": "Write it.", "files": ["guide.md"], "background": True}
        self.state(codex={"handoffs": [docs]})
        self.send("하나", provider="codex")
        self.idle()
        self.assertFalse(self.turns("claude"))  # switched off
        w.save(lambda d: (d.update(parallel=True), d["helpers"].update(docs={"provider": "claude", "policy": "auto"})))
        self.state(codex={"handoffs": [docs, {"collect": {}}]})
        self.send("둘")
        self.idle()
        first, second = self.turns("codex")
        self.assertEqual((second["sid"], second["prompt"]), (first["sid"], "둘"))
        refused, accepted = [c for c in self.calls() if "handoff" in c][:2]
        self.assertEqual((refused["handoff"], accepted["handoff"], len(self.turns("claude"))), (False, True, 1))
        self.assertIn("is working now", accepted["report"])
        (_, told), = [row for call in self.calls() for row in call.get("injected", ())]
        self.assertIn("(code, docs)", told)
        self.assertNotIn("새 Codex 세션", w.activity.log + w.notice_label.text())


class Access(DesktopFixture):
    def choose(self, mode):
        w = self.win
        w.session.access.select(mode, w.session.cwd)
        w.refresh_access()

    def test_automatic_approval_is_refused_when_the_user_wants_to_be_asked(self):
        self.state(codex={"reviewer": "auto_review"})
        w = self.launch("codex")
        self.choose("manual")
        self.send("x")
        self.idle()
        self.assertFalse(self.turns())
        self.assertIn("자동 승인으로 시작되어", w.chat.stopped_reason)
        for told, stops in (("auto", True), ("acceptEdits", True), ("bypassPermissions", True), ("manual", False)):
            with self.subTest(told):
                worker = SimpleNamespace(lead=SimpleNamespace(access="manual"))
                if stops:
                    with self.assertRaises(Interrupted):
                        lead.LeadWorker.observed(worker, {"permissionMode": told})
                else:
                    lead.LeadWorker.observed(worker, {"permissionMode": told})

    def test_an_unknown_reviewer_is_refused(self):
        for mode in ("manual", "auto"):
            self.state(codex={"reviewer": "somebody_else"})
            w = self.launch("codex")
            self.choose(mode)
            self.send("x")
            self.idle()
            self.assertFalse(self.turns())
            w.close()

    def test_a_helper_still_asks_when_the_client_reports_another_mode(self):
        for told in ("manual", "dontAsk", "plan"):
            worker = SimpleNamespace(lead=SimpleNamespace(access="manual"), asks_edits=False)
            lead.LeadWorker.observed(worker, {"permissionMode": told})
            self.assertTrue(worker.asks_edits, told)

    def test_an_approval_does_not_pass_to_another_model(self):
        self.state(codex={"mode": "ask"})
        w = self.launch("codex")
        self.choose("manual")
        self.send("x")
        self.inline(ToolPrompt).repeat.click()
        self.idle()
        self.assertEqual(len(w.permission_grants), 1)
        w.save(lambda d: team.set_main(d, provider="codex", model="gpt-top", effort="high"))
        self.assertFalse(w.permission_grants)
        self.send("y")
        self.wait(lambda: w.prompt is not None)
        w.prompt.reject()
        self.idle()

    def test_a_permission_changed_during_preparation_is_the_one_used(self):
        w = self.launch("claude")
        self.choose("read")
        ready, prepared, gate = w.session.prepare, threading.Event(), threading.Event()
        def slow(*args):
            result = ready(*args)
            prepared.set()
            gate.wait(60)
            return result
        with mock.patch.object(w.session, "prepare", slow):
            try:
                self.send("x")
                self.wait(prepared.is_set)
                self.assertEqual(w.state, "planning")
                w.session.access.select("auto", w.session.cwd)
                w.access_changed()
            finally:
                gate.set()
            self.idle()
        args = self.turns("claude")[-1]["args"]
        self.assertEqual(args[args.index("--permission-mode") + 1], "auto")

    def test_an_unreadable_question_is_declined_and_never_answered_for_the_user(self):
        shown = []
        clock = SimpleNamespace(on_input=lambda *a: ["a"], check_cancel=lambda: None, last=0, deadline=0, owed=[], store=lambda: None,
                                ask=lambda r: shown.append(r) or True)
        stage = planner.Stage("대화", "chat", "claude", "m", None, write=True, web=True)
        worker = SimpleNamespace(interactive=True, started=True, remote="s1", stage=stage, open_tools=True, cwd=".", full=False)
        many = [{"question": f"q{i}", "options": [{"label": "a"}, {"label": "b"}]} for i in range(5)]
        event = {"request_id": "r1", "session_id": "s1", "request": {
            "subtype": "can_use_tool", "tool_name": "AskUserQuestion", "tool_use_id": "t1", "input": {"questions": many}}}
        answer = approvals.claude_reply(event, worker, clock)["response"]["response"]
        self.assertEqual(answer["behavior"], "deny")
        self.assertFalse(shown)
        for options in ("abc", 5, None):
            clock.owed.clear()
            self.assertTrue(inquiries.codex_message({"type": "agentMessage", "delivery": "async", "questions": [
                {"title": "q", "options": options}]}, clock))
            self.assertEqual([row["text"] for row in clock.owed], ["Question: q\nThe user answered: a"])


class Files(DesktopFixture):
    def preview(self):
        return Removal(self.config, str(self.project)).preview(self.win.session.journal.sid).files

    def test_a_failed_write_does_not_claim_somebody_elses_file(self):
        self.state(claude={"mode": "desktop-copy", "write_fails": True})
        w = self.launch("claude")
        self.send("만들어")
        self.idle()
        self.assertFalse([f for f in self.preview() if f.enabled and not f.manual])
        self.assertFalse(w.activity.answers[-1]["files"])

    def test_a_file_replaced_during_a_failed_part_is_not_preselected(self):
        self.state(claude={"mode": "desktop-copy"})
        w = self.launch("claude")
        self.send("만들어")
        self.idle()
        name = next(f.name for f in self.preview() if f.enabled and not f.manual)
        path = self.project / name
        for swap in (False, True):
            with w.session.journal.own():
                capture = Capture(w.session.journal, str(self.project))
                if swap:
                    other = path.with_name("other.tmp")
                    other.write_text("somebody else", encoding="utf-8")
                    os.replace(other, path)
                capture.finish({"ok": True, "text": "", "denials": [], "files": [str(path)], "unsure": [str(path)]})
            found = next(f for f in self.preview() if f.name == name)
            self.assertEqual(bool(found.enabled and not found.manual), not swap)

    def test_a_file_replaced_before_the_main_agent_failed_is_not_preselected(self):
        self.state(claude={"mode": "desktop-copy"})
        w = self.launch("claude")
        self.send("만들어")
        self.idle()
        name = next(f.name for f in self.preview() if f.enabled and not f.manual)
        path = self.project / name
        for ok, swap, kept in ((False, False, True), (True, True, True), (False, True, False)):
            with self.subTest(ok=ok, swap=swap), w.session.journal.own():
                capture = Capture(w.session.journal, str(self.project))
                if swap:  # an editor and anybody else replace a file in the same way
                    other = path.with_name("other.tmp")
                    other.write_text(f"new {ok}", encoding="utf-8")
                    os.replace(other, path)
                capture.finish({"ok": ok, "text": "", "denials": [], "files": [str(path)]})
            found = next(f for f in self.preview() if f.name == name)
            self.assertEqual(bool(found.enabled and not found.manual), kept)

    def test_two_windows_never_write_above_and_below_each_other(self):
        above, below, beside = (self.project / n for n in ("a", "a/sub", "b"))
        for folder in (below, beside):
            folder.mkdir(parents=True)
        for first, second in ((above, below), (below, above), (above, above)):
            with writing(first), self.assertRaises(TimeoutError), writing(second, 0):
                self.fail("two writers in the same files")
        with writing(below), writing(beside), writing(above.with_name("c"), 0):
            pass
        with writing(above):  # everything was let go
            pass

    def test_deleting_waits_for_another_window_in_a_folder_below(self):
        self.state(claude={"mode": "desktop-copy"})
        w = self.launch("claude")
        self.send("만들어")
        self.idle()
        sid = w.session.journal.sid
        removal = Removal(self.config, str(self.project))
        leases = removal._leases(["안쪽/a.txt"])
        for folder in (self.project / "안쪽", self.project, self.project.parent):
            self.assertIn(workspace_lock(folder), leases)
        plan = removal.preview(sid)
        name = next(f.name for f in plan.files if f.enabled)
        with file_lock(workspace_lock(self.project.parent), 0), self.assertRaises(ConfigError):
            removal.commit(plan, [name])
        self.assertTrue((self.project / name).exists())

    def test_deleting_waits_for_work_above_and_below(self):
        writers, page, other = Writers(), object(), object()
        inside = self.project / "안쪽"
        inside.mkdir()
        self.assertTrue(writers.claim(page, str(inside)))
        self.assertFalse(writers.claim(other, str(self.project)))
        self.assertFalse(writers.claim(other, str(inside)))

    def test_a_chat_with_copies_from_an_older_version_opens(self):
        w = self.launch("codex")
        self.send("예전 대화")
        self.idle()
        sid = w.session.journal.sid
        turn = Archive.read(w.session)[0][-1]
        turn["copies"] = [["저장해줘", ["a.txt"]]]
        Archive.record(w.session.journal, turn)
        w.new()
        self.idle()
        w.restore(sid)
        self.idle()
        self.assertEqual(w.active_id, sid)

    def test_helper_tokens_return_with_the_chat(self):
        from nexus_desktop.timeline import HelperWork

        self.state(codex={"handoffs": [CODE]})
        w = self.launch("codex", "claude")
        self.send("x", provider="codex")
        self.idle()
        self.assertEqual(len(Archive.read(w.session)[0][-1]["helpers"]), 1)
        sid, total = w.session.journal.sid, w.activity.tokens
        helper = w.thread_view.findChild(HelperWork).tokens.text()
        self.assertIn("↑", helper)
        self.assertIn("↓", helper)
        w.new()
        self.idle()
        self.assertEqual(w.activity.tokens, "")
        w.restore(sid)
        self.idle()
        self.assertEqual(sorted(a["provider"] for a in w.activity.answers), ["claude", "codex"])
        self.assertEqual(w.activity.tokens, total)
        self.assertEqual(w.thread_view.findChild(HelperWork).tokens.text(), helper)


class Handing(TestCase):
    """The order of helpers, without a client."""

    def crew(self, *parts, background=False):
        self.log = []
        self.release = release = threading.Event()
        self.done = done = threading.Event()
        def work(job):
            self.log.append(("start", job.stage.kind))
            release.wait(60)
            self.log.append(("end", job.stage.kind))
            job.finish(True, "r", job.call["files"])
        def changed(job):
            if job.state == "done" and not made.active():
                done.set()
        rows = [(planner.Stage(kind, kind, who, "m", None, write=kind in ("code", "docs")),
                 {"role": kind, "task": kind, "files": files, "level": "normal"}) for kind, who, files in parts]
        made = Crew(".", SimpleNamespace(links={}), lambda raw, clock, main: (rows, background), work, changed)
        self.addCleanup(made.finish)
        self.addCleanup(release.set)
        made.call("delegate", {}, None, None, lambda ok, text: None)
        return made

    def test_a_review_waits_for_the_writer_of_the_same_call(self):
        for order in (("code", "review"), ("review", "code")):
            with self.subTest(order):
                made = self.crew(*((kind, {"code": "claude", "review": "codex"}[kind], ["app.py"]) for kind in order))
                self.assertEqual({j.stage.kind: j.state for j in made.jobs.values()}, {"code": "running", "review": "queued"})
                self.release.set()
                self.assertTrue(self.done.wait(16))
                self.assertEqual(self.log, [("start", "code"), ("end", "code"), ("start", "review"), ("end", "review")])

    def test_a_file_promised_to_a_queued_helper_is_held(self):
        made = self.crew(("code", "claude", ["a.py"]), ("docs", "agy", ["README.md", "a.py"]), background=True)
        self.assertEqual([j.state for j in made.jobs.values()], ["running", "queued"])
        self.assertTrue(made.holder("a.py"))
        self.assertTrue(made.holder("README.md"))
        self.assertFalse(made.holder("other.py"))

    def test_a_writer_without_a_file_list_holds_the_whole_project(self):
        for files in ([""], ["."], ["*"], [".."]):
            with self.subTest(files):
                made = self.crew(("code", "claude", files), background=True)
                self.assertTrue(made.holder("docs/x.md"))
                self.assertFalse(next(iter(made.jobs.values())).background)


class Keys(DesktopFixture):
    def ask(self):
        self.state(codex={"mode": "native_question"})
        w = self.launch("codex")
        self.send("x")
        self.wait(lambda: w.chat.inquiry and w.chat.choices)
        return w

    def test_only_the_question_sends_the_answer_and_stop_stays_stop(self):
        w = self.ask()
        w.composer.editor.setPlainText("Draft")
        self.assertEqual(w.composer.send.property("symbol"), "stop")
        w.chat.choices.rows[1][0].click()
        self.wait(lambda: w.chat.inquiry and w.chat.inquiry.current == 2)
        w.chat.choices.editor.setPlainText("내 답")
        self.assertEqual(w.composer.send.property("symbol"), "stop")
        w.chat.choices.send.click()
        self.idle()
        self.assertEqual(w.composer.editor.toPlainText(), "Draft")
        replies, = [c["input_replies"] for c in self.calls() if "input_replies" in c]
        self.assertEqual(replies["q1"]["answers"], ["내 답"])
        self.assertFalse([c for c in self.calls() if "cancelled" in c])

    def test_the_number_pad_works_like_the_other_keys(self):
        w = self.ask()
        QTest.keyClick(w.chat.choices.target(), Qt.Key.Key_2, Qt.KeyboardModifier.KeypadModifier)
        self.assertEqual(w.chat.choices.index, 1)
        QTest.keyClick(w.chat.choices.target(), Qt.Key.Key_Enter, Qt.KeyboardModifier.KeypadModifier)
        self.wait(lambda: w.chat.inquiry and w.chat.inquiry.current == 2)
        w.stop()
        self.idle()

    def test_enter_runs_a_command_and_the_send_key_reaches_every_chat(self):
        w = self.launch("codex")
        other = w.create_chat(str(self.project))
        w.pages.addWidget(other)
        w.save(lambda d: edit_preferences(d, send_key="ctrl"))
        self.assertEqual((w.composer.editor.key, other.composer.editor.key), ("ctrl", "ctrl"))
        w.composer.editor.setPlainText("/permissions")
        with mock.patch.object(w, "open_permissions") as opened:
            QTest.keyClick(w.composer.editor, Qt.Key.Key_Return)
        opened.assert_called_once()
        w.composer.editor.clear()

    def test_a_result_in_another_folder_gets_a_blue_dot(self):
        self.state(codex={"delay": .6})
        w = self.launch("codex")
        first = w.chat
        self.send("첫 폴더 일")
        self.wait(lambda: w.state == "running" and first.active_id)
        other = self.tmp / "other"
        other.mkdir()
        w.new(folder=str(other))
        self.wait(lambda: w.chat is not first and w.state == "idle" and first.state == "idle")
        QTest.qWait(100)
        row = next(e for e in w.visible_entries() if e["title"] == "첫 폴더 일")
        self.assertTrue(row["unread"])
        self.assertTrue(w.recents.findChildren(QFrame, "unreadDot"))
