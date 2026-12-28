"""Local checks for the switches Nexus depends on. Never invoke a model or keep raw client output."""
from __future__ import annotations

import os
import re
import threading
import time
from dataclasses import dataclass

from . import process

# The main agent and a helper need not use the same interface, even on the same client.
CODEX = ("--stdio", "--forced-login-method")
CLAUDE = ("--input-format", "--output-format", "--permission-mode", "--permission-prompts", "--settings",
          "--replay-user-messages", "--include-partial-messages", "--prompt-suggestions")
ACP = ("--gemini-dir", "--disable-telemetry")
STREAM = ("--input-format", "--output-format", "--settings")
CHOICES = ("--model", "--effort")
FULL = "--dangerously-skip-permissions"
HELP = {
    "codex": (("app-server", CODEX),),
    "claude": (("", CLAUDE + CHOICES + ("--permission-prompt-tool", "--mcp-config", "--strict-mcp-config",
                                       "--tools", "--append-system-prompt")),),
    "agy": (("acp", ACP + ("--sandbox", FULL)), ("", STREAM + CHOICES + ("--mode", FULL))),
}
MISSING = "이 작업에 필요한 CLI 옵션이 없습니다. 서비스 설정에서 버전과 지원 옵션을 확인하세요."
UNKNOWN = "CLI 실행 옵션을 확인하지 못했습니다. 서비스 연결을 다시 확인하세요."
CHANGED = "로그인 확인 후 CLI 실행 파일이 바뀌었습니다. 서비스 연결을 다시 확인하세요."


def fingerprint(exe):
    """Follow replacements at the same path, including a script behind an interpreter."""
    if not exe or isinstance(exe, str):
        return ()
    files = []
    try:
        for path in exe:
            st = os.stat(path)
            files.append((os.path.normcase(path), st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns))
    except OSError:
        return ()
    return tuple(files)


@dataclass(frozen=True)
class Check:
    version: str
    missing: tuple[str, ...]
    unknown: tuple[str, ...]

    def state(self, name):
        if name != "agy" and set(self.missing).intersection(CODEX if name == "codex" else CLAUDE):
            return "incompatible"
        if name == "agy" and any(f"acp {flag}" in self.missing for flag in ACP) and set(self.missing).intersection(STREAM):
            return "incompatible"
        if self.missing:
            return "limited"
        return "unknown" if self.unknown or not self.version else "checked"


# One entry per service. Updating one client never blocks another service or persists a local path.
_locks = {name: threading.Lock() for name in HELP}
_checks = {}


def checked_version(name, stamp):
    """Last version observed behind this launcher, without starting a process."""
    # A refresh publishes the whole tuple at once. Don't block planning on a help command.
    hit = _checks.get(name)
    return hit[2].version if hit and stamp and hit[0] == stamp else ""


def forget(name):
    with _locks[name]:
        _checks.pop(name, None)


def _read(exe, args, cwd, env):
    try:
        code, text = process.capture([*exe, *args], cwd, env, timeout=6)
    except OSError:
        return ""
    return re.sub(r"\x1b\[[0-9;]*m", "", text) if code == 0 else ""


def inspect(name, exe, stamp, cwd, env, *, refresh=False):
    with _locks[name]:
        hit = _checks.get(name)
        if stamp and not refresh and hit and hit[0] == stamp and time.monotonic() < hit[1]:
            return hit[2]
        text = _read(exe, ["--version"], cwd, env)
        match = re.search(r"(?<![\d.])\d{1,5}\.\d{1,5}\.\d{1,5}(?![\d.])", text)
        missing, unknown = [], []
        for route, flags in HELP[name]:
            args = [route, "--help"] if route else ["--help"]
            text = _read(exe, args, cwd, env)
            # A flag mentioned in prose, or the prefix of a longer option, is not a declaration.
            offered = set(re.findall(r"(?m)^[ \t]*(?:-\w,[ \t]*)?(--[\w-]+)(?=[\s,=]|$)", text))
            # Claude also documents its stdio approval channel as part of the host option.
            if name == "claude" and "--permission-prompts" in offered:
                host = re.search(r"(?m)^[ \t]*--permission-prompts\b.*(?:\n[ \t]{8,}.*){0,5}", text)
                if host and re.search(r'\bhost\b[^.]{0,180}--permission-prompt-tool(?![\w-])', host[0]):
                    offered.add("--permission-prompt-tool")
            if not offered.intersection(flags):
                unknown.append(route)
                continue
            prefix = "acp " if route == "acp" else ""
            missing.extend(prefix + flag for flag in flags if flag not in offered)
        result = Check(match[0] if match else "", tuple(missing), tuple(unknown))
        # A timeout must not permanently disable a valid client. Explicit refresh bypasses the cache.
        if stamp:
            _checks[name] = stamp, time.monotonic() + (15 if unknown or not match else 3600), result
        return result


def compatibility_error(status, stage, *, full=False, native=False, interactive=False, lead=False, tools=False):
    """Only require options that this particular launch uses. Never fall back to weaker permissions."""
    if not getattr(status, "compatibility", ""):
        return ""
    name = stage.provider
    route = "app-server" if name == "codex" else "acp" if name == "agy" and interactive else ""
    if route in status.unverified:
        return UNKNOWN
    if name == "codex":
        flags = set(CODEX)
    elif name == "claude":
        flags = set(CLAUDE)
        if lead:
            flags.add("--append-system-prompt")
            if tools:
                flags.add("--mcp-config")
        else:
            flags.update(("--strict-mcp-config", "--tools"))
        if interactive:
            flags.add("--permission-prompt-tool")
    elif interactive:
        flags = set(ACP)
        if native and stage.write:
            flags.add("--sandbox")
    else:
        flags = set(STREAM)
        if stage.write and not full:
            flags.add("--mode")
    if name == "agy" and full:
        flags.add(FULL)
    if not route:
        if stage.model:
            flags.add("--model")
        if stage.effort:
            flags.add("--effort")
    if route == "acp":
        flags = {"acp " + flag for flag in flags}
    return MISSING if flags.intersection(status.missing) else ""
