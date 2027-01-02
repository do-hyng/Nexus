"""Offline usage and transient confirmation tests. No account or real file removal."""
import json
import time
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest

from nexus_desktop import claude_quota, usage
from nexus_desktop.tests import test_desktop as td
from nexus_desktop.usage_panel import percentage
from nexus_desktop.workspace import PAD
from nexus_terminal import providers


class LimitParsing(unittest.TestCase):
    def test_claude_local_usage_reads_only_account_windows_in_the_given_zone(self):
        now = int(datetime(2026, 12, 31, 13, tzinfo=timezone.utc).timestamp())
        events = claude_quota.parse(
            "Current session: 14% used · 4h 30m of 5h · resets Dec 31, 11pm (Asia/Seoul)\n"
            "Current week (all models): 22% used · day 7 of 7 · resets Jan 1 at 12:30am (Asia/Seoul)\n"
            "Current week (Sonnet only): 99.7% used · resets in 2h 15m\n"
            "What's contributing to your usage?\n  99%  Example\nCurrent week (Opus): 100% used", now)
        rows = usage.claude_limits(events)
        self.assertEqual(rows[:2], [usage.Limit("5시간", 86, now + 3600), usage.Limit("주간", 78, now + 9000)])
        self.assertEqual(len(rows), 3)
        self.assertEqual((rows[2].group, percentage(rows[2].remaining), rows[2].reset),
                         ("Sonnet", "<1%", now + 8100))

    def test_claude_reset_and_percent_handling_is_conservative(self):
        now = int(datetime(2026, 12, 31, 23, 45, tzinfo=timezone.utc).timestamp())
        events = claude_quota.parse(
            "Current session\n0% used\nResets 12am (UTC)\n"
            "Current week\n100% used\nResets Dec 31 at 11:40pm (UTC)\n"
            "Current week (Opus): 50% used · resets Feb 31, 77pm (Missing/Zone)", now)
        self.assertEqual(events, {"five_hour": (0, now + 900), "seven_day": (1, now - 300),
                                  "seven_day_opus": (.5, None)})
        self.assertFalse(usage.claude_limits(events)[1].active(now))
        for text in ("Current session: 101% used", "Current week (unknown): 45% used",
                     "Current session: 0% remaining", "Current week: -1% used", "Extra usage: 48% used",
                     "Current session: unavailable", "Last 24h\nCurrent session: 7% used"):
            self.assertEqual(claude_quota.parse(text, now), {})

    def test_claude_unsupported_client_or_changed_command_never_retries_with_a_prompt(self):
        with (patch.object(providers, "command", return_value=["claude"]),
              patch.object(providers, "run_env", return_value={}),
              patch.object(claude_quota, "_blocked", set()),
              patch.object(claude_quota.process, "capture") as capture):
            for old in ["2.1.357 (Claude Code)", "not a version", "2.1.358-beta"]:
                capture.return_value = (0, old)
                self.assertEqual(claude_quota.query(), {})
            self.assertEqual(capture.call_count, 3)
            self.assertTrue(all(c.args[0][-1] == "--version" for c in capture.call_args_list))
            version = (0, "2.1.358 (Claude Code)")
            capture.side_effect = [version, (0, json.dumps({"type": "result", "num_turns": 1,
                                   "result": "Current session: 14% used"})), version]
            self.assertEqual(claude_quota.query(), {})
            self.assertEqual(claude_quota.query(), {})
            self.assertEqual(sum("/usage" in c.args[0] for c in capture.call_args_list), 1)

    def test_claude_only_accepts_identified_zero_cost_local_command(self):
        reply = dict(type="result", local_command="usage", num_turns=0, total_cost_usd=0, duration_api_ms=0,
                     modelUsage={}, usage=dict(input_tokens=0, output_tokens=0, cache_read_input_tokens=0,
                                               cache_creation_input_tokens=0))
        self.assertTrue(claude_quota._local_only(reply))
        for change in ({"usage": {}}, {"usage": dict(reply["usage"], input_tokens=1)}, {"local_command": None},
                       {"num_turns": False}, {"duration_api_ms": 1}, {"modelUsage": {"opus": {}}},
                       {"total_cost_usd": 0.01}, {"type": "assistant"}):
            self.assertFalse(claude_quota._local_only(dict(reply, **change)))

    def test_weekly_codex_primary_and_multiple_buckets(self):
        weekly = {"usedPercent": 23, "windowDurationMins": 10080, "resetsAt": 1900000000}
        primary = {"limitId": "codex", "primary": weekly}
        rows = usage.codex_limits({"rateLimits": primary, "rateLimitsByLimitId": {
            "codex": primary, "other": {"primary": {"usedPercent": 100, "windowDurationMins": 300}}}})
        self.assertEqual(rows, [usage.Limit("주간", 77, 1900000000, "codex"),
                                usage.Limit("5시간", 0, None, "other")])

    def test_antigravity_reports_remaining_directly_and_groups_stay_separate(self):
        data = {"command": {"data": {"groups": [
            {"name": "Gemini Models", "buckets": [
                {"id": "gemini-weekly", "remaining_fraction": 0, "reset_time": "2031-12-02T10:01:00Z"},
                {"window": "5h", "remaining_fraction": 0.82}]},
            {"name": "Claude and GPT models", "buckets": [{"window": "5h", "remaining_fraction": 1}]}
        ]}}}
        rows = usage.agy_limits(data)
        stamp = int(datetime(2031, 12, 2, 10, 1, tzinfo=timezone.utc).timestamp())
        self.assertEqual(rows, [usage.Limit("5시간", 82, None, "Gemini"),
                                usage.Limit("5시간", 100, None, "Claude · GPT"),
                                usage.Limit("주간", 0, stamp, "Gemini")])

    def test_bad_or_absent_values_do_not_become_balances(self):
        for invalid in (None, True, -1, "0", float("nan"), float("inf"), 101):
            self.assertEqual(usage.codex_limits({"rateLimits": {"primary": {"usedPercent": invalid}}}), [])
            self.assertEqual(usage.claude_limits({"five_hour": (invalid, None)}), [])
            self.assertEqual(usage.agy_limits({"command": {"data": {"groups": [
                {"buckets": [{"window": "5h", "remaining_fraction": invalid}]}]}}}), [])
        self.assertEqual([percentage(v) for v in (0, .4, 58.77, 99.7, 100)], ["0%", "<1%", "59%", ">99%", "100%"])

    def test_tokens_are_separate_from_balances_and_codex_cache_is_not_doubled(self):
        counts = dict(input=100, cached=80, output=10)
        self.assertEqual(usage.reported_tokens("codex", counts), 110)
        self.assertEqual(usage.reported_tokens("claude", dict(counts, write=10)), 200)
        self.assertEqual(usage.reported_tokens("agy", counts), 190)
        self.assertEqual(usage.reported_tokens("claude", {"output": 0}), 0)
        self.assertIsNone(usage.reported_tokens("codex", {"output": True, "input": -4}))

    def test_claude_only_reports_explicit_rate_limit_events_and_keeps_rejection(self):
        col = providers.Collector("claude")
        for event in ({"status": "allowed", "rateLimitType": "five_hour"},
                      {"rate_limit_type": "seven_day", "utilization": 0.25, "resets_at": 1900000000},
                      {"rateLimitType": "five_hour", "utilization": 1, "status": "rejected"}):
            col._claude({"type": "rate_limit_event", "rate_limit_info": event})
        self.assertEqual(col.fatal[0], "quota")
        self.assertEqual(usage.claude_limits(col.limits), [usage.Limit("주간", 75, 1900000000),
                                                          usage.Limit("5시간", 0, None)])


class UsageInterface(td.DesktopFixture):
    def test_one_service_has_room_for_a_stale_legend_and_the_connection_button(self):
        w = self.launch("codex", language="en")
        panel = w.usage
        panel.limits["codex"] = [usage.Limit("주간", 72, int(time.time()) + 3600)]
        panel.due["codex"] = time.monotonic() + 120
        panel.stale.add("codex")
        panel.reveal()
        td.QTest.qWait(30)
        for label in (panel.heading, panel.legend, panel.manage):
            self.assertTrue(label.isVisible())
            self.assertGreaterEqual(label.width(), label.sizeHint().width())
        panel.close()

    def test_claude_startup_manual_and_background_lookups_without_work(self):
        (self.bin / "claude.version").write_text("2.1.358")
        w = self.launch("claude")
        panel = w.usage
        card = panel.cards["claude"]
        self.assertEqual([m.value.text() for m in card.meters], ["85%", "17%"])
        self.assertGreater(panel.due["claude"] - time.monotonic(), 290)
        panel.reveal()
        self.assertTrue(panel.reload.isVisible())
        self.state(claude={"quota": "Current session: 40% used · resets in 3h"})
        panel.reload.click()
        self.idle()
        self.assertEqual(card.meters[0].value.text(), "60%")
        self.assertTrue(card.meters[1].isHidden())
        panel.close()
        self.state(claude={"quota": "Current week (all models): 0% used"})
        panel.due["claude"] = 0
        panel.clock.timeout.emit()
        self.idle()
        self.assertEqual(card.meters[0].value.text(), "100%")
        calls = [r for r in self.calls("claude") if "metadata" in r]
        self.assertEqual(len(calls), 3)
        for call in calls:
            self.assertEqual(call["args"][:2], ["-p", "/usage"])
            self.assertNotEqual(Path(call["cwd"]), self.project)
            self.assertFalse(Path(call["cwd"]).exists())
        self.assertFalse(self.turns())
        self.assertFalse(panel.tokens)

    def test_account_change_during_chat_discards_other_periods_and_rechecks_while_idle(self):
        self.state(claude={"user": "first", "limit_events": [
            {"status": "allowed", "rateLimitType": "seven_day", "utilization": .99}]})
        w = self.launch("claude")
        panel = w.usage
        self.send("Check")
        self.idle()
        old = w.session.journal.accounts["claude"]
        first = panel.tokens["claude"]
        self.assertEqual([row.remaining for row in panel.limits["claude"]], [1])
        with patch.object(w.bus, "submit") as queued:
            w.refresh_provider("claude", force=True)
            stale = queued.call_args.args[0]()
            finish = queued.call_args.args[1]
        self.state(claude={"user": "second", "limit_events": [
            {"status": "allowed", "rateLimitType": "five_hour", "utilization": .02}]})
        self.send("Again")
        self.idle()
        finish(stale, None)
        self.idle()
        self.assertEqual(w.states["claude"].identity, w.session.journal.accounts["claude"])
        # A different chat was still using the old login when this one switched.
        panel.record({"provider": "claude", "usage": {"input": 250}}, {"seven_day": (.99, None)}, old)
        self.assertEqual(panel.limits["claude"], [usage.Limit("5시간", 98, None)])
        self.assertEqual(panel.tokens["claude"], first)
        self.state(claude={"user": "third"})
        panel.sync(force=True)
        self.idle()
        self.assertFalse(panel.limits["claude"])
        self.assertNotIn("claude", panel.tokens)
        self.assertEqual(len(self.turns()), 2)

    def test_claude_event_wins_during_lookup_then_account_change_clears_it(self):
        (self.bin / "claude.version").write_text("2.1.358")
        w = self.launch("claude")
        panel = w.usage
        with patch.object(w.bus, "submit") as job:
            panel.sync(force=True)
            finish = job.call_args.args[1]
            panel.record({"provider": "claude", "usage": {"input": 15}}, {"five_hour": (.4, None)})
            finish((w.states["claude"], [usage.Limit("5시간", 80, None), usage.Limit("주간", 30, None)], None), None)
            self.assertEqual([v.remaining for v in panel.limits["claude"]], [60, 30])
        self.state(claude={"user": "different", "quota": "Current week: 20% used"})
        panel.sync(force=True)
        self.idle()
        self.assertEqual(panel.limits["claude"], [usage.Limit("주간", 80, None)])
        self.assertFalse(panel.claude_events)
        self.assertNotIn("claude", panel.tokens)
        self.state(claude={"auth": "none"})
        panel.sync(force=True)
        self.idle()
        self.assertTrue(panel.cards["claude"].isHidden())
        self.assertEqual(len([r for r in self.calls("claude") if "metadata" in r]), 2)
        self.assertFalse(self.turns())

    def test_open_from_home_and_during_a_run_no_extra_cli_turn(self):
        reset = int(time.time()) + 7200
        self.state(codex={"limits": {"rateLimits": {"primary": {
            "windowDurationMins": 10080, "usedPercent": 20, "resetsAt": reset}}}},
                   agy={"limits": {"command": {"data": {"groups": [{"name": "Gemini Models",
                       "buckets": [{"window": "5h", "remaining_fraction": 0.7}]}]}}}})
        w = self.launch("codex", "claude", "agy")
        panel = w.usage
        self.assertFalse(panel.isVisible())
        self.assertTrue(panel.clock.isActive())
        self.assertEqual(sorted(r["name"] for r in self.calls() if "metadata" in r), ["agy", "codex"])
        calls = self.calls()
        for running in (False, True):
            if running:
                w.append_message({"text": "임시"}, True)
                w.set_state("running")
            try:
                self.assertTrue(w.usage_button.isEnabled())
                self.assertFalse(w.usage_button.icon().isNull())
                panel.reveal()
                QTest.qWait(40)
                self.assertTrue(panel.isVisible())
                self.assertEqual(panel.grab().toImage().pixelColor(20, 24).alpha(), 255)
                corner = panel.mapTo(w, QPoint(1, 1))
                shown = w.grab().toImage().pixelColor(corner)
                panel.hide()
                self.assertEqual(w.grab().toImage().pixelColor(corner), shown)  # nothing but the window behind it
                panel.reveal()
                for card in panel.cards.values():
                    self.assertTrue(panel.rect().contains(card.mapTo(panel, card.rect().bottomRight())))
                weekly = panel.cards["codex"].meters[0]
                self.assertEqual(weekly.value.text(), "80%")
                self.assertEqual(weekly.bar.value(), 800)
                self.assertIn(datetime.fromtimestamp(reset).strftime("%H:%M"), weekly.reset.full)
                self.assertIn("남음", weekly.bar.accessibleName())
                self.assertEqual(panel.cards["agy"].meters[0].value.text(), "70%")
                self.assertTrue(panel.cards["claude"].count.isVisible())
                QTest.keyClick(panel, Qt.Key.Key_Escape)
                self.assertTrue(panel.isHidden())
            finally:
                w.set_state("idle")
        self.assertEqual(self.calls(), calls)
        self.assertFalse(self.turns())

    def test_background_refresh_starts_once_while_hidden_and_drops_late_reply(self):
        w = self.launch("codex")
        panel = w.usage
        self.assertGreater(panel.due["codex"] - time.monotonic(), 290)
        panel.due["codex"] = 0
        with patch.object(w.bus, "submit") as job:
            panel.clock.timeout.emit()
            finish = job.call_args.args[1]
            panel.sync(force=True)
            self.assertEqual(job.call_count, 1)
            panel.forget("codex")
            finish((w.states["codex"], [usage.Limit("5시간", 32, None)], None), None)
            self.assertNotIn("codex", panel.limits)
        self.assertFalse(self.turns())

    def test_past_window_does_not_repoll_and_timeout_retains_one_marked_reading(self):
        w = self.launch("codex")
        panel, stat = w.usage, w.states["codex"]
        with patch.object(w.bus, "submit") as job:
            panel.sync(force=True)
            job.call_args.args[1]((stat, [usage.Limit("주간", 0, int(time.time()) - 4)], None), None)
            self.assertEqual(job.call_count, 1)
            self.assertFalse(panel.pending)
            self.assertEqual(panel.limits["codex"], [])
            panel.limits["codex"] = [usage.Limit("주간", 80, int(time.time()) + 3600)]
            panel.sync(force=True)
            job.call_args.args[1]((stat, None, None), None)
            self.assertIn("이전 조회값", panel.legend.text())
            self.assertIn("80%", panel.cards["codex"].meters[0].value.text())
            self.assertLessEqual(panel.due["codex"] - time.monotonic(), 60)
            panel.sync(force=True)
            job.call_args.args[1](None, "조회 실패")
            self.assertFalse(panel.limits["codex"])
            self.assertIn("이번 실행", panel.cards["codex"].scope.text())

    def test_late_usage_cannot_overwrite_a_newer_catalog_and_rechecks_the_balance(self):
        w = self.launch("codex")
        old = w.states["codex"]
        fresh = replace(old, fingerprint=("different",))
        panel = w.usage
        panel.limits["codex"] = [usage.Limit("주간", 70, None)]
        with patch.object(w.bus, "submit") as job:
            panel.sync(force=True)
            w.states["codex"] = fresh
            job.call_args.args[1]((old, [usage.Limit("주간", 30, None)], None), None)
            self.assertIs(w.states["codex"], fresh)
            self.assertEqual(panel.limits["codex"][0].remaining, 70)
            self.assertEqual(job.call_count, 2)
            job.call_args.args[1]((fresh, [usage.Limit("주간", 65, None)], None), None)
            self.assertEqual(panel.limits["codex"][0].remaining, 65)
            self.assertFalse(panel.pending)

    def test_usage_detects_replaced_cli_before_sharing_models_with_new_chat(self):
        w = self.launch("codex")
        w.usage.tokens["codex"] = 87
        script = self.bin / "codex.py"
        text = script.read_text(encoding="utf-8")
        script.write_text(text.replace("gpt-mid", "gpt-replacement"), encoding="utf-8")
        w.usage.sync(force=True)
        self.idle()
        self.assertIn("gpt-replacement", [m.name for m in w.catalogs["codex"]])
        self.assertEqual(w.usage.tokens["codex"], 87)
        page = w.create_chat(str(self.project))
        w.pages.addWidget(page)
        self.assertEqual(page.session.prepare("Next", {}).stages[0].model, "gpt-replacement")
        self.assertFalse(self.turns())

    def test_unanswered_login_keeps_usage_until_the_account_is_known(self):
        names = ("codex", "claude", "agy")
        w = self.launch(*names)
        panel = w.usage
        for name in names:
            panel.tokens[name] = 129
            panel.limits[name] = [usage.Limit("주간", 80, int(time.time()) + 3600)]
        with patch.object(providers.process, "capture", return_value=(None, "")):
            panel.sync(force=True)
            self.idle()
            for name in names:
                self.assertTrue(w.states[name].unanswered)
                w.refresh_provider(name, force=True)
            self.idle()
        for name in names:
            with self.subTest(name):
                self.assertEqual(panel.tokens.get(name), 129)
                self.assertEqual(panel.limits[name][0].remaining, 80)
        for name in names:
            w.refresh_provider(name, force=True)
        self.idle()
        self.assertEqual(panel.tokens, dict.fromkeys(names, 129))
        self.state(**{name: {"auth": "none"} for name in names})
        panel.sync(force=True)
        self.idle()
        self.assertFalse(panel.tokens)
        self.assertFalse(panel.limits)

    def test_external_account_switch_and_sign_out_clear_old_values(self):
        self.state(codex={"user": "profile-one", "limits": {"rateLimits": {"primary": {"usedPercent": 25}}}})
        w = self.launch("codex")
        panel = w.usage
        panel.tokens["codex"] = 589
        self.assertTrue(panel.limits["codex"])
        self.state(codex={"user": "profile-two"})
        panel.sync(force=True)
        self.idle()
        self.assertNotIn("codex", panel.tokens)
        self.assertFalse(panel.limits["codex"])
        self.state(codex={"auth": "none"})
        panel.sync(force=True)
        self.idle()
        self.assertTrue(panel.cards["codex"].isHidden())
        self.assertIsNone(panel.codex_account)
        self.assertFalse(self.turns())

    def test_quota_groups_follow_changed_model_and_preserve_display_choice(self):
        w = self.launch("agy")
        card = w.usage.cards["agy"]
        rows = [usage.Limit("5시간", 44, None, "Gemini"), usage.Limit("5시간", 17, None, "Claude · GPT")]
        card.refresh(rows[:1], None, False, "gemini", False)
        self.assertTrue(card.choose.isHidden())
        self.assertFalse(card.group_label.isHidden())
        card.refresh(rows, None, False, "claude", True)
        self.assertFalse(card.choose.isHidden())
        self.assertEqual(card.selected, "Claude · GPT")
        self.assertEqual(card.meters[0].value.text(), "17% *")
        card.selected = "Gemini"
        card.refresh(rows, None, False, "claude", False)
        self.assertEqual(card.meters[0].value.text(), "44%")
        self.assertFalse(self.turns())

    def test_claude_event_reaches_usage_and_never_sends_a_usage_prompt(self):
        self.state(claude={"limit_events": [{"rateLimitType": "five_hour", "utilization": 0.21,
                                             "resetsAt": int(time.time()) + 5000}]})
        w = self.launch("claude")
        self.send("답변 요청")
        self.idle()
        self.assertEqual(len(self.turns()), 1)
        self.assertEqual(w.usage.cards["claude"].meters[0].value.text(), "79%")
        self.assertEqual(w.usage.tokens["claude"], 129)
        w.usage.limits["claude"] = [usage.Limit("5시간", 79, int(time.time()) - 5)]
        w.usage.sync()
        self.idle()
        self.assertEqual(w.usage.cards["claude"].count.text(), "129 토큰")
        self.assertEqual(len(self.turns()), 1)
        w.set_service("claude", False)
        self.idle()
        self.assertFalse(w.usage.tokens)
        self.assertFalse(w.usage.limits)

    def test_no_quota_job_for_disconnected_or_disabled_services(self):
        self.state(codex={"auth": "api"}, agy={"auth": "none"})
        w = self.launch("codex", "agy")
        w.usage.sync(force=True)
        self.idle()
        self.assertFalse(any(r.get("metadata") or r.get("prompt") for r in self.calls()))
        self.assertFalse(any(not c.isHidden() for c in w.usage.cards.values()))

    def test_bottom_confirmation_remains_aligned_while_changing_layouts(self):
        w = self.launch()
        for chat, width, side in [(False, 1400, False), (False, 935, True), (True, 935, False), (True, 1460, True)]:
            w.resize(width, 630)
            w.show_chat(chat)
            if w.want_nav != side:
                w.toggle_nav()
            QTest.qWait(50)
            original = w.composer.mapTo(w, QPoint())
            w.show_deletion(273)
            QTest.qWait(50)
            position = w.deletion.mapTo(w, QPoint())
            self.assertEqual(original, w.composer.mapTo(w, QPoint()))
            self.assertEqual(position.x(), original.x())
            self.assertEqual(w.deletion.width(), w.composer.width())
            if chat:  # nothing is free below the input there
                self.assertEqual(position.y() + w.deletion.height(), original.y())
            else:
                self.assertGreaterEqual(position.y(), original.y() + w.composer.height())
                self.assertEqual(position.y() + w.deletion.height(), w.height() - PAD)
            self.assertEqual(w.deletion.message.objectName(), "bad")
            w.deletion.close_button.click()
            self.assertTrue(w.deletion.isHidden())
            self.assertEqual(w.hint.isVisible(), chat)

    def test_fade_restarts_and_cannot_hide_a_persistent_warning(self):
        w = self.launch()
        w.show_deletion(4)
        toast = w.deletion
        self.assertEqual(toast.timer.interval(), 3500)
        toast.timer.start(10)
        self.wait(lambda: 0 < toast.effect.opacity() < 1)
        w.show_deletion(0)
        self.assertEqual(toast.effect.opacity(), 1)
        self.assertIn("대화만", toast.message.text())
        w.tell("삭제할 수 없습니다.")
        toast.timer.start(10)
        self.wait(toast.isHidden)
        self.assertTrue(w.notice.isVisible())
        self.assertFalse(w.hint.isVisible())
        self.assertEqual(w.notice_label.text(), "삭제할 수 없습니다.")
