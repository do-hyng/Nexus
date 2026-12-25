"""Local permission and copy tests. Never touch the real Desktop, services or play with OS permissions."""

from __future__ import annotations
from dataclasses import replace
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch, MagicMock

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QLabel
from PySide6.QtTest import QTest

from nexus_desktop.tests import test_desktop as td
from nexus_desktop.tests.test_recent import intercept
from nexus_desktop.tests.test_library import seed
from nexus_desktop import exports
from nexus_desktop.engine import Archive, Ticket, preferences, edit_preferences
from nexus_desktop.organize import DeleteDialog
from nexus_desktop.outputs import Capture, Removal, Ineligible, MISSING, MODIFIED
from nexus_desktop.permission_ui import ToolPrompt, ExportPrompt
from nexus_desktop.settings import Settings, FullWarning
from nexus_desktop.widgets import RequestOptions, TextView
from nexus_terminal import planner, approvals
from nexus_terminal.workers import Worker, key_for
from nexus_terminal.config import ConfigError, ConfigStore
from nexus_terminal.sessions import Journal


class Permissions(td.DesktopFixture):
    def setUp(self):
        area = tempfile.TemporaryDirectory(
            prefix=".nexus-permission-test-", dir=Path(__file__).resolve().parents[2]
        )
        self.addCleanup(area.cleanup)
        super().setUp()
        self.isolated = Path(area.name)
        self.project = self.isolated / "내 프로젝트"
        self.project.mkdir()
        self.dest = self.isolated / "임시 바탕화면"
        self.dest.mkdir()
        self.enterContext(patch.object(exports, "places", return_value={"바탕화면": str(self.dest)}))
        self.rm = Removal(self.config, self.project)
        self.scope = self.rm.journal.scope
        self.sample = "자기소개.html"
        self.wanted = self.dest / self.sample

    def change(self, dlg, mode):
        dlg.tool_mode.pick(mode)
        dlg.tool_mode.activated.emit(dlg.tool_mode.currentIndex())
        self.idle()

    def test_full_warning_requires_explicit_approval_local_proof_and_can_be_revoked(self):
        w = self.launch()
        dlg = Settings(w, 7)
        self.assertEqual(exports.mode_for(w), "ask")
        self.assertEqual(w.composer.access.currentData(), "ask")

        def cancel(box):
            self.assertTrue(box.allow.isEnabled())
            self.assertFalse(hasattr(box, "check"))
            box.accept()
            return box.result()

        with intercept(FullWarning, cancel, "settings"):
            self.change(dlg, "full")
        self.assertEqual(exports.mode_for(w), "ask")
        self.assertEqual(dlg.tool_mode.currentData(), "ask")

        def confirm(box):
            self.assertTrue(box.allow.isEnabled())
            QTest.keyClick(box.allow, Qt.Key.Key_Return)
            return box.result()

        with intercept(FullWarning, confirm, "settings"):
            self.change(dlg, "full")
        self.assertEqual(exports.mode_for(w), "full")
        self.assertTrue(w.composer.access.isVisible())
        self.assertIn("전체 허용", w.composer.access.display_text())
        stored = ConfigStore(self.config).load()
        self.assertEqual(exports.access_mode(stored, self.project, self.scope), "full")
        self.assertEqual(exports.access_mode(stored, self.dest, self.scope), "ask")
        self.assertEqual(exports.access_mode(stored, self.project, "another"), "ask")
        stored["desktop"]["workspace_access"][self.scope] = "full"
        self.assertEqual(exports.access_mode(stored, self.project, self.scope), "ask")
        with self.assertRaises(ConfigError):
            exports.set_access(stored, self.project, self.scope, "full")
        self.change(dlg, "ask")
        self.assertEqual(w.composer.access.currentData(), "ask")
        self.assertEqual(exports.mode_for(w), "ask")
        self.assertFalse(self.calls())
        dlg.close()

    def test_read_only_prevents_writing_or_elevating(self):
        w = self.launch("claude")
        dlg = Settings(w, 7)
        self.change(dlg, "read")
        self.assertFalse(dlg.file_mode.isEnabled())
        dlg.close()
        self.send("파일을 만들어줘", "code", difficulty="easy")
        self.idle()
        self.assertFalse(self.turns())
        self.assertIn("읽기 전용", w.notice_label.text())
        self.assertTrue(w.composer.editor.toPlainText())
        self.send("기능 설명", "question")
        self.idle()
        self.assertEqual(len(self.turns()), 1)
        self.assertNotIn("bypassPermissions", self.turns()[0]["args"])

    def handshake(self, name, approve):
        self.state(claude={"mode": "ask"}, codex={"mode": "ask"}, agy={"mode": "ask"})
        w = self.launch(name)
        self.send("모의 코드 작성", "code", difficulty="easy")
        card = self.inline(ToolPrompt)
        self.assertIn("Get-Date", card.details.toPlainText())
        self.assertFalse(card.yes.isDefault())
        self.assertFalse(w.composer.send.isEnabled())
        QTest.keyClick(card.no, Qt.Key.Key_Return)
        self.assertIs(card, w.prompt)
        (card.yes if approve else card.no).click()
        self.idle()
        self.assertIsNone(w.prompt)
        self.assertTrue(w.composer.isVisible())
        self.assertEqual(w.session.journal.state, "done")
        return [r["permission"] for r in self.calls() if "permission" in r]

    def test_claude_allow_once_reaches_stream(self):
        self.assertEqual(self.handshake("claude", True), ["allow"])

    def test_claude_decline_reaches_stream(self):
        self.assertEqual(self.handshake("claude", False), ["deny"])

    def test_codex_allow_once_reaches_server(self):
        self.assertEqual(self.handshake("codex", True), ["accept"])

    def test_codex_decline_reaches_server(self):
        self.assertEqual(self.handshake("codex", False), ["decline"])

    def test_antigravity_allow_once_reaches_acp(self):
        self.assertEqual(self.handshake("agy", True), ["ok"])

    def test_antigravity_decline_reaches_acp(self):
        self.assertEqual(self.handshake("agy", False), ["no"])

    def test_escape_declines_once_and_restores_the_composer(self):
        self.state(claude={"mode": "ask"})
        w = self.launch("claude")
        self.send("모의 코드 작성", "code", difficulty="easy")
        card = self.inline(ToolPrompt)
        QTest.keyClick(card.no, Qt.Key.Key_Escape)
        self.assertIsNone(w.prompt)
        self.assertTrue(w.composer.isVisible())
        card.yes.click()
        self.idle()
        self.assertEqual([r["permission"] for r in self.calls() if "permission" in r], ["deny"])
        self.assertNotIn("Get-Date", w.activity.logs.toPlainText())

    def test_stop_during_a_permission_request_does_not_grant_or_resume(self):
        self.state(codex={"mode": "ask"})
        w = self.launch("codex")
        self.send("모의 코드 작성", "code", difficulty="easy")
        self.inline(ToolPrompt)
        w.composer.stop.click()
        self.idle()
        self.assertIsNone(w.prompt)
        self.assertTrue(w.composer.isVisible())
        self.assertNotIn("accept", [r.get("permission") for r in self.calls()])
        self.assertEqual(len(self.turns()), 1)

    def test_pending_and_late_permission_requests_cannot_replace_the_visible_action(self):
        w = self.launch("codex")
        request = approvals.ToolRequest("codex", "추가 권한", str(self.project),
                                        '{"path":"<b>sample.txt</b>"}', "읽기", ("read",), True)
        current, duplicate, delayed = (Ticket(request) for _ in range(3))
        w.set_state("running")
        try:
            w.request_permission(current)
            card = self.inline(ToolPrompt)
            self.assertEqual(card.yes.text(), "이번 턴 허용")
            self.assertIn(request.detail, card.details.toPlainText())
            w.request_permission(duplicate)
            self.assertTrue(duplicate.event.is_set())
            self.assertFalse(duplicate.approved)
            self.assertIs(w.prompt, card)
            card.no.click()
            self.assertTrue(current.event.is_set())
            self.assertFalse(current.approved)
        finally:
            w.set_state("idle")
        w.request_permission(delayed)
        self.assertTrue(delayed.event.is_set())
        self.assertFalse(delayed.approved)
        self.assertIsNone(w.prompt)

    def test_request_options_handle_workspace_and_copy_without_a_plan_dialog(self):
        self.state(claude={"mode": "desktop-copy"})
        w = self.launch("claude")
        options = RequestOptions(w)
        self.assertNotIn("destination", options.values())
        self.assertNotIn("layout", options.values())
        options.layout_choice.pick("direct")
        options.destination.combo.pick(str(self.dest))
        selected = options.values()
        options.deleteLater()
        self.send("한 페이지로 소개 웹사이트를 만들어줘", "code", difficulty="easy", **selected)
        card = self.inline(ExportPrompt)
        self.assertEqual(Path(w.session.workdir), self.project)
        self.assertEqual(Path(card.prepared.destination), self.dest)
        self.assertNotIn("layout", w.session.last_options)
        self.assertNotIn("destination", w.session.last_options)
        self.assertFalse(self.wanted.exists())
        card.no.click()
        self.idle()
        self.assertFalse(self.wanted.exists())
        self.assertTrue((self.project / self.sample).is_file())
        self.assertFalse(exports.trusted(w.cfg, self.scope, str(self.dest)))

    def test_local_only_applies_to_automatic_delivery_and_save_only_turns(self):
        self.state(claude={"mode": "desktop-copy"})
        w = self.launch("claude")
        w.save(lambda data: exports.set_grant(data, self.scope, self.dest))
        options = RequestOptions(w)
        options.destination.combo.pick("")
        selected = options.values()
        options.deleteLater()
        self.assertEqual(selected["destination"], "")
        self.send("자기소개 HTML을 만들어서 바탕화면에 저장해줘", "code", difficulty="easy", **selected)
        self.idle()
        self.assertTrue((Path(w.session.workdir) / self.sample).exists())
        self.send("그거 바탕화면에 저장해줘", **selected)
        self.idle()
        self.assertFalse(self.wanted.exists())
        self.assertEqual(len(self.turns()), 1)
        self.assertIn("작업 폴더", w.notice_label.text())

    def test_toggled_command_requests_are_declined_without_dialog(self):
        self.state(claude={"mode": "ask"}, codex={"mode": "ask"})
        w = self.launch("claude")
        dlg = Settings(w, 7)
        dlg.permission_switches["command"].click()
        self.assertFalse(preferences(w.cfg)["ask_command"])
        dlg.close()
        with patch("nexus_desktop.window.ToolPrompt") as prompt:
            self.send("테스트 코드 작성", "code", difficulty="easy")
            self.idle()
            prompt.assert_not_called()
        self.assertIn("deny", [r.get("permission") for r in self.calls()])

    def test_full_flag_is_only_in_explicitly_enabled_writers_and_key_isolated(self):
        with patch("nexus_terminal.workers.Pipe") as pipe:
            for name, flag in (
                ("claude", "bypassPermissions"),
                ("codex", 'sandbox_mode="danger-full-access"'),
                ("agy", "--dangerously-skip-permissions"),
            ):
                stage = planner.Stage("코드 작성", "code", name, None, None, True)
                first = Worker(stage, str(self.project), ["fake"], {}, False, True)
                self.assertIn(flag, pipe.call_args.args[0])
                self.assertNotEqual(first.key, key_for(stage))
                Worker(stage, str(self.project), ["fake"], {}, True)
                self.assertNotIn(flag, pipe.call_args.args[0])
                review = replace(stage, kind="review", write=False)
                r = Worker(review, str(self.project), ["fake"], {}, True, True)
                self.assertNotIn(flag, pipe.call_args.args[0])
                self.assertFalse(r.interactive or r.full)
                self.assertEqual(r.key, key_for(review))

    def test_native_permissions_follow_the_service_and_never_enable_full_access(self):
        for service in ("codex", "claude", "agy"):
            with self.subTest(service=service):
                w = self.launch(service)
                self.send("Make an example page", "code", provider=service, difficulty="easy")
                self.idle()
                run = self.turns(service)[-1]
                args = run["args"]
                self.assertNotRegex(" ".join(args), "bypassPermissions|dangerously-skip|danger-full-access")
                if service == "codex":
                    hello = next(c for c in self.calls(service) if c.get("connect") == "thread/start")
                    self.assertEqual((hello["reviewer"], hello["policy"], hello["scope"]),
                                     ("auto_review", "on-request", "workspace-write"))
                elif service == "claude":
                    self.assertEqual(args[args.index("--permission-mode") + 1], "auto")
                    self.assertEqual(args[args.index("--permission-prompts") + 1], "host")
                    self.assertEqual(args[args.index("--permission-prompt-tool") + 1], "stdio")
                else:
                    self.assertEqual(args[args.index("--mode") + 1], "auto")
                    self.assertIn("--sandbox", args)
                self.assertNotIn("permission", run)
                self.assertFalse(w.session.pool.full_access)
                w.close()

    def test_a_disabled_switch_excludes_native_review_and_its_session(self):
        w = self.launch("claude")
        self.send("첫 페이지", "code", difficulty="easy")
        self.idle()
        self.assertTrue(w.save(lambda c: edit_preferences(c, ask_network=False)))
        self.idle()
        self.send("다음 페이지", "code", difficulty="easy")
        self.idle()
        first, second = self.turns("claude")
        self.assertNotEqual(first["sid"], second["sid"])
        self.assertIn("acceptEdits", second["args"])
        self.assertNotIn("--resume", second["args"])
        self.assertIn("첫 페이지", second["prompt"])

    def test_codex_may_require_a_user_but_cannot_override_a_stricter_mode(self):
        self.state(codex={"mode":"ask", "reviewer":"user"})
        w = self.launch("codex")
        self.send("First task", "code", difficulty="easy")
        self.inline(ToolPrompt).no.click()
        self.idle()
        self.assertIn("decline", [row.get("permission") for row in self.calls()])
        self.state(codex={"reviewer":"auto_review"})
        self.assertTrue(w.save(lambda c: edit_preferences(c, ask_command=False)))
        self.idle()
        self.send("Second task", "code", difficulty="easy")
        self.idle()
        self.assertEqual(len(self.turns()), 1)
        self.assertIsNotNone(w.session.pending)

    def test_stopped_writer_gets_context_after_reopen_without_replaying_or_exporting(self):
        self.state(claude={"mode":"ask"})
        w = self.launch("claude", "codex")
        w.save(lambda c: exports.set_grant(c, self.scope, self.dest))
        message = "바탕화면에 자기소개 웹사이트 하나 만들어줘"
        self.send(message)
        self.inline(ToolPrompt)
        sid, folder = w.active_id, Path(w.session.workdir)
        w.composer.stop.click()
        self.idle()
        self.assertFalse(w.session.pending or w.permission_grants or self.wanted.exists())
        self.assertEqual(w.session.journal.last_writer, "code")
        w.new()
        self.idle()
        w.restore(sid)
        self.idle()
        self.assertEqual(len(self.turns()), 1)
        self.state(claude={"mode":"desktop-copy"})
        self.send("계속해줘")
        copy = self.inline(ExportPrompt)
        self.assertFalse(self.wanted.exists())
        copy.yes.click()
        self.idle()
        first, resumed = self.turns("claude")
        self.assertNotEqual(first["sid"], resumed["sid"])
        self.assertIn(message, resumed["prompt"])
        self.assertEqual(resumed["prompt"].count("계속해줘"), 1)
        self.assertNotIn("읽기 전용 단계다", resumed["prompt"])
        self.assertIn("읽기 전용 단계다", self.turns("codex")[-1]["prompt"])
        self.assertEqual(folder, Path(w.session.workdir))
        self.assertEqual(self.wanted.read_bytes(), (folder / self.sample).read_bytes())

    def test_stop_does_not_turn_questions_or_later_restrictions_into_writes(self):
        self.state(claude={"mode": "ask"})
        w = self.launch("claude", "codex")
        self.send("Build this page", "code", difficulty="easy")
        self.inline(ToolPrompt)
        w.composer.stop.click()
        self.idle()
        self.state()
        self.send("어디까지 했어?")
        self.idle()
        self.assertIn("읽기 전용 단계다", self.turns()[-1]["prompt"])
        self.send("Finish the rest please", provider="codex", difficulty="easy")
        self.idle()
        self.assertNotIn("읽기 전용 단계다", self.turns()[-1]["prompt"])
        self.assertEqual(self.turns()[-1]["name"], "codex")
        self.assertTrue(w.save(lambda c: exports.set_access(c, self.project, self.scope, "read")))
        self.idle()
        before = len(self.turns())
        self.send("계속해줘")
        self.idle()
        self.assertEqual(len(self.turns()), before)
        self.assertIn("읽기 전용", w.notice_label.text())
        self.assertEqual(w.composer.editor.toPlainText(), "계속해줘")
        self.assertFalse(w.session.pool.hot)

    def test_legacy_stopped_output_chat_recovers_only_the_role(self):
        self.state(claude={"mode": "ask"})
        w = self.launch("claude")
        self.send("바탕화면에 자기소개 웹사이트 하나 만들어줘")
        self.inline(ToolPrompt)
        w.composer.stop.click()
        self.idle()
        journal = w.session.journal
        sid = journal.sid
        with journal.own():
            journal.last_writer = ""
            journal.save("paused", w.session.history, None, {})
            turn = Archive.read(w.session)[0][-1]
            turn.pop("stopped_place")
            Archive.record(journal, turn)
        w.new()
        self.idle()
        w.restore(sid)
        self.idle()
        self.assertEqual(w.session.journal.last_writer, "code")
        self.assertEqual(len(self.turns()), 1)
        self.assertFalse(w.session.pending or w.permission_grants or w.session.export_to)
        self.assertFalse(w.session.stopped_place or self.wanted.exists())

    def test_unmatched_codex_thread_or_item_never_elevates(self):
        clock = MagicMock()
        clock.ask.return_value = True
        worker = SimpleNamespace(
            interactive=True, stage=SimpleNamespace(write=True), cwd=str(self.project), remote="one"
        )
        p = {"itemId": "item", "turnId": "a", "threadId": "other", "command": "date"}
        req = {"id": 3, "method": approvals.COMMAND, "params": p}
        self.assertEqual(approvals.codex_reply(req, worker, "a", {}, clock)["result"], {"decision": "decline"})
        p["threadId"] = "one"
        req["method"] = approvals.PATCH
        self.assertEqual(approvals.codex_reply(req, worker, "a", {}, clock)["result"], {"decision": "decline"})
        clock.ask.assert_not_called()
        evidence = {"item": {"type": "fileChange", "changes": [{"path": "a.py", "diff": "+hello"}]}}
        self.assertEqual(
            approvals.codex_reply(req, worker, "a", evidence, clock)["result"], {"decision": "accept"}
        )
        req["method"] = approvals.RIGHTS
        p["permissions"] = {"fileSystem": {"read": [str(self.project)]}}
        reply = approvals.codex_reply(req, worker, "a", {}, clock)
        self.assertEqual(reply["result"], {"permissions": p["permissions"], "scope": "turn"})
        worker.stage.write = False
        self.assertEqual(approvals.codex_reply(req, worker, "a", {}, clock)["result"]["permissions"], {})

    def cycle_permissions(self, provider):
        w = self.launch(provider)
        dlg = Settings(w, 7)

        def writer():
            self.send("한 줄 코드 작성", "code", difficulty="easy")
            self.idle()
            self.assertEqual(w.session.journal.state, "done", w.notice_label.text())
            return w.session.pool.hot[provider]

        first = writer()
        self.assertFalse(first.full)
        self.assertTrue(first.interactive)

        def yes(box):
            box.allow.click()
            return box.result()

        with intercept(FullWarning, yes, "settings"):
            self.change(dlg, "full")
        self.assertIsNotNone(first.pipe.proc.poll())
        full = writer()
        self.assertTrue(full.full and not full.interactive)
        self.assertNotEqual(full.remote, first.remote)
        self.assertNotEqual(full.key, first.key)
        self.change(dlg, "ask")
        self.assertIsNotNone(full.pipe.proc.poll())
        last = writer()
        self.assertFalse(last.full)
        self.assertTrue(last.interactive)
        self.assertEqual(first.remote, last.remote)
        self.assertEqual([r["sid"] for r in self.turns(provider)], [first.remote, full.remote, first.remote])
        dlg.close()

    def test_codex_switch_revokes_full_worker_and_resumes_only_normal_session(self):
        self.cycle_permissions("codex")
        events = [(r["scope"], r["policy"]) for r in self.calls("codex") if "connect" in r]
        self.assertEqual(
            events,
            [
                ("workspace-write", "on-request"),
                ("danger-full-access", "never"),
                ("workspace-write", "on-request"),
            ],
        )

    def test_claude_switch_revokes_full_worker_and_resumes_only_normal_session(self):
        self.cycle_permissions("claude")
        self.assertEqual(["bypassPermissions" in r["args"] for r in self.turns("claude")], [False, True, False])

    def test_only_file_reads_are_approvable_for_questions(self):
        clock = MagicMock()
        clock.ask.return_value = True
        worker = SimpleNamespace(
            interactive=True,
            stage=SimpleNamespace(kind="question", write=False, web=False),
            cwd=str(self.project),
            remote="one",
        )
        args = {"file_path": str(self.wanted)}
        ev = {"request_id": "abc", "request": {"subtype": "can_use_tool", "tool_name": "Read", "input": args}}

        def claude():
            return approvals.claude_reply(ev, worker, clock)["response"]["response"]["behavior"]

        self.assertEqual(claude(), "allow")
        self.assertEqual(clock.ask.call_args.args[0].categories, ("read",))
        clock.reset_mock()
        for tool in ("Write", "Edit", "PowerShell", "Other"):
            ev["request"]["tool_name"] = tool
            self.assertEqual(claude(), "deny")
        clock.ask.assert_not_called()
        entry = {"path": {"type": "path", "path": str(self.wanted)}, "access": "read"}
        p = {
            "itemId": "a",
            "turnId": "b",
            "threadId": "one",
            "permissions": {"fileSystem": {"entries": [entry]}},
        }

        def codex():
            return approvals.codex_reply(
                {"method": approvals.RIGHTS, "id": 4, "params": p}, worker, "b", {}, clock
            )["result"]

        self.assertEqual(codex()["permissions"], p["permissions"])
        self.assertTrue(clock.ask.call_args.args[0].for_turn)
        clock.reset_mock()
        for kind in ("write", "unrecognized"):
            entry["access"] = kind
            self.assertEqual(codex()["permissions"], {})
        entry["access"] = "read"
        p["permissions"]["network"] = {"enabled": True}
        self.assertEqual(codex()["permissions"], {})
        del p["permissions"]["network"]
        worker.stage.kind = "review"
        self.assertEqual(codex()["permissions"], {})
        clock.ask.assert_not_called()

    def test_full_file_picker_uses_paths_only_and_respects_revocation(self):
        w = self.launch()
        self.wanted.write_text("do not include these contents", encoding="utf8")
        with patch(
            "nexus_desktop.workspace.QFileDialog.getOpenFileNames", return_value=([str(self.wanted)], "")
        ):
            w.save(lambda c: exports.set_access(c, self.project, self.scope, "full", confirmed=True))
            w.attach()
            self.assertIn(str(self.wanted), w.composer.editor.toPlainText())
            self.assertNotIn("these contents", w.composer.editor.toPlainText())
            w.composer.editor.clear()
            w.save(lambda c: exports.set_access(c, self.project, self.scope, "ask"))
            w.attach()
            self.assertFalse(w.composer.editor.toPlainText())
            self.idle()

    def test_user_desktop_request_prompt_approve_copy_and_selective_removal(self):
        self.state(claude={"mode": "desktop-copy"})
        w = self.launch("claude")
        calls = []

        def approve(d):
            calls.append(d.prepared.destination)
            relative = (Path(w.session.workdir) / self.sample).relative_to(self.project)
            self.assertEqual(relative.parts[-2:], ("output", self.sample))
            self.assertEqual(d.selected(), (relative.as_posix(),))
            d.yes.click()

        self.send("자기소개 웹페이지 하나 만들어서 html로 바탕화면에 저장")
        approve(self.inline(ExportPrompt))
        self.idle()
        self.assertEqual(calls, [self.dest])
        self.assertTrue(w.notice.isHidden())
        self.assertEqual(sum(str(self.wanted) in v.raw for v in w.thread_view.findChildren(TextView)), 1)
        self.assertTrue(self.wanted.is_file(), w.notice_label.text())
        self.assertEqual(self.wanted.read_bytes(), (Path(w.session.workdir) / self.sample).read_bytes())
        self.assertIn("Nexus 저장 처리", self.turns("claude")[0]["prompt"])
        self.assertFalse(exports.trusted(w.cfg, self.scope, self.dest))
        plan = self.rm.preview(w.active_id)
        self.assertEqual(len(plan.files), 2)
        outside = next(f for f in plan.files if f.external)
        self.assertTrue(outside.enabled and outside.manual)
        self.assertEqual(outside.name, str(self.wanted))
        dialog = DeleteDialog(w, "테스트", plan)
        dialog.both.click()
        self.assertNotIn(str(self.wanted), dialog.selected())
        dialog.reject()

        def move(path):
            self.assertEqual(path, self.wanted)
            path.rename(self.isolated / "saved-to-bin")
            return True

        with patch("nexus_desktop.outputs.recycle", side_effect=move):
            self.assertEqual(self.rm.commit(plan, [str(self.wanted)]), 1)
        self.assertTrue((Path(w.session.workdir) / self.sample).exists())
        self.assertTrue((self.isolated / "saved-to-bin").exists())

    def test_deleting_open_chat_after_export_clears_path_and_keeps_draft(self):
        self.state(claude={"mode": "desktop-copy"})
        w = self.launch("claude")
        w.save(lambda c: exports.set_grant(c, self.scope, self.dest))
        self.send("동아리 소개 웹페이지 만들어서 HTML로 바탕화면에 저장")
        self.idle()
        entry = next(e for e in w.entries if e["id"] == w.active_id)
        original = Path(w.session.workdir) / self.sample
        calls_before_delete = len(self.turns())
        self.assertTrue(w.notice.isHidden())
        self.assertEqual(sum(str(self.wanted) in v.raw for v in w.thread_view.findChildren(TextView)), 1)
        w.composer.editor.setPlainText("보내지 않은 요청")
        with intercept(DeleteDialog, lambda d: QDialog.DialogCode.Rejected):
            w.confirm_removal(entry)
            self.idle()
        self.assertEqual(w.active_id, entry["id"])
        self.assertTrue(w.notice.isHidden())
        self.assertEqual(sum(str(self.wanted) in v.raw for v in w.thread_view.findChildren(TextView)), 1)
        with intercept(DeleteDialog, lambda d: QDialog.DialogCode.Accepted):
            w.confirm_removal(entry)
            self.idle()
        self.assertIsNone(w.active_id)
        self.assertTrue(w.start.isVisible())
        self.assertTrue(w.notice.isHidden())
        self.assertEqual(w.notice_label.text(), "")
        self.assertEqual(w.notice_label.toolTip(), "")
        self.assertEqual(w.activity.logs.toPlainText(), "")
        self.assertFalse(w.session.export_to)
        self.assertFalse(w.session.export_files)
        self.assertFalse(w.session.capture)
        self.assertTrue(w.deletion.isVisible())
        self.assertIn("대화만 삭제", w.deletion.message.text())
        w.deletion.timer.start(10)
        self.wait(w.deletion.isHidden)
        self.assertTrue(w.notice.isHidden())
        self.assertEqual(w.composer.editor.toPlainText(), "보내지 않은 요청")
        self.assertTrue(original.is_file())
        self.assertEqual(self.wanted.read_bytes(), original.read_bytes())
        self.assertEqual(len(self.turns()), calls_before_delete)

    def test_export_notice_follows_its_source_when_another_chat_is_open(self):
        self.state(claude={"mode": "desktop-copy"})
        w = self.launch("claude")
        self.send("자기소개 웹페이지 제작", "code", difficulty="easy")
        self.idle()
        source = next(e for e in w.entries if e["id"] == w.active_id)
        w.new()
        self.idle()
        self.send("다른 대화", "question")
        self.idle()
        current = w.active_id
        w.start_export(source["id"], self.dest)
        self.inline(ExportPrompt).yes.click()
        self.idle()
        self.assertIn(str(self.wanted), w.notice_label.toolTip())
        with intercept(DeleteDialog, lambda d: QDialog.DialogCode.Accepted):
            w.confirm_removal(source)
            self.idle()
        self.assertTrue(w.notice.isHidden())
        self.assertEqual(w.notice_label.toolTip(), "")
        self.assertEqual(w.active_id, current)
        self.assertTrue(w.thread_area.isVisible())
        self.assertTrue(self.wanted.is_file())

    def test_desktop_export_uses_the_repaired_page_when_the_shell_reported_no_path(self):
        self.state(claude={"mode": "desktop-repair"}, codex={"verdict": "CHANGES", "final": "PASS"})
        w = self.launch("claude", "codex")
        w.save(lambda data: exports.set_grant(data, self.scope, self.dest))
        self.send("자기소개 웹페이지를 만들어 바탕화면에 저장", "code", difficulty="normal")
        self.idle()
        self.assertIsNone(w.prompt)
        self.assertEqual([c["name"] for c in self.turns()], ["claude", "codex", "claude", "codex"])
        for call in self.turns("claude"):
            self.assertIn("NEXUS_WORKER_TEMP", call["env"])
            self.assertIn("NEXUS_WORKER_TEMP", call["prompt"])
        page = Path(w.session.workdir) / self.sample
        self.assertEqual(page.read_bytes(), b"<html>final</html>".ljust(8714))
        self.assertTrue(self.wanted.is_file(), w.notice_label.text())
        self.assertEqual(self.wanted.read_bytes(), page.read_bytes())
        plan = self.rm.preview(w.active_id)
        self.assertEqual(len(plan.files), 2)
        self.assertTrue(all(f.enabled and f.mark[2] == 8714 for f in plan.files))

    def test_redesign_and_short_remake_reach_writer_after_restore_with_visible_save_target(self):
        self.state(claude={"mode": "desktop-copy", "separate_revisions": True})
        w = self.launch("claude", "codex", "agy")
        w.save(lambda c: exports.set_grant(c, self.scope, self.dest))
        prompts = ["동아리 소개 웹페이지 만들어서 HTML로 바탕화면에 저장",
                   "다른 색상으로 다시 꾸며서 바탕화면에 저장해줘", "새로 만들어줘"]
        for n, message in enumerate(prompts, 1):
            self.send(message)
            if n == 3:
                # A short remake can suggest the previous destination but cannot authorize it.
                card = self.inline(ExportPrompt)
                self.assertEqual(card.prepared.destination, self.dest)
                card.yes.click()
            self.idle()
            if n == 1:
                sid, path = w.active_id, Path(w.session.workdir)
            self.assertEqual(w.active_id, sid)
            self.assertEqual(Path(w.session.workdir), path)
            self.assertEqual(Path(w.session.export_to), self.dest)
            w.new()
            self.idle()
            w.restore(sid)
            self.idle()
        self.assertEqual([a["name"] for a in self.turns()], ["claude", "codex"]*3)
        for provider in ("claude", "codex"):
            turns = self.turns(provider)
            self.assertEqual(len({t["sid"] for t in turns}), 1)
            for turn in turns[1:]:
                self.assertNotIn("[이전 대화", turn["prompt"])
                self.assertNotIn(prompts[0], turn["prompt"])
        self.assertNotEqual(self.turns("claude")[0]["sid"], self.turns("codex")[0]["sid"])
        for turn in self.turns("claude")[1:]:
            self.assertIn("외부 조회·쓰기 금지", turn["prompt"])
            self.assertIn("NEXUS_WORKER_TEMP", turn["prompt"])
            self.assertIn("권한 우회", turn["prompt"])
            self.assertLess(len(turn["prompt"]), len(self.turns("claude")[0]["prompt"]))
        for n, message in enumerate(prompts, 1):
            self.assertIn(message, self.turns("claude")[n-1]["prompt"])
            filename = self.sample if n == 1 else f"자기소개-{n}.html"
            self.assertIn(f"Revision {n}", (self.dest / filename).read_text(encoding="utf8"))
            self.assertEqual((path / filename).read_bytes(), (self.dest / filename).read_bytes())
        self.assertEqual(len(self.rm.preview(sid).files), 6)

    def test_context_uses_only_the_gap_and_never_leaks_to_a_new_conversation(self):
        self.state(claude={"mode": "desktop-copy", "separate_revisions": True},
                   codex={"text": "앞 내용을 보고 답했습니다."})
        w = self.launch("claude", "codex")
        original = "자기소개 웹페이지 하나 만들어줘"
        self.send(original)
        self.idle()
        before = self.turns("claude")[0]
        page = Path(w.session.workdir) / self.sample
        old = page.read_bytes()
        self.send("왜 이 디자인을 골랐어?")
        self.idle()
        self.assertEqual(len(self.turns("claude")), 1)
        self.assertIn("읽기 전용", self.turns("codex")[-1]["prompt"])
        self.assertEqual(page.read_bytes(), old)
        self.send("그럼 여백만 한 뼘 더")
        self.idle()
        after = self.turns("claude")[-1]
        self.assertEqual((before["pid"],before["sid"]), (after["pid"],after["sid"]))
        self.assertIn("왜 이 디자인을 골랐어?", after["prompt"])
        self.assertIn("그럼 여백만 한 뼘 더", after["prompt"])
        self.assertNotIn(original, after["prompt"])
        self.assertEqual(page.read_bytes(), old)
        self.assertEqual(len(self.turns()), 5)
        w.new()
        self.idle()
        self.send("새로 만들어줘")
        self.idle()
        self.assertFalse(w.session.journal.last_writer)
        self.assertIsNone(w.session.journal.output)
        self.assertNotIn(original, self.turns()[-1]["prompt"])
        self.assertIn("읽기 전용", self.turns()[-1]["prompt"])

    def test_save_only_uses_the_native_picker_with_zero_extra_model_runs(self):
        self.state(claude={"mode": "desktop-copy"})
        w = self.launch("claude")
        self.send("소개 페이지 제작", "code", difficulty="easy")
        self.idle()
        original = Path(w.session.workdir) / self.sample
        w.save(lambda data: exports.set_grant(data, self.scope, self.dest))
        before = len(self.turns())
        request = "그거 바탕화면에 저장해줘"
        self.send(request)
        self.inline(ExportPrompt).no.click()
        self.idle()
        self.assertFalse(self.wanted.exists())
        self.assertEqual(w.composer.editor.toPlainText(), request)
        seen = []

        def choose(d):
            seen.append((d.origin, d.selected()))
            next(iter(d.checks.values())).click()
            d.yes.click()

        self.send(request)
        choose(self.inline(ExportPrompt))
        self.idle()
        self.assertEqual(seen, [(original.parent, ())])
        self.assertEqual(self.wanted.read_bytes(), original.read_bytes())
        self.assertEqual(w.composer.editor.toPlainText(), "")
        self.assertEqual(len(self.turns()), before)
        self.assertEqual(w.session.journal.rounds, 1)
        sid = w.active_id
        w.new()
        self.idle()
        w.restore(sid)
        self.idle()
        turns, short = Archive.read(w.session)
        self.assertFalse(short)
        self.assertEqual(turns[0]["copies"], [[request, [str(self.wanted)]]])
        self.assertNotIn(request, str(w.session.history))
        self.assertEqual(w.session.journal.rounds, 1)
        w.save(lambda data: edit_preferences(data, export_mode="block"))
        with patch("nexus_desktop.window.ExportPrompt") as prompt:
            self.send(request)
            self.idle()
            prompt.assert_not_called()
        self.assertEqual(len(self.turns()), before)
        self.assertIn("외부 저장", w.notice_label.text())

    def test_only_exact_save_requests_bypass_models(self):
        for text in ("바탕화면에 저장해줘", "이거 바탕 화면에 복사해 줘", "save it to the desktop"):
            self.assertEqual(exports.save_only(text), "바탕화면")
        for text in ("저장해줘", "저장 방법 알려줘", "바탕화면에 저장하지 마", "바탕화면 저장해도 돼?",
                     "조금 바꿔서 바탕화면에 저장해줘", "다른 색상으로 다시 꾸며서 바탕화면에 저장해줘",
                     "바탕화면에 저장해줘. 그리고 다른 파일도 수정해줘", "do not save to the desktop"):
            self.assertFalse(exports.save_only(text), text)

    def test_suggested_export_expires_and_never_grants_permission(self):
        self.state(claude={"mode": "desktop-copy", "separate_revisions": True})
        w = self.launch("claude", "codex")
        self.send("자기소개 웹페이지 만들어서 바탕화면에 저장")
        self.inline(ExportPrompt).yes.click()
        self.idle()
        self.assertTrue(self.wanted.is_file())
        self.assertFalse(exports.trusted(w.cfg, self.scope, self.dest))
        self.send("새로 만들어줘")
        card = self.inline(ExportPrompt)
        self.assertEqual(card.prepared.destination, self.dest)
        card.no.click()
        self.idle()
        self.send("다시 만들어줘")
        self.idle()
        self.assertFalse(w.session.export_to)
        self.assertEqual(list(self.dest.iterdir()), [self.wanted])
        self.assertFalse(exports.trusted(w.cfg, self.scope, self.dest))
        before = len(self.turns())
        w.save(lambda data: exports.set_access(data, self.project, self.scope, "read"))
        self.send("다른 색으로 새로 만들어줘")
        self.idle()
        self.assertIn("읽기 전용", w.notice_label.text())
        self.assertEqual(len(self.turns()), before)

    def test_untrusted_desktop_is_prompted_with_the_final_revision_and_no_extra_grants(self):
        self.state(claude={"mode": "desktop-repair"}, codex={"verdict": "CHANGES", "final": "PASS"})
        w = self.launch("claude", "codex")
        seen = []

        def approve(d):
            seen.append((d.origin, len(d.selected()), d.prepared.files[0].mark[2]))
            d.yes.click()

        self.send("자기소개 페이지를 바탕화면에 저장", "code", difficulty="normal")
        approve(self.inline(ExportPrompt))
        self.idle()
        self.assertEqual(seen, [(Path(w.session.workdir), 1, 8714)])
        self.assertEqual(self.wanted.read_bytes(), (Path(w.session.workdir) / self.sample).read_bytes())
        self.assertFalse(exports.trusted(w.cfg, self.scope, self.dest))

    def test_stale_draft_can_be_copied_manually_without_relaxing_deletion_or_auto_export(self):
        self.state(claude={"mode": "desktop-copy"})
        w = self.launch("claude")
        self.send("자기소개 페이지 제작", "code", difficulty="easy")
        self.idle()
        page = Path(w.session.workdir) / self.sample
        page.write_text("manual update")
        w.save(lambda data: exports.set_grant(data, self.scope, self.dest))
        batch = exports.prepare(self.config, self.project, w.active_id, self.dest)
        self.assertEqual(len(batch.files), 1)
        item = batch.files[0]
        self.assertTrue(item.manual)
        self.assertFalse(exports.can_auto(batch, w.cfg, "ask"))
        self.assertFalse(batch.plan.files[0].enabled)
        self.assertEqual(batch.plan.files[0].reason, MODIFIED)
        dlg = ExportPrompt(w, batch)
        self.assertFalse(dlg.selected())
        self.assertFalse(dlg.yes.isEnabled())
        dlg.checks[item.name].click()
        self.assertTrue(dlg.yes.isEnabled())
        with self.assertRaises(ConfigError):
            exports.publish(self.config, self.project, batch, dlg.selected(), automatic=True)
        self.assertFalse(self.wanted.exists())
        exports.publish(self.config, self.project, batch, dlg.selected())
        dlg.reject()
        self.assertEqual(self.wanted.read_text(), "manual update")
        latest = self.rm.preview(w.active_id)
        self.assertFalse(next(f for f in latest.files if not f.external).enabled)
        with self.assertRaises(ConfigError):
            self.rm.commit(latest, [item.name])
        self.assertTrue(page.exists())

    def test_file_picker_uses_the_selected_conversation_even_when_another_is_open(self):
        self.state(claude={"mode": "desktop-copy"})
        w = self.launch("claude")
        self.send("첫 페이지 제작", "code", difficulty="easy")
        self.idle()
        sid, original = w.active_id, Path(w.session.workdir)
        w.new()
        self.idle()
        self.send("다른 페이지 제작", "code", difficulty="easy")
        self.idle()
        other = Path(w.session.workdir) / self.sample
        self.assertNotEqual(other.parent, original)
        prepared = exports.prepare(self.config, self.project, sid, self.dest)
        dlg = ExportPrompt(w, prepared)
        self.assertEqual(dlg.origin, original)
        with patch("nexus_desktop.permission_ui.QFileDialog.getOpenFileNames", return_value=([], "")) as pick:
            dlg.browse()
            self.assertEqual(Path(pick.call_args.args[2]), original)
        dlg.reject()
        prefix = prepared.plan.output_root
        with self.assertRaises(Ineligible):
            exports.chosen_by_user(self.project, [str(other)], output_root=prefix)
        chosen = exports.chosen_by_user(self.project, [str(original / self.sample)], output_root=prefix)
        self.assertEqual(chosen[0].name, prefix + self.sample)
        original.rename(original.with_name("keep"))
        original.mkdir()
        with self.assertRaises(ConfigError):
            exports.prepare(self.config, self.project, sid, self.dest)
        with self.assertRaises(ConfigError):
            exports.publish(self.config, self.project, prepared, [prepared.files[0].name])
        self.assertFalse(self.wanted.exists())

    def test_earlier_files_require_selection_on_a_save_only_followup(self):
        self.state(claude={"mode": "desktop-copy"})
        w = self.launch("claude")
        self.send("자기소개 페이지 제작", "code", difficulty="easy")
        self.idle()
        w.save(lambda data: exports.set_grant(data, self.scope, self.dest))
        batch = exports.prepare(self.config, self.project, w.active_id, self.dest, names=[])
        self.assertEqual(len(batch.files), 1)
        self.assertTrue(batch.files[0].manual)
        self.assertFalse(exports.can_auto(batch, w.cfg, "ask"))
        self.assertFalse(self.wanted.exists())

    def test_no_implicit_authority_for_replacement_failure_or_out_of_turn_edits(self):
        self.state(claude={"mode": "desktop-copy"})
        w = self.launch("claude")
        self.send("자기소개 페이지 제작", "code", difficulty="easy")
        self.idle()
        journal = w.session.journal
        base = Path(w.session.workdir)
        stage = Capture(journal, self.project)
        for name in ("prior", "between", "replace", "failed", "denied", "same-size"):
            (base / (name + ".html")).write_bytes(b"old")
        stage.finish({"ok": True, "files": [name + ".html" for name in
                      ("prior", "between", "replace", "failed", "denied", "same-size")]})
        self.assertEqual(len(stage.created), 6)
        def begin():
            return Capture(journal, self.project, created_this_run=stage.created)
        previous = Capture(journal, self.project)
        (base / "prior.html").write_bytes(b"modified outside this run")
        self.assertFalse(previous.finish({"ok": True}))
        (base / "between.html").write_bytes(b"manual")
        failed = begin()
        (base / "failed.html").write_bytes(b"failed")
        self.assertFalse(failed.finish({"ok": False}))
        denied = begin()
        (base / "denied.html").write_bytes(b"denied")
        self.assertFalse(denied.finish({"ok": True, "denials": ["permission"]}))
        current = begin()
        replaced = base / "replace.html"
        replaced.rename(base.parent / "preserved.html")
        replaced.write_bytes(b"replacement")
        (base / "same-size.html").write_bytes(b"new")
        found = current.finish({"ok": True})
        self.assertEqual([Path(f).name for f in found], ["same-size.html"])
        plan = self.rm.preview(w.active_id)
        by_name = {Path(f.name).name: f for f in plan.files}
        self.assertTrue(by_name["same-size.html"].enabled)
        for name in ("prior", "between", "replace", "failed", "denied"):
            self.assertFalse(by_name[name + ".html"].enabled)
        self.assertFalse(by_name["replace.html"].copy_mark)
        self.assertTrue(by_name["between.html"].copy_mark)

    def test_reject_external_copy_leaves_project_and_no_grant(self):
        self.state(claude={"mode": "desktop-copy"})
        w = self.launch("claude")
        self.send("바탕화면에 저장해줘", "code", difficulty="easy")
        self.inline(ExportPrompt).no.click()
        self.idle()
        self.assertTrue((Path(w.session.workdir) / self.sample).exists())
        self.assertFalse(self.wanted.exists())
        self.assertFalse(exports.grants(w.cfg, self.scope))
        self.assertIn("취소", w.notice_label.text())

    def test_always_grant_collision_never_overwrites_revoke_and_cross_scope(self):
        self.state(claude={"mode": "desktop-copy"})
        w = self.launch("claude")
        self.wanted.write_text("original")

        def approve(d):
            d.always.click()

        self.send("자기소개 페이지 바탕화면에 저장", "code", difficulty="easy")
        approve(self.inline(ExportPrompt))
        self.idle()
        self.assertEqual(self.wanted.read_text(), "original")
        self.assertTrue((self.dest / "자기소개 (2).html").exists(), w.notice_label.text())
        self.assertTrue(exports.trusted(w.cfg, self.scope, self.dest))
        other = Journal(self.config, self.tmp)
        self.assertFalse(exports.trusted(w.cfg, other.scope, self.dest))
        settings = Settings(w, 7)
        settings.revoke(str(self.dest))
        self.assertFalse(exports.trusted(w.cfg, self.scope, self.dest))
        self.assertTrue(self.wanted.exists())
        self.assertTrue((self.dest / "자기소개 (2).html").exists())
        settings.close()

    def test_pregranted_desktop_single_file_auto_saves_without_an_extra_dialog(self):
        self.state(claude={"mode": "desktop-copy"})
        w = self.launch("claude")
        settings = Settings(w, 7)
        settings.desktop_allow.click()
        self.assertTrue(exports.trusted(w.cfg, self.scope, self.dest))
        settings.close()
        with patch("nexus_desktop.window.ExportPrompt") as dlg:
            self.send("자기소개를 바탕화면에 저장", "code", difficulty="easy")
            self.idle()
            dlg.assert_not_called()
        self.assertTrue(self.wanted.is_file(), w.notice_label.text())

    def test_unknown_legacy_file_shows_deleted_case_with_strikeout(self):
        prev = seed(
            self.config, self.project, "자기소개", {"files": [self.sample], "elapsed": None}, legacy=True
        )
        w = self.launch()
        plan = self.rm.preview(prev.sid)
        self.assertEqual(plan.files[0].reason, MISSING)
        dlg = DeleteDialog(w, "기존 파일 확인", plan)
        dlg.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        dlg.show()
        QTest.qWait(30)
        tags = {x.text(): x for x in dlg.findChildren(QLabel)}
        self.assertTrue(tags[self.sample].font().strikeOut())
        self.assertIn("삭제됨", tags)
        self.assertNotIn("경로에 없음", dlg.summary.text())
        self.assertFalse(dlg.both.isEnabled())
        self.assertTrue(dlg.only.isChecked())
        dlg.close()

    def test_export_refuses_changed_content_outside_files_and_revoked_folder(self):
        saved = seed(self.config, self.project, "작업")
        original = self.project / self.sample
        original.write_text("A")
        with self.assertRaises(Ineligible):
            exports.chosen_by_user(self.project, [str(self.bin / "claude.py")])
        chosen = exports.chosen_by_user(self.project, [str(original)])
        batch = exports.prepare(self.config, self.project, saved.sid, self.dest, extra=chosen)
        with self.assertRaises(ConfigError):
            exports.publish(self.config, self.project, batch, ["unknown"])
        original.write_text("B")
        with self.assertRaises(ConfigError):
            exports.publish(self.config, self.project, batch, [self.sample])
        ConfigStore(self.config).update(lambda c: edit_preferences(c, export_mode="trusted"))
        with self.assertRaises(ConfigError):
            exports.publish(self.config, self.project, batch, [self.sample])
        self.assertFalse(self.wanted.exists())

    def test_permission_revoked_while_saving_and_replaced_target_are_refused(self):
        saved = seed(self.config, self.project, "작업")
        original = self.project / self.sample
        original.write_text("A")
        chosen = exports.chosen_by_user(self.project, [str(original)])
        batch = exports.prepare(self.config, self.project, saved.sid, self.dest, extra=chosen)
        store = ConfigStore(self.config)
        store.update(lambda c: exports.set_access(c, self.project, self.scope, "read"))
        with self.assertRaisesRegex(ConfigError, "읽기 전용"):
            exports.publish(self.config, self.project, batch, [self.sample])
        self.assertFalse(self.wanted.exists())
        store.update(lambda c: exports.set_access(c, self.project, self.scope, "ask"))
        store.update(lambda c: exports.set_grant(c, self.scope, self.dest))
        self.dest.rename(self.isolated / "old")
        self.dest.mkdir()
        self.assertFalse(exports.trusted(store.load(), self.scope, self.dest))
        with self.assertRaisesRegex(ConfigError, "폴더가 변경"):
            exports.publish(self.config, self.project, batch, [self.sample])
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_destination_detection_requires_actual_user_instruction(self):
        self.assertEqual(exports.requested("바탕 화면에 저장해줘"), "바탕화면")
        self.assertEqual(exports.requested("바탕화면에 저장하지 마"), "")
        self.assertEqual(exports.requested("문서를 작성해"), "")
        self.assertEqual(exports.requested("save to Desktop"), "바탕화면")
        self.assertEqual(exports.requested("바탕화면 주소가 어디야?"), "")
        self.assertEqual(exports.requested("취소 버튼을 만들고 바탕화면에 저장해"), "바탕화면")
        self.assertEqual(exports.requested("바탕화면 말고 현재 폴더에 저장"), "")
        self.assertEqual(exports.requested("don't save this to desktop"), "")
        self.assertEqual(exports.requested("save to desktop without changing the source"), "바탕화면")
