"""Check the in-chat controls and notices with offline client events."""
from types import SimpleNamespace
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel

from nexus_desktop import modes
from nexus_desktop.engine import edit_preferences, ui_error
from nexus_desktop.locales import Strings
from nexus_desktop.organize import DeleteDialog, GroupDialog
from nexus_desktop.outputs import Removal
from nexus_desktop.permission_text import explain
from nexus_desktop.permission_ui import ToolPrompt
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_desktop.tests.test_library import seed
from nexus_desktop.widgets import TextView
from nexus_terminal import approvals
from nexus_terminal.config import ConfigError


class ChatControls(DesktopFixture):
    def test_tick_untick_then_send_multiple_without_typing(self):
        self.state(claude={"mode": "native_question"})
        w = self.launch("claude")
        self.send("Choose pages")
        self.wait(lambda: w.chat.inquiry)
        w.chat.choices.rows[1][0].click()
        self.wait(lambda: w.chat.inquiry and w.chat.inquiry.current == 2)
        for index, expected in ((1, {1}), (1, set()), (1, {1}), (0, {1, 0})):
            QTest.mouseClick(w.chat.choices.rows[index][0], Qt.MouseButton.LeftButton)
            self.assertEqual(w.chat.choices.selected, expected)
            self.assertEqual(w.composer.send.property("symbol"), "stop")
        QTest.mouseClick(w.chat.choices.send, Qt.MouseButton.LeftButton)
        self.idle()
        self.assertEqual([c["input_replies"] for c in self.calls() if "input_replies" in c],
                         [{"Which style?": "Bold", "Which pages?": "About, Home"}])
        self.assertEqual(w.session.journal.state, "done")

    def test_command_warning_survives_extra_network_access(self):
        requests = []
        worker = SimpleNamespace(interactive=True, stage=SimpleNamespace(write=True), remote="abc", cwd=str(self.project))
        params = dict(threadId="abc", turnId="turn", itemId="item",
                      command="Remove-Item -Recurse -Force node_modules; npm install",
                      additionalPermissions={"network": {"enabled": True}})
        approvals.codex_reply(dict(id=1, method=approvals.COMMAND, params=params), worker, "turn", {},
                              SimpleNamespace(ask=requests.append))
        for language in ("en", "ko"):
            t = Strings(language)
            info = explain(requests[0], t)
            self.assertEqual((info.question, info.purpose), (t("cmdQuestion"), t("commandDanger")))
            self.assertIn(t("wideNetwork"), str(info))
            self.assertIn(t("commandRisk"), str(info))

    def test_repeat_tip_matches_background_approval_lifetime(self):
        self.state(claude={"claude_tool": "Read", "input": {"file_path": "report.csv"}})
        w = self.launch("claude", language="en")
        self.send("Read the report")
        card = self.inline(ToolPrompt)
        sid = w.active_id
        tip = card.reach.text()
        card.repeat.click()
        w.new()
        self.wait(lambda: not w.has_work())
        w.restore(sid)
        self.idle()
        self.send("Read again")
        self.wait(lambda: w.state == "idle" or w.prompt)
        self.assertIsNone(w.prompt)
        self.assertEqual([c["permission"] for c in self.calls() if "permission" in c], ["allow", "allow"])
        self.assertIn("revoke", tip)
        self.assertIn("직접 해제", Strings("ko")("repeatTip"))

    def test_wrapped_errors_and_missing_file_list_in_both_languages(self):
        sid = seed(self.config, self.project, "Chat").sid
        w = self.launch(language="en")
        operation = Removal(self.config, self.project)
        with patch.object(operation, "_files", side_effect=ConfigError("unreadable")):
            preview = operation.preview(sid)
        with self.assertRaises(ConfigError) as folder:
            modes.folder_info("relative")
        error = ConfigError("대화는 삭제하지 않았습니다. 휴지통으로 이동하지 못했습니다. 새 대화"
                            " 휴지통으로 이동한 파일 2개는 휴지통에서 복원할 수 있습니다.")
        for code in ("en", "ko"):
            w.save(lambda cfg: edit_preferences(cfg, language=code))
            group = GroupDialog(w)
            group.name.setText("   ")
            prompt = DeleteDialog(w, "Chat", preview)
            self.assertFalse(prompt.both.isEnabled())
            for text, en, ko in ((group.error.text(), "32 characters", "32자"),
                                 (ui_error(folder.exception), "local project", "로컬 프로젝트"),
                                 (ui_error(error), "2 files", "파일 2개"),
                                 (ui_error(error), "Couldn’t move", "이동하지 못했습니다"),
                                 (" ".join(l.text() for l in prompt.findChildren(QLabel)),
                                  "File list unavailable", "파일 목록 확인 불가")):
                with self.subTest(code=code, expected=en):
                    self.assertIn(en if code == "en" else ko, text)
            self.assertIn("새 대화", ui_error(error))
            if code == "en":
                self.assertNotRegex(ui_error(ConfigError("대화는 삭제하지 않았습니다. 확인한 파일이 변경됐습니다. 대화와 파일을 유지했습니다.")), "[가-힣]")
            group.close()
            prompt.close()

    def test_linked_images_keep_destinations_with_or_without_alt_text(self):
        markup = ("[![Build](badge.svg)](https://example.org/build) "
                  "[![](cover.png)](manual.pdf) [See ![Chart](chart.png)](chart.pdf) ![Plain](plain.png) `![](code.png)`")
        view = TextView(markup, 14)
        self.assertEqual(view.toPlainText(), "Build cover.png See Chart Plain ![](code.png)")
        for label, target in (("Build", "https://example.org/build"), ("cover.png", "manual.pdf"),
                              ("Chart", "chart.pdf"), ("Plain", "plain.png")):
            self.assertEqual(view.document().find(label).charFormat().anchorHref(), target)
