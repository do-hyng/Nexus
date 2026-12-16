"""Safe allowlisted install, update, and uninstall lifecycle for Nexus.

Invoked by thin PowerShell entrypoints (install.ps1 / uninstall.ps1) in both
source-repository and installed-skill layouts. Uses Python stdlib only and
writes all JSON as UTF-8 without BOM via autodispatch.util.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

if __name__ == "__main__":
    _here = os.path.normcase(os.path.abspath(os.path.dirname(__file__)))
    _pkg_root = os.path.dirname(os.path.abspath(os.path.dirname(__file__)))
    sys.path = [_pkg_root] + [p for p in sys.path if p and os.path.normcase(os.path.abspath(p)) != _here]

from autodispatch import __version__, skillcheck
from autodispatch.config import PRODUCT, default_state_root, resolve_state_root
from autodispatch.policy import normalize_rel
from autodispatch.skillcheck import is_reparse_link
from autodispatch.util import (
    AutoDispatchError,
    atomic_write_bytes,
    atomic_write_json,
    iso,
    new_id,
    read_json,
    sha256_bytes,
    sha256_file,
    sha256_text,
)

MANIFEST_SCHEMA = "nexus-install-manifest/1"
LOCAL_MANIFEST_REL = "scripts/.nexus-manifest.json"
SKILL_DIR_NAME = PRODUCT  # "nexus"
LAUNCHER_NAME = "nexus.cmd"

_REF_MD_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*\.md$")
_PY_MOD_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\.py$")
_SCHEMA_FILE_RE = re.compile(r"^[A-Za-z0-9_.-]+\.schema\.json$")
_FORBIDDEN_SEGMENTS = {
    ".git", ".runtime", ".state", ".venv", "inputs", "tests", "__pycache__",
    ".agents", ".claude", ".gemini", "logs",
}
_FORBIDDEN_FILE_RE = re.compile(
    r"^(?:\.env(?:\..+)?|.*\.pem|.*\.key|.*\.log|.*\.db|.*\.sqlite.*|.*\.pyc|.*\.pyo|"
    r"settings\.json|config\.json|.*(?:secret|token|credential|auth).*)$",
    re.IGNORECASE,
)


def default_skills_root() -> Path:
    return Path.home() / ".agents" / "skills"


def default_launcher_dir() -> Path:
    if os.name == "nt":
        return Path("D:/Works")
    return Path.home() / ".local" / "bin"


def _norm(path: Path) -> str:
    return os.path.normcase(os.path.realpath(str(path)))


def is_within(path: Path, root: Path) -> bool:
    base = _norm(root)
    target = _norm(path)
    try:
        return os.path.commonpath([base, target]) == base
    except ValueError:
        return False


def _reject_bad_raw_path(raw: str, label: str) -> None:
    if not raw or not raw.strip():
        raise AutoDispatchError("UNSAFE_PATH", f"{label} path must not be empty", field=label)
    if any(ch in raw for ch in ("\x00", "\r", "\n", '"', "*", "?")):
        raise AutoDispatchError("UNSAFE_PATH", f"{label} contains illegal characters", field=label, path=raw)


def _check_reparse_chain(path: Path, label: str) -> None:
    """Reject if path or its immediate parent chain within the target is a symlink/junction."""
    if is_reparse_link(path):
        raise AutoDispatchError("UNSAFE_REPARSE_PATH", f"{label} is a symlink or reparse point: {path}",
                                field=label, path=str(path))


def _resolve_safe_dir(raw: str | Path, label: str, *, allow_home_child: bool = True) -> Path:
    raw_str = str(raw)
    _reject_bad_raw_path(raw_str, label)
    expanded = Path(raw_str).expanduser()
    # Check reparse on the path itself and its nearest existing ancestor(s).
    abs_lex = Path(os.path.abspath(str(expanded)))
    _check_reparse_chain(abs_lex, label)
    cur = abs_lex
    while not (cur.exists() or is_reparse_link(cur)) and cur.parent != cur:
        cur = cur.parent
    _check_reparse_chain(cur, f"{label}.ancestor")
    if cur.parent != cur:
        _check_reparse_chain(cur.parent, f"{label}.parent")

    resolved = Path(os.path.realpath(str(abs_lex)))
    if len(resolved.parts) <= 1 or resolved.parent == resolved:
        raise AutoDispatchError("UNSAFE_ROOT", f"{label} cannot be a filesystem or drive root: {resolved}",
                                field=label, path=str(resolved))

    home = Path(os.path.realpath(str(Path.home())))
    if _norm(resolved) == _norm(home):
        raise AutoDispatchError("UNSAFE_ROOT", f"{label} cannot be the user home directory itself: {resolved}",
                                field=label, path=str(resolved))
    if not allow_home_child and _norm(resolved) == _norm(home):
        raise AutoDispatchError("UNSAFE_ROOT", f"{label} cannot be home root", field=label, path=str(resolved))

    if os.name == "nt":
        sys_root = os.environ.get("SystemRoot") or r"C:\Windows"
        win_dir = Path(os.path.realpath(sys_root))
        if is_within(resolved, win_dir):
            raise AutoDispatchError("UNSAFE_ROOT", f"{label} cannot be inside Windows system directory: {resolved}",
                                    field=label, path=str(resolved))
        drive = resolved.drive or "C:"
        blocked_exact = {
            _norm(Path(f"{drive}\\Users")),
            _norm(Path(f"{drive}\\Program Files")),
            _norm(Path(f"{drive}\\Program Files (x86)")),
            _norm(Path(f"{drive}\\ProgramData")),
        }
        if _norm(resolved) in blocked_exact:
            raise AutoDispatchError("UNSAFE_ROOT", f"{label} cannot be a protected system root: {resolved}",
                                    field=label, path=str(resolved))
    return resolved


def validate_destinations(
    skills_root_arg: str | Path | None,
    launcher_dir_arg: str | Path | None,
    state_root_arg: str | Path | None,
) -> dict[str, Path]:
    skills_root = _resolve_safe_dir(skills_root_arg or default_skills_root(), "skills_root")
    launcher_dir = _resolve_safe_dir(launcher_dir_arg or default_launcher_dir(), "launcher_dir")
    state_raw = state_root_arg if state_root_arg else resolve_state_root(None)
    state_root = _resolve_safe_dir(state_raw, "state_root")

    skill_dir = skills_root / SKILL_DIR_NAME
    launcher_path = launcher_dir / LAUNCHER_NAME

    _check_reparse_chain(skill_dir, "skill_dir")
    _check_reparse_chain(launcher_path, "launcher_path")
    _check_reparse_chain(state_root / "install", "install_state_dir")
    _check_reparse_chain(state_root / "install" / "backups", "backup_root")

    if not is_within(skill_dir, skills_root) or _norm(skill_dir) == _norm(skills_root):
        raise AutoDispatchError("UNSAFE_PATH", "resolved skill_dir escaped skills_root",
                                skill_dir=str(skill_dir), skills_root=str(skills_root))
    if not is_within(launcher_path, launcher_dir) or _norm(launcher_path) == _norm(launcher_dir):
        raise AutoDispatchError("UNSAFE_PATH", "resolved launcher_path escaped launcher_dir",
                                launcher_path=str(launcher_path), launcher_dir=str(launcher_dir))
    if is_within(state_root, skill_dir) or is_within(skill_dir, state_root):
        raise AutoDispatchError("UNSAFE_LAYOUT", "state_root and skill_dir must be disjoint directories",
                                state_root=str(state_root), skill_dir=str(skill_dir))
    if is_within(launcher_path, skill_dir) or is_within(launcher_path, state_root):
        raise AutoDispatchError("UNSAFE_LAYOUT", "launcher_path must stay outside skill_dir and state_root",
                                launcher_path=str(launcher_path))

    return {
        "skills_root": skills_root,
        "skill_dir": skill_dir,
        "launcher_dir": launcher_dir,
        "launcher_path": launcher_path,
        "state_root": state_root,
    }


def detect_source_layout(source_root: Path | None = None) -> dict[str, Path | str]:
    """Locate skill, scripts, and runtime roots from either repo or installed layout."""
    candidates: list[Path] = []
    if source_root is not None:
        candidates.append(Path(source_root).expanduser().resolve())
    else:
        pkg_root = Path(__file__).resolve().parent.parent
        candidates.append(pkg_root)
        if pkg_root.name == "runtime" and pkg_root.parent.name == "scripts":
            candidates.append(pkg_root.parent.parent)

    for root in candidates:
        if (
            (root / "run.py").is_file()
            and (root / "skill" / "SKILL.md").is_file()
            and (root / "install.ps1").is_file()
            and (root / "uninstall.ps1").is_file()
        ):
            return {
                "kind": "source",
                "root": root,
                "skill_src": root / "skill",
                "scripts_src": root,
                "runtime_src": root,
            }
        if (
            (root / "SKILL.md").is_file()
            and (root / "scripts" / "runtime" / "run.py").is_file()
            and (root / "scripts" / "install.ps1").is_file()
            and (root / "scripts" / "uninstall.ps1").is_file()
        ):
            return {
                "kind": "installed",
                "root": root,
                "skill_src": root,
                "scripts_src": root / "scripts",
                "runtime_src": root / "scripts" / "runtime",
            }
    raise AutoDispatchError(
        "SOURCE_LAYOUT_NOT_FOUND",
        "could not locate Nexus source or installed package files",
        searched=[str(c) for c in candidates],
    )


def _assert_safe_source_file(src: Path, base: Path, dest_rel: str) -> bytes:
    if is_reparse_link(src) or not is_within(src, base):
        raise AutoDispatchError("UNSAFE_SOURCE_LINK", f"source file is a symlink or escapes root: {src}")
    if not src.is_file():
        raise AutoDispatchError("SOURCE_FILE_MISSING", f"required package file missing: {src}", rel=dest_rel)
    parts = [p.lower() for p in Path(dest_rel).parts]
    if any(seg in _FORBIDDEN_SEGMENTS for seg in parts):
        raise AutoDispatchError("FORBIDDEN_PACKAGE_FILE", f"forbidden path in allowlist: {dest_rel}")
    if _FORBIDDEN_FILE_RE.match(src.name):
        raise AutoDispatchError("FORBIDDEN_PACKAGE_FILE", f"forbidden file in allowlist: {src.name}")
    return src.read_bytes()


def collect_payload(layout: dict[str, Path | str]) -> dict[str, bytes]:
    """Build the explicit allowlisted mapping of destination relative path -> file bytes."""
    skill_src = Path(layout["skill_src"])
    scripts_src = Path(layout["scripts_src"])
    runtime_src = Path(layout["runtime_src"])
    payload: dict[str, bytes] = {}

    def add_file(dest_rel: str, src: Path, base: Path) -> None:
        norm_rel = normalize_rel(dest_rel)
        if norm_rel is None:
            raise AutoDispatchError("UNSAFE_PATH", f"invalid destination relative path: {dest_rel}")
        payload[norm_rel] = _assert_safe_source_file(src, base, norm_rel)

    # 1. Skill files
    add_file("SKILL.md", skill_src / "SKILL.md", skill_src)
    add_file("agents/openai.yaml", skill_src / "agents" / "openai.yaml", skill_src)
    refs_dir = skill_src / "references"
    if refs_dir.exists():
        if is_reparse_link(refs_dir) or not refs_dir.is_dir():
            raise AutoDispatchError("UNSAFE_SOURCE_LINK", f"references dir is unsafe: {refs_dir}")
        for entry in sorted(refs_dir.iterdir()):
            if entry.is_file() and _REF_MD_RE.match(entry.name):
                add_file(f"references/{entry.name}", entry, skill_src)

    # Ship only the opt-in helpers. Never copy an arbitrary scripts tree.
    helpers = skill_src / "scripts"
    if is_reparse_link(helpers):
        raise AutoDispatchError("UNSAFE_SOURCE_LINK", f"scripts dir is unsafe: {helpers}")
    for name in ("probes.cjs", "ranges.py", "delivery.py", "checks.py"):
        add_file(f"scripts/{name}", helpers / name, skill_src)

    # 2. Installer scripts (so installed skill is self-contained for updates/uninstall)
    add_file("scripts/install.ps1", scripts_src / "install.ps1", scripts_src)
    add_file("scripts/uninstall.ps1", scripts_src / "uninstall.ps1", scripts_src)

    # 3. Runtime entrypoint + autodispatch package + adapters + schemas
    add_file("scripts/runtime/run.py", runtime_src / "run.py", runtime_src)

    pkg_dir = runtime_src / "autodispatch"
    if is_reparse_link(pkg_dir) or not pkg_dir.is_dir():
        raise AutoDispatchError("SOURCE_FILE_MISSING", f"runtime package directory missing: {pkg_dir}")
    for entry in sorted(pkg_dir.iterdir()):
        if entry.is_file() and _PY_MOD_RE.match(entry.name):
            low = entry.name.lower()
            if low.startswith("test_") or low.endswith("_test.py"):
                continue
            add_file(f"scripts/runtime/autodispatch/{entry.name}", entry, runtime_src)

    adapters_dir = pkg_dir / "adapters"
    if is_reparse_link(adapters_dir) or not adapters_dir.is_dir():
        raise AutoDispatchError("SOURCE_FILE_MISSING", f"adapters directory missing: {adapters_dir}")
    for entry in sorted(adapters_dir.iterdir()):
        if entry.is_file() and _PY_MOD_RE.match(entry.name):
            low = entry.name.lower()
            if low.startswith("test_") or low.endswith("_test.py"):
                continue
            add_file(f"scripts/runtime/autodispatch/adapters/{entry.name}", entry, runtime_src)

    schemas_dir = pkg_dir / "schemas"
    if is_reparse_link(schemas_dir) or not schemas_dir.is_dir():
        raise AutoDispatchError("SOURCE_FILE_MISSING", f"schemas directory missing: {schemas_dir}")
    schema_count = 0
    for entry in sorted(schemas_dir.iterdir()):
        if entry.is_file() and _SCHEMA_FILE_RE.match(entry.name):
            add_file(f"scripts/runtime/autodispatch/schemas/{entry.name}", entry, runtime_src)
            schema_count += 1

    required = (
        "scripts/runtime/autodispatch/__init__.py",
        "scripts/runtime/autodispatch/cli.py",
        "scripts/runtime/autodispatch/skillcheck.py",
        "scripts/runtime/autodispatch/installer.py",
        "scripts/runtime/autodispatch/adapters/__init__.py",
    )
    missing = [r for r in required if r not in payload]
    if missing or schema_count == 0:
        raise AutoDispatchError("SOURCE_INCOMPLETE", "allowlisted runtime payload is incomplete",
                                missing=missing, schema_count=schema_count)
    return payload


def _scan_safe_tree(root: Path) -> tuple[dict[str, Path], list[str]]:
    """Walk root without following links, rejecting any symlink/reparse escape."""
    if is_reparse_link(root):
        raise AutoDispatchError("UNSAFE_REPARSE_PATH", f"directory is a symlink/junction: {root}", path=str(root))
    files: dict[str, Path] = {}
    dirs: list[str] = []
    if not root.exists():
        return files, dirs
    if not root.is_dir():
        raise AutoDispatchError("PATH_NOT_DIRECTORY", f"expected directory, found file: {root}", path=str(root))

    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        cur = Path(dirpath)
        for d in sorted(dirnames):
            dp = cur / d
            if is_reparse_link(dp) or not is_within(dp, root):
                raise AutoDispatchError("UNSAFE_REPARSE_PATH", f"refusing symlink/junction inside target: {dp}",
                                        path=str(dp))
            dirs.append(dp.relative_to(root).as_posix())
        for f in sorted(filenames):
            fp = cur / f
            if is_reparse_link(fp) or not is_within(fp, root):
                raise AutoDispatchError("UNSAFE_REPARSE_PATH", f"refusing symlink/reparse file inside target: {fp}",
                                        path=str(fp))
            files[fp.relative_to(root).as_posix()] = fp
    return files, dirs


def _target_id(skill_dir: Path, launcher_path: Path) -> str:
    return sha256_text(f"{_norm(skill_dir)}|{_norm(launcher_path)}")[:16]


def _manifest_paths(state_root: Path, target_id: str) -> tuple[Path, Path]:
    inst = state_root / "install"
    return inst / "manifests" / f"{target_id}.json", inst / "manifest.json"


def _load_manifest(
    skill_dir: Path,
    launcher_path: Path,
    state_root: Path,
    state_root_explicit: bool,
) -> tuple[dict | None, Path]:
    """Load existing ownership manifest; returns (manifest_or_None, resolved_state_root)."""
    tid = _target_id(skill_dir, launcher_path)
    target_manifest_path, latest_manifest_path = _manifest_paths(state_root, tid)

    local_manifest: dict | None = None
    local_path = skill_dir / LOCAL_MANIFEST_REL
    if skill_dir.is_dir() and not is_reparse_link(skill_dir) and local_path.is_file():
        if is_reparse_link(local_path) or not is_within(local_path, skill_dir):
            raise AutoDispatchError("UNSAFE_REPARSE_PATH", f"local manifest is a reparse link: {local_path}")
        try:
            cand = read_json(local_path)
        except ValueError as exc:
            raise AutoDispatchError("CORRUPT_MANIFEST", f"corrupt local manifest {local_path}: {exc}") from exc
        if isinstance(cand, dict) and cand.get("schema") == MANIFEST_SCHEMA:
            local_manifest = cand

    # If uninstall/update was called without explicit -StateRoot, follow local manifest's state_root.
    eff_state_root = state_root
    if not state_root_explicit and local_manifest and isinstance(local_manifest.get("state_root"), str):
        recorded = _resolve_safe_dir(local_manifest["state_root"], "manifest.state_root")
        if not (is_within(recorded, skill_dir) or is_within(skill_dir, recorded)):
            eff_state_root = recorded
            target_manifest_path, latest_manifest_path = _manifest_paths(eff_state_root, tid)

    ext_manifest: dict | None = None
    for cand_path in (target_manifest_path, latest_manifest_path):
        if cand_path.is_file():
            if is_reparse_link(cand_path) or not is_within(cand_path, eff_state_root):
                raise AutoDispatchError("UNSAFE_REPARSE_PATH", f"manifest path is a reparse link: {cand_path}")
            try:
                cand = read_json(cand_path)
            except ValueError as exc:
                raise AutoDispatchError("CORRUPT_MANIFEST", f"corrupt manifest {cand_path}: {exc}") from exc
            if (
                isinstance(cand, dict)
                and cand.get("schema") == MANIFEST_SCHEMA
                and isinstance(cand.get("skill_dir"), str)
                and isinstance(cand.get("launcher_path"), str)
                and _norm(Path(cand["skill_dir"])) == _norm(skill_dir)
                and _norm(Path(cand["launcher_path"])) == _norm(launcher_path)
            ):
                ext_manifest = cand
                break

    if ext_manifest is not None:
        return ext_manifest, eff_state_root
    if local_manifest is not None:
        if (
            isinstance(local_manifest.get("skill_dir"), str)
            and isinstance(local_manifest.get("launcher_path"), str)
            and _norm(Path(local_manifest["skill_dir"])) == _norm(skill_dir)
            and _norm(Path(local_manifest["launcher_path"])) == _norm(launcher_path)
        ):
            return local_manifest, eff_state_root
    return None, eff_state_root


def _cmd_escape(value: str) -> str:
    if any(ch in value for ch in ("\x00", "\r", "\n", '"')):
        raise AutoDispatchError("UNSAFE_PATH", f"path contains characters unsafe for cmd launcher: {value}")
    return value.replace("%", "%%")


def render_launcher(
    run_py: Path,
    python_exe: str | None = None,
    explicit_state_root: Path | None = None,
) -> bytes:
    """Render the installed nexus.cmd launcher with quoted paths and exact exit-code propagation."""
    # cmd may run with no console at all. Do not depend on chcp for embedded
    # runtime or state paths: pass UTF-8 bytes as ASCII to the same Python
    # process, keeping command arguments out of the bootstrap program.
    lines = ["@echo off", "setlocal DisableDelayedExpansion"]
    runtime = _cmd_escape(str(run_py))
    home = _cmd_escape(str(explicit_state_root)) if explicit_state_root is not None else ""
    if runtime.isascii() and home.isascii():
        lines.append(f'set "NEXUS_RUN={runtime}"')
        if home:
            lines.append(f'if not defined NEXUS_HOME set "NEXUS_HOME={home}"')
        lines.append('if not exist "%NEXUS_RUN%" goto :missing_run')
        target = '"%NEXUS_RUN%"'
    else:
        def encoded(path: Path) -> str:
            return str(path).encode("utf-8").hex()

        lines.append(f'set "_NEXUS_RUN_HEX={encoded(run_py)}"')
        program = (
            "import os,runpy,sys;"
            "path=lambda key:bytes.fromhex(os.environ.pop(key)).decode();"
            "p=path('_NEXUS_RUN_HEX');"
            "os.path.isfile(p) or sys.exit('[nexus] Runtime entrypoint not found: '+p);"
        )
        if explicit_state_root is not None:
            lines.append(f'set "_NEXUS_HOME_HEX={encoded(explicit_state_root)}"')
            program += "os.environ.setdefault('NEXUS_HOME',path('_NEXUS_HOME_HEX'));"
        program += "sys.path.insert(0,os.path.dirname(p));runpy.run_path(p,run_name='__main__')"
        target = f'-I -B -X utf8 -c "{program}"'

    lines.append("if defined NEXUS_PYTHON goto :use_env_python")
    if python_exe:
        python = _cmd_escape(str(python_exe))
        # A Unicode profile directory is already available natively in cmd.
        profile = os.environ.get("USERPROFILE", "")
        if not python.isascii() and profile and str(python_exe).startswith(profile + "\\"):
            python = "%USERPROFILE%" + _cmd_escape(str(python_exe)[len(profile):])
        assignment = f'set "NEXUS_DEFAULT_PYTHON={python}"'
        if python.isascii():
            lines.append(assignment)
        else:
            # A custom interpreter outside the profile may itself need UTF-8.
            # Without an attached console, use the normal PATH fallback.
            chcp = r'"%SystemRoot%\System32\chcp.com"'
            lines += [
                'set "_NEXUS_CP="',
                'set "NEXUS_DEFAULT_PYTHON="',
                f'''for /f "tokens=2 delims=:." %%C in ('{chcp}') do set "_NEXUS_CP=%%C"''',
                "if not defined _NEXUS_CP goto :find_python",
                f"{chcp} 65001 >nul || goto :find_python",
                assignment,
                f"{chcp} %_NEXUS_CP% >nul || exit /b 1",
            ]
        lines.append('if exist "%NEXUS_DEFAULT_PYTHON%" goto :use_default_python')
    lines += [
        ":find_python",
        "where python >nul 2>nul",
        "if %ERRORLEVEL% equ 0 goto :use_python",
        "where py >nul 2>nul",
        "if %ERRORLEVEL% equ 0 goto :use_py",
        "goto :missing_python",
        "",
    ]
    commands = [("env_python", '"%NEXUS_PYTHON%"')]
    if python_exe:
        commands.append(("default_python", '"%NEXUS_DEFAULT_PYTHON%"'))
    commands += [("python", "python"), ("py", "py -3")]
    for label, interpreter in commands:
        lines += [
            f":use_{label}",
            f"{interpreter} {target} %*",
            'set "NEXUS_EXIT=%ERRORLEVEL%"',
            "endlocal & exit /b %NEXUS_EXIT%",
            "",
        ]
    lines += [
        ":missing_run",
        '>&2 echo [nexus] Runtime entrypoint not found: "%NEXUS_RUN%"',
        "endlocal & exit /b 1",
        "",
        ":missing_python",
        ">&2 echo [nexus] Python 3 not found on PATH. Set NEXUS_PYTHON or install Python 3.",
        "endlocal & exit /b 1",
        "",
    ]
    return "\r\n".join(lines).encode("utf-8")


def _is_runtime_pycache_file(rel: str) -> bool:
    parts = Path(rel).parts
    if len(parts) < 4 or parts[:2] != ("scripts", "runtime"):
        return False
    if parts[-2] != "__pycache__":
        return False
    return parts[-1].lower().endswith((".pyc", ".pyo"))


def _safe_unlink(path: Path, allowed_root: Path) -> None:
    if is_reparse_link(path) or not is_within(path, allowed_root):
        raise AutoDispatchError("UNSAFE_DELETE", f"refusing to delete path outside allowed root: {path}",
                                path=str(path), root=str(allowed_root))
    if path.exists():
        path.unlink()


def _safe_rmdir_if_empty(path: Path, allowed_root: Path) -> bool:
    if is_reparse_link(path) or not is_within(path, allowed_root):
        raise AutoDispatchError("UNSAFE_DELETE", f"refusing to remove directory outside allowed root: {path}",
                                path=str(path), root=str(allowed_root))
    if not path.is_dir():
        return False
    try:
        next(path.iterdir())
        return False
    except StopIteration:
        try:
            path.rmdir()
            return True
        except OSError:
            return False


class _Transaction:
    """Records exact pre-write bytes and created dirs so any failure rolls back completely."""

    def __init__(self) -> None:
        self.snapshots: dict[str, tuple[Path, bytes | None]] = {}
        self.created_dirs: list[Path] = []

    def ensure_dir(self, directory: Path) -> None:
        missing: list[Path] = []
        cur = directory
        while not cur.exists():
            missing.append(cur)
            if cur.parent == cur:
                break
            cur = cur.parent
        for d in reversed(missing):
            d.mkdir(exist_ok=True)
            self.created_dirs.append(d)

    def snapshot_file(self, path: Path) -> None:
        key = os.path.normcase(str(path))
        if key in self.snapshots:
            return
        if path.exists():
            if is_reparse_link(path) or not path.is_file():
                raise AutoDispatchError("UNSAFE_PATH", f"cannot snapshot non-regular file: {path}")
            self.snapshots[key] = (path, path.read_bytes())
        else:
            self.snapshots[key] = (path, None)

    def write_bytes(self, path: Path, data: bytes) -> None:
        self.ensure_dir(path.parent)
        self.snapshot_file(path)
        atomic_write_bytes(path, data)

    def write_json(self, path: Path, obj: dict) -> None:
        self.ensure_dir(path.parent)
        self.snapshot_file(path)
        atomic_write_json(path, obj)

    def unlink_file(self, path: Path, allowed_root: Path) -> None:
        self.snapshot_file(path)
        _safe_unlink(path, allowed_root)

    def rollback(self) -> list[str]:
        errors: list[str] = []
        for path, old_bytes in reversed(list(self.snapshots.values())):
            try:
                if is_reparse_link(path):
                    errors.append(f"skipped reparse path during rollback: {path}")
                    continue
                if old_bytes is None:
                    if path.exists():
                        path.unlink()
                else:
                    if path.is_file() and path.read_bytes() == old_bytes:
                        continue
                    path.parent.mkdir(parents=True, exist_ok=True)
                    atomic_write_bytes(path, old_bytes)
            except OSError as exc:
                errors.append(f"restore failed for {path}: {exc}")
        for d in reversed(self.created_dirs):
            try:
                if d.is_dir() and not is_reparse_link(d):
                    d.rmdir()
            except OSError:
                pass
        return errors


def _build_baseline_backup(
    txn: _Transaction,
    backup_root: Path,
    skill_dir: Path,
    existing_skill_files: dict[str, Path],
    existing_skill_dirs: list[str],
    launcher_path: Path,
) -> dict:
    """Back up pre-existing skill and launcher outside overwritten trees before first install."""
    skill_existed = skill_dir.exists()
    launcher_existed = launcher_path.exists()
    baseline_id = new_id("baseline")
    baseline_dir = backup_root / baseline_id

    skill_meta: dict[str, dict] = {}
    if skill_existed and existing_skill_files:
        for rel, src_path in sorted(existing_skill_files.items()):
            raw = src_path.read_bytes()
            backup_rel = f"skill/{rel}"
            txn.write_bytes(baseline_dir / backup_rel, raw)
            skill_meta[rel] = {"sha256": sha256_bytes(raw), "size": len(raw), "backup_rel": backup_rel}

    launcher_sha: str | None = None
    launcher_backup_rel: str | None = None
    if launcher_existed:
        lraw = launcher_path.read_bytes()
        launcher_sha = sha256_bytes(lraw)
        launcher_backup_rel = f"launcher/{LAUNCHER_NAME}"
        txn.write_bytes(baseline_dir / launcher_backup_rel, lraw)

    record = {
        "baseline_id": baseline_id,
        "baseline_dir": str(baseline_dir),
        "created_at": iso(),
        "skill_existed": skill_existed,
        "skill_files": skill_meta,
        "skill_empty_dirs": sorted(existing_skill_dirs) if skill_existed else [],
        "launcher_existed": launcher_existed,
        "launcher_sha256": launcher_sha,
        "launcher_backup_rel": launcher_backup_rel,
    }
    if skill_existed or launcher_existed:
        txn.write_json(baseline_dir / "backup-metadata.json", record)
    return record


def install(
    *,
    skills_root: str | Path | None = None,
    launcher_dir: str | Path | None = None,
    state_root: str | Path | None = None,
    source_root: str | Path | None = None,
    python_exe: str | None = None,
    apply: bool = False,
    dry_run: bool = False,
) -> dict:
    """Plan or perform a safe allowlisted Nexus install/update."""
    do_apply = bool(apply) and not bool(dry_run)
    mode = "dry-run" if dry_run else ("apply" if do_apply else "plan")

    layout = detect_source_layout(Path(source_root) if source_root else None)
    dests = validate_destinations(skills_root, launcher_dir, state_root)
    skill_dir = dests["skill_dir"]
    launcher_path = dests["launcher_path"]
    state_root_path = dests["state_root"]
    state_root_explicit = state_root is not None and str(state_root).strip() != ""

    # Prevent overwriting source repo core directories.
    src_root_path = Path(layout["root"])
    if layout["kind"] == "source":
        if _norm(skill_dir) == _norm(src_root_path) or is_within(src_root_path, skill_dir):
            raise AutoDispatchError("UNSAFE_LAYOUT", "skill_dir cannot equal or contain the source repository",
                                    skill_dir=str(skill_dir), source_root=str(src_root_path))
        for protected_sub in ("autodispatch", "skill", ".git"):
            if is_within(skill_dir, src_root_path / protected_sub):
                raise AutoDispatchError("UNSAFE_LAYOUT", f"skill_dir cannot be inside source {protected_sub}/",
                                        skill_dir=str(skill_dir))

    # Validate source skill package before touching anything.
    src_skill_report = skillcheck.validate(Path(layout["skill_src"]))
    if not src_skill_report.get("ok"):
        return {
            "ok": False,
            "action": "install",
            "mode": mode,
            "applied": False,
            "error": "INVALID_SOURCE_SKILL",
            "message": "source skill failed validation; refusing install",
            "skillcheck": src_skill_report,
        }

    payload = collect_payload(layout)
    resolved_python = python_exe or sys.executable

    # Inspect target trees safely (rejects symlinks/junctions anywhere inside target).
    if skill_dir.exists() and not skill_dir.is_dir():
        raise AutoDispatchError("SKILL_PATH_CONFLICT", f"skill target exists and is not a directory: {skill_dir}")
    if launcher_path.exists() and launcher_path.is_dir():
        raise AutoDispatchError("LAUNCHER_IS_DIRECTORY", f"launcher path is a directory: {launcher_path}")

    existing_skill_files, existing_skill_dirs = _scan_safe_tree(skill_dir)
    existing_manifest, state_root_path = _load_manifest(skill_dir, launcher_path, state_root_path, state_root_explicit)
    is_update = existing_manifest is not None

    # Resolve effective launcher default state root AFTER loading any existing manifest:
    # explicit -StateRoot wins; omitting it on update preserves an existing custom state root.
    if state_root_explicit:
        effective_state_root_explicit = True
    elif is_update and (
        existing_manifest.get("state_root_explicit") is True
        or (
            "state_root_explicit" not in existing_manifest
            and _norm(state_root_path) != _norm(default_state_root())
        )
    ):
        effective_state_root_explicit = True
    else:
        effective_state_root_explicit = False

    launcher_bytes = render_launcher(
        skill_dir / "scripts" / "runtime" / "run.py",
        python_exe=resolved_python,
        explicit_state_root=state_root_path if effective_state_root_explicit else None,
    )

    # Conflict checks (never delete or overwrite user changes or arbitrary directories).
    if is_update:
        old_owned: dict = existing_manifest.get("owned_files") or {}
        modified_owned: list[str] = []
        unowned_conflicts: list[str] = []

        for rel, meta in sorted(old_owned.items()):
            norm_rel = normalize_rel(rel)
            if norm_rel is None:
                raise AutoDispatchError("CORRUPT_MANIFEST", f"invalid owned path in manifest: {rel}")
            target = skill_dir / norm_rel
            if target.exists():
                if is_reparse_link(target) or not is_within(target, skill_dir) or not target.is_file():
                    raise AutoDispatchError("UNSAFE_REPARSE_PATH", f"unsafe owned path: {target}")
                if sha256_file(target) != meta.get("sha256"):
                    modified_owned.append(norm_rel)

        old_launcher = existing_manifest.get("owned_launcher") or {}
        if launcher_path.exists():
            if is_reparse_link(launcher_path) or not launcher_path.is_file():
                raise AutoDispatchError("UNSAFE_REPARSE_PATH", f"unsafe launcher path: {launcher_path}")
            if sha256_file(launcher_path) != old_launcher.get("sha256"):
                modified_owned.append(str(launcher_path))

        for rel in sorted(payload):
            if rel not in old_owned and (skill_dir / rel).exists():
                unowned_conflicts.append(rel)

        if modified_owned or unowned_conflicts:
            return {
                "ok": False,
                "action": "install",
                "mode": mode,
                "applied": False,
                "is_update": True,
                "error": "CONFLICT_MODIFIED_FILES" if modified_owned else "CONFLICT_UNOWNED_TARGET",
                "message": "refusing update because user-modified or conflicting files exist",
                "modified_owned": modified_owned,
                "unowned_conflicts": unowned_conflicts,
            }
        obsolete_owned = sorted(rel for rel in old_owned if rel not in payload)
    else:
        if existing_skill_files and "SKILL.md" not in existing_skill_files:
            return {
                "ok": False,
                "action": "install",
                "mode": mode,
                "applied": False,
                "is_update": False,
                "error": "EXISTING_NON_SKILL_DIR",
                "message": "refusing to overwrite arbitrary existing directory without SKILL.md or Nexus manifest",
                "skill_dir": str(skill_dir),
                "existing_entries": sorted(existing_skill_files)[:20],
            }
        obsolete_owned = []

    tid = _target_id(skill_dir, launcher_path)
    target_manifest_path, latest_manifest_path = _manifest_paths(state_root_path, tid)
    backup_root = state_root_path / "install" / "backups"

    plan_summary = {
        "ok": True,
        "action": "install",
        "mode": mode,
        "applied": False,
        "is_update": is_update,
        "version": __version__,
        "source_kind": layout["kind"],
        "skills_root": str(dests["skills_root"]),
        "skill_dir": str(skill_dir),
        "launcher_path": str(launcher_path),
        "state_root": str(state_root_path),
        "manifest_path": str(target_manifest_path),
        "file_count": len(payload),
        "planned_files": sorted(payload),
        "obsolete_files_to_remove": obsolete_owned,
        "pre_existing_skill": skill_dir.exists(),
        "pre_existing_launcher": launcher_path.exists(),
        "preserves_baseline_backup": is_update,
    }
    if not do_apply:
        return plan_summary

    txn = _Transaction()
    try:
        # 1. Baseline backup (preserved verbatim across updates!)
        if is_update:
            backup_record = existing_manifest["backup"]
        else:
            backup_record = _build_baseline_backup(
                txn, backup_root, skill_dir, existing_skill_files, existing_skill_dirs, launcher_path
            )

        # 2. Write allowlisted files into skill_dir
        owned_files: dict[str, dict] = {}
        for rel, data in sorted(payload.items()):
            dest = skill_dir / rel
            if not is_within(dest, skill_dir) or is_reparse_link(dest):
                raise AutoDispatchError("UNSAFE_PATH", f"destination escaped skill_dir: {dest}")
            txn.write_bytes(dest, data)
            owned_files[rel] = {"sha256": sha256_bytes(data), "size": len(data)}

        # 3. Remove obsolete unchanged owned files from older installs
        baseline_files = (backup_record or {}).get("skill_files") or {}
        baseline_dir = Path((backup_record or {}).get("baseline_dir", "")) if backup_record else None
        for rel in obsolete_owned:
            old_path = skill_dir / rel
            if old_path.exists():
                txn.unlink_file(old_path, skill_dir)
                # If this obsolete path existed in the original baseline, restore it.
                if rel in baseline_files and baseline_dir:
                    bsrc = baseline_dir / baseline_files[rel]["backup_rel"]
                    if bsrc.is_file() and sha256_file(bsrc) == baseline_files[rel]["sha256"]:
                        txn.write_bytes(old_path, bsrc.read_bytes())

        # 4. Write launcher (quoted paths, %*, exact exit code)
        txn.write_bytes(launcher_path, launcher_bytes)

        # 5. Post-install validation of installed skill directory
        post_check = skillcheck.validate(skill_dir)
        if not post_check.get("ok"):
            raise AutoDispatchError("INSTALLED_SKILL_INVALID",
                                    "installed skill failed post-copy validation",
                                    errors=post_check.get("errors"))

        # 6. Write ownership manifests (UTF-8 without BOM)
        now_iso = iso()
        manifest = {
            "schema": MANIFEST_SCHEMA,
            "product": PRODUCT,
            "version": __version__,
            "installed_at": existing_manifest["installed_at"] if is_update else now_iso,
            "updated_at": now_iso,
            "install_count": int(existing_manifest.get("install_count", 1)) + 1 if is_update else 1,
            "skills_root": str(dests["skills_root"]),
            "skill_dir": str(skill_dir),
            "launcher_dir": str(dests["launcher_dir"]),
            "launcher_path": str(launcher_path),
            "state_root": str(state_root_path),
            "state_root_explicit": effective_state_root_explicit,
            "backup": backup_record,
            "owned_files": owned_files,
            "owned_launcher": {
                "path": str(launcher_path),
                "sha256": sha256_bytes(launcher_bytes),
                "size": len(launcher_bytes),
            },
            "local_manifest_rel": LOCAL_MANIFEST_REL,
        }
        local_manifest_path = skill_dir / LOCAL_MANIFEST_REL
        txn.write_json(local_manifest_path, manifest)
        manifest_ext = dict(manifest, local_manifest_sha256=sha256_file(local_manifest_path))
        txn.write_json(target_manifest_path, manifest_ext)
        txn.write_json(latest_manifest_path, manifest_ext)

    except Exception as exc:
        rb_errors = txn.rollback()
        return {
            "ok": False,
            "action": "install",
            "mode": mode,
            "applied": False,
            "rolled_back": True,
            "rollback_errors": rb_errors,
            "error": getattr(exc, "code", "INSTALL_FAILED_ROLLED_BACK"),
            "message": str(exc),
        }

    plan_summary.update({
        "applied": True,
        "install_count": manifest["install_count"],
        "baseline_backup_dir": backup_record.get("baseline_dir"),
        "skillcheck_ok": True,
    })
    return plan_summary


def uninstall(
    *,
    skills_root: str | Path | None = None,
    launcher_dir: str | Path | None = None,
    state_root: str | Path | None = None,
    apply: bool = False,
    dry_run: bool = False,
) -> dict:
    """Plan or perform a safe manifest-driven Nexus uninstall."""
    do_apply = bool(apply) and not bool(dry_run)
    mode = "dry-run" if dry_run else ("apply" if do_apply else "plan")

    dests = validate_destinations(skills_root, launcher_dir, state_root)
    skill_dir = dests["skill_dir"]
    launcher_path = dests["launcher_path"]
    state_root_path = dests["state_root"]
    state_root_explicit = state_root is not None and str(state_root).strip() != ""

    manifest, state_root_path = _load_manifest(skill_dir, launcher_path, state_root_path, state_root_explicit)
    if manifest is None:
        return {
            "ok": False,
            "action": "uninstall",
            "mode": mode,
            "applied": False,
            "error": "MANIFEST_NOT_FOUND",
            "message": "no Nexus installation manifest found for this target; refusing to delete unowned files",
            "skill_dir": str(skill_dir),
            "launcher_path": str(launcher_path),
            "state_root": str(state_root_path),
        }

    existing_skill_files, existing_skill_dirs = _scan_safe_tree(skill_dir)
    owned_files: dict = manifest.get("owned_files") or {}
    local_manifest_rel = normalize_rel(manifest.get("local_manifest_rel") or LOCAL_MANIFEST_REL) or LOCAL_MANIFEST_REL

    to_remove_skill: list[str] = []
    retained_modified: list[str] = []
    already_missing: list[str] = []
    to_remove_pycache: list[str] = []
    retained_untracked: list[str] = []

    for rel, meta in sorted(owned_files.items()):
        norm_rel = normalize_rel(rel)
        if norm_rel is None:
            raise AutoDispatchError("CORRUPT_MANIFEST", f"invalid owned file path in manifest: {rel}")
        target = skill_dir / norm_rel
        if not target.exists():
            already_missing.append(norm_rel)
            continue
        if is_reparse_link(target) or not is_within(target, skill_dir) or not target.is_file():
            raise AutoDispatchError("UNSAFE_REPARSE_PATH", f"unsafe file during uninstall: {target}")
        if sha256_file(target) == meta.get("sha256"):
            to_remove_skill.append(norm_rel)
        else:
            retained_modified.append(norm_rel)

    owned_set = {normalize_rel(k) for k in owned_files}
    owned_set.add(local_manifest_rel)
    for rel in sorted(existing_skill_files):
        if rel in owned_set:
            continue
        if _is_runtime_pycache_file(rel):
            to_remove_pycache.append(rel)
        else:
            retained_untracked.append(rel)

    # Check owned launcher
    owned_launcher = manifest.get("owned_launcher") or {}
    remove_launcher = False
    launcher_modified = False
    if launcher_path.exists():
        if is_reparse_link(launcher_path) or not launcher_path.is_file():
            raise AutoDispatchError("UNSAFE_REPARSE_PATH", f"unsafe launcher path during uninstall: {launcher_path}")
        if sha256_file(launcher_path) == owned_launcher.get("sha256"):
            remove_launcher = True
        else:
            launcher_modified = True
            retained_modified.append(str(launcher_path))
    else:
        already_missing.append(str(launcher_path))

    # Plan baseline restoration
    backup = manifest.get("backup") or {}
    baseline_dir = Path(backup["baseline_dir"]) if backup.get("baseline_dir") else None
    planned_restores: list[tuple[Path, Path, str, str]] = []  # (dest, src, expected_sha, label)
    restore_skipped: list[dict] = []
    backup_errors: list[dict] = []

    if backup.get("launcher_existed"):
        if launcher_modified:
            restore_skipped.append({"path": str(launcher_path), "reason": "USER_MODIFIED_PRESERVED"})
        else:
            b_rel = backup.get("launcher_backup_rel")
            b_sha = backup.get("launcher_sha256")
            b_src = (baseline_dir / b_rel) if (baseline_dir and b_rel) else None
            if (
                b_src
                and baseline_dir
                and is_within(b_src, baseline_dir)
                and not is_reparse_link(b_src)
                and b_src.is_file()
                and b_sha
                and sha256_file(b_src) == b_sha
            ):
                planned_restores.append((launcher_path, b_src, b_sha, str(launcher_path)))
            else:
                backup_errors.append({
                    "path": str(launcher_path),
                    "backup_path": str(b_src) if b_src else None,
                    "reason": "BACKUP_MISSING_OR_MISMATCH",
                })

    if backup.get("skill_existed"):
        for rel, bmeta in sorted((backup.get("skill_files") or {}).items()):
            norm_rel = normalize_rel(rel)
            if norm_rel is None:
                backup_errors.append({"path": str(rel), "backup_path": None, "reason": "INVALID_BACKUP_PATH"})
                continue
            dest = skill_dir / norm_rel
            if norm_rel in retained_modified:
                restore_skipped.append({"path": norm_rel, "reason": "USER_MODIFIED_PRESERVED"})
                continue
            if dest.exists() and norm_rel not in to_remove_skill:
                if dest.is_file() and sha256_file(dest) == bmeta.get("sha256"):
                    continue  # Already exact baseline content
                restore_skipped.append({"path": norm_rel, "reason": "EXISTING_FILE_PRESERVED"})
                continue
            b_rel = bmeta.get("backup_rel")
            b_sha = bmeta.get("sha256")
            b_src = (baseline_dir / b_rel) if (baseline_dir and b_rel) else None
            if (
                b_src
                and baseline_dir
                and is_within(b_src, baseline_dir)
                and not is_reparse_link(b_src)
                and b_src.is_file()
                and b_sha
                and sha256_file(b_src) == b_sha
            ):
                planned_restores.append((dest, b_src, b_sha, norm_rel))
            else:
                backup_errors.append({
                    "path": norm_rel,
                    "backup_path": str(b_src) if b_src else None,
                    "reason": "BACKUP_MISSING_OR_MISMATCH",
                })

    tid = _target_id(skill_dir, launcher_path)
    target_manifest_path, latest_manifest_path = _manifest_paths(state_root_path, tid)

    if backup_errors:
        return {
            "ok": False,
            "action": "uninstall",
            "mode": mode,
            "applied": False,
            "error": "BACKUP_RESTORE_UNAVAILABLE",
            "message": (
                "refusing uninstall because required baseline backup files are missing or corrupt; "
                "current installed files, launcher, and manifests were left untouched"
            ),
            "skill_dir": str(skill_dir),
            "launcher_path": str(launcher_path),
            "state_root": str(state_root_path),
            "state_preserved": True,
            "backup_errors": backup_errors,
            "restore_skipped": restore_skipped,
            "retained_modified": retained_modified,
            "retained_untracked": retained_untracked,
            "baseline_backup_dir": str(baseline_dir) if baseline_dir else None,
        }

    report = {
        "ok": True,
        "action": "uninstall",
        "mode": mode,
        "applied": False,
        "skill_dir": str(skill_dir),
        "launcher_path": str(launcher_path),
        "state_root": str(state_root_path),
        "state_preserved": True,
        "removed_files": list(to_remove_skill) + ([str(launcher_path)] if remove_launcher else []),
        "removed_pycache_count": len(to_remove_pycache),
        "retained_modified": retained_modified,
        "retained_untracked": retained_untracked,
        "already_missing": already_missing,
        "restored_files": [label for _, _, _, label in planned_restores],
        "restore_skipped": restore_skipped,
        "baseline_backup_dir": str(baseline_dir) if baseline_dir else None,
    }
    if not do_apply:
        return report

    # Read and verify all required baseline restores BEFORE deleting any installed files or manifests.
    verified_restores: list[tuple[Path, bytes]] = []
    for dest, b_src, expected_sha, _ in planned_restores:
        allowed = dests["launcher_dir"] if _norm(dest) == _norm(launcher_path) else skill_dir
        if not is_within(dest, allowed) or is_reparse_link(dest):
            raise AutoDispatchError("UNSAFE_RESTORE", f"refusing restore outside destination: {dest}")
        raw = b_src.read_bytes()
        if sha256_bytes(raw) != expected_sha:
            raise AutoDispatchError("BACKUP_CHECKSUM_MISMATCH", f"backup checksum changed before restore: {b_src}")
        verified_restores.append((dest, raw))

    # Execute uninstall safely
    for rel in to_remove_skill:
        _safe_unlink(skill_dir / rel, skill_dir)
    for rel in to_remove_pycache:
        _safe_unlink(skill_dir / rel, skill_dir)

    local_manifest_path = skill_dir / local_manifest_rel
    if local_manifest_path.exists():
        _safe_unlink(local_manifest_path, skill_dir)

    if remove_launcher:
        _safe_unlink(launcher_path, dests["launcher_dir"])

    # Restore verified baseline files where safe
    for dest, raw in verified_restores:
        atomic_write_bytes(dest, raw)

    # Prune empty subdirectories strictly inside skill_dir (bottom-up)
    if skill_dir.is_dir() and not is_reparse_link(skill_dir):
        all_dirs: list[Path] = []
        for dirpath, dirnames, _ in os.walk(skill_dir, followlinks=False):
            cur = Path(dirpath)
            for d in dirnames:
                dp = cur / d
                if not is_reparse_link(dp) and is_within(dp, skill_dir):
                    all_dirs.append(dp)
        for d in sorted(all_dirs, key=lambda p: len(p.parts), reverse=True):
            _safe_rmdir_if_empty(d, skill_dir)
        skill_dir_removed = False
        if not backup.get("skill_existed"):
            skill_dir_removed = _safe_rmdir_if_empty(skill_dir, dests["skills_root"])
    else:
        skill_dir_removed = not skill_dir.exists()

    # Remove active manifest entries for this target (state data & backups remain preserved!)
    if target_manifest_path.is_file() and is_within(target_manifest_path, state_root_path):
        _safe_unlink(target_manifest_path, state_root_path)
    if latest_manifest_path.is_file() and is_within(latest_manifest_path, state_root_path):
        latest = read_json(latest_manifest_path)
        if (
            isinstance(latest, dict)
            and isinstance(latest.get("skill_dir"), str)
            and isinstance(latest.get("launcher_path"), str)
            and _norm(Path(latest["skill_dir"])) == _norm(skill_dir)
            and _norm(Path(latest["launcher_path"])) == _norm(launcher_path)
        ):
            _safe_unlink(latest_manifest_path, state_root_path)

    report.update({
        "applied": True,
        "skill_dir_removed": skill_dir_removed,
    })
    return report


def _emit(obj: dict) -> None:
    # ASCII-safe JSON on stdout prevents Windows PowerShell 5.1 console codepage
    # transcoding issues (e.g. CP437/CP949) while remaining valid BOM-free UTF-8 JSON.
    sys.stdout.write(json.dumps(obj, ensure_ascii=True, indent=2, default=str) + "\n")
    sys.stdout.flush()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="nexus-installer", description="Safe Nexus skill and launcher installer")
    sub = p.add_subparsers(dest="action", required=True)
    for name in ("install", "uninstall"):
        sp = sub.add_parser(name)
        sp.add_argument("--skills-root", default=None)
        sp.add_argument("--launcher-dir", default=None)
        sp.add_argument("--state-root", default=None)
        sp.add_argument("--source-root", default=None)
        sp.add_argument("--python", default=None)
        sp.add_argument("--dry-run", action="store_true")
        sp.add_argument("--apply", action="store_true")
    args = p.parse_args(argv)
    try:
        if args.action == "install":
            out = install(
                skills_root=args.skills_root,
                launcher_dir=args.launcher_dir,
                state_root=args.state_root,
                source_root=args.source_root,
                python_exe=args.python,
                apply=args.apply,
                dry_run=args.dry_run,
            )
        else:
            out = uninstall(
                skills_root=args.skills_root,
                launcher_dir=args.launcher_dir,
                state_root=args.state_root,
                apply=args.apply,
                dry_run=args.dry_run,
            )
    except AutoDispatchError as exc:
        _emit(exc.to_dict())
        return 1
    _emit(out)
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
