"""Provider-neutral adapter types."""
from __future__ import annotations

from dataclasses import dataclass, field

FORBIDDEN_ARGS = (
    "--bare", "--dangerously-skip-permissions", "--allow-dangerously-skip-permissions",
    "--fallback-model", "bypassPermissions", "--no-session-persistence", "--fork-session",
)


@dataclass
class LaunchSpec:
    exe: list
    cwd: str
    model: str
    effort: str
    resume_session_id: str | None = None
    new_session_id: str | None = None
    settings_path: str | None = None
    mcp_config_path: str | None = None
    append_system_prompt: str | None = None
    add_dirs: list = field(default_factory=list)
    tools: list = field(default_factory=list)
    allowed_tools: list = field(default_factory=list)
    allowed_mcp_servers: list = field(default_factory=list)
    permission_mode: str = "acceptEdits"
    restricted: bool = True
    mode: str | None = None
    sandbox: bool = False
    json_schema_path: str | None = None
    stream_args: list = field(default_factory=list)
    extra_args: list = field(default_factory=list)


@dataclass
class TurnResult:
    success: bool
    detail: str | None                 # provider subtype/status
    is_error: bool
    text: str | None
    permission_denials: list = field(default_factory=list)
    error_kind: str | None = None      # quota | model | execution | max_turns | result_error
    models_seen: list = field(default_factory=list)
    raw_usage: dict | None = None
    meta: dict = field(default_factory=dict)


@dataclass
class ParsedEvent:
    kind: str
    subtype: str | None = None
    raw: dict | None = None
    session_id: str | None = None
    uuid: str | None = None
    model: str | None = None
    is_init: bool = False
    init_info: dict | None = None
    is_result: bool = False
    result: TurnResult | None = None
    is_ack: bool = False
    quota: list = field(default_factory=list)
    quota_rejected: bool = False
    activity: str | None = None
    denial: dict | None = None
    overage: bool = False
    malformed: bool = False
    error_text: str | None = None
    fatal_gate: str | None = None


class AdapterError(Exception):
    pass


def check_forbidden(argv: list[str]) -> None:
    for arg in argv:
        for bad in FORBIDDEN_ARGS:
            if arg == bad or arg.startswith(bad + "="):
                raise AdapterError(f"forbidden argument in worker argv: {bad}")
        if arg == "bypassPermissions":
            raise AdapterError("forbidden permission mode bypassPermissions")
