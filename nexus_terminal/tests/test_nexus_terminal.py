"""Offline tests. No real CLI, network, login or user setting is touched."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

from nexus_terminal import app, config, planner, process, providers, team, textutil, workspace
from nexus_terminal.config import ConfigError, ConfigStore, file_lock

ROOT = Path(__file__).resolve().parents[2]
FAKE = Path(__file__).with_name("fake_cli.py")
DRIVER = "nexus_terminal.tests.driver"
USAGE = 2


def cleanup_test_folder(tmp):
    """Windows can briefly retain a terminated process's working-directory handle."""
    deadline = time.monotonic() + 2
    while True:
        try:
            tmp.cleanup()
            return
        except PermissionError as exc:
            if getattr(exc, "winerror", None) not in (5, 32) or time.monotonic() >= deadline:
                raise
            time.sleep(0.05)


def result_folder(project):
    """The layout an earlier version saved for a chat with its own folder."""
    root = Path(project)
    chat = root / f"Nexus-20260101-{uuid.uuid4().hex[:8]}"
    (chat / "output").mkdir(parents=True)
    return {"name": chat.name, "root": workspace.directory(root), "chat": workspace.directory(chat),
            "output": workspace.directory(chat / "output")}


class Base(unittest.TestCase):
    def setUp(self):
        from scripts.nexus_scratch import scratch_root
        tmp = tempfile.TemporaryDirectory(prefix="nexus 터미널 ", dir=scratch_root())
        self.addCleanup(cleanup_test_folder, tmp)
        temp_override = mock.patch("tempfile.tempdir", tmp.name)
        temp_override.start()
        self.addCleanup(temp_override.stop)
        self.tmp = Path(tmp.name).resolve()
        self.bin, self.project = self.tmp / "bin", self.tmp / "내 프로젝트"
        self.bin.mkdir()
        self.project.mkdir()
        self.config = self.tmp / "conf" / "config.json"
        self.env = {**os.environ, "PATH": str(self.tmp / "empty"), "TEMP": str(self.tmp), "TMP": str(self.tmp),
                    "TMPDIR": str(self.tmp), "PYTHONPATH": str(ROOT), "PYTHONDONTWRITEBYTECODE": "1",
                    "LOCALAPPDATA": str(self.tmp / "local"), "XDG_CONFIG_HOME": str(self.tmp / "local")}
        for name in ("codex", "claude", "agy"):
            shutil.copy(FAKE, self.bin / f"{name}.py")
            self.env[f"NEXUS_TERMINAL_{name.upper()}_EXE"] = str(self.bin / f"{name}.py")

    def state(self, **kwargs):
        (self.bin / "state.json").write_text(json.dumps(kwargs), encoding="utf-8")

    @staticmethod
    def _read_call(path):
        # On Windows a scanner can briefly hold a newly published file. Never skip a call.
        for delay in (0.01, 0.02, 0.04, 0.08):
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except PermissionError:
                time.sleep(delay)
        return json.loads(path.read_text(encoding="utf-8"))

    def calls(self, name=None):
        rows = [self._read_call(p) for p in sorted((self.bin / "calls").glob("*.json"))]
        return [r for r in rows if name in (None, r["name"])]

    def turns(self, name=None):
        return [r for r in self.calls(name) if "prompt" in r]

    def cli(self, *args, env=None):
        done = subprocess.run([sys.executable, "-m", DRIVER, "--config", str(self.config), *args],
                              cwd=self.project, env={**self.env, **(env or {})}, stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=60)
        out, err = done.stdout.decode("utf-8"), done.stderr.decode("utf-8")
        self.assertNotIn("Traceback", out + err)
        return done.returncode, out, err


class CallRecords(Base):
    def test_an_exclusive_handle_delays_a_read_without_losing_or_reordering_calls(self):
        folder = self.bin / "calls"
        folder.mkdir()
        for n, name in enumerate(("claude", "codex", "claude")):
            (folder / f"{n}.json").write_text(json.dumps({"name": name, "prompt": str(n)}), encoding="utf-8")
        read, locked = Path.read_text, 2

        def temporary(path, **kwargs):
            nonlocal locked
            if path.name == "1.json" and locked:
                locked -= 1
                raise PermissionError("still open")
            return read(path, **kwargs)

        with mock.patch.object(Path, "read_text", temporary):
            self.assertEqual([r["prompt"] for r in self.turns()], ["0", "1", "2"])
        self.assertFalse(locked)
        self.assertEqual([r["prompt"] for r in self.turns("codex")], ["1"])
        with mock.patch.object(Path, "read_text", side_effect=PermissionError("still locked")):
            with self.assertRaisesRegex(PermissionError, "still locked"):
                self.calls()
        (folder / "1.json").write_text("{", encoding="utf-8")
        with self.assertRaises(json.JSONDecodeError):
            self.calls()


class ConfigTests(Base):
    def test_reuse_defaults_on_without_overriding_an_explicit_or_damaged_choice(self):
        store = ConfigStore(self.config)
        self.assertIs(store.load()["reuse_helpers"], True)
        self.config.parent.mkdir(exist_ok=True)
        for raw, expected in (({}, True), ({"reuse_helpers": False}, False),
                              ({"reuse_helpers": True}, True), ({"reuse_helpers": "true"}, False)):
            with self.subTest(raw=raw):
                self.config.write_text(json.dumps(raw), encoding="utf-8")
                self.assertIs(store.load()["reuse_helpers"], expected)
                store.update(lambda cfg: cfg.update(updates="auto"))
                self.assertIs(store.load()["reuse_helpers"], expected)

    def test_default_is_all_off_outside_workspace(self):
        with mock.patch.dict(os.environ, self.env):
            store = ConfigStore()
        self.assertTrue(store.path.is_relative_to(self.tmp / "local"))
        self.assertFalse(any(p["enabled"] for p in store.load()["providers"].values()))
        self.assertFalse(store.path.exists())

    def test_corrupt_file_is_backed_up_and_never_enables(self):
        self.config.parent.mkdir()
        self.config.write_bytes(b'{"providers": {"codex": {"enabled": tr')
        damaged = ConfigStore(self.config)
        self.assertFalse(any(p["enabled"] for p in damaged.load()["providers"].values()))
        self.assertIn("손상", " ".join(damaged.warnings))
        self.assertEqual(self.cli("enable", "claude")[0], 0)
        backup = list(self.config.parent.glob("*.corrupt-*"))
        self.assertEqual(backup[0].read_bytes(), b'{"providers": {"codex": {"enabled": tr')
        self.assertTrue(ConfigStore(self.config).load()["providers"]["claude"]["enabled"])

    def test_bad_field_is_isolated_and_newer_version_is_kept(self):
        self.config.parent.mkdir()
        self.config.write_text(json.dumps({"strategy": "fast", "providers": {
            "codex": {"enabled": "yes"}, "claude": {"enabled": True, "model": "--bad"}, "agy": 3},
            "roles": {"code": "agy", "review": ["codex"], "docs": "nobody"}, "updates": 1}), encoding="utf-8")
        data = ConfigStore(self.config).load()
        # Choices of earlier versions stay in the file. Valid ones still decide who helps.
        self.assertEqual([team.helper_choice(data, r)["provider"] for r in ("code", "review", "docs")], ["agy", None, None])
        self.assertEqual([data["providers"][p]["enabled"] for p in ("codex", "claude", "agy")], [False, True, False])
        self.assertIsNone(data["providers"]["claude"]["model"])
        self.assertEqual(data["updates"], "off")
        self.assertEqual(data["strategy"], "fast")
        self.config.write_text('{"version": 99}', encoding="utf-8")
        with self.assertRaises(ConfigError):
            ConfigStore(self.config).update(lambda d: None)
        self.assertEqual(self.config.read_text(encoding="utf-8"), '{"version": 99}')

    def test_concurrent_writers_lose_nothing(self):
        errors = []

        def work(n):
            try:
                for i in range(5):
                    ConfigStore(self.config).update(lambda d: d.update({f"k{n}-{i}": i}))
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)
        threads = [threading.Thread(target=work, args=(n,)) for n in range(6)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(errors, [])
        data = ConfigStore(self.config).load()
        self.assertEqual(sum(k.startswith("k") for k in data), 30)
        self.assertEqual(list(self.config.parent.glob("*.tmp")), [])

    def test_concurrent_processes_and_failed_save(self):
        procs = [subprocess.Popen([sys.executable, "-m", DRIVER, "--config", str(self.config), "enable", p],
                                  cwd=self.project, env=self.env, stdout=subprocess.DEVNULL) for p in ("codex", "claude", "agy")]
        self.assertEqual([p.wait(30) for p in procs], [0, 0, 0])
        before = self.config.read_bytes()
        self.assertTrue(all(json.loads(before)["providers"][p]["enabled"] for p in ("codex", "claude", "agy")))
        with mock.patch("nexus_terminal.config.os.replace", side_effect=OSError("disk full")), \
                self.assertRaises(ConfigError):
            ConfigStore(self.config).update(lambda d: d.update(updates="auto"))
        self.assertEqual(self.config.read_bytes(), before)
        self.assertEqual(list(self.config.parent.glob("*.tmp")), [])


class PlannerTests(unittest.TestCase):
    def test_a_request_without_an_open_model_choice_is_refused(self):
        rows = {"codex": providers.parse_codex_catalog(json.dumps({"models": [
            {"slug": "top", "priority": 1, "supported_reasoning_levels": [{"effort": e} for e in ("low", "high")]}]})),
            "agy": providers.parse_agy_catalog("gemini-9-pro-high\tA\ngemini-9-pro-low\tB\n")}
        cfg = {"providers": {p: {"enabled": True} for p in config.PROVIDERS}}

        def plan(text="안녕", enabled=("codex", "agy"), **kw):
            return team.make_plan(text, cfg, list(enabled), rows.__getitem__, **kw)
        step = plan(provider="agy", model="gemini-9-pro", effort="low").stages[0]
        self.assertEqual((step.model, step.effort), ("gemini-9-pro-low", "low"))
        for kw in ({"model": "nope"}, {"model": "top", "effort": "xhigh"}, {"provider": "claude"}, {"text": " "},
                   {"text": "가" * (planner.MAX_REQUEST + 1)}, {"enabled": ()}):
            with self.subTest(list(kw)), self.assertRaises(planner.PlanError):
                plan(**kw)
        self.assertEqual([plan(access=mode).writes for mode in ("auto", "manual", "full", "read")], [True, True, True, False])

    def test_new_models_are_picked_up_without_code_changes(self):
        def agy(*families):
            return providers.parse_agy_catalog("\n".join(f"{f}-{e}\tx" for f in families for e in ("low", "high")))
        for families, want in ((("gemini-4-neon", "gemini-4-carbon"), "gemini-4-neon"),
                               (("gemini-4-neon", "gemini-5-argon"), "gemini-5-argon"),
                               (("gemini-9.5-a", "gemini-10-b", "gemini-10-b-flash"), "gemini-10-b"),
                               (("gemini-xenon", "gemini-4-neon"), "gemini-xenon")):
            with self.subTest(families):
                self.assertEqual(providers.pick_model("agy", agy(*families), "quality", "high")[0], want + "-high")
        new = json.dumps({"models": [
            {"slug": "gpt-old", "description": "Previous generation model", "priority": 2},
            {"slug": "gpt-next", "description": "New", "priority": 1,
             "supported_reasoning_levels": [{"effort": "high"}, {"effort": "ultra-new"}]}]})
        self.assertEqual(providers.pick_model("codex", providers.parse_codex_catalog(new), "quality", "high"), ("gpt-next", "high"))
        with self.assertRaisesRegex(ValueError, "목록에 없습니다"):
            providers.pick_model("codex", providers.parse_codex_catalog(new), "quality", "high", "gpt-retired")

    def test_history_is_bounded(self):
        history = []
        for i in range(9):
            history = planner.remember(history, f"q{i}", "a" * 9000)
        self.assertEqual((len(history), history[-1][0]), (4, "q8"))
        self.assertLess(len(history[-1][1]), 2600)

    def test_a_verdict_in_an_old_review_reads_as_text(self):
        self.assertEqual(planner.show_verdict("ok\nNEXUS_VERDICT: PASS"), "ok\n판정: 통과")
        self.assertEqual(planner.show_verdict("NEXUS_VERDICT: CHANGES"), "판정: 수정 필요")


class ProviderTests(Base):
    def test_child_env_drops_billing_and_endpoint_overrides(self):
        env = providers.child_env({k: "x" for k in (
            "PATH", "OPENAI_API_KEY", "openai_base_url", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK", "CLAUDECODE",
            "GEMINI_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS", "CODEX_API_KEY", "OTHER_API_KEY", "CODEX_HOME",
            "CLAUDE_CODE_GIT_BASH_PATH", "HTTPS_PROXY")})
        self.assertEqual(set(env), {"PATH", "CODEX_HOME", "CLAUDE_CODE_GIT_BASH_PATH", "HTTPS_PROXY"})

    def test_argv_is_safe_and_prompt_stays_out(self):
        evil = 'x" & calc.exe & --dangerously-skip-permissions'
        for name in ("codex", "claude", "agy"):
            for write in (False, True):
                argv, payload, _ = providers.build(name, ["exe"], model="m", effort="low", write=write, web=False,
                                                   cwd=str(self.project), prompt=evil)
                flat = " ".join(argv)
                self.assertNotIn("calc", flat)
                self.assertIn(b"calc", payload)
                self.assertNotRegex(flat, "danger|bypass|full-access|--trust|approve-for-me|useG1Credits.: true")
                self.assertIn({"codex": "workspace-write", "claude": "acceptEdits", "agy": "accept-edits"}[name]
                              if write else "", flat)
        argv = providers.build("codex", ["exe"], model=None, effort=None, write=False, web=False,
                               cwd=str(self.project), prompt="x")[0]
        self.assertIn("read-only", argv)

    @unittest.skipUnless(os.name == "nt", "Windows npm shim")
    def test_npm_shim_resolves_to_native_binary_not_project_folder(self):
        npm = self.tmp / "npm"
        native = npm / "node_modules/@openai/codex/node_modules/@openai/codex-win32-x64/vendor/x86_64-pc-windows-msvc/bin"
        native.mkdir(parents=True)
        (native / "codex.exe").write_bytes(b"")
        (npm / "codex.cmd").write_text("@echo off")
        (self.project / "codex.exe").write_bytes(b"")
        # A client can also be at the place its own installer uses, whatever PATH says.
        with mock.patch.dict(os.environ, {"PATH": f".;{npm}", "USERPROFILE": str(self.tmp), "LOCALAPPDATA": str(self.tmp)}), \
                mock.patch("nexus_terminal.providers.platform.machine", return_value="AMD64"):
            os.environ.pop("NEXUS_TERMINAL_CODEX_EXE", None)
            self.assertEqual(providers.command("codex"), [str(native / "codex.exe")])
            with self.assertRaises(providers.CliMissing):
                providers.command("claude")

    def feed(self, name, *events, model=None):
        col = providers.Collector(name, model)
        for e in events:
            col.feed(e if isinstance(e, str) else json.dumps(e))
        return col

    def test_event_edges(self):
        self.assertEqual(self.feed("claude", {"type": "rate_limit_event", "rate_limit_info": {"isUsingOverage": True}}).fatal[0], "paid")
        self.assertEqual(self.feed("claude", {"type": "rate_limit_event", "rate_limit_info": {"status": "rejected"}}).fatal[0], "quota")
        self.assertIsNone(self.feed("claude", {"type": "system", "subtype": "init", "model": "claude-opus-5-6"}, model="opus").fatal)
        init = {"type": "system", "subtype": "init", "model": "claude-nova-7"}
        self.assertIsNone(self.feed("claude", init, model="nova").fatal)
        self.assertEqual(self.feed("claude", init, model="opus").fatal[0], "switched")
        self.assertEqual(self.feed("agy", {"event": "init", "init": {"model": "b"}}, model="a").fatal[0], "switched")
        self.assertEqual(self.feed("agy", {"event": "step_update", "step_update": {
            "tool_name": "run_command", "state": "ERROR", "error": "denied by policy"}}).denials, ["run_command"])
        col = self.feed("codex", "junk", "[]", {"type": "item.completed"}, {"type": "error", "message": "Reconnecting"},
                        {"type": "item.completed", "item": {"type": "agent_message", "text": "ok"}}, {"type": "turn.completed"})
        self.assertTrue(col.success and col.text == "ok" and col.fatal is None)

    def test_text_safety(self):
        self.assertEqual(textutil.clean("a\x1b]0;t\x07\x1b[2Jb\x9bc\u202ed"), "abcd")
        self.assertNotRegex(textutil.redact("me@example.com sk-abcdefghijkl Bearer abcdefghijk"), "me@|sk-a|abcdefghijk")


class EndToEndTests(Base):
    def test_a_turn_contacts_only_the_service_that_answers(self):
        self.cli("enable", "codex", "claude", "agy")
        self.assertEqual(self.cli("run", "안녕")[0], 0)
        self.assertEqual({c["name"] for c in self.calls()}, {"codex"})

    def test_disabled_services_are_never_contacted(self):
        self.assertEqual(self.cli("run", "안녕")[0], USAGE)
        self.assertEqual(self.calls(), [])
        self.cli("enable", "claude")
        self.assertEqual(self.cli("run", "로그인 기능 만들어줘", "--write")[0], 0)
        self.assertEqual(self.cli("run", "안녕", "--provider", "codex")[0], USAGE)
        self.assertEqual({c["name"] for c in self.calls()}, {"claude"})

    def test_status_hides_account_and_rejects_api_key_login(self):
        self.cli("enable", "codex", "claude", "agy")
        self.state(codex={"auth": "api"}, agy={"auth": "none"})
        with mock.patch.dict(os.environ, self.env):
            found = {name: providers.probe(name, str(self.project)) for name in ("codex", "claude", "agy")}
        self.assertEqual({k: v.state for k, v in found.items()}, {"codex": "paid", "claude": "ready", "agy": "login"})
        self.assertNotRegex(repr(found), "example.com|Secret Org|sk-")
        self.assertEqual(self.cli("run", "안녕", "--provider", "codex")[0], app.FAILED)
        self.assertEqual(self.turns(), [])

    def test_missing_cli(self):
        self.cli("enable", "codex")
        code, _, err = self.cli("run", "안녕", env={"NEXUS_TERMINAL_CODEX_EXE": ""})
        self.assertEqual(code, app.FAILED)
        self.assertIn("설치되어 있지 않습니다", err)

    def test_a_turn_runs_in_the_project_without_billing_keys(self):
        self.cli("enable", "claude")
        code, out, _ = self.cli("run", "로그인 기능 만들어줘", "--write", env={"OPENAI_API_KEY": "k", "ANTHROPIC_API_KEY": "k"})
        self.assertEqual(code, 0)
        turn, = self.turns()
        self.assertEqual(Path(turn["cwd"]), self.project)
        self.assertFalse([k for k in turn["env"] if "API_KEY" in k])
        self.assertNotIn("\x1b", out)

    def updates(self):
        return [c["name"] for c in self.calls() if c["args"] == ["update"]]

    def test_update_uses_the_official_updater(self):
        with mock.patch.dict(os.environ, {**self.env, "OPENAI_API_KEY": "k"}):
            def update(name):
                return providers.update(name, str(self.project))
            for name in ("codex", "claude"):
                self.assertIn("1.9.0 → 1.10.0", update(name)[1])
            self.assertFalse([k for c in self.calls() for k in c["env"] if "API_KEY" in k])
            self.assertIn("최신 버전입니다 (1.10.0)", update("codex")[1])
            self.assertEqual(self.updates(), ["codex", "claude"])
            self.state(codex={"latest": ""}, claude={"mode": "badupdate"})
            self.assertEqual({update("codex")[0], update("claude")[0]} & {"current", "updated"}, set())
        self.assertEqual(self.updates(), ["codex", "claude", "claude"])

    def test_auto_update_daily_off_busy_and_locked(self):
        self.cli("enable", "claude")
        store = ConfigStore(self.config)
        store.update(lambda d: d.update(updates="auto"))
        session = app.Session(ConfigStore(self.config), str(self.project))
        stamp = self.config.with_name("config.json.update-check")
        with mock.patch.dict(os.environ, self.env):
            with mock.patch("nexus_terminal.providers._busy", return_value=True):
                session.auto_update()
            self.assertEqual((self.updates(), stamp.exists()), ([], False))
            with file_lock(self.config.with_name("config.json.update-lock"), 0):
                session.auto_update()
            self.assertEqual((self.updates(), stamp.exists()), ([], False))
            session._catalogs["claude"] = (time.monotonic(), ["old"])
            session.auto_update()
            session.auto_update()
            self.assertEqual(self.updates(), ["claude"])
            self.assertNotIn("claude", session._catalogs)
            os.utime(stamp, (time.time() - 90_000,) * 2)
            store.update(lambda d: d.update(updates="off"))
            session.auto_update()
            self.assertEqual(self.updates(), ["claude"])
            store.update(lambda d: d.update(updates="auto"))
            self.state(claude={"mode": "badupdate"})
            session.auto_update()  # failure is reported and does not raise
        self.assertEqual(self.updates(), ["claude", "claude"])

    @unittest.skipUnless(os.name == "nt", "Windows file sharing")
    def test_running_program_is_detected(self):
        self.assertTrue(providers._busy(sys.executable))
        self.assertFalse(providers._busy(str(self.bin / "codex.py")))

    def test_agy_turn(self):
        self.cli("enable", "agy")
        code, out, _ = self.cli("run", "최신 동향 조사해줘")
        self.assertEqual(code, 0)
        self.assertIn("agy 답변 빨강", out)
        self.assertIn("gemini-9-pro-medium", self.turns()[0]["args"])

    def test_failures_stop_without_retry_or_switch(self):
        self.cli("enable", "claude", "codex", "agy")
        for name, mode, text in (("codex", "quota", "한도"), ("claude", "quota", "한도"), ("agy", "quota", "한도"),
                                 ("codex", "noend", "완료 신호"), ("claude", "paid", "유료"),
                                 ("claude", "switch", "선택하지 않은 모델")):
            with self.subTest(name=name, mode=mode):
                shutil.rmtree(self.bin / "calls", ignore_errors=True)
                self.state(**{name: {"mode": mode}})
                code, out, err = self.cli("run", "안녕", "--provider", name)
                self.assertEqual(code, app.FAILED)
                self.assertIn(text, err)
                self.assertNotIn("example.com", out + err)
                self.assertEqual([t["name"] for t in self.turns()], [name])

    def test_blocked_permission_is_reported(self):
        self.cli("enable", "claude")
        self.state(claude={"mode": "denied"})
        code, _, err = self.cli("run", "로그인 기능 만들어줘", "--write")
        self.assertEqual(code, app.FAILED)
        self.assertIn("npm test", err)

    def plan(self, session, text, access="read", **kw):
        cfg = session.config()
        return team.make_plan(text, cfg, session.enabled(cfg), session.catalog, access=access, **kw)

    def test_second_writer_in_same_folder_is_refused(self):
        self.cli("enable", "claude")
        session = app.Session(ConfigStore(self.config), str(self.project))
        with mock.patch.dict(os.environ, self.env), mock.patch("tempfile.tempdir", str(self.tmp)):
            plan = self.plan(session, "로그인 기능 만들어줘", "auto")
            with mock.patch.object(session, "_execute", side_effect=lambda *a: self.cli("run", plan.request, "--write")[0]):
                self.assertEqual(session.execute(plan), app.FAILED)
        self.assertEqual(self.turns(), [])

    def test_disabled_between_approval_and_send(self):
        self.cli("enable", "claude", "codex")
        session = app.Session(ConfigStore(self.config), str(self.project))
        with mock.patch.dict(os.environ, self.env):
            plan = self.plan(session, "안녕", provider="codex")
            self.cli("disable", "codex")
            self.assertEqual(session.execute(plan), app.FAILED)
        self.assertEqual(self.turns(), [])

    def test_cancel_and_timeout_stop_the_whole_tree(self):
        self.state(codex={"mode": "tree"})

        def progress(text):
            if "started" in text:
                raise KeyboardInterrupt

        spawned = []
        child_type = process.Child

        def track_child(*args, **kwargs):
            child = child_type(*args, **kwargs)
            spawned.append(child.proc)
            return child

        with mock.patch.dict(os.environ, self.env), mock.patch.object(process, "Child", track_child):
            start = time.monotonic()
            res = providers.run("codex", model=None, effort=None, write=False, web=False, cwd=str(self.project),
                                prompt="x", progress=progress)
            self.assertEqual(res.kind, "cancel")
            pid = int((self.bin / "grandchild.pid").read_text())
            deadline = time.monotonic() + 5
            while self.alive(pid) and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertFalse(self.alive(pid))
            self.state(codex={"mode": "hang"})
            res = providers.run("codex", model=None, effort=None, write=False, web=False, cwd=str(self.project),
                                prompt="x", timeout=1)
            self.assertEqual(res.kind, "timeout")
            self.assertLess(time.monotonic() - start, 30)
            self.assertEqual(len(spawned), 2)
            for proc in spawned:
                self.assertIsNotNone(proc.poll())
                for pipe in (proc.stdin, proc.stdout, proc.stderr):
                    self.assertTrue(pipe.closed)

    @staticmethod
    def alive(pid):
        if os.name != "nt":
            try:
                os.kill(pid, 0)
                return True
            except OSError:
                return False
        import ctypes
        k = ctypes.WinDLL("kernel32")
        k.OpenProcess.restype = ctypes.c_void_p
        handle = k.OpenProcess(0x100000, False, pid)
        if not handle:
            return False
        try:
            return k.WaitForSingleObject(ctypes.c_void_p(handle), 0) == 258
        finally:
            k.CloseHandle(ctypes.c_void_p(handle))


if __name__ == "__main__":
    unittest.main()
