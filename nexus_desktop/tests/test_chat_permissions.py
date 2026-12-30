"""The same in-chat decisions and model controls on all three offline transports."""
import json
from string import Formatter
from unittest import TestCase

from PySide6.QtWidgets import QPushButton

from nexus_desktop.engine import edit_preferences
from nexus_desktop.locales import CATALOGS, Strings
from nexus_desktop.permission_text import explain
from nexus_desktop.permission_ui import ToolPrompt
from nexus_desktop.tests import test_desktop as td
from nexus_terminal.approvals import ToolRequest


class Text(TestCase):
    def test_catalogs_have_the_same_fields_and_region_fallback(self):
        def fields(text):
            return {tag for _, tag, _, _ in Formatter().parse(text) if tag}
        for pack in CATALOGS.values():
            self.assertEqual({k: fields(v) for k, v in pack.TEXT.items()},
                             {k: fields(v) for k, v in CATALOGS["ko"].TEXT.items()})
        self.assertIs(Strings("en-GB").catalog, CATALOGS["en"])
        self.assertIs(Strings("ko_KR").catalog, CATALOGS["ko"])
        self.assertIs(Strings("zz").catalog, CATALOGS["en"])

    def test_script_summary_uses_literal_paths_without_showing_source(self):
        command = ('cat > "$NEXUS_WORKER_TEMP/make2.js" <<\'EOF\'\n'
                   'const a=fs.readFileSync("소개.html");fs.writeFileSync("새 소개.html",a);\n'
                   'EOF\nnode "$NEXUS_WORKER_TEMP/make2.js"')
        request = ToolRequest("claude", "Bash", ".", json.dumps({"command": command}), command, ("command",))
        info = explain(request, Strings("ko"))
        self.assertEqual(info.purpose, Strings("ko")("scriptFiles"))
        self.assertEqual(info.targets, (("읽을 파일", "소개.html"), ("저장할 파일", "새 소개.html")))
        self.assertFalse(info.description)
        self.assertNotIn("cat >", str(info))
        self.assertTrue(info.caution)
        for cmd, key in (("Remove-Item a", "commandDanger"), ("npm run build", "build"),
                         ("curl https://example.test", "fileAndNetwork"), ("Get-Date; unknown", "commandUnknown")):
            req = ToolRequest("codex", "shell", ".", json.dumps({"command": cmd}), cmd, ("command",))
            self.assertEqual(explain(req, Strings("en")).purpose, Strings("en")(key))

    def test_acp_paths_and_hosts_keep_action_and_authority_separate(self):
        t = Strings("en")
        for title, fields, kind, key, value in (
                ("delete", {"TargetFile": "a.txt"}, "write", "deleteQuestion", "a.txt"),
                ("read", {"AbsolutePath": "view.md"}, "read", "readQuestion", "view.md"),
                ("fetch", {"Url": "https://example.test/a?token=private"}, "network", "netQuestion", "example.test")):
            req = ToolRequest("agy", title, ".", json.dumps({"rawInput": fields}), "", (kind,))
            summary = explain(req, t)
            self.assertEqual(summary.question, t(key))
            self.assertEqual(summary.targets[0][1], value)
            self.assertNotIn("private", str(summary))


class Chat(td.DesktopFixture):
    def choose(self, service, model):
        combo = self.win.composer.provider
        index = next(i for i in range(combo.count()) if combo.itemData(i) == service
                     and combo.itemData(i, combo.MODEL) == model)
        combo.setCurrentIndex(index)
        combo.activated.emit(index)
        self.assertEqual(combo.choice(), (service, model))

    def decisions(self):
        return [r["permission"] for r in self.calls() if "permission" in r]

    def repeat_scenario(self, name, yes, no):
        self.state(**{name: {"mode": "ask"}})
        w = self.launch(name)
        w.save(lambda data: edit_preferences(data, language="en"))
        self.send("첫 번째 코드")
        card = self.inline(ToolPrompt)
        self.assertTrue(card.repeat.isVisible())
        self.assertTrue(card.details.isHidden())
        self.assertEqual(card.summary.purpose, Strings("en")("time"))
        self.assertNotIn("Get-Date", str(card.summary))
        card.more.click()
        self.assertTrue(card.details.isVisible())
        self.assertIn("Get-Date", card.details.toPlainText())
        card.more.click()
        w.composer.editor.setPlainText("다음 메시지 초안")
        w.submit()
        self.assertEqual(len(self.turns()), 1)
        card.repeat.click()
        self.idle()
        self.assertEqual(w.composer.editor.toPlainText(), "다음 메시지 초안")
        self.assertEqual(len(w.permission_grants), 1)
        self.send("두 번째 코드")
        self.wait(lambda: w.state == "idle" or w.prompt is not None)
        self.assertIsNone(w.prompt)
        self.idle()
        self.assertEqual(self.decisions(), [yes, yes])
        buttons = [b for b in w.thread_view.findChildren(QPushButton)
                   if b.text() == Strings("en")("revoke") and b.isVisible()]
        self.assertEqual(len(buttons), 1)
        buttons[0].click()
        self.assertFalse(w.permission_grants)
        self.send("세 번째 코드")
        self.inline(ToolPrompt).no.click()
        self.idle()
        self.assertEqual(self.decisions(), [yes, yes, no])
        self.assertEqual(len(self.turns()), 3)
        self.assertNotIn("Get-Date", w.activity.logs.toPlainText())
        self.assertNotIn("Get-Date", self.turns()[-1]["prompt"])

    def test_claude_reusable_request_and_revoke(self):
        self.repeat_scenario("claude", "allow", "deny")

    def test_codex_reusable_request_and_revoke(self):
        self.repeat_scenario("codex", "accept", "decline")

    def test_antigravity_reusable_request_and_revoke(self):
        self.repeat_scenario("agy", "ok", "no")

    def test_changing_model_and_opening_new_chat_drop_grants(self):
        self.state(agy={"mode": "ask"})
        w = self.launch("agy")
        for change in ("model", "chat"):
            self.choose("agy", "gemini-9-pro")
            self.send("코드 작성")
            self.inline(ToolPrompt).repeat.click()
            self.idle()
            self.assertTrue(w.permission_grants)
            if change == "model":
                self.choose("agy", "claude-opus-9")
            else:
                w.new()
                self.idle()
            self.assertFalse(w.permission_grants)

    def test_model_switch_and_restore_preserve_one_chat_and_do_not_replay(self):
        w = self.launch("codex", "claude", "agy")
        cases = (("codex", "gpt-mini"), ("claude", "claude-opus-9-9"), ("agy", "gemini-9-pro"))
        sid = None
        for i, (service, model) in enumerate(cases):
            self.choose(service, model)
            self.send(f"메시지 {i}에 답해줘")
            self.idle()
            self.assertEqual(len(self.turns()), i+1, w.notice_label.text())
            sid = sid or w.active_id
            self.assertEqual(w.active_id, sid)
            self.assertEqual(w.composer.provider.choice(), (service, model))
            self.assertEqual(self.turns()[-1]["name"], service)
            self.assertTrue(w.activity.answers[-1]["model"].startswith(model))
            if i:
                self.assertIn(f"메시지 {i-1}에 답해줘", self.turns()[-1]["prompt"])
        native_id = self.turns()[-1]["sid"]
        w.new()
        self.idle()
        self.assertEqual(w.composer.provider.choice(), (None, None))
        w.restore(sid)
        self.idle()
        self.assertEqual(w.composer.provider.choice(), cases[-1])
        self.assertEqual(len(self.turns()), 3)
        self.send("다음 질문")
        self.idle()
        self.assertEqual(len(self.turns()), 4)
        self.assertEqual(self.turns()[-1]["sid"], native_id)
        self.assertEqual([r["connect"] for r in self.calls("agy") if "connect" in r],
                         ["session/new", "session/resume"])

    def test_antigravity_goes_on_in_one_conversation_whatever_the_user_changes(self):
        w = self.launch("agy")
        steps = (("gemini-9-pro", "read", False), ("claude-opus-9", "read", True), ("gemini-9-pro", "auto", True),
                 ("gemini-9-pro", "manual", False), ("claude-opus-9", "auto", False), ("claude-opus-9", "read", False))
        for n, (model, access, noted) in enumerate(steps):
            with self.subTest(n, model=model, access=access, noted=noted):
                w.save(lambda d: edit_preferences(d, instructions="Retain the working title." if noted else ""))
                w.session.access.select(access, w.session.cwd)
                w.refresh_access()
                self.choose("agy", model)
                self.send(f"Check the title {n}.")
                self.idle()
                self.assertTrue(w.activity.answers[-1]["model"].startswith(model))
                turn = self.turns("agy")[-1]
                self.assertEqual("Retain the working title." in self.heard("agy"), noted)
                self.assertEqual("write_file(*)" in turn["rules"]["deny"], access == "read")
                if n:
                    self.assertEqual(turn["prompt"], f"Check the title {n}.")
                    self.assertEqual(turn["pid"] == self.turns("agy")[-2]["pid"], access == steps[n-1][1])
        self.assertEqual(len({turn["sid"] for turn in self.turns("agy")}), 1)
        self.assertEqual([r["connect"] for r in self.connections("agy")], ["session/new"] + ["session/resume"] * 4)

    def test_unavailable_pinned_model_keeps_draft_and_never_falls_back(self):
        w = self.launch("codex")
        self.choose("codex", "gpt-top")
        self.assertTrue(w.save(lambda c: c["providers"]["codex"].update(allowed_models=["gpt-mini"])))
        picker = w.composer.provider
        self.assertTrue(picker.currentData(picker.UNAVAILABLE))
        self.assertIn("Codex · gpt-top", picker.currentText())
        self.assertTrue(picker.itemIcon(picker.currentIndex()).isNull())
        self.send("작업 요청")
        self.idle()
        self.assertFalse(self.turns())
        self.assertEqual(w.composer.editor.toPlainText(), "작업 요청")
        self.choose("codex", "gpt-mini")
        w.submit()
        self.idle()
        self.assertEqual(len(self.turns()), 1)

    def test_wrong_acp_model_blocks_before_submitting_text(self):
        self.state(agy={"mode": "switch"})
        w = self.launch("agy")
        self.choose("agy", "gemini-9-pro")
        self.send("메시지를 보내면 안 됩니다")
        self.idle()
        self.assertFalse(self.turns())
        self.assertTrue(any(r.get("connect") for r in self.calls("agy")))
        self.assertIsNone(w.prompt)
