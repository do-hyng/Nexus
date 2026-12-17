"""Offline thin-delegation contracts using the real CLI/controller and fake providers.

Only provider executables are replaced by the existing role-flow harness. No live
Claude/Gemini calls, snapshot workflow, or new test runner is involved.
"""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from autodispatch import gitops, installer, preflight, prompts, tasks, thin
from autodispatch.config import Config, write_user_config
from autodispatch.controller import Controller
from autodispatch.store import open_store
from autodispatch.util import AutoDispatchError, canonical_json, new_id, now
from test_role_flow import Harness


@pytest.fixture
def h(tmp_path: Path):
    harness = Harness(tmp_path)
    try:
        yield harness
    finally:
        harness.close()


def message_file(h: Harness, text: str) -> str:
    path = h.root / f"{new_id('message')}.txt"
    path.write_text(text, encoding="utf-8")
    return str(path)


def delegate(h: Harness, kind: str, text: str, session: str | None = None, *,
             include_response: bool = False, context_files: list[str] | None = None,
             context_only: bool = False):
    target = ["--session", session] if session else ["--project", str(h.repo)]
    extra = ["--include-response"] if include_response else []
    for path in context_files or []:
        extra.extend(("--context-file", path))
    if context_only:
        extra.append("--context-only")
    return h.run_cli("delegate", kind, *target, "--message-file", message_file(h, text), *extra)


@pytest.mark.parametrize("terminal,encoding", [(False, "utf-8"), (False, "ascii"), (True, "utf-8")])
def test_delegate_json_is_lossless_and_interactive_output_stays_readable(monkeypatch, terminal, encoding):
    from autodispatch import cli
    payload = {"ok": False, "gate": "PASS_WITH_DENIALS", "checks": {"reason": "줄 1 \n  줄 2!"},
               "denials": ["read refused 🔒"], "details": {"applied_files": ["경로/a.md"]}}
    class Sink(io.StringIO):
        def isatty(self):
            return terminal

        def write(self, text):
            text.encode(encoding)
            return super().write(text)

    sink = Sink()
    monkeypatch.setattr(sys, "stdout", sink)
    monkeypatch.setattr(cli, "cmd_delegate", lambda args: payload)
    code = cli.main(["delegate", "code", "--project", ".", "--message-file", "unused"])
    assert code == 1
    output = sink.getvalue()
    assert json.loads(output) == payload
    if terminal:
        assert '\n  "gate": ' in output
    else:
        assert output == json.dumps(payload, ensure_ascii=encoding == "ascii", separators=(",", ":")) + "\n"


def test_compact_output_does_not_change_other_commands(monkeypatch):
    from autodispatch import cli
    sink = io.StringIO()
    monkeypatch.setattr(sys, "stdout", sink)
    cli.emit({"ok": True, "items": [1, 2]})
    assert '\n  "items": [' in sink.getvalue()


def test_piped_utf8_addition_stays_in_session_and_is_sent_once(h, monkeypatch):
    h.start_controller()
    code, first = delegate(h, "code", "CMD:WRITE|app.py|VALUE = 2\\n")
    assert code == 0 and first["ok"]
    text = "  추가 요청 🌱\r\nKeep $HOME, backticks \x60, ! and % literal.\r\n  \t"
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(text.encode("utf-8-sig"))))
    code, second = h.run_cli("delegate", "code", "--session", first["session"], "--message-file", "-")
    assert code == 0 and second["session"] == first["session"]
    turn = h.store.q1("SELECT message_path FROM turns WHERE turn_id=?", (second["turn_id"],))
    sent = Path(turn["message_path"]).with_suffix(".sent.txt").read_bytes().decode("utf-8")
    assert sent.endswith("\n\n" + text) and sent.count(text) == 1 and "CMD:WRITE" not in sent


@pytest.mark.parametrize("input_bytes,code", [
    (b"", "MESSAGE_REQUIRED"), (b"  ", "MESSAGE_REQUIRED"), (b"\xff", "MESSAGE_ENCODING"),
    (b"x\x00y", "MESSAGE_REQUIRED"), (None, "MESSAGE_REQUIRED"),
])
def test_pipe_fails_before_provider_startup(monkeypatch, input_bytes, code):
    from autodispatch import cli
    stream = io.TextIOWrapper(io.BytesIO(input_bytes)) if input_bytes is not None else None
    monkeypatch.setattr(sys, "stdin", stream)
    with pytest.raises(AutoDispatchError) as exc:
        cli._delegate_message(SimpleNamespace(message_file="-"))
    assert exc.value.code == code


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16"])
def test_file_addition_preserves_newlines_once_in_current_session(h, encoding):
    h.start_controller()
    code, first = delegate(h, "code", "CMD:WRITE|app.py|VALUE = 2\\n")
    assert code == 0 and first["ok"]
    body = "  추가 요청 🔎\r\n\t$HOME, !, % and 'quotes'   \n\n"
    request = h.root / "요청 내용 !.txt"
    original = body.encode(encoding)
    request.write_bytes(original)
    code, second = h.run_cli("delegate", "code", "--session", first["session"], "--message-file", str(request))
    assert code == 0 and second["session"] == first["session"]
    turn = h.store.q1("SELECT message_path FROM turns WHERE turn_id=?", (second["turn_id"],))
    sent = Path(turn["message_path"]).with_suffix(".sent.txt").read_bytes().decode("utf-8")
    assert sent.endswith("\n\n" + body) and sent.count(body) == 1
    assert "CMD:WRITE" not in sent and request.read_bytes() == original


@pytest.mark.parametrize("raw,code", [
    (None, "MESSAGE_FILE_UNREADABLE"), (b"\xff", "MESSAGE_ENCODING"),
    (b"\x00x", "MESSAGE_REQUIRED"), (b"  ", "MESSAGE_REQUIRED"),
    (b"oversize", "INPUT_TOO_LARGE"),
], ids=["missing", "encoding", "nul", "blank", "oversize"])
def test_file_rejected_before_creating_session(tmp_path, monkeypatch, raw, code):
    from autodispatch import cli
    request = tmp_path / "request.txt"
    if raw == b"oversize":
        with request.open("wb") as output:
            output.truncate(4 * 1024 * 1024 + 1)
    elif raw is not None:
        request.write_bytes(raw)
    monkeypatch.setattr(cli, "_ctx", lambda *a, **kw: pytest.fail("opened a session"))
    with pytest.raises(AutoDispatchError) as exc:
        cli.cmd_delegate(SimpleNamespace(message_file=str(request)))
    assert exc.value.code == code


def test_text_file_limit_stops_reading_after_one_excess_byte(monkeypatch, tmp_path):
    from autodispatch.util import read_text_file
    class RecordingReader(io.BytesIO):
        def read(self, size=-1):
            assert size == 5
            return super().read(size)

    monkeypatch.setattr(Path, "open", lambda *a, **kw: RecordingReader(b"123456789"))
    with pytest.raises(AutoDispatchError) as exc:
        read_text_file(tmp_path / "large.txt", max_bytes=4)
    assert exc.value.code == "INPUT_TOO_LARGE"


def count(h: Harness, table: str) -> int:
    return h.store.q1(f"SELECT COUNT(*) AS n FROM {table}")["n"]


@pytest.mark.parametrize("mode", ["thin", "audited"])
def test_command_tools_are_enabled_only_for_default_delegation(h: Harness, mode):
    h.start_controller()
    if mode == "thin":
        code, result = delegate(h, "code", "CMD:WRITE|app.py|VALUE = 2\\n")
        assert code == 0 and result["ok"], result
        turn = h.store.q1("SELECT message_path FROM turns WHERE turn_id=?", (result["turn_id"],))
        sent = Path(turn["message_path"]).with_suffix(".sent.txt").read_text(encoding="utf-8")
        assert ".nexus-check-" not in sent and prompts.POWERSHELL_TEST_TAIL in sent
        assert "Write/Edit" in prompts.THIN_CLAUDE_SYSTEM and "skip dependent" in prompts.THIN_CLAUDE_SYSTEM
        assert not list(h.repo.glob(".nexus-check-*"))
    else:
        h.create_draft_snapshot("VALUE = 2\\n")
    argv = next(row["argv"] for row in h.launches() if row["provider"] == "claude")
    enabled = set(argv[argv.index("--tools") + 1].split(","))
    allowed = set(argv[argv.index("--allowedTools") + 1].split(","))
    assert {"Read", "Write", "Edit", "Glob", "Grep"} <= enabled
    assert ({"Bash", "PowerShell"} <= enabled) == (mode == "thin")
    assert ({"Bash", "PowerShell"} <= allowed) == (mode == "thin")
    assert "--restricted" in argv and "--strict-mcp-config" in argv
    assert argv[argv.index("--permission-mode") + 1] == "acceptEdits"
    assert argv[argv.index("--permission-prompts") + 1] == "none"
    if mode == "thin":
        mcp = Path(argv[argv.index("--mcp-config") + 1])
        assert json.loads(mcp.read_text(encoding="utf-8")) == {"mcpServers": {}}


def test_code_prompt_never_invites_running_a_nonexistent_scratch_file(tmp_path):
    task = {"worktree": str(tmp_path)}
    literal = "  첫 요청\r\nKeep .nexus-check-user.ps1 unchanged.\n"
    tools = ["Write", "Read", "PowerShell", "Bash"]
    first = prompts.thin_claude_turn(task, literal, True, tools=tools)
    prefix, sep, request = first.partition("\n\n")
    assert sep and request == literal
    assert not re.search(r"\.(?:ps1|sh)\b", prefix)
    assert len(prefix.encode()) < len(str(tmp_path).encode()) + 420
    assert prompts.thin_claude_turn(task, literal, False, tools=tools).partition("\n\n")[2] == literal
    assert not list(tmp_path.iterdir())


def test_claude_checks_require_write_and_respect_shell_selection_and_collisions(tmp_path):
    task = {"worktree": str(tmp_path)}

    def render(*tools):
        return prompts.thin_claude_turn(task, "Implement", True, tools=list(tools))

    assert "successful Write" not in render("Bash", "PowerShell")
    assert "successful Write" not in render("Write")
    assert prompts.POWERSHELL_TEST_TAIL not in render("Write", "Bash")
    assert "successful Write" in render("Write", "PowerShell")
    other = tmp_path / ".nexus-check-fixed.sh"
    other.write_text("# user file\n", encoding="utf-8")
    assert ".nexus-check-" not in render("Write", "Bash", "PowerShell")
    assert other.read_text(encoding="utf-8") == "# user file\n"
    assert list(tmp_path.iterdir()) == [other]


def test_bash_check_template_keeps_the_real_pipeline_status_and_full_log(tmp_path):
    exe = shutil.which("bash")
    if os.name == "nt":
        exe = Path(shutil.which("git")).parents[1] / "bin" / "bash.exe"
    task = {"worktree": str(tmp_path)}
    body = "Check locally"
    first = prompts.thin_claude_turn(task, body, True, tools=["Bash"])
    match = re.search(r"Bash: `([^`]+)`", first)
    assert match and "<command>" in match[1]
    assert "pipefail" in match[1] and "exit" in match[1]
    assert match[1] not in prompts.thin_claude_turn(task, body, False, tools=["Bash"])
    assert match[1] not in prompts.thin_claude_turn(task, body, True, tools=["PowerShell"])
    if not exe or not Path(exe).is_file():
        return
    for code in (7, 0):
        script = match[1].replace("<command>", f"(printf '%s\\n' {{1..100}}; exit {code}) | tee full.log | tail -4")
        proc = subprocess.run([exe, "--noprofile", "--norc", "-c", script], capture_output=True,
                              cwd=tmp_path, timeout=30)
        assert proc.returncode == code, proc
        assert proc.stdout.splitlines() == [b"97", b"98", b"99", b"100"]
        assert len((tmp_path / "full.log").read_bytes().splitlines()) == 100


def test_guarded_scratch_commands_run_only_nonempty_files(tmp_path):
    workspace = tmp_path / "한글 project"
    workspace.mkdir()
    # Guards are reference examples, never unsolicited jobs in the author's prompt.
    root = Path(installer.detect_source_layout()["skill_src"])
    docs = (root / "references/commands.md").read_text(encoding="utf-8")
    examples = docs.split("## Guarded scratch scripts", 1)[1].split("\n## ", 1)[0]
    bash, powershell = re.findall(r"```(?:bash|powershell)\n(.*?)\n```", examples.replace("<id>", "a0123456789b"), re.S)
    shells = []
    if os.name == "nt":
        git_bash = Path(shutil.which("git")).parents[1] / "bin" / "bash.exe"
        if git_bash.is_file():
            shells.append(([str(git_bash), "--noprofile", "--norc", "-c"], bash, "echo verified"))
    elif shutil.which("bash"):
        shells.append((["bash", "--noprofile", "--norc", "-c"], bash, "echo verified"))
    for exe in ("powershell.exe", "pwsh"):
        if shutil.which(exe):
            flags = ["-ExecutionPolicy", "Bypass"] if os.name == "nt" else []
            shells.append(([exe, "-NoProfile", "-NonInteractive", *flags, "-Command"], powershell,
                           "Write-Output verified"))
    assert shells
    for argv, command, output in shells:
        match = re.search(r"\./\.nexus-check-[0-9a-f]{12}\.(?:sh|ps1)", command)
        assert match and len(command) < 512
        script = workspace / match.group()
        assert script.parent == workspace

        def run(argv=argv, command=command):
            return subprocess.run([*argv, command], cwd=workspace, capture_output=True, timeout=30)

        assert run().returncode != 0  # missing after a denied write
        script.mkdir()
        assert run().returncode != 0
        script.rmdir()
        script.touch()
        assert run().returncode != 0
        script.write_bytes(b"exit 7\n")
        assert run().returncode != 0
        script.write_bytes(b"#" + b"x" * 40000 + b"\n" + output.encode() + b"\n")
        result = run()
        assert result.returncode == 0 and result.stdout.strip() == b"verified", result
        script.unlink()


@pytest.mark.parametrize("shell", ["powershell.exe", "pwsh"])
@pytest.mark.parametrize("command,initial,ok", [
    ("Get-FileHash -LiteralPath 'one.js','two.js'", 7, True),
    ("Get-FileHash -LiteralPath 'missing.js'", 0, False),
    ("Get-FileHash -LiteralPath 'one.js','missing.js'", 0, False),
    ("Get-FileHash -Algorithm SHA256 one.js two.js", 0, False),
    ("Write-Error 'incomplete check'", 0, False),
])
def test_powershell_tail_never_inherits_an_unrelated_native_status(tmp_path, shell, command, initial, ok):
    if not shutil.which(shell):
        pytest.skip(f"pwsh or Windows PowerShell unavailable for this edition ({shell})")
    for name in ("one.js", "two.js"):
        (tmp_path / name).write_bytes(b"// example")
    # Discover this child's standard modules, even when launched by another edition.
    env = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}
    script = f"$LASTEXITCODE={initial}; " + prompts.POWERSHELL_TEST_TAIL.replace("<command>", command)
    proc = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-Command", script],
                          cwd=tmp_path, env=env, capture_output=True, timeout=30)
    assert (proc.returncode == 0) is ok, proc
    if ok:
        assert proc.stdout.count(b"SHA256") == 2


def test_native_powershell_check_tail_keeps_the_real_exit(tmp_path):
    # Exercise the exact template sent to the provider, including a failing
    # executable whose output exceeds an early selector's buffer.
    tail = prompts.POWERSHELL_TEST_TAIL
    task = {"worktree": str(tmp_path)}
    assert tail in prompts.thin_claude_turn(task, "Build", True, tools=["PowerShell"])
    assert tail not in prompts.thin_claude_turn(task, "Build", True, tools=["Bash"])
    skill = Path(installer.detect_source_layout()["skill_src"])
    assert tail in (skill / "SKILL.md").read_text(encoding="utf-8")
    binary = sys.executable.replace("'", "''")
    for shell in ("powershell.exe", "pwsh"):
        if not shutil.which(shell):
            continue
        def run(command, prefix=""):
            script = prefix + tail.replace("<command>", command)
            return subprocess.run([shell, "-NoProfile", "-NonInteractive", "-Command", script],
                                  cwd=tmp_path, capture_output=True, timeout=30)

        for code in (0, 7):
            proc = run(f"& '{binary}' -c 'import sys; print(*range(300), sep=chr(10)); sys.exit({code})'")
            assert proc.returncode == code, proc
            assert proc.stdout.splitlines() == [str(i).encode() for i in range(270, 300)]
        # Neither a stale success nor stderr from an otherwise successful
        # native tool can substitute for the command's actual outcome.
        assert run("& './missing-check.exe'", f"& '{binary}' -c 'pass'; ").returncode != 0
        assert run(f"& '{binary}' -c 'import sys; sys.stderr.write(str(42))'").returncode == 0


def test_delegate_tool_permission_change_restarts_worker_in_same_conversation(h: Harness):
    ctl = h.start_controller()
    code, first = delegate(h, "code", "CMD:WRITE|app.py|VALUE = 2\\n")
    assert code == 0 and first["ok"], first
    session = first["session"]
    original_worker = ctl._worker(session, "claude")
    original_session = h.store.q1(
        "SELECT provider_session_id FROM sessions WHERE task_id=? AND role='claude'", (session,))
    file_tools = ["Read", "Write", "Edit", "Glob", "Grep"]
    write_user_config(h.state, {"claude": {"delegate_tools": file_tools}})
    h.seed_preflight("claude", None, "PASS")

    code, second = delegate(h, "code", "CMD:WRITE|app.py|VALUE = 3\\n", session)
    assert code == 0 and second["ok"], second
    replacement = ctl._worker(session, "claude")
    assert replacement.worker_id != original_worker.worker_id
    assert h.store.q1("SELECT state FROM workers WHERE worker_id=?",
                      (original_worker.worker_id,))["state"] == "DEAD"
    assert h.store.q1("SELECT provider_session_id FROM sessions WHERE task_id=? AND role='claude'",
                      (session,)) == original_session
    argv = [row["argv"] for row in h.launches() if row["provider"] == "claude"][-1]
    assert "--resume" in argv
    assert argv[argv.index("--tools") + 1].split(",") == file_tools
    assert argv[argv.index("--allowedTools") + 1].split(",") == file_tools


def test_worker_tool_hash_is_scoped_to_the_selected_mode(h: Harness):
    ctl = Controller(h.state, h.cfg)
    try:
        def plan(mode):
            return ctl._worker_plan({"mode": mode, "shared_dir": str(h.root / "shared")},
                                    "claude", str(h.repo))

        audited = plan("audited")
        default = plan("thin")
        h.cfg.data["claude"]["delegate_tools"] = ["Read", "Write", "Edit", "Glob", "Grep", "Bash"]
        assert plan("audited")["config_hash"] == audited["config_hash"]
        assert plan("thin")["config_hash"] != default["config_hash"]
        default = plan("thin")
        h.cfg.data["claude"]["tools"] = ["Read", "Write", "Edit"]
        assert plan("thin")["config_hash"] == default["config_hash"]
        assert plan("audited")["config_hash"] != audited["config_hash"]
        h.cfg.data["claude"]["delegate_tools"] = "Bash"
        with pytest.raises(AutoDispatchError) as exc:
            plan("thin")
        assert exc.value.code == "CONFIG_INVALID"
    finally:
        ctl.store.close()


def test_cli_code_continuation_and_final_record_preserve_dirty_workspace(h: Harness):
    # Existing tracked, staged, untracked and protected files belong to the user.
    (h.repo / "README.md").write_text("# User draft\n", encoding="utf-8")
    gitops.git(["add", "README.md"], h.repo)
    staged_before = gitops.git(["diff", "--cached", "--binary"], h.repo)
    (h.repo / "notes.txt").write_text("keep me\n", encoding="utf-8")
    (h.repo / ".env").write_text("LOCAL_ONLY=preserve\n", encoding="utf-8")
    (h.repo / "app.py").write_text("VALUE = 7\n", encoding="utf-8")
    h.start_controller()
    owner_before = h.store.owner()

    exit_code, first = delegate(h, "code", "CMD:WRITE|app.py|VALUE = 8\\n")
    assert exit_code == 0 and first["ok"] is True, first
    session = first["session"]
    task = h.store.task(session)
    assert task["mode"] == "thin"
    assert tasks.workspace_key(task["worktree"]) == tasks.workspace_key(str(h.repo))
    assert first["model"] == "claude-opus-5-5" and first["effort"] == "high"
    assert set(first["changed_files"]) == {"app.py"}
    assert first["changed_files_count"] == 1 and first["changed_files_truncated"] is False
    assert "response" not in first and first["response_included"] is False
    assert "--from-git-diff --diff-summary" in first["next"] and "--diff-path" not in first["next"]
    assert Path(first["evidence_path"]).is_file()
    first_worker = h.store.q1("SELECT * FROM workers WHERE worker_id=(SELECT worker_id FROM turns WHERE turn_id=?)",
                             (first["turn_id"],))
    first_session = h.store.q1("SELECT * FROM sessions WHERE task_id=? AND role='claude'", (session,))

    exit_code, second = delegate(h, "code", "CMD:WRITE|tests/test_app.py|assert True\\n", session)
    assert exit_code == 0 and second["ok"] is True, second
    assert second["session"] == session
    assert set(second["changed_files"]) == {"tests/test_app.py"}
    second_worker = h.store.q1("SELECT * FROM workers WHERE worker_id=(SELECT worker_id FROM turns WHERE turn_id=?)",
                              (second["turn_id"],))
    second_session = h.store.q1("SELECT * FROM sessions WHERE task_id=? AND role='claude'", (session,))
    assert second_worker["worker_id"] == first_worker["worker_id"]
    assert second_worker["pid"] == first_worker["pid"]
    assert second_session["provider_session_id"] == first_session["provider_session_id"]
    assert second_session["starts"] == 1 and second_session["resumes"] == 0

    # A new request can interrupt Codex's post-handoff review. Continue the
    # existing author on current files without losing an intervening repair.
    (h.repo / "app.py").write_text("VALUE = 9\n", encoding="utf-8")
    exit_code, third = delegate(h, "code", "CMD:WRITE|feature.py|ENABLED = True\\n", session)
    assert exit_code == 0 and third["ok"] is True, third
    assert third["session"] == session
    assert set(third["changed_files"]) == {"feature.py"}
    third_worker = h.store.q1("SELECT * FROM workers WHERE worker_id=(SELECT worker_id FROM turns WHERE turn_id=?)",
                             (third["turn_id"],))
    third_session = h.store.q1("SELECT * FROM sessions WHERE task_id=? AND role='claude'", (session,))
    assert third_worker["worker_id"] == first_worker["worker_id"]
    assert third_worker["pid"] == first_worker["pid"]
    assert third_session["provider_session_id"] == first_session["provider_session_id"]
    assert third_session["starts"] == 1 and third_session["resumes"] == 0
    assert (h.repo / "app.py").read_text(encoding="utf-8") == "VALUE = 9\n"
    assert (h.repo / "tests/test_app.py").read_text(encoding="utf-8") == "assert True\n"
    assert (h.repo / "feature.py").read_text(encoding="utf-8") == "ENABLED = True\n"

    workspace_before_record = gitops.worktree_fingerprint(h.repo)
    exit_code, record = delegate(h, "record", "CMD:DOCS|README.md|# Proposed final record\\n", session)
    assert exit_code == 0 and record["ok"] is True, record
    assert record["session"] == session and record["provider"] == "agy"
    assert record["model"] == "gemini-4-neon-xhigh" and record["effort"] == "xhigh"
    assert "response" not in record
    assert "Proposed final record" in Path(record["result_text_path"]).read_text(encoding="utf-8")
    assert Path(record["result_path"]).is_file()
    assert gitops.worktree_fingerprint(h.repo) == workspace_before_record
    assert (h.repo / "README.md").read_text(encoding="utf-8") == "# User draft\n"
    assert (h.repo / "notes.txt").read_text(encoding="utf-8") == "keep me\n"
    assert (h.repo / ".env").read_text(encoding="utf-8") == "LOCAL_ONLY=preserve\n"
    assert gitops.git(["diff", "--cached", "--binary"], h.repo) == staged_before
    assert gitops.head_sha(h.repo) == h.base_sha
    assert h.store.owner() == owner_before  # a thin waiter must not take over an audited owner
    assert [x["provider"] for x in h.launches()] == ["claude", "agy"]
    for table in ("snapshots", "reviews", "verifications", "decisions"):
        assert count(h, table) == 0
    assert h.store.q1("SELECT 1 FROM commands WHERE kind!='turn'") is None


def test_record_format_refreshes_only_when_mode_changes(h: Harness):
    h.start_controller()
    project = ["--project", str(h.repo)]
    proof = []
    for structured in (False, False, True, True, False):
        mode = ["--structured"] if structured else []
        code, receipt = h.run_cli("delegate", "record", *project, *mode,
                                  "--message-file", message_file(h, "CMD:DOCS|README.md|Verified update\\n"))
        assert code == 0 and receipt["ok"] and receipt["structured"] == structured
        if proof:
            assert receipt["session"] == project[1]
        project = ["--session", receipt["session"]]
        row = h.store.q1("SELECT message_path FROM turns WHERE turn_id=?", (receipt["turn_id"],))
        text = Path(row["message_path"]).with_suffix(".sent.txt").read_text(encoding="utf-8")
        proof.append((text.count(prompts.THIN_GEMINI_SYSTEM), "schema-validated JSON" in text,
                      "emit ONE ```json block" in text))
    assert proof == [
        (1, False, True), (0, False, False), (0, True, False), (0, False, False), (0, False, True),
    ]


def test_cli_record_only_returns_text_without_launching_claude(h: Harness):
    before = gitops.worktree_fingerprint(h.repo)
    h.start_controller()
    exit_code, result = delegate(h, "record", "CMD:DOCS|docs/change-log.md|Verified facts only\\n",
                                 include_response=True)
    assert exit_code == 0 and result["ok"] is True, result
    assert "Verified facts only" in result["response"]
    assert result["response_included"] is True and result["response_truncated"] is False
    assert result["response_chars"] == len(result["response"])
    assert gitops.worktree_fingerprint(h.repo) == before
    assert not (h.repo / "docs" / "change-log.md").exists()
    assert [x["provider"] for x in h.launches()] == ["agy"]
    assert count(h, "snapshots") == count(h, "reviews") == count(h, "decisions") == 0


@pytest.mark.parametrize("kind,message,expected_status", [
    ("code", "CMD:FAIL_RESULT", "FAILED"),
    ("record", "CMD:DENY_TOOL", "COMPLETED"),
])
def test_cli_provider_failure_or_denial_is_not_success(h: Harness, kind, message, expected_status):
    h.start_controller()
    exit_code, result = delegate(h, kind, message)
    assert exit_code != 0 and result["ok"] is False, result
    assert result["status"] == expected_status
    if kind == "record":
        assert result["gate"] == "PASS_WITH_DENIALS"
        assert result["denials_count"] > 0 and result["denials"]
    else:
        assert "delegate code" not in result["next"] and "Inspect" in result["next"]
    assert "response" not in result
    assert count(h, "turns") == 1 and len(h.launches()) == 1


def receipt_fixture(h: Harness, *, role="claude", status="COMPLETED", gate="PASS", error=None,
                    text="Provider proposal", post=None, outcome=None):
    task = thin.create_session(h.ctx, str(h.repo), "receipt contract")
    turn_id = h.inject_turn(task["task_id"], role, "code" if role == "claude" else "record", status)
    directory = h.ctx.task_dir(task["task_id"]) / "turns"
    text_path = directory / f"{turn_id}.result.txt"
    evidence_path = directory / f"{turn_id}.result.json"
    text_path.write_text(text, encoding="utf-8")
    evidence = {"result_text_path": str(text_path), "model": "claude-opus-5-5" if role == "claude" else "gemini-4-neon-xhigh",
                "effort": "high" if role == "claude" else "xhigh", "post": post or {}, "outcome": outcome or {}}
    evidence_path.write_text(json.dumps(evidence), encoding="utf-8")
    h.store.update("turns", {"turn_id": turn_id}, {"gate": gate, "error": error, "result_path": str(evidence_path)})
    return turn_id, text_path, evidence_path


def test_capture_guidance_preserves_an_incoming_literal_and_no_new_permission(tmp_path):
    task = {"worktree": str(tmp_path)}
    body = "  원문\r\n\tSave a report outside this directory.\r\n"
    first = prompts.thin_claude_turn(task, body, True, tools=["Read", "PowerShell", "Write"])
    follow = prompts.thin_claude_turn(task, body, False)
    assert first.endswith("\n\n" + body) and follow.endswith("\n\n" + body)
    assert "Screenshots and scratch" in first and "under working_directory only" in first
    assert "external copies" in first and "Screenshots and scratch" not in follow
    assert "sibling output path" in (Path(installer.detect_source_layout()["skill_src"]) /
                                     "SKILL.md").read_text(encoding="utf-8")
    assert not list(tmp_path.iterdir())


def test_denied_frozen_record_stays_in_scope_and_needs_an_explicit_delta(h):
    h.start_controller()
    source = message_file(h, "2 passed")
    code, result = delegate(h, "record", "CMD:DENY_TOOL", context_only=True, context_files=[source])
    assert code != 0 and not result["ok"] and result["gate"] == "PASS_WITH_DENIALS"
    assert "--context-file" in result["next"] and "--context-only" in result["next"]
    assert "--apply" not in result["note"] and "--apply" not in result["next"]
    session = result["session"]
    code, refusal = h.run_cli("apply-record", "--turn", result["turn_id"], "--apply")
    assert code != 0 and refusal["error"] == "BAD_TURN"
    code, err = delegate(h, "record", "no new input", session, context_only=True)
    assert code != 0 and err["error"] == "CONTEXT_REQUIRED"
    assert count(h, "turns") == len(h.launches()) == 1
    delta = message_file(h, "1 additional check passed")
    code, follow = delegate(h, "record", "CMD:DOCS|docs/WORKLOG.md|Checked\\n", session,
                            context_only=True, context_files=[delta])
    assert code == 0 and follow["ok"] and follow["record_reader_path"] == result["record_reader_path"]
    assert len(h.launches()) == 1 and count(h, "turns") == 2
    for receipt in (result, follow):
        row = h.store.q1("SELECT message_path FROM turns WHERE turn_id=?", (receipt["turn_id"],))
        sent = Path(row["message_path"]).with_suffix(".sent.txt").read_text(encoding="utf-8")
        assert "files[].path" in sent and "Read-only native skills may help" not in sent
        assert '"schema":"nexus-record-context/1"' in sent
    assert "Read-only native skills" in prompts.thin_gemini_turn({"worktree": "."}, "text", True)


@pytest.mark.parametrize("text", ["", " \r\n\t"])
def test_blank_frozen_proposal_is_not_a_success_even_with_a_pass_gate(h, text):
    turn, _, evidence = receipt_fixture(h, role="gemini", text=text)
    h.store.update("turns", {"turn_id": turn}, {"context_json": json.dumps({
        "record_context_only": True, "record_structured": True})})
    before = evidence.read_bytes()
    for preview in (False, True):
        receipt = thin.result_view(h.ctx, turn, include_response=preview)
        assert not receipt["ok"] and receipt["gate"] == "PASS"
        assert "--apply" not in receipt["note"] and "--context-file" in receipt["next"]
    assert evidence.read_bytes() == before and count(h, "turns") == 1 and not h.launches()


def test_portable_record_advice_ignores_removed_text_and_targets_added_identifiers():
    task_id = "t-example"
    def changes(old, new):
        proposal = {"files": [{"path": "docs/log.md", "replacements": [{"old_text": old, "new_text": new}]}]}
        return thin._needs_portable_record(json.dumps(proposal), task_id)

    assert not changes("Q:/task/check.txt", "See tests/check.py")
    assert not changes(task_id, "External diagnostic")
    assert changes("Old", task_id)
    assert changes("Old", "Run /tmp/check.py")
    assert changes("Old", "Script\nQ:/task/check.cjs")
    assert changes("Old", "Script\r\n/home/runner/verify.py")
    assert not changes("Script\nQ:/task/check.cjs", "Run tests/check.cjs")
    assert not thin._needs_portable_record("Read tests/example.js", task_id)
    assert thin._needs_portable_record("Run /tmp/verify.py", task_id)
    assert thin._needs_portable_record(r'{"files":[{"content":"Q\u003a\/task\/check.cjs"}]}', task_id)
    assert not changes("Old", "Use https://example.org/users/sample")
    assert changes("Old", "[proof](../.nexus-captures-local/check.txt)")
    assert not changes(".nexus-captures-old/once.txt", "Run tests/check.js")
    assert not changes("Old", "See https://example.org/path/.nexus-captures-test/log")
    assert not changes("Old", "Use only repository-relative links in .nexus-captures-<id>")
    assert "repository-relative" in prompts.THIN_GEMINI_SYSTEM


@pytest.mark.parametrize("source", [
    "panel.onclose = clean; panel.showModal();",
    "function dismiss() { if (panel.open) panel.close(); } panel.showModal();",
    "refs.popup?.showModal(); refs.popup?.close('ok');",
    "node.showModal(); node.addEventListener('close', clear);",
    'ui.ref.current?.showModal(); ui.ref.current.addEventListener(\n"close", clear);',
    "let tmpl = '<form>...</form>'; $modal.onclose = () => clear(); $modal.showModal();",
    "<dialog></dialog><script>dialog.onclose = reset; dialog.showModal()</script>",
])
def test_dialog_reentry_pairs_the_same_receiver_in_either_order(source):
    assert thin._dialog_reentry("사용자 화면/index.html", source.encode())


@pytest.mark.parametrize("source", [
    "a.showModal(); b.onclose = reset;",
    "a.showModal(); b.close();",
    "a.showModal(); a.closed = true;",
    "a.showModal(); // a.close()",
    "a.panel.showModal(); b.panel.onclose = reset;",
    "a.showModal(); a.onclose === handler;",
    "a.showModal(); a.onclose = null;",
    "a.showModal(); a.addEventListener('cancel', clear);",
    "a.showModal(); a.removeEventListener('close', clear);",
    'a.showModal(); "a.onclose = reset";',
    "a.showModal(); // a.onclose = reset;\n",
    '/* a.showModal(); */ a.onclose = reset;',
    "a.onclose = reset; const example = /showModal/;",
    "a.showModal(); a.onclose = reset;\0",
])
def test_dialog_reentry_ignores_unrelated_mentions(source):
    assert not thin._dialog_reentry("app.js", source.encode())


@pytest.mark.parametrize("path", [
    "styles.css", "notes.md", "dist/app.js", "vendor/a.js", ".nexus-captures-t/scratch.js",
    "bundle.min.js", "view.d.ts", "App.spec.tsx", "foo/__tests__/dialog.js", "e2e/reopen.js",
])
def test_dialog_reentry_is_limited_to_application_sources(path):
    assert not thin._dialog_reentry(path, b"d.showModal(); d.onclose = reset;")


def test_dialog_reentry_bounds_and_legacy_evidence(h):
    content = b"d.showModal(); d.onclose = reset; //"
    limit = content.ljust(1024 * 1024)
    assert thin._dialog_reentry("app.js", limit)
    assert not thin._dialog_reentry("app.js", limit + b" ")
    # A prose reference or a filename alone cannot produce a hint.
    turn, _, _ = receipt_fixture(h, text=content.decode(), post={"delta_checked": True, "changed": ["app.js"]})
    receipt = thin.result_view(h.ctx, turn, include_response=True)
    assert receipt["ok"] and "review_hint" not in receipt


def test_dialog_reentry_reuses_writer_hash_read_and_ignores_unchanged_dirt(h, monkeypatch):
    task = thin.create_session(h.ctx, str(h.repo), "review delivery")
    source = h.repo / "view.js"
    source.write_bytes(b"box.onclose = reset; box.showModal();")
    deny = tasks.writer_policy(h.cfg, "claude")["deny"]
    before = thin.capture_baseline(str(h.repo), deny)
    turn = {"role": "claude", "context_json": json.dumps({"baseline": before})}
    ctl = SimpleNamespace(ctx=h.ctx)
    (h.repo / "main.py").write_bytes(b"print(2)")
    first = Controller._thin_writer_report(ctl, turn, task)
    assert first["changed"] == ["main.py"] and "dialog_reentry" not in first
    source.write_bytes(b"box.onclose = release; box.showModal();")
    reads = []
    original = Path.read_bytes

    def track(path):
        if path == source:
            reads.append(path)
        return original(path)

    monkeypatch.setattr(Path, "read_bytes", track)
    post = Controller._thin_writer_report(ctl, turn, task)
    assert reads == [source] and post["dialog_reentry"] is True
    assert post["delta_checked"] and post["changed"] == ["main.py", "view.js"]
    assert "release" not in json.dumps(post)
    turn_id, _, _ = receipt_fixture(h, post=post)
    receipt = thin.result_view(h.ctx, turn_id)
    assert receipt["ok"] and receipt["gate"] == "PASS"
    assert "reopen" in receipt["review_hint"] and "focus" in receipt["review_hint"]
    assert "verification_warning" not in receipt and h.launches() == []


@pytest.mark.parametrize("patch", [
    {"delta_checked": False}, {"policy_violations": 1}, {"post_process_error": "no delta"},
    {"violations": [{"path": "bad", "reason": "denied"}]}, {"dialog_reentry": "true"},
])
def test_dialog_hint_requires_a_checked_turn_without_violations(h, patch):
    post = {"delta_checked": True, "changed": ["app.js"], "dialog_reentry": True, **patch}
    turn, _, _ = receipt_fixture(h, post=post)
    assert "review_hint" not in thin.result_view(h.ctx, turn)


@pytest.mark.parametrize("gate", ["PASS", "PASS_WITH_DENIALS"])
def test_joined_change_preview_prioritizes_source_and_keeps_all_evidence(h, gate):
    scratch = [f".nexus-captures-x_y-{i}/shot.png" for i in range(22)] + [r".nexus-captures-id\out.log"]
    files = ["src/app.js", "README.md", ".nexus-captures-old.txt", "src/.nexus-captures-a/lib.js",
             ".nexus-captures-/a", "tests/check.js"]
    root, _, proof = receipt_fixture(
        h, gate=gate, post={"delta_checked": True, "changed": scratch + files, "dialog_reentry": True},
        outcome={"denials": ["check"]} if gate.endswith("DENIALS") else {})
    data = json.loads(proof.read_text(encoding="utf-8"))
    data.update(turn_id=root)
    proof.write_text(json.dumps(data), encoding="utf-8")
    before = proof.read_bytes()
    main = thin.result_view(h.ctx, root)
    assert main["ok"] == (gate == "PASS")
    assert main["changed_files"] == files
    assert main["capture_files_count"] == 23 and main["changed_files_count"] == 29
    assert main["changed_files_truncated"] and "changed_files_from" not in main
    child = h.inject_turn(main["session"], "claude", "code", "COMPLETED")
    h.store.update("turns", {"turn_id": child}, {
        "gate": gate, "result_path": str(proof), "context_json": json.dumps({"joined_to": root})})
    joined = thin.result_view(h.ctx, child)
    assert joined["changed_files"] == files[:3] and joined["changed_files_from"] == root
    assert main["review_hint"] and "review_hint" not in joined
    assert joined["changed_files_count"] == 29 and joined["changed_files_truncated"]
    assert joined["ok"] == main["ok"] and joined["denials_count"] == main["denials_count"]
    expanded = thin.result_view(h.ctx, child, include_response=True)
    assert "changed_files_from" not in expanded and expanded["changed_files"] == scratch[:20]
    assert expanded["review_hint"] == main["review_hint"]
    assert before == proof.read_bytes()
    h.store.update("turns", {"turn_id": root}, {"result_path": None})
    unmatched = thin.result_view(h.ctx, child)
    assert unmatched["changed_files"] == files and "changed_files_from" not in unmatched
    assert unmatched["review_hint"] == main["review_hint"]


def test_capture_names_cannot_hide_failed_checks_or_violations(h):
    filename = ".nexus-captures-x/blocked"
    turn, _, _ = receipt_fixture(h, status="FAILED", gate="FAIL_POLICY",
        post={"delta_checked": False, "changed": [filename], "violations": [filename],
              "policy_violations": [filename]})
    report = thin.result_view(h.ctx, turn)
    assert not report["ok"] and report["changed_files"] == [filename]
    assert report["violations"] == [filename] and filename in report["checks"]["policy_violations"]


def test_denial_preview_preserves_tool_name_and_direct_evidence_locator(h):
    denied = {"target": "task " * 300, "tool_name": "Bash"}
    turn, _, proof = receipt_fixture(
        h, gate="PASS_WITH_DENIALS", post={"delta_checked": True},
        outcome={"denials": [{"reason": "x" * 900, "tool": "Read"}],
                 "result": {"permission_denials": [denied]}})
    report = thin.result_view(h.ctx, turn)
    assert "Read" in report["denials"][0] and "Bash" in report["denials"][1]
    assert report["denials_truncated"] and not report["ok"]
    assert "outcome.denials" in report["next"] and "outcome.result.permission_denials" in report["next"]
    assert json.loads(proof.read_text(encoding="utf-8"))["outcome"]["result"]["permission_denials"] == [denied]


def test_shared_denial_is_reported_once_with_an_explicit_evidence_link(h):
    denied = [{"tool_name": "Read", "target": f"outside/image-{i}.png"} for i in range(6)]
    root, _, evidence = receipt_fixture(
        h, gate="PASS_WITH_DENIALS", post={"delta_checked": True, "changed": ["app.js"]},
        outcome={"result": {"permission_denials": denied}})
    data = json.loads(evidence.read_text(encoding="utf-8"))
    data.update(turn_id=root)
    evidence.write_text(json.dumps(data), encoding="utf-8")
    before = evidence.read_bytes()
    task_id = h.store.q1("SELECT task_id FROM turns WHERE turn_id=?", (root,))["task_id"]
    parent = thin.result_view(h.ctx, root)
    assert parent["denials_count"] == 6 and len(parent["denials"]) == 5
    assert "Inspect failure" not in parent["next"] and "denied" in parent["next"]
    for number in (1, 2):
        child = h.inject_turn(task_id, "claude", "code", "COMPLETED")
        h.store.update("turns", {"turn_id": child}, {
            "gate": "PASS_WITH_DENIALS", "result_path": str(evidence), "submitted_at": 1.0, "sent_at": 1.25,
            "context_json": json.dumps({"joined_to": root, "provider_started_at": 1.25 + number})})
        receipt = thin.result_view(h.ctx, child)
        assert not receipt["ok"] and receipt["gate"] == "PASS_WITH_DENIALS"
        assert receipt["denials_count"] == 6 and receipt["denials_truncated"]
        assert receipt["denials"] == [] and receipt["denials_from"] == root
        assert receipt["delivery_ms"] == {"submit_to_send": 250, "send_to_start": number * 1000}
        assert receipt["changed_files"] == ["app.js"] and receipt["evidence_path"] == str(evidence)
        assert "once" in receipt["next"] and "outside/image" not in json.dumps(receipt)
        expanded = thin.result_view(h.ctx, child, include_response=True)
        assert expanded["denials"] == parent["denials"] and not expanded["ok"]
    assert before == evidence.read_bytes()

    # No shared preview when the owner is ambiguous or has a different result.
    h.store.update("turns", {"turn_id": root}, {"result_path": None})
    assert thin.result_view(h.ctx, child)["denials"] == parent["denials"]


@pytest.mark.parametrize("status,gate", [
    ("OUTCOME_UNKNOWN", "FAIL_PROTOCOL"), ("FAILED", "FAIL_POLICY"), ("COMPLETED", "PASS_WITH_DENIALS")
])
def test_unverified_join_never_suppresses_details_or_changes_failure_recovery(h, status, gate):
    turn, _, _ = receipt_fixture(h, status=status, gate=gate, post={"delta_checked": False},
                                  outcome={"denials": ["keep this reason"]})
    h.store.update("turns", {"turn_id": turn}, {"context_json": json.dumps({"joined_to": "other"})})
    receipt = thin.result_view(h.ctx, turn)
    assert not receipt["ok"] and "keep this reason" in receipt["denials"][0]
    assert "denials_from" not in receipt
    assert ("reconcile" in receipt["next"]) == (status == "OUTCOME_UNKNOWN")


@pytest.mark.parametrize("sample", [
    "Q:/job/output/check.cjs", r"Q:\job\output\check.cjs", "/home/runner/build/check.py",
    "/Users/runner/project/run.py", "/tmp/check.py", "normal",
    "node .nexus-captures-temporary/check.cjs", r"..\.nexus-captures-sample\notes.log",
])
def test_record_review_warns_about_machine_paths_without_echoing_them(h, sample):
    portable = sample == "normal"
    content = ("Run python tests/demo.py. See https://example.org/help and /docs/start." if portable
               else "Run " + sample)
    text = json.dumps({"files": [{"path": "docs/NOTES.md", "content": content}]})
    turn, src, _ = receipt_fixture(h, role="gemini", text=text)
    receipt = thin.result_view(h.ctx, turn)
    assert receipt["ok"] and ("record_warning" in receipt) == (not portable)
    if not portable:
        assert sample not in json.dumps(receipt) and sample not in receipt["record_warning"]
        assert "review" in receipt["next"].lower()
    assert src.read_text(encoding="utf-8") == text


@pytest.mark.parametrize("structured,gaps,advice", [
    (True, {"missing": ["scale"]}, "unconfirmed"),
    (True, {"failed": ["sync"], "missing": ["scale"]}, "failed"),
    (False, {"failed": ["history"]}, "failed"),
    (False, {}, "prose"),
    (True, {}, "preview"),
])
def test_record_next_distinguishes_unconfirmed_failed_and_plain_prose(h, structured, gaps, advice):
    turn, _, _ = receipt_fixture(h, role="gemini")
    context = {"record_structured": structured, "review_gaps": gaps}
    h.store.update("turns", {"turn_id": turn}, {"context_json": json.dumps(context)})
    full = thin.result_view(h.ctx, turn)
    for result in (full, thin.brief_receipt(full)):
        assert result["ok"] and result["gate"] == "PASS"
        assert result.get("review_gaps", {}) == gaps
        assert advice in result["next"].lower()
        if gaps or not structured:
            assert "--apply" not in result["next"] + result["note"]
        if "failed" not in gaps:
            assert "failed" not in result["next"].lower()
    assert not h.launches()


def test_receipt_omits_long_prose_and_preserves_full_evidence(h: Harness):
    text = "한글 complete provider proposal\n" * 700
    changed = [f"src/item_{i}.py" for i in range(27)]
    turn_id, text_path, evidence_path = receipt_fixture(h, text=text, post={"delta_checked": True, "changed": changed})
    before = evidence_path.read_bytes()
    result = thin.result_view(h.ctx, turn_id)
    assert result["ok"] is True and "response" not in result
    assert "complete provider proposal" not in json.dumps(result)
    assert result["changed_files_count"] == 27 and len(result["changed_files"]) == 20
    assert result["changed_files_truncated"] is True
    assert result["result_text_path"] == str(text_path) and result["evidence_path"] == str(evidence_path)
    assert text_path.read_text(encoding="utf-8") == text and evidence_path.read_bytes() == before
    assert json.loads(evidence_path.read_text(encoding="utf-8"))["post"]["changed"] == changed
    assert "not reviewed" in result["note"]

    preview = thin.result_view(h.ctx, turn_id, include_response=True)
    assert preview["response"] == text[:thin.RESPONSE_CHARS]
    assert preview["response_chars"] == len(text) and preview["response_truncated"] is True
    assert preview["ok"] == result["ok"] and preview["evidence_path"] == result["evidence_path"]
    assert evidence_path.read_bytes() == before and h.launches() == []


def test_compact_code_receipt_avoids_prose_io_and_separates_check_warning(h, monkeypatch):
    turn, path, _ = receipt_fixture(h, post={"delta_checked": True},
                                    outcome={"result": {"meta": {"powershell_early_limit": True}}})
    original = Path.read_text
    reads = []

    def track(file, *args, **kwargs):
        if file == path:
            reads.append(file)
        return original(file, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", track)
    result = thin.result_view(h.ctx, turn)
    assert result["ok"] and result["gate"] == "PASS" and result["verification_warning"]
    assert result["result_text_path"] == str(path) and not reads
    assert thin.result_view(h.ctx, turn, include_response=True)["response"] == "Provider proposal"
    assert reads == [path]


@pytest.mark.parametrize("confirmed", [False, True])
def test_wait_suppresses_only_confirmed_join_heartbeats(h, monkeypatch, confirmed):
    from autodispatch import controller

    task = thin.create_session(h.ctx, str(h.repo), "wait")
    turn = h.inject_turn(task["task_id"], "claude", "code", "SENT")
    ctx = {"append_to": "original"}
    if confirmed:
        ctx["joined_to"] = "original"
    h.store.update("turns", {"turn_id": turn}, {"context_json": json.dumps(ctx)})
    ticks, leases, output = [], [], io.StringIO()

    def advance(interval):
        ticks.append(interval)
        if len(ticks) == 3:
            h.store.update("turns", {"turn_id": turn}, {"status": "COMPLETED"})
        assert len(ticks) <= 3

    def alive(snapshot):
        leases.append(snapshot["state"])
        return True

    monkeypatch.setattr(controller, "lease_running", alive)
    monkeypatch.setattr(thin, "time", SimpleNamespace(
        monotonic=lambda: len(ticks) * (thin.PROGRESS_EVERY_S + 1), sleep=advance))
    waited = thin.wait_turn(h.ctx, turn, progress=output)
    assert waited == {"status": "COMPLETED", "worker_id": None}
    assert len(leases) == len(ticks) == 3
    assert output.getvalue().count(" SENT ") == (1 if confirmed else 3)
    assert f"turn {turn} SENT " in output.getvalue()


@pytest.mark.parametrize("status,gate", [("FAILED", "FAIL_POLICY"), ("COMPLETED", "PASS")])
def test_receipt_bounds_diagnostics_without_hiding_failure_or_denials(h: Harness, status, gate):
    detail = "Important denied operation " * 500
    denials = [{"tool": "Write", "reason": detail} for _ in range(7)]
    turn_id, _, evidence_path = receipt_fixture(
        h, status=status, gate=gate, error=detail,
        post={"delta_checked": True, "policy_violations": denials, "post_process_error": detail,
              "violations": denials},
        outcome={"denials": denials, "result": {"permission_denials": [detail]}})
    result = thin.result_view(h.ctx, turn_id)
    assert result["ok"] is False and result["status"] == status and result["gate"] == gate
    assert "delegate code" not in result["next"] and "Inspect" in result["next"]
    assert result["error"] and result["error_truncated"] is True
    assert set(result["checks"]) == {"policy_violations", "post_process_error"}
    assert result["checks_truncated"] is True
    assert result["denials_count"] == 8 and len(result["denials"]) == 5 and result["denials_truncated"] is True
    assert result["violations_count"] == 7 and result["violations_truncated"] is True
    assert len(json.dumps(result)) < 6000 and "response" not in result
    evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
    assert evidence["outcome"]["denials"] == denials
    assert evidence["post"]["post_process_error"] == detail


def test_cli_record_context_snapshots_selected_file_without_workspace_writes(h: Harness):
    source = h.root / "actual-test-output.txt"
    facts = "Observed test evidence\n38 passed; no failures\n"
    source.write_text(facts, encoding="utf-8")
    before = gitops.worktree_fingerprint(h.repo)
    h.start_controller()
    exit_code, result = delegate(h, "record", "CMD:DOCS|docs/WORKLOG.md|Based on supplied evidence\\n",
                                 context_files=[str(source)])
    assert exit_code == 0 and result["ok"] is True, result
    shared = h.ctx.task_dir(result["session"]) / "shared"
    snapshots = [p for p in shared.rglob("*") if p.is_file() and p.read_text(encoding="utf-8") == facts]
    assert len(snapshots) == 1
    turn = h.store.q1("SELECT message_path FROM turns WHERE turn_id=?", (result["turn_id"],))
    sent = Path(turn["message_path"]).read_text(encoding="utf-8")
    assert str(snapshots[0]) in sent or snapshots[0].name in sent
    source.write_text("Changed after submission", encoding="utf-8")
    assert snapshots[0].read_text(encoding="utf-8") == facts
    assert gitops.worktree_fingerprint(h.repo) == before
    assert [x["provider"] for x in h.launches()] == ["agy"]


def test_cli_code_context_rejected_before_provider_start(h: Harness):
    exit_code, result = delegate(h, "code", "Do not deliver", context_files=[str(h.root / "missing.txt")])
    assert exit_code != 0 and result["error"] == "BAD_CONTEXT_KIND", result
    assert h.launches() == [] and count(h, "turns") == 0


def test_requirements_first_records_overlap_codex_edits_and_keep_same_worker(h: Harness):
    from autodispatch.record_context import load_sources

    h.start_controller()
    raw_request = h.root / "request-original.txt"
    raw_request.write_text("Implement VALUE = 20. Completion requires a passing assertion.\n", encoding="utf-8")
    before = gitops.worktree_fingerprint(h.repo)
    code, requirements = delegate(
        h, "record", "CMD:DOCS|requirements.md|Requirement: VALUE = 20. Completion: passing assertion.\\n",
        context_files=[str(raw_request)], context_only=True)
    assert code == 0 and requirements["ok"] is True and requirements["context_only"] is True, requirements
    assert "Completion: passing assertion" in Path(requirements["result_text_path"]).read_text(encoding="utf-8")
    assert gitops.worktree_fingerprint(h.repo) == before and not (h.repo / "requirements.md").exists()
    session = requirements["session"]
    requirements_worker = h.store.q1(
        "SELECT * FROM workers WHERE worker_id=(SELECT worker_id FROM turns WHERE turn_id=?)",
        (requirements["turn_id"],))
    requirements_session = h.store.q1("SELECT * FROM sessions WHERE task_id=? AND role='gemini'", (session,))
    h.wait_until(lambda: h.store.q1("SELECT state FROM workers WHERE worker_id=?",
                                   (requirements_worker["worker_id"],))["state"] == "IDLE")

    # Codex validates Neon requirements against the raw request, then routes the
    # initial author to this same logical task; no second task or Neon reset.
    code, draft = delegate(h, "code", "CMD:WRITE|app.py|VALUE = 20\\n", session)
    assert code == 0 and draft["ok"] is True
    assert draft["session"] == session and count(h, "tasks") == 1
    assert h.ctl._worker(session, "gemini").alive()
    # Codex owns corrections after the initial writer has completed.
    (h.repo / "app.py").write_text("VALUE = 21\n", encoding="utf-8")
    source = h.root / "verified-facts.txt"
    source.write_text("Draft reviewed; final verification pending\n", encoding="utf-8")
    ready, release = h.root / "record-ready", h.root / "record-release"
    first = thin.submit(h.ctx, session, "record",
                        f"CMD:WAIT_FILE|{ready}|{release}\nCMD:DOCS|docs/WORKLOG.md|Pending final checks\\n",
                        context_sources=load_sources([str(h.repo / "app.py"), str(source)]), context_only=True)
    h.wait_until(ready.exists)
    turn = h.store.q1("SELECT * FROM turns WHERE turn_id=?", (first,))
    worker = h.store.q1("SELECT * FROM workers WHERE worker_id=?", (turn["worker_id"],))
    before_session = h.store.q1("SELECT * FROM sessions WHERE task_id=? AND role='gemini'", (session,))
    assert worker["worker_id"] == requirements_worker["worker_id"] and worker["pid"] == requirements_worker["pid"]
    assert before_session["provider_session_id"] == requirements_session["provider_session_id"]
    shared = Path(h.store.task(session)["shared_dir"])
    copied = next(p for p in shared.rglob("*.txt") if p.read_text(encoding="utf-8") == "VALUE = 21\n")

    launch = [row for row in h.launches() if row["provider"] == "agy"][0]
    reader = h.ctx.task_dir(session) / "record-reader"
    assert tasks.workspace_key(launch["cwd"]) == tasks.workspace_key(str(reader))
    allow = launch["settings"]["permissions"]["allow"]
    assert f"read_file({reader.resolve().as_posix()}/**)" in allow
    assert f"read_file({shared.resolve().as_posix()}/**)" in allow
    assert f"read_file({h.repo.resolve().as_posix()}/**)" not in allow
    argv = launch["argv"]
    added = [argv[i + 1] for i, value in enumerate(argv) if value == "--add-dir"]
    assert tasks.workspace_key(str(h.repo)) not in [tasks.workspace_key(p) for p in added]
    assert "write_file(*)" in launch["settings"]["permissions"]["deny"]
    sent = Path(turn["message_path"]).with_suffix(".sent.txt").read_text(encoding="utf-8")
    assert "read_only_record_workspace:" in sent and "read_only_project:" not in sent

    # Actual workspace mutations during the record turn neither alter its source
    # snapshot nor count as a provider policy violation.
    (h.repo / "app.py").write_text("VALUE = 22\n", encoding="utf-8")
    (h.repo / "test_codex_fix.py").write_text("assert 22 > 20\n", encoding="utf-8")
    source.write_text("Final checks completed afterwards\n", encoding="utf-8")
    assert copied.read_text(encoding="utf-8") == "VALUE = 21\n"
    release.write_text("finish record", encoding="utf-8")
    completed = h.wait_turn(first)
    assert completed["status"] == "COMPLETED" and completed["gate"] == "PASS", completed
    h.wait_until(lambda: h.store.q1("SELECT state FROM workers WHERE worker_id=?", (worker["worker_id"],))["state"] == "IDLE")
    receipt = thin.result_view(h.ctx, first)
    assert receipt["ok"] is True and receipt["context_only"] is True
    assert tasks.workspace_key(receipt["record_reader_path"]) == tasks.workspace_key(str(reader))
    assert (h.repo / "app.py").read_text(encoding="utf-8") == "VALUE = 22\n"

    code, followup = delegate(h, "record", "CMD:DOCS|docs/WORKLOG.md|Updated observed facts\\n", session,
                              context_files=[str(source)], context_only=True)
    assert code == 0 and followup["ok"] is True and followup["context_only"] is True, followup
    after = h.store.q1("SELECT * FROM sessions WHERE task_id=? AND role='gemini'", (session,))
    after_worker = h.store.q1("SELECT * FROM workers WHERE worker_id=(SELECT worker_id FROM turns WHERE turn_id=?)",
                             (followup["turn_id"],))
    assert after_worker["worker_id"] == worker["worker_id"] and after_worker["pid"] == worker["pid"]
    assert after["provider_session_id"] == before_session["provider_session_id"]
    assert after["starts"] == 1 and after["resumes"] == 0
    assert copied.read_text(encoding="utf-8") == "VALUE = 21\n"
    assert [x["provider"] for x in h.launches()] == ["agy", "claude"]
    assert count(h, "turns") == 4 and count(h, "tasks") == 1
    assert h.store.q1("SELECT COUNT(*) AS n FROM turns WHERE role='claude'")["n"] == 1


def test_codex_addition_preserves_repair_and_snapshot_without_another_code_turn(h: Harness):
    from autodispatch.record_context import load_sources

    h.start_controller()
    code, draft = delegate(h, "code", "CMD:WRITE|app.py|VALUE = 20\\n")
    assert code == 0 and draft["ok"] is True, draft
    session = draft["session"]
    first_worker = h.store.q1(
        "SELECT * FROM workers WHERE worker_id=(SELECT worker_id FROM turns WHERE turn_id=?)",
        (draft["turn_id"],))
    first_session = h.store.q1("SELECT * FROM sessions WHERE task_id=? AND role='claude'", (session,))
    h.wait_until(lambda: h.store.q1("SELECT state FROM workers WHERE worker_id=?",
                                   (first_worker["worker_id"],))["state"] == "IDLE")

    # After the initial writer is idle, Codex owns both review repairs and
    # later additions; an active record consumes only its frozen evidence.
    (h.repo / "app.py").write_text("VALUE = 21\n", encoding="utf-8")
    repair_test = h.repo / "test_codex_repair.py"
    repair_test.write_text("from app import VALUE\nassert VALUE == 21\n", encoding="utf-8")
    ready, release = h.root / "addition-record-ready", h.root / "addition-record-release"
    record_id = thin.submit(
        h.ctx, session, "record",
        f"CMD:WAIT_FILE|{ready}|{release}\nCMD:DOCS|docs/WORKLOG.md|Repair observed; addition pending\\n",
        context_sources=load_sources([str(h.repo / "app.py")]), context_only=True)
    h.wait_until(ready.exists)
    shared = Path(h.store.task(session)["shared_dir"])
    snapshot = next(p for p in shared.rglob("*.txt") if p.read_text(encoding="utf-8") == "VALUE = 21\n")

    try:
        # The active Neon conversation cannot receive a simultaneous record.
        with pytest.raises(AutoDispatchError) as exc:
            thin.submit(h.ctx, session, "record", "another record",
                        context_sources=load_sources([str(h.repo / "app.py")]), context_only=True)
        assert exc.value.code == "TURN_IN_FLIGHT"
        # This models Codex's direct workspace edit, not another provider turn.
        (h.repo / "app.py").write_text("VALUE = 21\nADDED = 22\n", encoding="utf-8")
        unchanged = h.store.q1("SELECT * FROM sessions WHERE task_id=? AND role='claude'", (session,))
        assert unchanged["provider_session_id"] == first_session["provider_session_id"]
        assert unchanged["starts"] == 1 and unchanged["resumes"] == 0
        assert count(h, "turns") == 2
        assert h.store.q1("SELECT COUNT(*) AS n FROM turns WHERE role='claude'")["n"] == 1
        assert (h.repo / "app.py").read_text(encoding="utf-8") == "VALUE = 21\nADDED = 22\n"
        assert repair_test.read_text(encoding="utf-8") == "from app import VALUE\nassert VALUE == 21\n"
        assert snapshot.read_text(encoding="utf-8") == "VALUE = 21\n"
        assert h.store.q1("SELECT status FROM turns WHERE turn_id=?", (record_id,))["status"] == "SENT"
    finally:
        release.write_text("finish record", encoding="utf-8")

    completed = h.wait_turn(record_id)
    assert completed["status"] == "COMPLETED" and completed["gate"] == "PASS", completed
    assert thin.result_view(h.ctx, record_id)["ok"] is True
    assert snapshot.read_text(encoding="utf-8") == "VALUE = 21\n"
    # Only after recording settles do completed changes become new evidence in
    # the same Neon conversation; the earlier snapshot must remain immutable.
    record_worker_id = h.store.q1("SELECT worker_id FROM turns WHERE turn_id=?", (record_id,))["worker_id"]
    h.wait_until(lambda: h.store.q1("SELECT state FROM workers WHERE worker_id=?", (record_worker_id,))["state"] == "IDLE")
    # The ready file can precede the controller's session-init event. Capture
    # the persisted identity after completion, before the continuation starts.
    record_session = h.store.q1("SELECT * FROM sessions WHERE task_id=? AND role='gemini'", (session,))
    assert record_session["provider_session_id"]
    code, final_record = delegate(h, "record", "CMD:DOCS|docs/WORKLOG.md|Codex addition verified\\n", session,
                                  context_files=[str(h.repo / "app.py")], context_only=True)
    assert code == 0 and final_record["ok"] is True, final_record
    continued = h.store.q1("SELECT * FROM sessions WHERE task_id=? AND role='gemini'", (session,))
    assert continued["provider_session_id"] == record_session["provider_session_id"]
    assert continued["starts"] == 1 and continued["resumes"] == 0
    assert any(p.read_text(encoding="utf-8") == "VALUE = 21\nADDED = 22\n" for p in shared.rglob("*.txt"))
    assert snapshot.read_text(encoding="utf-8") == "VALUE = 21\n"
    assert [row["provider"] for row in h.launches()] == ["claude", "agy"]
    assert count(h, "tasks") == 1 and count(h, "turns") == 3
    assert h.store.q1("SELECT COUNT(*) AS n FROM turns WHERE role='claude'")["n"] == 1


@pytest.mark.parametrize("initial_mode", [False, True])
def test_record_scope_cannot_change_after_session_start(h: Harness, monkeypatch, initial_mode):
    source = h.root / "facts.txt"
    source.write_text("Observed facts", encoding="utf-8")
    h.start_controller()
    code, first = delegate(h, "record", "CMD:DOCS|README.md|Draft\\n", context_files=[str(source)],
                           context_only=initial_mode)
    assert code == 0 and first["ok"] is True
    if not initial_mode:
        # Old persisted plain records had no read-mode field.
        row = h.store.q1("SELECT context_json FROM turns WHERE turn_id=?", (first["turn_id"],))
        context = json.loads(row["context_json"])
        context.pop("record_context_only")
        h.store.update("turns", {"turn_id": first["turn_id"]}, {"context_json": json.dumps(context)})
    before = tasks.shared_manifest(h.store.task(first["session"]))

    def unexpected_startup(*args, **kwargs):
        raise AssertionError("mode rejection must precede preflight/startup")

    monkeypatch.setattr(thin, "ensure_preflight", unexpected_startup)
    code, rejected = delegate(h, "record", "do not deliver", first["session"], context_files=[str(source)],
                              context_only=not initial_mode)
    assert code != 0 and rejected["error"] == "RECORD_CONTEXT_MODE", rejected
    assert tasks.shared_manifest(h.store.task(first["session"])) == before
    assert count(h, "turns") == 1 and len(h.launches()) == 1


def test_pending_record_mode_is_pinned_but_unsent_rejection_allows_retry(h: Harness, monkeypatch):
    from autodispatch.record_context import load_sources

    source = h.root / "facts.txt"
    source.write_text("Observed facts", encoding="utf-8")
    task = thin.create_session(h.ctx, str(h.repo), "record request")
    pending = thin.submit(h.ctx, task["task_id"], "record", "plain pending record")

    def unexpected_startup(*args, **kwargs):
        raise AssertionError("pending mode rejection must precede provider startup")

    monkeypatch.setattr(thin, "ensure_preflight", unexpected_startup)
    code, rejected = delegate(h, "record", "do not stage", task["task_id"], context_files=[str(source)], context_only=True)
    assert code != 0 and rejected["error"] == "RECORD_CONTEXT_MODE"
    assert not (Path(task["shared_dir"]) / "record-context").exists()
    h.store.update("turns", {"turn_id": pending}, {"status": "REJECTED", "gate": "FAIL_OWNER"})
    retry = thin.submit(h.ctx, task["task_id"], "record", "new undelivered scope",
                        context_sources=load_sources([str(source)]), context_only=True)
    assert thin.turn_context(h.store.q1("SELECT * FROM turns WHERE turn_id=?", (retry,)))["record_context_only"] is True
    assert h.launches() == []


@pytest.mark.parametrize("kind,error", [("code", "BAD_CONTEXT_KIND"), ("record", "CONTEXT_REQUIRED")])
def test_context_only_requires_record_and_evidence_before_start(h: Harness, monkeypatch, kind, error):
    def unexpected_startup(*args, **kwargs):
        raise AssertionError("invalid arguments must precede provider startup")

    monkeypatch.setattr(thin, "ensure_preflight", unexpected_startup)
    code, rejected = delegate(h, kind, "do not deliver", context_only=True)
    assert code != 0 and rejected["error"] == error
    assert count(h, "turns") == 0 and h.launches() == []


def test_context_only_reader_rejects_resolved_directory_escape(h: Harness, monkeypatch):
    from autodispatch.record_context import load_sources

    source = h.root / "facts.txt"
    source.write_text("Observed facts", encoding="utf-8")
    task = thin.create_session(h.ctx, str(h.repo), "record request")
    reader = h.ctx.task_dir(task["task_id"]) / "record-reader"
    outside = h.root / "outside"
    outside.mkdir()
    original = Path.resolve

    def resolved(path, *args, **kwargs):
        return outside if path == reader else original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolved)
    with pytest.raises(AutoDispatchError) as exc:
        thin.submit(h.ctx, task["task_id"], "record", "do not follow the link",
                    context_sources=load_sources([str(source)]), context_only=True)
    assert exc.value.code == "CONTEXT_PATH_ESCAPE"
    assert not (Path(task["shared_dir"]) / "record-context").exists()
    assert count(h, "turns") == 0 and h.launches() == []


def test_record_attachment_waits_for_queued_and_active_writer_without_staging(h: Harness):
    from autodispatch.record_context import load_sources

    source = h.root / "observed-results.txt"
    source.write_text("Observed checks only\n", encoding="utf-8")
    sources = load_sources([str(source)])
    task = thin.create_session(h.ctx, str(h.repo), "code then record")
    shared = Path(task["shared_dir"])

    def shared_files():
        return {str(p.relative_to(shared)): p.read_bytes() for p in shared.rglob("*") if p.is_file()}

    ready, release = h.root / "attach-ready", h.root / "attach-release"
    code_turn = thin.submit(h.ctx, task["task_id"], "code",
                            f"CMD:WRITE|app.py|VALUE = 12\\n\nCMD:WAIT_FILE|{ready}|{release}")
    before = shared_files()
    with pytest.raises(AutoDispatchError) as exc:
        thin.submit(h.ctx, task["task_id"], "record", "prepare record", context_sources=sources)
    assert exc.value.code == "CONTEXT_IN_FLIGHT"
    assert shared_files() == before and count(h, "turns") == 1

    h.start_controller()
    h.wait_until(ready.exists)
    exit_code, blocked = delegate(h, "record", "prepare record", task["task_id"], context_files=[str(source)])
    assert exit_code != 0 and blocked["error"] == "CONTEXT_IN_FLIGHT", blocked
    assert shared_files() == before and count(h, "turns") == 1
    assert [x["provider"] for x in h.launches()] == ["claude"]

    release.write_text("settle", encoding="utf-8")
    completed = h.wait_turn(code_turn)
    assert completed["status"] == "COMPLETED" and completed["gate"] == "PASS", completed
    h.wait_until(lambda: h.store.q1("SELECT state FROM workers WHERE worker_id=?", (completed["worker_id"],))["state"] == "IDLE")
    exit_code, record = delegate(h, "record", "CMD:DOCS|docs/WORKLOG.md|Recorded observed checks\\n",
                                 task["task_id"], context_files=[str(source)])
    assert exit_code == 0 and record["ok"] is True, record
    assert count(h, "turns") == 2 and shared_files() != before
    assert [x["provider"] for x in h.launches()] == ["claude", "agy"]


def test_same_role_attachment_rejection_does_not_stage_files(h: Harness):
    from autodispatch.record_context import load_sources

    source = h.root / "facts.txt"
    source.write_text("evidence", encoding="utf-8")
    task = thin.create_session(h.ctx, str(h.repo), "one record at a time")
    thin.submit(h.ctx, task["task_id"], "record", "already queued")
    with pytest.raises(AutoDispatchError) as exc:
        thin.submit(h.ctx, task["task_id"], "record", "must not stage", context_sources=load_sources([str(source)]))
    assert exc.value.code == "TURN_IN_FLIGHT"
    assert not (Path(task["shared_dir"]) / "record-context").exists()
    assert count(h, "turns") == 1 and h.launches() == []


def test_record_attachment_preserves_unknown_writer_reconciliation(h: Harness):
    source = h.root / "observed-results.txt"
    source.write_text("Observed checks only\n", encoding="utf-8")
    task = thin.create_session(h.ctx, str(h.repo), "finish code then record")
    ready, release = h.root / "unknown-ready", h.root / "unknown-release"
    h.start_controller()
    code_turn = thin.submit(h.ctx, task["task_id"], "code",
                            f"CMD:WRITE|app.py|VALUE = 15\\n\nCMD:WAIT_FILE|{ready}|{release}")
    h.wait_until(ready.exists)
    thin.release_waiter(h.ctx, code_turn)
    unknown = h.wait_turn(code_turn)
    assert unknown["status"] == "OUTCOME_UNKNOWN"
    h.wait_until(lambda: h.store.q1("SELECT state FROM workers WHERE worker_id=?", (unknown["worker_id"],))["state"] == "DEAD")
    shared_before = tasks.shared_manifest(h.store.task(task["task_id"]))

    exit_code, blocked = delegate(h, "record", "record inspected facts", task["task_id"], context_files=[str(source)])
    assert exit_code != 0 and blocked["error"] == "OUTCOME_UNKNOWN_PENDING", blocked
    assert tasks.shared_manifest(h.store.task(task["task_id"])) == shared_before
    assert not (Path(task["shared_dir"]) / "record-context").exists()
    assert count(h, "turns") == 1 and [x["provider"] for x in h.launches()] == ["claude"]

    reconciled = tasks.reconcile(h.ctx, code_turn, "completed", "inspected preserved code; no remaining edits")
    assert reconciled["ok"] is True and reconciled["reconciled_as"] == "completed"
    exit_code, record = delegate(h, "record", "CMD:DOCS|docs/WORKLOG.md|Record reconciled facts\\n",
                                 task["task_id"], context_files=[str(source)])
    assert exit_code == 0 and record["ok"] is True, record
    assert (Path(task["shared_dir"]) / "record-context").is_dir() and count(h, "turns") == 2
    assert [x["provider"] for x in h.launches()] == ["claude", "agy"]


@pytest.mark.parametrize("state", ["BUSY", "STOPPING"])
def test_attachment_worker_guard_does_not_restrict_plain_record(h: Harness, state):
    from autodispatch.record_context import load_sources

    source = h.root / "facts.txt"
    source.write_text("evidence", encoding="utf-8")
    task = thin.create_session(h.ctx, str(h.repo), "record after shutdown")
    h.store.insert("workers", {"worker_id": new_id("worker"), "task_id": task["task_id"], "role": "claude",
                               "provider": "claude", "state": state, "cwd": task["worktree"], "started_at": now()})
    with pytest.raises(AutoDispatchError) as exc:
        thin.submit(h.ctx, task["task_id"], "record", "must wait", context_sources=load_sources([str(source)]))
    assert exc.value.code == "CONTEXT_IN_FLIGHT"
    assert not (Path(task["shared_dir"]) / "record-context").exists() and count(h, "turns") == 0
    plain = thin.submit(h.ctx, task["task_id"], "record", "plain record remains allowed")
    assert h.store.q1("SELECT status FROM turns WHERE turn_id=?", (plain,))["status"] == "QUEUED"
    assert h.launches() == []


def test_cli_postprocess_failure_is_not_provider_success(h: Harness, monkeypatch):
    def fail_check(*args, **kwargs):
        raise OSError("simulated filesystem inspection failure")

    monkeypatch.setattr(thin, "check_turn_delta", fail_check)
    h.start_controller()
    exit_code, result = delegate(h, "code", "CMD:WRITE|app.py|VALUE = 9\\n")
    assert exit_code != 0 and result["ok"] is False, result
    turn = h.store.q1("SELECT * FROM turns WHERE turn_id=?", (result["turn_id"],))
    evidence = json.loads(Path(turn["result_path"]).read_text(encoding="utf-8"))
    assert "filesystem inspection failure" in evidence["post"]["post_process_error"]
    assert (h.repo / "app.py").read_text(encoding="utf-8") == "VALUE = 9\n"
    assert gitops.head_sha(h.repo) == h.base_sha and count(h, "turns") == 1


def test_cli_preflight_is_internal_provider_scoped_and_reused(h: Harness, monkeypatch):
    h.store.ex("DELETE FROM preflight_runs")
    calls = []
    original = preflight.run_preflight

    def observed(store, cfg, providers, profile):
        calls.append((list(providers), profile))
        return original(store, cfg, providers, profile)

    monkeypatch.setattr(preflight, "run_preflight", observed)
    h.start_controller()
    code, first = delegate(h, "code", "CMD:WRITE|app.py|VALUE = 2\\n")
    assert code == 0 and first["ok"] is True, first
    assert calls == [(["claude"], None)]
    code, again = delegate(h, "code", "Continue without edits", first["session"])
    assert code == 0 and again["ok"] is True, again
    assert calls == [(["claude"], None)]
    code, record = delegate(h, "record", "Write the final record from the supplied facts", first["session"])
    assert code == 0 and record["ok"] is True, record
    assert calls == [(["claude"], None), (["agy"], "default")]
    assert [x["provider"] for x in h.launches()] == ["claude", "agy"]


def alias_task(h: Harness, mode: str = "audited") -> dict:
    """Legacy registration with a different ID but the same physical workspace."""
    row = thin.create_session(h.ctx, str(h.repo), "existing work")
    project = dict(h.store.q1("SELECT * FROM projects WHERE project_id=?", (row["project_id"],)))
    project["project_id"] = new_id("alias")
    project["path"] = os.path.join(str(h.repo), ".")
    h.store.insert("projects", project)
    h.store.update("tasks", {"task_id": row["task_id"]}, {
        "project_id": project["project_id"], "worktree": project["path"], "mode": mode,
    })
    return h.store.task(row["task_id"])


@pytest.mark.parametrize("mode,status,error", [
    ("thin", "QUEUED", "WRITER_IN_FLIGHT"),
    ("audited", "SENT", "WRITER_IN_FLIGHT"),
    ("audited", "OUTCOME_UNKNOWN", "OUTCOME_UNKNOWN_PENDING"),
])
def test_canonical_workspace_exclusion_crosses_project_ids(h: Harness, mode, status, error):
    target = thin.create_session(h.ctx, str(h.repo), "new work")
    existing = alias_task(h, mode)
    blocker = h.inject_turn(existing["task_id"], "claude", "code" if mode == "thin" else "implement", status)
    assert target["project_id"] != existing["project_id"]
    assert tasks.workspace_key(target["worktree"]) == tasks.workspace_key(existing["worktree"])
    before = count(h, "turns")
    with pytest.raises(AutoDispatchError) as exc:
        thin.submit(h.ctx, target["task_id"], "code", "must not overlap")
    assert exc.value.code == error
    assert count(h, "turns") == before and h.launches() == []
    assert h.store.q1("SELECT status FROM turns WHERE turn_id=?", (blocker,))["status"] == status


def test_dispatch_rechecks_same_workspace_after_submission_and_explains_wait(h: Harness):
    target = thin.create_session(h.ctx, str(h.repo), "queued work")
    turn = thin.submit(h.ctx, target["task_id"], "code", "must wait")
    # A different project registration now resolves to this same directory.
    existing = alias_task(h)
    h.inject_turn(existing["task_id"], "claude", "implement", "SENT")
    ctl = Controller(h.state, h.cfg)
    try:
        status, info, error = ctl.cmd_turn({"turn_id": turn}, {})
        assert status == "DEFER" and error is None
        assert existing["task_id"] in info["waiting_for"] and "same workspace" in info["waiting_for"]
        assert h.launches() == []
        assert h.store.q1("SELECT status FROM turns WHERE turn_id=?", (turn,))["status"] == "QUEUED"
    finally:
        ctl.store.close()


def test_stopping_writer_of_alias_workspace_cannot_be_replaced(h: Harness):
    h.start_controller()
    target = thin.create_session(h.ctx, str(h.repo), "new work")
    existing = alias_task(h)
    wid = new_id("stopping")
    h.store.insert("workers", {
        "worker_id": wid, "task_id": existing["task_id"], "role": "claude", "provider": "claude",
        "state": "STOPPING", "cwd": existing["worktree"], "started_at": now(),
    })
    with pytest.raises(AutoDispatchError) as exc:
        thin.submit(h.ctx, target["task_id"], "code", "must wait for process-tree exit")
    assert exc.value.code in ("WRITER_IN_FLIGHT", "WORKER_STOPPING")
    assert count(h, "turns") == 0
    assert h.launches() == []


def test_queued_turn_whose_waiter_died_is_never_sent(h: Harness):
    task = thin.create_session(h.ctx, str(h.repo), "abandoned request")
    turn_id = thin.submit(h.ctx, task["task_id"], "code", "CMD:WRITE|app.py|DO NOT WRITE")
    row = h.store.q1("SELECT context_json FROM turns WHERE turn_id=?", (turn_id,))
    context = json.loads(row["context_json"])
    context["waiter"] = {"pid": 2147483000, "identity": None}
    h.store.update("turns", {"turn_id": turn_id}, {"context_json": canonical_json(context)})
    h.start_controller()
    result = h.wait_turn(turn_id)
    assert result["status"] == "REJECTED"
    assert h.launches() == [] and count(h, "turns") == 1
    assert (h.repo / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"


def test_waiter_exit_midturn_preserves_partial_work_and_blocks_replay(h: Harness):
    h.start_controller()
    task = thin.create_session(h.ctx, str(h.repo), "long request")
    ready, release = h.root / "ready", h.root / "release"
    turn_id = thin.submit(h.ctx, task["task_id"], "code",
                          f"CMD:WRITE|app.py|PARTIAL\\n\nCMD:WAIT_FILE|{ready}|{release}")
    h.wait_until(ready.exists)
    row = h.store.q1("SELECT * FROM turns WHERE turn_id=?", (turn_id,))
    context = json.loads(row["context_json"])
    context["waiter"] = {"pid": 2147483000, "identity": None}
    h.store.update("turns", {"turn_id": turn_id}, {"context_json": canonical_json(context)})
    result = h.wait_turn(turn_id)
    assert result["status"] == "OUTCOME_UNKNOWN" and result["gate"] == "FAIL_OWNER", result
    assert (h.repo / "app.py").read_text(encoding="utf-8") == "PARTIAL\n"
    h.wait_until(lambda: h.store.q1("SELECT state FROM workers WHERE worker_id=?", (result["worker_id"],))["state"] == "DEAD")
    with pytest.raises(AutoDispatchError) as exc:
        thin.submit(h.ctx, task["task_id"], "code", "do not retry automatically")
    assert exc.value.code == "OUTCOME_UNKNOWN_PENDING"
    assert count(h, "turns") == 1 and len(h.launches()) == 1
    assert gitops.head_sha(h.repo) == h.base_sha

    session_before = h.store.q1("SELECT * FROM sessions WHERE task_id=? AND role='claude'", (task["task_id"],))
    tasks.reconcile(h.ctx, turn_id, "failed", "inspected partial file; send only remaining work")
    exit_code, followup = delegate(h, "code", "CMD:WRITE|app.py|FINISHED\\n", task["task_id"])
    assert exit_code == 0 and followup["ok"] is True, followup
    session_after = h.store.q1("SELECT * FROM sessions WHERE task_id=? AND role='claude'", (task["task_id"],))
    assert session_after["provider_session_id"] == session_before["provider_session_id"]
    assert session_after["resumes"] == session_before["resumes"] + 1
    assert h.store.q1("SELECT status FROM turns WHERE turn_id=?", (turn_id,))["status"] == "OUTCOME_UNKNOWN"
    assert count(h, "turns") == 2 and len(h.launches()) == 2
    assert (h.repo / "app.py").read_text(encoding="utf-8") == "FINISHED\n"


def test_parent_exit_during_software_wait_does_not_launch_or_touch_audited_owner(h: Harness):
    task = thin.create_session(h.ctx, str(h.repo), "request")
    turn_id = thin.submit(h.ctx, task["task_id"], "code", "queued only")
    owner = h.store.owner()
    with pytest.raises(AutoDispatchError) as exc:
        thin.wait_turn(h.ctx, turn_id, parent=(2147483000, "not-a-live-process"), poll=0.01)
    assert exc.value.code == "OWNER_EXITED"
    assert h.store.owner() == owner
    assert count(h, "turns") == 1 and h.launches() == []


def second_project(h: Harness) -> Path:
    other = h.root / "other"
    other.mkdir()
    gitops.git(["init"], other)
    (other / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    gitops.git(["add", "-A"], other)
    gitops.git(["commit", "-m", "initial"], other, identity=True)
    return other


def blocking_code(h: Harness, project: Path, name: str) -> tuple[dict, str, Path, Path]:
    ready, release = h.root / f"{name}-ready", h.root / f"{name}-release"
    task = thin.create_session(h.ctx, str(project), name)
    turn = thin.submit(h.ctx, task["task_id"], "code",
                       f"CMD:WRITE|{name}.py|DONE\\n\nCMD:WAIT_FILE|{ready}|{release}")
    return task, turn, ready, release


def test_default_limit_queues_second_project_and_reports_why(h: Harness):
    other = second_project(h)
    h.start_controller()
    first, first_turn, ready, release = blocking_code(h, h.repo, "first")
    h.wait_until(ready.exists)
    second, second_turn, second_ready, second_release = blocking_code(h, other, "second")
    second_release.touch()

    reason = h.wait_until(lambda: tasks.queued_wait_reason(h.store, second_turn))
    assert "claude concurrency limit reached (1/1" in reason and first["task_id"] in reason
    _, status = h.run_cli("status", "--task", second["task_id"])
    assert status["active_turns"][0]["waiting_for"] == reason
    assert len(h.launches()) == 1 and not second_ready.exists()

    progress = io.StringIO()
    waiter = threading.Thread(target=thin.wait_turn, args=(h.ctx, second_turn),
                              kwargs={"progress": progress, "poll": 0.02})
    waiter.start()
    h.wait_until(lambda: f"waiting: {reason}" in progress.getvalue())
    release.touch()
    waiter.join(timeout=15)
    assert not waiter.is_alive()
    assert progress.getvalue().count(f"waiting: {reason}") == 1  # not repeated on every poll
    assert h.wait_turn(first_turn)["status"] == h.wait_turn(second_turn)["status"] == "COMPLETED"
    assert tasks.queued_wait_reason(h.store, second_turn) is None
    assert (other / "second.py").is_file() and not (h.repo / "second.py").exists()


def test_raised_limit_runs_two_projects_but_keeps_one_writer_per_workspace(h: Harness):
    other = second_project(h)
    h.start_controller()
    _, first_turn, ready, release = blocking_code(h, h.repo, "first")
    h.wait_until(ready.exists)
    _, second_turn, second_ready, second_release = blocking_code(h, other, "second")
    h.wait_until(lambda: tasks.queued_wait_reason(h.store, second_turn))

    # The running controller applies the new limit without restarting the active worker.
    write_user_config(h.state, {"workers": {"max_busy_per_provider": {"claude": 2}}})
    h.wait_until(second_ready.exists)
    assert h.store.q1("SELECT status FROM turns WHERE turn_id=?", (first_turn,))["status"] == "SENT"
    assert len(h.launches()) == 2

    same_folder = thin.create_session(h.ctx, str(h.repo), "same folder")
    with pytest.raises(AutoDispatchError) as exc:
        thin.submit(h.ctx, same_folder["task_id"], "code", "must not overlap")
    assert exc.value.code == "WRITER_IN_FLIGHT"
    release.touch()
    second_release.touch()
    assert h.wait_turn(first_turn)["status"] == h.wait_turn(second_turn)["status"] == "COMPLETED"


def test_lasting_waits_say_what_they_wait_for(h: Harness, monkeypatch):
    """An unexplained queue looks like a hang and invites a duplicate submission."""
    ctl = h.start_controller()
    reasons: dict[str, set] = {}
    dispatch = ctl.cmd_turn

    def record(command, args):
        outcome = dispatch(command, args)
        if outcome[0] == "DEFER":
            reasons.setdefault(command["turn_id"], set()).add((outcome[1] or {}).get("waiting_for"))
        return outcome

    monkeypatch.setattr(ctl, "cmd_turn", record)

    def waits(turn: str, text: str) -> None:
        h.wait_until(lambda: any(text in (reason or "") for reason in list(reasons.get(turn, ()))))

    other = second_project(h)
    first, first_turn, ready, release = blocking_code(h, h.repo, "first")
    h.wait_until(ready.exists)
    second, second_turn, _, second_release = blocking_code(h, other, "second")
    second_release.touch()
    addition = thin.submit(h.ctx, second["task_id"], "code", "CMD:WRITE|more.py|MORE\\n")
    waits(addition, f"preceding request {second_turn} has not started yet")
    tasks.pause(h.ctx, second["task_id"], "hold")
    waits(second_turn, f"run `nexus resume --task {second['task_id']}`")
    tasks.resume(h.ctx, second["task_id"])

    # A running writer finishes with its old settings before an addition uses the new ones.
    write_user_config(h.state, {"claude": {"delegate_tools": ["Read", "Write", "Edit", "Glob", "Grep"]}})
    h.seed_preflight("claude", None, "PASS")
    changed = thin.submit(h.ctx, first["task_id"], "code", "CMD:WRITE|changed.py|CHANGED\\n")
    waits(changed, "active work finishes before the changed config")
    release.touch()
    waits(changed, "restarting this session's claude worker")
    for turn in (first_turn, second_turn, addition, changed):
        assert h.wait_turn(turn)["status"] == "COMPLETED"


def test_unrecorded_wait_reason_does_not_stop_dispatching(h: Harness, monkeypatch):
    other = second_project(h)
    ctl = h.start_controller()
    execute = ctl.store.ex
    failed = threading.Event()

    def fail_reason_write(sql, args=()):
        if sql.startswith("UPDATE commands SET result_json"):
            failed.set()
            raise sqlite3.OperationalError("disk I/O error")
        return execute(sql, args)

    monkeypatch.setattr(ctl.store, "ex", fail_reason_write)
    _, first_turn, ready, release = blocking_code(h, h.repo, "first")
    h.wait_until(ready.exists)
    _, second_turn, _, second_release = blocking_code(h, other, "second")
    second_release.touch()
    h.wait_until(failed.is_set)
    release.touch()
    assert h.wait_turn(first_turn)["status"] == h.wait_turn(second_turn)["status"] == "COMPLETED"


@pytest.mark.parametrize("limits", [
    {"claude": 0}, {"claude": -1}, {"agy": True}, {"claude": 1.5}, {"claude": "2"}, {"claude": None},
    {"gemini": 2}, None, 2,
])
def test_invalid_busy_limits_are_refused_without_changing_saved_config(h: Harness, limits):
    path = h.state / "config.json"
    before = path.read_bytes()
    with pytest.raises(AutoDispatchError) as exc:
        write_user_config(h.state, {"workers": {"max_busy_per_provider": limits}})
    assert exc.value.code == "CONFIG_INVALID" and "max_busy_per_provider" in exc.value.message
    assert path.read_bytes() == before

    edited = json.loads(before)
    edited["workers"]["max_busy_per_provider"] = limits
    path.write_text(json.dumps(edited), encoding="utf-8")
    with pytest.raises(AutoDispatchError) as exc:
        Config.load(h.state)
    assert exc.value.code == "CONFIG_INVALID"


def test_config_set_busy_limit_cli_and_shipped_default(h: Harness):
    assert Config.load(h.state).get("workers.max_busy_per_provider") == {"claude": 1, "agy": 2}
    code, bad = h.run_cli("config", "set", "workers.max_busy_per_provider.claude", "0")
    assert code != 0 and bad["error"] == "CONFIG_INVALID", bad
    code, _ = h.run_cli("config", "set", "workers.max_busy_per_provider.claude", "2")
    assert code == 0
    assert Config.load(h.state).get("workers.max_busy_per_provider") == {"claude": 2, "agy": 2}


def test_config_set_repairs_a_saved_invalid_limit_without_relaxing_validation(h: Harness):
    path = h.state / "config.json"
    previous = json.loads(path.read_bytes())
    previous["workers"]["max_busy_per_provider"] = {"claude": 0, "agy": 3}
    path.write_text(json.dumps(previous), encoding="utf-8")
    before = path.read_bytes()
    code, error = h.run_cli("config", "set", "workers.max_busy_per_provider.agy", "2")
    assert code != 0 and error["error"] == "CONFIG_INVALID"
    assert path.read_bytes() == before
    code, result = h.run_cli("config", "set", "workers.max_busy_per_provider.claude", "2")
    assert code == 0 and result["ok"]
    previous["workers"]["max_busy_per_provider"]["claude"] = 2
    assert json.loads(path.read_bytes()) == previous
    assert Config.load(h.state).get("workers.max_busy_per_provider") == {"claude": 2, "agy": 3}


def test_unreadable_wait_reason_cannot_abort_the_turn(h: Harness, monkeypatch):
    task = thin.create_session(h.ctx, str(h.repo), "queue")
    turn = thin.submit(h.ctx, task["task_id"], "code", "run")
    for raw in ("{", "[]", '{"waiting_for": 10}'):
        h.store.ex("UPDATE commands SET result_json=? WHERE turn_id=?", (raw, turn))
        assert tasks.queued_wait_reason(h.store, turn) is None
    query = h.store.q1

    def broken_diagnostic(sql, args=()):
        if "SELECT result_json FROM commands" in sql:
            raise sqlite3.OperationalError("transient read error")
        return query(sql, args)

    monkeypatch.setattr(h.store, "q1", broken_diagnostic)
    assert tasks.queued_wait_reason(h.store, turn) is None
    h.start_controller()
    assert h.wait_turn(turn)["status"] == "COMPLETED"


def test_thin_session_refuses_audited_commit_and_accept_steps(h: Harness):
    task = thin.create_session(h.ctx, str(h.repo), "request")
    for invoke in (
        lambda: tasks.snapshot(h.ctx, task["task_id"]),
        lambda: tasks.decide(h.ctx, task["task_id"], "accept", "must not accept thin work", h.base_sha),
        lambda: tasks.integrate(h.ctx, task["task_id"], h.base_sha, True),
    ):
        with pytest.raises(AutoDispatchError) as exc:
            invoke()
        assert exc.value.code == "THIN_TASK"
    assert gitops.head_sha(h.repo) == h.base_sha
    assert count(h, "snapshots") == count(h, "decisions") == 0


def test_unexpected_controller_exit_preserves_unknown_instead_of_canceling(h: Harness, monkeypatch):
    ctl = Controller(h.state, Config.load(h.state))
    failures = []

    def run_and_capture():
        try:
            ctl.run()
        except RuntimeError as exc:
            failures.append(str(exc))

    h.ctl = ctl
    h.ctl_thread = threading.Thread(target=run_and_capture, daemon=True)
    h.ctl_thread.start()
    h.wait_until(lambda: h.store.lease()["state"] == "RUNNING" and ctl.epoch is not None)
    task = thin.create_session(h.ctx, str(h.repo), "interrupted request")
    ready, release = h.root / "crash-ready", h.root / "crash-release"
    turn_id = thin.submit(h.ctx, task["task_id"], "code",
                          f"CMD:WRITE|app.py|PARTIAL\\n\nCMD:WAIT_FILE|{ready}|{release}")
    h.wait_until(ready.exists)

    def crash():
        raise RuntimeError("injected controller failure")

    monkeypatch.setattr(ctl, "process_commands", crash)
    result = h.wait_turn(turn_id)
    h.wait_until(lambda: not h.ctl_thread.is_alive())
    assert failures == ["injected controller failure"]
    assert result["status"] == "OUTCOME_UNKNOWN", result
    assert (h.repo / "app.py").read_text(encoding="utf-8") == "PARTIAL\n"
    assert gitops.head_sha(h.repo) == h.base_sha
    with pytest.raises(AutoDispatchError) as exc:
        thin.submit(h.ctx, task["task_id"], "code", "must reconcile before continuing")
    assert exc.value.code == "OUTCOME_UNKNOWN_PENDING"
    assert count(h, "turns") == 1 and len(h.launches()) == 1


def test_explicit_cancel_still_cancels_and_preserves_partial_work(h: Harness):
    h.start_controller()
    task = thin.create_session(h.ctx, str(h.repo), "cancelable request")
    ready, release = h.root / "cancel-ready", h.root / "cancel-release"
    turn_id = thin.submit(h.ctx, task["task_id"], "code",
                          f"CMD:WRITE|app.py|PARTIAL\\n\nCMD:WAIT_FILE|{ready}|{release}")
    h.wait_until(ready.exists)
    tasks.cancel(h.ctx, task["task_id"], "explicit user cancellation")
    result = h.wait_turn(turn_id)
    assert result["status"] == "CANCELED" and result["gate"] == "CANCELED", result
    h.wait_until(lambda: h.store.q1("SELECT state FROM workers WHERE worker_id=?", (result["worker_id"],))["state"] == "DEAD")
    assert h.store.task(task["task_id"])["status"] == "CANCELED"
    assert (h.repo / "app.py").read_text(encoding="utf-8") == "PARTIAL\n"
    assert gitops.head_sha(h.repo) == h.base_sha
    assert count(h, "turns") == 1 and len(h.launches()) == 1


def test_presend_inspection_failure_terminates_cli_without_model_delivery(h: Harness, monkeypatch):
    def fail_baseline(*args, **kwargs):
        raise OSError("injected baseline read failure")

    monkeypatch.setattr(thin, "capture_baseline", fail_baseline)
    h.start_controller()
    exit_code, result = delegate(h, "code", "CMD:WRITE|app.py|MUST NOT BE DELIVERED")
    assert exit_code != 0 and result["ok"] is False, result
    assert result["status"] == "REJECTED" and result["gate"] == "FAIL_DISPATCH", result
    assert "baseline read failure" in result["error"]
    assert (h.repo / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"
    assert count(h, "turns") == 1
    turn = h.store.q1("SELECT sent_at, acked FROM turns WHERE turn_id=?", (result["turn_id"],))
    assert turn["sent_at"] is None and not turn["acked"]


def test_prethin_database_migration_preserves_audited_work_and_unknown_turns(h: Harness):
    tasks.activate(h.ctx, str(h.repo), None)
    old = tasks.create_task(h.ctx, str(h.repo), "legacy request", "Existing audited work", None,
                            "reject", new_id("request"))
    task_before = h.store.task(old["task_id"])
    turn_id = h.inject_turn(old["task_id"], "claude", "implement", "OUTCOME_UNKNOWN", "legacy partial work")
    turn_before = h.store.q1("SELECT * FROM turns WHERE turn_id=?", (turn_id,))
    # Reproduce the immediately preceding database layout, with its existing rows intact.
    h.store.ex("ALTER TABLE tasks DROP COLUMN mode")
    h.store.ex("UPDATE meta SET value='2' WHERE key='schema_version'")
    h.store.close()
    h.store = open_store(h.state)
    h.ctx = tasks.Ctx(h.state, h.cfg, h.store)

    migrated = h.store.task(old["task_id"])
    assert migrated["mode"] == "audited"
    assert {k: v for k, v in migrated.items() if k != "mode"} == {
        k: v for k, v in task_before.items() if k != "mode"
    }
    assert h.store.q1("SELECT * FROM turns WHERE turn_id=?", (turn_id,)) == turn_before
    assert h.store.q1("SELECT value FROM meta WHERE key='schema_version'")["value"] == "3"
    with pytest.raises(AutoDispatchError) as exc:
        thin.submit(h.ctx, old["task_id"], "code", "must not convert existing audited work")
    assert exc.value.code == "NOT_THIN_SESSION"
    reopened = open_store(h.state)
    try:
        assert reopened.task(old["task_id"])["mode"] == "audited"
        assert reopened.q1("SELECT * FROM turns WHERE turn_id=?", (turn_id,)) == turn_before
    finally:
        reopened.close()
    assert h.launches() == []


def test_claude_preflight_requires_exact_high_not_xhigh(h: Harness, monkeypatch):
    # Isolate the supported effort choice while preserving the fake CLI's normal
    # version, required flags and first-party OAuth metadata responses.
    monkeypatch.setattr(preflight, "api_env_present", lambda provider: [])
    source = h.fake_py.read_text(encoding="utf-8")
    old_choices = "--restricted --effort low|high|xhigh"
    assert old_choices in source
    h.fake_py.write_text(source.replace(old_choices, "--restricted --effort low|high"), encoding="utf-8")
    high_only = preflight.check_claude(h.cfg)
    high_checks = {c["name"]: c["status"] for c in high_only.checks}
    assert high_only.status == "PASS"
    assert high_checks["effort_choice"] == high_checks["auth"] == "PASS"

    h.fake_py.write_text(source.replace(old_choices, "--restricted --effort low|xhigh"), encoding="utf-8")
    xhigh_only = preflight.check_claude(h.cfg)
    xhigh_checks = {c["name"]: c["status"] for c in xhigh_only.checks}
    assert xhigh_only.status == "BLOCKED"
    assert xhigh_checks["effort_choice"] == "BLOCKED"
    assert xhigh_checks["auth"] == xhigh_checks["help_flags"] == "PASS"
    assert xhigh_only.facts["auth_meta"] == high_only.facts["auth_meta"]
    assert h.launches() == []  # only --version/--help/auth metadata commands ran


def test_record_context_range_freezes_selected_lines_instead_of_a_project_dump(h: Harness):
    from autodispatch import record_apply, record_context

    f = h.repo / "할인 조건.js"
    f.write_bytes("private before\r\ncode.trim()\r\n  할인 20%\r\ncap\r\nprivate after".encode("utf-8-sig"))
    log = h.repo / "result.log"
    log.write_bytes(b"test => exit 0, 2 passed\n")
    readme = h.repo / "README.md"
    readme.write_text("existing\nmore private lines", encoding="utf-8")
    h.start_controller()
    code, rec = h.run_cli(
        "delegate", "record", "--project", str(h.repo), "--context-only", "--structured",
        "--message-file", message_file(h, "CMD:DOCS|NOTES.md|# Usage\\n"), "--context-file", str(log),
        "--context-range", "할인 조건.js:3-4", "--context-range", "./할인 조건.js:2-3",
        "--context-range", "README.md:1-1")
    assert code == 0 and rec["ok"] and rec["context_only"] and rec["structured"], rec
    turn = h.store.q1("SELECT * FROM turns WHERE turn_id=?", (rec["turn_id"],))
    sent = Path(turn["message_path"]).with_suffix(".sent.txt").read_text(encoding="utf-8")
    assert "할인 20%" not in sent and "more private" not in sent
    full, excerpt = json.loads(sent.splitlines()[-1])["files"]
    assert Path(full["path"]).read_bytes() == log.read_bytes()
    f.write_bytes(b"changed later")
    payload = Path(excerpt["path"]).read_bytes()
    assert payload.decode().splitlines() == ["[할인 조건.js:2-4]", "code.trim()", "  할인 20%", "cap",
                                           "[README.md:1-1]", "existing"]
    assert excerpt["sha256"] == record_context.sha256_bytes(payload)
    # A partial README must never supply the base for replacing the complete file.
    assert set(record_apply._turn_manifest_hashes(turn)) == {os.path.normcase(str(log.resolve()))}
    assert not list(h.repo.glob(".nexus-captures-*"))


def test_record_context_range_rejects_unsafe_or_partial_reads_before_launch(h):
    (h.repo / "private.key").write_bytes(b"do not read")
    (h.repo / "mixed.py").write_bytes(b"ok\n\0")
    (h.repo / "large.py").write_bytes(b"x" * 40000)
    (h.repo / "one.py").write_bytes(b"ok\n")
    for path in ("private.key:1-1", "mixed.py:1-1", "large.py:1-1", "one.py:1-2",
                 "../one.py:1-1", str(h.repo / "one.py") + ":1-1", "one.py:2-1", "one.py:1-",
                 "one.py:0-1", "one.py:alt:1-1", ".git/config:1-1"):
        code, problem = h.run_cli("delegate", "record", "--project", str(h.repo), "--context-only",
                                  "--message-file", message_file(h, "write notes"),
                                  "--context-range", "one.py:1-1", "--context-range", path)
        assert code and problem["error"].startswith(("CONTEXT_", "BAD_CONTEXT_")), (path, problem)
    for args in [("code",), ("research", "--context-only"), ("record",)]:
        code, problem = h.run_cli("delegate", *args, "--project", str(h.repo),
                                  "--message-file", message_file(h, "bad scope"),
                                  "--context-range", "one.py:1-1")
        assert code and problem["error"].startswith("BAD_CONTEXT_"), problem
    assert not h.launches()


def test_cli_delegate_record_diff_filter_flags_and_validation(h: Harness):
    (h.repo / "styles.css").write_text("body { margin: 0; }\n", encoding="utf-8")
    (h.repo / "app.py").write_text("VALUE = 99\n", encoding="utf-8")
    h.start_controller()

    # Rejects diff filter flags without --from-git-diff or on delegate code before starting providers.
    code, err = h.run_cli("delegate", "record", "--project", str(h.repo),
                          "--message-file", message_file(h, "need diff"),
                          "--diff-exclude", "*.css")
    assert code != 0 and err["error"] == "BAD_CONTEXT_ARGS", err
    code, err2 = h.run_cli("delegate", "record", "--project", str(h.repo),
                           "--message-file", message_file(h, "conflict"),
                           "--from-git-diff", "--diff-stat-only", "--diff-exclude", "*.css")
    assert code != 0 and err2["error"] == "BAD_CONTEXT_ARGS", err2
    code, err3 = h.run_cli("delegate", "code", "--project", str(h.repo),
                           "--message-file", message_file(h, "bad kind"),
                           "--diff-stat-only")
    assert code != 0 and err3["error"] == "BAD_CONTEXT_KIND", err3
    for kind, flags, why in (
        ("record", [], "BAD_CONTEXT_ARGS"),
        ("record", ["--from-git-diff", "--diff-stat-only"], "BAD_CONTEXT_ARGS"),
        ("research", ["--from-git-diff"], "BAD_CONTEXT_KIND"),
        ("code", [], "BAD_CONTEXT_KIND"),
    ):
        code, error = h.run_cli("delegate", kind, "--project", str(h.repo),
                                "--message-file", message_file(h, "summary"), "--diff-summary", *flags)
        assert code != 0 and error["error"] == why, error
    assert h.launches() == []

    # Valid --from-git-diff --diff-exclude --structured runs cleanly and trims CSS body from snapshot.
    code, rec = h.run_cli(
        "delegate", "record", "--project", str(h.repo),
        "--context-only", "--from-git-diff", "--structured",
        "--diff-exclude", "*.css",
        "--message-file", message_file(h, 'CMD:DOCS|README.md|# Clean docs\\n'),
    )
    assert code == 0 and rec["ok"] is True and rec["structured"] is True, rec
    assert "structured proposal only" in rec["note"]
    snap = next((h.ctx.task_dir(rec["session"]) / "shared").rglob("01.txt")).read_text(encoding="utf-8")
    assert "VALUE = 99" in snap
    assert "margin: 0" not in snap
    assert "- filtered: styles.css (" in snap

    # Structured prompt uses schema contract instead of conflicting fenced-json instructions.
    sent_prompt = Path(h.ctx.task_dir(rec["session"]) / "turns" / f"{rec['turn_id']}.message.sent.txt").read_text(
        encoding="utf-8"
    )
    assert "schema-validated JSON" in sent_prompt
    assert "emit ONE ```json block" not in sent_prompt


@pytest.mark.parametrize("kind,log,extra,keep_tests,keep_css", [
    ("record", "pytest\n8 passed", [], False, False),
    ("record", "pytest\n1 failed", [], False, False),
    ("record", "verification pending", [], True, True),
    ("record", None, [], True, True),
    ("record", "pytest\n8 passed", ["--diff-path", "**"], True, True),
    ("record", "pytest\n8 passed", ["--diff-summary", "--diff-path", "**"], False, False),
    ("record", "pytest\n8 passed", ["--diff-summary", "--diff-path", "**", "--diff-path", "theme.css"], False, True),
    ("record", "pytest\n8 passed", ["--diff-summary", "--diff-exclude", "scratch/**"], False, False),
    ("record", "verification pending", ["--diff-summary", "--diff-path", "**"], True, True),
    ("research", "pytest\n8 passed", [], True, True),
])
def test_auto_selection_requires_a_record_with_observed_results(h, kind, log, extra, keep_tests, keep_css):
    (h.repo / "app.py").write_text("VALUE = 99\n", encoding="utf-8")
    (h.repo / "test_app.py").write_text("assert VALUE == 99\n", encoding="utf-8")
    (h.repo / "theme.css").write_text("body { margin: 0; }\n", encoding="utf-8")
    text = "Attribute implementation-owned verification to Claude and independent verification to Codex."
    evidence = ["--context-file", message_file(h, log)] if log else []
    h.start_controller()
    code, rec = h.run_cli(
        "delegate", kind, "--project", str(h.repo), "--context-only", "--from-git-diff",
        "--message-file", message_file(h, text), *evidence, *extra,
    )
    assert code == 0 and rec["ok"], rec
    snap = next((h.ctx.task_dir(rec["session"]) / "shared").rglob("01.txt"))
    body = snap.read_text(encoding="utf-8")
    assert "VALUE = 99" in body and "test_app.py" in body and "theme.css" in body
    assert ("assert VALUE == 99" in body) == keep_tests
    assert ("margin: 0" in body) == keep_css
    if log:
        assert snap.with_name("02.txt").read_text(encoding="utf-8") == log


def test_compact_activity_strips_workspace_prefix():
    ws = r"D:\Works\outputs\sample-project" if os.name == "nt" else "/tmp/sample-project"
    target = os.path.join(ws, "src", "app.js")
    assert thin._compact_activity(f"tool:Edit {target}", ws) == f"tool:Edit {os.path.join('src', 'app.js')}"
    assert thin._compact_activity("tool:read_file", ws) == "tool:read_file"
    assert thin._compact_activity(None, ws) == ""


def test_thin_claude_system_guides_workspace_local_artifacts_and_failure_consistency():
    from autodispatch import prompts

    assert "inside the working directory" in prompts.THIN_CLAUDE_SYSTEM
    assert "Read` is confined to `cwd`" in prompts.THIN_CLAUDE_SYSTEM
    assert "failure paths consistent" in prompts.THIN_CLAUDE_SYSTEM
    assert "Never lose user data silently" in prompts.THIN_CLAUDE_SYSTEM
    assert "tools you judge right for this project" in prompts.THIN_CLAUDE_SYSTEM
    assert "failed and affected checks first" in prompts.THIN_CLAUDE_SYSTEM
    assert "cover the integrated change" in prompts.THIN_CLAUDE_SYSTEM
    for phrase in ("new or changed UI", "active view", "competing writes", "visible controls remain reachable"):
        assert phrase in prompts.THIN_CLAUDE_SYSTEM
    assert "intentionally hidden boxes" in prompts.THIN_CLAUDE_SYSTEM
    assert "Codex owns its host controls" in prompts.THIN_CLAUDE_SYSTEM
    assert "Stop temporary services you started" in prompts.THIN_CLAUDE_SYSTEM
    assert "Collect required agent results before handoff" in prompts.THIN_CLAUDE_SYSTEM
    assert "Independent agents and checks can still run in parallel" in prompts.THIN_CLAUDE_SYSTEM
    assert "Never stage, commit" in prompts.THIN_CLAUDE_SYSTEM


def test_skill_default_flow_keeps_additions_verbatim_and_evidence_compact():
    root = Path(installer.detect_source_layout()["skill_src"])
    skill = (root / "SKILL.md").read_text(encoding="utf-8")
    flow = skill.split("## Default flow", 1)[1].split("\n## ", 1)[0]
    addition = next(line for line in flow.splitlines() if line.startswith("3. "))
    assert "verbatim and at once" in addition and "never summarize, rewrite" in addition
    # A full-body override in the default path defeats automatic evidence selection.
    assert "--diff-path" not in flow
    assert "delegate record --session" in skill and "--from-git-diff --diff-summary" in skill
    assert '--diff-path "**"' in (root / "references" / "commands.md").read_text(encoding="utf-8")
    # Every role plans its own verification for the user's project.
    assert "original file directly" in addition and "entire addition" in addition
    assert "combined output" in flow and "per host response" in flow
    assert "test filenames and caveats in the log" in flow
    assert "only relevant UTF-8 ranges" in flow and "--diff-exclude" in flow
    assert "Read only relevant files and ranges" in prompts.THIN_CLAUDE_SYSTEM
    assert "Read only needed evidence once" in prompts.THIN_GEMINI_SYSTEM
    assert "use your own review and verification abilities" in flow
    assert "prescribes no fixed checklist" in skill
    assert "new or changed UI" in skill and "known baseline" in (root / "references/browser.md").read_text(encoding="utf-8")
    assert skill.count("## Agent-native verification") == 1


def test_ui_review_covers_rapid_transitions_and_persisted_identity():
    from autodispatch import prompts

    skill = Path(installer.detect_source_layout()["skill_src"]) / "SKILL.md"
    verification = skill.read_text(encoding="utf-8").split("## Agent-native verification", 1)[1].split("\n## ", 1)[0]
    browser = (skill.parent / "references/browser.md").read_text(encoding="utf-8")
    assert "(references/browser.md)" in verification
    for guidance in (browser, prompts.THIN_CLAUDE_SYSTEM):
        assert "rapid re-entry" in guidance
        assert "identity and count after reload" in guidance
        assert "clipping and overlap inside components" in guidance
        assert "keyboard focus" in guidance and "delayed events" in guidance
        for term in ("digit splits", "corrupt records", "duplicate IDs"):
            assert term in guidance
    for term in ("lost acknowledgements", "before retry or rollback", "baseline", "invalid derived values"):
        assert term in browser
    assert "uncertain readback" in prompts.THIN_CLAUDE_SYSTEM
    assert "revisions and confirmed targets before commit" in prompts.THIN_CLAUDE_SYSTEM
    assert "review_hint" in browser and "report gaps" in verification


def test_first_parallel_process_lookups_share_one_api(monkeypatch):
    """Two threads loading the Win32 API at once used to mix ctypes types and fail."""
    from autodispatch import procutil

    def look(start, found, errors):
        start.wait(timeout=10)
        try:
            found.append(procutil.process_identity(os.getpid()))
        except Exception as exc:  # noqa: BLE001 - reported from the main thread
            errors.append(repr(exc))

    for _ in range(20):
        monkeypatch.setattr(procutil, "_WIN", {})
        start, found, errors = threading.Barrier(8), [], []
        threads = [threading.Thread(target=look, args=(start, found, errors)) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert errors == [] and len(found) == 8 and len(set(found)) == 1
        if procutil.IS_WINDOWS:
            assert found[0] is not None


@pytest.mark.parametrize("use_log", [True, False])
def test_detached_controller_stays_detached_if_breakaway_is_denied(tmp_path, monkeypatch, use_log):
    from types import SimpleNamespace
    from autodispatch import procutil

    calls = []

    def fake_spawn(argv, **opts):
        calls.append(opts)
        if len(calls) == 1:
            raise OSError("job does not allow breaking away")
        return SimpleNamespace(pid=123)

    monkeypatch.setattr(procutil, "IS_WINDOWS", True)
    monkeypatch.setattr(procutil.subprocess, "Popen", fake_spawn)
    log = str(tmp_path / "controller.log") if use_log else None
    assert procutil.spawn_detached(["controller"], str(tmp_path), log_path=log) == 123
    flags = procutil.DETACHED_PROCESS | procutil.CREATE_NEW_PROCESS_GROUP
    assert [c["creationflags"] for c in calls] == [flags | procutil.CREATE_BREAKAWAY_FROM_JOB, flags]
    assert all(not c["shell"] and c["stdin"] == subprocess.DEVNULL for c in calls)
    stream = calls[0]["stdout"]
    assert all(c["stdout"] == c["stderr"] == stream for c in calls)
    assert stream.closed if use_log else stream == subprocess.DEVNULL


def test_check_turn_delta_detects_staging_only_index_changes_without_reverting(h: Harness):
    task = thin.create_session(h.ctx, str(h.repo), "check partial staging")
    source = h.repo / "app.py"
    source.write_bytes(b"STAGED = 1\n")
    gitops.git(["add", "app.py"], h.repo)
    source.write_bytes(b"STAGED = 1\nLOCAL = 2\n")
    deny = tasks.writer_policy(h.cfg, "claude")["deny"]

    # 1. Pre-existing staged file left untouched is NOT flagged.
    before = thin.capture_baseline(str(h.repo), deny)
    untouched = thin.check_turn_delta(h.ctx, task, before, "claude")
    assert untouched["ok"] is True and untouched["changed"] == [] and untouched["staged_changed"] == []

    # 2. Re-staging without changing working-tree bytes IS detected as INDEX_CHANGED, without reverting index.
    gitops.git(["add", "app.py"], h.repo)
    staged_now = gitops.git(["show", ":app.py"], h.repo)
    assert staged_now == "STAGED = 1\nLOCAL = 2\n"
    report = thin.check_turn_delta(h.ctx, task, before, "claude")
    assert report["ok"] is False
    assert "app.py" in report["changed"]
    assert report["staged_changed"] == ["app.py"]
    assert {"path": "app.py", "reason": "INDEX_CHANGED"} in report["violations"]
    assert gitops.git(["show", ":app.py"], h.repo) == staged_now

    # 3. Unstaging a staged file is also detected.
    before_unstage = thin.capture_baseline(str(h.repo), deny)
    gitops.git(["reset", "HEAD", "--", "app.py"], h.repo)
    unstaged = thin.check_turn_delta(h.ctx, task, before_unstage, "claude")
    assert unstaged["ok"] is False and unstaged["staged_changed"] == ["app.py"]
    assert {"path": "app.py", "reason": "INDEX_CHANGED"} in unstaged["violations"]


def test_claude_policy_denies_credential_files(h: Harness):
    from autodispatch.policy import check_paths

    pol = tasks.writer_policy(h.cfg, "claude")
    res = check_paths(str(h.repo), ["credentials.json", "nested/secrets.json", ".npmrc", ".pypirc"],
                      pol["allow"], pol["deny"])
    assert res["ok"] is False
    assert {v["path"] for v in res["violations"]} == {"credentials.json", "nested/secrets.json", ".npmrc", ".pypirc"}


def test_compact_index_preserves_legacy_and_staged_delete(h):
    task = thin.create_session(h.ctx, str(h.repo), "baseline")
    deny = tasks.writer_policy(h.cfg, "claude")["deny"]
    initial = thin.capture_baseline(str(h.repo), deny)
    assert initial["index"] == {} and initial["index_base"] == h.base_sha
    legacy = dict(initial, index=gitops.index_entries(h.repo))
    del legacy["index_base"]
    assert thin.check_turn_delta(h.ctx, task, legacy, "claude")["ok"]
    gitops.git(["rm", "--cached", "app.py"], h.repo)
    for baseline in (initial, legacy):
        assert thin.check_turn_delta(h.ctx, task, baseline, "claude")["staged_changed"] == ["app.py"]
    previous = thin.capture_baseline(str(h.repo), deny)
    assert previous["index"] == {"app.py": []}
    assert thin.check_turn_delta(h.ctx, task, previous, "claude")["ok"]
    gitops.git(["add", "app.py"], h.repo)
    assert thin.check_turn_delta(h.ctx, task, previous, "claude")["staged_changed"] == ["app.py"]


def test_unborn_index_and_mode_only_changes(h):
    repo = h.root / "new-project"
    repo.mkdir()
    gitops.git(["init"], repo)
    (repo / "app.py").write_bytes(b"new\n")
    before = thin.capture_baseline(str(repo), [])
    assert before["head"] is None and before["index"] == {}
    gitops.git(["add", "app.py"], repo)
    assert thin.turn_delta(str(repo), before, [])["staged_changed"] == ["app.py"]
    gitops.git(["commit", "-m", "new"], repo, identity=True)
    before = thin.capture_baseline(str(repo), [])
    gitops.git(["update-index", "--chmod=+x", "app.py"], repo)
    assert thin.turn_delta(str(repo), before, [])["staged_changed"] == ["app.py"]


@pytest.mark.parametrize("source, enabled", [
    ("window.addEventListener('storage', refresh);", True),
    ('addEventListener("storage", onRemote);', True),
    ('const bus = new BroadcastChannel("events");', True),
    ('const bus = new window.BroadcastChannel("events");', True),
    ('navigator.locks.request(lock, save);', True),
    ('navigator?.locks?.request(lock, save);', True),
    ('// navigator.locks.request(lock, save);', False),
    ('"new window.BroadcastChannel()";', False),
    ('window.onstorage = event => redraw(event);', True),
    ('window.onstorage = null;', False),
    ('window?.addEventListener("storage", refresh);', True),
    ('window.addEventListener("storage", null);', False),
    ('window.addEventListener("storage", undefined, false);', False),
    ('// window.addEventListener("storage", refresh)', False),
    ('const sample = "window.onstorage = refresh";', False),
    ('localStorage.getItem("storage");', False),
    ('bus.addEventListener("storage", handle);', False),
    ('window.addEventListener("load", refresh);', False),
])
def test_sync_review_is_conditional_and_separate_from_dialog_review(source, enabled):
    assert thin._review_signals("screen.js", source.encode()) == (False, enabled)
    assert thin._review_signals("tests/screen.js", source.encode()) == (False, False)
    assert thin._review_signals("screen.min.js", source.encode()) == (False, False)


def test_sync_hint_shares_baseline_reads_and_combines_with_dialog_without_changing_gate(h):
    task = thin.create_session(h.ctx, str(h.repo), "review delivery")
    source = h.repo / "view.js"
    source.write_bytes(b"window.onstorage = repaint;")
    before = thin.capture_baseline(str(h.repo), tasks.writer_policy(h.cfg, "claude")["deny"])
    turn = {"role": "claude", "context_json": json.dumps({"baseline": before})}
    ctl = SimpleNamespace(ctx=h.ctx)
    assert "client_sync" not in Controller._thin_writer_report(ctl, turn, task)
    source.write_bytes(b"window.onstorage = redraw; dialog.onclose = done; dialog.showModal();")
    post = Controller._thin_writer_report(ctl, turn, task)
    assert post["client_sync"] is post["dialog_reentry"] is True
    turn_id, _, _ = receipt_fixture(h, post=post)
    receipt = thin.result_view(h.ctx, turn_id)
    assert receipt["ok"] and receipt["gate"] == "PASS" and "verification_warning" not in receipt
    assert "reopen" in receipt["review_hint"] and "checkUpdates" in receipt["review_hint"]
    assert "redraw" not in receipt["review_hint"] and h.launches() == []


def test_review_scope_reuses_product_bytes_and_only_marks_relevant_changes(h):
    task = thin.create_session(h.ctx, str(h.repo), "ordinary UI change")
    before = thin.capture_baseline(str(h.repo), [])
    for name, data in {
        "ui.css": "button {font-size:1rem}",
        "storage.js": "const load = () => JSON.parse(localStorage.getItem('data'));",
        "modal.js": "window.onstorage=load; dlg.showModal(); dlg.onclose=reset;",
        "tests/foo.js": "JSON.parse(localStorage.getItem('input'))",
    }.items():
        path = h.repo / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(data, encoding="utf-8")
    turn = {"role": "claude", "context_json": json.dumps({"baseline": before})}
    post = Controller._thin_writer_report(SimpleNamespace(ctx=h.ctx), turn, task)
    k = thin.review.scope(post)
    assert set(k) == {"reopen", "sync", "focus", "scale", "history"}
    primary, _, _ = receipt_fixture(h, post=post)
    receipt = thin.result_view(h.ctx, primary)
    assert all(label in receipt["review_hint"] for label in k)
    assert receipt["ok"] and "verification_warning" not in receipt
    # This is the last writer receipt before a one-shot, frozen record.
    # Reconcile existing checks here, not via another model or after a draft.
    brief = thin.brief_receipt(receipt)
    assert "before drafting" in brief["note"] and "assertions" in brief["note"]
    assert "not reviewed" in brief["note"] and "review_gaps" not in brief
    assert not h.launches()
    before = thin.capture_baseline(str(h.repo), [])
    (h.repo / "unrelated.py").write_text("print('hello')", encoding="utf-8")
    assert not thin.review.scope(thin.turn_delta(str(h.repo), before, [], review=True))
    plain, _, _ = receipt_fixture(h, post={})
    assert "before drafting" not in thin.result_view(h.ctx, plain)["note"]


@pytest.mark.parametrize("path", ["a.test.css", "demo.min.css", "tests/ui.css", "vendor/panel.js",
                                  ".nexus-captures-demo/a.html", "dist/main.js", "src/main.md"])
def test_review_skips_generated_and_unrelated_sources(path):
    data = b"@media(min-width:42em){}; JSON.parse(localStorage.getItem(key))"
    assert thin.review.signals(path, data)[2:] == (False, False)


def test_local_review_matches_only_positive_counts_in_evidence_with_failure_precedence():
    check = thin.review.evidence
    wanted = ["reopen", "sync", "focus", "scale", "history"]
    def file(name, content, **kw):
        return dict(source_path=name, data=content.encode(), **kw)
    examples = "Expected:\nnexus-check history 3 passed\n\n"
    sources = [file("notes.md", "nexus-check history 2 passed"),
               file("patch.log", "nexus-check history 2 passed", kind="git_diff"),
               file("fake.log", examples),
               file("verdict.log", "\n".join(["nexus-check reopen 2 passed", "nexus-check focus 0 passed",
                                             "nexus-check sync 1 failed", "nexus-check sync 2 passed",
                                             "textIssues checkReturn 1 passed", "a nexus-check history 1 passed",
                                             "nexus-check history 1 passed ?", "nexus-check scale 1 passed",
                                             "nexus-check unknown 1 failed"]))]
    result = check(wanted, sources)
    assert result == {"missing": ["focus", "history"], "failed": ["sync"]}
    assert check(wanted, sources[::-1]) == result
    assert check(["scale"], sources) == {}
    assert check(["scale"], []) == {"missing": ["scale"]}
    assert check([], sources) == {}


def test_review_gaps_are_session_local_nonblocking_and_do_not_reach_record_provider(h):
    task = thin.create_session(h.ctx, str(h.repo), "test")
    session = task["task_id"]
    h.store.notice(session, "turn_finished", "example", status="COMPLETED", gate="PASS",
                   role="claude", turn_kind="code", review_targets=["sync", "focus", "history"])
    h.store.notice(session, "turn_finished", "joined", joined_to="example", turn_kind="code")
    h.store.notice("another-session", "turn_finished", "elsewhere", status="COMPLETED", gate="PASS",
                   role="claude", turn_kind="code", review_targets=["scale"])
    from autodispatch.record_context import load_sources
    path = h.repo / "result.log"
    path.write_text("nexus-check sync 2 passed\nnexus-check focus 1 failed\n", encoding="utf-8")
    tid = thin.submit(h.ctx, session, "record", "Brief", context_sources=load_sources([str(path)]))
    row = h.store.q1("SELECT * FROM turns WHERE turn_id=?", (tid,))
    assert thin.turn_context(row)["review_gaps"] == {"missing": ["history"], "failed": ["focus"]}
    message = Path(row["message_path"]).read_text(encoding="utf-8")
    assert '"review_gaps"' not in message and "history" not in message
    assert thin.result_view(h.ctx, tid)["review_gaps"] == {"missing": ["history"], "failed": ["focus"]}
    assert not h.launches()


def test_review_combines_adjacent_deltas_but_not_failed_or_stale_ones(h):
    task = thin.create_session(h.ctx, str(h.repo), "revision")
    session = task["task_id"]
    def note(label, status="COMPLETED"):
        h.store.notice(session, "turn_finished", "event", status=status, gate="PASS",
                       turn_kind="code", review_targets=[label])
    note("history")
    record = h.inject_turn(session, "gemini", "record", "COMPLETED")
    h.store.update("turns", {"turn_id": record}, {"gate": "PASS"})
    h.store.notice(session, "turn_finished", record, turn_kind="record")
    note("sync")
    note("reopen")
    note("scale", "FAILED")
    assert set(thin.review.pending(h.store, session)) == {"reopen", "sync", "focus"}
    assert not thin.review.pending(h.store, "unknown-session")


def test_followups_reuse_the_verified_shell_recipe_without_repeating_it(tmp_path):
    tools = ["Bash", "PowerShell", "Write"]
    task = {"worktree": str(tmp_path)}
    body = "  Keep this verbatim\r\n\n[Follow-up] embedded text\n"
    first = prompts.thin_claude_turn(task, body, True, tools=tools)
    later = prompts.thin_claude_turn(task, body, False, tools=tools)
    assert "Bash:" in first and "PowerShell:" in first
    assert later.startswith("[Follow-up]") and later.endswith("\n\n" + body)
    assert "nexus-check-" not in later and len(later) - len(body) < 90
    assert not list(tmp_path.iterdir())
    assert "unchanged captures" in prompts.THIN_CLAUDE_SYSTEM
    assert "Prefer Edit for unique matches" in prompts.THIN_CLAUDE_SYSTEM
    assert "Reuse helpers" in later.split("\n\n", 1)[0]
    assert "Edit changed sections" in later and "check counts/failures" in prompts.THIN_CLAUDE_SYSTEM


def test_python_cli_roundtrip_has_no_browser_review_tax(h):
    """Native checks and record handoff work without a browser, Node or tagged counts."""
    h.start_controller()
    session = None
    for code in ("import sys\\nprint(sum(map(int, sys.argv[1:])))",
                 "import argparse\\np = argparse.ArgumentParser()\\n"
                 "p.add_argument('values', nargs='+', type=int)\\nprint(sum(p.parse_args().values))"):
        target = ["--project", str(h.repo)] if session is None else ["--session", session]
        rc, result = h.run_cli("delegate", "code", *target, "--brief", "--message-file",
                               message_file(h, "CMD:WRITE|sum_cli.py|" + code))
        assert rc == 0 and result["ok"] and session in (None, result["session"])
        assert not {"review_hint", "review_ranges", "review_gaps"} & result.keys()
        session = result["session"]
    helper = Path(installer.detect_source_layout()["skill_src"]) / "scripts/checks.py"
    cmd = [sys.executable, str(helper), sys.executable, "sum_cli.py", "-3", "10", ":::",
           sys.executable, "sum_cli.py", "7", "2"]
    checked = subprocess.run(cmd, cwd=h.repo, capture_output=True, timeout=15, check=True)
    assert [(r["exit"], r["tail"]) for r in json.loads(checked.stdout)["results"]] == [(0, "7"), (0, "9")]
    invalid = subprocess.run([sys.executable, "sum_cli.py", "not-a-number"], cwd=h.repo,
                             capture_output=True, timeout=10)
    assert invalid.returncode == 2 and not invalid.stdout
    log = h.repo / "test.log"
    log.write_bytes(b"3 passed\n")
    rc, docs = delegate(h, "record", "CMD:DOCS|docs/cli.md|Three checks passed.\\n", session,
                        context_only=True, context_files=[str(log)])
    assert rc == 0 and docs["ok"] and "review_gaps" not in docs
    assert "Three checks passed." in Path(docs["result_text_path"]).read_text(encoding="utf-8")
    assert not (h.repo / "docs/cli.md").exists()


def test_real_controller_relays_scopes_once_and_keeps_evidence_local(h):
    h.start_controller()
    script = "window.onstorage=update; dialog.showModal(); dialog.onclose=reset;"
    rc, code = delegate(h, "code", "CMD:WRITE|modal.js|" + script)
    assert rc == 0 and code["ok"] and "checkReturn" in code["review_hint"]
    assert set(thin.review.pending(h.store, code["session"])) == {"sync", "reopen", "focus"}
    log = h.repo / "checks.log"
    log.write_bytes(b"nexus-check reopen 2 passed\nnexus-check sync 1 failed\n")
    rc, docs = delegate(h, "record", "CMD:DOCS|docs/story.md|Report\\n", code["session"],
                        context_only=True, context_files=[str(log)])
    assert rc == 0 and docs["ok"] and docs["review_gaps"] == {"failed": ["sync"], "missing": ["focus"]}
    assert thin.review.pending(h.store, code["session"]) == []
    assert len(h.launches()) == 2


@pytest.mark.parametrize("name,data", [
    ("ui.css", b"/* @media (width < 900px) {p{ font-size:2em }} */"),
    ("ui.scss", b"// font-size: 1em\np { color: red }"),
    ("view.js", b"// JSON.parse(localStorage.getItem('x'))"),
    ("view.js", b"const demo = 'JSON.parse(sessionStorage.getItem(name))'"),
    ("view.js", b"return JSON.parse(body); /* cache.getItem(key) */"),
    ("page.css", b".message:after { content: 'font-size:1px' }"),
    ("view.js", b"JSON.parse(payload); cache.getItems()"),
])
def test_advisory_ignores_comment_string_and_inexact_api_names(name, data):
    assert thin.review.signals(name, data)[2:] == (False, False)


def test_storage_and_css_hints_survive_spacing_and_real_declarations():
    assert thin.review.signals("page.css", b"/* note */ @container card (max-width: 20em) {}")[2:] == (True, False)
    assert thin.review.signals("store.ts", b"const s=storage?.getItem(k); JSON . parse (s)")[2:] == (False, True)
    assert thin.review.signals("store.ts", b"const s=JSON.parse(sessionStorage[k]);")[2:] == (False, True)


def test_review_ranges_include_separate_store_after_all_categories_are_seen(h):
    base = thin.capture_baseline(str(h.repo), [])
    (h.repo / "a.css").write_text("@media(width < 30em){}\n\n@media(width > 40em){}\n\n@media(width > 60em){}")
    code = ("window.onstorage=refresh;", "d.showModal();", "d.close();",
            "sessionStorage.getItem('pref');", "JSON.parse(settings);")
    (h.repo / "b.js").write_text(("\n" * 12).join(code))
    (h.repo / "store.js").write_text("let d=JSON.parse(store.getItem(key));\nstore.setItem(key,d);")
    (h.repo / "store.test.js").write_text("let d=JSON.parse(store.getItem(key));\nstore.setItem(key,d);")
    spans = thin.turn_delta(str(h.repo), base, [], review=True)["review_ranges"]
    assert len(spans) <= 8 and "store.js:1-2" in spans
    assert not any("test.js" in item for item in spans)


@pytest.mark.parametrize("placement", [
    "first", "last", "inline", "separate-writer", "local-pref", "many-styles",
    "early-settings", "late-settings", "inline-settings",
])
def test_saturated_review_keeps_the_write_readback_and_close_handler(h, placement):
    base = thin.capture_baseline(str(h.repo), [])
    padding = "\n" * 14
    (h.repo / "b.css").write_text(padding.join(
        f"@media(width < {width}em){{}}" for width in (25, 40, 55)))
    screen = padding.join((
        "JSON.parse(sessionStorage.getItem(pref)); sessionStorage.setItem(pref, value);",
        "if (panel.open) panel.close();", "panel.showModal();",
        "panel.addEventListener('close', () => opener.focus());", "window.onstorage=refresh;",
    ))
    write = "db.setItem(k, next);\nconst verified = db.getItem(k);"
    store = padding.join(("JSON.parse(raw);", "const data=db.getItem(k);", write))
    if placement == "local-pref":
        screen = screen.replace("sessionStorage", "localStorage")
    settings = "JSON.parse(localStorage.getItem(pref)); localStorage.setItem(pref, value);"
    if placement == "early-settings":
        (h.repo / "settings.js").write_text(settings)
    if placement in {"late-settings", "inline-settings"}:
        store += padding + settings
    if placement == "many-styles":
        for i in range(10):
            (h.repo / f"c{i}.css").write_text(f"@media(width < {i + 30}em){{}}")
    if placement in {"inline", "inline-settings"}:
        screen += padding + store
    else:
        name = "a.js" if placement == "first" else "z.js"
        (h.repo / name).write_text(write if placement == "separate-writer" else store)
    (h.repo / "ui.js").write_text(screen)
    (h.repo / "a.test.js").write_text(store)
    (h.repo / "y.js").write_text('const sample = "db.setItem(k,v); db.getItem(k)";')
    post = thin.turn_delta(str(h.repo), base, [], review=True)
    spans = post["review_ranges"]
    assert len(spans) <= 8 and len(" ".join(spans).encode()) <= 512
    lines = []
    for span in spans:
        path, bounds = span.split(":")
        assert path not in {"a.test.js", "y.js"}
        lo, hi = map(int, bounds.split("-"))
        lines.extend((h.repo / path).read_text().splitlines()[lo-1:hi])
    text = "\n".join(lines)
    for mark in ("const verified", "db.setItem", "opener.focus()", "onstorage", "@media", "showModal()", "panel.close()"):
        assert mark in text, (placement, mark, spans)


def test_review_ranges_point_to_verified_changes_once_without_reopening_or_leaking_source(h, monkeypatch):
    task = thin.create_session(h.ctx, str(h.repo), "review anchors")
    src = h.repo / "ui.js"
    src.write_text("dialog.showModal(); dialog.onclose = clear;", encoding="utf-8")
    base = thin.capture_baseline(str(h.repo), [])
    code = ("// prior\n" * 6 + "window.onstorage=update;\n" + "// separate\n" * 9
            + "const old = JSON.parse(localStorage.getItem('sensitive'));\n")
    src.write_bytes(code.replace("\n", "\r\n").encode())
    (h.repo / "panel.css").write_bytes(b"p{font-size:1em}\n/* @media print {} */\n@media(max-width:33rem){}\n")
    (h.repo / "tests").mkdir(exist_ok=True)
    (h.repo / "tests/check.js").write_bytes(b"window.onstorage=update;")
    reads = []
    original = Path.read_bytes

    def record(path):
        if path == src:
            reads.append(path)
        return original(path)

    monkeypatch.setattr(Path, "read_bytes", record)
    turn = {"role": "claude", "context_json": json.dumps({"baseline": base})}
    post = Controller._thin_writer_report(SimpleNamespace(ctx=h.ctx), turn, task)
    assert reads == [src]
    spans = post["review_ranges"]
    assert spans == ["panel.css:3-3", "ui.js:4-10", "ui.js:14-17"]
    assert "sensitive" not in json.dumps(post)
    root, _, proof = receipt_fixture(h, post=post)
    result = thin.result_view(h.ctx, root)
    assert result["review_ranges"] == spans and "ranges.py" in result["next"]
    assert "Skip full dumps" in result["next"] and "--once" in result["next"]
    assert "checks.py --get" in result["next"] and "http.server" in result["next"]
    assert "Use [remaining] args" in result["next"] and len(result["next"]) <= 235
    assert "--remaining" not in result["next"]
    assert result["next"].index("--context-range") < result["next"].index("--from-git-diff")
    assert "checkUpdates" in result["review_hint"] and "checkBreakpoints" in result["review_hint"]
    saved = json.loads(proof.read_text(encoding="utf-8"))
    proof.write_text(json.dumps(dict(saved, turn_id=root)), encoding="utf-8")
    one = h.inject_turn(result["session"], "claude", "code", "COMPLETED")
    h.store.update("turns", {"turn_id": one}, {
        "gate": "PASS", "result_path": str(proof), "context_json": json.dumps({"joined_to": root})})
    assert "review_ranges" not in thin.result_view(h.ctx, one)
    assert "review_ranges" not in thin.turn_delta(str(h.repo), base, [], review=False)
    assert "review_ranges" not in thin.turn_delta(str(h.repo), thin.capture_baseline(str(h.repo), []), [], review=True)


def test_storage_prompts_are_conditional_and_fit_the_existing_review_budget():
    review = thin.review
    sync = review.hint(review.scope({"client_sync": True}))
    history = review.hint(review.scope({"stored_records": True}))
    assert "revert" in sync and "reset" in sync and "checkHistory" not in sync
    assert "checkHistory" in history and "checkIsolation" in history and "checkStale" not in history
    assert review.hint(review.scope({})) == ""
    assert len(review.hint(["reopen", "sync", "focus", "scale", "history"]).encode()) <= 320


def test_short_review_hints_skip_uncertain_or_overlong_code_and_never_expand_the_budget():
    spans = []
    for name in ("tests/check.js", "../a.js", "sub/../a.js", "a;cmd.js", "-opt.js", "a'file.js", ".env.js",
                 "project/.env.js", "project/.git/code.js"):
        thin.review.signals(name, b"window.onstorage=sync;", anchors=spans)
    for source in (b"// window.onstorage=sync;", b"window.onstorage=sync;" + b"x" * 26000,
                   b"window.onstorage=sync;\n" + b"a\n" * 524288,
                   b"function unrelated(){return JSON.parse(x)}"):
        thin.review.signals("main.js", source, anchors=spans)
    assert spans == []
    thin.review.signals("main.js", b"dialog.onclose=clear;\ndialog.showModal();\n", anchors=spans)
    assert spans == ["main.js:1-2"]
    for i in range(32):
        thin.review.signals("sub/" + "x" * 40 + str(i) + ".js", b"window.onstorage=sync;", anchors=spans)
    assert 1 < len(spans) <= 8 and len(" ".join(spans).encode()) <= 512


def test_brief_cli_keeps_evidence_and_actions_and_resumes_in_one_session(h):
    h.start_controller()
    body = "CMD:WRITE|panel.js|const log = JSON.parse(localStorage.getItem('x'));"
    rc, short = h.run_cli("delegate", "code", "--project", str(h.repo),
                          "--message-file", message_file(h, body), "--brief")
    assert rc == 0 and short["gate"] == "PASS" and short["ok"]
    full = thin.result_view(h.ctx, short["turn_id"])
    assert short == thin.brief_receipt(full)
    assert short["review_ranges"] == ["panel.js:1-1"]
    assert short["changed_files"] == ["panel.js"]
    assert "workspace" not in short and "result_path" not in short
    for k in ("workspace", "result_path", "checks", "denials", "violations"):
        assert k in full
    for k in ("session", "turn_id", "model", "effort", "accounting_turn_id", "evidence_path",
              "result_text_path", "gate", "status", "note", "next", "review_hint"):
        assert short[k] == full[k]
    assert len(json.dumps(short)) < len(json.dumps(full))
    rc, other = delegate(h, "code", "CMD:WRITE|panel.js|kept", session=full["session"])
    assert rc == 0 and other["session"] == short["session"] and other["workspace"] == full["workspace"]


def test_brief_never_masks_denials_failures_unknown_results_or_nonempty_diagnostics():
    base = {"status": "COMPLETED", "gate": "PASS", "ok": True, "workspace": "cwd",
            "result_path": "full", "result_text_path": "text", "evidence_path": "proof",
            "denials_count": 0, "denials": [], "checks": {"verdict": "unknown"},
            "changed_files_truncated": True, "delivery_ms": {"send_to_start": None, "submit_to_send": 8},
            "review_gaps": {"missing": ["sync"]}, "record_warning": "inspect",
            "verification_warning": "inspect", "future_diagnostic": False, "pending_code_turns": ["pending"]}
    short = thin.brief_receipt(base)
    assert not set(short) & {"denials", "denials_count", "workspace"}
    for key, value in base.items():
        if key not in {"denials", "denials_count", "workspace"}:
            assert short[key] == value
    for diff in ({"gate": "PASS_WITH_DENIALS"}, {"status": "OUTCOME_UNKNOWN"}, {"ok": False},
                 {"denials_count": 1}, {"violations": ["forbidden"]}, {"error": "error"},
                 {"response_included": True}, {"evidence_path": None}, {"gate": "UNKNOWN"}):
        expanded = {**base, **diff}
        assert thin.brief_receipt(expanded) == expanded
    assert thin.brief_receipt({"ok": True}) == {"ok": True}
    assert "workspace" in base


def test_brief_and_preview_cannot_be_combined_before_submission(tmp_path):
    from autodispatch import cli
    with pytest.raises(SystemExit) as info:
        cli.build_parser().parse_args(["delegate", "code", "--message-file", "x", "--project", str(tmp_path),
                                       "--brief", "--include-response"])
    assert info.value.code == 2


def test_one_session_carries_runner_exits_without_copying_scratch_or_claiming_ui_coverage(h):
    """Cross the code → addition → independent check → read-only record boundary."""
    h.start_controller()
    init = "CMD:WRITE|panel.js|window.onstorage=sync;const r=JSON.parse(localStorage.getItem('cache'));"
    code, first = h.run_cli("delegate", "code", "--project", str(h.repo),
                            "--message-file", message_file(h, init), "--brief")
    assert code == 0 and first["ok"] and "checkCommit" in first["review_hint"]
    session = first["session"]
    followup = "  추가 요청 ! %\r\nCMD:WRITE|panel.css|@media(max-width: 640px){button{width:77px}}\r\n"
    extra = h.root / "add-계속.txt"
    extra.write_bytes(followup.encode("utf-8"))
    code, second = h.run_cli("delegate", "code", "--session", session, "--message-file", str(extra), "--brief")
    assert code == 0 and second["session"] == session and "checkBreakpoints" in second["review_hint"]
    msg = h.store.q1("SELECT message_path FROM turns WHERE turn_id=?", (second["turn_id"],))
    sent = Path(msg["message_path"]).with_suffix(".sent.txt").read_bytes().decode("utf-8")
    assert sent.endswith("\n\n" + followup) and sent.count(followup) == 1
    # Test source, prior console output and a protected file must stay out of a normal summary.
    (h.repo / "panel.test.cjs").write_bytes(b"// omit-test-body\n")
    (h.repo / ".env").write_bytes(b"OMIT=private-setting\n")
    (h.repo / "extra.js").write_bytes(b"// retain-primary-body\n" * 1800)
    helper = Path(installer.detect_source_layout()["skill_src"]) / "scripts/checks.py"
    for status in (1, 0):
        proc = subprocess.run([sys.executable, str(helper), sys.executable, "-c",
                               f"print('local-only'); raise SystemExit({status})"],
                              capture_output=True, cwd=h.repo, timeout=15)
        assert proc.returncode == status
        run = json.loads(proc.stdout)
        proof = h.repo / run["dir"] / run["evidence"]
        assert f"exit={status}" in proof.read_text(encoding="utf-8")
    code, rec = h.run_cli(
        "delegate", "record", "--session", session, "--context-only", "--from-git-diff",
        "--diff-summary", "--structured", "--brief", "--context-file", str(proof),
        "--message-file", message_file(h, "CMD:DOCS|NOTES.md|Verification summary only\\n"),
    )
    assert code == 0 and rec["ok"] and rec["session"] == session
    assert set(rec["review_gaps"]["missing"]) == {"history", "scale", "sync"}
    assert "failed" not in rec["review_gaps"] and not (h.repo / "NOTES.md").exists()
    snapshot = next((h.ctx.task_dir(session) / "shared").rglob("01.txt"))
    body = snapshot.read_bytes()
    assert b"retain-primary-body" in body and b"window.onstorage" in body
    assert b"panel.css" in body and b"panel.test.cjs" in body
    assert all(x not in body for x in (b"private-setting", b"local-only", b"omit-test-body", b"width:77px"))
    assert snapshot.with_name("02.txt").read_bytes() == proof.read_bytes()
    files = json.loads(snapshot.with_name("manifest.json").read_text(encoding="utf-8"))["files"]
    assert set(files[0]["sections"]) == {"panel.js", "extra.js"}
    assert len(h.launches()) == 2


@pytest.mark.parametrize("tagged", [False, True])
def test_native_record_scopes_and_scratch_stay_local_at_handoff(h, tagged):
    from autodispatch import record_context as rc
    task = thin.create_session(h.ctx, str(h.repo), "verify output")
    session = task["task_id"]
    h.store.notice(session, "turn_finished", "author", status="COMPLETED", gate="PASS", role="claude",
                   turn_kind="code", review_targets=["sync", "focus", "history"])
    folder = h.repo / (".nexus-captures-" + "b0" * 16)
    folder.mkdir()
    (folder / "draft.txt").write_bytes(b"temporary instruction\n")
    (h.repo / "logic.js").write_bytes(b"// changed logic\n")
    (h.repo / "style.css").write_bytes(b"/* theme */\n")
    (h.repo / "logic.test.js").write_bytes(b"// suite\n")
    note = folder / "evidence.log"
    note.write_bytes(b"Commands and caveats are in the final logs.\n")
    actual = folder / "final.log"
    actual.write_bytes(b"PASS [nexus:focus] done\nFAIL [nexus:sync] edit\nPASS [nexus:sync] other\n"
                       if tagged else b"PASS success button\nPASS peer edit\n2/2 independent scenarios passed\n")
    attachments = rc.load_sources([str(note), str(actual)])
    patch = rc.build_git_diff_source(h.repo, diff_summary=True, record_request="Update usage notes.",
                                    attachments=attachments)
    assert b"changed logic" in patch["data"]
    assert all(x not in patch["data"] for x in [b"temporary instruction", b"/* theme */", b"// suite"])
    tid = thin.submit(h.ctx, session, "record", "Write usage.", context_only=True,
                      context_sources=[patch, *attachments])
    row = h.store.q1("SELECT * FROM turns WHERE turn_id=?", (tid,))
    expected = ({"missing": ["history"], "failed": ["sync"]} if tagged
                else {"missing": ["sync", "focus", "history"]})
    assert thin.turn_context(row)["review_gaps"] == expected
    saved = Path(row["message_path"]).read_text(encoding="utf-8")
    assert json.loads(saved.splitlines()[-1])["files"][1]["source_path"] == str(note.resolve())
    outbound = prompts.thin_gemini_turn(task, saved, True, context_only=True, cwd="reader")
    assert "review_gaps" not in outbound and "peer edit" not in outbound and "temporary instruction" not in outbound
    assert folder.name not in outbound and "evidence.log" in outbound
    assert not h.launches()


def test_review_only_before_record_offline_and_retains_unresolved_results(h):
    session = thin.create_session(h.ctx, str(h.repo), "local")["task_id"]
    h.store.notice(session, "turn_finished", "example", status="COMPLETED", gate="PASS",
                   role="claude", turn_kind="code", review_targets=["sync", "reopen"])
    log = h.repo / "checks.log"
    log.write_bytes(b"nexus-check sync 3 failed\nPASS [nexus:reopen] checked escape\n")
    args = ["delegate", "record", "--session", session, "--review-only", "--context-file", str(log)]
    rc, preview = h.run_cli(*args)
    assert rc == 0 and preview["advisory"] is True
    assert preview["review_gaps"] == {"failed": ["sync"], "missing": ["focus"]}
    assert "escape" not in str(preview) and not h.launches()
    assert h.store.q("SELECT * FROM turns WHERE task_id=?", (session,)) == []
    h.start_controller()
    rc, rec = delegate(h, "record", "CMD:DOCS|docs/story.md|Report\\n", session,
                       context_only=True, context_files=[str(log)])
    assert rc == 0 and rec["review_gaps"] == preview["review_gaps"]
    log.write_bytes(b"nexus-check focus 2 passed\n")
    rc, rec = delegate(h, "record", "CMD:DOCS|docs/story.md|Report\\n", session,
                       context_only=True, context_files=[str(log)])
    assert rc == 0 and rec["review_gaps"] == {"failed": ["sync"]}
    log.write_bytes(b"nexus-check sync 1 passed\nnexus-check sync 1 failed\n")
    assert h.run_cli(*args)[1]["review_gaps"] == {"failed": ["sync"]}
    log.write_bytes(b"nexus-check sync 1 passed\n")
    assert h.run_cli(*args)[1]["review_gaps"] == {}
    # A preview never acknowledges a gap for a later invocation.
    log.write_bytes(b"6 passed\n")
    assert h.run_cli(*args)[1]["review_gaps"] == {"failed": ["sync"]}
    assert len(h.launches()) == 1  # same persistent worker for both actual drafts
    assert len(h.store.q("SELECT turn_id FROM turns WHERE task_id=? AND kind='record'", (session,))) == 2


def test_review_only_rejects_writer_or_unsupported_modes(h):
    session = thin.create_session(h.ctx, str(h.repo), "local")["task_id"]
    log = h.repo / "checks.log"
    log.write_bytes(b"2 passed\n")
    args = ["--review-only", "--session", session, "--context-file", str(log)]
    for kind, extra in [("code", []), ("research", []), ("record", ["--context-range", "a.js:1-5"]),
                        ("record", ["--from-git-diff"])]:
        assert h.run_cli("delegate", kind, *args, *extra)[0] != 0
    thin.submit(h.ctx, session, "code", "do work")
    rc, err = h.run_cli("delegate", "record", *args)
    assert rc and "CONTEXT_IN_FLIGHT" in str(err)
    assert not h.launches()


def test_failed_named_conditions_require_the_same_assertion_before_clearing(h):
    from autodispatch.record_context import load_sources
    session = thin.create_session(h.ctx, str(h.repo), "separate checks")["task_id"]
    h.store.notice(session, "turn_finished", "changed", status="COMPLETED", gate="PASS",
                   role="claude", turn_kind="code", review_targets=["sync"])
    source = h.repo / "assertions.log"
    source.write_bytes(b"FAIL [nexus:sync] shared starting revision\n"
                       b"not ok 3 - [nexus:sync] deleted peer returns\n")
    turn = thin.submit(h.ctx, session, "record", "draft", context_sources=load_sources([str(source)]))
    h.store.update("turns", {"turn_id": turn}, {"status": "COMPLETED", "gate": "PASS"})
    h.store.notice(session, "turn_finished", turn, turn_kind="record")
    stored = h.store.q1("SELECT context_json FROM turns WHERE turn_id=?", (turn,))["context_json"]
    assert "shared starting revision" not in stored and "deleted peer" not in stored
    assert json.loads(stored)["review_gaps"] == {"failed": ["sync"]}
    for fragment in [b"PASS [nexus:sync] sequential updates\n", b"nexus-check sync 2 passed\n",
                     b"PASS [nexus:sync] shared starting revision\n"]:
        source.write_bytes(fragment)
        result = thin.preview_review(h.ctx, session, [str(source)])
        assert result["review_gaps"] == {"failed": ["sync"]}
    verified = b"PASS [nexus:sync] shared starting revision\nok 6 - [nexus:sync] deleted peer returns\n"
    source.write_bytes(b"other\n" + verified)
    preview = thin.preview_review(h.ctx, session, [str(source)])
    assert preview["review_gaps"] == {}
    assert preview["observed"] == {"sync": {"file": 1, "line": 2, "result": "passed"}}
    assert "deleted peer" not in str(preview) and "shared starting" not in str(preview)
    source.write_bytes(verified + b"FAIL [nexus:sync] shared starting revision\n")
    preview = thin.preview_review(h.ctx, session, [str(source)])
    assert preview["review_gaps"] == {"failed": ["sync"]}
    assert preview["observed"]["sync"] == {"file": 1, "line": 3, "result": "failed"}
    assert not h.launches()


def test_read_only_status_distinguishes_turn_id_from_session_without_redirect(h):
    task = thin.create_session(h.ctx, str(h.repo), "status")
    session = task["task_id"]
    turn = h.inject_turn(session, "claude", "code", "SENT")
    rc, fail = h.run_cli("status", "--task", turn)
    assert rc and fail["error"] == "UNKNOWN_TASK"
    assert fail["details"] == {"task_id": session, "turn_id": turn} and "--task" in fail["message"]
    rc, good = h.run_cli("status", "--task", session)
    assert not rc and good["active_turns"][0]["turn_id"] == turn
    rc, absent = h.run_cli("status", "--task", "not-a-turn")
    assert rc and absent["error"] == "UNKNOWN_TASK" and not absent.get("details")
    assert not h.launches()
