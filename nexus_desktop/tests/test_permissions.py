"""Local permission and copy tests. Never touch the real Desktop, services or play with OS permissions."""

from __future__ import annotations
from dataclasses import replace
import json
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
from nexus_desktop import modes, outputs
from nexus_desktop.engine import Ticket
from nexus_desktop.organize import DeleteDialog
from nexus_desktop.outputs import Capture, Removal, MISSING, MODIFIED
from nexus_desktop.permission_ui import ToolPrompt
from nexus_desktop.settings import ACCESS, Settings, FullWarning
from nexus_terminal import planner, approvals, team
from nexus_terminal.workers import Worker, key_for
from nexus_terminal.config import ConfigError, ConfigStore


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
        dlg = Settings(w, ACCESS)
        self.assertEqual(modes.mode_for(w), "auto")
        self.assertEqual(w.composer.access.currentData(), "auto")

        def cancel(box):
            self.assertTrue(box.allow.isEnabled())
            self.assertFalse(hasattr(box, "check"))
            box.accept()
            return box.result()

        with intercept(FullWarning, cancel, "settings"):
            self.change(dlg, "full")
        self.assertEqual(modes.mode_for(w), "auto")
        self.assertEqual(dlg.tool_mode.currentData(), "auto")

        def confirm(box):
            self.assertTrue(box.allow.isEnabled())
            QTest.keyClick(box.allow, Qt.Key.Key_Return)
            return box.result()

        with intercept(FullWarning, confirm, "settings"):
            self.change(dlg, "full")
        self.assertEqual(modes.mode_for(w), "full")
        self.assertTrue(w.composer.access.isVisible())
        self.assertIn("전체 허용", w.composer.access.display_text())
        stored = ConfigStore(self.config).load()
        self.assertEqual(modes.access_mode(stored, self.project, self.scope), "full")
        self.assertEqual(modes.access_mode(stored, self.dest, self.scope), "auto")
        self.assertEqual(modes.access_mode(stored, self.project, "another"), "auto")
        folder, stamp = modes.folder_info(self.project)
        old_proof = modes.seal({"scope": self.scope, "mode": "full", "folder": str(folder), "stamp": stamp})
        stored["desktop"]["workspace_access"][self.scope] = "full." + modes.base64.b64encode(old_proof).decode()
        self.assertEqual(modes.access_mode(stored, self.project, self.scope), "auto")
        stored["desktop"]["workspace_access"][self.scope] = "full"
        self.assertEqual(modes.access_mode(stored, self.project, self.scope), "auto")
        with self.assertRaises(ConfigError):
            modes.set_access(stored, self.project, self.scope, "full")
        self.change(dlg, "auto")
        self.assertEqual(w.composer.access.currentData(), "auto")
        self.assertEqual(modes.mode_for(w), "auto")
        self.assertFalse(self.calls())
        dlg.close()

    def handshake(self, name, approve):
        self.state(claude={"mode": "ask"}, codex={"mode": "ask"}, agy={"mode": "ask"})
        w = self.launch(name)
        self.send("모의 코드 작성")
        card = self.inline(ToolPrompt)
        self.assertIn("Get-Date", card.details.toPlainText())
        self.assertFalse(card.yes.isDefault())
        self.assertEqual(w.composer.send.property("symbol"), "stop")
        entry = next(row for row in w.visible_entries() if row["id"] == w.active_id)
        self.assertEqual(entry["state"], "waiting")
        self.assertEqual(entry["status"], "승인을 기다리고 있어요")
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

    def select_access(self, value):
        control = self.win.composer.access
        self.assertTrue(control.isEnabled())
        control.pick(value)
        control.activated.emit(control.currentIndex())

    def test_change_access_while_asking_requires_existing_card_and_is_chat_local(self):
        self.state(claude={"mode": "ask"})
        w = self.launch("claude")
        self.send("Build a sample")
        prompt = self.inline(ToolPrompt)
        active = w.chat
        self.select_access("manual")
        self.assertEqual(modes.mode_for(w), "auto")
        self.assertEqual(active.session.next_access.override, "manual")
        self.assertIn("다음 메시지", w.hint.text())
        self.assertIs(w.prompt, prompt)
        self.assertFalse([r for r in self.calls() if "permission" in r])
        w.new()
        self.assertEqual(modes.mode_for(w), "auto")
        self.assertIsNone(w.session.next_access)
        prompt.yes.click()
        self.wait(lambda: not active.busy and not w.bus.callbacks)
        self.assertEqual(modes.mode_for(active), "manual")
        self.assertIsNone(active.session.next_access)
        self.assertEqual(modes.mode_for(w), "auto")
        self.assertEqual([r["permission"] for r in self.calls() if "permission" in r], ["allow"])
        w.restore(active.key)
        self.assertEqual(w.composer.access.currentData(), "manual")
        self.assertEqual(modes.default_for(w), "auto")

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
        answer = self.win.activity.answers[-1]
        self.assertTrue(answer["ok"])  # the user's own decision is not a failure
        self.assertIn("승인하지 않은 요청이 있어", answer["text"])
        for told in (self.win.session.recap(1), team.recap(self.win.session.history)):  # what the next AI reads
            self.assertIn("because the user did not approve a request", told)
            self.assertNotIn("승인하지", told)
        self.assertEqual(self.win.session.journal.state, "done")
        self.send("이어서 해줘")
        self.inline(ToolPrompt).yes.click()
        self.idle()
        self.assertTrue(self.win.activity.answers[-1]["ok"])
        self.assertEqual(len({t["sid"] for t in self.turns("agy")}), 1)

    def test_escape_declines_once_and_restores_the_composer(self):
        self.state(claude={"mode": "ask"})
        w = self.launch("claude")
        self.send("모의 코드 작성")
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
        self.send("모의 코드 작성")
        self.inline(ToolPrompt)
        w.composer.send.click()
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

    def test_full_workers_share_rights_but_isolate_authors_reviews_and_restricted_sessions(self):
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
                args = pipe.call_args.args[0]
                self.assertIn(flag, args)
                self.assertTrue(r.full and pipe.call_args.kwargs["write"])
                self.assertEqual(r.interactive, name == "claude")
                self.assertNotEqual(r.key, key_for(review))
                self.assertNotEqual(r.key, first.key)
                if name == "claude":
                    self.assertIn("Bash", args[args.index("--tools")+1].split(","))
                    self.assertIn("PowerShell", args[args.index("--tools")+1].split(","))
                elif name == "agy":
                    cfg = json.loads(args[args.index("--settings")+1])
                    self.assertTrue(cfg["allowNonWorkspaceAccess"])
                    self.assertNotIn("command(*)", cfg["permissions"]["deny"])
                    self.assertNotIn("write_file(*)", cfg["permissions"]["deny"])
                    self.assertIn("mcp(*)", cfg["permissions"]["deny"])
                for restricted, grant in ((review, False), (replace(review, web=True), True),
                                          (replace(review, kind="question"), True)):
                    rr = Worker(restricted, str(self.project), ["fake"], {}, True, grant)
                    self.assertNotIn(flag, pipe.call_args.args[0])
                    self.assertFalse(rr.full)
                    self.assertEqual(rr.key, key_for(restricted))

    def test_native_permissions_follow_the_service_and_never_enable_full_access(self):
        for service in ("codex", "claude", "agy"):
            with self.subTest(service=service):
                w = self.launch(service)
                self.send("Make an example page", provider=service)
                self.idle()
                run = self.turns(service)[-1]
                args = run["args"]
                self.assertNotRegex(" ".join(args), "bypassPermissions|dangerously-skip|danger-full-access")
                if service == "codex":
                    hello = self.connections()[0]
                    self.assertEqual((hello["scope"], hello["reviewer"]), ("workspace-write", "auto_review"))
                elif service == "claude":
                    self.assertEqual(args[args.index("--permission-mode") + 1], "auto")
                    self.assertEqual(args[args.index("--permission-prompts") + 1], "host")
                    self.assertEqual(args[args.index("--permission-prompt-tool") + 1], "stdio")
                else:
                    self.assertEqual(run["scope"], "auto")
                    self.assertIn("--sandbox", args)
                self.assertNotIn("permission", run)
                self.assertFalse(w.session.pool.full_access)
                w.close()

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
        dlg = Settings(w, ACCESS)

        def writer():
            self.send("한 줄 코드 작성")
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
        self.assertTrue(full.full)
        self.change(dlg, "manual")
        self.assertIsNotNone(full.pipe.proc.poll())
        last = writer()
        self.assertFalse(last.full or last.native_review)
        self.assertTrue(last.interactive)
        # Changing a permission restarts the client but, as in its own app, keeps the conversation.
        self.assertEqual({r["sid"] for r in self.turns(provider)}, {first.remote})
        self.assertEqual(len({r["pid"] for r in self.turns(provider)}), 3)
        dlg.close()

    def test_full_claude_exception_is_explicit_once_and_scoped_to_its_own_chat(self):
        self.state(claude={"mode": "ask"})
        w = self.launch("claude")
        w.session.access.select("full", w.session.cwd, confirmed=True)
        w.refresh_access()
        for decision in ("allow", "deny"):
            self.send("Check the current app")
            card = self.inline(ToolPrompt)
            self.assertTrue(card.repeat.isHidden())
            self.assertTrue(any("전체 허용" in v.text() for v in card.findChildren(QLabel)))
            self.assertFalse(w.chat.permission_grants)
            args = self.turns("claude")[-1]["args"]
            for flag, value in (("--permission-mode", "bypassPermissions"), ("--permission-prompts", "host"),
                                ("--permission-prompt-tool", "stdio")):
                self.assertEqual(args[args.index(flag)+1], value)
            (card.yes if decision == "allow" else card.no).click()
            self.idle()
            self.assertEqual([r["permission"] for r in self.calls() if "permission" in r][-1], decision)
            self.assertFalse(w.chat.permission_grants)

    def test_a_blocked_file_does_not_fail_a_chat_with_full_access(self):
        self.state(agy={"mode": "denied", "text": "Everything else is done."})
        w = self.launch("agy")
        w.session.access.select("full", w.session.cwd, confirmed=True)
        w.refresh_access()
        self.send("Check the current app")
        self.idle()
        answer = w.activity.answers[-1]
        self.assertTrue(answer["ok"], answer)
        self.assertEqual((answer["denials"], answer["text"]), (["read_file"], "Everything else is done."))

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
            w.save(lambda c: modes.set_access(c, self.project, self.scope, "full", confirmed=True))
            w.attach()
            self.assertIn(str(self.wanted), w.composer.editor.toPlainText())
            self.assertNotIn("these contents", w.composer.editor.toPlainText())
            w.composer.editor.clear()
            w.save(lambda c: modes.set_access(c, self.project, self.scope, "auto"))
            w.attach()
            self.assertFalse(w.composer.editor.toPlainText())
            self.idle()

    def test_a_copy_saved_elsewhere_by_an_earlier_version_is_removed_only_when_chosen(self):
        self.state(claude={"mode": "desktop-copy"})
        w = self.launch("claude")
        self.private_folder()
        self.send("자기소개 웹페이지 하나 만들어줘")
        self.idle()
        original = Path(w.session.workdir) / self.sample
        self.wanted.write_bytes(original.read_bytes())
        j = w.session.journal
        with j.connect(True) as db:
            records = outputs.ledger(db, j.scope, j.sid)
            records[outputs.key_of(str(self.wanted))] = {
                "name": str(self.wanted), "signature": outputs.signature(self.dest, self.sample),
                "exported": outputs.identity(self.dest.lstat())[:2]}
            outputs._store(db, j.scope, j.sid, records)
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
        self.assertTrue(original.exists())
        self.assertTrue((self.isolated / "saved-to-bin").exists())

    def test_deleting_the_open_chat_keeps_the_draft_and_files(self):
        self.state(claude={"mode": "desktop-copy"})
        w = self.launch("claude")
        self.private_folder()
        self.send("동아리 소개 웹페이지 만들어줘")
        self.idle()
        entry = next(e for e in w.entries if e["id"] == w.active_id)
        original = Path(w.session.workdir) / self.sample
        w.composer.editor.setPlainText("보내지 않은 요청")
        with intercept(DeleteDialog, lambda d: QDialog.DialogCode.Rejected):
            w.confirm_removal(entry)
            self.idle()
        self.assertEqual(w.active_id, entry["id"])
        with intercept(DeleteDialog, lambda d: QDialog.DialogCode.Accepted):
            w.confirm_removal(entry)
            self.idle()
        self.assertIsNone(w.active_id)
        self.assertTrue(w.start.isVisible() and w.notice.isHidden())
        self.assertEqual((w.notice_label.text(), w.activity.logs.toPlainText()), ("", ""))
        self.assertFalse(w.session.capture)
        self.assertTrue(w.deletion.isVisible())
        self.assertIn("대화만 삭제", w.deletion.message.text())
        w.deletion.timer.start(10)
        self.wait(w.deletion.isHidden)
        self.assertEqual(w.composer.editor.toPlainText(), "보내지 않은 요청")
        self.assertTrue(original.is_file())
        self.assertEqual(len(self.turns()), 1)

    def test_a_file_changed_after_the_turn_is_never_removed(self):
        self.state(claude={"mode": "desktop-copy"})
        w = self.launch("claude")
        self.private_folder()
        self.send("자기소개 페이지 제작")
        self.idle()
        page = Path(w.session.workdir) / self.sample
        page.write_text("manual update")
        plan = self.rm.preview(w.active_id)
        self.assertEqual([(f.enabled, f.reason) for f in plan.files], [(False, MODIFIED)])
        with self.assertRaises(ConfigError):
            self.rm.commit(plan, [plan.files[0].name])
        self.assertTrue(page.exists())

    def test_no_implicit_authority_for_replacement_failure_or_out_of_turn_edits(self):
        self.state(claude={"mode": "desktop-copy"})
        w = self.launch("claude")
        self.private_folder()
        self.send("자기소개 페이지 제작")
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

    def test_read_only_lets_the_client_answer_without_write_access(self):
        w = self.launch("claude")
        dlg = Settings(w, ACCESS)
        self.change(dlg, "read")
        dlg.close()
        for text in ("파일을 만들어줘", "기능 설명"):
            self.send(text)
            self.idle()
            args = self.turns()[-1]["args"]
            self.assertEqual(args[args.index("--permission-mode") + 1], "plan")
        self.assertEqual([t["prompt"] for t in self.turns()], ["파일을 만들어줘", "기능 설명"])
        self.assertFalse(w.writers.active or w.writers.pending)

    def test_full_attached_request_reaches_each_service_unchanged(self):
        # As in the reported chat, "Desktop" is part of the source path.
        directory = self.isolated / "Desktop"
        directory.mkdir()
        source = directory / "Flowboard_작업관리_92차_요청서.txt"
        source.write_text("fixture", encoding="utf-8")
        request = f"참고 파일 경로\n{source}\n이거 보고 만들어줘"
        for service, flag in (("claude", "bypassPermissions"), ("agy", "--dangerously-skip-permissions"), ("codex", None)):
            with self.subTest(service=service):
                self.state(**{service: {"mode": "model-action", "reference": str(source), "act_on": "이거 보고 만들어줘"}})
                w = self.launch(service)
                w.session.access.select("full", w.session.cwd, confirmed=True)
                w.refresh_access()
                self.send(request, provider=service)
                self.idle()
                turns = self.turns(service)
                self.assertEqual(len(turns), 1, w.activity.logs.toPlainText())
                self.assertIn(request, turns[0]["prompt"])
                if flag:
                    self.assertIn(flag, turns[0]["args"])
                else:
                    self.assertEqual(self.connections()[-1]["scope"], "danger-full-access")
                self.assertEqual(source.read_text(encoding="utf-8"), "fixture")
                self.assertEqual(list(directory.iterdir()), [source])
                self.assertEqual((self.project / "result.html").read_text(), "<title>fixture</title>")
                (self.project / "result.html").unlink()
                self.assertFalse(w.session.pending)
                w.close()

    def test_read_only_session_never_gets_a_writing_client(self):
        w = self.launch("codex", "agy")
        self.select_access("read")
        for service in ("codex", "agy"):
            self.state(**{service: {"mode": "model-action", "act_on": "go ahead"}})
            self.send("go ahead", provider=service)
            self.idle()
            self.assertFalse((self.project / "result.html").exists())
            self.assertFalse(w.session.pool.full_access)
        self.assertEqual([c["scope"] for c in self.connections()], ["read-only"])

    def test_attachment_picker_then_instruction_uses_the_chosen_folder(self):
        source = self.project / "brief with spaces.txt"
        source.write_text("fixture")
        self.state(codex={"mode": "model-action", "act_on": "Please make the result", "reference": source.name})
        w = self.launch("codex", language="en")
        self.send("Hello")
        self.idle()
        with patch("nexus_desktop.workspace.QFileDialog.getOpenFileNames", return_value=([str(source)], "")):
            w.attach()
        editor = w.composer.editor
        editor.insertPlainText("Please make the result at result.html")
        message = editor.toPlainText()
        self.assertTrue(message.startswith("Attached file paths\n"))
        w.composer.send.click()
        self.idle()
        self.assertEqual(self.turns()[-1]["prompt"], message)
        self.assertEqual(Path(w.session.workdir), self.project)
        self.assertTrue((self.project / "result.html").is_file())
        self.assertEqual(source.read_text(), "fixture")
        self.assertEqual({t["cwd"] for t in self.turns()}, {str(self.project)})
        self.assertEqual(self.turns()[0]["sid"], self.turns()[1]["sid"])

    def test_codex_switch_revokes_full_worker_and_keeps_the_conversation(self):
        self.cycle_permissions("codex")
        self.assertEqual([(r["connect"], r["native"], r["scope"], r["policy"]) for r in self.connections()],
                         [("thread/start", False, "workspace-write", "on-request"),
                          ("thread/resume", False, "danger-full-access", "never"),
                          ("thread/resume", False, "workspace-write", "on-request")])

    def test_claude_switch_revokes_full_worker_and_keeps_the_conversation(self):
        self.cycle_permissions("claude")
        runs = [r["args"] for r in self.turns("claude")]
        self.assertEqual(["bypassPermissions" in a for a in runs], [False, True, False])
        self.assertEqual(["--resume" in a for a in runs], [False, True, True])
