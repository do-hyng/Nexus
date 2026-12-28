"""Service information belongs in Settings, alongside the existing connection status."""
from nexus_desktop.engine import edit_preferences
from nexus_desktop.locales.notifications import notice
from nexus_desktop.tests.test_desktop import DesktopFixture, QT
from nexus_terminal import compatibility
from nexus_terminal.providers import Status


class ClientStatus(DesktopFixture):
    def test_version_and_options_are_separate_from_the_connection_and_warnings(self):
        self.state(agy={"omit": ["--sandbox", "--model"]}, claude={"auth": "none"})
        w = self.launch("codex", "claude", "agy", language="en")
        w.open_settings()
        rows = w.settings.services
        self.assertEqual(rows["codex"][2].text(), "Connected with a subscription")
        self.assertEqual(w.status_text("codex"), rows["codex"][2].text())
        self.assertEqual(rows["codex"][-1].text(), "CLI 1.9.0 · Launch options verified")
        self.assertEqual(rows["claude"][2].text(), "Sign in to connect this account.")
        self.assertTrue(rows["claude"][-1].isHidden())
        self.assertEqual(rows["agy"][-1].text(), "CLI 1.9.0 · Some options missing · acp --sandbox, --model")
        self.assertTrue(rows["agy"][-1].wordWrap())
        w.states["claude"] = Status("claude", "ready", "구독 계정 연결됨", compatibility="unknown", unverified=("",))
        w.providerChanged.emit("claude")
        self.assertEqual(rows["claude"][-1].text(),
                         "CLI version unknown · Launch options unverified · Some tasks may not start.")
        for message in (compatibility.CHANGED, compatibility.MISSING, compatibility.UNKNOWN):
            self.assertNotRegex(notice(message), "[가-힣]")

    def test_refresh_removes_stale_flags_and_hides_details_for_disabled_services(self):
        self.state(codex={"omit": ["--stdio"]})
        w = self.launch("codex", language="ko")
        w.open_settings()
        row = w.settings.services["codex"]
        self.assertEqual(row[2].text(), compatibility.MISSING)
        self.assertEqual(row[-1].text(), "CLI 1.9.0 · 필수 옵션 없음 · --stdio")
        self.assertTrue(row[-1].isVisible())
        w.states["codex"] = Status("codex", "unknown", "연결 상태 확인 시간이 초과되었습니다")
        w.providerChanged.emit("codex")
        self.assertTrue(row[-1].isHidden())
        self.assertEqual(row[2].text(), "연결 상태 확인 시간이 초과되었습니다")
        w.states["codex"] = Status("codex", "ready", "구독 계정 연결됨", version="2.0.0", compatibility="checked")
        w.providerChanged.emit("codex")
        self.assertEqual(row[-1].text(), "CLI 2.0.0 · 실행 옵션 확인됨")
        w.cfg["providers"]["codex"]["enabled"] = False
        w.providerChanged.emit("codex")
        self.assertEqual(row[2].text(), "꺼짐")
        self.assertTrue(row[-1].isHidden())
        self.assertEqual(row[-1].text(), "")

    def test_long_missing_options_wrap_in_both_languages(self):
        self.state(claude={"omit": ["--permission-prompts", "--include-partial-messages", "--replay-user-messages",
                                    "--permission-prompt-tool", "--strict-mcp-config", "--append-system-prompt"]})
        w = self.launch("claude")
        w.resize(w.minimumSize())
        for code in ("ko", "en"):
            w.save(lambda cfg: edit_preferences(cfg, language=code))
            w.open_settings()
            QT.processEvents()
            area = w.settings.stack.currentWidget()
            self.assertEqual(area.horizontalScrollBar().maximum(), 0)
            row = w.settings.services["claude"]
            self.assertIn("--append-system-prompt", row[-1].text())
            for item in (row[2], row[-1]):
                self.assertGreaterEqual(item.height(), item.heightForWidth(item.width()), item.text())
            w.close_settings()
