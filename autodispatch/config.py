"""Nexus configuration: defaults, per-state-root overrides and model profiles.

Fixed by policy (refused if changed): Claude claude-opus-5-5 / effort high;
agy effort xhigh.  agy model ids are exact slugs per profile and verified by
`preflight` against `agy models`; an unavailable default is BLOCKED, never
replaced.  hydrogen-test is used only when named explicitly.
"""
from __future__ import annotations

import copy
import os
import re
from pathlib import Path

from .util import AutoDispatchError, atomic_write_json, canonical_json, read_json, sha256_text

PRODUCT = "nexus"
CLAUDE_MODEL = "claude-opus-5-5"
CLAUDE_EFFORT = "high"
AGY_EFFORT = "xhigh"
CONFIG_FILE = "config.json"
STATE_ENV = "NEXUS_HOME"

DEFAULT_CONFIG: dict = {
    "version": 1,
    "claude": {
        "exe": ["claude"],
        "model": CLAUDE_MODEL,
        "effort": CLAUDE_EFFORT,
        "restricted": True,
        "tools": ["Read", "Write", "Edit", "Glob", "Grep"],
        # Default delegation permits the author's full native coding and verification
        # tools (file tools, shells, skills, subagents, web lookup) plus optional
        # explicitly allowlisted MCP servers. The legacy audited route continues to
        # use the file-only tools above.
        "delegate_tools": [
            "Read", "Write", "Edit", "Glob", "Grep",
            "Bash", "PowerShell", "Skill",
            "Agent", "WebSearch", "WebFetch",
        ],
        "delegate_mcp_servers": {},
        "permission_mode": "acceptEdits",
        "turn_timeout_seconds": 5400,
        "version_args": ["--version"],
        "help_args": ["--help"],
        "auth_status_args": ["auth", "status"],
        "user_settings_path": "~/.claude/settings.json",
    },
    "agy": {
        "exe": ["agy"],
        "effort": AGY_EFFORT,
        # Verified by root: stream-json without --print is the working form.
        "stream_args": ["--input-format", "stream-json", "--output-format", "stream-json"],
        "fix_mode": "accept-edits",
        "sandbox_flag": False,
        "turn_timeout_seconds": 3600,
        "version_args": ["--version"],
        "help_args": ["--help"],
        "models_args": ["models"],
        "usage_args": ["usage", "--json"],
        "user_settings_path": None,
        # User-level customization files that can inject hooks/plugins into agy
        # sessions.  Present => BLOCKED unless listed in allow_inherited.
        "inherited_config_paths": ["~/.gemini/hooks.json", "~/.gemini/config", "~/.gemini/antigravity/hooks.json",
                                   "~/.gemini/antigravity/plugins", "~/.agents/plugins"],
        "repo_config_paths": [".agents/plugins", ".agents/hooks.json", ".gemini", "hooks.json"],
        "allow_inherited": [],
    },
    "profiles": {
        "default": {"label": "Gemini Neon xhigh", "agy_model": "gemini-4-neon-xhigh", "opt_in": False},
        "hydrogen-test": {"label": "Gemini Hydrogen xhigh (explicit test profile)",
                          "agy_model": "gemini-4-hydrogen-xhigh", "opt_in": True},
    },
    "default_profile": "default",
    "workers": {
        "idle_shutdown_seconds": 1800,
        "max_busy_per_provider": {"claude": 1, "agy": 2},
        "malformed_line_limit": 200,
        "stop_grace_seconds": 15,
    },
    "controller": {
        "autostart": True,
        "idle_exit_seconds": 3600,
        "heartbeat_seconds": 2.0,
        "lease_stale_seconds": 30.0,
        "poll_interval": 0.2,
        "queued_turn_ttl_seconds": 600,
    },
    # Liveness of the main Codex session is observed through its own nexus
    # CLI calls (every call refreshes the heartbeat; `wait` is called at least
    # every 30s while work is in flight).  An optional --owner-pid adds a
    # process-identity check.  No other detection is claimed.
    "owner": {"max_silence_seconds": 300},
    "limits": {"max_message_bytes": {"claude": 200000, "agy": 60000}},
    "tasks": {"max_rounds": 3, "extension_rounds": 2, "dirty_policy": "reject"},
    "policy": {
        "claude": {
            "allow": ["**"],
            "deny": [".git/**", "**/.git/**", ".env", ".env.*", "**/.env", "**/.env.*", "**/*.pem", "**/*.key",
                     "**/id_rsa*", "**/id_ed25519*", "credentials.json", "**/credentials.json",
                     "secrets.json", "**/secrets.json", ".npmrc", "**/.npmrc", ".pypirc", "**/.pypirc",
                     ".github/workflows/**"],
        },
        "gemini_fix": {
            "allow": ["**"],
            "deny": [".git/**", "**/.git/**", ".env", ".env.*", "**/.env", "**/.env.*", "**/*.pem", "**/*.key",
                     "**/id_rsa*", "**/id_ed25519*", "credentials.json", "**/credentials.json",
                     "secrets.json", "**/secrets.json", ".npmrc", "**/.npmrc", ".pypirc", "**/.pypirc",
                     ".github/workflows/**"],
        },
        "gemini_docs": {
            "allow": ["docs/**/*.md", "*.md", "**/README.md", "**/CHANGELOG.md"],
            "deny": ["AGENTS.md", "CLAUDE.md", "GEMINI.md", "**/AGENTS.md", "**/CLAUDE.md", "**/GEMINI.md",
                     "**/SKILL.md", ".git/**", "**/.git/**", ".agents/**", "**/.agents/**", ".gemini/**",
                     "**/.gemini/**", ".claude/**", "**/.claude/**"],
        },
    },
    "cache": {
        "retention_days": 14,
        "global_invalidators": [
            "package-lock.json", "pnpm-lock.yaml", "yarn.lock", "poetry.lock", "uv.lock",
            "requirements*.txt", "pyproject.toml", "setup.cfg", "Cargo.lock", "go.sum",
            "AGENTS.md", "CLAUDE.md", "GEMINI.md",
        ],
    },
    "preflight": {"max_age_hours": 24, "api_env_policy": "block"},
    "wait": {"max_seconds": 30},
}

API_ENV_VARS = {
    "claude": ["ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
               "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY",
               "ANTHROPIC_BEDROCK_BASE_URL", "ANTHROPIC_VERTEX_PROJECT_ID"],
    "agy": ["GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_GENAI_USE_VERTEXAI",
            "GOOGLE_CLOUD_PROJECT", "GOOGLE_APPLICATION_CREDENTIALS"],
    "codex": ["OPENAI_API_KEY"],
}


def default_state_root() -> Path:
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / PRODUCT
    return Path(os.environ.get("XDG_STATE_HOME") or (Path.home() / ".local" / "state")) / PRODUCT


def resolve_state_root(arg: str | None) -> Path:
    raw = arg or os.environ.get(STATE_ENV)
    return Path(raw).expanduser().resolve() if raw else default_state_root()


_REPLACE_DICT_KEYS = frozenset({"delegate_mcp_servers"})


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if k not in _REPLACE_DICT_KEYS and isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


class Config:
    def __init__(self, state_root: Path, data: dict):
        self.state_root = Path(state_root)
        self.data = data
        enforce_fixed_models(data)
        validate_busy_limits(data)

    @classmethod
    def load(cls, state_root: Path) -> "Config":
        user = read_json(Path(state_root) / CONFIG_FILE, default={}) or {}
        return cls(state_root, _merge(DEFAULT_CONFIG, user))

    def section(self, name: str) -> dict:
        return self.data[name]

    def get(self, dotted: str, default=None):
        cur = self.data
        for part in dotted.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return default
            cur = cur[part]
        return cur

    def profile(self, name: str | None) -> dict:
        name = name or self.data.get("default_profile", "default")
        prof = self.data["profiles"].get(name)
        if prof is None:
            raise AutoDispatchError("UNKNOWN_PROFILE", f"profile {name!r} is not configured",
                                    profiles=sorted(self.data["profiles"]))
        return dict(prof, name=name)

    def effort_for(self, role: str) -> str:
        return self.data["claude"]["effort"] if role == "claude" else self.data["agy"]["effort"]

    def hash_for(self, *sections: str) -> str:
        return sha256_text(canonical_json({s: self.data.get(s) for s in sections}))[:16]


_MCP_SERVER_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


def validate_delegate_mcp_servers(servers) -> dict:
    """Validate optional explicit MCP server allowlist for default Claude delegation."""
    if servers is None:
        return {}
    if not isinstance(servers, dict):
        raise AutoDispatchError(
            "CONFIG_INVALID",
            "claude.delegate_mcp_servers must be a JSON object mapping server names to config objects",
        )
    out: dict = {}
    for name, cfg in servers.items():
        if not isinstance(name, str) or not _MCP_SERVER_NAME_RE.match(name):
            raise AutoDispatchError(
                "CONFIG_INVALID",
                f"claude.delegate_mcp_servers contains an invalid server name: {name!r}",
            )
        if name.lower() == "nexus":
            raise AutoDispatchError(
                "CONFIG_INVALID",
                "claude.delegate_mcp_servers cannot use the reserved server name 'nexus'",
            )
        if not isinstance(cfg, dict) or not cfg:
            raise AutoDispatchError(
                "CONFIG_INVALID",
                f"claude.delegate_mcp_servers.{name} must be a nonempty JSON object",
            )
        out[name] = copy.deepcopy(cfg)
    return out


def validate_busy_limits(data: dict) -> None:
    """Refuse limits that would be silently ignored, truncated or leave turns queued forever."""
    key = "workers.max_busy_per_provider"
    workers = data.get("workers")
    limits = workers.get("max_busy_per_provider") if isinstance(workers, dict) else None
    if not isinstance(limits, dict):
        raise AutoDispatchError("CONFIG_INVALID", f"{key} must be a JSON object such as "
                                '{"claude": 1, "agy": 2}')
    providers = DEFAULT_CONFIG["workers"]["max_busy_per_provider"]
    for provider, limit in limits.items():
        if provider not in providers:
            raise AutoDispatchError("CONFIG_INVALID", f"{key} has an unknown provider {provider!r}; "
                                    f"use {sorted(providers)}")
        if type(limit) is not int or limit < 1:  # bool is an int subclass
            raise AutoDispatchError("CONFIG_INVALID", f"{key}.{provider} must be an integer of at least 1, "
                                    f"got {limit!r}")


def enforce_fixed_models(data: dict) -> None:
    c = data.get("claude", {})
    if c.get("model") != CLAUDE_MODEL or c.get("effort") != CLAUDE_EFFORT:
        raise AutoDispatchError(
            "FIXED_MODEL_POLICY",
            f"Claude worker model/effort are fixed to {CLAUDE_MODEL}/{CLAUDE_EFFORT}; other values are refused.",
            configured={"model": c.get("model"), "effort": c.get("effort")})
    if "delegate_mcp_servers" in c:
        validate_delegate_mcp_servers(c.get("delegate_mcp_servers"))
    if data.get("agy", {}).get("effort") != AGY_EFFORT:
        raise AutoDispatchError("FIXED_MODEL_POLICY", f"agy effort is fixed to {AGY_EFFORT}")
    for name, prof in (data.get("profiles") or {}).items():
        if not str(prof.get("agy_model", "")).endswith("-" + AGY_EFFORT):
            raise AutoDispatchError("FIXED_MODEL_POLICY", f"profile {name}: agy model must be the exact "
                                    f"-{AGY_EFFORT} slug", model=prof.get("agy_model"))


def write_user_config(state_root: Path, updates: dict) -> dict:
    path = Path(state_root) / CONFIG_FILE
    current = read_json(path, default={}) or {}
    merged = _merge(current, updates)
    effective = _merge(DEFAULT_CONFIG, merged)
    enforce_fixed_models(effective)
    validate_busy_limits(effective)
    atomic_write_json(path, merged)
    return merged


def parse_dotted_value(dotted: str, value: str) -> dict:
    import json
    if not dotted:
        raise AutoDispatchError("KEY_REQUIRED", "config set needs KEY VALUE")
    try:
        parsed = json.loads(value)
    except (ValueError, TypeError):
        parsed = value
    out: dict = {}
    cur = out
    parts = dotted.split(".")
    for part in parts[:-1]:
        cur[part] = {}
        cur = cur[part]
    cur[parts[-1]] = parsed
    return out
