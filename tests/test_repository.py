"""Offline tests for Nexus repository sync, validation, config example, and test-runner helpers.

Does not invoke provider CLIs, contact GitHub/network, or read stored credentials.
"""
from __future__ import annotations

import base64
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
_WIN_POWERSHELL = shutil.which("powershell.exe") if os.name == "nt" else None


def _load_script(name: str):
    path = REPO_ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"nexus_script_{name}", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_render_managed_block_matches_live_cli_without_side_effects(tmp_path, monkeypatch):
    sync_mod = _load_script("sync_readme")
    monkeypatch.setenv("NEXUS_HOME", str(tmp_path / "unused-state"))

    block = sync_mod.render_managed_block()

    assert block.startswith(sync_mod.START_MARKER)
    assert block.endswith(sync_mod.END_MARKER)
    assert "`nexus bootstrap`" in block
    assert "`nexus claude {implement,continue,fix}`" in block
    assert "`nexus gemini {organize,docs,research,image,export-docs}`" in block
    assert "`nexus review {prepare,record}`" in block
    assert "`nexus verify {prepare,run,record}`" in block
    assert "`nexus benchmark {run,recovery,support,show}`" in block
    assert "`nexus install`" in block
    assert "`nexus uninstall`" in block
    assert "mcp-serve" not in block
    assert not (tmp_path / "unused-state").exists()


def test_sync_readme_preserves_human_prose_and_detects_drift(tmp_path):
    sync_mod = _load_script("sync_readme")
    readme = tmp_path / "README.md"
    prefix = "# Nexus 테스트 문서\n\n사람이 직접 작성한 상단 설명입니다.\n\n"
    suffix = "\n\n## 하단 수동 섹션\n\n이 문단은 그대로 유지되어야 합니다.\n"
    stale = f"{prefix}{sync_mod.START_MARKER}\n\n| 명령 | 설명 |\n| --- | --- |\n| `old` | stale |\n\n{sync_mod.END_MARKER}{suffix}"
    readme.write_text(stale, encoding="utf-8")

    ok_before, msg_before = sync_mod.sync_readme(readme, check=True)
    assert not ok_before
    assert "out of date" in msg_before

    ok_update, _ = sync_mod.sync_readme(readme, check=False)
    assert ok_update

    updated = readme.read_text(encoding="utf-8")
    assert updated.startswith(prefix)
    assert updated.endswith(suffix)
    assert "`nexus bootstrap`" in updated
    assert "`old`" not in updated

    ok_after, _ = sync_mod.sync_readme(readme, check=True)
    assert ok_after

    # Missing markers must fail cleanly
    broken = tmp_path / "BROKEN.md"
    broken.write_text("# No markers here\n", encoding="utf-8")
    ok_broken, msg_broken = sync_mod.sync_readme(broken, check=True)
    assert not ok_broken
    assert sync_mod.START_MARKER in msg_broken


def test_readme_languages_stay_linked_and_share_command_signatures():
    sync = _load_script("sync_readme")
    en, ko = [(REPO_ROOT / name).read_text(encoding="utf-8") for name in ("README.md", "README.ko.md")]
    assert "[한국어](README.ko.md)" in en and "[English](README.md)" in ko
    assert "| Command | Description |" in en and "| 명령 | 설명 |" in ko

    def commands(text):
        table = text.split(sync.START_MARKER)[1].split(sync.END_MARKER)[0]
        return [line.split("`")[1] for line in table.splitlines() if line.startswith("| `")]

    usage, spec = sync.collect_cli_spec()
    assert usage in en and usage in ko
    assert commands(en) == commands(ko) == [name for name, _ in spec]
    assert set(sync.KO_HELP) == {name.split()[1] for name, _ in spec}


def test_both_readmes_checked_and_explicit_path_is_scoped(tmp_path, monkeypatch, capsys):
    sync = _load_script("sync_readme")
    check = _load_script("check_repository")
    monkeypatch.setattr(sync, "REPO_ROOT", tmp_path)
    en, ko = tmp_path / "README.md", tmp_path / "README.ko.md"
    en.write_text(sync.render_managed_block(), encoding="utf-8")
    keep = en.read_bytes()
    assert sync.main(["--check"]) == 1
    assert "README.ko.md" in capsys.readouterr().err
    assert "README.ko.md" in {e["path"] for e in check.check_required_files(tmp_path)}
    ko.write_bytes(("도입\r\n" + sync.START_MARKER + "\r\nstale\r\n" + sync.END_MARKER +
                    "\r\n[링크](missing-file.md)\r\n").encode())
    stale = ko.read_bytes()
    assert sync.main(["--check"]) == 1
    assert sync.main(["--readme", str(en)]) == 0
    assert ko.read_bytes() == stale
    assert [e["path"] for e in check.check_readme_freshness(tmp_path)] == ["README.ko.md"]
    assert any(e["path"] == "README.ko.md" for e in check.check_docs_links(tmp_path))
    assert sync.main([]) == sync.main(["--check"]) == 0
    assert not check.check_readme_freshness(tmp_path)
    assert en.read_bytes() == keep
    assert ko.read_bytes().startswith("도입\r\n".encode())
    assert ko.read_bytes().endswith("[링크](missing-file.md)\r\n".encode())
    assert b"\n" not in ko.read_bytes().replace(b"\r\n", b"")
    capsys.readouterr()
    assert sync.main(["--readme", str(ko), "--stdout"]) == 0
    assert capsys.readouterr().out.strip() == sync.render_managed_block(korean=True)


def test_repository_readme_managed_block_is_fresh():
    sync_mod = _load_script("sync_readme")
    ok, msg = sync_mod.sync_readme(REPO_ROOT / "README.md", check=True)
    assert ok, msg


def test_check_repository_passes_on_actual_repo_without_false_positives():
    check_mod = _load_script("check_repository")
    report = check_mod.run_checks(REPO_ROOT)
    assert report["ok"], json.dumps(report["errors"], ensure_ascii=False, indent=2)
    assert report["error_count"] == 0


def test_check_repository_notices_missing_privacy_guards(tmp_path):
    errors = _load_script("check_repository").check_required_files(tmp_path)
    assert {"scripts/pre_push_check.py", ".githooks/pre-push"} <= {error["path"] for error in errors}


def test_check_docs_links_handles_valid_external_anchors_template_and_broken(tmp_path):
    check_mod = _load_script("check_repository")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "guide.md").write_text("# Guide\n", encoding="utf-8")
    (tmp_path / "docs" / "README_TEMPLATE.md").write_text(
        "# <프로젝트명>\n\n[설정](<설정_경로>)\n[가이드]({guide_path})\n",
        encoding="utf-8",
    )
    (tmp_path / "README.md").write_text(
        "# Home\n\n"
        "[Guide](docs/guide.md#intro)\n"
        "[Anchor](#home)\n"
        "[Web](https://example.com/docs)\n"
        "```markdown\n[IgnoredInFence](docs/does-not-exist.md)\n```\n",
        encoding="utf-8",
    )

    assert check_mod.check_docs_links(tmp_path) == []

    (tmp_path / "README.md").write_text(
        "# Home\n\n[Broken](docs/missing.md)\n",
        encoding="utf-8",
    )
    errs = check_mod.check_docs_links(tmp_path)
    assert len(errs) == 1
    assert errs[0]["check"] == "docs_links"
    assert "docs/missing.md" in errs[0]["message"]


def test_local_markdown_section_links_match_current_headings():
    """Catch renamed sections in the guides and the installed skill, including cross-file links."""
    check = _load_script("check_repository")
    paths = list(REPO_ROOT.glob("*.md"))
    for folder in ("docs", "skill"):
        paths.extend((REPO_ROOT / folder).rglob("*.md"))
    docs = {p.resolve(): check._strip_code_blocks(p.read_text(encoding="utf-8")) for p in paths}
    headings = {
        path: {re.sub(r"[^\w -]", "", title.strip().lower()).replace(" ", "-")
               for title in re.findall(r"^#{1,6}[ \t]+(.+)$", text, re.MULTILINE)}
        for path, text in docs.items()
    }
    for path, text in docs.items():
        for link in check._MD_LINK_RE.findall(text):
            target, _, section = check._clean_link_target(link).partition("#")
            if not section or check._SCHEME_RE.match(target):
                continue
            dest = (path.parent / unquote(target)).resolve() if target else path
            if dest.suffix == ".md":
                assert unquote(section) in headings.get(dest, set()), (path.relative_to(REPO_ROOT), link)


def test_check_pr_body_rejects_unfilled_template_and_accepts_filled_pr():
    check_mod = _load_script("check_repository")
    template = (REPO_ROOT / ".github" / "pull_request_template.md").read_text(encoding="utf-8")

    template_errs = check_mod.check_pr_body(template)
    assert len(template_errs) == 2

    missing_errs = check_mod.check_pr_body("## 변경 내용\n\n충분한 변경 설명을 작성했습니다.\n")
    assert any("확인 방법과 결과" in e["message"] for e in missing_errs)

    filled = (
        "## 변경 내용\n\n"
        "- 저장소 자동화 스크립트와 한국어 README/운영 문서를 추가했습니다.\n\n"
        "## 확인 방법과 결과\n\n"
        "- 명령: `python -B scripts/check_repository.py`\n"
        "  - 결과: 모든 저장소 검사 통과\n"
    )
    assert check_mod.check_pr_body(filled) == []


def test_check_secrets_flags_token_without_exposing_secret_value(tmp_path):
    check_mod = _load_script("check_repository")
    synthetic = "ghp_" + ("A1b2C3d4" * 3)
    (tmp_path / "sample.txt").write_text(f"token = {synthetic}\n", encoding="utf-8")

    errs = check_mod.check_secrets(tmp_path)
    assert len(errs) == 1
    assert errs[0]["rule"] == "github_token"
    serialized = json.dumps(errs, ensure_ascii=False)
    assert synthetic not in serialized


def test_config_example_validates_with_real_config_loader(tmp_path):
    repo_str = str(REPO_ROOT)
    if repo_str not in sys.path:
        sys.path.insert(0, repo_str)
    from autodispatch.config import DEFAULT_CONFIG, Config, _merge

    raw = json.loads((REPO_ROOT / "config.example.json").read_text(encoding="utf-8"))
    cfg = Config(tmp_path, _merge(DEFAULT_CONFIG, raw))

    assert cfg.get("claude.model") == "claude-opus-5-5"
    assert cfg.get("claude.effort") == "high"
    assert cfg.get("agy.effort") == "xhigh"
    assert cfg.profile("default")["agy_model"] == "gemini-4-neon-xhigh"
    assert cfg.profile("hydrogen-test")["agy_model"] == "gemini-4-hydrogen-xhigh"
    assert cfg.profile("hydrogen-test")["opt_in"] is True


@pytest.mark.parametrize(
    ("xml_body", "expected_ok"),
    [
        ('<testsuite tests="0" failures="0" errors="0" skipped="0"></testsuite>', False),
        (
            '<testsuite tests="2" failures="0" errors="0" skipped="0">'
            '<testcase classname="a" name="t1"/><testcase classname="a" name="t2"/>'
            "</testsuite>",
            True,
        ),
        (
            '<testsuite tests="2" failures="0" errors="0" skipped="1">'
            '<testcase classname="a" name="t1"/>'
            '<testcase classname="a" name="t2"><skipped message="pwsh not installed"/></testcase>'
            "</testsuite>",
            True,
        ),
        (
            '<testsuite tests="2" failures="0" errors="0" skipped="1">'
            '<testcase classname="a" name="t1"/>'
            '<testcase classname="a" name="t2"><skipped message="broken fixture"/></testcase>'
            "</testsuite>",
            False,
        ),
        (
            '<testsuite tests="1" failures="1" errors="0" skipped="0">'
            '<testcase classname="a" name="t1"><failure message="boom"/></testcase>'
            "</testsuite>",
            False,
        ),
    ],
)
def test_run_tests_junit_evaluation(tmp_path, xml_body, expected_ok):
    runner = _load_script("run_tests")
    xml_path = tmp_path / "junit.xml"
    xml_path.write_text(xml_body, encoding="utf-8")

    res = runner.evaluate_junit_xml(xml_path)
    assert res["ok"] is expected_ok


def _isolated_ps_env(tmp_path: Path, *, with_offpath_agy: bool) -> tuple[dict[str, str], Path | None]:
    fake_local = tmp_path / "env_localappdata"
    fake_roaming = tmp_path / "env_appdata"
    fake_home = tmp_path / "env_userprofile"
    fake_local.mkdir(parents=True, exist_ok=True)
    fake_roaming.mkdir(parents=True, exist_ok=True)
    fake_home.mkdir(parents=True, exist_ok=True)

    agy_exe: Path | None = None
    if with_offpath_agy:
        agy_exe = fake_local / "agy" / "bin" / "agy.exe"
        agy_exe.parent.mkdir(parents=True, exist_ok=True)
        agy_exe.write_bytes(b"")

    env = dict(os.environ)
    for var in ("NEXUS_HOME", "NEXUS_INSTALL_PYTHON", "NEXUS_PYTHON"):
        env.pop(var, None)
    env["LOCALAPPDATA"] = str(fake_local)
    env["APPDATA"] = str(fake_roaming)
    env["USERPROFILE"] = str(fake_home)

    raw_path = env.get("PATH") or env.get("Path") or ""
    kept: list[str] = []
    for entry in raw_path.split(os.pathsep):
        if not entry:
            continue
        p = Path(entry)
        if (p / "agy.exe").exists() or (p / "agy.cmd").exists():
            continue
        kept.append(entry)
    env["PATH"] = os.pathsep.join(kept)
    env.pop("Path", None)
    return env, agy_exe


def _run_ps_file(script: Path, args: list[str], *, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    assert _WIN_POWERSHELL is not None
    cmd = [_WIN_POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script), *args]
    return subprocess.run(
        cmd,
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=90,
    )


def _run_ps_encoded(code: str, *, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    assert _WIN_POWERSHELL is not None
    encoded = base64.b64encode(code.encode("utf-16le")).decode("ascii")
    cmd = [_WIN_POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded]
    return subprocess.run(
        cmd,
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )


def _find_json_line(stdout: str, required_key: str) -> dict:
    for line in stdout.splitlines():
        s = line.strip()
        if not (s.startswith("{") and s.endswith("}")):
            continue
        try:
            obj = json.loads(s)
        except ValueError:
            continue
        if isinstance(obj, dict) and required_key in obj:
            return obj
    raise AssertionError(f"No JSON line containing {required_key!r} found in stdout:\n{stdout}")


@pytest.mark.skipif(not _WIN_POWERSHELL, reason="Windows PowerShell 5.1 required")
def test_setup_ps1_invoke_python_stdout_exit0_and_nonzero(tmp_path):
    setup_ps1 = REPO_ROOT / "scripts" / "setup.ps1"
    env, agy_exe = _isolated_ps_env(tmp_path, with_offpath_agy=True)
    assert agy_exe is not None

    # 1. Success case: Python emits JSON to stdout and exits 0; setup must return scalar 0 and finish dry-run.
    skills = tmp_path / "skills"
    launcher = tmp_path / "launcher"
    state = tmp_path / "state"
    cp_ok = _run_ps_file(
        setup_ps1,
        [
            "-DryRun",
            "-SkipReadmeSync",
            "-Python",
            sys.executable,
            "-SkillsRoot",
            str(skills),
            "-LauncherDir",
            str(launcher),
            "-StateRoot",
            str(state),
        ],
        env=env,
    )
    assert cp_ok.returncode == 0, f"stdout:\n{cp_ok.stdout}\nstderr:\n{cp_ok.stderr}"
    cfg_plan = _find_json_line(cp_ok.stdout, "config_path")
    assert cfg_plan["ok"] is True
    assert cfg_plan["applied"] is False
    assert Path(cfg_plan["config_path"]).resolve() == (state / "config.json").resolve()
    assert "Plan/dry-run complete." in cp_ok.stdout
    assert "Failed to plan/update" not in (cp_ok.stdout + cp_ok.stderr)
    assert not (state / "config.json").exists()
    assert not (skills / "nexus").exists()

    # 2. SkipInstall dry-run with omitted SkillsRoot/LauncherDir and all-default omitted options (PS 5.1 empty-argv regression)
    skip_state = tmp_path / "skip_state"
    cp_skip_state = _run_ps_file(
        setup_ps1,
        [
            "-DryRun",
            "-SkipInstall",
            "-SkipReadmeSync",
            "-Python",
            sys.executable,
            "-StateRoot",
            str(skip_state),
        ],
        env=env,
    )
    assert cp_skip_state.returncode == 0, f"stdout:\n{cp_skip_state.stdout}\nstderr:\n{cp_skip_state.stderr}"
    skip_plan = _find_json_line(cp_skip_state.stdout, "config_path")
    assert skip_plan["applied"] is False
    assert Path(skip_plan["config_path"]).resolve() == (skip_state / "config.json").resolve()
    assert not (skip_state / "config.json").exists()

    cp_skip_defaults = _run_ps_file(
        setup_ps1,
        [
            "-DryRun",
            "-SkipInstall",
            "-SkipReadmeSync",
            "-Python",
            sys.executable,
        ],
        env=env,
    )
    assert cp_skip_defaults.returncode == 0, f"stdout:\n{cp_skip_defaults.stdout}\nstderr:\n{cp_skip_defaults.stderr}"
    skip_def_plan = _find_json_line(cp_skip_defaults.stdout, "config_path")
    assert skip_def_plan["applied"] is False
    assert Path(skip_def_plan["config_path"]).resolve() == (tmp_path / "env_localappdata" / "nexus" / "config.json").resolve()
    assert not (tmp_path / "env_localappdata" / "nexus" / "config.json").exists()

    # 3. Non-zero case: Python emits JSON error and exits 1; setup must return non-zero with scalar exit code.
    bad_cfg_state = tmp_path / "bad_cfg_state"
    bad_cfg_state.mkdir(parents=True, exist_ok=True)
    (bad_cfg_state / "config.json").write_text(
        json.dumps({"claude": {"model": "invalid-override-model"}}),
        encoding="utf-8",
    )
    cp_fail = _run_ps_file(
        setup_ps1,
        [
            "-Apply",
            "-SkipInstall",
            "-SkipReadmeSync",
            "-Python",
            sys.executable,
            "-StateRoot",
            str(bad_cfg_state),
        ],
        env=env,
    )
    assert cp_fail.returncode == 1, f"stdout:\n{cp_fail.stdout}\nstderr:\n{cp_fail.stderr}"
    err_json = _find_json_line(cp_fail.stdout, "error")
    assert err_json["error"] == "FIXED_MODEL_POLICY"
    assert "(exit 1)" in (cp_fail.stdout + cp_fail.stderr)


@pytest.mark.skipif(not _WIN_POWERSHELL, reason="Windows PowerShell 5.1 required")
def test_setup_ps1_preserves_custom_state_on_update_and_refuses_invalid_target(tmp_path):
    setup_ps1 = REPO_ROOT / "scripts" / "setup.ps1"
    skills = tmp_path / "skills"
    launcher = tmp_path / "launcher"
    custom_state = tmp_path / "custom-state"

    # 1. Initial install with explicit custom state (no off-PATH agy yet)
    env_init, _ = _isolated_ps_env(tmp_path, with_offpath_agy=False)
    cp_init = _run_ps_file(
        setup_ps1,
        [
            "-Apply",
            "-SkipReadmeSync",
            "-Python",
            sys.executable,
            "-SkillsRoot",
            str(skills),
            "-LauncherDir",
            str(launcher),
            "-StateRoot",
            str(custom_state),
        ],
        env=env_init,
    )
    assert cp_init.returncode == 0, f"stdout:\n{cp_init.stdout}\nstderr:\n{cp_init.stderr}"
    assert (skills / "nexus" / "SKILL.md").is_file()
    assert (launcher / "nexus.cmd").is_file()
    assert not (custom_state / "config.json").exists()

    # 2. Introduce off-PATH agy.exe; update DRY-RUN omitting -StateRoot must plan config into custom_state without writing
    env_offpath, agy_exe = _isolated_ps_env(tmp_path, with_offpath_agy=True)
    assert agy_exe is not None
    default_state = tmp_path / "env_localappdata" / "nexus"

    cp_dry = _run_ps_file(
        setup_ps1,
        [
            "-DryRun",
            "-SkipReadmeSync",
            "-Python",
            sys.executable,
            "-SkillsRoot",
            str(skills),
            "-LauncherDir",
            str(launcher),
        ],
        env=env_offpath,
    )
    assert cp_dry.returncode == 0, f"stdout:\n{cp_dry.stdout}\nstderr:\n{cp_dry.stderr}"
    cfg_plan = _find_json_line(cp_dry.stdout, "config_path")
    assert cfg_plan["applied"] is False
    assert Path(cfg_plan["config_path"]).resolve() == (custom_state / "config.json").resolve()
    assert not (custom_state / "config.json").exists()
    assert not default_state.exists()

    # 2b. SkipInstall dry-run omitting -StateRoot also preserves existing custom_state manifest (never defaults)
    cp_skip_custom = _run_ps_file(
        setup_ps1,
        [
            "-DryRun",
            "-SkipInstall",
            "-SkipReadmeSync",
            "-Python",
            sys.executable,
            "-SkillsRoot",
            str(skills),
            "-LauncherDir",
            str(launcher),
        ],
        env=env_offpath,
    )
    assert cp_skip_custom.returncode == 0, f"stdout:\n{cp_skip_custom.stdout}\nstderr:\n{cp_skip_custom.stderr}"
    skip_custom_plan = _find_json_line(cp_skip_custom.stdout, "config_path")
    assert skip_custom_plan["applied"] is False
    assert Path(skip_custom_plan["config_path"]).resolve() == (custom_state / "config.json").resolve()
    assert not (custom_state / "config.json").exists()
    assert not default_state.exists()

    # 3. Update APPLY omitting -StateRoot must keep custom_state and write off-PATH agy config there, not default state
    cp_upd = _run_ps_file(
        setup_ps1,
        [
            "-Apply",
            "-SkipReadmeSync",
            "-Python",
            sys.executable,
            "-SkillsRoot",
            str(skills),
            "-LauncherDir",
            str(launcher),
        ],
        env=env_offpath,
    )
    assert cp_upd.returncode == 0, f"stdout:\n{cp_upd.stdout}\nstderr:\n{cp_upd.stderr}"
    assert (custom_state / "config.json").is_file()
    written_cfg = json.loads((custom_state / "config.json").read_text(encoding="utf-8"))
    assert Path(written_cfg["agy"]["exe"][0]).resolve() == agy_exe.resolve()
    assert not default_state.exists()
    launcher_text = (launcher / "nexus.cmd").read_text(encoding="utf-8")
    if 'set "_NEXUS_HOME_HEX=' in launcher_text:
        encoded = launcher_text.split('set "_NEXUS_HOME_HEX=', 1)[1].split('"', 1)[0]
        embedded = bytes.fromhex(encoded).decode("utf-8")
    else:
        embedded = launcher_text.split('set "NEXUS_HOME=', 1)[1].split('"', 1)[0].replace("%%", "%")
    assert Path(embedded) == custom_state.resolve()

    # 4. Refused install target must fail BEFORE writing config.json
    bad_skills = tmp_path / "bad-skills"
    bad_launcher = tmp_path / "bad-launcher"
    bad_state = tmp_path / "bad-state"
    foreign_dir = bad_skills / "nexus"
    foreign_dir.mkdir(parents=True, exist_ok=True)
    (foreign_dir / "foreign.txt").write_text("do not overwrite", encoding="utf-8")

    cp_refused = _run_ps_file(
        setup_ps1,
        [
            "-Apply",
            "-SkipReadmeSync",
            "-Python",
            sys.executable,
            "-SkillsRoot",
            str(bad_skills),
            "-LauncherDir",
            str(bad_launcher),
            "-StateRoot",
            str(bad_state),
        ],
        env=env_offpath,
    )
    assert cp_refused.returncode != 0, f"expected refusal, got 0:\n{cp_refused.stdout}"
    assert not (bad_state / "config.json").exists()
    assert (foreign_dir / "foreign.txt").read_text(encoding="utf-8") == "do not overwrite"


@pytest.mark.skipif(not _WIN_POWERSHELL, reason="Windows PowerShell 5.1 required")
def test_configure_github_ps1_dry_run_and_outcome_semantics():
    cfg_ps1 = REPO_ROOT / "scripts" / "configure-github.ps1"

    # 1. Dry-run is strictly non-network and reports exact plan
    cp_plan = _run_ps_file(cfg_ps1, ["-Repository", "do-hyng/Nexus", "-DryRun"])
    assert cp_plan.returncode == 0, f"stdout:\n{cp_plan.stdout}\nstderr:\n{cp_plan.stderr}"
    plan = json.loads(cp_plan.stdout)
    assert plan["ok"] is True
    assert plan["applied"] is False
    assert plan["creates_repository"] is False
    assert plan["changes_visibility"] is False
    assert plan["planned_branch_protection"]["payload"]["required_status_checks"]["strict"] is True
    assert plan["planned_branch_protection"]["payload"]["required_status_checks"]["contexts"] == ["check"]

    # 2. Exercise real helper functions extracted via PowerShell AST (zero network, zero tokens)
    harness = r"""
Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
$tokens = $null
$parseErrors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($env:NEXUS_CFG_GH_SCRIPT, [ref]$tokens, [ref]$parseErrors)
if ($parseErrors.Count -gt 0) { throw "Parse errors in configure-github.ps1" }
$want = @("Get-ObjProp", "Test-RepositorySettings", "Resolve-BranchProtectionOutcome", "Resolve-FinalConfigureOutcome")
foreach ($fn in $ast.FindAll({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] }, $true)) {
    if ($want -contains $fn.Name) {
        Invoke-Expression $fn.Extent.Text
    }
}

$validGet = @{
    Ok = $true
    StatusCode = 200
    Message = $null
    Data = @{
        required_status_checks = @{ strict = $true; contexts = @("check") }
        enforce_admins = @{ enabled = $true }
        required_pull_request_reviews = @{ required_approving_review_count = 0 }
    }
}
$mismatchStrictGet = @{
    Ok = $true
    StatusCode = 200
    Message = $null
    Data = @{
        required_status_checks = @{ strict = $false; contexts = @("check") }
        enforce_admins = @{ enabled = $true }
        required_pull_request_reviews = @{ required_approving_review_count = 0 }
    }
}
$mismatchApprovalsGet = @{
    Ok = $true
    StatusCode = 200
    Message = $null
    Data = @{
        required_status_checks = @{ strict = $true; contexts = @("check") }
        enforce_admins = @{ enabled = $true }
        required_pull_request_reviews = @{ required_approving_review_count = 1 }
    }
}
$mismatchContextGet = @{
    Ok = $true
    StatusCode = 200
    Message = $null
    Data = @{
        required_status_checks = @{ strict = $true; contexts = @("other-job") }
        enforce_admins = @{ enabled = $true }
        required_pull_request_reviews = @{ required_approving_review_count = 0 }
    }
}

$putOk = @{ Ok = $true; StatusCode = 200; Message = $null; Data = @{} }
$getFail = @{ Ok = $false; StatusCode = 500; Message = "readback boom"; Data = $null }
$put403Plan = @{ Ok = $false; StatusCode = 403; Message = "Upgrade to GitHub Pro or make this repository public to enable this feature."; Data = $null }
$put403Auth = @{ Ok = $false; StatusCode = 403; Message = "Resource not accessible by integration"; Data = $null }

$cReadbackFail = Resolve-BranchProtectionOutcome -ProtPut $putOk -ProtGet $getFail -Branch "main" -RequiredCheck "check" -InitialPrivate $true -RequireBranchProtection $false
$cMismatchStrict = Resolve-BranchProtectionOutcome -ProtPut $putOk -ProtGet $mismatchStrictGet -Branch "main" -RequiredCheck "check" -InitialPrivate $true -RequireBranchProtection $false
$cMismatchApprovals = Resolve-BranchProtectionOutcome -ProtPut $putOk -ProtGet $mismatchApprovalsGet -Branch "main" -RequiredCheck "check" -InitialPrivate $true -RequireBranchProtection $false
$cMismatchContext = Resolve-BranchProtectionOutcome -ProtPut $putOk -ProtGet $mismatchContextGet -Branch "main" -RequiredCheck "check" -InitialPrivate $true -RequireBranchProtection $false
$cValid = Resolve-BranchProtectionOutcome -ProtPut $putOk -ProtGet $validGet -Branch "main" -RequiredCheck "check" -InitialPrivate $true -RequireBranchProtection $false
$cPlanPrivate = Resolve-BranchProtectionOutcome -ProtPut $put403Plan -ProtGet $null -Branch "main" -RequiredCheck "check" -InitialPrivate $true -RequireBranchProtection $false
$cPlanPrivateReq = Resolve-BranchProtectionOutcome -ProtPut $put403Plan -ProtGet $null -Branch "main" -RequiredCheck "check" -InitialPrivate $true -RequireBranchProtection $true
$cAuth403 = Resolve-BranchProtectionOutcome -ProtPut $put403Auth -ProtGet $null -Branch "main" -RequiredCheck "check" -InitialPrivate $true -RequireBranchProtection $false
$cPlanPublic = Resolve-BranchProtectionOutcome -ProtPut $put403Plan -ProtGet $null -Branch "main" -RequiredCheck "check" -InitialPrivate $false -RequireBranchProtection $false

$badRepo = Test-RepositorySettings -RepoData @{
    private = $true
    default_branch = "main"
    allow_squash_merge = $true
    allow_merge_commit = $true
    allow_rebase_merge = $false
    delete_branch_on_merge = $true
    allow_auto_merge = $false
} -ExpectedBranch "main" -InitialPrivate $true
$finalBadRepo = Resolve-FinalConfigureOutcome -RepoVerified $badRepo.Verified -ProtectionOutcome $cValid
$finalReadbackFail = Resolve-FinalConfigureOutcome -RepoVerified $true -ProtectionOutcome $cReadbackFail

[ordered]@{
    readback_fail = $cReadbackFail
    mismatch_strict = $cMismatchStrict
    mismatch_approvals = $cMismatchApprovals
    mismatch_context = $cMismatchContext
    valid = $cValid
    plan_private = $cPlanPrivate
    plan_private_req = $cPlanPrivateReq
    auth_403 = $cAuth403
    plan_public = $cPlanPublic
    bad_repo_verified = $badRepo.Verified
    final_bad_repo = $finalBadRepo
    final_readback_fail = $finalReadbackFail
} | ConvertTo-Json -Depth 8
"""
    env = dict(os.environ)
    env["NEXUS_CFG_GH_SCRIPT"] = str(cfg_ps1)
    cp_unit = _run_ps_encoded(harness, env=env)
    assert cp_unit.returncode == 0, f"stdout:\n{cp_unit.stdout}\nstderr:\n{cp_unit.stderr}"
    res = json.loads(cp_unit.stdout)

    assert res["readback_fail"]["ExitCode"] == 1
    assert res["readback_fail"]["Report"]["status"] == "READBACK_FAILED"
    assert res["readback_fail"]["Report"]["verified"] is False
    assert res["final_readback_fail"]["Ok"] is False
    assert res["final_readback_fail"]["ExitCode"] == 1

    for key in ("mismatch_strict", "mismatch_approvals", "mismatch_context"):
        assert res[key]["ExitCode"] == 1
        assert res[key]["Report"]["status"] == "VERIFICATION_MISMATCH"
        assert res[key]["Report"]["verified"] is False

    assert res["valid"]["ExitCode"] == 0
    assert res["valid"]["Report"]["status"] == "ENABLED"
    assert res["valid"]["Report"]["verified"] is True

    assert res["plan_private"]["ExitCode"] == 0
    assert res["plan_private"]["Report"]["status"] == "UNAVAILABLE_ON_CURRENT_PLAN"
    assert res["plan_private"]["Report"]["visibility_unchanged"] is True

    assert res["plan_private_req"]["ExitCode"] == 1
    assert res["plan_private_req"]["Report"]["status"] == "UNAVAILABLE_ON_CURRENT_PLAN"

    assert res["auth_403"]["ExitCode"] == 1
    assert res["auth_403"]["Report"]["status"] == "FORBIDDEN"

    assert res["plan_public"]["ExitCode"] == 1
    assert res["plan_public"]["Report"]["status"] == "FORBIDDEN"

    assert res["bad_repo_verified"] is False
    assert res["final_bad_repo"]["Ok"] is False
    assert res["final_bad_repo"]["ExitCode"] == 1


@pytest.mark.skipif(not _WIN_POWERSHELL, reason="Windows PowerShell 5.1 required")
def test_ci_workflow_strict_windows_temp_cleanup_guard():
    ci_text = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "[System.IO.Path]::GetFullPath" in ci_text
    assert "[System.IO.Path]::DirectorySeparatorChar" in ci_text
    assert "[System.StringComparison]::OrdinalIgnoreCase" in ci_text
    assert "[System.IO.FileAttributes]::ReparsePoint" in ci_text
    assert "-not [string]::Equals($cleanCand, $cleanRoot" in ci_text

    # Verify the strict-child predicate rejects root equality, sibling prefix, traversal, and drive root
    guard_ps = r"""
Set-StrictMode -Version Latest
function Test-StrictChild {
    param([string]$Root, [string]$Candidate)
    $cleanRoot = [System.IO.Path]::GetFullPath($Root).TrimEnd('\', '/')
    $cleanDrive = [System.IO.Path]::GetPathRoot($cleanRoot).TrimEnd('\', '/')
    $cleanCand = [System.IO.Path]::GetFullPath($Candidate).TrimEnd('\', '/')
    $cleanPrefix = $cleanRoot + [System.IO.Path]::DirectorySeparatorChar
    return (
        -not [string]::IsNullOrWhiteSpace($cleanRoot) -and
        -not [string]::Equals($cleanRoot, $cleanDrive, [System.StringComparison]::OrdinalIgnoreCase) -and
        -not [string]::Equals($cleanCand, $cleanRoot, [System.StringComparison]::OrdinalIgnoreCase) -and
        $cleanCand.StartsWith($cleanPrefix, [System.StringComparison]::OrdinalIgnoreCase)
    )
}
[ordered]@{
    strict_child = Test-StrictChild "D:\a\_temp" "D:\a\_temp\nexus-ci-123"
    mixed_case_child = Test-StrictChild "D:\a\_temp" "d:\A\_TEMP\nexus-ci-123"
    equal_root = Test-StrictChild "D:\a\_temp" "D:\a\_temp"
    sibling_prefix = Test-StrictChild "D:\a\_temp" "D:\a\_temp2\nexus-ci-123"
    traversal_escape = Test-StrictChild "D:\a\_temp" "D:\a\_temp\..\other"
    drive_root = Test-StrictChild "C:\" "C:\nexus-ci-123"
} | ConvertTo-Json -Depth 4
"""
    cp = _run_ps_encoded(guard_ps)
    assert cp.returncode == 0, f"stdout:\n{cp.stdout}\nstderr:\n{cp.stderr}"
    res = json.loads(cp.stdout)
    assert res["strict_child"] is True
    assert res["mixed_case_child"] is True
    assert res["equal_root"] is False
    assert res["sibling_prefix"] is False
    assert res["traversal_escape"] is False
    assert res["drive_root"] is False
