"""Offline protocol integration tests for provider events and active Claude additions."""
from __future__ import annotations

import json
import unittest

from autodispatch.adapters import agy, claude
from autodispatch.adapters.base import LaunchSpec
from autodispatch.worker import PersistentWorker, WorkerBusy, WorkerDead


class _FakeStdin:
    def __init__(self) -> None:
        self.writes: list[bytes] = []
        self.flushed = 0

    def write(self, data: bytes) -> int:
        self.writes.append(data)
        return len(data)

    def flush(self) -> None:
        self.flushed += 1


class _FakeProc:
    def __init__(self) -> None:
        self.stdin = _FakeStdin()


class _FakeOwned:
    def __init__(self) -> None:
        self.pid = 4242
        self.identity = "fake-owned-4242"
        self.proc = _FakeProc()
        self.terminated = 0
        self._alive = True

    def alive(self) -> bool:
        return self._alive

    def terminate_tree(self) -> str:
        self.terminated += 1
        self._alive = False
        return "terminated"


def _make_worker(*, malformed_limit: int = 200, resume_session_id: str | None = None):
    spec = LaunchSpec(
        exe=["agy"],
        cwd="C:/fixture",
        model="gemini-4-neon-xhigh",
        effort="xhigh",
        resume_session_id=resume_session_id,
    )
    w = PersistentWorker("w-test", "agy", spec, "C:/fixture/logs", malformed_limit=malformed_limit)
    owned = _FakeOwned()
    w.owned = owned
    return w, owned


def _feed(w: PersistentWorker, obj_or_line: dict | str) -> None:
    line = obj_or_line if isinstance(obj_or_line, str) else json.dumps(obj_or_line)
    w._handle(w.adapter.parse_line(line), line)


def _valid_init(conv_id: str = "conv-1") -> dict:
    return {
        "event": "init",
        "conversation_id": conv_id,
        "init": {
            "model": "gemini-4-neon-xhigh",
            "cwd": "C:/fixture",
            "tools": [],
            "permission_mode": "request-review",
        },
    }


def _ack_step(conv_id: str = "conv-1") -> dict:
    return {
        "event": "step_update",
        "step_update": {
            "conversation_id": conv_id,
            "step_index": 0,
            "state": "DONE",
            "step_type": "user_input",
        },
    }


def _success_result(conv_id: str = "conv-1", response: str = "done") -> dict:
    return {
        "event": "result",
        "result": {
            "conversation_id": conv_id,
            "status": "SUCCESS",
            "response": response,
            "duration_seconds": 1.2,
            "num_turns": 1,
            "usage": {
                "input_tokens": 100,
                "output_tokens": 20,
                "thinking_tokens": 10,
                "cache_read_tokens": 50,
                "total_tokens": 120,
            },
        },
    }


class TestWorkerProtocolFailClosed(unittest.TestCase):
    def test_valid_init_ack_and_success_regression(self) -> None:
        w, owned = _make_worker()
        _feed(w, _valid_init("conv-1"))
        self.assertTrue(w.init_verified)
        self.assertIsNone(w.invalid_reason)
        self.assertEqual(len(w.init_problems), 1)
        self.assertTrue(w.init_problems[0].startswith("UNVERIFIED_EFFORT"))

        h1 = w.send("first turn", "t1")
        _feed(w, "non-json diagnostic noise")
        _feed(w, "[1, 2, 3]")
        _feed(
            w,
            {
                "event": "step_update",
                "step_update": {
                    "conversation_id": "conv-1",
                    "step_index": 1,
                    "state": "ERROR",
                    "step_type": "tool",
                    "tool_name": "read_file",
                    "tool_info": {
                        "name": "read_file",
                        "parameters": {"Path": "missing.py"},
                        "error": {"type": "TOOL_ERROR", "message": "file does not exist"},
                    },
                },
            },
        )
        _feed(w, _ack_step("conv-1"))
        _feed(w, _success_result("conv-1", "done"))

        self.assertIsNotNone(h1.outcome)
        self.assertEqual(h1.outcome.status, "COMPLETED")
        self.assertEqual(h1.outcome.gate, "PASS")
        self.assertTrue(h1.outcome.acked)
        self.assertEqual(h1.outcome.session_id, "conv-1")
        self.assertEqual(h1.outcome.result.text, "done")
        self.assertEqual(w.malformed, 2)
        self.assertEqual(owned.terminated, 0)

        h2 = w.send("second turn", "t2")
        self.assertIs(w.current, h2)

    def test_valid_init_session_conflict_step_then_success_fails_closed(self) -> None:
        w, owned = _make_worker()
        _feed(w, _valid_init("conv-1"))
        h = w.send("do work", "t1")

        _feed(
            w,
            {
                "event": "step_update",
                "conversation_id": "conv-1",
                "step_update": {
                    "conversation_id": "conv-2",
                    "step_index": 1,
                    "state": "DONE",
                    "step_type": "user_input",
                },
            },
        )
        _feed(w, _success_result("conv-1", "should never pass"))

        self.assertIsNotNone(h.outcome)
        self.assertEqual(h.outcome.status, "OUTCOME_UNKNOWN")
        self.assertEqual(h.outcome.gate, "FAIL_INIT")
        self.assertIn("conflicting conversation_id", h.outcome.error or "")
        self.assertEqual(owned.terminated, 1)
        self.assertEqual(w.invalid_gate, "FAIL_INIT")
        self.assertIsNotNone(w.invalid_reason)
        self.assertFalse(w.init_verified)

        owned._alive = True
        with self.assertRaises(WorkerDead):
            w.send("follow-up", "t2")

    def test_missing_init_before_success_result_fails_closed(self) -> None:
        w, owned = _make_worker()
        h = w.send("do work", "t1")
        _feed(w, _ack_step("conv-1"))
        _feed(w, _success_result("conv-1", "unverified pass"))

        self.assertIsNotNone(h.outcome)
        self.assertEqual(h.outcome.status, "OUTCOME_UNKNOWN")
        self.assertEqual(h.outcome.gate, "FAIL_INIT")
        self.assertIn("UNVERIFIED_INIT", h.outcome.error or "")
        self.assertEqual(owned.terminated, 1)
        self.assertEqual(w.invalid_gate, "FAIL_INIT")
        self.assertIsNotNone(w.invalid_reason)
        self.assertFalse(w.init_verified)

        with self.assertRaises(WorkerDead):
            w.send("follow-up", "t2")

    def test_malformed_init_before_turn_terminates_and_blocks_send(self) -> None:
        w, owned = _make_worker()
        _feed(w, {"event": "init", "init": "not-an-object"})

        self.assertEqual(owned.terminated, 1)
        self.assertEqual(w.invalid_gate, "FAIL_INIT")
        self.assertIn("malformed init payload", w.invalid_reason or "")
        self.assertFalse(w.init_verified)
        self.assertEqual(w.malformed, 0)

        _feed(w, _valid_init("conv-1"))
        _feed(w, _success_result("conv-1"))
        self.assertFalse(w.init_verified)
        self.assertIsNotNone(w.invalid_reason)

        owned._alive = True
        with self.assertRaises(WorkerDead):
            w.send("blocked turn", "t1")
        self.assertEqual(owned.proc.stdin.writes, [])

    def test_malformed_init_during_turn_aborts_unknown_and_ignores_later_success(self) -> None:
        w, owned = _make_worker()
        h = w.send("do work", "t1")
        _feed(w, {"event": "init", "init": "not-an-object"})
        _feed(w, _valid_init("conv-1"))
        _feed(w, _success_result("conv-1"))

        self.assertIsNotNone(h.outcome)
        self.assertEqual(h.outcome.status, "OUTCOME_UNKNOWN")
        self.assertEqual(h.outcome.gate, "FAIL_INIT")
        self.assertEqual(owned.terminated, 1)
        self.assertFalse(w.init_verified)
        self.assertIsNotNone(w.invalid_reason)

        with self.assertRaises(WorkerDead):
            w.send("follow-up", "t2")

    def test_conflicting_init_before_turn_and_conflicting_result_during_turn(self) -> None:
        w_pre, owned_pre = _make_worker()
        _feed(
            w_pre,
            {
                "event": "init",
                "conversation_id": "conv-1",
                "init": {
                    "conversation_id": "conv-2",
                    "model": "gemini-4-neon-xhigh",
                    "permission_mode": "request-review",
                },
            },
        )
        self.assertEqual(owned_pre.terminated, 1)
        self.assertEqual(w_pre.invalid_gate, "FAIL_INIT")
        self.assertFalse(w_pre.init_verified)
        with self.assertRaises(WorkerDead):
            w_pre.send("blocked", "t1")

        w_mid, owned_mid = _make_worker()
        _feed(w_mid, _valid_init("conv-1"))
        h = w_mid.send("work", "t1")
        _feed(
            w_mid,
            {
                "event": "result",
                "conversation_id": "conv-1",
                "result": {
                    "conversation_id": "conv-2",
                    "status": "SUCCESS",
                    "response": "spoofed",
                },
            },
        )
        self.assertIsNotNone(h.outcome)
        self.assertEqual(h.outcome.status, "OUTCOME_UNKNOWN")
        self.assertEqual(h.outcome.gate, "FAIL_INIT")
        self.assertEqual(owned_mid.terminated, 1)
        self.assertIsNotNone(w_mid.invalid_reason)
        with self.assertRaises(WorkerDead):
            w_mid.send("follow-up", "t2")

    def test_cross_event_session_mismatch_before_and_during_turn(self) -> None:
        w_pre, owned_pre = _make_worker()
        _feed(w_pre, _valid_init("conv-1"))
        _feed(w_pre, _ack_step("conv-2"))
        self.assertEqual(owned_pre.terminated, 1)
        self.assertEqual(w_pre.invalid_gate, "FAIL_INIT")
        self.assertIn("SESSION_MISMATCH", w_pre.invalid_reason or "")
        with self.assertRaises(WorkerDead):
            w_pre.send("blocked", "t1")

        w_mid, owned_mid = _make_worker()
        _feed(w_mid, _valid_init("conv-1"))
        h = w_mid.send("work", "t1")
        _feed(w_mid, _ack_step("conv-2"))
        _feed(w_mid, _success_result("conv-1"))
        self.assertIsNotNone(h.outcome)
        self.assertEqual(h.outcome.status, "OUTCOME_UNKNOWN")
        self.assertEqual(h.outcome.gate, "FAIL_INIT")
        self.assertEqual(owned_mid.terminated, 1)
        with self.assertRaises(WorkerDead):
            w_mid.send("follow-up", "t2")

    def test_ordinary_malformed_noise_bounded_tolerance(self) -> None:
        w, owned = _make_worker(malformed_limit=2)
        _feed(w, _valid_init("conv-1"))
        h = w.send("work", "t1")
        _feed(w, "noise 1")
        _feed(w, "noise 2")
        self.assertEqual(w.malformed, 2)
        self.assertEqual(owned.terminated, 0)
        self.assertIsNone(w.invalid_reason)

        _feed(w, "noise 3")
        self.assertIsNotNone(h.outcome)
        self.assertEqual(h.outcome.status, "OUTCOME_UNKNOWN")
        self.assertEqual(h.outcome.gate, "FAIL_MALFORMED")
        self.assertEqual(owned.terminated, 1)
        with self.assertRaises(WorkerDead):
            w.send("follow-up", "t2")


def _claude_worker():
    spec = LaunchSpec(exe=["claude"], cwd="C:/fixture", model="claude-opus-5-5", effort="high",
                      new_session_id="session-1")
    worker = PersistentWorker("w-claude", "claude", spec, "C:/fixture/logs")
    owned = _FakeOwned()
    worker.owned = owned
    _feed(worker, {"type": "system", "subtype": "init", "session_id": "session-1",
                   "model": spec.model, "cwd": spec.cwd, "apiKeySource": "none",
                   "permissionMode": "acceptEdits", "tools": []})
    return worker, owned


def _claude_result(number, ids=None, **overrides):
    result = {"type": "result", "subtype": "success", "is_error": False,
              "uuid": f"result-{number}", "session_id": "session-1", "result": f"response {number}",
              "model_usage_since_last_result": {"claude-opus-5-5": {"inputTokens": number,
                                                                     "outputTokens": number * 10}}}
    if ids is not None:
        result["user_message_uuids"] = ids
    result.update(overrides)
    return result


class TestClaudeActiveAdditions(unittest.TestCase):
    def test_failure_and_visibility_guards_stay_in_the_stable_prefix(self):
        from autodispatch import prompts

        prefix = prompts.THIN_CLAUDE_SYSTEM
        self.assertLess(len(prefix), 2234)
        for rule in ("If prerequisites fail, skip dependent waits", "reuse valid results",
                     "Block stale exports until reads recover", "visual viewport", "Preserve exit codes"):
            self.assertIn(rule, prefix)
        request = "  새 요청\r\nKeep all user text.\n"
        followup = prompts.thin_claude_turn({"worktree": "."}, request, False, tools=["PowerShell", "Write"])
        self.assertEqual(followup.partition("\n\n")[2], request)
        self.assertNotIn("prerequisites", followup)

    def test_limit_requires_a_live_producer_and_effective_head_option(self):
        for suffix in ("Select-Object -Skip 10 -First 30", "Select-Object -First 30 > out.txt",
                       "Select-Object -First 30 # trim", "Select -f 30", "Select -Head:3",
                       "Select -First 2 -Wait:$false", "\n Select-Object -First 1",
                       "Select -First $n", 'Select -First "8"'):
            with self.subTest(suffix=suffix):
                self.assertTrue(claude._limits_producer("node --test | " + suffix))
        for command in ("Get-ChildItem | Select-Object -First 10", "git log --oneline | Select -First 5",
                        "Get-Content checks.log | Select -First 10", "node --test | Select -Last 30",
                        "$files = Get-ChildItem | Select -First 3", "$recent = git log | Select -First 3",
                        "& git log | Select -First 2", "git -C . log | Select -First 2",
                        "(git log) | Select -First 2", "(node --test) | Select -First 3",
                        "$log = node --test; $log | Select -First 2",
                        "node --test | Select -First 30 -Wait", "node --test | Select -Wait -First 5",
                        "Write-Output 'pytest | Select -First 3'", "node --test # | Select -First 1"):
            with self.subTest(command=command):
                self.assertFalse(claude._limits_producer(command))
        self.assertTrue(claude._limits_producer("git log | select -First 1; pytest | select -First 2"))

    def test_early_powershell_limit_is_a_per_turn_advisory(self):
        w, _ = _claude_worker()

        def emit_tool(command, name="PowerShell"):
            _feed(w, {"type": "assistant", "message": {"content": [
                {"type": "tool_use", "name": name, "input": {"command": command}}]}})

        first = w.send("first", "turn-1", msg_uuid="input-1")
        w.append_message("addition", "turn-1", "input-2")
        emit_tool("node --test private-file.js 2>&1 | Select-Object -First 110")
        _feed(w, _claude_result(1, ["input-1"]))
        self.assertFalse(first.done.is_set())
        _feed(w, _claude_result(2, ["input-2"]))
        self.assertTrue(first.outcome.result.meta["powershell_early_limit"])
        self.assertNotIn("private-file", json.dumps(first.outcome.to_dict()))
        self.assertEqual(first.outcome.gate, "PASS")

        second = w.send("second", "turn-2", msg_uuid="input-3")
        emit_tool("node --test | Select-Object -Last 30; exit $LASTEXITCODE")
        emit_tool("node --test | Select-Object -First 10 -Wait")
        emit_tool("node --test | Select-Object -First 10", "Read")
        _feed(w, _claude_result(3, ["input-3"]))
        self.assertNotIn("powershell_early_limit", second.outcome.result.meta)

    def test_check_exit_advisory_pairs_shell_ids_and_forgets_prior_turns(self):
        w, _ = _claude_worker()
        first = w.send("first", "turn-1", msg_uuid="input-1")

        def shell(uid, name, cmd, answer, *, reported=False, result_id=None):
            _feed(w, {"type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": uid, "name": name, "input": {"command": cmd}}]}})
            _feed(w, {"type": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": result_id or uid, "content": answer, "is_error": reported}]}})

        masked = 'node tests/checkout.js | tee out.log; echo "exit $?"; date'
        shell("a", "Bash", masked, "exit 0")
        shell("b", "Read", masked, "exit 1")
        shell("c", "Bash", masked, "exit 1", reported=True)
        shell("d", "Bash", "cat test.log", "exit 1")
        shell("e", "Bash", masked, "exit 1", result_id="not-e")
        shell("f", "Bash", masked, "expected exit 1")
        shell("g", "PowerShell", "node tests/run.js; echo $LASTEXITCODE; Get-Date", "7")
        _feed(w, _claude_result(1, ["input-1"]))
        self.assertNotIn("masked_check_exit", first.outcome.result.meta)
        second = w.send("next", "turn-2", msg_uuid="input-2")
        shell("h", "Bash", masked, "private-output\n18/20\nexit 1\nother")
        _feed(w, _claude_result(2, ["input-2"]))
        self.assertTrue(second.outcome.result.meta["masked_check_exit"])
        self.assertEqual(second.outcome.gate, "PASS")
        self.assertNotIn("private-output", json.dumps(second.outcome.to_dict()))
        third = w.send("next", "turn-3", msg_uuid="input-3")
        shell("i", "PowerShell", 'node test.js; Write-Output "exit $LASTEXITCODE"; Get-Date',
              [{"type": "text", "text": "exit -2\r\n"}])
        _feed(w, _claude_result(3, ["input-3"]))
        self.assertTrue(third.outcome.result.meta["masked_check_exit"])

    def test_bash_pipeline_receipts_only_count_a_real_hidden_producer_failure(self):
        w, _ = _claude_worker()

        def attempt(i, expression, output, *, name="Bash", reported=False):
            uid = f"check-{i}"
            handle = w.send("check", f"turn-{i}", msg_uuid=f"input-{i}")
            command = 'set -o pipefail && node check.js | tee file.log | tail -10; echo "exit=' + expression + '"'
            _feed(w, {"type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": uid, "name": name, "input": {"command": command}}]}})
            _feed(w, {"type": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": uid, "content": output, "is_error": reported}]}})
            _feed(w, _claude_result(i, [f"input-{i}"]))
            self.assertEqual(handle.outcome.gate, "PASS")
            return handle.outcome.result.meta.get("masked_check_exit", False)

        token = "${PIPESTATUS[0]}"
        self.assertFalse(attempt(1, token, "exit=0"))
        self.assertFalse(attempt(2, token, "exit=1", reported=True))
        self.assertFalse(attempt(3, token, "exit=1", name="PowerShell"))
        self.assertFalse(attempt(4, "\\" + token, "exit=1"))
        self.assertFalse(attempt(5, "${PIPESTATUS[1]}", "exit=7"))
        self.assertFalse(attempt(6, token, "example: exit=1"))
        self.assertTrue(attempt(7, token, "error\r\nexit=7\r\n"))
        self.assertFalse(attempt(8, token, "exit=0"))

    def test_legacy_single_input_without_correlation_still_finishes(self):
        w, owned = _claude_worker()
        h = w.send("original", "turn-1", msg_uuid="input-1")
        _feed(w, _claude_result(1))
        self.assertEqual(h.outcome.status, "COMPLETED")
        self.assertEqual(h.completed_message_uuids, {"input-1"})
        self.assertEqual(h.outcome.result.meta["native_result_count"], 1)
        self.assertEqual(owned.terminated, 0)

    def test_three_messages_merge_into_one_result_with_individual_acks(self):
        w, owned = _claude_worker()
        notifications = []
        w.on_ack = lambda worker, handle: notifications.append(set(handle.acknowledged_uuids))
        h = w.send("original", "turn-1", msg_uuid="input-1")
        self.assertIs(w.append_message("addition one", "turn-1", "input-2"), h)
        self.assertIs(w.append_message("addition two", "turn-1", "input-3"), h)
        for identifier in ["input-2", "input-2", "input-1", "input-3"]:
            _feed(w, {"type": "user", "isReplay": True, "uuid": identifier, "session_id": "session-1"})
        self.assertEqual(len(notifications), 3)
        self.assertEqual(h.acknowledged_uuids, {"input-1", "input-2", "input-3"})
        self.assertFalse(h.done.is_set())
        _feed(w, _claude_result(1, ["input-1", "input-2", "input-3"]))
        self.assertEqual(h.outcome.status, "COMPLETED")
        self.assertEqual(h.outcome.result.meta["completed_message_uuids"], h.message_uuids)
        self.assertEqual(len(h.outcome.usage), 1)
        self.assertEqual(len(owned.proc.stdin.writes), 3)
        self.assertEqual([json.loads(b)["uuid"] for b in owned.proc.stdin.writes], h.message_uuids)

    def test_separate_results_wait_for_all_inputs_and_preserve_usage_once(self):
        w, owned = _claude_worker()
        h = w.send("original", "turn-1", msg_uuid="input-1")
        w.append_message("addition one", "turn-1", "input-2")
        _feed(w, _claude_result(1, ["input-1"]))
        self.assertTrue(w.busy())
        self.assertFalse(h.done.is_set())
        w.append_message("addition two", "turn-1", "input-3")
        _feed(w, _claude_result(2, ["input-2"]))
        _feed(w, _claude_result(2, ["input-2"]))  # duplicate provider frame
        self.assertTrue(w.busy())
        _feed(w, _claude_result(3, ["input-3"]))
        self.assertFalse(w.busy())
        self.assertEqual(h.outcome.status, "COMPLETED")
        self.assertEqual([u.normalized["input"] for u in h.outcome.usage], [1, 2, 3])
        self.assertEqual(h.outcome.result.text, "response 1\n\nresponse 2\n\nresponse 3")
        self.assertEqual(h.outcome.result.meta["native_result_count"], 3)
        self.assertEqual(owned.terminated, 0)

    def test_missing_or_foreign_result_coverage_fails_closed_after_append(self):
        for ids in [None, ["other-message"], [], ["input-1", "input-1"]]:
            with self.subTest(ids=ids):
                w, owned = _claude_worker()
                h = w.send("original", "turn-1", msg_uuid="input-1")
                w.append_message("addition", "turn-1", "input-2")
                _feed(w, _claude_result(1, ids))
                self.assertEqual(h.outcome.status, "OUTCOME_UNKNOWN")
                self.assertEqual(h.outcome.gate, "FAIL_CORRELATION")
                self.assertEqual(owned.terminated, 1)
                self.assertEqual(len(h.outcome.usage), 1)

    def test_append_cannot_win_after_terminal_result_decision(self):
        w, owned = _claude_worker()
        h = w.send("original", "turn-1", msg_uuid="input-1")
        original_finish = w._finish
        attempts = []

        def finish(*args, **kwargs):
            self.assertTrue(w.busy())
            with self.assertRaises(WorkerBusy):
                w.append_message("late", "turn-1", "input-2")
            attempts.append(True)
            return original_finish(*args, **kwargs)

        w._finish = finish
        _feed(w, _claude_result(1, ["input-1"]))
        self.assertEqual(attempts, [True])
        self.assertEqual(h.message_uuids, ["input-1"])
        self.assertEqual(len(owned.proc.stdin.writes), 1)
        with self.assertRaises(WorkerBusy):
            w.append_message("late", "turn-1", "input-2")
        self.assertEqual(w.send("late", "turn-2", msg_uuid="input-2").turn_id, "turn-2")

    def test_partial_append_write_is_unknown_and_never_replayed(self):
        w, owned = _claude_worker()
        h = w.send("original", "turn-1", msg_uuid="input-1")

        def broken_write(data):
            owned.proc.stdin.writes.append(data[:5])
            raise OSError("partial write")

        owned.proc.stdin.write = broken_write
        self.assertIs(w.append_message("addition", "turn-1", "input-2"), h)
        self.assertEqual(h.message_uuids, ["input-1", "input-2"])
        self.assertEqual(h.outcome.status, "OUTCOME_UNKNOWN")
        self.assertEqual(h.outcome.gate, "FAIL_WRITE")
        self.assertEqual(owned.terminated, 1)
        with self.assertRaises(WorkerDead):
            w.append_message("retry", "turn-1", "input-2")

    def test_timeout_after_partial_coverage_keeps_known_usage(self):
        w, owned = _claude_worker()
        h = w.send("original", "turn-1", timeout=1, msg_uuid="input-1")
        w.append_message("addition", "turn-1", "input-2")
        _feed(w, _claude_result(1, ["input-1"]))
        h.started -= 2
        self.assertTrue(w.check_timeout())
        self.assertEqual(h.outcome.status, "OUTCOME_UNKNOWN")
        self.assertEqual(h.outcome.gate, "FAIL_TIMEOUT")
        self.assertEqual(h.completed_message_uuids, {"input-1"})
        self.assertEqual(len(h.outcome.usage), 1)
        self.assertEqual(owned.terminated, 1)

    def test_older_result_arriving_during_append_write_cannot_finish_group(self):
        w, owned = _claude_worker()
        h = w.send("original", "turn-1", msg_uuid="input-1")
        real_write = owned.proc.stdin.write

        def interleaved_write(data):
            _feed(w, _claude_result(1, ["input-1"]))
            self.assertFalse(h.done.is_set())
            self.assertTrue(w.busy())
            return real_write(data)

        owned.proc.stdin.write = interleaved_write
        w.append_message("addition", "turn-1", "input-2")
        _feed(w, _claude_result(2, ["input-2"]))
        self.assertEqual(h.outcome.status, "COMPLETED")
        self.assertEqual(len(h.outcome.usage), 2)

    def test_eof_and_cancel_keep_partial_result_usage_without_success(self):
        for operation in ["eof", "cancel"]:
            with self.subTest(operation=operation):
                w, owned = _claude_worker()
                h = w.send("original", "turn-1", msg_uuid="input-1")
                w.append_message("addition", "turn-1", "input-2")
                _feed(w, _claude_result(1, ["input-1"]))
                owned.proc.wait = lambda timeout: 0
                owned.close = lambda: None
                w._wait_exit = lambda timeout: None
                if operation == "eof":
                    w._on_eof()
                    self.assertEqual(h.outcome.status, "OUTCOME_UNKNOWN")
                    self.assertEqual(h.outcome.gate, "FAIL_EOF")
                else:
                    w.cancel()
                    self.assertEqual(h.outcome.status, "CANCELED")
                self.assertEqual(len(h.outcome.usage), 1)
                self.assertEqual(h.completed_message_uuids, {"input-1"})

    def test_quota_during_join_preserves_failed_gate_and_partial_usage(self):
        for signal in ("429", "rejected", "both"):
            with self.subTest(signal=signal):
                w, owned = _claude_worker()
                h = w.send("original", "turn-1", msg_uuid="input-1")
                w.append_message("addition", "turn-1", "input-2")
                w.append_message("last", "turn-1", "input-3")
                _feed(w, _claude_result(1, ["input-1"]))
                if signal != "429":
                    _feed(w, {"type": "rate_limit_event", "uuid": "quota", "session_id": "session-1",
                              "rate_limit_info": {"status": "rejected", "isUsingOverage": False}})
                    self.assertFalse(h.done.is_set())
                _feed(w, _claude_result(2, ["input-2", "input-3"], is_error=True,
                                        api_error_status=429 if signal != "rejected" else None))
                self.assertEqual(h.outcome.status, "OUTCOME_UNKNOWN")
                self.assertEqual(h.outcome.gate, "FAIL_QUOTA")
                self.assertIn("quota", h.outcome.error.lower())
                self.assertEqual(h.completed_message_uuids, {"input-1"})
                self.assertEqual(len(h.outcome.usage), 2)
                self.assertEqual(owned.terminated, 1)
                self.assertEqual(len(owned.proc.stdin.writes), 3)

    def test_quota_observation_does_not_cancel_success_or_leak_into_next_failure(self):
        w, _ = _claude_worker()
        h = w.send("original", "turn-1", msg_uuid="input-1")
        w.append_message("addition", "turn-1", "input-2")
        _feed(w, {"type": "rate_limit_event", "uuid": "quota", "session_id": "session-1",
                  "rate_limit_info": {"status": "rejected"}})
        _feed(w, _claude_result(1, ["input-1", "input-2"]))
        self.assertEqual(h.outcome.gate, "PASS")
        h = w.send("next", "turn-2", msg_uuid="input-3")
        w.append_message("last", "turn-2", "input-4")
        _feed(w, _claude_result(2, ["input-3"], is_error=True))
        self.assertEqual(h.outcome.gate, "FAIL_RESULT")

    def test_error_with_another_queued_input_stops_writer(self):
        w, owned = _claude_worker()
        h = w.send("original", "turn-1", msg_uuid="input-1")
        w.append_message("addition", "turn-1", "input-2")
        _feed(w, _claude_result(1, ["input-1"], subtype="error_during_execution", is_error=True))
        self.assertEqual(h.outcome.status, "OUTCOME_UNKNOWN")
        self.assertEqual(owned.terminated, 1)
        self.assertEqual(len(h.outcome.usage), 1)

    def test_wrong_turn_duplicate_and_non_claude_append_are_prewrite_rejections(self):
        w, owned = _claude_worker()
        w.send("original", "turn-1", msg_uuid="input-1")
        for turn_id, identifier in [("other-turn", "input-2"), ("turn-1", "input-1")]:
            with self.assertRaises(WorkerBusy):
                w.append_message("addition", turn_id, identifier)
        self.assertEqual(len(owned.proc.stdin.writes), 1)
        gemini, other_owned = _make_worker()
        gemini.send("original", "turn-gemini", msg_uuid="input-1")
        with self.assertRaises(WorkerBusy):
            gemini.append_message("addition", "turn-gemini", "input-2")
        self.assertEqual(len(other_owned.proc.stdin.writes), 1)

    def test_command_start_is_only_the_first_observed_start_for_that_input(self):
        w, _ = _claude_worker()
        h = w.send("first", "turn-1", msg_uuid="input-1")
        w.append_message("addition", "turn-1", "input-2")

        def event(key, state, msg="input-2"):
            _feed(w, {"type": "command_lifecycle", "session_id": "session-1",
                      "uuid": key, "state": state, "command_uuid": msg})

        event("e1", "queued")
        event("e2", "started", "foreign")
        event("e3", "started", ["input-2"])
        event("e4", "completed")
        event("e1", "started")  # duplicate event id
        self.assertEqual(h.command_started_at, {})
        event("e5", "started")
        first = w.last_event_at
        event("e6", "started")
        self.assertEqual(h.command_started_at, {"input-2": first})
        self.assertFalse(h.acknowledged_uuids)
        self.assertIsNone(h.outcome)
        _feed(w, _claude_result(1, ["input-1", "input-2"]))
        self.assertEqual(h.outcome.status, "COMPLETED")

    def test_claude_command_lifecycle_event_is_recognized_without_unknown_kind_warning(self):
        w, _ = _claude_worker()
        h = w.send("run check", "turn-1", msg_uuid="input-1")
        _feed(w, {"type": "command_lifecycle", "subtype": "started", "session_id": "session-1", "uuid": "ev-lc-1"})
        _feed(w, _claude_result(1, ["input-1"]))
        self.assertEqual(h.outcome.status, "COMPLETED")
        self.assertEqual(h.outcome.gate, "PASS")
        self.assertEqual(w.unknown_kinds, {})


OPUS, HAIKU, NEXT = "claude-opus-5-5", "claude-haiku-5-5", "claude-haiku-6-1"


def _search_worker(*, tools=("WebSearch",), reported=None, resume=False):
    spec = LaunchSpec(exe=["claude"], cwd="C:/fixture", model=OPUS, effort="high", tools=list(tools),
                      **{"resume_session_id" if resume else "new_session_id": "session-1"})
    worker = PersistentWorker("w-search", "claude", spec, "C:/fixture/logs")
    owned = _FakeOwned()
    worker.owned = owned
    _feed(worker, {"type": "system", "subtype": "init", "session_id": "session-1", "model": OPUS,
                   "cwd": spec.cwd, "apiKeySource": "none", "permissionMode": "acceptEdits",
                   "tools": list(tools) if reported is None else reported})
    return worker, owned


def _search(w, call, *, name="WebSearch", model=OPUS, finish=True, error=False, listed=None):
    _feed(w, {"type": "assistant", "session_id": "session-1", "message": {
        "model": model, "content": [{"type": "tool_use", "id": call, "name": name, "input": {}}]}})
    if finish:
        event = {"type": "user", "session_id": "session-1", "message": {"content": [
            {"type": "tool_result", "tool_use_id": call, "is_error": error, "content": "links"}]}}
        if listed is not None:
            event["tool_use_result"] = {"results": [{"tool_use_id": f"srv{i}"} for i in range(listed)] + ["text"]}
        _feed(w, event)


def _entry(requests=1, **overrides):
    return {"inputTokens": 80 * requests, "outputTokens": 9 * requests, "webSearchRequests": requests,
            "provider": "firstParty", **overrides}


def _usage_result(number, recent, total=None, **overrides):
    pinned = {OPUS: {"inputTokens": 1, "outputTokens": 1, "webSearchRequests": 0, "provider": "firstParty"}}
    return _claude_result(number, modelUsage={**pinned, **(recent if total is None else total)},
                          **{"model_usage_since_last_result": {**pinned, **recent}, **overrides})


class TestClaudeSearchUsage(unittest.TestCase):
    def _run(self, w, number, result):
        h = w.send("work", f"turn-{number}", msg_uuid=f"input-{number}") if not w.busy() else w.current
        _feed(w, result)
        return h.outcome

    def _assert_blocked(self, outcome, owned, text=""):
        self.assertEqual((outcome.status, outcome.gate), ("OUTCOME_UNKNOWN", "FAIL_MODEL"))
        self.assertIn(text, outcome.error)
        self.assertNotIn("web_search", outcome.result.meta)
        self.assertEqual(owned.terminated, 1)

    def test_matching_search_passes_for_any_claude_version_then_non_search_followup(self):
        for model, canonical in [(HAIKU, HAIKU), (NEXT, NEXT), (NEXT + "-20271001", NEXT),
                                 ("claude-sonnet-9", "claude-sonnet-9")]:
            with self.subTest(model=model):
                w, owned = _search_worker()
                w.send("search", "turn-1", msg_uuid="input-1")
                _search(w, "toolu_1")
                used = {model: _entry(canonicalModel=canonical)}
                first = self._run(w, 1, _usage_result(1, used))
                self.assertEqual((first.status, first.gate), ("COMPLETED", "PASS"))
                self.assertEqual(first.result.meta["web_search"],
                                 {"models": [model], "requests": 1, "tool_calls": 1})
                follow = self._run(w, 2, _usage_result(2, {}, used))
                self.assertEqual((follow.status, follow.gate), ("COMPLETED", "PASS"))
                self.assertNotIn("web_search", follow.result.meta)
                self.assertEqual(owned.terminated, 0)

    def test_later_searches_settle_per_turn_even_when_the_cli_changes_model(self):
        w, _ = _search_worker()
        w.send("search", "turn-1", msg_uuid="input-1")
        _search(w, "toolu_1")
        self.assertEqual(self._run(w, 1, _usage_result(1, {HAIKU: _entry()})).status, "COMPLETED")
        w.send("two more", "turn-2", msg_uuid="input-2")
        _search(w, "toolu_2")
        _search(w, "toolu_3")
        second = self._run(w, 2, _usage_result(2, {HAIKU: _entry(2)}, {HAIKU: _entry(3)}))
        self.assertEqual(second.result.meta["web_search"], {"models": [HAIKU], "requests": 2, "tool_calls": 2})
        w.send("new model", "turn-3", msg_uuid="input-3")
        _search(w, "toolu_4")
        third = self._run(w, 3, _usage_result(3, {NEXT: _entry()}, {HAIKU: _entry(3), NEXT: _entry()}))
        self.assertEqual(third.result.meta["web_search"], {"models": [NEXT], "requests": 1, "tool_calls": 1})

    def test_added_inputs_combine_search_reports_of_each_native_result(self):
        w, _ = _search_worker()
        h = w.send("search", "turn-1", msg_uuid="input-1")
        w.append_message("again", "turn-1", "input-2")
        _search(w, "toolu_1")
        _feed(w, _usage_result(1, {HAIKU: _entry()}, user_message_uuids=["input-1"]))
        self.assertTrue(w.busy())
        _search(w, "toolu_2")
        _feed(w, _usage_result(2, {HAIKU: _entry()}, {HAIKU: _entry(2)}, user_message_uuids=["input-2"]))
        self.assertEqual(h.outcome.result.meta["web_search"],
                         {"models": [HAIKU], "requests": 2, "tool_calls": 2})

    def test_failed_call_may_be_uncounted_and_listed_searches_count_individually(self):
        w, _ = _search_worker()
        w.send("search", "turn-1", msg_uuid="input-1")
        _search(w, "toolu_1", error=True)
        _search(w, "toolu_2")
        self.assertEqual(self._run(w, 1, _usage_result(1, {HAIKU: _entry()})).status, "COMPLETED")
        w, _ = _search_worker()
        w.send("search", "turn-1", msg_uuid="input-1")
        _search(w, "toolu_1", listed=3)
        self.assertEqual(self._run(w, 1, _usage_result(1, {HAIKU: _entry(3)})).status, "COMPLETED")

    def test_usage_without_a_matching_finished_call_is_blocked(self):
        cases = {
            "no call": lambda w: None,
            "other tool": lambda w: _search(w, "toolu_1", name="WebFetch"),
            "unfinished": lambda w: _search(w, "toolu_1", finish=False),
            "empty call id": lambda w: _search(w, ""),
            "error only": lambda w: _search(w, "toolu_1", error=True),
            "too few requests": lambda w: _search(w, "toolu_1", listed=2),
            "two calls": lambda w: (_search(w, "toolu_1"), _search(w, "toolu_2")),
            "repeated id": lambda w: (_search(w, "toolu_1"), _search(w, "toolu_1"), _search(w, "toolu_2")),
        }
        for label, act in cases.items():
            with self.subTest(label):
                w, owned = _search_worker()
                w.send("work", "turn-1", msg_uuid="input-1")
                act(w)
                self._assert_blocked(self._run(w, 1, _usage_result(1, {HAIKU: _entry()})), owned, "finished WebSearch")
        w, owned = _search_worker()
        w.send("work", "turn-1", msg_uuid="input-1")
        _search(w, "toolu_1")
        self._assert_blocked(self._run(w, 1, _usage_result(1, {HAIKU: _entry(2)})), owned, "finished WebSearch")

    def test_pinned_search_still_reports_the_actual_model(self):
        w, _ = _search_worker()
        w.send("search", "turn-1", msg_uuid="input-1")
        _search(w, "toolu_1")
        first = self._run(w, 1, _usage_result(1, {OPUS: _entry()}))
        self.assertEqual(first.gate, "PASS")
        self.assertEqual(first.result.meta["web_search"], {"models": [OPUS], "requests": 1, "tool_calls": 1})

    def test_only_fresh_authorized_calls_can_explain_search_usage(self):
        for label in ("not advertised", "replay", "previous result", "idle", "bad count",
                      "count mismatch", "duplicate server ids", "two server searches"):
            with self.subTest(label):
                w, owned = _search_worker(reported=[] if label == "not advertised" else None)
                if label != "idle":
                    w.send("search", "turn-1", msg_uuid="input-1")
                _search(w, "call", finish=False)
                n = 1
                if label == "previous result":
                    self.assertEqual(self._run(w, 1, _usage_result(1, {})).gate, "PASS")
                    n = 2
                if not w.busy():
                    w.send("work", f"turn-{n}", msg_uuid=f"input-{n}")
                count = {"bad count": True, "count mismatch": 2, "duplicate server ids": 2,
                         "two server searches": 2}.get(label, 1)
                ids = {"duplicate server ids": ["a", "a"], "two server searches": ["a", "b"]}.get(label, ["a"])
                _feed(w, {"type": "user", "session_id": "session-1", "isReplay": label == "replay",
                          "message": {"content": [{"type": "tool_result", "tool_use_id": "call"}]},
                          "tool_use_result": {"searchCount": count, "results": [{"tool_use_id": i} for i in ids]}})
                usage = _entry(2 if label in ("duplicate server ids", "two server searches") else 1)
                outcome = self._run(w, n, _usage_result(n, {HAIKU: usage}))
                if label == "two server searches":
                    self.assertEqual(outcome.gate, "PASS")
                    self.assertEqual(outcome.result.meta["web_search"]["requests"], 2)
                else:
                    self._assert_blocked(outcome, owned)

    def test_a_search_needs_usable_primary_usage_in_both_maps(self):
        for key in ("modelUsage", "model_usage_since_last_result"):
            for bad in ("missing", None, {}, {"provider": "firstParty"}, {"inputTokens": -1}, "text",
                        {"outputTokens": True}, {"provider": "external"}, {"canonicalModel": HAIKU}, "no map"):
                with self.subTest(key=key, bad=bad):
                    w, owned = _search_worker()
                    w.send("search", "turn-1", msg_uuid="input-1")
                    _search(w, "call")
                    result = _usage_result(1, {HAIKU: _entry()})
                    if bad == "no map":
                        del result[key]
                    elif bad == "missing":
                        del result[key][OPUS]
                    elif isinstance(bad, dict) and bad and bad != {"provider": "firstParty"}:
                        result[key][OPUS] = {**result[key][OPUS], **bad}
                    else:
                        result[key][OPUS] = bad
                    self._assert_blocked(self._run(w, 1, result), owned)

    def test_invalid_or_ambiguous_usage_is_blocked(self):
        good = {HAIKU: _entry()}
        cases = {
            "auxiliary without search": ({HAIKU: _entry(webSearchRequests=0)}, None),
            "missing count": ({HAIKU: {"inputTokens": 1, "outputTokens": 1, "provider": "firstParty"}}, None),
            "boolean count": ({HAIKU: _entry(webSearchRequests=True)}, None),
            "text tokens": ({HAIKU: _entry(inputTokens="80")}, None),
            "negative tokens": ({HAIKU: _entry(outputTokens=-1)}, None),
            "not an object": ({HAIKU: 1}, None),
            "no provider": ({HAIKU: _entry(provider=None)}, None),
            "third-party provider": ({HAIKU: _entry(provider="bedrock")}, None),
            "non-Claude model": ({"gpt-9": _entry()}, None),
            "empty family": ({"claude-": _entry()}, None),
            "bad suffix": ({"claude-new@invalid": _entry()}, None),
            "unrelated canonical prefix": ({HAIKU: _entry(canonicalModel="claude-haiku")}, None),
            "mismatched canonical": ({HAIKU: _entry(canonicalModel="claude-sonnet-9")}, None),
            "malformed canonical": ({HAIKU: _entry(canonicalModel=["claude-haiku-5-5"])}, None),
            "two search models": ({HAIKU: _entry(), NEXT: _entry()}, None),
            "extra auxiliary model": ({HAIKU: _entry(), NEXT: _entry(webSearchRequests=0)}, None),
            "only cumulative": ({}, good),
            "only per turn": (good, {}),
            "disagreeing totals": (good, {HAIKU: _entry(inputTokens=500)}),
        }
        for label, (recent, total) in cases.items():
            with self.subTest(label):
                w, owned = _search_worker()
                w.send("work", "turn-1", msg_uuid="input-1")
                _search(w, "toolu_1")
                self._assert_blocked(self._run(w, 1, _usage_result(1, recent, total)), owned)
        w, owned = _search_worker()
        w.send("work", "turn-1", msg_uuid="input-1")
        _search(w, "toolu_1")
        result = _usage_result(1, good)
        del result["model_usage_since_last_result"]
        self._assert_blocked(self._run(w, 1, result), owned, "not reported")

    def test_followup_with_changed_search_usage_is_blocked(self):
        history = {HAIKU: _entry()}
        for label, recent, total in [
            ("hidden growth", {}, {HAIKU: _entry(inputTokens=900)}),
            ("unexplained reasoning", {}, {HAIKU: _entry(thinkingTokens=7)}),
            ("new auxiliary usage", {HAIKU: _entry(webSearchRequests=0)}, history),
            ("repeated usage without a call", history, {HAIKU: _entry(2)}),
        ]:
            with self.subTest(label):
                w, owned = _search_worker()
                w.send("search", "turn-1", msg_uuid="input-1")
                _search(w, "toolu_1")
                self.assertEqual(self._run(w, 1, _usage_result(1, history)).status, "COMPLETED")
                self._assert_blocked(self._run(w, 2, _usage_result(2, recent, total)), owned)

    def test_resumed_history_is_not_new_usage_but_new_searches_still_need_calls(self):
        history = {HAIKU: _entry(2)}
        w, _ = _search_worker(resume=True)
        self.assertEqual(self._run(w, 1, _usage_result(1, {}, history)).status, "COMPLETED")
        w.send("search", "turn-2", msg_uuid="input-2")
        _search(w, "toolu_1")
        self.assertEqual(self._run(w, 2, _usage_result(2, {HAIKU: _entry()}, {HAIKU: _entry(3)})).status, "COMPLETED")
        w, owned = _search_worker(resume=True)
        self._assert_blocked(self._run(w, 1, _usage_result(1, {HAIKU: _entry()}, {HAIKU: _entry(3)})), owned)

    def test_disabled_search_and_non_pinned_assistant_output_stay_blocked(self):
        w, owned = _search_worker(tools=("Read",))
        w.send("work", "turn-1", msg_uuid="input-1")
        _search(w, "toolu_1")
        self._assert_blocked(self._run(w, 1, _usage_result(1, {HAIKU: _entry()})), owned)
        w, owned = _search_worker()
        h = w.send("work", "turn-1", msg_uuid="input-1")
        _search(w, "toolu_1", model=HAIKU)
        self.assertEqual((h.outcome.status, h.outcome.gate), ("OUTCOME_UNKNOWN", "FAIL_MODEL"))
        self.assertEqual(owned.terminated, 1)


if __name__ == "__main__":
    unittest.main()
