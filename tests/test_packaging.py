"""Integration and unit tests for Nexus skillcheck, installer, launcher, and CLI packaging.

All filesystem operations are strictly confined to OS temporary directories.
No real provider CLIs, model calls, network calls, or global user paths are used.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from autodispatch import installer, skillcheck


def _clean_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = os.environ.copy()
    env.pop("NEXUS_HOME", None)
    env["NEXUS_INSTALL_PYTHON"] = sys.executable
    if extra:
        env.update(extra)
    return env


def _powershell_exe() -> str | None:
    if os.name == "nt":
        return shutil.which("powershell.exe") or shutil.which("pwsh")
    return shutil.which("pwsh")


def _run_ps(ps_exe: str, script: Path, args: list[str], cwd: Path | None = None,
            env: dict[str, str] | None = None) -> tuple[subprocess.CompletedProcess, dict]:
    argv = [ps_exe, "-NoProfile"]
    if os.name == "nt":
        argv += ["-ExecutionPolicy", "Bypass"]
    argv += ["-File", str(script), *args]
    cp = subprocess.run(argv, cwd=str(cwd) if cwd else None, env=env or _clean_env(), capture_output=True)
    stdout = cp.stdout.decode("utf-8", "replace")
    parsed = json.loads(stdout)
    return cp, parsed


def _run_cli(run_py: Path, args: list[str], cwd: Path | None = None,
             env: dict[str, str] | None = None) -> tuple[subprocess.CompletedProcess, dict]:
    cp = subprocess.run(
        [sys.executable, "-B", str(run_py), *args],
        cwd=str(cwd) if cwd else None,
        env=env or _clean_env(),
        capture_output=True,
    )
    stdout = cp.stdout.decode("utf-8", "replace")
    return cp, json.loads(stdout)


def _copy_temp_source(dst: Path) -> Path:
    """Create a relocated copy of the repo packaging tree plus forbidden decoys."""
    dst.mkdir(parents=True, exist_ok=True)
    for name in ("run.py", "install.ps1", "uninstall.ps1", "nexus.cmd"):
        shutil.copy2(REPO_ROOT / name, dst / name)
    shutil.copytree(REPO_ROOT / "skill", dst / "skill")
    shutil.copytree(
        REPO_ROOT / "autodispatch",
        dst / "autodispatch",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
    )
    # Plant forbidden repo/private artifacts that MUST NEVER be installed.
    for rel, content in (
        (".git/HEAD", "ref: refs/heads/main\n"),
        (".runtime/private.log", "secret-token\n"),
        ("inputs/sample.txt", "raw user input\n"),
        ("tests/test_dummy.py", "assert True\n"),
        ("autodispatch/test_leak.py", "assert False\n"),
        ("autodispatch/.env", "NEXUS_PACKAGING_FIXTURE=excluded\n"),
    ):
        p = dst / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return dst


def _assert_bom_free_json(tc: unittest.TestCase, path: Path) -> dict:
    raw = path.read_bytes()
    tc.assertFalse(raw.startswith(b"\xef\xbb\xbf"), f"UTF-8 BOM found in {path}")
    return json.loads(raw.decode("utf-8"))


class SkillCheckTests(unittest.TestCase):
    def test_repo_skill_validates_without_art_or_readme(self):
        rep = skillcheck.validate(REPO_ROOT / "skill")
        self.assertTrue(rep["ok"], rep)
        self.assertEqual(rep["name"], "nexus")
        self.assertIs(rep["invocation"]["allow_implicit_invocation"], False)
        self.assertEqual(rep["invocation"]["explicit_token"], "$nexus")
        self.assertEqual(rep["errors"], [])
        # Ensure JSON-safe output
        json.dumps(rep)

    def test_detects_missing_frontmatter_and_metadata_and_broken_refs_and_scaffold(self):
        with tempfile.TemporaryDirectory(prefix="nexus-skillcheck-") as td:
            root = Path(td) / "bad-skill"
            root.mkdir()
            (root / "SKILL.md").write_text("# No frontmatter\n\nTODO: fill this in.\n[x](references/missing.md)\n",
                                           encoding="utf-8")
            rep = skillcheck.validate(root)
            self.assertFalse(rep["ok"])
            codes = {e["code"] for e in rep["errors"]}
            self.assertIn("MISSING_FRONTMATTER", codes)
            self.assertIn("MISSING_OPENAI_YAML", codes)
            self.assertIn("BROKEN_RESOURCE", codes)
            self.assertIn("INCOMPLETE_SCAFFOLD", codes)

    def test_detects_implicit_invocation_and_missing_explicit_token(self):
        with tempfile.TemporaryDirectory(prefix="nexus-skillcheck-") as td:
            root = Path(td) / "nexus"
            (root / "agents").mkdir(parents=True)
            (root / "SKILL.md").write_text(
                "---\nname: nexus\ndescription: Short valid description.\n---\n\n"
                "Concise body explaining Nexus routing rules for explicit invocation.\n",
                encoding="utf-8",
            )
            (root / "agents" / "openai.yaml").write_text(
                'interface:\n  display_name: "Nexus"\n  short_description: "Short"\n'
                '  default_prompt: "Run nexus without dollar token"\n'
                'policy:\n  allow_implicit_invocation: true\n',
                encoding="utf-8",
            )
            rep = skillcheck.validate(root)
            self.assertFalse(rep["ok"])
            codes = {e["code"] for e in rep["errors"]}
            self.assertIn("INVALID_INVOCATION_POLICY", codes)
            self.assertIn("DEFAULT_PROMPT_MISSING_TOKEN", codes)


class PackagingIntegrationTests(unittest.TestCase):
    def test_installed_launcher_decodes_paths_and_restores_console(self):
        plain = Path("runtime/run.py")
        self.assertNotIn(b"chcp", installer.render_launcher(plain, "python.exe", Path("state")))
        for args in ((Path("도구/run.py"),), (plain, None, Path("상태"))):
            launcher = installer.render_launcher(*args)
            self.assertTrue(launcher.isascii())
            self.assertNotIn(b"chcp", launcher)
        self.assertIn(b"65001", installer.render_launcher(plain, "도구/python.exe"))
        if os.name != "nt":
            return

        with tempfile.TemporaryDirectory(prefix="nexus-launcher-") as td:
            base = Path(td)
            runner = base / "앱 경로" / "run.py"
            runner.parent.mkdir()
            state = base / "상태 폴더"
            runner.write_text(
                "import ctypes, json, os, sys\n"
                "print(json.dumps([os.environ['NEXUS_HOME'], ctypes.windll.kernel32.GetConsoleOutputCP()]))\n"
                "sys.exit(int(sys.argv[1]))\n", encoding="utf-8")
            (base / "nexus.cmd").write_bytes(installer.render_launcher(runner, sys.executable, state))
            (base / "probe.cmd").write_bytes(
                b"@echo off\r\nchcp %1 >nul || exit /b 98\r\ncall nexus.cmd %2\r\n"
                b"set result=%ERRORLEVEL%\r\nchcp\r\nexit /b %result%\r\n")
            env = _clean_env()
            env.pop("NEXUS_PYTHON", None)

            def run(page, code):
                # Use an isolated console so the test cannot change a developer's terminal.
                return subprocess.run(
                    ["cmd.exe", "/d", "/c", "probe.cmd", str(page), str(code)],
                    cwd=base, env=env, capture_output=True, timeout=30,
                    creationflags=subprocess.CREATE_NO_WINDOW)

            for page, code in ((437, 7), (949, 0), (65001, 0)):
                with self.subTest(page=page):
                    proc = run(page, code)
                    self.assertEqual(proc.returncode, code, proc.stderr)
                    payload, restored = proc.stdout.splitlines()
                    self.assertEqual(json.loads(payload), [str(state), page])
                    self.assertTrue(restored.rstrip().endswith(str(page).encode()), restored)
            runner.unlink()
            missing = run(437, 0)
            self.assertEqual(missing.returncode, 1)
            self.assertIn(b"Runtime entrypoint not found", missing.stderr)
            self.assertTrue(missing.stdout.rstrip().endswith(b"437"))

    @unittest.skipUnless(os.name == "nt", "Windows cmd only")
    def test_bang_detached_unicode_and_exit_codes(self):
        with tempfile.TemporaryDirectory(prefix="launch-test-") as td:
            for name in ("ascii!bang", "한글 !폴더", "한글 폴더", "space & (one)", "100%real%"):
                base = Path(td) / name
                base.mkdir()
                runner, marker = base / "run.py", base / "marker"
                runner.write_text(
                    "import os,json,sys,pathlib\n"
                    "pathlib.Path('marker').write_text(json.dumps([sys.argv,os.getenv('NEXUS_HOME')]))\n"
                    "sys.exit(7)\n", encoding="utf-8")
                env = _clean_env({"USERPROFILE": td, "real": "wrong", "NEXUS_PYTHON": sys.executable})
                for portable in (False, True):
                    launcher = (REPO_ROOT / "nexus.cmd").read_bytes() if portable else installer.render_launcher(
                        runner, sys.executable, base / "state")
                    (base / "nexus.cmd").write_bytes(launcher)
                    for flag, mode in ((subprocess.CREATE_NO_WINDOW, "/v:on"), (subprocess.DETACHED_PROCESS, "/v:off")):
                        with self.subTest(name=name, portable=portable, flag=flag):
                            marker.unlink(missing_ok=True)
                            cp = subprocess.run(["cmd.exe", "/d", mode, "/c", "nexus.cmd", "two words", "한글"],
                                                cwd=base, env=env, capture_output=True, creationflags=flag, timeout=30)
                            self.assertEqual(cp.returncode, 7, cp.stderr)
                            argv, home = json.loads(marker.read_text(encoding="ascii"))
                            self.assertEqual(Path(argv[0]), runner)
                            self.assertEqual(argv[1:], ["two words", "한글"])
                            self.assertEqual(home, None if portable else str(base / "state"))

    def test_tracked_nexus_cmd_is_portable(self):
        text = (REPO_ROOT / "nexus.cmd").read_text(encoding="utf-8")
        self.assertNotRegex(text, r"(?i)[\\/](?:users|home)[\\/]")  # any account's home directory
        self.assertIn("%*", text)
        self.assertIn("ERRORLEVEL", text)

    def test_cli_plan_and_dry_run_and_apply_and_uninstall(self):
        ps = _powershell_exe()
        if not ps:
            self.skipTest("PowerShell not available")
        with tempfile.TemporaryDirectory(prefix="nexus-cli-pkg-") as td:
            base = Path(td)
            skills_root = base / "skills"
            launcher_dir = base / "bin"
            state_root = base / "state"
            args = [
                "--skills-root", str(skills_root),
                "--launcher-dir", str(launcher_dir),
                "--state-root-target", str(state_root),
            ]

            # 1. Default install is a plan only (no execution, no writes).
            cp, out = _run_cli(REPO_ROOT / "run.py", ["install", *args])
            self.assertEqual(cp.returncode, 0, out)
            self.assertTrue(out["ok"])
            self.assertFalse(out["executed"])
            self.assertIn("-Apply", out["command"])
            self.assertFalse(skills_root.exists())
            self.assertFalse(launcher_dir.exists())
            self.assertFalse(state_root.exists())

            # 2. --execute --dry-run runs PowerShell with -DryRun and writes nothing.
            cp, out = _run_cli(REPO_ROOT / "run.py", ["install", *args, "--execute", "--dry-run"])
            self.assertEqual(cp.returncode, 0, out)
            self.assertTrue(out["ok"])
            self.assertTrue(out["executed"])
            self.assertEqual(out["result"]["mode"], "dry-run")
            self.assertFalse(out["result"]["applied"])
            self.assertFalse(skills_root.exists())
            self.assertFalse(launcher_dir.exists())
            self.assertFalse(state_root.exists())

            # 3. --execute truly applies via propagated -Apply.
            cp, out = _run_cli(REPO_ROOT / "run.py", ["install", *args, "--execute"])
            self.assertEqual(cp.returncode, 0, out)
            self.assertTrue(out["ok"])
            self.assertTrue(out["result"]["applied"])
            self.assertTrue((skills_root / "nexus" / "SKILL.md").is_file())
            self.assertTrue((launcher_dir / "nexus.cmd").is_file())
            _assert_bom_free_json(self, state_root / "install" / "manifest.json")
            local = _assert_bom_free_json(self, skills_root / "nexus" / "scripts" / ".nexus-manifest.json")
            # SKILL.md invokes the launcher through this key, so it must follow --launcher-dir and run.
            self.assertEqual(os.path.realpath(local["launcher_path"]), os.path.realpath(launcher_dir / "nexus.cmd"))
            if os.name == "nt":
                run = subprocess.run([local["launcher_path"], "--help"], capture_output=True, env=_clean_env(), timeout=60)
                self.assertEqual(run.returncode, 0)

            # 4. CLI uninstall without --state-root-target discovers state_root via local manifest.
            cp, out = _run_cli(
                REPO_ROOT / "run.py",
                ["uninstall", "--skills-root", str(skills_root), "--launcher-dir", str(launcher_dir), "--execute"],
            )
            self.assertEqual(cp.returncode, 0, out)
            self.assertTrue(out["ok"])
            self.assertTrue(out["result"]["applied"])
            self.assertFalse((skills_root / "nexus").exists())
            self.assertFalse((launcher_dir / "nexus.cmd").exists())

    def test_full_lifecycle_backup_update_relocation_runtime_and_modified_preservation(self):
        ps = _powershell_exe()
        if not ps:
            self.skipTest("PowerShell not available")
        with tempfile.TemporaryDirectory(prefix="nexus-e2e-pkg-") as td:
            base = Path(td)
            tmp_src = _copy_temp_source(base / "source copy")
            skills_root = base / "스킬 폴더"
            launcher_dir = base / "실행기 폴더"
            state_root = base / "상태 폴더"
            arb_cwd = base / "arbitrary cwd"
            arb_cwd.mkdir()

            # Pre-existing unmanaged skill + pre-existing launcher (baseline V0).
            pre_skill = skills_root / "nexus"
            pre_skill.mkdir(parents=True)
            orig_skill_md = "---\nname: nexus\ndescription: Pre-existing baseline skill.\n---\n\nOriginal V0 skill.\n"
            orig_user_note = "user-owned extra file\n"
            (pre_skill / "SKILL.md").write_text(orig_skill_md, encoding="utf-8")
            (pre_skill / "user-notes.txt").write_text(orig_user_note, encoding="utf-8")

            launcher_dir.mkdir(parents=True)
            orig_launcher = "@echo off\r\necho ORIGINAL_LAUNCHER_V0\r\n"
            (launcher_dir / "nexus.cmd").write_bytes(orig_launcher.encode("utf-8"))

            ps_args = ["-SkillsRoot", str(skills_root), "-LauncherDir", str(launcher_dir), "-StateRoot", str(state_root)]

            # Plan (no -Apply) and -Apply -DryRun must make zero writes.
            cp, plan = _run_ps(ps, tmp_src / "install.ps1", ps_args)
            self.assertEqual(cp.returncode, 0, plan)
            self.assertFalse(plan["applied"])
            self.assertEqual(plan["mode"], "plan")
            cp, dry = _run_ps(ps, tmp_src / "install.ps1", [*ps_args, "-Apply", "-DryRun"])
            self.assertEqual(cp.returncode, 0, dry)
            self.assertFalse(dry["applied"])
            self.assertEqual(dry["mode"], "dry-run")
            self.assertFalse(state_root.exists())
            self.assertEqual((pre_skill / "SKILL.md").read_text(encoding="utf-8"), orig_skill_md)

            # Install V1 from relocated temp source.
            cp, inst1 = _run_ps(ps, tmp_src / "install.ps1", [*ps_args, "-Apply"])
            self.assertEqual(cp.returncode, 0, inst1)
            self.assertTrue(inst1["applied"])
            self.assertEqual(inst1["install_count"], 1)
            baseline_dir = Path(inst1["baseline_backup_dir"])
            self.assertTrue(baseline_dir.is_dir())
            # Backup must live outside the overwritten skill tree.
            self.assertFalse(installer.is_within(baseline_dir, pre_skill))

            # Verify forbidden files were NOT installed.
            for forbidden in (".git", ".runtime", "inputs", "tests",
                              "scripts/runtime/autodispatch/test_leak.py",
                              "scripts/runtime/autodispatch/.env"):
                self.assertFalse((pre_skill / forbidden).exists(), f"forbidden item installed: {forbidden}")
            # Pre-existing unowned user file stayed untouched.
            self.assertEqual((pre_skill / "user-notes.txt").read_text(encoding="utf-8"), orig_user_note)

            # Update V2 (modify source slightly) must preserve the ORIGINAL V0 baseline backup.
            v2_skill_text = (tmp_src / "skill" / "SKILL.md").read_text(encoding="utf-8") + "\n<!-- v2 -->\n"
            (tmp_src / "skill" / "SKILL.md").write_text(v2_skill_text, encoding="utf-8")
            cp, inst2 = _run_ps(ps, tmp_src / "install.ps1", [*ps_args, "-Apply"])
            self.assertEqual(cp.returncode, 0, inst2)
            self.assertTrue(inst2["applied"])
            self.assertTrue(inst2["is_update"])
            self.assertEqual(inst2["install_count"], 2)
            self.assertEqual(Path(inst2["baseline_backup_dir"]), baseline_dir)

            # Delete the temporary source copy completely before exercising installed runtime!
            shutil.rmtree(tmp_src)
            self.assertFalse(tmp_src.exists())

            # Exercise installed launcher from arbitrary cwd with spaces and source absent.
            launcher = launcher_dir / "nexus.cmd"
            boot_db_path: Path | None = None
            if os.name == "nt":
                def run_cmd(*cmd_args: str) -> subprocess.CompletedProcess:
                    cmdline = subprocess.list2cmdline([str(launcher), *cmd_args])
                    return subprocess.run(
                        f'cmd.exe /d /s /c "{cmdline}"',
                        cwd=str(arb_cwd),
                        env=_clean_env(),
                        capture_output=True,
                    )

                cp_ver = run_cmd("--version")
                self.assertEqual(cp_ver.returncode, 0, cp_ver.stderr.decode("utf-8", "replace"))
                self.assertIn("nexus", cp_ver.stdout.decode("utf-8", "replace").lower())

                cp_sv = run_cmd("skill", "validate")
                self.assertEqual(cp_sv.returncode, 0, cp_sv.stdout.decode("utf-8", "replace"))
                self.assertTrue(json.loads(cp_sv.stdout.decode("utf-8"))["ok"])

                cp_boot = run_cmd("bootstrap")
                self.assertEqual(cp_boot.returncode, 0, cp_boot.stdout.decode("utf-8", "replace"))
                boot_json = json.loads(cp_boot.stdout.decode("utf-8"))
                self.assertEqual(Path(boot_json["state_root"]).resolve(), state_root.resolve())
                boot_db_path = Path(boot_json["database"])
                self.assertTrue(boot_db_path.is_file())

                cp_cfg = run_cmd("config", "set", "owner.note", "spaced value check")
                self.assertEqual(cp_cfg.returncode, 0, cp_cfg.stdout.decode("utf-8", "replace"))
                cp_show = run_cmd("config", "show")
                self.assertEqual(cp_show.returncode, 0)
                self.assertEqual(json.loads(cp_show.stdout.decode("utf-8"))["config"]["owner"]["note"],
                                 "spaced value check")

                cp_doc = run_cmd("doctor")
                self.assertEqual(cp_doc.returncode, 0)
                self.assertTrue(json.loads(cp_doc.stdout.decode("utf-8"))["ok"])

                # Verify exact non-zero exit code propagation (1 for runtime error, 2 for usage error).
                cp_err = run_cmd("task", "show", "--task", "does-not-exist")
                self.assertEqual(cp_err.returncode, 1)
                self.assertFalse(json.loads(cp_err.stdout.decode("utf-8"))["ok"])
                cp_usage = run_cmd("--no-such-flag")
                self.assertEqual(cp_usage.returncode, 2)

            # Modify an owned file -> update MUST refuse without touching user change.
            user_edited_ref = pre_skill / "references" / "commands.md"
            edited_content = user_edited_ref.read_text(encoding="utf-8") + "\nLocal user customization.\n"
            user_edited_ref.write_text(edited_content, encoding="utf-8")

            cp_conf, conf = _run_ps(ps, pre_skill / "scripts" / "install.ps1", [*ps_args, "-Apply"])
            self.assertNotEqual(cp_conf.returncode, 0)
            self.assertFalse(conf["ok"])
            self.assertEqual(conf["error"], "CONFLICT_MODIFIED_FILES")
            self.assertIn("references/commands.md", conf["modified_owned"])
            self.assertEqual(user_edited_ref.read_text(encoding="utf-8"), edited_content)

            # Uninstall from installed script: removes unchanged owned files, retains modified owned file
            # and untracked user file, restores original V0 launcher & V0 SKILL.md, keeps state DB!
            cp_un, un = _run_ps(ps, pre_skill / "scripts" / "uninstall.ps1", [*ps_args, "-Apply"])
            self.assertEqual(cp_un.returncode, 0, un)
            self.assertTrue(un["ok"])
            self.assertTrue(un["applied"])
            self.assertTrue(un["state_preserved"])
            self.assertIn("references/commands.md", un["retained_modified"])
            self.assertIn("user-notes.txt", un["retained_untracked"])
            # User-modified owned file and untracked file are intact!
            self.assertEqual(user_edited_ref.read_text(encoding="utf-8"), edited_content)
            self.assertEqual((pre_skill / "user-notes.txt").read_text(encoding="utf-8"), orig_user_note)
            # Original V0 baseline launcher and SKILL.md are restored byte-for-byte!
            self.assertEqual((launcher_dir / "nexus.cmd").read_bytes().decode("utf-8"), orig_launcher)
            self.assertEqual((pre_skill / "SKILL.md").read_text(encoding="utf-8"), orig_skill_md)
            # Unchanged owned runtime/scripts are removed (including generated __pycache__).
            self.assertFalse((pre_skill / "scripts" / "runtime" / "run.py").exists())
            self.assertFalse((pre_skill / "agents" / "openai.yaml").exists())
            # State/task DB is preserved!
            if boot_db_path is not None:
                self.assertTrue(boot_db_path.is_file())
                self.assertTrue((state_root / "state.db").is_file())
                self.assertTrue((state_root / "config.json").is_file())

    def test_rollback_on_mid_install_failure_unit(self):
        with tempfile.TemporaryDirectory(prefix="nexus-rollback-unit-") as td:
            base = Path(td)
            skills_root = base / "skills"
            launcher_dir = base / "bin"
            state_root = base / "state"
            pre_skill = skills_root / "nexus"
            pre_skill.mkdir(parents=True)
            (pre_skill / "SKILL.md").write_text("OLD_SKILL", encoding="utf-8")
            launcher_dir.mkdir(parents=True)
            launcher_path = launcher_dir / "nexus.cmd"
            orig_launcher_bytes = b"@echo OLD_LAUNCHER\r\n"
            launcher_path.write_bytes(orig_launcher_bytes)

            real_write = installer.atomic_write_bytes

            def fail_on_launcher(path, data):
                if os.path.normcase(str(Path(path).resolve())) == os.path.normcase(str(launcher_path.resolve())):
                    raise PermissionError("simulated locked launcher")
                return real_write(path, data)

            with mock.patch.object(installer, "atomic_write_bytes", side_effect=fail_on_launcher):
                res = installer.install(
                    skills_root=skills_root,
                    launcher_dir=launcher_dir,
                    state_root=state_root,
                    source_root=REPO_ROOT,
                    apply=True,
                )

            self.assertFalse(res["ok"])
            self.assertTrue(res["rolled_back"])
            self.assertEqual(res["rollback_errors"], [])
            # Exact pre-install content restored and new files cleaned up!
            self.assertEqual((pre_skill / "SKILL.md").read_text(encoding="utf-8"), "OLD_SKILL")
            self.assertFalse((pre_skill / "agents" / "openai.yaml").exists())
            self.assertFalse((pre_skill / "scripts" / "runtime" / "run.py").exists())
            self.assertEqual(launcher_path.read_bytes(), orig_launcher_bytes)

    @unittest.skipUnless(os.name == "nt", "Windows file-lock rollback integration test")
    def test_rollback_on_locked_launcher_powershell(self):
        ps = _powershell_exe()
        if not ps:
            self.skipTest("PowerShell not available")
        with tempfile.TemporaryDirectory(prefix="nexus-rollback-ps-") as td:
            base = Path(td)
            skills_root = base / "skills"
            launcher_dir = base / "bin"
            state_root = base / "state"
            launcher_dir.mkdir(parents=True)
            launcher_path = launcher_dir / "nexus.cmd"
            orig = b"@echo off\r\necho LOCKED_ORIGINAL\r\n"
            launcher_path.write_bytes(orig)

            # Hold open handle so atomic os.replace fails after skill files are written.
            with open(launcher_path, "rb"):
                cp, res = _run_ps(
                    ps,
                    REPO_ROOT / "install.ps1",
                    ["-SkillsRoot", str(skills_root), "-LauncherDir", str(launcher_dir),
                     "-StateRoot", str(state_root), "-Apply"],
                )

            self.assertNotEqual(cp.returncode, 0)
            self.assertFalse(res["ok"])
            self.assertTrue(res["rolled_back"])
            self.assertEqual(res["rollback_errors"], [])
            self.assertFalse((skills_root / "nexus").exists())
            self.assertEqual(launcher_path.read_bytes(), orig)

    def test_refuses_unsafe_roots_arbitrary_dir_and_reparse_escape(self):
        with tempfile.TemporaryDirectory(prefix="nexus-safety-") as td:
            base = Path(td)
            launcher_dir = base / "bin"
            state_root = base / "state"

            # 1. Drive/filesystem root rejected.
            drive_root = Path(base.anchor)
            with self.assertRaises(installer.AutoDispatchError) as cm:
                installer.install(skills_root=drive_root, launcher_dir=launcher_dir,
                                  state_root=state_root, source_root=REPO_ROOT, apply=True)
            self.assertEqual(cm.exception.code, "UNSAFE_ROOT")

            # 2. Arbitrary existing non-skill directory rejected without touching files.
            skills_root = base / "skills"
            arbitrary = skills_root / "nexus"
            arbitrary.mkdir(parents=True)
            (arbitrary / "important.txt").write_text("do not overwrite", encoding="utf-8")
            res = installer.install(skills_root=skills_root, launcher_dir=launcher_dir,
                                    state_root=state_root, source_root=REPO_ROOT, apply=True)
            self.assertFalse(res["ok"])
            self.assertEqual(res["error"], "EXISTING_NON_SKILL_DIR")
            self.assertEqual((arbitrary / "important.txt").read_text(encoding="utf-8"), "do not overwrite")

            # 3. Reparse point / NTFS junction escape rejected.
            if os.name == "nt":
                outside = base / "outside"
                outside.mkdir()
                (outside / "victim.txt").write_text("untouched", encoding="utf-8")
                j_skills = base / "j_skills"
                j_skills.mkdir()
                j_target = j_skills / "nexus"
                mk = subprocess.run(
                    ["cmd.exe", "/d", "/c", "mklink", "/J", str(j_target), str(outside)],
                    capture_output=True,
                )
                self.assertEqual(mk.returncode, 0, mk.stderr.decode("utf-8", "replace"))
                try:
                    with self.assertRaises(installer.AutoDispatchError) as cm2:
                        installer.install(skills_root=j_skills, launcher_dir=launcher_dir,
                                          state_root=state_root, source_root=REPO_ROOT, apply=True)
                    self.assertEqual(cm2.exception.code, "UNSAFE_REPARSE_PATH")
                    self.assertEqual((outside / "victim.txt").read_text(encoding="utf-8"), "untouched")
                finally:
                    os.rmdir(j_target)

    def test_update_without_state_root_preserves_custom_state_root_and_precedence(self):
        ps = _powershell_exe()
        if not ps:
            self.skipTest("PowerShell not available")
        with tempfile.TemporaryDirectory(prefix="nexus-state-preserve-") as td:
            base = Path(td)
            skills_root = base / "skills"
            launcher_dir = base / "bin"
            state1 = base / "custom_state"
            state2 = base / "new_state"
            env_state = base / "env_state"
            cli_state = base / "cli_state"

            base_args = ["-SkillsRoot", str(skills_root), "-LauncherDir", str(launcher_dir)]
            cp1, inst1 = _run_ps(ps, REPO_ROOT / "install.ps1", [*base_args, "-StateRoot", str(state1), "-Apply"])
            self.assertEqual(cp1.returncode, 0, inst1)
            self.assertTrue(inst1["applied"])

            launcher = launcher_dir / "nexus.cmd"

            def run_cmd(*cmd_args: str, env_extra: dict[str, str] | None = None) -> tuple[int, dict]:
                cmdline = subprocess.list2cmdline([str(launcher), *cmd_args])
                cp = subprocess.run(
                    f'cmd.exe /d /s /c "{cmdline}"',
                    cwd=str(base),
                    env=_clean_env(env_extra),
                    capture_output=True,
                )
                return cp.returncode, json.loads(cp.stdout.decode("utf-8", "replace"))

            if os.name == "nt":
                rc, boot = run_cmd("bootstrap")
                self.assertEqual(rc, 0, boot)
                self.assertEqual(Path(boot["state_root"]).resolve(), state1.resolve())
                rc, _ = run_cmd("config", "set", "owner.note", "kept-state")
                self.assertEqual(rc, 0)

            # Repeat install (update) WITHOUT -StateRoot must preserve state1 in launcher and manifest.
            cp2, upd = _run_ps(ps, REPO_ROOT / "install.ps1", [*base_args, "-Apply"])
            self.assertEqual(cp2.returncode, 0, upd)
            self.assertTrue(upd["applied"])
            self.assertTrue(upd["is_update"])
            self.assertEqual(Path(upd["state_root"]).resolve(), state1.resolve())
            expected = str(state1.resolve())
            assignment = (f'NEXUS_HOME={expected.replace("%", "%%")}"' if expected.isascii()
                          else f'_NEXUS_HOME_HEX={expected.encode("utf-8").hex()}"')
            self.assertIn(assignment, launcher.read_text(encoding="utf-8"))

            if os.name == "nt":
                rc, doc = run_cmd("doctor")
                self.assertEqual(rc, 0, doc)
                self.assertTrue(doc["ok"])
                self.assertEqual(Path(doc["state_root"]).resolve(), state1.resolve())

                rc, cfg = run_cmd("config", "show")
                self.assertEqual(rc, 0, cfg)
                self.assertEqual(Path(cfg["state_root"]).resolve(), state1.resolve())
                self.assertEqual(cfg["config"]["owner"]["note"], "kept-state")

                # NEXUS_HOME and CLI --state-root remain higher priority than launcher default.
                rc, cfg_env = run_cmd("config", "show", env_extra={"NEXUS_HOME": str(env_state)})
                self.assertEqual(rc, 0, cfg_env)
                self.assertEqual(Path(cfg_env["state_root"]).resolve(), env_state.resolve())

                rc, cfg_cli = run_cmd("--state-root", str(cli_state), "config", "show",
                                      env_extra={"NEXUS_HOME": str(env_state)})
                self.assertEqual(rc, 0, cfg_cli)
                self.assertEqual(Path(cfg_cli["state_root"]).resolve(), cli_state.resolve())

            # Explicit new -StateRoot on update is respected while old state1 remains intact.
            cp3, upd2 = _run_ps(ps, REPO_ROOT / "install.ps1", [*base_args, "-StateRoot", str(state2), "-Apply"])
            self.assertEqual(cp3.returncode, 0, upd2)
            self.assertTrue(upd2["applied"])
            self.assertEqual(Path(upd2["state_root"]).resolve(), state2.resolve())
            if os.name == "nt":
                rc, doc2 = run_cmd("doctor")
                self.assertEqual(rc, 0, doc2)
                self.assertEqual(Path(doc2["state_root"]).resolve(), state2.resolve())
                self.assertTrue((state1 / "state.db").is_file())
                self.assertTrue((state1 / "config.json").is_file())

    def test_uninstall_refuses_corrupt_required_backup_without_deleting_files_or_manifests(self):
        ps = _powershell_exe()
        if not ps:
            self.skipTest("PowerShell not available")
        with tempfile.TemporaryDirectory(prefix="nexus-corrupt-backup-") as td:
            base = Path(td)
            skills_root = base / "skills"
            launcher_dir = base / "bin"
            state_root = base / "state"
            launcher_dir.mkdir(parents=True)
            launcher_path = launcher_dir / "nexus.cmd"
            launcher_path.write_bytes(b"@echo off\r\necho ORIGINAL_V0\r\n")

            ps_args = ["-SkillsRoot", str(skills_root), "-LauncherDir", str(launcher_dir), "-StateRoot", str(state_root)]
            cp1, inst = _run_ps(ps, REPO_ROOT / "install.ps1", [*ps_args, "-Apply"])
            self.assertEqual(cp1.returncode, 0, inst)
            self.assertTrue(inst["applied"])

            skill_dir = skills_root / "nexus"
            local_manifest = skill_dir / "scripts" / ".nexus-manifest.json"
            target_manifest = Path(inst["manifest_path"])
            latest_manifest = state_root / "install" / "manifest.json"
            installed_launcher_bytes = launcher_path.read_bytes()
            installed_skill_bytes = (skill_dir / "SKILL.md").read_bytes()

            # Corrupt original launcher backup so safe baseline restoration is impossible.
            backup_launcher = Path(inst["baseline_backup_dir"]) / "launcher" / "nexus.cmd"
            self.assertTrue(backup_launcher.is_file())
            backup_launcher.write_bytes(b"CORRUPTED_BACKUP_DATA")

            cp2, un = _run_ps(ps, REPO_ROOT / "uninstall.ps1", [*ps_args, "-Apply"])
            self.assertNotEqual(cp2.returncode, 0)
            self.assertFalse(un["ok"])
            self.assertFalse(un["applied"])
            self.assertEqual(un["error"], "BACKUP_RESTORE_UNAVAILABLE")
            self.assertEqual(len(un["backup_errors"]), 1)
            self.assertEqual(un["backup_errors"][0]["reason"], "BACKUP_MISSING_OR_MISMATCH")

            # Current installed files, launcher, and both local/external manifests remain intact.
            self.assertEqual(launcher_path.read_bytes(), installed_launcher_bytes)
            self.assertEqual((skill_dir / "SKILL.md").read_bytes(), installed_skill_bytes)
            self.assertTrue((skill_dir / "scripts" / "runtime" / "run.py").is_file())
            self.assertTrue(local_manifest.is_file())
            self.assertTrue(target_manifest.is_file())
            self.assertTrue(latest_manifest.is_file())

    def test_pwsh_compatibility_if_installed(self):
        pwsh = shutil.which("pwsh")
        if not pwsh:
            self.skipTest("pwsh not installed")
        with tempfile.TemporaryDirectory(prefix="nexus-pwsh-") as td:
            base = Path(td)
            ps_args = [
                "-SkillsRoot", str(base / "skills"),
                "-LauncherDir", str(base / "bin"),
                "-StateRoot", str(base / "state"),
            ]
            cp, dry = _run_ps(pwsh, REPO_ROOT / "install.ps1", [*ps_args, "-DryRun"])
            self.assertEqual(cp.returncode, 0, dry)
            self.assertFalse(dry["applied"])
            cp, inst = _run_ps(pwsh, REPO_ROOT / "install.ps1", [*ps_args, "-Apply"])
            self.assertEqual(cp.returncode, 0, inst)
            self.assertTrue(inst["applied"])
            cp, un = _run_ps(pwsh, REPO_ROOT / "uninstall.ps1", [*ps_args, "-Apply"])
            self.assertEqual(cp.returncode, 0, un)
            self.assertTrue(un["applied"])


if __name__ == "__main__":
    unittest.main()
