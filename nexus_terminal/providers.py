"""Adapters for the three official CLIs.

Everything here uses the user's own installed, unmodified CLI and its saved
subscription login. Nothing reads or stores credentials. API keys, endpoint
overrides and cloud billing variables are removed from every child, and a
provider whose login is not clearly a subscription login is refused.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import sys
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath

from . import compatibility, process
from .compatibility import compatibility_error as compatibility_error, fingerprint as fingerprint
from .config import EFFORT_NAME, EFFORTS as RANK
from .steps import Steps
from .textutil import clean, one_line, public_text, redact, streaming, trim_message

LABELS = {"codex": "Codex", "claude": "Claude", "agy": "Antigravity"}
_AGY_LEVEL = re.compile(r"(.+)-(" + "|".join(RANK) + r")$")
CLAUDE_MODELS = ("opus", "sonnet", "haiku", "fable")
CLAUDE_EFFORTS = ("low", "medium", "high", "xhigh", "max")
_CLAUDE_ID = re.compile(r"(?:claude-)?[a-z][a-z0-9.-]*(?:\[1m\])?")
_CLAUDE_INIT = "nexus-model-list"
# What each maker documents for Windows, and the program it leaves behind. Its new PATH only reaches programs started later.
INSTALL = {
    "codex": ("irm https://chatgpt.com/codex/install.ps1 | iex", r"%LOCALAPPDATA%\Programs\OpenAI\Codex\bin\codex.exe"),
    "claude": ("irm https://claude.ai/install.ps1 | iex", r"%USERPROFILE%\.local\bin\claude.exe"),
    "agy": ("irm https://antigravity.google/cli/install.ps1 | iex", r"%LOCALAPPDATA%\agy\bin\agy.exe"),
}
_LOGIN = {"codex": ["login"], "claude": ["auth", "login", "--claudeai"], "agy": ["login"]}

_ENV_PREFIX = ("OPENAI_", "ANTHROPIC_", "GEMINI_", "GOOGLE_GENAI_", "GOOGLE_CLOUD_", "GOOGLE_VERTEX_",
               "VERTEX", "CLAUDE_CODE_", "AZURE_OPENAI_", "NEXUS_TERMINAL_")
_ENV_NAMES = {"CLAUDECODE", "CODEX_API_KEY", "CODEX_ACCESS_TOKEN", "GOOGLE_API_KEY",
              "GOOGLE_APPLICATION_CREDENTIALS", "GCLOUD_PROJECT", "AWS_BEARER_TOKEN_BEDROCK"}
_ENV_KEEP = {"CLAUDE_CODE_GIT_BASH_PATH"}


class CliMissing(Exception):
    pass


def child_env(environ=None) -> dict:
    """The user's environment without anything that changes who pays or who receives data."""
    out = {}
    for key, value in (os.environ if environ is None else environ).items():
        name = key.upper()
        if name not in _ENV_KEEP and (name in _ENV_NAMES or name.startswith(_ENV_PREFIX)
                                      or name.endswith(("_API_KEY", "_APIKEY"))):
            continue
        out[key] = value
    return out


def run_env(provider: str) -> dict:
    env = child_env()
    if os.name == "nt" and provider in LABELS and env.get("LOCALAPPDATA"):
        # Child build/test tools (not this process or the system) must not
        # inherit a public Documents folder as Python's preferred TMPDIR.
        try:
            local = Path(env["LOCALAPPDATA"])
            if local.is_absolute() and not str(local).startswith("\\\\"):
                scratch = local / "Temp" / "NexusWork" / provider
                scratch.mkdir(parents=True, exist_ok=True)
                if scratch.resolve(strict=True) == scratch:
                    env.update(dict.fromkeys(("TEMP", "TMP", "TMPDIR"), str(scratch)))
        except (OSError, RuntimeError, ValueError):
            # Continue using the existing CLI environment on managed profiles.
            pass
    if provider == "codex" and os.name == "nt":
        # Store pwsh execution aliases can fail to start inside the Windows
        # sandbox. Only change this child's lookup path, never its permissions.
        parts = env.get("PATH", "").split(os.pathsep)
        def store_shell(part):
            path = Path(part.strip('"'))
            return "windowsapps" in {p.casefold() for p in path.parts} and (path / "pwsh.exe").is_file()
        usable = [p for p in parts if not store_shell(p)]
        if len(parts) != len(usable) and any(
                os.path.isabs(p) and (Path(p) / "powershell.exe").is_file() for p in usable):
            env["PATH"] = os.pathsep.join(usable)
    return env


# --- locating the CLI -------------------------------------------------------

def _which(name: str) -> str | None:
    """PATH lookup that never considers the current (project) folder implicitly."""
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        folder = folder.strip('"')
        if not os.path.isabs(folder):
            continue
        path = os.path.join(folder, name)
        if os.path.isfile(path) and (os.name == "nt" or os.access(path, os.X_OK)):
            return path
    return None


def _by_suffix(path: str) -> list[str]:
    suffix = os.path.splitext(path)[1].lower()
    if suffix == ".py":
        return [sys.executable, path]
    if suffix in (".js", ".mjs", ".cjs"):
        node = _which("node.exe" if os.name == "nt" else "node")
        if not node:
            raise CliMissing("Node.js를 찾을 수 없습니다")
        return [node, path]
    if suffix in (".cmd", ".bat", ".ps1"):
        raise CliMissing("셸 스크립트는 안전하게 실행할 수 없습니다. 실행 파일(.exe/.js) 경로가 필요합니다")
    return [path]


def _npm_target(provider: str, shim: str) -> list[str] | None:
    """Resolve an npm .cmd shim to the program behind it, so cmd.exe is never involved."""
    modules = Path(shim).parent / "node_modules"
    if provider == "codex":
        pkg = modules / "@openai" / "codex"
        arch = "arm64" if platform.machine().lower() in ("arm64", "aarch64") else "x64"
        triple = ("aarch64" if arch == "arm64" else "x86_64") + "-pc-windows-msvc"
        native = Path("@openai") / f"codex-win32-{arch}" / "vendor" / triple / "bin" / "codex.exe"
        candidates = [pkg / "node_modules" / native, modules / native, pkg / "bin" / "codex.js"]
    elif provider == "claude":
        pkg = modules / "@anthropic-ai" / "claude-code"
        candidates = [pkg / "bin" / "claude.exe", pkg / "cli.js"]
    else:
        candidates = []
    return next((_by_suffix(str(c)) for c in candidates if c.is_file()), None)


def command(provider: str) -> list[str]:
    """argv prefix for the installed CLI. NEXUS_TERMINAL_<NAME>_EXE overrides the lookup."""
    override = os.environ.get(f"NEXUS_TERMINAL_{provider.upper()}_EXE")
    if override:
        if not (os.path.isabs(override) and os.path.isfile(override)):
            raise CliMissing(f"지정한 {LABELS[provider]} 실행 파일이 없습니다")
        return _by_suffix(override)
    if os.name != "nt":
        found = _which(provider)
        if found:
            return [found]
    else:
        found = _which(provider + ".exe")
        if found:
            return [found]
        shim = _which(provider + ".cmd")
        if shim and (target := _npm_target(provider, shim)):
            return target
        own = os.path.expandvars(INSTALL[provider][1])
        if os.path.isabs(own) and os.path.isfile(own):
            return [own]
        if shim:
            raise CliMissing(f"{LABELS[provider]} 실행 파일을 찾을 수 없습니다 (.cmd만 있음)")
    raise CliMissing(f"{LABELS[provider]} CLI가 설치되어 있지 않습니다")


def installed(provider: str) -> bool:
    try:
        return bool(command(provider))
    except CliMissing:
        return False


# --- login and catalog ------------------------------------------------------

@dataclass
class Status:
    provider: str
    state: str  # off | ready | missing | login | paid | unknown
    detail: str
    identity: str | None = field(default=None, repr=False, compare=False)

    version: str = ""
    compatibility: str = ""
    missing: tuple[str, ...] = ()
    unverified: tuple[str, ...] = ()
    fingerprint: tuple = field(default=(), repr=False, compare=False)

    @property
    def ready(self) -> bool:
        return self.state == "ready"

    @property
    def unanswered(self) -> bool:
        """The check itself failed. That says nothing about the account, the client's version or its models."""
        return self.state == "unknown" and not self.compatibility and self.detail != compatibility.CHANGED


def probe(provider: str, cwd: str, *, refresh=False) -> Status:
    """Ask the CLI itself whether a subscription login is active. Never returns account details."""
    name = LABELS[provider]
    try:
        exe = command(provider)
        stamp = fingerprint(exe)
        args = {"codex": ["login", "status"], "claude": ["auth", "status", "--json"],
                "agy": ["login", "--status"]}[provider]
        code, text = process.capture(exe + args, cwd, child_env())
    except CliMissing as exc:
        return Status(provider, "missing", str(exc))
    except OSError as exc:
        return Status(provider, "missing", f"{name} CLI를 실행할 수 없습니다: {redact(str(exc))}")
    if code is None:
        return Status(provider, "unknown", "연결 상태 확인 시간이 초과되었습니다")
    status = _login_status(provider, code, text)
    if not status.ready:
        return status
    if not stamp or stamp != fingerprint(exe):
        return Status(provider, "unknown", compatibility.CHANGED)
    checked = compatibility.inspect(provider, exe, stamp, cwd, child_env(), refresh=refresh)
    if stamp != fingerprint(exe):
        compatibility.forget(provider)
        return Status(provider, "unknown", compatibility.CHANGED)
    status.fingerprint = stamp
    status.version, status.missing, status.unverified = checked.version, checked.missing, checked.unknown
    status.compatibility = checked.state(provider)
    if status.compatibility == "incompatible":
        status.state, status.detail = "unknown", compatibility.MISSING
    return status


def _login_status(provider, code, text):
    low = text.lower()
    need = Status(provider, "login", "로그인이 필요합니다")
    paid = Status(provider, "paid", "구독이 아닌 API 키/종량제 인증이라 사용하지 않습니다")
    ready = Status(provider, "ready", "구독 계정 연결됨")
    if provider == "claude":
        try:
            info = json.loads(text[text.index("{"): text.rindex("}") + 1])
        except ValueError:
            info = {}
        if info.get("loggedIn") is False:
            return need
        if info.get("loggedIn") is True and code == 0:
            if (info.get("authMethod") == "claude.ai" and not info.get("apiKeySource")
                    and info.get("apiProvider", "firstParty") == "firstParty"):
                if info.get("email"):
                    key = str(info["email"]).casefold() + "\0" + str(info.get("orgId") or "")
                    ready.identity = hashlib.sha256(key.encode()).hexdigest()
                return ready
            return paid
    elif re.search(r"api[ _-]?key|vertex|service account|application default", low):
        return paid
    elif provider == "codex":
        if code == 0 and "logged in using chatgpt" in low:
            return ready
        if "not logged in" in low:
            return need
    else:
        if code == 0 and "google oauth" in low:
            match = re.search(r"[\w.%+-]+@[\w.-]+\.[a-z]{2,}", low)
            if match:
                ready.identity = hashlib.sha256(match[0].encode()).hexdigest()
            return ready
        if code == 1:
            return need
    return Status(provider, "unknown", "구독 로그인 여부를 확인하지 못해 사용하지 않습니다")


def login(provider: str, cwd: str) -> int:
    return process.foreground(command(provider) + _LOGIN[provider], cwd, child_env())


# --- installing and updating ------------------------------------------------

def install(provider: str) -> tuple[str, str]:
    """Run the maker's own installer in a console window. Returns (installed|failed, message)."""
    shell = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
    home = os.path.expanduser("~")
    try:
        code = process.foreground(
            [shell, "-NoLogo", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", INSTALL[provider][0]], home,
            {**child_env(), "CODEX_NON_INTERACTIVE": "1"})  # otherwise it asks whether to open Codex in that window
        compatibility.forget(provider)
        # Only a client that answers is installed. An installer can also end with an error over a detail such as PATH.
        version = _version(command(provider), home) if installed(provider) else None
    except OSError as exc:
        return "failed", redact(str(exc))
    return ("installed", f"설치했습니다 ({version})") if version else ("failed", f"설치가 끝나지 않았습니다 (종료 코드 {code})")


def _version(exe: list[str], cwd: str) -> str | None:
    hit = re.search(r"\d+(?:\.\d+)+", process.capture(exe + ["--version"], cwd, child_env())[1])
    return hit[0] if hit else None


def _number(version: str) -> tuple[int, ...]:
    return tuple(int(n) for n in version.split("."))


def _busy(path: str) -> bool:
    """Windows refuses to open a running program for writing. Nothing is written here."""
    if os.name != "nt":
        return False
    try:
        with open(path, "r+b"):
            return False
    except OSError:
        return True


def update(provider: str, cwd: str) -> tuple[str, str]:
    """Run the CLI's own official updater when needed. Returns (updated|current|busy|failed, message)."""
    try:
        exe = command(provider)
        before = _version(exe, cwd)
        if provider == "codex":  # its updater reinstalls every time, so ask first
            text = process.capture(exe + ["doctor", "--json"], cwd, child_env(), merge=False)[1]
            try:
                latest = json.loads(text)["checks"]["updates.status"]["details"]["latest version"]
                if before and _number(before) >= _number(latest):
                    return "current", f"최신 버전입니다 ({before})"
            except (ValueError, KeyError, TypeError, AttributeError):
                return "failed", "최신 버전을 확인하지 못해 업데이트하지 않았습니다"
        if _busy(exe[-1]):
            return "busy", "다른 곳에서 실행 중이거나 수정 권한이 없어 건너뜁니다"
        # Real console, not an owned tree: an updater may restart its own background service.
        try:
            code = process.foreground(exe + ["update"], cwd, child_env())
        finally:
            compatibility.forget(provider)
        after = _version(command(provider), cwd)
    except (CliMissing, OSError) as exc:
        return "failed", redact(str(exc))
    if code != 0 or not after:
        return "failed", f"공식 업데이트가 끝나지 않았습니다 (종료 코드 {code}, 현재 {after or '확인 불가'})"
    return ("updated", f"{before} → {after}") if after != before else ("current", f"최신 버전입니다 ({after})")


@dataclass
class Model:
    name: str
    efforts: tuple[str, ...] = ()
    note: str = ""
    hidden: bool = False
    family: str = ""
    display: str = ""
    provisional: bool = False
    opens_tools: bool = False  # it can load tools that its conversation only names, see ``open_tools``


def reported(models) -> bool:
    """Whether the client listed its models. Names that Nexus only assumes do not count."""
    return any(not model.provisional for model in models)


def open_tools(models, selected=None) -> bool:
    """Whether every model the user can choose is able to load its tools later. A conversation keeps its tools when the model changes."""
    shown = [model for model in models if not model.hidden or model.name == selected]
    return bool(shown) and all(model.opens_tools for model in shown) and (
        not selected or any(model.name == selected for model in shown))


def ordered_efforts(values) -> tuple[str, ...]:
    """Preserve new CLI levels for explicit choices without guessing their automatic rank."""
    unique = dict.fromkeys(v for v in values if isinstance(v, str) and EFFORT_NAME.fullmatch(v))
    return tuple(sorted(unique, key=lambda v: RANK.index(v) if v in RANK else len(RANK)))


def parse_codex_catalog(text: str) -> list[Model]:
    data = json.loads(text)
    rows = data.get("models") if isinstance(data, dict) else data
    if not isinstance(rows, list):
        raise ValueError("no models")
    out = []
    for row in rows:
        if not (isinstance(row, dict) and isinstance(row.get("slug"), str)):
            continue
        levels = row.get("supported_reasoning_levels")
        efforts = ordered_efforts(e.get("effort") for e in levels if isinstance(e, dict)) \
            if isinstance(levels, list) else ()
        priority = row.get("priority")
        out.append((priority if isinstance(priority, (int, float)) else 9999,
                    Model(clean(row["slug"]), efforts, one_line(str(row.get("description") or "")),
                          row.get("visibility", "list") != "list",
                          display=one_line(str(row.get("display_name") or row["slug"])),
                          opens_tools=row.get("supports_search_tool") is True
                          or str(row.get("tool_mode")).startswith("code_mode"))))
    return [m for _, m in sorted(out, key=lambda item: item[0])]


def parse_agy_catalog(text: str) -> list[Model]:
    out = []
    for line in clean(text).splitlines():
        parts = line.strip().split(None, 1)
        if not parts or not re.fullmatch(r"[a-z0-9][a-z0-9._-]*-[a-z0-9._-]+", parts[0]):
            continue
        hit = _AGY_LEVEL.fullmatch(parts[0])
        note = one_line(parts[1]) if len(parts) > 1 else ""
        display = re.sub(rf"\s*\({hit[2]}\)$", "", note, flags=re.I) if hit else note
        out.append(Model(parts[0], (hit[2],) if hit else (), note,
                         family=hit[1] if hit else parts[0], display=display))
    return out


def claude_aliases() -> list[Model]:
    return [Model(m, CLAUDE_EFFORTS, "공식 별칭 · 버전 미확인", family=m,
                  display=f"{m.title()} (버전 미확인)", provisional=True) for m in CLAUDE_MODELS]


def parse_claude_catalog(text: str) -> list[Model]:
    """Read only model metadata from the response to our initialization request."""
    for line in text.splitlines():
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(event, dict) or event.get("type") != "control_response":
            continue
        reply = event.get("response")
        if not isinstance(reply, dict) or reply.get("request_id") != _CLAUDE_INIT or reply.get("subtype") != "success":
            continue
        data = reply.get("response")
        if not isinstance(data, dict) or not isinstance(data.get("models"), list):
            return []
        models = {}
        for row in data["models"]:
            if not isinstance(row, dict):
                continue
            alias = row.get("value")
            if not isinstance(alias, str) or alias == "default" or not _CLAUDE_ID.fullmatch(alias):
                continue
            key = row.get("resolvedModel") or alias
            if not isinstance(key, str) or not _CLAUDE_ID.fullmatch(key) or len(key) > 100:
                continue
            levels = row.get("supportedEffortLevels")
            efforts = ordered_efforts(levels) if isinstance(levels, list) else ()
            if row.get("supportsEffort") is False:
                efforts = ()
            display = one_line(str(row.get("displayName") or key), 80)
            if key not in models or alias in CLAUDE_MODELS:
                models[key] = Model(key, efforts, display, family=alias, display=display)
        return list(models.values())
    return []


def catalog(provider: str, cwd: str) -> list[Model]:
    """Models the installed CLI reports. Empty means: let the CLI use its own default."""
    try:
        if provider == "claude":
            # A single control frame, no user message, tools, project hooks or saved conversation.
            args = ["--print", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
                    "--safe-mode", "--setting-sources", "", "--no-session-persistence", "--strict-mcp-config",
                    "--no-chrome", "--tools", "", "--permission-prompts", "none", "--disable-slash-commands"]
            frame = {"type": "control_request", "request_id": _CLAUDE_INIT,
                     "request": {"subtype": "initialize", "hooks": {}}}
            code, text = process.capture(command(provider) + args, cwd, child_env(), timeout=10, merge=False,
                                         payload=(json.dumps(frame) + "\n").encode())
            if code == 0:
                return parse_claude_catalog(text) or claude_aliases()
            return claude_aliases()
        args = ["debug", "models"] if provider == "codex" else ["models"]
        code, text = process.capture(command(provider) + args, cwd, child_env(), merge=False)
        if code == 0:
            return parse_codex_catalog(text) if provider == "codex" else parse_agy_catalog(text)
    except (CliMissing, OSError, ValueError):
        pass
    return claude_aliases() if provider == "claude" else []


def nearest(effort: str, supported) -> str | None:
    """Supported level closest to the wish, preferring the lower one."""
    if effort in supported:
        return effort
    if effort not in RANK:
        return None
    want = RANK.index(effort)
    return min((e for e in supported if e in RANK and e not in ("ultra", "persistent")),
               key=lambda e: (abs(RANK.index(e) - want), RANK.index(e)), default=None)


_OLD = re.compile(r"previous generation|legacy|deprecated", re.I)
_SMALL = re.compile(r"affordable|easier|simpler|lightweight|cost|\bmini\b|flash|lite", re.I)
_EVERYDAY = re.compile(r"everyday|balanced|go-to|efficient", re.I)


TIERS = ("economy", "balanced", "quality")


def grade(provider: str, models: list[Model], name: str) -> str:
    """Which tier a hand-picked model belongs to. Unknown models are not called weak."""
    if provider == "claude":
        return "economy" if "haiku" in name else "balanced" if "sonnet" in name else "quality"
    if provider == "agy":
        return "economy" if re.search(r"flash|lite|\bmini\b", name) else "quality"
    info = next((m for m in models if m.name == name), None)
    if not info or name == pick_model(provider, models, "quality", "high")[0]:
        return "quality"
    return "economy" if _SMALL.search(info.note + " " + name) else "balanced"


def _generation(family: str) -> tuple[int, ...]:
    hit = re.match(r"gemini-(\d+(?:\.\d+)?)(?=-|$)", family)
    return _number(hit[1]) if hit else ()


def model_key(provider: str, model: Model) -> str:
    """Selection key shared by the planner and UI. Only agy encodes effort in the ID."""
    return (model.family or model.name) if provider == "agy" else model.name


def can_pin(provider: str, name: str | None) -> bool:
    return bool(name and (provider != "claude" or name.startswith("claude-")))


def reported_as(chosen: str, seen: str) -> bool:
    """A client can omit the context suffix or append its dated revision."""
    base = chosen.removesuffix("[1m]")
    return seen.removesuffix("[1m]") == base or bool(re.fullmatch(re.escape(base) + r"-\d{8}", seen))


def model_allowed(provider: str, name: str | None, allowed: list[str] | None) -> bool:
    """Check a concrete dispatch ID, including a previously approved or resumed stage."""
    if allowed is None:
        return True
    if not name or not can_pin(provider, name):
        return False
    match = _AGY_LEVEL.fullmatch(name) if provider == "agy" else None
    key = match[1] if match else name
    return key in allowed


def permitted_models(provider: str, models: list[Model], allowed: list[str] | None) -> list[Model]:
    if allowed is None:
        return models
    return [m for m in models if not m.hidden and model_allowed(provider, m.name, allowed)]


def pick_model(provider: str, models: list[Model], tier: str, effort: str,
               want_model: str | None = None, want_effort: str | None = None,
               *, allowed: list[str] | None = None) -> tuple[str | None, str | None]:
    if want_effort and not want_model:
        models = [m for m in models if not m.hidden and want_effort in m.efforts]
        if not models:
            raise ValueError(f"{LABELS[provider]}에서 지정한 강도 {want_effort} 지원을 확인할 수 없습니다.")
    if allowed is not None:
        models = permitted_models(provider, models, allowed)
        if not models:
            raise ValueError(f"{LABELS[provider]}에서 사용을 허용한 모델을 찾지 못했습니다. 모델 목록과 허용 설정을 확인하세요.")
        if provider == "claude" and want_model:
            want_model = next((m.name for m in models if m.family == want_model), want_model)
        if want_model and not any(want_model in (m.name, model_key(provider, m)) for m in models):
            raise ValueError(f"{LABELS[provider]}에서 허용하지 않았거나 사용할 수 없는 모델입니다: {want_model}")
        if not want_model and provider == "agy" and not any(_agy_auto(m) for m in models):
            # Explicitly allowing only third-party or orchestrator models must still work.
            want_model = model_key(provider, next((m for m in models if m.efforts), models[0]))
    if provider == "claude" and not want_model and models and (allowed is not None or want_effort):
        # Choose only from the checked versions, even if the CLI's latest alias has changed.
        def distance(m):
            rank = TIERS.index(grade(provider, models, m.name))
            return abs(rank - TIERS.index(tier)), -rank
        want_model = min(models, key=distance).name
    name, resolved = _resolve_model(provider, models, tier, effort, want_model, want_effort)
    if not model_allowed(provider, name, allowed):
        raise ValueError(f"{LABELS[provider]}의 허용 목록에서 모델을 선택할 수 없습니다.")
    if want_effort and resolved != want_effort:
        raise ValueError(f"{LABELS[provider]} {name or '기본 모델'}에서 지정한 강도 {want_effort} 지원을 "
                         "확인할 수 없습니다. 모델 목록에서 지원 강도를 확인하세요.")
    return name, resolved


def _agy_auto(model: Model) -> bool:
    return bool(model.efforts and model.name.startswith("gemini") and "orchestrator" not in model.name)


def _resolve_model(provider: str, models: list[Model], tier: str, effort: str,
               want_model: str | None = None, want_effort: str | None = None) -> tuple[str | None, str | None]:
    """Resolve (model, effort). ``tier`` is economy/balanced/quality. Raises ValueError on a bad manual choice."""
    effort = want_effort or effort
    if provider == "claude":
        model = want_model or {"economy": "haiku", "balanced": "sonnet", "quality": "opus"}[tier]
        if not _CLAUDE_ID.fullmatch(model):
            raise ValueError(f"Claude 모델 이름이 올바르지 않습니다: {model}")
        selected = next((m for m in models if model in (m.name, m.family)), None)
        if models and not selected and not want_model:
            return None, None  # its list has none of the usual families any more. Its own default always works
        if model == "haiku" and selected:
            model = selected.name  # in plan mode the client replaces the alias with Sonnet, but not the full name
        levels = selected.efforts if selected else CLAUDE_EFFORTS
        return model, nearest(effort, levels) if levels else None
    if not models:
        if want_model:
            raise ValueError(f"{LABELS[provider]} 모델 목록을 확인하지 못해 '{want_model}'을(를) 검증할 수 없습니다")
        return None, None
    if provider == "codex":
        shown = [m for m in models if not m.hidden] or models
        current = [m for m in shown if not _OLD.search(m.note)] or shown
        if want_model:
            chosen = next((m for m in models if m.name == want_model), None)
            if not chosen:
                raise ValueError(f"Codex 모델 목록에 없습니다: {want_model}")
        elif tier == "economy":
            chosen = next((m for m in current if _SMALL.search(m.note + " " + m.name)), current[-1])
        elif tier == "balanced":
            chosen = next((m for m in current[1:] if _EVERYDAY.search(m.note) and not _SMALL.search(m.note)),
                          current[0])
        else:
            chosen = current[0]
        return chosen.name, nearest(effort, chosen.efforts) if chosen.efforts else None
    # agy: the effort is part of the model name, so choose a family and then its level.
    if want_model:
        exact = next((m for m in models if m.name == want_model), None)
        if exact:
            if want_effort and exact.efforts and want_effort not in exact.efforts:
                raise ValueError(f"'{want_model}'은(는) 강도 {want_effort}와 맞지 않습니다")
            return exact.name, exact.efforts[0] if exact.efforts else None
        family = [m for m in models if m.family == want_model]
        if not family:
            raise ValueError(f"Antigravity 모델 목록에 없습니다: {want_model}")
    else:
        own = [m for m in models if _agy_auto(m)]
        if not own:
            return None, None
        small = [m for m in own if re.search(r"flash|lite|\bmini\b", m.family)]
        large = [m for m in own if m not in small]
        pool = (small or large) if tier == "economy" else (large or small)
        # Follow the CLI's own order, but move up when it also lists a newer generation.
        best = pool[0].family
        if _generation(best):
            best = max(pool, key=lambda m: _generation(m.family)).family
        family = [m for m in pool if m.family == best]
    levels = {m.efforts[0]: m.name for m in family if m.efforts}
    level = nearest(effort, tuple(levels))
    if not level:
        raise ValueError("해당 Antigravity 모델의 추론 강도를 직접 선택하세요.")
    return levels[level], level


# --- running one stage ------------------------------------------------------

_OTHER_CLIS = ("codex", "claude", "agy", "nexus", "nexus-terminal")


def in_git(cwd: str) -> bool:
    return any((p / ".git").exists() for p in (Path(cwd), *Path(cwd).parents))


def claude_settings() -> dict:
    """Keep the subscription login and the chosen model. Everything else stays with the user's settings."""
    return {
        "fallbackModel": [], "switchModelsOnFlag": False, "apiKeyHelper": "",
        "env": {"ANTHROPIC_API_KEY": "", "ANTHROPIC_AUTH_TOKEN": "",
                "ANTHROPIC_BASE_URL": "https://api.anthropic.com", "CLAUDE_CODE_USE_BEDROCK": "0",
                "CLAUDE_CODE_USE_VERTEX": "0", "CLAUDE_CODE_USE_FOUNDRY": "0"},
    }


_SECRET = re.compile(r"\.env(\..+)?|.+\.(pem|key)", re.I)
_SAMPLE = re.compile(r"\.env\.(example|sample|template|dist)", re.I)
_BULKY = {"node_modules", ".venv", "venv", "__pycache__", ".tox", ".cache"}


def secret(path) -> bool:
    """Repository data and secret files, wherever they are."""
    # Windows ignores dots and spaces at the end of a name: ".env." opens .env.
    parts = [part.rstrip(". ") for part in re.split(r"[\\/:]+", str(path).strip().casefold())]
    return ".git" in parts or any(_SECRET.fullmatch(part) and not _SAMPLE.fullmatch(part) for part in parts)


def secret_paths(cwd, seconds=2.0, room=14_000) -> list[str]:
    """Repository data and secret files, nearest first.

    Antigravity matches exact paths only. A pattern such as **/.env is accepted and never applies.
    """
    root = Path(os.path.abspath(cwd)).as_posix().rstrip("/")
    found = [f"{root}/.git", f"{root}/.env"]
    room -= sum(map(len, found))
    folders, limit = deque([root]), time.monotonic() + seconds
    while folders and time.monotonic() < limit:
        folder = folders.popleft()
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    if time.monotonic() >= limit:
                        return found
                    path = f"{folder}/{entry.name}"
                    folded = entry.name.casefold()
                    inside = entry.is_dir(follow_symlinks=False) and not entry.is_junction()
                    if folded == ".git" or not inside and _SECRET.fullmatch(folded) and not _SAMPLE.fullmatch(folded):
                        if path not in found:
                            room -= len(path)
                            if room < 0:
                                return found
                            found.append(path)
                    elif inside and folded not in _BULKY:
                        folders.append(path)
        except OSError:
            continue
    return found


def project_files(cwd, count=400, room=12_000, seconds=1.0) -> tuple[list[str], bool]:
    """Relative paths, nearest first, and whether some are missing. Secrets and bulky folders are left out."""
    root, found = Path(os.path.abspath(cwd)), []
    folders, limit = deque([""]), time.monotonic() + seconds
    while folders:
        folder = folders.popleft()
        try:
            with os.scandir(root / folder) as entries:
                for entry in sorted(entries, key=lambda e: e.name.casefold()):
                    path, folded = f"{folder}{entry.name}", entry.name.casefold()
                    if entry.is_symlink() or entry.is_junction() or folded == ".git":
                        continue
                    if entry.is_dir():
                        if folded not in _BULKY:
                            folders.append(path + "/")
                    elif _SAMPLE.fullmatch(folded) or not _SECRET.fullmatch(folded):
                        room -= len(path) + 1
                        if room < 0 or len(found) >= count or time.monotonic() > limit:
                            return found, True
                        found.append(path)
        except OSError:
            continue
    return found, False


def agy_settings(cwd, *, write, web, serve=()) -> dict:
    root = Path(os.path.abspath(cwd)).as_posix().rstrip("/")
    allow = [f"read_file({root})"] + ([f"write_file({root})"] if write else []) + (["read_url(*)"] if web else [])
    # A denied "mcp(*)" would win over the tools allowed here. Without it the client asks about any other
    # tool, and Nexus declines that request.
    allow += [f"mcp({tool})" for tool in serve]
    # Denying a read also denies the write.
    deny = ["command(*)", "execute_url(*)"] + ([] if serve else ["mcp(*)"]) + ([] if write else ["write_file(*)"]) \
        + ([] if web else ["read_url(*)"]) + [f"read_file({path})" for path in secret_paths(cwd)]
    return {"useG1Credits": False, "modelProvider": "", "toolPermission": "request-review",
            "allowNonWorkspaceAccess": False, "permissions": {"allow": allow, "deny": deny}}


def build(provider: str, exe: list[str], *, model: str | None, effort: str | None, write: bool, web: bool,
          cwd: str, prompt: str, reads: bool = False) -> tuple[list[str], bytes, bool]:
    """Return (argv, stdin payload, keep stdin open). The prompt never appears in argv."""
    if provider == "codex":
        # User config is skipped so that custom endpoints and extra servers cannot
        # receive data; the saved login still applies.
        argv = exe + ["exec", "--json", "--color", "never", "--ephemeral", "--ignore-user-config",
                      "-C", cwd, "-s", "workspace-write" if write else "read-only",
                      "--web-search", "live" if web else "disabled", "-c", 'model_provider="openai"']
        if os.name == "nt":  # without this Codex downgrades every run to read-only
            argv += ["-c", 'windows.sandbox="unelevated"']
        if not in_git(cwd):
            argv.append("--skip-git-repo-check")
        if model:
            argv += ["-m", model]
        if effort:
            argv += ["--effort", effort]
        return argv + ["-"], prompt.encode("utf-8"), False
    if provider == "claude":
        # Its subagents are held to the same list.
        tools = ["Read", "Glob", "Grep", "Agent"] + (["Edit", "Write", "Bash", "PowerShell"] if write else []) \
            + (["WebSearch", "WebFetch"] if web else [])
        blocked = [f"{shell}({name} *)" for shell in ("Bash", "PowerShell") for name in _OTHER_CLIS]
        argv = exe + ["-p", "--output-format", "stream-json", "--verbose", "--no-session-persistence",
                      "--permission-mode", "acceptEdits" if write else "manual",
                      "--permission-prompts", "none", "--disable-slash-commands", "--strict-mcp-config",
                      "--tools", ",".join(tools), "--disallowedTools", ",".join(blocked)]
        allowed = (["Read", "Glob", "Grep"] if reads else []) + (["WebSearch", "WebFetch"] if web else [])
        if allowed:  # without a rule the client asks about every file outside the folder
            argv += ["--allowedTools", ",".join(allowed)]
        argv += ["--settings", json.dumps(claude_settings())]
        if model:
            argv += ["--model", model]
        if effort:
            argv += ["--effort", effort]
        return argv, prompt.encode("utf-8"), False
    settings = agy_settings(cwd, write=write, web=web)
    argv = exe + ["--input-format", "stream-json", "--output-format", "stream-json",
                  "--settings", json.dumps(settings, ensure_ascii=False)]
    if write:
        argv += ["--mode", "accept-edits"]
    if model:
        argv += ["--model", model]
    if effort:
        argv += ["--effort", effort]
    line = json.dumps({"event": "user", "message": {"content": prompt}}) + "\n"
    return argv, line.encode("utf-8"), True


_KINDS = (
    ("quota", r"\b429\b|quota|usage limit|rate[ _-]?limit|resource[ _]?exhausted|hit your limit|too many requests"),
    ("auth", r"\b401\b|unauthori[sz]ed|not (?:logged|signed) in|(?:log|sign) ?in again|please (?:log|sign) ?in|"
             r"/login|authentication|token (?:has )?expired|refresh token"),
    ("model", r"model.{0,60}(?:not (?:found|supported|available|exist)|does not exist|no access|invalid)|"
              r"(?:unknown|invalid|unsupported) model"),
    ("permission", r"permission denied|not permitted|\b403\b|requires? approval"),
    ("network", r"network|enotfound|econn|dns|timed? ?out|connection|\b50[0-4]\b|overloaded"),
)
ADVICE = {
    "quota": "사용 한도에 도달했습니다. 초기화 뒤 다시 시도하거나, 직접 다른 서비스를 선택하세요",
    "auth": "로그인이 만료되었거나 필요합니다. 설정의 서비스 연결에서 다시 로그인하세요",
    "model": "이 계정에서 선택한 모델을 쓸 수 없습니다. 모델을 바꿔 주세요",
    "permission": "권한이 차단되었습니다. 대화의 권한 설정을 확인하세요",
    "network": "네트워크 또는 서비스 연결 문제입니다",
    "paid": "유료 결제 또는 API 키 사용이 감지되어 중단했습니다",
    "switched": "선택하지 않은 모델로 바뀌어 중단했습니다",
    "timeout": "제한 시간을 넘겨 중단했습니다",
    "cancel": "사용자가 취소했습니다",
    "missing": "공식 CLI를 실행할 수 없습니다",
    "unfinished": "완료 신호 없이 끝나 결과를 확정할 수 없습니다",
    "session": "세션을 확인할 수 없어 중단했습니다. 기존 연결을 확인하거나 새 대화로 시작하세요",
    "error": "공식 CLI가 오류를 보고했습니다",
}


def classify_error(text: str) -> str:
    return next((kind for kind, rx in _KINDS if re.search(rx, text, re.I)), "error")


def token_counts(provider: str, event: dict) -> dict:
    """Read the native counters. Persistent workers subtract prior totals when needed."""
    u = event.get("usage")
    if not isinstance(u, dict):
        return {}
    names = {"input": "input_tokens", "output": "output_tokens",
             "cached": {"codex": "cached_input_tokens", "claude": "cache_read_input_tokens",
                        "agy": "cache_read_tokens"}[provider],
             "write": "cache_creation_input_tokens" if provider == "claude" else "cache_write_tokens"}
    return {key: u[field] for key, field in names.items()
            if type(u.get(field)) is int and u[field] >= 0}


def model_counts(event: dict) -> dict:
    """What a Claude conversation used so far, over every model. ``usage`` leaves out Claude's own subagents."""
    out = {}
    models = event.get("modelUsage")
    for row in models.values() if isinstance(models, dict) else ():
        for key, name in (("input", "inputTokens"), ("output", "outputTokens"), ("cached", "cacheReadInputTokens"),
                          ("write", "cacheCreationInputTokens")):
            if isinstance(row, dict) and type(row.get(name)) is int and row[name] >= 0:
                out[key] = out.get(key, 0) + row[name]
    return out


def all_tokens(provider, usage) -> int:
    """Codex counts cached input as input. The other two list it on its own."""
    return sum(usage.get(key, 0) for key in (("input", "output") if provider == "codex" else ("input", "cached", "write", "output")))


def cache_stats(provider, usage):
    """Normalize *per-turn* CLI counters. This is an input share, not a discount."""
    if "cached" not in usage or "input" not in usage:
        return None
    cached = usage["cached"]
    total = usage["input"]
    if provider != "codex":
        if provider == "claude" and "write" not in usage:
            return None
        total += cached + usage.get("write", 0)
    if not total or not 0 <= cached <= total:
        return None
    return {"cached": cached, "total": total, "fresh": total - cached,
            "percent": round(cached / total * 100, 2)}


_NEXUS_TITLE = re.compile(r"\A\s*< ?nexus-title>([^\n]*?)</ ?nexus-title>[ \t]*(?:\r?\n)?")
_TITLE = re.compile(r"\A\s*< ?title>([^\n]{1,200}?)</ ?title>[ \t]*(?:\r?\n)?")  # small models may add a space
_ACCESS_DENIED = re.compile(
    r"\baccess (?:is )?denied\b|\bpermission denied\b|액세스가? 거부|\bos error 5\b"
    r"|\baccess to the path '[^\r\n]+' is denied\b"
    r"|\b(?:PermissionDenied|UnauthorizedAccessException)(?=[ \t]*(?:[:,]|\r?$))", re.I | re.M)


@dataclass
class Collector:
    """Turns one CLI's event stream into progress lines and a verdict."""
    provider: str
    model: str | None = None
    progress: object = None
    done: bool = False
    success: bool = False
    text: str = ""
    error: str = ""
    kind: str = ""  # what the client itself says about its error. Otherwise the words have to tell
    fatal: tuple[str, str] | None = None
    denials: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    actual_model: str | None = None
    usage: dict = field(default_factory=dict)
    limits: dict = field(default_factory=dict, repr=False)
    on_message: Callable[[str, str], bool | None] | None = field(default=None, repr=False)
    on_answer: Callable[[str, str], bool | None] | None = field(default=None, repr=False)
    on_complete: Callable[[], None] | None = field(default=None, repr=False)
    on_followup: Callable[[], None] | None = field(default=None, repr=False)
    earlier: list[str] = field(default_factory=list, init=False, repr=False)
    kept: bool = field(default=False, init=False, repr=False)  # the last answer was already marked complete
    writer: str = field(default="", init=False, repr=False)  # a helper can supply the answer while this client owns the usage
    writing: str = field(default="", init=False, repr=False)  # the message Codex is writing
    final: bool = field(default=False, init=False, repr=False)  # Codex may continue after a final answer
    denied_at: int = field(default=0, init=False, repr=False)  # how much text there was when a request was declined last
    declined: bool = field(default=False, init=False, repr=False)  # the client ended its turn on that
    delegated: bool = field(default=False, init=False, repr=False)  # the client started subagents of its own
    published: int = field(default=0, init=False, repr=False)
    shown: str = field(default="", init=False, repr=False)  # last text the host displayed on its own
    retract: str = field(default="", init=False, repr=False)  # a displayed reply the client attributed to another request
    on_activity: Callable[[str, str], None] | None = field(default=None, repr=False)
    on_step: Callable[[str, dict], None] | None = field(default=None, repr=False)
    on_draft: Callable[[str, str], None] | None = field(default=None, repr=False)
    on_touch: Callable[[str], None] | None = field(default=None, repr=False)
    on_title: Callable[[str], None] | None = field(default=None, repr=False)  # only for the main agent
    opening: str | None = field(default=None, repr=False)  # None before the first message, then its legacy title or ""
    on_tokens: Callable[[str, dict], None] | None = field(default=None, repr=False)
    _reported: dict = field(default_factory=dict, init=False, repr=False)
    _stream_bytes: int = field(default=0, init=False, repr=False)
    _responses: dict[int, str] = field(default_factory=dict, init=False, repr=False)
    _activity: str = field(default="", init=False, repr=False)
    _drafts: str = field(default="", init=False, repr=False)
    _drafted: float = field(default=0, init=False, repr=False)
    _writes: dict[str, tuple[str, bool]] = field(default_factory=dict, init=False, repr=False)
    _agents: dict = field(default_factory=dict, init=False, repr=False)
    _native_files: list[str] = field(default_factory=list, init=False, repr=False)
    _tasks: dict = field(default_factory=dict, init=False, repr=False)
    # An estimate of occupied context for the next handover. Never add this to billable usage.
    window: tuple[int, int] | None = field(default=None, init=False, repr=False)
    _last_input: tuple[str, int] | None = field(default=None, init=False, repr=False)

    def context_size(self, size, used):
        self.window = ((size, used) if type(size) is int and type(used) is int
                       and 0 < used <= size <= 1_000_000_000 else None)

    def __post_init__(self):
        self.steps = Steps(self.provider, self._step)

    def _preview(self):
        counts = self._reported.copy()
        if self._stream_bytes:
            counts["estimate"] = (self._stream_bytes + 3) // 4
        self.on_tokens(self.provider, counts)

    def output_chunk(self, text):
        """Estimate only from new stream data. Count bytes across chunks without keeping the text."""
        if not self.on_tokens or self.fatal or self.done or not isinstance(text, str) or not text:
            return
        before = self._stream_bytes
        self._stream_bytes += len(text.encode("utf-8", "replace"))
        if (before + 3) // 4 != (self._stream_bytes + 3) // 4:
            self._preview()

    def tokens(self, snapshot=None, *, child=False):
        """Only an updated output count for this stream settles its outstanding estimate."""
        counts = self.usage if snapshot is None else snapshot
        if not self.on_tokens or not counts:
            return
        if not child and "output" in counts and (self.done or counts["output"] != self._reported.get("output")):
            self._stream_bytes = 0
        self._reported.update(counts)
        self._preview()

    def _step(self, provider, step):
        if self.on_step and not self.fatal:
            self.on_step(provider, step)

    def writing_title(self, text):
        if not self.on_title:
            return False
        start = text.lstrip()
        if not start.startswith("<"):
            return False
        if any(start.startswith(tag) or tag.startswith(start) for tag in ("<nexus-title>", "< nexus-title>")):
            return "\n" not in start and not _NEXUS_TITLE.match(start)
        return (self.opening is None and len(text) < 250 and not _TITLE.match(text)
                and any(start.startswith(tag) or tag.startswith(start) for tag in ("<title>", "< title>")))

    def draft(self, more, *, fresh=False):
        """Text the client is still writing. The window replaces it with the finished message."""
        self._drafts = more if fresh else self._drafts + more
        now = time.monotonic()
        if not self.on_draft or self.fatal or now - self._drafted < .12:
            return
        ready = streaming(self._drafts)
        if self.writing_title(ready):
            return
        ready = self.named(ready, draft=True)
        if ready.strip():
            self._drafted = now
            self.on_draft(self.provider, public_text(ready))

    def keep_draft(self):
        """Keep even the last, not yet displayed delta of an interrupted message."""
        if self.on_message and self._drafts.strip() and not self.writing_title(self._drafts):
            self.on_message(self.provider, self.named(self._drafts))

    def discard_draft(self):
        if self._drafts and self._drafted and self.on_draft:
            self.on_draft(self.provider, "")
        self._drafts = ""
        self._drafted = 0

    def message(self, text: object) -> bool:
        """Only user-facing assistant text goes here. Diagnostics stay on the progress channel."""
        if isinstance(text, str) and text.strip():
            self._drafts = ""
            text = self.named(text)
        if self.on_message and not self.fatal and isinstance(text, str) and text.strip():
            if self.on_message(self.provider, text) is True:
                self.shown = text.strip()
                return True
        return False

    def named(self, text: str, *, draft=False) -> str:
        """Always remove our own marker. The old HTML tag is a title only in the opening message and its echo."""
        if not self.on_title or not text.strip():
            return text
        own = _NEXUS_TITLE.match(text)
        match = own or _TITLE.match(text)
        title = match[1].strip() if match else ""
        if self.opening is None and not draft:
            self.opening = "" if own else title
            if title and not self.fatal:
                self.on_title(title)
        return text[match.end():] if match and (own or title and self.opening in (None, title)) else text

    def activity(self, tool: object) -> None:
        """An action category, never its arguments, output, or free-form name."""
        if not self.on_activity or self.fatal or not isinstance(tool, str):
            return
        name = tool.lower()
        if name in ("read", "view_file", "list_dir", "glob", "grep", "search", "grep_search"):
            category = "read"
        elif name in ("write", "edit", "notebookedit", "move", "multiedit", "write_to_file", "file_change", "replace_file_content"):
            category = "write"
        elif name in ("bash", "powershell", "command_execution", "execute", "run_command"):
            category = "command"
        elif name in ("web_search", "websearch", "webfetch", "fetch", "search_web"):
            category = "web"
        else:
            category = "other"
        self.report(category)

    def composing(self, tool: object) -> None:
        """The client is still writing the arguments of a call. A long file can take a while."""
        category = {"Bash": "compose_command", "PowerShell": "compose_command", "Write": "compose_file", "Edit": "compose_file",
                    "NotebookEdit": "compose_file"}.get(tool if isinstance(tool, str) else "")
        if category and self.on_activity and not self.fatal:
            self.report(category)

    def report(self, category: str) -> None:
        if category != self._activity:
            self._activity = category
            self.on_activity(self.provider, category)

    def say(self, text: str) -> None:
        if self.progress and text.strip():
            self.progress(one_line(redact(text)))  # type: ignore[operator]

    def deny(self, what: object) -> None:
        what = one_line(public_text(str(what or "도구")), 100)
        self.denied_at = len(self.text)
        if what not in self.denials:
            self.denials.append(what)
            self.say(f"권한 차단: {what}")

    @property
    def native(self) -> dict:
        """Only public outcomes of this prompt. No child names, IDs, tool output or messages."""
        done = sum(self._agents.values())
        result = {}
        if done:
            result["completed"] = done
        if done < len(self._agents):
            result["unconfirmed"] = len(self._agents) - done
        if self._native_files:
            result["files"] = self._native_files.copy()
        return result

    def agent(self, key, completed=False):
        """One observation per native agent per prompt, even when several tools report it."""
        if (isinstance(key, str) and key) or type(key) is int:
            self._agents[key] = bool(completed or self._agents.get(key))

    def _agent_task(self, task, call):
        # An async launch and its background notice can arrive in either order.
        key = self._tasks.setdefault(task, "task:" + task)
        if isinstance(call, str) and call and key != call and key == "task:" + task:
            self.agent(call, self._agents.pop(key, False))
            self._tasks[task] = key = call
        return key

    def _claude_agents(self, ev):
        """A background tool can finish launching long before its local agent finishes."""
        kind = ev.get("subtype")
        if kind not in ("background_tasks_changed", "task_started", "task_notification"):
            return
        rows = ev.get("tasks") if kind == "background_tasks_changed" else [ev]
        for row in rows if isinstance(rows, list) else ():
            if not isinstance(row, dict):
                continue
            task, call = row.get("task_id"), row.get("tool_use_id")
            if not isinstance(task, str) or not task:
                continue
            if row.get("task_type") not in (None, "local_agent"):
                continue
            if kind == "task_notification" or not row.get("task_type"):
                if task not in self._tasks and not (isinstance(call, str) and call in self._agents):
                    continue  # a late notice or a command in the background
            key = self._agent_task(task, call)
            self.agent(key, kind == "task_notification" and row.get("status") == "completed")

    def touch(self, path: object, *, child=False) -> None:
        if isinstance(path, str) and path:
            if self.on_touch:
                self.on_touch(path)
            if path not in self.files:
                self.files.append(path)
            if child and len(self._native_files) < 10 and len(path) <= 32767:
                name = PureWindowsPath(path)
                public = public_text(name.name if name.anchor or ".." in name.parts else path, strict=True)
                if public and len(public) <= 512 and public not in self._native_files:
                    self._native_files.append(public)

    def feed(self, line: str) -> None:
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            return
        if isinstance(event, dict):
            try:
                getattr(self, "_" + self.provider)(event)
            except (AttributeError, TypeError, KeyError, ValueError):
                self.say("알 수 없는 형식의 진행 정보를 건너뜀")

    def check_model(self, seen: object) -> None:
        if not isinstance(seen, str) or not seen or seen.startswith("<"):
            return
        self.actual_model = one_line(seen, 100)  # as long as a name may be in the settings
        if not self.model:
            return
        want = self.model.removesuffix("[1m]")
        if self.provider == "claude" and not want.startswith("claude-") and want not in CLAUDE_MODELS:
            return  # an alias newer than this app: only the CLI knows which model it means
        same = want in seen.split("-") if self.provider == "claude" and want in CLAUDE_MODELS \
            else reported_as(self.model, seen)
        if not same:
            self.fatal = ("switched", f"{self.model} → {self.actual_model}")

    # Codex: thread.* / turn.* / item.* JSONL
    def _codex(self, ev: dict, *, child=False) -> None:
        kind = ev.get("type")
        if kind in ("item.started", "item.completed"):
            item = ev["item"]
            what = item.get("type") or item.get("item_type")
            finished = kind == "item.completed"
            # A steer or hook continued the turn. The last answer already belongs to the chat.
            if self.final and not self.done:
                self.earlier.append(trim_message(self.named(clean(self.text))))
                self.final, self.text, self.shown = False, "", ""
                if self.on_followup:
                    self.on_followup()
            if not finished and what not in ("agent_message", "assistant_message", "reasoning", "plan"):
                self.activity(what)
            if what in ("agent_message", "assistant_message") and finished:
                phase = item.get("phase")
                text = item.get("text")
                self._drafts = ""
                if phase in (None, "final_answer"):
                    self.text = text or self.text
                if phase in (None, "commentary", "final_answer"):
                    shown = self.message(text)
                    if phase == "final_answer" and self.on_complete and text and not self.fatal:
                        # A final answer counts even after the window stops accepting progress.
                        if shown:
                            self.final = True
                            self.on_complete()  # the connection may end before turn/completed
                        elif self.on_answer:
                            self.final = bool(self.on_answer(self.provider, self.named(clean(text))))
            elif what == "command_execution":
                self.activity(what)
                if not finished:
                    self.say(f"명령 실행: {item.get('command', '')}")
                elif item.get("status") == "declined" or (
                        (item.get("status") == "failed" or item.get("exit_code") not in (None, 0))
                        and _ACCESS_DENIED.search(str(item.get("aggregated_output", "")))):
                    self.deny(item.get("command"))
            elif what == "file_change" and finished:
                if item.get("status") in ("failed", "declined"):
                    self.deny("파일 변경")
                    return
                for change in item.get("changes") or []:
                    self.touch(change.get("path"), child=child and item.get("status") == "completed")
                    self.say(f"파일 변경: {change.get('path')}")
            elif what == "web_search" and not finished:
                self.say(f"웹 검색: {item.get('query', '')}")
            elif what == "error" and finished:
                self.say(f"알림: {item.get('message', '')}")
        elif kind == "turn.completed":
            self.usage = token_counts("codex", ev)
            self.done = self.success = True
        elif kind == "turn.failed":
            self.done = True
            self.error = str((ev.get("error") or {}).get("message") or "turn failed")
        elif kind == "error":  # may be a reconnect notice; turn.* decides the result
            self.error = str(ev.get("message") or "")
            self.say(f"알림: {self.error}")

    # Claude: system/assistant/user/result stream-json
    def _claude(self, ev: dict) -> None:
        kind = ev.get("type")
        self.delegated = self.delegated or bool(ev.get("parent_tool_use_id"))
        if not ev.get("isReplay"):
            self.agent(ev.get("parent_tool_use_id"))
            if kind == "system":
                self._claude_agents(ev)
        if kind == "system" and ev.get("subtype") == "init":
            if ev.get("apiKeySource") not in (None, "none"):
                self.fatal = ("paid", "API 키 인증")
                return
            self.check_model(ev.get("model"))
        elif kind == "system":
            if ev.get("subtype") == "compact_boundary":
                self.window = self._last_input = None
            self.steps.claude_compaction(ev)
        elif kind == "stream_event":
            part = ev.get("event") if isinstance(ev.get("event"), dict) else {}
            delta = part.get("delta") if isinstance(part.get("delta"), dict) else {}
            if ev.get("parent_tool_use_id") or ev.get("isSidechain") or ev.get("isReplay"):
                return
            if part.get("type") == "content_block_start":
                self.discard_draft()
                block = part.get("content_block") if isinstance(part.get("content_block"), dict) else {}
                if block.get("type") == "tool_use":
                    self.steps.rest()
                    self.composing(block.get("name"))
            elif delta.get("type") == "text_delta" and isinstance(delta.get("text"), str):
                self.steps.rest()
                self.draft(delta["text"])
            elif delta.get("type") == "thinking_delta" and isinstance(delta.get("thinking"), str):
                self.steps.think(delta["thinking"])
        elif kind == "assistant":
            msg = ev["message"]
            if not ev.get("parent_tool_use_id"):
                self.check_model(msg.get("model"))
                if (not ev.get("isReplay") and not ev.get("error") and not ev.get("isSidechain")
                        and msg.get("role", "assistant") == "assistant"):
                    # modelUsage aggregates calls and subagents. Only the last parent message
                    # measures a single input, including both kinds of cache tokens.
                    self._last_input = None
                    counts = msg.get("usage")
                    if isinstance(counts, dict) and isinstance(msg.get("model"), str):
                        values = [counts.get(k) for k in ("input_tokens", "cache_read_input_tokens",
                                                         "cache_creation_input_tokens", "output_tokens")]
                        if all(type(v) is int and v >= 0 for v in values):
                            self._last_input = msg["model"], sum(values)
                    self.message("\n\n".join(
                        b["text"] for b in msg.get("content") or []
                        if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)))
            for block in msg.get("content") or []:
                if block.get("type") == "tool_use":
                    if not ev.get("isReplay") and block.get("name") in ("Agent", "Task"):
                        self.agent(block.get("id"))
                    if not ev.get("parent_tool_use_id") and not ev.get("isReplay") and not ev.get("isSidechain"):
                        self.activity(block.get("name"))
                        self.steps.claude_call(block)
                    elif ev.get("parent_tool_use_id") and block.get("name") in ("Edit", "Write", "NotebookEdit", "Bash", "PowerShell"):
                        self.steps.claude_call(block)  # what a subagent does to the project is worth seeing
                    args = block.get("input") or {}
                    target = next((args[k] for k in ("file_path", "path", "pattern", "command", "query", "url")
                                   if isinstance(args.get(k), str)), "")
                    changed = args.get("notebook_path" if block.get("name") == "NotebookEdit" else "file_path")
                    if not ev.get("isReplay") and block.get("name") in ("Edit", "Write", "NotebookEdit") and isinstance(changed, str):
                        self._writes[str(block.get("id"))] = changed, bool(ev.get("parent_tool_use_id"))
                    self.say(f"{block.get('name')}: {target}")
        elif kind == "user" and not ev.get("isReplay"):
            # A call is only an attempt. The file belongs to this turn once the client confirms the change.
            content = (ev.get("message") or {}).get("content")
            for block in content if isinstance(content, list) else ():
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    self.steps.claude_result(block, ev.get("tool_use_result"))
                    key = str(block.get("tool_use_id"))
                    write = self._writes.pop(key, None)
                    if block.get("is_error") is not True:
                        if write:
                            self.touch(write[0], child=write[1])
                        result = ev.get("tool_use_result")
                        if key in self._agents and isinstance(result, dict):
                            if result.get("status") == "completed":
                                self.agent(key, True)
                            elif result.get("status") == "async_launched":
                                task = result.get("agentId")
                                if isinstance(task, str) and task:
                                    self._agent_task(task, key)
        elif kind == "rate_limit_event":
            info = ev.get("rate_limit_info") or {}
            if not isinstance(info, dict):
                return
            period = info.get("rateLimitType", info.get("rate_limit_type"))
            fraction = info.get("utilization")
            reset = info.get("resetsAt", info.get("resets_at"))
            if (period in ("five_hour", "seven_day", "seven_day_opus", "seven_day_sonnet")
                    and type(fraction) in (float, int) and 0 <= fraction <= 1):
                self.limits[period] = (fraction, reset if type(reset) in (float, int) else None)
            if info.get("isUsingOverage") is True:
                self.fatal = ("paid", "구독 한도를 넘는 추가 사용")
            elif str(info.get("status")).lower() in ("rejected", "blocked", "exhausted"):
                if period or not info.get("errorCode"):
                    self.fatal = ("quota", "")
                else:
                    # No limit is used up: this account may not use the model. Waiting would not help, and the
                    # result that follows at once says what would.
                    self.kind = "model"
        elif kind == "result":
            self.window = None
            models = ev.get("modelUsage")
            if self._last_input and isinstance(models, dict):
                name, used = self._last_input
                info = models.get(name)
                if isinstance(info, dict):
                    self.context_size(info.get("contextWindow"), used)
            self._last_input = None
            self.usage = token_counts("claude", ev)
            self.done = True
            self.success = ev.get("subtype") == "success" and ev.get("is_error") is not True
            text = ev.get("result") if isinstance(ev.get("result"), str) else ""
            for denied in ev.get("permission_denials") or []:
                if str(denied.get("tool_name")).startswith(("AskUserQuestion", "mcp__nexus__")):
                    continue  # a question that was not shown, or a hand-off a subagent tried, is no blocked action
                args = denied.get("tool_input") or {}
                target = args.get("file_path") or args.get("command") or args.get("url") or ""
                self.deny(f"{denied.get('tool_name')} {target}")
            if self.success:
                self._drafts = ""
                self.text = text
            else:
                name = "" if ev.get("subtype") == "success" else ev.get("subtype")  # it calls a refused request so as well
                self.error = " ".join(str(part) for part in (name, text, *(ev.get("errors") or ())) if part)

    # agy: init / step_update / result, payload nested under the event name
    def _agy(self, ev: dict) -> None:
        kind = ev.get("event") or ev.get("type")
        body = ev[kind] if isinstance(ev.get(kind), dict) else ev
        if kind == "init":
            self.check_model(body.get("model"))
        elif kind == "step_update":
            self.delegated = self.delegated or bool(body.get("subagent_info"))
            child = body.get("subagent_info")
            if child:
                # DONE describes this one step. It cannot certify the rest of the assignment.
                self.agent((child.get("id") if isinstance(child, dict) else None) or "unknown")
            if (body.get("step_type") in ("thinking", "agent_response") and not body.get("subagent_info")
                    and not body.get("tool_info") and not body.get("tool_name")):
                self.output_chunk(body.get("text_delta"))
            if (self.on_message and body.get("step_type") == "agent_response"
                    and not body.get("subagent_info") and not body.get("tool_info")):
                index = body.get("step_index")
                if type(index) is int and (index in self._responses or len(self._responses) < 8):
                    # Only complete public text. A thought, tool result or a step
                    # from a different index must never enter this buffer.
                    delta = body.get("text_delta")
                    before = self._responses.get(index, "")
                    if isinstance(delta, str) and len(before) <= 50_000:
                        self._responses[index] = before + delta[:50_001-len(before)]
                    if body.get("state") == "DONE":
                        self.message(self._responses.pop(index, ""))
                return
            info = body.get("tool_info") if isinstance(body.get("tool_info"), dict) else {}
            tool = info.get("name") or info.get("tool_name") or body.get("tool_name")
            if not tool:
                return
            state = str(body.get("state") or "").upper()
            self.steps.agy_print(body)
            if state == "ACTIVE" and not body.get("subagent_info"):
                self.activity(tool)
            err = info.get("error") or body.get("error")
            err = json.dumps(err, ensure_ascii=False) if isinstance(err, (dict, list)) else str(err or "")
            if (body.get("denied") is True or info.get("denied") is True or "DENIED" in state or "REJECT" in state
                    or re.search(r"denied|not (?:allowed|permitted)|rejected|requires? (?:user )?(?:approval|permission)",
                                 err, re.I)):
                self.deny(tool)
            elif state == "DONE" and not err:
                if re.search(r"write|edit|replace|create", str(tool), re.I):
                    # Version-dependent events can include the written path or
                    # just the tool name. Keep the placeholder for the latter.
                    args = info.get("parameters") or info.get("arguments") or info.get("input") or info.get("args")
                    fields = (args, info, body)
                    filename = next((source[key] for source in fields if isinstance(source, dict)
                                     for key in ("Path", "file_path", "target_file", "TargetFile", "path")
                                     if isinstance(source.get(key), str) and source[key].strip()), None)
                    self.touch(filename or f"({tool})", child=bool(child and filename))
                self.say(f"도구 완료: {tool}")
        elif kind == "result":
            self.usage = token_counts("agy", body) or token_counts("agy", ev)
            self.done = True
            err = body.get("error") or ev.get("error")
            self.success = str(body.get("status")).upper() == "SUCCESS" and not err
            text = body.get("response") if isinstance(body.get("response"), str) else ""
            if self.success:
                self.text = text
            else:
                self.error = f"{body.get('status') or ''} {err or ''} {text}"
        elif kind == "error":
            self.error = str(ev.get("error") or ev.get("message") or "")
            self.say(f"알림: {self.error}")


@dataclass
class Result:
    ok: bool
    kind: str = "ok"
    text: str = ""
    detail: str = ""
    denials: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    model: str | None = None
    started: bool = False
    usage: dict = field(default_factory=dict)
    limits: dict = field(default_factory=dict, repr=False)
    error: Exception | None = field(default=None, repr=False)  # what broke on the side of Nexus, and not in the client
    earlier: list[str] = field(default_factory=list, repr=False)  # answers of this turn that are in the conversation already
    retract: str = field(default="", repr=False)  # remove this echo from the live transcript, never treat it as an answer
    native: dict = field(default_factory=dict)


def run(provider: str, *, model: str | None, effort: str | None, write: bool, web: bool, cwd: str, prompt: str,
        progress=None, timeout: float = 3600) -> Result:
    """Run exactly one turn. Never retries and never changes provider or model."""
    col = Collector(provider, model, progress)
    try:
        argv, payload, keep = build(provider, command(provider), model=model, effort=effort, write=write,
                                    web=web, cwd=cwd, prompt=prompt)
        out = process.stream(argv, cwd, run_env(provider), payload, col, keep_stdin=keep, timeout=timeout,
                             heartbeat=(lambda s: progress(f"작업 중… {s}초")) if progress else None)
    except (CliMissing, OSError, ValueError) as exc:
        return Result(False, "missing", detail=redact(str(exc)))
    return assessed(col, out, write)


def assessed(col: Collector, out: process.Outcome, write: bool) -> Result:
    res = Result(False, denials=col.denials, files=col.files, model=col.actual_model, started=True,
                 usage=col.usage, limits=col.limits, native=col.native)
    err = one_line(redact(f"{col.error} {out.stderr if not col.success else ''}"), 400)
    if col.fatal:
        res.kind, res.detail = col.fatal
    elif out.stopped in ("cancel", "timeout"):
        res.kind = out.stopped
    elif col.done and not col.success:
        res.kind, res.detail = col.kind or classify_error(err), err
    elif not col.done:
        res.kind = classify_error(err) if err else "unfinished"
        res.detail = err or f"종료 코드 {out.returncode}"
    elif out.returncode != 0 and out.stopped != "linger":
        res.kind, res.detail = "unfinished", f"종료 코드 {out.returncode}"
    elif write and col.denials and not col.files:
        res.kind, res.detail, res.text = "permission", ", ".join(col.denials[:3]), trim_message(clean(col.text))
    elif not clean(col.text).strip():
        res.kind, res.detail = "unfinished", "답변이 비어 있습니다"
    else:
        res.ok, res.kind, res.text = True, "ok", trim_message(col.named(clean(col.text)))
    return res
