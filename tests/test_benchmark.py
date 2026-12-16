"""Compact behavioral tests for autodispatch.benchmark and `nexus benchmark` CLI.

Runs strictly offline (no real providers, no network, no git mutations).
"""
from __future__ import annotations

import contextlib
import gc
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from autodispatch import benchmark, cli, gitops, installer  # noqa: E402
from autodispatch.config import CLAUDE_EFFORT, CLAUDE_MODEL, Config  # noqa: E402
from autodispatch.procutil import same_process_alive  # noqa: E402
from autodispatch.store import open_store  # noqa: E402


class BenchmarkTests(unittest.TestCase):
    def setUp(self) -> None:
        # The CLI selects a per-state empty hooks directory. Restore the caller's
        # selection before removing this fixture, even when a test fails.
        self._previous_hooks = gitops._HOOKS_DIR
        self._tmp = tempfile.TemporaryDirectory(prefix="nexus-bench-test-")
        self.tmp_path = Path(self._tmp.name).resolve()
        self.state_root = self.tmp_path / "state"
        self.state_root.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        gitops._HOOKS_DIR = self._previous_hooks
        gc.collect()
        self._tmp.cleanup()

    def _cli(self, *argv: str) -> tuple[int, dict]:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = cli.main(["--state-root", str(self.state_root), *argv])
        gc.collect()
        text = buf.getvalue().strip()
        self.assertTrue(text, f"expected JSON stdout for argv={argv!r}")
        data = json.loads(text)
        self.assertIsInstance(data, dict)
        return code, data

    def test_abc_offline_modes_continuity_quality_and_show(self) -> None:
        code, res = self._cli("benchmark", "run", "--modes", "A,B,C", "--run-id", "abc-ok")
        self.assertEqual(code, 0)
        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], "PASS")
        self.assertEqual(res["execution_mode"], "OFFLINE/SIMULATED")
        self.assertFalse(res["live"])
        self.assertTrue(res["simulated"])
        self.assertIn("OFFLINE/SIMULATED", res["banner"])
        self.assertFalse(res["real_model_savings_claimed"])
        self.assertEqual(res["config"]["model"], CLAUDE_MODEL)
        self.assertEqual(res["config"]["effort"], CLAUDE_EFFORT)

        modes = res["modes"]
        self.assertEqual(set(modes.keys()), {"A", "B", "C"})

        # Separate clean owned directories across modes.
        cwds = {m: modes[m]["cwd"] for m in ("A", "B", "C")}
        self.assertEqual(len(set(cwds.values())), 3)
        for m in ("A", "B", "C"):
            mr = modes[m]
            self.assertTrue(mr["ok"], f"mode {m} failed: {mr.get('continuity')}")
            self.assertEqual(mr["actual_model"], CLAUDE_MODEL)
            self.assertEqual(mr["effort"], CLAUDE_EFFORT)
            self.assertTrue(mr["cli_version"])
            self.assertTrue(mr["continuity"]["passed"])
            self.assertEqual(len(mr["phases"]), 3)
            self.assertEqual(mr["phases"][0]["quality"]["total"], 3)
            self.assertEqual(mr["phases"][1]["quality"]["total"], 5)
            self.assertEqual(mr["phases"][2]["quality"]["total"], 10)
            for p in mr["phases"]:
                self.assertEqual(p["status"], "PASS")
                self.assertTrue(p["worker_gate"]["passed"])
                self.assertTrue(p["quality"]["passed"])
                self.assertEqual(benchmark._norm_path(p["observed_cwd"]), benchmark._norm_path(mr["cwd"]))
            # Re-verify produced dedupe.py directly on disk.
            recheck = benchmark.run_phase_checks(Path(mr["workspace"]), 3)
            self.assertTrue(recheck["passed"])
            # Usage accounting: per-turn summed, missing total stays null, no fake savings across modes.
            us = mr["usage_summary"]
            self.assertEqual(us["accumulation_scope"], "per_turn_only")
            self.assertEqual(us["totals"]["input"], 300)
            self.assertEqual(us["totals"]["output"], 120)
            self.assertEqual(us["totals"]["cache_read"], 75)
            self.assertEqual(us["totals"]["reasoning"], 30)
            self.assertIsNone(us["totals"]["total"])
            self.assertIsNone(us["subscription_percent_conversion"])

        # Mode A: 3 fresh processes, 0 resumes, 3 distinct sessions.
        ma = modes["A"]
        self.assertEqual(ma["starts"], 3)
        self.assertEqual(ma["resumes"], 0)
        self.assertEqual(ma["distinct_process_count"], 3)
        self.assertEqual(ma["distinct_session_count"], 3)

        # Mode B: 3 fresh processes, 2 resumes, 1 identical observed session.
        mb = modes["B"]
        self.assertEqual(mb["starts"], 3)
        self.assertEqual(mb["resumes"], 2)
        self.assertEqual(mb["distinct_process_count"], 3)
        self.assertEqual(mb["distinct_session_count"], 1)
        b_sid = mb["phases"][0]["observed_session_id"]
        self.assertTrue(b_sid)
        self.assertEqual(mb["phases"][1]["requested_resume_session_id"], b_sid)
        self.assertEqual(mb["phases"][2]["requested_resume_session_id"], b_sid)
        self.assertEqual(mb["phases"][1]["observed_session_id"], b_sid)
        self.assertEqual(mb["phases"][2]["observed_session_id"], b_sid)

        # Mode C: 1 live process, 0 resumes, 1 identical PID/identity/session across all 3 phases.
        mc = modes["C"]
        self.assertEqual(mc["starts"], 1)
        self.assertEqual(mc["resumes"], 0)
        self.assertEqual(mc["distinct_process_count"], 1)
        self.assertEqual(mc["distinct_session_count"], 1)
        self.assertFalse(mc["phases"][0]["reused_live_process"])
        self.assertTrue(mc["phases"][1]["reused_live_process"])
        self.assertTrue(mc["phases"][2]["reused_live_process"])
        self.assertEqual(mc["phases"][0]["pid"], mc["phases"][1]["pid"])
        self.assertEqual(mc["phases"][1]["pid"], mc["phases"][2]["pid"])
        self.assertFalse(same_process_alive(mc["phases"][0]["pid"], mc["phases"][0]["proc_identity"]))

        # Stored report persisted beneath state_root/benchmarks and readable via `show`.
        report_file = self.state_root / "benchmarks" / "abc-ok" / "report.json"
        self.assertTrue(report_file.is_file())
        sc, shown = self._cli("benchmark", "show", "--run-id", "abc-ok")
        self.assertEqual(sc, 0)
        self.assertTrue(shown["ok"])
        self.assertEqual(shown["report"]["run_id"], "abc-ok")
        self.assertEqual(shown["report"]["modes"]["C"]["starts"], 1)

        lc, listed = self._cli("benchmark", "show")
        self.assertEqual(lc, 0)
        self.assertIn("abc-ok", [r["run_id"] for r in listed["runs"]])

    def test_quality_failure_halts_dependent_phases_and_preserves_report(self) -> None:
        with benchmark._testing_offline_scenario("bad_quality", fail_phase=2):
            code, res = self._cli("benchmark", "run", "--modes", "C", "--run-id", "fail-q2")
        self.assertEqual(code, 1)
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], "FAILED")
        mc = res["modes"]["C"]
        self.assertEqual(mc["phases"][0]["status"], "PASS")
        self.assertEqual(mc["phases"][1]["status"], "FAILED")
        self.assertTrue(mc["phases"][1]["worker_gate"]["passed"])
        self.assertFalse(mc["phases"][1]["quality"]["passed"])
        self.assertEqual(mc["phases"][2]["status"], "SKIPPED")

        sc, shown = self._cli("benchmark", "show", "--run-id", "fail-q2")
        self.assertEqual(sc, 0)
        self.assertFalse(shown["report"]["ok"])
        self.assertEqual(shown["report"]["modes"]["C"]["phases"][2]["status"], "SKIPPED")

    def test_timeout_and_bad_model_preserve_unknown_and_never_invent_success(self) -> None:
        with benchmark._testing_offline_scenario("hang_after_ack", fail_phase=1):
            code, res = self._cli(
                "benchmark", "run", "--modes", "A", "--run-id", "timeout-p1",
                "--turn-timeout", "1.5",
            )
        self.assertEqual(code, 1)
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], "OUTCOME_UNKNOWN")
        p1 = res["modes"]["A"]["phases"][0]
        self.assertEqual(p1["status"], "OUTCOME_UNKNOWN")
        self.assertEqual(p1["worker_gate"]["gate"], "FAIL_TIMEOUT")
        self.assertTrue(p1["worker_gate"]["acked"])
        self.assertEqual(res["modes"]["A"]["phases"][1]["status"], "SKIPPED")
        self.assertEqual(res["modes"]["A"]["phases"][2]["status"], "SKIPPED")
        self.assertFalse(same_process_alive(p1["pid"], p1["proc_identity"]))

        sc, shown = self._cli("benchmark", "show", "--run-id", "timeout-p1")
        self.assertEqual(sc, 0)
        self.assertEqual(shown["report"]["status"], "OUTCOME_UNKNOWN")

        with benchmark._testing_offline_scenario("bad_model", fail_phase=1):
            code2, res2 = self._cli("benchmark", "run", "--modes", "A", "--run-id", "bad-model")
        self.assertEqual(code2, 1)
        self.assertFalse(res2["ok"])
        mp1 = res2["modes"]["A"]["phases"][0]
        self.assertFalse(mp1["worker_gate"]["passed"])
        self.assertEqual(mp1["worker_gate"]["gate"], "FAIL_INIT")
        self.assertFalse(mp1["worker_gate"]["init_verified"])
        self.assertEqual(res2["modes"]["A"]["phases"][1]["status"], "SKIPPED")

    def test_usage_summary_does_not_double_sum_cumulative_or_fabricate_total(self) -> None:
        phase_records = [
            [
                {
                    "provider": "agy",
                    "scope": "session_cumulative",
                    "model": "gemini-4-neon-xhigh",
                    "normalized": {"input": 100, "output": 20, "cache_read": 50, "cache_write": None, "reasoning": 10, "total": 120},
                },
                {
                    "provider": "agy",
                    "scope": "turn_derived",
                    "model": "gemini-4-neon-xhigh",
                    "normalized": {"input": 100, "output": 20, "cache_read": 50, "cache_write": None, "reasoning": 10, "total": None},
                },
            ],
            [
                {
                    "provider": "agy",
                    "scope": "session_cumulative",
                    "model": "gemini-4-neon-xhigh",
                    "normalized": {"input": 250, "output": 60, "cache_read": 90, "cache_write": None, "reasoning": 25, "total": 310},
                },
                {
                    "provider": "agy",
                    "scope": "turn_derived",
                    "model": "gemini-4-neon-xhigh",
                    "normalized": {"input": 150, "output": 40, "cache_read": 40, "cache_write": None, "reasoning": 15, "total": None},
                },
            ],
        ]
        summary = benchmark.summarize_usage(phase_records)
        self.assertEqual(summary["accumulation_scope"], "per_turn_only")
        self.assertEqual(summary["excluded_from_sum_scopes"], ["session_cumulative"])
        self.assertEqual(summary["totals"]["input"], 250)
        self.assertEqual(summary["totals"]["output"], 60)
        self.assertEqual(summary["totals"]["cache_read"], 90)
        self.assertEqual(summary["totals"]["reasoning"], 25)
        self.assertIsNone(summary["totals"]["cache_write"])
        self.assertIsNone(summary["totals"]["total"])
        self.assertIsNone(summary["subscription_percent_conversion"])

        unverified = benchmark.summarize_usage([[{
            "provider": "claude",
            "scope": "unverified",
            "model": CLAUDE_MODEL,
            "normalized": {"input": 99, "output": 11, "cache_read": None, "cache_write": None, "reasoning": None, "total": None},
        }]])
        self.assertEqual(unverified["accumulation_scope"], "not_summable")
        self.assertIsNone(unverified["totals"]["input"])
        self.assertEqual(unverified["excluded_from_sum_scopes"], ["unverified"])

    def test_safe_show_paths_and_live_guards(self) -> None:
        (self.state_root / "outside.json").write_text('{"secret": true}\n', encoding="utf-8")
        for bad_id in ("../outside", "..\\outside", "a/b", "a..b", ".hidden", "CON", ""):
            code, res = self._cli("benchmark", "show", f"--run-id={bad_id}")
            self.assertEqual(code, 1, f"expected failure for bad_id={bad_id!r}")
            self.assertFalse(res["ok"])
            self.assertEqual(res["error"], "INVALID_RUN_ID")
            self.assertNotIn("secret", json.dumps(res))

        code_dash, res_dash = self._cli("benchmark", "show", "--run-id=-leading")
        self.assertEqual(code_dash, 1)
        self.assertEqual(res_dash["error"], "INVALID_RUN_ID")

        code_miss, res_miss = self._cli("benchmark", "show", "--run-id", "does-not-exist")
        self.assertEqual(code_miss, 1)
        self.assertEqual(res_miss["error"], "REPORT_NOT_FOUND")

        code_esc, res_esc = self._cli("benchmark", "run", "--run-id", "../escape")
        self.assertEqual(code_esc, 1)
        self.assertEqual(res_esc["error"], "INVALID_RUN_ID")

        # Non-live refuses real provider binary override without explicit --live.
        code_real, res_real = self._cli("benchmark", "run", "--claude-exe", "claude")
        self.assertEqual(code_real, 1)
        self.assertEqual(res_real["error"], "LIVE_FLAG_REQUIRED")

        # --live requires preflight qualification before spawning anything.
        code_live, res_live = self._cli("benchmark", "run", "--live", "--modes", "A", "--run-id", "live-blocked")
        self.assertEqual(code_live, 1)
        self.assertFalse(res_live["ok"])
        self.assertEqual(res_live["status"], "BLOCKED")
        self.assertEqual(res_live["error"], "PREFLIGHT_REQUIRED")

    def test_recovery_graceful_vs_forced_and_live_unsupported(self) -> None:
        gc_code, graceful = self._cli("benchmark", "recovery", "--kind", "graceful", "--run-id", "rec-graceful")
        self.assertEqual(gc_code, 0)
        self.assertTrue(graceful["ok"])
        self.assertEqual(graceful["termination_kind"], "graceful")
        self.assertEqual(graceful["turn"]["status"], "COMPLETED")
        self.assertEqual(graceful["worker"]["exit_code"], 0)
        self.assertIn("exited gracefully", graceful["worker"]["stop_steps"])
        self.assertFalse(graceful["worker"]["alive_after_stop"])
        self.assertFalse(graceful["outcome_unknown"])
        self.assertFalse(graceful["reconciliation_required"])
        self.assertFalse(graceful["automatic_replay_attempted"])

        fc_code, forced = self._cli("benchmark", "recovery", "--kind", "forced", "--run-id", "rec-forced")
        self.assertEqual(fc_code, 0)
        self.assertTrue(forced["ok"])
        self.assertEqual(forced["termination_kind"], "forced")
        self.assertEqual(forced["turn"]["status"], "OUTCOME_UNKNOWN")
        self.assertEqual(forced["turn"]["gate"], "FAIL_EOF")
        self.assertTrue(forced["turn"]["acked"])
        self.assertTrue(forced["turn"]["partial_side_effect_observed"])
        self.assertFalse(forced["worker"]["alive_after_kill"])
        self.assertEqual(forced["worker"]["turns_sent"], 1)
        self.assertTrue(forced["outcome_unknown"])
        self.assertTrue(forced["reconciliation_required"])
        self.assertFalse(forced["automatic_replay_attempted"])
        self.assertIsNone(forced["reconciliation"]["before_reconciled_as"])
        self.assertEqual(forced["reconciliation"]["after_reconciled_as"], "abandoned")

        lv_code, lv = self._cli("benchmark", "recovery", "--kind", "forced", "--live", "--run-id", "rec-live")
        self.assertEqual(lv_code, 1)
        self.assertFalse(lv["ok"])
        self.assertEqual(lv["status"], "UNSUPPORTED")
        self.assertEqual(lv["error"], "UNSUPPORTED")
        self.assertTrue(lv.get("next_step"))

    def test_support_offline_lifecycle_provenance_and_live_unsupported(self) -> None:
        code, res = self._cli("benchmark", "support", "--run-id", "sup-ok")
        self.assertEqual(code, 0)
        self.assertTrue(res["ok"])
        self.assertEqual(res["execution_mode"], "OFFLINE/SIMULATED")
        self.assertFalse(res["live_mcp_end_to_end"])
        self.assertEqual(res["transitions"], ["PENDING", "CLAIMED", "FULFILLED"])
        self.assertTrue(res["provenance_guard_enforced"])
        self.assertEqual(res["provenance_guard_error"], "ASSET_PROVENANCE_REQUIRED")
        self.assertEqual(res["open_before_fulfill"], 1)
        self.assertEqual(res["open_after_fulfill"], 0)
        self.assertEqual(res["provenance"]["source"], "offline-benchmark-fixture")
        self.assertEqual(res["provenance"]["license"], "CC0-1.0")
        asset = res["provenance"]["asset"]
        self.assertEqual(asset["format"], "png")
        self.assertEqual(asset["width"], 1)
        self.assertEqual(asset["height"], 1)
        self.assertTrue(asset["alpha"])
        self.assertTrue(asset["sha256"])

        # Main state_root database remains unpolluted by benchmark synthetic tasks/support rows.
        store = open_store(self.state_root)
        try:
            self.assertEqual(store.q("SELECT task_id FROM tasks"), [])
            self.assertEqual(store.q("SELECT request_id FROM support_requests"), [])
        finally:
            store.close()

        lv_code, lv = self._cli("benchmark", "support", "--live", "--run-id", "sup-live")
        self.assertEqual(lv_code, 1)
        self.assertFalse(lv["ok"])
        self.assertEqual(lv["status"], "UNSUPPORTED")
        self.assertEqual(lv["error"], "UNSUPPORTED")
        self.assertFalse(lv["live_mcp_end_to_end"])
        self.assertTrue(lv.get("next_step"))

    def test_direct_run_cli_and_installer_allowlist(self) -> None:
        cfg = Config.load(self.state_root)
        store = open_store(self.state_root)
        try:
            ctx = SimpleNamespace(state_root=self.state_root, cfg=cfg, store=store)
            out = benchmark.run_cli(ctx, SimpleNamespace(action="show", run_id=None))
            self.assertTrue(out["ok"])
            self.assertEqual(out["runs"], [])
        finally:
            store.close()

        payload = installer.collect_payload(installer.detect_source_layout(REPO_ROOT))
        self.assertIn("scripts/runtime/autodispatch/benchmark.py", payload)

    def test_non_live_rejects_wrapper_overrides_before_launch_in_run_and_recovery(self) -> None:
        sentinel = self.tmp_path / "canary_launched.txt"
        canary = self.tmp_path / "canary_wrapper.py"
        canary.write_text(
            f"from pathlib import Path\nPath({str(sentinel)!r}).write_text('RAN', encoding='utf-8')\n",
            encoding="utf-8",
        )

        cases = [
            ("wrap-run-cmd", ("benchmark", "run", "--modes", "A", "--run-id", "wrap-run-cmd", "--claude-exe", "cmd.exe", "/c", "claude")),
            ("wrap-run-node", ("benchmark", "run", "--modes", "A", "--run-id", "wrap-run-node", "--claude-exe", "node", "real-cli.js")),
            ("wrap-run-canary", ("benchmark", "run", "--modes", "A", "--run-id", "wrap-run-canary", "--claude-exe", sys.executable, str(canary))),
            ("wrap-rec-g-cmd", ("benchmark", "recovery", "--kind", "graceful", "--run-id", "wrap-rec-g-cmd", "--claude-exe", "cmd.exe", "/c", "claude")),
            ("wrap-rec-f-node", ("benchmark", "recovery", "--kind", "forced", "--run-id", "wrap-rec-f-node", "--claude-exe", "node", "real-cli.js")),
            ("wrap-rec-f-canary", ("benchmark", "recovery", "--kind", "forced", "--run-id", "wrap-rec-f-canary", "--claude-exe", sys.executable, str(canary))),
        ]
        for run_id, argv in cases:
            code, res = self._cli(*argv)
            self.assertEqual(code, 1, f"expected nonzero exit for {run_id}")
            self.assertFalse(res["ok"])
            self.assertEqual(res["status"], "BLOCKED")
            self.assertEqual(res["error"], "LIVE_FLAG_REQUIRED")
            self.assertFalse(res["launched"])
            self.assertFalse(res["live"])
            self.assertEqual(res["evidence"]["launched"], False)
            self.assertTrue(Path(res["report_path"]).is_file())
            sc, shown = self._cli("benchmark", "show", "--run-id", run_id)
            self.assertEqual(sc, 0)
            self.assertEqual(shown["report"]["error"], "LIVE_FLAG_REQUIRED")
            self.assertFalse(shown["report"]["launched"])

        self.assertFalse(sentinel.exists(), "override wrapper must never launch in non-live mode")

        # Explicit --live override still enforces preflight before launching anything.
        lv_code, lv_res = self._cli(
            "benchmark", "run", "--live", "--modes", "A", "--run-id", "live-override-preflight",
            "--claude-exe", sys.executable, str(canary),
        )
        self.assertEqual(lv_code, 1)
        self.assertFalse(lv_res["ok"])
        self.assertEqual(lv_res["status"], "BLOCKED")
        self.assertEqual(lv_res["error"], "PREFLIGHT_REQUIRED")
        self.assertFalse(sentinel.exists(), "live override must not launch before preflight passes")


if __name__ == "__main__":
    unittest.main()
