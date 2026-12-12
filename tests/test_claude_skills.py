"""Offline Claude plugin-skill inheritance and worker session contracts."""
import json
import os
from pathlib import Path

import pytest

from autodispatch.adapters import claude
from autodispatch.adapters.base import AdapterError
from autodispatch.config import CLAUDE_MODEL, write_user_config
from test_role_flow import Harness
from test_thin import delegate


MODEL_SETTINGS = {
    "switchModelsOnFlag": False,
    "fallbackModel": [],
    "availableModels": [CLAUDE_MODEL],
}
PLUGIN = "frontend-design@claude-plugins-official"


def test_no_user_settings_path_keeps_existing_isolated_payload(monkeypatch):
    def unexpected_read(*args, **kwargs):
        raise AssertionError("No user settings should be read without an explicit path")

    monkeypatch.setattr(Path, "read_text", unexpected_read)
    assert claude.settings_payload(CLAUDE_MODEL) == MODEL_SETTINGS


def test_only_plugin_switches_are_inherited_and_false_is_preserved(tmp_path):
    settings = tmp_path / "settings.json"
    plugins = {PLUGIN: True, "disabled-plugin@fixture": False}
    original = json.dumps({
        "enabledPlugins": plugins,
        "model": "unrequested-model",
        "availableModels": ["unrequested-model"],
        "fallbackModel": ["unrequested-fallback"],
        "switchModelsOnFlag": True,
        "env": {"ANTHROPIC_API_KEY": "fixture"},
        "permissions": {"allow": ["Bash(*)"]},
        "hooks": {"SessionStart": [{"command": "unrequested-command"}]},
        "disableAllHooks": False,
        "mcpServers": {"fixture": {"command": "unrequested-command"}},
    })
    settings.write_text(original, encoding="utf-8")
    assert claude.settings_payload(CLAUDE_MODEL, user_settings_path=str(settings)) == {
        **MODEL_SETTINGS, "enabledPlugins": plugins, "disableAllHooks": True,
    }
    assert settings.read_text(encoding="utf-8") == original


@pytest.mark.parametrize("contents", [None, "{}", '{"enabledPlugins": {}}'])
def test_missing_settings_or_plugin_map_is_empty(tmp_path, contents):
    settings = tmp_path / "settings.json"
    if contents is not None:
        settings.write_text(contents, encoding="utf-8")
    assert claude.settings_payload(CLAUDE_MODEL, user_settings_path=str(settings)) == {
        **MODEL_SETTINGS, "enabledPlugins": {}, "disableAllHooks": True,
    }
    if contents is None:
        assert not settings.exists()


@pytest.mark.parametrize("contents", [
    "{", "[]", "null",
    '{"enabledPlugins": null}',
    '{"enabledPlugins": []}',
    '{"enabledPlugins": "frontend-design"}',
    '{"enabledPlugins": {"": true}}',
    '{"enabledPlugins": {"   ": true}}',
    '{"enabledPlugins": {"frontend-design": 1}}',
    '{"enabledPlugins": {"frontend-design": "true"}}',
    '{"enabledPlugins": {"frontend-design": {"enabled": true}}}',
])
def test_malformed_user_settings_are_rejected(tmp_path, contents):
    settings = tmp_path / "settings.json"
    settings.write_text(contents, encoding="utf-8")
    with pytest.raises(AdapterError):
        claude.settings_payload(CLAUDE_MODEL, user_settings_path=str(settings))


def test_unreadable_settings_are_rejected(tmp_path):
    settings = tmp_path / "settings.json"
    settings.mkdir()
    with pytest.raises(AdapterError):
        claude.settings_payload(CLAUDE_MODEL, user_settings_path=str(settings))


@pytest.fixture
def h(tmp_path):
    harness = Harness(tmp_path)
    try:
        yield harness
    finally:
        harness.close()


@pytest.mark.parametrize("mode", ["thin", "audited", "without_skill"])
def test_only_default_skill_enabled_worker_inherits_plugin_switches(h, mode):
    settings = Path(h.cfg.section("claude")["user_settings_path"])
    assert settings == h.root / "claude-settings.json"
    settings.write_text(json.dumps({"enabledPlugins": {PLUGIN: True}}), encoding="utf-8")
    if mode == "without_skill":
        tools = [tool for tool in h.cfg.section("claude")["delegate_tools"] if tool != "Skill"]
        write_user_config(h.state, {"claude": {"delegate_tools": tools}})
        h.seed_preflight("claude", None, "PASS")
    h.start_controller()
    if mode == "audited":
        h.create_draft_snapshot("VALUE = 2\\n")
    else:
        code, result = delegate(h, "code", "CMD:WRITE|app.py|VALUE = 2\\n")
        assert code == 0 and result["ok"] is True, result

    launches = h.launches()
    assert [row["provider"] for row in launches] == ["claude"]
    launch = launches[0]
    argv = launch["argv"]
    enabled_tools = set(argv[argv.index("--tools") + 1].split(","))
    allowed_tools = set(argv[argv.index("--allowedTools") + 1].split(","))
    assert ("Skill" in enabled_tools) == (mode == "thin")
    assert ("Skill" in allowed_tools) == (mode == "thin")
    expected = dict(MODEL_SETTINGS)
    if mode == "thin":
        expected.update(enabledPlugins={PLUGIN: True}, disableAllHooks=True)
    assert launch["settings"] == expected
    assert "--restricted" in argv and "--strict-mcp-config" in argv


def test_plugin_switch_change_restarts_worker_in_same_provider_conversation(h):
    settings = Path(h.cfg.section("claude")["user_settings_path"])
    settings.write_text(json.dumps({"enabledPlugins": {PLUGIN: True}}), encoding="utf-8")
    ctl = h.start_controller()
    code, first = delegate(h, "code", "CMD:WRITE|app.py|VALUE = 2\\n")
    assert code == 0 and first["ok"] is True, first
    session = first["session"]
    original = ctl._worker(session, "claude")
    h.wait_until(lambda: h.store.q1("SELECT state FROM workers WHERE worker_id=?",
                                   (original.worker_id,))["state"] == "IDLE")
    identity = h.store.q1("SELECT provider_session_id FROM sessions WHERE task_id=? AND role='claude'",
                         (session,))["provider_session_id"]
    assert identity

    settings.write_text(json.dumps({"enabledPlugins": {PLUGIN: False}}), encoding="utf-8")
    code, second = delegate(h, "code", "CMD:WRITE|app.py|VALUE = 3\\n", session)
    assert code == 0 and second["ok"] is True, second
    replacement = ctl._worker(session, "claude")
    assert replacement.worker_id != original.worker_id
    assert h.store.q1("SELECT state FROM workers WHERE worker_id=?", (original.worker_id,))["state"] == "DEAD"
    assert h.store.q1("SELECT provider_session_id FROM sessions WHERE task_id=? AND role='claude'",
                      (session,))["provider_session_id"] == identity
    launches = [row for row in h.launches() if row["provider"] == "claude"]
    assert len(launches) == 2
    assert launches[0]["settings"]["enabledPlugins"] == {PLUGIN: True}
    assert launches[1]["settings"]["enabledPlugins"] == {PLUGIN: False}
    argv = launches[1]["argv"]
    assert argv[argv.index("--resume") + 1] == identity


def test_default_delegation_enables_native_coding_tools_and_pins_subagent_model(h):
    h.start_controller()
    code, result = delegate(h, "code", "CMD:WRITE|app.py|VALUE = 2\\n")
    assert code == 0 and result["ok"] is True, result
    launch = next(row for row in h.launches() if row["provider"] == "claude")
    argv = launch["argv"]
    enabled = set(argv[argv.index("--tools") + 1].split(","))
    allowed = set(argv[argv.index("--allowedTools") + 1].split(","))
    for tool in ("Agent", "WebSearch", "WebFetch", "Skill", "Bash", "PowerShell"):
        assert tool in enabled
        assert tool in allowed
    assert "Task" in allowed
    assert launch["subagent_model_env"] == CLAUDE_MODEL
    assert launch["force_subagent_env"] == "1"
    assert launch["background_model_env"] is None  # WebSearch keeps the CLI's own choice


def test_only_claude_child_pins_subagents_and_drops_background_override(h, monkeypatch):
    inherited = {"ANTHROPIC_DEFAULT_HAIKU_MODEL": "parent-background",
                 "ANTHROPIC_SMALL_FAST_MODEL": "legacy-background",
                 "CLAUDE_CODE_SUBAGENT_MODEL": "parent-agent",
                 "CLAUDE_CODE_SUBAGENT_MODEL_FORCE": "0"}
    for key, val in inherited.items():
        monkeypatch.setenv(key, val)
    h.start_controller()
    code, first = delegate(h, "code", "CMD:WRITE|app.py|VALUE = 3\\n")
    assert code == 0 and first["ok"]
    code, second = delegate(h, "research", "Read only", first["session"])
    assert code == 0 and second["ok"]
    launches = {row["provider"]: row for row in h.launches()}
    for provider, expected in (("claude", (None, CLAUDE_MODEL, "1")),
                               ("agy", ("parent-background", "parent-agent", "0"))):
        row = launches[provider]
        assert row["legacy_background_env"] == (None if provider == "claude" else "legacy-background")
        assert (row["background_model_env"], row["subagent_model_env"], row["force_subagent_env"]) == expected
    assert all(os.environ[key] == val for key, val in inherited.items())


@pytest.mark.parametrize("search_model", ["claude-haiku-5-5", "claude-haiku-7-2"])
def test_web_search_model_is_reported_and_followup_keeps_the_session(h, search_model):
    h.start_controller()
    code, first = delegate(h, "code", f"CMD:WEB_SEARCH|{search_model}")
    assert code == 0 and first["ok"], first
    assert first["model"] == CLAUDE_MODEL
    assert first["web_search"] == {"models": [search_model], "requests": 1, "tool_calls": 1}
    usage = {row["model"]: row for row in h.store.q("SELECT * FROM usage_events")}
    assert set(usage) == {CLAUDE_MODEL, search_model}
    notes = " ".join(json.loads(usage[search_model]["notes"]))
    assert "WebSearch" in notes and "not the pinned model" not in notes

    # modelUsage still lists the earlier search; this turn did none.
    code, second = delegate(h, "code", "CMD:WRITE|app.py|VALUE = 6\\n", first["session"])
    assert code == 0 and second["ok"] and "web_search" not in second, second
    assert len(h.launches()) == 1


def test_foreign_model_in_search_usage_still_blocks_success_and_is_not_retried(h):
    h.start_controller()
    code, result = delegate(h, "code", "CMD:FOREIGN_SEARCH_USAGE")
    assert code != 0 and not result["ok"]
    assert result["gate"] == "FAIL_MODEL" and result["status"] == "OUTCOME_UNKNOWN"
    assert "claude-haiku-5-5" in result["error"]
    assert len(h.launches()) == 1


@pytest.mark.parametrize("configured,reported", [("Agent", "Task"), ("Task", "Agent")])
def test_init_accepts_explicit_native_delegation_alias(configured, reported):
    from autodispatch.adapters.base import LaunchSpec

    spec = LaunchSpec(exe=["claude"], cwd="C:/fixture", model=CLAUDE_MODEL,
                      effort="high", tools=["Read", configured])
    info = {"model": CLAUDE_MODEL, "apiKeySource": "none", "cwd": "C:/fixture",
            "permissionMode": "acceptEdits", "tools": ["Read", reported]}
    assert claude.check_init(info, spec, None, None) == []
    info["tools"].append("UnapprovedTool")
    assert "UNEXPECTED_TOOLS: UnapprovedTool" in claude.check_init(info, spec, None, None)


@pytest.mark.parametrize("reported", ["Agent", "Task"])
def test_init_rejects_native_delegation_when_not_enabled(reported):
    from autodispatch.adapters.base import LaunchSpec

    spec = LaunchSpec(exe=["claude"], cwd="C:/fixture", model=CLAUDE_MODEL,
                      effort="high", tools=["Read"])
    info = {"model": CLAUDE_MODEL, "apiKeySource": "none", "cwd": "C:/fixture",
            "permissionMode": "acceptEdits", "tools": ["Read", reported]}
    assert f"UNEXPECTED_TOOLS: {reported}" in claude.check_init(info, spec, None, None)


@pytest.mark.parametrize("configured,alias", [("Agent", "Task"), ("Task", "Agent")])
def test_allowed_tools_expands_native_delegation_alias_only_when_enabled(configured, alias):
    from autodispatch.adapters.base import LaunchSpec

    enabled_spec = LaunchSpec(
        exe=["claude"], cwd="C:/fixture", model=CLAUDE_MODEL, effort="high",
        tools=["Read", configured], allowed_tools=["Read", configured],
    )
    argv = claude.build_argv(enabled_spec)
    assert argv[argv.index("--tools") + 1].split(",") == ["Read", configured]
    assert argv[argv.index("--allowedTools") + 1].split(",") == ["Read", configured, alias]

    disabled_spec = LaunchSpec(
        exe=["claude"], cwd="C:/fixture", model=CLAUDE_MODEL, effort="high",
        tools=["Read", "Write"], allowed_tools=["Read", "Write"],
    )
    argv_disabled = claude.build_argv(disabled_spec)
    assert argv_disabled[argv_disabled.index("--allowedTools") + 1].split(",") == ["Read", "Write"]


def test_allowlisted_delegate_mcp_servers_are_strictly_scoped_and_restart_on_change(h):
    from autodispatch.adapters.base import LaunchSpec
    from autodispatch.config import validate_delegate_mcp_servers
    from autodispatch.util import AutoDispatchError

    for bad in (
        ["not-a-dict"],
        {"": {"command": "x"}},
        {"bad name": {"command": "x"}},
        {"nexus": {"command": "x"}},
        {"context7": {}},
        {"context7": "not-an-object"},
    ):
        with pytest.raises(AutoDispatchError) as exc:
            validate_delegate_mcp_servers(bad)
        assert exc.value.code == "CONFIG_INVALID"

    spec = LaunchSpec(
        exe=["claude"], cwd="C:/fixture", model=CLAUDE_MODEL, effort="high",
        tools=["Read", "Agent"], allowed_mcp_servers=["context7"],
    )
    ok_init = {
        "model": CLAUDE_MODEL, "apiKeySource": "none", "permissionMode": "acceptEdits",
        "cwd": "C:/fixture", "tools": ["Read", "Agent", "mcp__context7__resolve-library-id"],
    }
    assert claude.check_init(ok_init, spec, None, None) == []
    bad_init = dict(ok_init, tools=["Read", "mcp__unlisted__exec"])
    problems = claude.check_init(bad_init, spec, None, None)
    assert any("UNEXPECTED_TOOLS: mcp__unlisted__exec" in p for p in problems)

    mcp_cfg = {"context7": {"command": "npx", "args": ["-y", "context7-fixture"]}}
    write_user_config(h.state, {"claude": {"delegate_mcp_servers": mcp_cfg}})
    h.seed_preflight("claude", None, "PASS")
    ctl = h.start_controller()
    code, first = delegate(h, "code", "CMD:WRITE|app.py|VALUE = 4\\n")
    assert code == 0 and first["ok"] is True, first
    session = first["session"]
    first_worker = ctl._worker(session, "claude")
    h.wait_until(lambda: h.store.q1("SELECT state FROM workers WHERE worker_id=?",
                                   (first_worker.worker_id,))["state"] == "IDLE")

    launch1 = h.launches()[-1]
    argv1 = launch1["argv"]
    assert "--strict-mcp-config" in argv1
    mcp_file = Path(argv1[argv1.index("--mcp-config") + 1])
    assert json.loads(mcp_file.read_text(encoding="utf-8")) == {"mcpServers": mcp_cfg}
    allowed1 = argv1[argv1.index("--allowedTools") + 1].split(",")
    assert "mcp__context7__*" in allowed1

    # Clearing allowlist restarts the worker cleanly in the same resumed conversation.
    write_user_config(h.state, {"claude": {"delegate_mcp_servers": {}}})
    h.seed_preflight("claude", None, "PASS")
    code, second = delegate(h, "code", "CMD:WRITE|app.py|VALUE = 5\\n", session)
    assert code == 0 and second["ok"] is True, second
    launch2 = h.launches()[-1]
    argv2 = launch2["argv"]
    assert "--resume" in argv2
    mcp_file2 = Path(argv2[argv2.index("--mcp-config") + 1])
    assert json.loads(mcp_file2.read_text(encoding="utf-8")) == {"mcpServers": {}}
    assert "mcp__context7__*" not in argv2[argv2.index("--allowedTools") + 1].split(",")
