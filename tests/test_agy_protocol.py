"""Unit tests for agy 1.5.26 nested stream-json parsing and gitops NUL-split regression."""
from __future__ import annotations

import json
import pathlib
import unittest
from unittest import mock

from autodispatch import gitops
from autodispatch.adapters import agy
from autodispatch.adapters.base import LaunchSpec


def _spec(model: str = "gemini-4-neon-xhigh", effort: str = "xhigh") -> LaunchSpec:
    return LaunchSpec(
        exe=["agy"],
        cwd="C:/fixture",
        model=model,
        effort=effort,
    )


class TestAgyProtocol(unittest.TestCase):
    def test_nested_init_and_check_init_succeeds_except_unverified_effort(self) -> None:
        raw_obj = {
            "event": "init",
            "conversation_id": "conv-1",
            "init": {
                "model": "gemini-4-neon-xhigh",
                "cwd": "C:/fixture",
                "tools": [],
                "permission_mode": "request-review",
            },
        }
        ev = agy.parse_line(json.dumps(raw_obj))
        self.assertEqual(ev.kind, "init")
        self.assertTrue(ev.is_init)
        self.assertFalse(ev.malformed)
        self.assertEqual(ev.session_id, "conv-1")
        self.assertEqual(ev.model, "gemini-4-neon-xhigh")
        self.assertEqual(ev.raw, raw_obj)
        self.assertIsNotNone(ev.init_info)
        self.assertEqual(ev.init_info["model"], "gemini-4-neon-xhigh")
        self.assertEqual(ev.init_info["permission_mode"], "request-review")
        self.assertEqual(ev.init_info["conversation_id"], "conv-1")
        self.assertNotIn("effort", ev.init_info)

        problems = agy.check_init(ev.init_info, _spec(), expected_session="conv-1", session_seen=ev.session_id)
        self.assertEqual(len(problems), 1)
        self.assertTrue(problems[0].startswith("UNVERIFIED_EFFORT"))
        fatal = [p for p in problems if agy.is_fatal_init_problem(p)]
        self.assertEqual(fatal, [])

    def test_init_session_id_in_nested_payload_and_legacy_flat(self) -> None:
        nested_only_id = {
            "event": "init",
            "init": {
                "conversation_id": "conv-nested",
                "model": "gemini-4-neon-xhigh",
                "permission_mode": "request-review",
            },
        }
        ev_nested = agy.parse_line(json.dumps(nested_only_id))
        self.assertEqual(ev_nested.session_id, "conv-nested")
        self.assertEqual(ev_nested.raw, nested_only_id)
        fatal = [
            p
            for p in agy.check_init(ev_nested.init_info or {}, _spec(), "conv-nested", ev_nested.session_id)
            if agy.is_fatal_init_problem(p)
        ]
        self.assertEqual(fatal, [])

        flat_init = {
            "event": "init",
            "conversation_id": "conv-flat",
            "model": "gemini-4-neon-xhigh",
            "permission_mode": "request-review",
        }
        ev_flat = agy.parse_line(json.dumps(flat_init))
        self.assertTrue(ev_flat.is_init)
        self.assertEqual(ev_flat.session_id, "conv-flat")
        self.assertEqual(ev_flat.model, "gemini-4-neon-xhigh")
        self.assertEqual(ev_flat.raw, flat_init)
        fatal_flat = [
            p
            for p in agy.check_init(ev_flat.init_info or {}, _spec(), "conv-flat", ev_flat.session_id)
            if agy.is_fatal_init_problem(p)
        ]
        self.assertEqual(fatal_flat, [])

    def test_step_update_user_input_done_ack(self) -> None:
        raw_obj = {
            "event": "step_update",
            "step_update": {
                "conversation_id": "conv-1",
                "step_index": 0,
                "state": "DONE",
                "step_type": "user_input",
            },
        }
        ev = agy.parse_line(json.dumps(raw_obj))
        self.assertEqual(ev.kind, "step_update")
        self.assertEqual(ev.subtype, "user_input")
        self.assertEqual(ev.session_id, "conv-1")
        self.assertTrue(ev.is_ack)
        self.assertFalse(ev.malformed)
        self.assertIsNone(ev.denial)
        self.assertEqual(ev.raw, raw_obj)

        running_obj = {
            "event": "step_update",
            "step_update": {
                "conversation_id": "conv-1",
                "step_index": 0,
                "state": "RUNNING",
                "step_type": "user_input",
            },
        }
        ev_running = agy.parse_line(json.dumps(running_obj))
        self.assertFalse(ev_running.is_ack)
        self.assertEqual(ev_running.session_id, "conv-1")

        flat_ack = {
            "event": "step_update",
            "conversation_id": "conv-flat",
            "step_type": "user_input",
            "state": "DONE",
        }
        ev_flat = agy.parse_line(json.dumps(flat_ack))
        self.assertTrue(ev_flat.is_ack)
        self.assertEqual(ev_flat.session_id, "conv-flat")

    def test_nested_success_result_response_and_raw_usage_without_step_double_counting(self) -> None:
        step_usage_obj = {
            "event": "step_update",
            "step_update": {
                "conversation_id": "conv-1",
                "step_index": 1,
                "state": "DONE",
                "step_type": "model",
                "usage": {"input_tokens": 40, "output_tokens": 10, "total_tokens": 50},
            },
        }
        step_ev = agy.parse_line(json.dumps(step_usage_obj))
        self.assertFalse(step_ev.is_result)
        self.assertIsNone(step_ev.result)
        self.assertEqual(step_ev.session_id, "conv-1")
        self.assertEqual(step_ev.raw, step_usage_obj)

        result_obj = {
            "event": "result",
            "result": {
                "conversation_id": "conv-1",
                "status": "SUCCESS",
                "response": "done",
                "duration_seconds": 1.5,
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
        ev = agy.parse_line(json.dumps(result_obj))
        self.assertEqual(ev.kind, "result")
        self.assertTrue(ev.is_result)
        self.assertFalse(ev.malformed)
        self.assertFalse(ev.quota_rejected)
        self.assertEqual(ev.session_id, "conv-1")
        self.assertEqual(ev.raw, result_obj)
        self.assertIsNotNone(ev.result)
        self.assertTrue(ev.result.success)
        self.assertFalse(ev.result.is_error)
        self.assertEqual(ev.result.detail, "SUCCESS")
        self.assertEqual(ev.result.text, "done")
        self.assertIsNone(ev.result.error_kind)
        self.assertEqual(
            ev.result.raw_usage,
            {
                "input_tokens": 100,
                "output_tokens": 20,
                "thinking_tokens": 10,
                "cache_read_tokens": 50,
                "total_tokens": 120,
            },
        )
        self.assertEqual(ev.result.meta, {"num_turns": 1, "duration_seconds": 1.5})

    def test_nested_quota_result_fails_with_quota_error_kind(self) -> None:
        raw_obj = {
            "event": "result",
            "result": {
                "conversation_id": "conv-1",
                "status": "ERROR",
                "response": "",
                "error": "Individual quota reached. Resets in 166h.",
                "finished_reason": "error",
            },
        }
        ev = agy.parse_line(json.dumps(raw_obj))
        self.assertEqual(ev.kind, "result")
        self.assertTrue(ev.is_result)
        self.assertFalse(ev.malformed)
        self.assertEqual(ev.session_id, "conv-1")
        self.assertTrue(ev.quota_rejected)
        self.assertEqual(ev.raw, raw_obj)
        self.assertIsNotNone(ev.result)
        self.assertFalse(ev.result.success)
        self.assertTrue(ev.result.is_error)
        self.assertEqual(ev.result.detail, "ERROR")
        self.assertEqual(ev.result.text, "")
        self.assertEqual(ev.result.error_kind, "quota")
        self.assertIsNone(ev.result.raw_usage)
        self.assertEqual(ev.result.meta.get("finished_reason"), "error")
        self.assertIn("Individual quota reached", ev.error_text or "")

    def test_ordinary_missing_file_tool_error_is_not_denial(self) -> None:
        raw_obj = {
            "event": "step_update",
            "step_update": {
                "conversation_id": "conv-1",
                "step_index": 2,
                "state": "ERROR",
                "step_type": "tool",
                "tool_name": "read_file",
                "tool_info": {
                    "name": "read_file",
                    "parameters": {"Path": "missing.py"},
                    "error": {"type": "TOOL_ERROR", "message": "file does not exist"},
                },
            },
        }
        ev = agy.parse_line(json.dumps(raw_obj))
        self.assertEqual(ev.kind, "step_update")
        self.assertEqual(ev.subtype, "tool")
        self.assertEqual(ev.session_id, "conv-1")
        self.assertEqual(ev.activity, "tool:read_file")
        self.assertFalse(ev.malformed)
        self.assertIsNone(ev.denial)
        self.assertEqual(ev.error_text, "TOOL_ERROR: file does not exist")
        self.assertEqual(ev.raw, raw_obj)

        stderr_obj = {
            "event": "step_update",
            "step_update": {
                "conversation_id": "conv-1",
                "step_index": 3,
                "state": "ERROR",
                "step_type": "tool",
                "tool_name": "run_command",
                "tool_info": {
                    "name": "run_command",
                    "stderr": "python: can't open file 'missing.py': [Errno 2] No such file or directory",
                },
            },
        }
        ev_stderr = agy.parse_line(json.dumps(stderr_obj))
        self.assertIsNone(ev_stderr.denial)
        self.assertEqual(ev_stderr.activity, "tool:run_command")
        self.assertEqual(ev_stderr.raw, stderr_obj)

    def test_real_permission_denied_classified_with_evidence(self) -> None:
        explicit_type_obj = {
            "event": "step_update",
            "step_update": {
                "conversation_id": "conv-1",
                "step_index": 2,
                "state": "ERROR",
                "step_type": "tool",
                "tool_name": "write_file",
                "tool_info": {
                    "name": "write_file",
                    "parameters": {"Path": ".env"},
                    "error": {
                        "type": "PERMISSION_DENIED",
                        "message": "write_file(.env) is denied by settings",
                    },
                },
            },
        }
        ev_type = agy.parse_line(json.dumps(explicit_type_obj))
        self.assertIsNotNone(ev_type.denial)
        self.assertEqual(ev_type.denial["tool_name"], "write_file")
        self.assertEqual(ev_type.denial["error_type"], "PERMISSION_DENIED")
        self.assertIn("evidence", ev_type.denial)
        self.assertEqual(ev_type.raw, explicit_type_obj)

        wrapped_msg_obj = {
            "event": "step_update",
            "step_update": {
                "conversation_id": "conv-1",
                "step_index": 3,
                "state": "ERROR",
                "step_type": "tool",
                "tool_name": "run_command",
                "tool_info": {
                    "name": "run_command",
                    "error": {
                        "type": "TOOL_ERROR",
                        "message": "Permission denied: command(*) blocked by policy",
                    },
                },
            },
        }
        ev_msg = agy.parse_line(json.dumps(wrapped_msg_obj))
        self.assertIsNotNone(ev_msg.denial)
        self.assertEqual(ev_msg.denial["tool_name"], "run_command")
        self.assertIn("Permission denied", ev_msg.denial["error"])

        stderr_denial_obj = {
            "event": "step_update",
            "step_update": {
                "conversation_id": "conv-1",
                "step_index": 4,
                "state": "ERROR",
                "step_type": "tool",
                "tool_name": "read_file",
                "tool_info": {
                    "name": "read_file",
                    "stderr": "EACCES: permission denied, open '/etc/shadow'",
                },
            },
        }
        ev_stderr = agy.parse_line(json.dumps(stderr_denial_obj))
        self.assertIsNotNone(ev_stderr.denial)
        self.assertEqual(ev_stderr.denial["tool_name"], "read_file")
        self.assertTrue(ev_stderr.denial["evidence"].startswith("stderr:"))

        denied_state_obj = {
            "event": "step_update",
            "step_update": {
                "conversation_id": "conv-1",
                "step_index": 5,
                "state": "DENIED",
                "step_type": "tool",
                "tool_name": "write_file",
                "tool_info": {"name": "write_file"},
            },
        }
        ev_state = agy.parse_line(json.dumps(denied_state_obj))
        self.assertIsNotNone(ev_state.denial)
        self.assertEqual(ev_state.denial["tool_name"], "write_file")

    def test_malformed_lines_and_payloads_without_hiding_error_results(self) -> None:
        ev_bad_json = agy.parse_line("{not json")
        self.assertEqual(ev_bad_json.kind, "malformed")
        self.assertTrue(ev_bad_json.malformed)
        self.assertIsNone(ev_bad_json.raw)
        self.assertIsNotNone(ev_bad_json.error_text)

        ev_list = agy.parse_line("[1, 2, 3]")
        self.assertEqual(ev_list.kind, "malformed")
        self.assertTrue(ev_list.malformed)
        self.assertIsNone(ev_list.raw)

        ev_empty_dict = agy.parse_line("{}")
        self.assertTrue(ev_empty_dict.malformed)
        self.assertEqual(ev_empty_dict.raw, {})

        bad_init = {"event": "init", "init": "not-an-object"}
        ev_bad_init = agy.parse_line(json.dumps(bad_init))
        self.assertTrue(ev_bad_init.malformed)
        self.assertFalse(ev_bad_init.is_init)
        self.assertEqual(ev_bad_init.raw, bad_init)

        bad_step = {"event": "step_update", "step_update": 123}
        ev_bad_step = agy.parse_line(json.dumps(bad_step))
        self.assertTrue(ev_bad_step.malformed)
        self.assertFalse(ev_bad_step.is_ack)
        self.assertEqual(ev_bad_step.raw, bad_step)

        malformed_quota_res = {
            "event": "result",
            "conversation_id": "conv-1",
            "result": None,
            "error": "Individual quota reached. Resets in 2h.",
        }
        ev_mqr = agy.parse_line(json.dumps(malformed_quota_res))
        self.assertTrue(ev_mqr.is_result)
        self.assertFalse(ev_mqr.malformed)
        self.assertTrue(ev_mqr.quota_rejected)
        self.assertEqual(ev_mqr.raw, malformed_quota_res)
        self.assertIsNotNone(ev_mqr.result)
        self.assertFalse(ev_mqr.result.success)
        self.assertTrue(ev_mqr.result.is_error)
        self.assertEqual(ev_mqr.result.error_kind, "quota")

        malformed_res_fields = {
            "event": "result",
            "result": {
                "conversation_id": "conv-1",
                "status": "ERROR",
                "response": None,
                "usage": "not-a-dict",
                "error": {"code": 429, "message": "Too many requests"},
            },
        }
        ev_mrf = agy.parse_line(json.dumps(malformed_res_fields))
        self.assertTrue(ev_mrf.is_result)
        self.assertFalse(ev_mrf.malformed)
        self.assertTrue(ev_mrf.quota_rejected)
        self.assertIsNotNone(ev_mrf.result)
        self.assertFalse(ev_mrf.result.success)
        self.assertTrue(ev_mrf.result.is_error)
        self.assertEqual(ev_mrf.result.error_kind, "quota")
        self.assertIsNone(ev_mrf.result.raw_usage)
        self.assertEqual(ev_mrf.raw, malformed_res_fields)

    def test_conflicting_session_ids_rejected_and_never_successful(self) -> None:
        conflict_init = {
            "event": "init",
            "conversation_id": "conv-1",
            "init": {
                "conversation_id": "conv-2",
                "model": "gemini-4-neon-xhigh",
                "permission_mode": "request-review",
            },
        }
        ev_init = agy.parse_line(json.dumps(conflict_init))
        self.assertEqual(ev_init.raw, conflict_init)
        self.assertIsNone(ev_init.session_id)
        self.assertIn("conflicting conversation_id", ev_init.error_text or "")
        problems = agy.check_init(ev_init.init_info or {}, _spec(), "conv-1", ev_init.session_id)
        fatal = [p for p in problems if agy.is_fatal_init_problem(p)]
        self.assertTrue(any("SESSION_MISMATCH" in p for p in fatal))

        matching_init = {
            "event": "init",
            "conversation_id": "conv-1",
            "init": {
                "conversation_id": "conv-1",
                "model": "gemini-4-neon-xhigh",
                "permission_mode": "request-review",
            },
        }
        ev_match = agy.parse_line(json.dumps(matching_init))
        self.assertEqual(ev_match.session_id, "conv-1")
        fatal_match = [
            p
            for p in agy.check_init(ev_match.init_info or {}, _spec(), "conv-1", ev_match.session_id)
            if agy.is_fatal_init_problem(p)
        ]
        self.assertEqual(fatal_match, [])

        conflict_step = {
            "event": "step_update",
            "conversation_id": "conv-1",
            "step_update": {
                "conversation_id": "conv-2",
                "step_index": 0,
                "state": "DONE",
                "step_type": "user_input",
            },
        }
        ev_step = agy.parse_line(json.dumps(conflict_step))
        self.assertEqual(ev_step.raw, conflict_step)
        self.assertTrue(ev_step.malformed)
        self.assertIsNone(ev_step.session_id)
        self.assertFalse(ev_step.is_ack)

        conflict_result = {
            "event": "result",
            "conversation_id": "conv-1",
            "result": {
                "conversation_id": "conv-2",
                "status": "SUCCESS",
                "response": "Fixed quota parsing",
                "usage": {"total_tokens": 10},
            },
        }
        ev_res = agy.parse_line(json.dumps(conflict_result))
        self.assertEqual(ev_res.raw, conflict_result)
        self.assertTrue(ev_res.is_result)
        self.assertIsNone(ev_res.session_id)
        self.assertFalse(ev_res.quota_rejected)
        self.assertIsNotNone(ev_res.result)
        self.assertFalse(ev_res.result.success)
        self.assertTrue(ev_res.result.is_error)
        self.assertEqual(ev_res.result.error_kind, "result_error")
        self.assertIsNone(ev_res.result.text)
        self.assertIsNone(ev_res.result.raw_usage)

        conflict_quota_result = {
            "event": "result",
            "conversation_id": "conv-1",
            "result": {
                "conversation_id": "conv-2",
                "status": "ERROR",
                "response": "",
                "error": "Individual quota reached.",
            },
        }
        ev_qres = agy.parse_line(json.dumps(conflict_quota_result))
        self.assertIsNone(ev_qres.session_id)
        self.assertIsNotNone(ev_qres.result)
        self.assertFalse(ev_qres.result.success)
        self.assertTrue(ev_qres.result.is_error)
        self.assertEqual(ev_qres.result.error_kind, "quota")
        self.assertTrue(ev_qres.quota_rejected)


class TestAgyNativeSkillsArgv(unittest.TestCase):
    """Native skills stay available: no blanket --disable-slash-commands, permissions unchanged."""

    def test_build_argv_omits_disable_slash_commands_and_keeps_pins(self) -> None:
        spec = LaunchSpec(
            exe=["agy"], cwd="C:/fixture", model="gemini-4-neon-xhigh", effort="xhigh",
            resume_session_id="conv-1", settings_path="C:/state/agy-settings.json",
            mode="agent", add_dirs=["C:/shared"],
            stream_args=["--input-format", "stream-json", "--output-format", "stream-json"],
        )
        argv = agy.build_argv(spec)
        self.assertNotIn("--disable-slash-commands", argv)
        self.assertFalse(any("slash" in a or "skill" in a for a in argv), argv)
        self.assertEqual(argv[argv.index("--model") + 1], "gemini-4-neon-xhigh")
        self.assertEqual(argv[argv.index("--effort") + 1], "xhigh")
        self.assertEqual(argv[argv.index("--settings") + 1], "C:/state/agy-settings.json")
        self.assertEqual(argv[argv.index("--conversation") + 1], "conv-1")
        self.assertEqual(argv[argv.index("--add-dir") + 1], "C:/shared")
        self.assertEqual(argv[argv.index("--mode") + 1], "agent")

    def test_settings_payload_permissions_unchanged(self) -> None:
        prose = agy.settings_payload(["C:/prose/**", "C:/shared/**"])
        self.assertIs(prose["useG1Credits"], False)
        self.assertIs(prose["allowNonWorkspaceAccess"], False)
        self.assertEqual(prose["toolPermission"], "request-review")
        self.assertEqual(prose["modelProvider"], "")
        deny = prose["permissions"]["deny"]
        for rule in ("write_file(*)", "command(*)", "execute_url(*)", "read_url(*)", "mcp(*)",
                     "read_file(.git/**)", "read_file(**/.env)", "write_file(.github/workflows/**)"):
            self.assertIn(rule, deny)
        self.assertEqual(prose["permissions"]["allow"], ["read_file(C:/prose/**)", "read_file(C:/shared/**)"])
        self.assertFalse(any("~" in r or r in ("read_file(*)", "read_file(**)")
                             for r in prose["permissions"]["allow"]))

        research = agy.settings_payload(["C:/shared/**"], allow_research_urls=True)
        self.assertNotIn("read_url(*)", research["permissions"]["deny"])
        for rule in ("write_file(*)", "command(*)", "execute_url(*)", "mcp(*)"):
            self.assertIn(rule, research["permissions"]["deny"])
        self.assertIs(research["useG1Credits"], False)
        self.assertIs(research["allowNonWorkspaceAccess"], False)

    def test_preflight_help_no_longer_requires_disable_slash_commands(self) -> None:
        import tempfile

        from autodispatch import preflight
        from autodispatch.config import DEFAULT_CONFIG, Config, _merge

        self.assertNotIn("--disable-slash-commands", preflight.AGY_REQUIRED_FLAGS)
        for flag in ("--input-format", "--output-format", "--conversation", "--model", "--effort",
                     "--settings", "--mode", "--add-dir"):
            self.assertIn(flag, preflight.AGY_REQUIRED_FLAGS)

        help_text = ("--input-format --output-format --conversation --model --effort {low,high,xhigh} "
                     "--settings --mode --add-dir")

        def fake_run(argv, timeout=30, *, provider):
            self.assertEqual(provider, "agy")
            joined = " ".join(argv)
            if "--help" in joined or "help" in argv[1:]:
                return 0, help_text, ""
            if "models" in argv[1:]:
                return 0, "gemini-4-neon-xhigh\n", ""
            if "--version" in argv[1:]:
                return 0, "agy 1.5.26", ""
            return 0, "", ""

        with tempfile.TemporaryDirectory() as tmp:
            cfg = Config(pathlib.Path(tmp), _merge(DEFAULT_CONFIG, {}))
            with mock.patch.object(preflight, "resolve_exe", return_value=["agy"]), \
                    mock.patch.object(preflight, "run", side_effect=fake_run), \
                    mock.patch.object(preflight, "api_env_present", return_value=[]), \
                    mock.patch.object(preflight, "_settings_keys", return_value=None):
                rep = preflight.check_agy(cfg, "default")
        checks = {c["name"]: c for c in rep.checks}
        self.assertEqual(checks["help_flags"]["status"], "PASS", checks["help_flags"])
        self.assertEqual(checks["effort_choice"]["status"], "PASS")

        # Removing a still-required flag keeps preflight fail-closed.
        help_text = help_text.replace("--settings ", "")
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Config(pathlib.Path(tmp), _merge(DEFAULT_CONFIG, {}))
            with mock.patch.object(preflight, "resolve_exe", return_value=["agy"]), \
                    mock.patch.object(preflight, "run", side_effect=fake_run), \
                    mock.patch.object(preflight, "api_env_present", return_value=[]), \
                    mock.patch.object(preflight, "_settings_keys", return_value=None):
                rep = preflight.check_agy(cfg, "default")
        checks = {c["name"]: c for c in rep.checks}
        self.assertEqual(checks["help_flags"]["status"], "BLOCKED")
        self.assertIn("--settings", checks["help_flags"]["detail"])


class TestNativeSkillRoots(unittest.TestCase):
    def test_only_existing_provider_skill_dirs_resolved_posix(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp) / "home"
            self.assertEqual(agy.native_skill_roots(home), [])  # missing home -> nothing
            (home / ".gemini" / "skills" / "a").mkdir(parents=True)
            (home / ".gemini" / "config" / "skills").mkdir(parents=True)
            (home / ".gemini" / "antigravity-cli").mkdir(parents=True)
            (home / ".gemini" / "antigravity-cli" / "skills").write_text("file", encoding="utf-8")
            (home / ".agents" / "skills").mkdir(parents=True)  # not a provider user dir: ignored
            roots = agy.native_skill_roots(home)
            base = home.resolve()
            self.assertEqual(roots, [(base / ".gemini" / "config" / "skills").as_posix(),
                                     (base / ".gemini" / "skills").as_posix()])
            for r in roots:
                self.assertNotIn("\\", r)
                self.assertNotEqual(r, base.as_posix())
                self.assertNotEqual(r, (base / ".gemini").as_posix())

            with mock.patch.object(agy, "_user_home", return_value=home):
                self.assertEqual(agy.native_skill_roots(), roots)

    def test_symlinked_skill_dir_escape_is_excluded(self) -> None:
        import os
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp) / "home"
            outside = pathlib.Path(tmp) / "outside"
            outside.mkdir()
            (outside / "secret.txt").write_text("x", encoding="utf-8")
            (home / ".gemini").mkdir(parents=True)
            link = home / ".gemini" / "skills"
            is_junction = False
            try:
                os.symlink(outside, link, target_is_directory=True)
            except OSError:
                if os.name != "nt":
                    raise
                # No symlink privilege (WinError 1314): a directory junction is an
                # equivalent reparse-point escape and needs no privilege.
                import _winapi
                _winapi.CreateJunction(str(outside), str(link))
                is_junction = True
            try:
                # The reparse point really escapes home and is seen as a directory.
                self.assertTrue(link.is_dir())
                self.assertEqual(os.path.normcase(os.path.realpath(link)),
                                 os.path.normcase(os.path.realpath(outside)))
                self.assertEqual(agy.native_skill_roots(home), [])
                real_cfg = home / ".gemini" / "config" / "skills"
                real_cfg.mkdir(parents=True)
                self.assertEqual(agy.native_skill_roots(home), [real_cfg.resolve().as_posix()])
            finally:
                # Remove only the link itself (never the target) before temp-dir cleanup.
                if os.name == "nt":
                    os.rmdir(link)  # junction or directory symlink: removes the reparse point only
                else:
                    os.unlink(link)
            if is_junction:
                self.assertFalse(link.exists())
            self.assertTrue((outside / "secret.txt").is_file())

    def test_skill_roots_payload_is_read_only(self) -> None:
        root = "C:/home/.gemini/skills"
        payload = agy.settings_payload(["C:/prose/**", "C:/shared/**", f"{root}/**"],
                                       deny_write_roots=[root])
        allow, deny = payload["permissions"]["allow"], payload["permissions"]["deny"]
        self.assertIn(f"read_file({root}/**)", allow)
        self.assertFalse(any(r.startswith("write_file(") for r in allow))
        for rule in ("write_file(*)", f"write_file({root})", f"write_file({root}/**)",
                     "command(*)", "execute_url(*)", "read_url(*)", "mcp(*)", "read_file(**/.env)"):
            self.assertIn(rule, deny)
        self.assertIs(payload["allowNonWorkspaceAccess"], False)
        self.assertIs(payload["useG1Credits"], False)
        spec = LaunchSpec(exe=["agy"], cwd="C:/prose", model="gemini-4-neon-xhigh", effort="xhigh",
                          add_dirs=["C:/shared", root])
        argv = agy.build_argv(spec)
        self.assertEqual([argv[i + 1] for i, a in enumerate(argv) if a == "--add-dir"], ["C:/shared", root])


class TestQualificationEvidence(unittest.TestCase):
    @staticmethod
    def _row(binding: dict, facts: dict, checks: list, run_id: str = "pf_1", created: float = 1.0) -> dict:
        report = {"provider": "claude", "profile": None, "binding": binding, "facts": facts, "checks": checks}
        return {"run_id": run_id, "provider": "claude", "profile": None, "status": "PASS",
                "created_at": created, "report_json": json.dumps(report)}

    def test_equivalent_rows_match_and_semantic_changes_differ(self) -> None:
        from autodispatch import preflight

        binding = {"provider": "claude", "model": "claude-opus-5-5", "effort": "high", "config_hash": "abc"}
        auth = {"loggedIn": True, "authMethod": "oauth", "apiProvider": "firstParty"}
        checks = [{"name": "auth", "status": "PASS", "detail": "a"},
                  {"name": "usage_query", "status": "PASS", "detail": "q"}]
        base = preflight.qualification_evidence(self._row(binding, {"auth_meta": auth}, checks))
        self.assertIsNotNone(base)
        # New row id/time, quota counters and usage-query outcome/detail text do not change evidence.
        same = preflight.qualification_evidence(self._row(
            binding, {"auth_meta": auth, "agy_quota": {"used": 99}},
            [{"name": "auth", "status": "PASS", "detail": "b"}, {"name": "usage_query", "status": "UNKNOWN"}],
            run_id="pf_2", created=2.0))
        self.assertEqual(base, same)
        # Auth metadata, binding and check-outcome changes do.
        changed_auth = preflight.qualification_evidence(
            self._row(binding, {"auth_meta": dict(auth, authMethod="claude.ai")}, checks))
        changed_binding = preflight.qualification_evidence(
            self._row(dict(binding, config_hash="def"), {"auth_meta": auth}, checks))
        changed_check = preflight.qualification_evidence(
            self._row(binding, {"auth_meta": auth}, [{"name": "auth", "status": "UNKNOWN"}]))
        self.assertEqual(len({base, changed_auth, changed_binding, changed_check}), 4)
        self.assertNotIn("oauth", base)
        # Missing row or binding is unknown evidence (never trusted silently).
        self.assertIsNone(preflight.qualification_evidence(None))
        self.assertIsNone(preflight.qualification_evidence(
            {"provider": "claude", "profile": None, "report_json": json.dumps({"facts": {}})}))
        self.assertIsNone(preflight.qualification_evidence(
            {"provider": "claude", "profile": None, "report_json": "{corrupt"}))


class TestGitopsNulSplitRegression(unittest.TestCase):
    def test_gitops_imports_without_literal_nul_and_splits_nul_paths(self) -> None:
        source_bytes = pathlib.Path(gitops.__file__).read_bytes()
        self.assertNotIn(b"\x00", source_bytes)

        with mock.patch.object(
            gitops, "git", return_value="sub/b.py\x00sub/a file.py\x00\x00"
        ) as mock_git:
            paths = gitops.files_under("C:/fake-repo", "sub")

        self.assertEqual(paths, ["sub/a file.py", "sub/b.py"])
        mock_git.assert_called_once_with(
            ["ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", "sub"],
            "C:/fake-repo",
        )

        with mock.patch.object(gitops, "git", return_value="z.py\x00a.py\x00") as mock_diff:
            diff = gitops.diff_names("C:/fake-repo", "HEAD~1", "HEAD")

        self.assertEqual(diff, ["a.py", "z.py"])
        mock_diff.assert_called_once_with(["diff", "--name-only", "-z", "HEAD~1", "HEAD"], "C:/fake-repo")


if __name__ == "__main__":
    unittest.main()
