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
from pathlib import Path
from unittest import mock

from nexus_terminal import app, config, planner, process, providers, textutil
from nexus_terminal.config import ConfigError, ConfigStore, file_lock

ROOT = Path(__file__).resolve().parents[2]
FAKE = Path(__file__).with_name("fake_cli.py")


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

    def calls(self, name=None):
        rows = [json.loads(p.read_text(encoding="utf-8")) for p in sorted((self.bin / "calls").glob("*.json"))]
        return [r for r in rows if name in (None, r["name"])]

    def turns(self, name=None):
        return [r for r in self.calls(name) if "prompt" in r]

    def cli(self, *args, stdin="", env=None):
        done = subprocess.run([sys.executable, "-m", "nexus_terminal", "--config", str(self.config), *args],
                              cwd=self.project, env={**self.env, **(env or {})}, input=stdin.encode("utf-8"),
                              capture_output=True, timeout=60)
        out, err = done.stdout.decode("utf-8"), done.stderr.decode("utf-8")
        self.assertNotIn("Traceback", out + err)
        return done.returncode, out, err


class ConfigTests(Base):
    def test_default_is_all_off_outside_workspace(self):
        with mock.patch.dict(os.environ, self.env):
            store = ConfigStore()
        self.assertTrue(store.path.is_relative_to(self.tmp / "local"))
        self.assertFalse(any(p["enabled"] for p in store.load()["providers"].values()))
        self.assertFalse(store.path.exists())

    def test_corrupt_file_is_backed_up_and_never_enables(self):
        self.config.parent.mkdir()
        self.config.write_bytes(b'{"providers": {"codex": {"enabled": tr')
        self.assertIn("손상", self.cli("status")[2])
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.cli("enable", "claude")[0], 0)
        backup = list(self.config.parent.glob("*.corrupt-*"))
        self.assertEqual(backup[0].read_bytes(), b'{"providers": {"codex": {"enabled": tr')
        self.assertTrue(ConfigStore(self.config).load()["providers"]["claude"]["enabled"])

    def test_bad_field_is_isolated_and_newer_version_is_kept(self):
        self.config.parent.mkdir()
        self.config.write_text(json.dumps({"strategy": "fast", "extra": 1, "providers": {
            "codex": {"enabled": "yes"}, "claude": {"enabled": True, "model": "--bad"}, "agy": 3},
            "roles": {"code": "agy", "review": ["codex"], "docs": "nobody"}, "updates": 1}), encoding="utf-8")
        data = ConfigStore(self.config).load()
        self.assertEqual((data["roles"]["code"], data["roles"]["review"], data["roles"]["docs"]), ("agy", None, None))
        self.assertEqual([data["providers"][p]["enabled"] for p in ("codex", "claude", "agy")], [False, True, False])
        self.assertIsNone(data["providers"]["claude"]["model"])
        self.assertEqual(data["updates"], "off")
        self.assertEqual((data["strategy"], data["extra"]), ("fast", 1))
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
        procs = [subprocess.Popen([sys.executable, "-m", "nexus_terminal", "enable", p, "--config", str(self.config)],
                                  cwd=self.project, env=self.env, stdout=subprocess.DEVNULL) for p in ("codex", "claude", "agy")]
        self.assertEqual([p.wait(30) for p in procs], [0, 0, 0])
        before = self.config.read_bytes()
        self.assertTrue(all(json.loads(before)["providers"][p]["enabled"] for p in ("codex", "claude", "agy")))
        with mock.patch("nexus_terminal.config.os.replace", side_effect=OSError("disk full")), \
                self.assertRaises(ConfigError):
            ConfigStore(self.config).update(lambda d: d.update(strategy="fast"))
        self.assertEqual(self.config.read_bytes(), before)
        self.assertEqual(list(self.config.parent.glob("*.tmp")), [])


class PlannerTests(unittest.TestCase):
    CATALOG = {"codex": providers.parse_codex_catalog(json.dumps({"models": [
        {"slug": "top", "description": "Most capable", "priority": 1,
         "supported_reasoning_levels": [{"effort": e} for e in ("low", "medium", "high")]},
        {"slug": "small", "description": "Fast and affordable", "priority": 2,
         "supported_reasoning_levels": [{"effort": "low"}]}]})),
        "claude": providers.claude_aliases(),
        "agy": providers.parse_agy_catalog("gemini-9-pro-high\tA\ngemini-9-pro-low\tB\ngemini-9-flash-low\tC\n")}

    def plan(self, text, ready=("codex", "claude", "agy"), **kw):
        return planner.make_plan(text, list(ready), self.CATALOG.__getitem__, kw.pop("prefs", {}), **kw)

    def test_classification(self):
        for text, want in {
            "파이썬이 뭐야?": ["question"], "로그인 버그 고쳐줘, 단 API는 변경하지 마": ["code"],
            "코드 수정하지 말고 구조만 설명해줘": ["question"], "이 함수를 어떻게 구현해?": ["question"],
            "로그인 기능 만들어줘": ["code"], "이 코드 리뷰해줘": ["review"], "README 파일 업데이트해줘": ["docs"],
            "최신 AI 동향 조사해줘": ["research"], "시장 조사해서 보고서 작성해줘": ["research", "docs"],
            "implement a login page": ["code"], "코드 검토하고 버그 수정해줘": ["code"],
            "how do I implement a queue?": ["question"], "Don't modify files, just review the code": ["review"],
        }.items():
            with self.subTest(text):
                self.assertEqual(planner.classify(text)[0], want)

    def test_read_only_requests_never_get_write_access(self):
        for text in ("파일은 수정하지 말고 README 문서 요약해줘", "코드를 바꾸지 말고 문제만 찾아줘", "안녕", "이 코드 리뷰해줘"):
            with self.subTest(text):
                self.assertFalse(self.plan(text).writes)

    def test_code_is_reviewed_by_another_service(self):
        plan = self.plan("복잡한 로그인 기능 만들어줘")
        self.assertEqual([(s.provider, s.write, s.only_if_issues) for s in plan.stages],
                         [("claude", True, False), ("codex", False, False), ("claude", True, True), ("codex", False, True)])
        self.assertEqual(plan.stages[0].model, "opus")
        self.assertEqual([s.provider for s in self.plan("로그인 기능 만들어줘", ready=["agy"]).stages], ["agy"] * 4)

    def test_strategy_and_difficulty_change_model(self):
        self.assertEqual(self.plan("안녕", ["claude"], strategy="economy").stages[0].model, "haiku")
        self.assertEqual(self.plan("안녕", ["claude"], strategy="quality", difficulty="hard").stages[0].model, "opus")
        small = self.plan("안녕", ["codex"], strategy="economy").stages[0]
        self.assertEqual((small.model, small.effort), ("small", "low"))
        self.assertEqual(self.plan("안녕", ["agy"], strategy="economy").stages[0].model, "gemini-9-flash-low")
        self.assertEqual(self.plan("안녕", ["agy"], strategy="quality").stages[0].model, "gemini-9-pro-high")

    def test_manual_choice_and_rejections(self):
        with self.assertRaises(planner.PlanError):
            self.plan("안녕", ["codex"], prefs={"codex": {"model": "top", "effort": "xhigh"}})
        s = self.plan("안녕", ["codex"], prefs={"codex": {"model": "top", "effort": "high"}}).stages[0]
        self.assertEqual((s.model, s.effort), ("top", "high"))
        s = self.plan("안녕", provider="agy", model="gemini-9-pro", effort="low").stages[0]
        self.assertEqual((s.model, s.effort), ("gemini-9-pro-low", "low"))
        for kw in ({"provider": "codex", "model": "nope"}, {"model": "top"}, {"provider": "claude", "model": "a b"}):
            with self.subTest(kw), self.assertRaises(planner.PlanError):
                self.plan("안녕", **kw)
        with self.assertRaises(planner.PlanError):
            self.plan("가" * (planner.MAX_REQUEST + 1))

    def test_auto_keeps_a_quality_floor_for_real_work(self):
        for text in ("오타 고쳐줘", "이 코드 간단히 리뷰해줘", "간단한 README 파일 작성해줘"):
            for strategy in ("auto", "balanced", "quality"):
                with self.subTest(text, strategy=strategy):
                    for s in self.plan(text, ["claude"], strategy=strategy).stages:
                        self.assertNotEqual(s.model, "haiku")
                        self.assertNotEqual(s.effort, "low")
        # Saving modes still verify hard work, and say so when they do not verify.
        self.assertEqual(len(self.plan("복잡한 로그인 기능 만들어줘", strategy="economy").stages), 4)
        light = self.plan("로그인 기능 만들어줘", strategy="fast")
        self.assertEqual(len(light.stages), 1)
        self.assertIn("검토를 생략", " ".join(light.notes))

    def test_manual_choice_is_kept_and_compensated(self):
        weak = self.plan("오타 고쳐줘", prefs={"claude": {"model": "haiku"}})
        self.assertEqual((weak.stages[0].model, weak.stages[0].effort), ("haiku", "high"))
        self.assertEqual([s.provider for s in weak.stages], ["claude", "codex", "claude", "codex"])
        self.assertIn("작거나 이전 세대", " ".join(weak.notes))
        fixed = self.plan("로그인 기능 만들어줘", prefs={"claude": {"model": "opus", "effort": "low"}})
        self.assertEqual((fixed.stages[0].model, fixed.stages[0].effort), ("opus", "low"))
        self.assertIn("권장 강도 medium보다 낮습니다", " ".join(fixed.notes))
        strong = self.plan("로그인 기능 만들어줘", prefs={"claude": {"model": "opus"}, "codex": {"model": "top"}})
        self.assertEqual((strong.notes, strong.stages[0].effort), ([], "medium"))
        self.assertIn("작거나 이전 세대", " ".join(self.plan("이 코드 리뷰해줘", prefs={"codex": {"model": "small"}}).notes))
        self.assertEqual(self.plan("안녕", ["claude"], prefs={"claude": {"model": "haiku"}}).notes, [])

    def test_follow_up_stages_run_only_when_needed(self):
        plan = self.plan("로그인 기능 만들어줘")
        def done(*pairs):
            return [{"role": plan.stages[i].role, "text": t} for i, t in pairs]
        passed, failed = "ok\nNEXUS_VERDICT: PASS", "bad\nNEXUS_VERDICT: CHANGES"
        self.assertTrue(planner.skip_stage(plan, 2, done((0, "x"), (1, passed))))
        self.assertTrue(planner.skip_stage(plan, 3, done((0, "x"), (1, passed))))
        self.assertFalse(planner.skip_stage(plan, 2, done((0, "x"), (1, "no verdict"))))
        # An author echoing PASS cannot approve its own fix.
        self.assertFalse(planner.skip_stage(plan, 3, done((0, "x"), (1, failed), (2, passed))))
        self.assertIsNone(planner.unresolved(done((1, failed), (3, passed))))
        self.assertTrue(planner.unresolved(done((3, "no verdict"))))
        asks = [("NEXUS_VERDICT" in planner.build_prompt(plan, i, [], [])) for i in range(4)]
        self.assertEqual(asks, [False, True, False, True])
        docs = self.plan("README.md를 작성하고 검토해줘")
        self.assertEqual([s.kind for s in docs.stages], ["docs", "review", "docs", "review"])
        blocked = [{"role": "r", "provider": "claude", "text": "t", "files": [], "denials": ["Bash npm test"]}]
        self.assertIn("확인되지 않음): Bash npm test", planner.build_prompt(plan, 1, blocked, []))

    def test_chosen_roles_and_auto_mix(self):
        text = "복잡한 로그인 기능 만들고 README 문서 작성해줘"

        def owners(**kw):
            return [(s.kind, s.provider, s.assigned) for s in self.plan(text, **kw).stages]
        self.assertEqual(owners(roles={"code": "agy", "review": "claude", "docs": "codex"}), [
            ("code", "agy", True), ("review", "claude", True), ("code", "agy", True), ("review", "claude", True),
            ("docs", "codex", True)])
        # Automatic roles still pick a reviewer other than the chosen author.
        self.assertEqual(owners(roles={"code": "codex"})[:2], [("code", "codex", True), ("review", "claude", False)])
        self.assertEqual(owners(roles={"code": "agy"}, assign={"code": None}), owners())
        self.assertEqual(owners(roles={"code": "agy"}, assign={"code": "codex"})[0], ("code", "codex", True))
        same = self.plan(text, roles={"code": "claude", "review": "claude"})
        self.assertIn("독립적인 검토는 아닙니다", " ".join(same.notes))
        only = self.plan(text, provider="agy", roles={"code": "claude"})
        self.assertEqual({s.provider for s in only.stages}, {"agy"})
        self.assertIn("저장된 역할 지정을 적용하지 않습니다", " ".join(only.notes))
        self.assertEqual(len(self.plan("이 코드 리뷰해줘", strategy="quality", roles={"review": "agy"}).stages), 1)

    def test_unavailable_chosen_role_is_never_substituted(self):
        with self.assertRaisesRegex(planner.PlanError, "Codex"):
            self.plan("로그인 기능 만들어줘", ["claude"], roles={"review": "codex"})
        with self.assertRaises(planner.PlanError):
            self.plan("로그인 기능 만들어줘", provider="claude", assign={"code": "agy"})
        self.assertEqual(self.plan("안녕", ["claude"], roles={"review": "codex"}).stages[0].provider, "claude")

    def test_role_text(self):
        self.assertEqual(app.parse_roles("코드 = 클로드, 리뷰=코덱스 문서=자동"), {"code": "claude", "review": "codex", "docs": None})
        self.assertEqual(app.parse_roles("docs 반중력"), {"docs": "agy"})
        self.assertEqual(app.parse_roles("자동"), dict.fromkeys(config.ROLES))
        self.assertEqual(set(app.parse_roles("전체=codex").values()), {"codex"})
        self.assertEqual(set(config.ROLES), set(planner.KINDS))
        for bad in ("코드=", "코드=메롱", "이상=claude", "claude", "코드"):
            with self.subTest(bad), self.assertRaises(ValueError):
                app.parse_roles(bad)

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
        with self.assertRaisesRegex(ValueError, "model codex auto"):
            providers.pick_model("codex", providers.parse_codex_catalog(new), "quality", "high", "gpt-retired")

    def test_context_is_bounded(self):
        plan = self.plan("복잡한 로그인 기능 만들어줘")
        results = [{"role": "r", "provider": "claude", "text": "x" * 90_000, "files": []}] * 2
        prompt = planner.build_prompt(plan, 2, results, [])
        self.assertLess(len(prompt), planner.CONTEXT_LIMIT + 2000)
        self.assertIn("생략", prompt)
        history = []
        for i in range(9):
            history = planner.remember(history, f"q{i}", "a" * 9000)
        self.assertEqual((len(history), history[-1][0]), (4, "q8"))
        self.assertLess(len(history[-1][1]), 2600)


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
        with mock.patch.dict(os.environ, {"PATH": f".;{npm}"}), \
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
    def test_uncertain_review_never_starts_another_writer(self):
        self.cli("enable", "codex", "claude", "agy")
        self.state(codex={"verdict": "UNKNOWN"})
        rc, _, _ = self.cli("run", "복잡한 앱 구현해줘. README 문서도 작성해줘", "--yes")
        self.assertEqual(rc, app.FAILED)
        self.assertEqual([t["name"] for t in self.turns()], ["claude", "codex"])

    def test_question_does_not_probe_unrelated_services(self):
        self.cli("enable", "codex", "claude", "agy")
        self.assertEqual(self.cli("plan", "안녕")[0], 0)
        self.assertEqual({c["name"] for c in self.calls()}, {"codex"})

    def test_pinned_small_author_still_gets_requested_review(self):
        self.cli("enable", "claude", "codex", "agy")
        self.assertEqual(self.cli("model", "claude", "haiku", "--effort", "low")[0], 0)
        self.assertEqual(self.cli("role", "review", "codex")[0], 0)
        rc, msg, _ = self.cli("plan", "간단한 앱 만들어줘")
        self.assertEqual(rc, 0)
        self.assertIn("변경 검토: Codex", msg)

    def test_failed_recheck_cannot_advance_to_documentation(self):
        self.cli("enable", "claude", "codex", "agy")
        self.state(codex={"verdict": "CHANGES", "final": "CHANGES"})
        rc, _, _ = self.cli("run", "로그인 기능 구현하고 README 문서 작성해줘", "--yes")
        self.assertEqual(rc, app.UNRESOLVED)
        self.assertEqual([t["name"] for t in self.turns()], ["claude", "codex"] * 2)

    def test_disabled_services_are_never_contacted(self):
        code, out, _ = self.cli("status")
        self.assertEqual((code, out.count("꺼짐")), (0, 3))
        self.assertEqual(self.cli("run", "안녕", "--yes")[0], app.NO_SERVICE)
        for args in (("login", "codex"), ("models", "agy"), ("open", "claude")):
            self.assertEqual(self.cli(*args)[0], app.USAGE)
        self.assertEqual(self.calls(), [])
        self.cli("enable", "claude")
        self.assertEqual(self.cli("run", "로그인 기능 만들어줘", "--yes")[0], 0)
        self.assertEqual({c["name"] for c in self.calls()}, {"claude"})
        self.assertEqual(self.cli("plan", "안녕", "--provider", "codex")[0], app.USAGE)
        self.assertEqual({c["name"] for c in self.calls()}, {"claude"})

    def test_status_hides_account_and_rejects_api_key_login(self):
        self.cli("enable", "codex", "claude", "agy")
        self.state(codex={"auth": "api"}, agy={"auth": "none"})
        code, out, err = self.cli("status", "--json")
        states = {k: v["state"] for k, v in json.loads(out)["providers"].items()}
        self.assertEqual(states, {"codex": "paid", "claude": "ready", "agy": "login"})
        self.assertNotRegex(out + err, "example.com|Secret Org|sk-")
        self.assertEqual(self.cli("run", "안녕", "--provider", "codex", "--yes")[0], app.NO_SERVICE)
        self.assertEqual(self.turns(), [])

    def test_missing_cli(self):
        self.cli("enable", "codex")
        out = self.cli("status", env={"NEXUS_TERMINAL_CODEX_EXE": ""})[1]
        self.assertIn("설치되어 있지 않습니다", out)

    def test_login_uses_official_ui(self):
        self.cli("enable", "claude", "codex", "agy")
        for name, args in (("claude", ["auth", "login", "--claudeai"]), ("codex", ["login"]), ("agy", ["login"])):
            code, out, _ = self.cli("login", name)
            self.assertEqual(code, 0)
            self.assertIn("OFFICIAL LOGIN UI", out)
            self.assertIn(args, [c["args"] for c in self.calls(name)])

    def test_plan_sends_nothing_and_run_needs_approval(self):
        self.cli("enable", "claude", "codex")
        code, out, _ = self.cli("plan", "로그인 기능 만들어줘")
        self.assertEqual(code, 0)
        self.assertRegex(out, "코드 작성: Claude / 모델 sonnet / 강도 medium")
        self.assertRegex(out, "변경 검토: Codex / 모델 gpt-mid / 강도 medium / 읽기 전용")
        self.assertEqual(self.cli("run", "안녕")[0], app.DECLINED)
        self.assertEqual(self.cli("run", "안녕", stdin="n\n")[0], app.DECLINED)
        self.assertEqual(self.turns(), [])
        self.assertEqual(self.cli("run", "안녕", stdin="y\n")[0], 0)
        self.assertEqual(len(self.turns()), 1)

    def test_serial_collaboration_with_context(self):
        self.cli("enable", "claude", "codex")
        self.state(codex={"verdict": "CHANGES", "final": "PASS", "text": "빈 비밀번호 문제"})
        code, out, _ = self.cli("run", "복잡한 로그인 기능 만들어줘", "--yes",
                                env={"OPENAI_API_KEY": "k", "ANTHROPIC_API_KEY": "k"})
        self.assertEqual(code, 0)
        turns = self.turns()
        self.assertEqual([t["name"] for t in turns], ["claude", "codex", "claude", "codex"])
        self.assertIn("바뀐 파일: app.py", turns[1]["prompt"])
        self.assertIn("빈 비밀번호 문제", turns[2]["prompt"])
        self.assertNotIn("NEXUS_VERDICT", turns[2]["prompt"])
        self.assertTrue(all(Path(t["cwd"]) == self.project for t in turns))
        self.assertFalse([k for t in turns for k in t["env"] if "API_KEY" in k])
        self.assertIn("판정: 수정 필요", out)
        self.assertNotIn("\x1b", out)
        self.state(codex={"verdict": "PASS"})
        self.assertIn("건너뜁니다", self.cli("run", "복잡한 로그인 기능 만들어줘", "--yes")[1])
        self.assertEqual(len(self.turns()), 6)

    def test_remaining_problem_is_not_reported_as_success(self):
        self.cli("enable", "claude", "codex")
        self.state(codex={"verdict": "CHANGES"})
        code, _, err = self.cli("run", "로그인 기능 만들어줘", "--yes")
        self.assertEqual(code, app.UNRESOLVED)
        self.assertIn("최종 확인을 통과하지 못했습니다", err)
        self.assertEqual([t["name"] for t in self.turns()], ["claude", "codex"] * 2)  # one fix, no endless loop

    def updates(self):
        return [c["name"] for c in self.calls() if c["args"] == ["update"]]

    def test_update_command_uses_official_updater_for_enabled_only(self):
        self.assertEqual(self.cli("update")[0], app.USAGE)
        self.cli("enable", "codex", "claude")
        self.assertEqual(self.cli("update", "agy")[0], app.USAGE)
        self.assertEqual(self.calls(), [])
        code, out, _ = self.cli("update", env={"OPENAI_API_KEY": "k"})
        self.assertEqual(code, 0)
        self.assertEqual(out.count("1.9.0 → 1.10.0"), 2)
        self.assertFalse([k for c in self.calls() for k in c["env"] if "API_KEY" in k])
        self.assertIn("최신 버전입니다 (1.10.0)", self.cli("update", "codex")[1])
        self.assertEqual(self.updates(), ["codex", "claude"])
        self.state(codex={"latest": ""}, claude={"mode": "badupdate"})
        self.assertEqual(self.cli("update", "codex")[0], app.FAILED)
        self.assertEqual(self.cli("update", "claude")[0], app.FAILED)
        self.assertEqual(self.updates(), ["codex", "claude", "claude"])

    def test_auto_update_daily_off_busy_and_locked(self):
        self.cli("enable", "claude")
        self.assertEqual(self.cli("update", "auto")[0], 0)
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
            self.assertEqual(session.update(["끄기"]), 0)
            session.auto_update()
            self.assertEqual(self.updates(), ["claude"])
            session.update(["자동"])
            self.state(claude={"mode": "badupdate"})
            session.auto_update()  # failure is reported and does not raise
        self.assertEqual(self.updates(), ["claude", "claude"])
        self.cli(stdin="/종료\n")  # piped sessions never install anything
        self.assertEqual(len(self.updates()), 2)

    def test_auto_update_runs_only_at_a_real_terminal(self):
        self.cli("enable", "claude")
        for tty in (True, False):
            session = app.Session(ConfigStore(self.config), str(self.project))
            with mock.patch.dict(os.environ, self.env), mock.patch("sys.stdin") as stdin, \
                    mock.patch("builtins.input", side_effect=EOFError), mock.patch.object(session, "auto_update") as auto:
                stdin.isatty.return_value = tty
                self.assertEqual(app.Terminal(session).loop(), 0)
            self.assertEqual(auto.call_count, int(tty))

    @unittest.skipUnless(os.name == "nt", "Windows file sharing")
    def test_running_program_is_detected(self):
        self.assertTrue(providers._busy(sys.executable))
        self.assertFalse(providers._busy(str(self.bin / "codex.py")))

    def test_agy_turn(self):
        self.cli("enable", "agy")
        code, out, _ = self.cli("run", "최신 동향 조사해줘", "--yes")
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
                code, out, err = self.cli("run", "안녕", "--provider", name, "--yes")
                self.assertEqual(code, app.FAILED)
                self.assertIn(text, err)
                self.assertNotIn("example.com", out + err)
                self.assertEqual([t["name"] for t in self.turns()], [name])

    def test_blocked_permission_is_reported(self):
        self.cli("enable", "claude")
        self.state(claude={"mode": "denied"})
        code, _, err = self.cli("run", "로그인 기능 만들어줘", "--yes")
        self.assertEqual(code, app.FAILED)
        self.assertIn("npm test", err)
        self.assertIn("일부 바뀌었을 수 있습니다", err)

    def test_second_writer_in_same_folder_is_refused(self):
        self.cli("enable", "claude")
        session = app.Session(ConfigStore(self.config), str(self.project))
        with mock.patch.dict(os.environ, self.env), mock.patch("tempfile.tempdir", str(self.tmp)):
            plan = session.plan("로그인 기능 만들어줘")
            with mock.patch.object(session, "_execute", side_effect=lambda *a: self.cli("run", plan.request, "--yes")):
                code, _, err = session.execute(plan)
        self.assertEqual(code, app.FAILED)
        self.assertIn("다른 Nexus 터미널", err)
        self.assertEqual(self.turns(), [])

    def test_disabled_between_approval_and_send(self):
        self.cli("enable", "claude", "codex")
        session = app.Session(ConfigStore(self.config), str(self.project))
        with mock.patch.dict(os.environ, self.env):
            plan = session.plan("안녕", provider="codex")
            self.cli("disable", "codex")
            self.assertEqual(session.execute(plan), app.FAILED)
        self.assertEqual(self.turns(), [])

    def test_retry_keeps_finished_stages(self):
        self.cli("enable", "claude", "codex")
        self.state(codex={"mode": "quota"})
        session = app.Session(ConfigStore(self.config), str(self.project))
        self.addCleanup(session.close)
        with mock.patch.dict(os.environ, self.env):
            self.assertEqual(session.execute(session.plan("로그인 기능 만들어줘")), app.FAILED)
            plan, index, results = session.pending
            self.assertEqual((index, len(results)), (1, 1))
            self.state()
            with mock.patch("builtins.input", return_value="y"):
                app.Terminal(session).retry()
        self.assertEqual([t["name"] for t in self.turns()], ["claude", "codex", "codex"])
        self.assertIsNone(session.pending)

    def test_retry_can_hand_remaining_role_to_another_service(self):
        self.cli("enable", "claude", "codex", "agy")
        self.state(codex={"mode": "quota"})
        session = app.Session(ConfigStore(self.config), str(self.project))
        self.addCleanup(session.close)
        with mock.patch.dict(os.environ, self.env):
            self.assertEqual(session.execute(session.plan("로그인 기능 만들어줘")), app.FAILED)
            session.set_roles({"review": "agy"})
            with mock.patch("builtins.input", return_value="y"):
                app.Terminal(session).retry()
        self.assertEqual([t["name"] for t in self.turns()], ["claude", "codex", "agy"])
        self.assertIsNone(session.pending)

    def test_roles_saved_and_per_request(self):
        self.cli("enable", "claude", "codex")
        code, out, err = self.cli("role", "코드=codex", "검토=claude", "문서=agy")
        self.assertEqual(code, 0)
        self.assertIn("코드 작성·수정: Codex (직접 지정)", out)
        self.assertIn("enable agy", err)
        self.assertEqual(json.loads(self.cli("status", "--json")[1])["roles"]["code"], "codex")
        self.assertEqual(self.cli("run", "로그인 기능 만들어줘", "--yes")[0], 0)
        self.assertEqual([t["name"] for t in self.turns()], ["codex", "claude"])
        code, _, err = self.cli("run", "README 파일 작성해줘", "--yes")
        self.assertEqual(code, app.USAGE)
        self.assertIn("role docs auto", err)
        stages = json.loads(self.cli("plan", "로그인 기능 만들어줘", "--json", "--role", "code=claude", "--role", "review=codex")[1])["stages"]
        self.assertEqual([s["provider"] for s in stages], ["claude", "codex"] * 2)
        self.assertEqual(ConfigStore(self.config).load()["roles"]["code"], "codex")
        self.cli("role", "auto")
        self.assertEqual(set(ConfigStore(self.config).load()["roles"].values()), {None})
        self.assertEqual(self.cli("role", "code=zzz")[0], app.USAGE)
        self.assertEqual({c["name"] for c in self.calls()}, {"claude", "codex"})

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


class InteractiveTests(Base):
    def test_onboarding_chat_followup_and_exit(self):
        script = "2\n\n안녕\ny\n더 알려줘\ny\n/새대화\n/전략 품질\n/모델 claude opus high\n/상태\n/종료\n"
        code, out, _ = self.cli(stdin=script)
        self.assertEqual(code, 0)
        self.assertIn("처음이시군요", out)
        turns = self.turns()
        self.assertEqual([t["name"] for t in turns], ["claude", "claude"])
        self.assertNotIn("이전 대화", turns[0]["prompt"])
        self.assertNotIn("이전 대화", turns[1]["prompt"])
        self.assertEqual(turns[0]["pid"], turns[1]["pid"])
        self.assertEqual(turns[0]["sid"], turns[1]["sid"])
        self.assertIn("재사용", out)
        self.assertIn("고정: opus high", out)
        self.assertEqual(ConfigStore(self.config).load()["strategy"], "quality")
        self.assertNotIn("안녕", self.config.read_text(encoding="utf-8"))

    def test_login_offer_edit_and_decline(self):
        self.state(claude={"auth": "none"})
        out = self.cli(stdin="2\ny\n\n/종료\n")[1]
        self.assertIn("OFFICIAL LOGIN UI", out)
        self.state()
        self.cli("enable", "codex")
        code, out, _ = self.cli(stdin='안녕\ne\n서비스=claude 모델=opus 강도=max\nn\n/다시\ny\n"""\n첫 줄\n둘째 줄\n"""\nn\n/종료\n')
        self.assertEqual(code, 0)
        self.assertIn("Claude / 모델 opus / 강도 max", out)
        self.assertEqual([t["name"] for t in self.turns()], ["claude"])
        self.assertIn("opus", self.turns()[0]["args"])

    def test_role_menu_edit_and_request_kept_after_role_error(self):
        self.cli("enable", "claude")
        code, out, err = self.cli(stdin="/역할\n이상한값\n코드=claude 질문=codex\n\n안녕\n/켜기 codex\n/다시\ny\n"
                                        "반가워\ne\n질문=agy\ne\n질문=claude\ny\n/종료\n")
        self.assertEqual(code, 0)
        self.assertIn("이해하지 못했습니다", out)
        self.assertIn("'질문' 역할을 맡긴 Codex", err)
        self.assertIn("바꾸기 전 계획으로 돌아갑니다", err)
        self.assertEqual([t["name"] for t in self.turns()], ["codex", "claude"])
        self.assertIn("안녕", self.turns()[0]["prompt"])
        self.assertEqual(ConfigStore(self.config).load()["roles"]["question"], "codex")

    def test_bad_input_does_not_end_the_session(self):
        code, out, err = self.cli(stdin="9 zz\n\n안녕\n/없는명령\n/로그인\n/폴더 없는폴더\n/다시\n/모델 claude\n/전략 이상함\n/도움말\n")
        self.assertEqual(code, 0)
        self.assertIn("켜진 서비스가 없습니다", err)
        self.assertIn("모르는 명령", out)
        self.assertEqual(self.calls(), [])


class LauncherTests(Base):
    @unittest.skipUnless(os.name == "nt", "Windows launcher")
    def test_cmd_launcher_keeps_cwd_arguments_and_exit_code(self):
        (self.project / "json.py").write_text("raise SystemExit('planted')", encoding="utf-8")
        env = {**self.env, "PATH": os.environ["PATH"], "NEXUS_PYTHON": sys.executable}
        env.pop("PYTHONPATH")
        base = [str(ROOT / "nexus-terminal.cmd"), "--config", str(self.config)]
        done = subprocess.run(base + ["status", "--json"], cwd=self.project, env=env, capture_output=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(Path(json.loads(done.stdout.decode("utf-8"))["project"]), self.project)
        done = subprocess.run(base + ["run", "안녕 하세요", "--yes"], cwd=self.project, env=env, capture_output=True, timeout=60)
        self.assertEqual(done.returncode, app.NO_SERVICE)

    def test_usage_errors(self):
        for args in (("enable", "foo"), ("run",), ("run", "x", "--strategy", "zzz"), ("bogus",), ("status", "--project", "no-such")):
            self.assertEqual(self.cli(*args)[0], app.USAGE)


if __name__ == "__main__":
    unittest.main()
