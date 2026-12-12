"""End-to-end role-routing, writer-exclusion, gating and lifecycle tests for Nexus.

Uses real temporary git repositories, real SQLite state, and real Controller /
PersistentWorker / CLI execution with only provider CLI executables mocked by a
small local Python script.  No live provider calls.
"""
from __future__ import annotations

import concurrent.futures
import contextlib
import io
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from autodispatch import cache, cli, gitops, preflight, prompts, support, tasks, thin, views
from autodispatch.config import Config, write_user_config
from autodispatch.controller import Controller
from autodispatch.procutil import process_identity
from autodispatch.store import open_store
from autodispatch.util import AutoDispatchError, canonical_json, new_id, now

FAKE_PROVIDER_SRC = r'''
import json, os, sys, time, uuid
from pathlib import Path

sys.stdin.reconfigure(encoding="utf-8")
sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)

provider = sys.argv[1]
launch_log = Path(sys.argv[2])
args = sys.argv[3:]

state_dir = launch_log.parent
env_log = state_dir / "env.ndjson"
if env_log.exists():
    with env_log.open("a", encoding="utf-8") as log:
        log.write(json.dumps([provider, args[0], os.environ.get("AGY_CLI_DISABLE_AUTO_UPDATE")]) + "\n")
if args[:1] == ["--version"]:
    sys.stdout.write("2.1.339\n" if provider == "claude" else "1.4.2\n")
    sys.exit(0)
if args[:1] == ["--help"]:
    if provider == "claude":
        sys.stdout.write(
            "--input-format --output-format --resume --session-id --permission-prompts "
            "--restricted --effort low|high|xhigh --strict-mcp-config --mcp-config --tools "
            "--settings --append-system-prompt --model --allowedTools --add-dir "
            "--replay-user-messages\n"
        )
    else:
        sys.stdout.write(
            "--input-format --output-format --conversation --model --effort low|high|xhigh "
            "--settings --mode --add-dir --disable-slash-commands\n"
        )
    sys.exit(0)
if provider == "agy" and args[:1] == ["models"]:
    mf = state_dir / "agy_models.txt"
    if mf.exists():
        txt = mf.read_text(encoding="utf-8")
        if txt.strip() == "__EXIT_ERROR__":
            sys.stderr.write("simulated agy models failure\n")
            sys.exit(2)
        sys.stdout.write(txt)
    else:
        sys.stdout.write("gemini-4-neon-xhigh\n")
    sys.exit(0)
if provider == "agy" and args[:1] == ["usage"]:
    sys.stdout.write(json.dumps({"window": "5h", "utilization": 0.1}) + "\n")
    sys.exit(0)
if provider == "claude" and args[:2] == ["auth", "status"]:
    af = state_dir / "claude_auth.json"
    if af.exists():
        txt = af.read_text(encoding="utf-8")
        if txt.strip() == "__EXIT_ERROR__":
            sys.stderr.write("simulated claude auth failure\n")
            sys.exit(2)
        sys.stdout.write(txt)
    else:
        sys.stdout.write(json.dumps({"loggedIn": True, "authMethod": "oauth", "apiProvider": "firstParty"}) + "\n")
    sys.exit(0)

def arg(flag):
    for i, a in enumerate(args):
        if a == flag and i + 1 < len(args):
            return args[i + 1]
    return None

def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=True) + "\n")
    sys.stdout.flush()

model = arg("--model") or ""
settings_path = arg("--settings")
settings = json.loads(Path(settings_path).read_text(encoding="utf-8")) if settings_path and Path(settings_path).is_file() else None
with open(launch_log, "a", encoding="utf-8") as fh:
    fh.write(json.dumps({
        "provider": provider,
        "pid": os.getpid(),
        "cwd": os.getcwd(),
        "argv": args,
        "mode": arg("--mode"),
        "settings_path": settings_path,
        "settings": settings,
        "subagent_model_env": os.environ.get("CLAUDE_CODE_SUBAGENT_MODEL"),
        "force_subagent_env": os.environ.get("CLAUDE_CODE_SUBAGENT_MODEL_FORCE"),
        "background_model_env": os.environ.get("ANTHROPIC_DEFAULT_HAIKU_MODEL"),
        "legacy_background_env": os.environ.get("ANTHROPIC_SMALL_FAST_MODEL"),
    }) + "\n")

if provider == "claude":
    sid = arg("--resume") or arg("--session-id") or f"cs-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    tools_raw = arg("--tools") or ""
    tools = [t for t in tools_raw.split(",") if t]
    emit({
        "type": "system", "subtype": "init", "session_id": sid, "model": model,
        "cwd": os.getcwd(), "permissionMode": arg("--permission-mode") or "acceptEdits",
        "apiKeySource": "none", "tools": tools, "claude_code_version": "2.1.339",
    })
else:
    sid = arg("--conversation") or f"agy-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    emit({
        "event": "init",
        "init": {
            "conversation_id": sid, "model": model,
            "permission_mode": "request-review", "cwd": os.getcwd(),
        },
    })

hold_exit = None
search_total = {}
turn_no = 0
while True:
    raw = sys.stdin.readline()
    if not raw:
        break
    raw = raw.strip()
    if not raw:
        continue
    turn_no += 1
    msg = json.loads(raw)
    content = ((msg.get("message") or {}).get("content")) or ""
    if provider == "claude":
        emit({
            "type": "user", "uuid": msg.get("uuid"), "session_id": sid,
            "isReplay": True, "message": {"role": "user", "content": ""},
        })
    else:
        emit({
            "event": "step_update",
            "step_update": {
                "conversation_id": sid, "step_type": "user_input",
                "state": "DONE", "step_index": turn_no,
            },
        })

    resp = "done"
    fail = None
    for line in content.splitlines():
        if not line.startswith("CMD:"):
            continue
        body = line[4:]
        if body == "FAIL_RESULT":
            fail = "result"
        elif body == "FAIL_QUOTA":
            fail = "quota"
        elif body.startswith("WAIT_FILE|"):
            _, ready, go = body.split("|", 2)
            Path(ready).write_text("ready", encoding="utf-8")
            deadline = time.time() + 15.0
            while time.time() < deadline and not Path(go).exists():
                time.sleep(0.02)
        elif body.startswith("HOLD_EXIT|"):
            _, hold = body.split("|", 1)
            hold_exit = Path(hold)
        elif body.startswith("WRITE|"):
            _, rel, data = body.split("|", 2)
            target = Path(os.getcwd()) / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(data.replace("\\n", "\n"), encoding="utf-8")
        elif body.startswith("WRITE_ABS|"):
            _, absp, data = body.split("|", 2)
            target = Path(absp)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(data.replace("\\n", "\n"), encoding="utf-8")
        elif body.startswith("REVIEW|"):
            _, verdict, sha = body.split("|", 2)
            obj = {"protocol": "nexus/1", "kind": "review_result", "snapshot_sha": sha,
                   "verdict": verdict, "findings": []}
            resp = "```json\n" + json.dumps(obj) + "\n```"
        elif body == "DENY_TOOL" and provider == "agy":
            emit({
                "event": "step_update",
                "step_update": {
                    "conversation_id": sid, "step_type": "tool", "state": "ERROR",
                    "step_index": turn_no, "denied": True, "tool_info": {"name": "generate_image"},
                },
            })
        elif body.startswith("IMAGE|"):
            _, img = body.split("|", 1)
            obj = {"status": "generated" if img else "unavailable", "artifact_paths": [img] if img else [],
                   "source": "native-agy-generation", "license": "subject to the image provider's terms of service",
                   "image_model": "unknown", "prompt_used": "p", "notes": ""}
            resp = "```json\n" + json.dumps(obj) + "\n```"
        elif body.startswith("DOCS|"):
            _, rel, data = body.split("|", 2)
            obj = {"protocol": "nexus/1", "kind": "docs_export",
                   "files": [{"path": rel, "content": data.replace("\\n", "\n")}]}
            resp = "```json\n" + json.dumps(obj) + "\n```"

    if provider == "claude":
        if fail == "quota":
            emit({
                "type": "result", "subtype": "error_during_execution", "is_error": True,
                "session_id": sid, "result": "usage limit reached", "api_error_status": 429,
                "modelUsage": {model: {"inputTokens": 5, "outputTokens": 2, "provider": "firstParty"}},
            })
        elif fail:
            emit({
                "type": "result", "subtype": "error_during_execution", "is_error": True,
                "session_id": sid, "result": "simulated claude failure",
                "modelUsage": {model: {"inputTokens": 5, "outputTokens": 2, "provider": "firstParty"}},
            })
        else:
            usage = {model: {"inputTokens": 10, "outputTokens": 5, "provider": "firstParty"}}
            if "CMD:FOREIGN_SEARCH_USAGE" in content:
                usage["claude-haiku-5-5"] = {"inputTokens": 8, "outputTokens": 2, "webSearchRequests": 1,
                                             "provider": "firstParty"}
            for line in content.splitlines():
                if line.startswith("CMD:WEB_SEARCH|"):
                    found = line.split("|", 1)[1]
                    call = "toolu_" + uuid.uuid4().hex
                    emit({"type": "assistant", "uuid": str(uuid.uuid4()), "session_id": sid,
                          "message": {"role": "assistant", "model": model, "content": [
                              {"type": "tool_use", "id": call, "name": "WebSearch", "input": {"query": "q"}}]}})
                    emit({"type": "user", "uuid": str(uuid.uuid4()), "session_id": sid,
                          "message": {"role": "user", "content": [
                              {"type": "tool_result", "tool_use_id": call, "content": "links"}]}})
                    usage[found] = search_total[found] = {
                        "inputTokens": 8, "outputTokens": 2, "webSearchRequests": 1,
                        "provider": "firstParty", "canonicalModel": found}
            emit({
                "type": "result", "subtype": "success", "is_error": False, "session_id": sid,
                "result": resp, "modelUsage": {**usage, **search_total}, "model_usage_since_last_result": usage,
            })
    else:
        if fail == "quota":
            emit({
                "event": "result",
                "result": {
                    "conversation_id": sid, "status": "ERROR",
                    "error": "429 RESOURCE_EXHAUSTED: quota limit reached",
                    "response": "", "num_turns": turn_no, "duration_seconds": 0.05,
                },
            })
        elif fail:
            emit({
                "event": "result",
                "result": {
                    "conversation_id": sid, "status": "ERROR", "error": "simulated agy failure",
                    "response": "", "num_turns": turn_no, "duration_seconds": 0.05,
                },
            })
        else:
            emit({
                "event": "result",
                "result": {
                    "conversation_id": sid, "status": "SUCCESS", "response": resp,
                    "num_turns": turn_no, "duration_seconds": 0.05,
                    "usage": {"input_tokens": 10 * turn_no, "output_tokens": 5 * turn_no, "total_tokens": 15 * turn_no},
                },
            })

if hold_exit is not None:
    deadline = time.time() + 15.0
    while time.time() < deadline and not hold_exit.exists():
        time.sleep(0.02)
'''


class Harness:
    """Reusable temp git repo + SQLite state + fake provider launcher."""

    def __init__(self, tmp_path: Path):
        self.root = tmp_path
        self.repo = tmp_path / "repo"
        self.state = tmp_path / "state"
        self.state.mkdir(parents=True, exist_ok=True)
        self.fake_py = tmp_path / "fake_provider.py"
        self.fake_py.write_text(FAKE_PROVIDER_SRC, encoding="utf-8")
        self.launch_log = tmp_path / "launches.ndjson"
        self.repo.mkdir(parents=True, exist_ok=True)
        gitops.set_hooks_dir(self.state / "empty-hooks")
        gitops.git(["init"], self.repo)
        (self.repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
        (self.repo / "README.md").write_text("# Demo\n", encoding="utf-8")
        gitops.git(["add", "-A"], self.repo)
        gitops.git(["commit", "-m", "initial"], self.repo, identity=True)
        self.base_sha = gitops.head_sha(self.repo)
        write_user_config(self.state, {
            "claude": {"exe": [sys.executable, "-u", str(self.fake_py), "claude", str(self.launch_log)],
                       "user_settings_path": str(tmp_path / "claude-settings.json")},
            "agy": {"exe": [sys.executable, "-u", str(self.fake_py), "agy", str(self.launch_log)]},
            "controller": {"autostart": False, "poll_interval": 0.05},
            "workers": {"stop_grace_seconds": 10},
            "preflight": {"api_env_policy": "scrub"},
        })
        self.cfg = Config.load(self.state)
        self.store = open_store(self.state)
        self.ctx = tasks.Ctx(self.state, self.cfg, self.store)
        self._pf_seq = 0
        self.seed_preflight("claude", None, "PASS")
        self.seed_preflight("agy", "default", "PASS")
        self.store.touch_owner()
        self.ctl: Controller | None = None
        self.ctl_thread: threading.Thread | None = None

    def seed_preflight(self, provider: str, profile: str | None, status: str = "PASS",
                       auth_meta: dict | None = None) -> None:
        cfg_now = Config.load(self.state)
        report: dict = {
            "provider": provider,
            "profile": profile,
            "status": status,
            "binding": preflight.qualification_binding(cfg_now, provider, profile),
        }
        if provider == "claude":
            report["facts"] = {"auth_meta": auth_meta or {"loggedIn": True, "authMethod": "oauth",
                                                          "apiProvider": "firstParty"}}
        with self.store.tx():
            self.store.insert("preflight_runs", {
                "run_id": new_id("pf"), "provider": provider, "profile": profile, "status": status,
                "report_json": canonical_json(report),
                "created_at": now(),
            })

    def run_cli(self, *argv: str) -> tuple[int, dict]:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = cli.main(["--state-root", str(self.state), *argv])
        return code, json.loads(buf.getvalue())

    def start_controller(self) -> Controller:
        ctl = Controller(self.state, Config.load(self.state))
        t = threading.Thread(target=ctl.run, daemon=True)
        t.start()
        self.ctl = ctl
        self.ctl_thread = t
        self.wait_until(lambda: self.store.lease()["state"] == "RUNNING" and ctl.epoch is not None)
        return ctl

    def stop_controller(self) -> None:
        if self.ctl is not None:
            self.ctl.stop_event.set()
            if self.ctl_thread is not None:
                self.ctl_thread.join(timeout=15)
            self.ctl.store.close()
            self.ctl = None
            self.ctl_thread = None

    def close(self) -> None:
        self.stop_controller()
        self.store.close()

    def launches(self) -> list[dict]:
        if not self.launch_log.exists():
            return []
        return [json.loads(line) for line in self.launch_log.read_text(encoding="utf-8").splitlines() if line.strip()]

    @staticmethod
    def wait_until(pred, timeout: float = 12.0, step: float = 0.03):
        deadline = time.time() + timeout
        while time.time() < deadline:
            val = pred()
            if val:
                return val
            time.sleep(step)
        raise AssertionError("timed out waiting for condition")

    def wait_turn(self, turn_id: str, timeout: float = 12.0) -> dict:
        return self.wait_until(
            lambda: (r := self.store.q1("SELECT * FROM turns WHERE turn_id=?", (turn_id,)))
            and r["status"] not in ("QUEUED", "SENT") and r,
            timeout=timeout,
        )

    @staticmethod
    def review_obj(sha: str, verdict: str = "pass", findings: list | None = None,
                   summary: str = "Checked the diff, edge cases and tests for this exact snapshot.") -> dict:
        return {"protocol": "nexus/1", "kind": "review_result", "snapshot_sha": sha, "verdict": verdict,
                "summary": summary, "findings": findings or []}

    def codex_review(self, tid: str, sha: str, verdict: str = "pass", findings: list | None = None) -> dict:
        tasks.review_prepare(self.ctx, tid, sha)
        return tasks.review_record(self.ctx, tid, sha, self.review_obj(sha, verdict, findings))

    def claude_fix(self, tid: str, sha: str, message: str, **kw) -> dict:
        return tasks.submit_turn(self.ctx, tid, "claude", "fix", message, sha=sha, **kw)

    def inject_turn(self, tid: str, role: str, kind: str, status: str, message: str = "x",
                    sha: str | None = None, queue: bool = False) -> str:
        tid_u = new_id("u")
        msg = self.ctx.task_dir(tid) / "turns" / f"{tid_u}.message.txt"
        msg.parent.mkdir(parents=True, exist_ok=True)
        msg.write_text(message, encoding="utf-8")
        with self.store.tx():
            self.store.insert("turns", {
                "turn_id": tid_u, "task_id": tid, "role": role, "kind": kind,
                "idempotency_key": tid_u, "request_hash": "x", "input_delta_hash": "x",
                "message_path": str(msg), "msg_uuid": tid_u, "snapshot_sha": sha,
                "support_id": None, "status": status, "submitted_at": now(),
            })
            if queue:
                tasks.queue_command(self.store, "turn", tid, {}, tid_u)
        return tid_u

    def create_draft_snapshot(self, app_content: str = "VALUE = 2\\n") -> tuple[str, str]:
        tasks.activate(self.ctx, str(self.repo), None)
        t = tasks.create_task(self.ctx, str(self.repo), "Implement feature", "Demo", None, "reject", new_id("req"))
        tid = t["task_id"]
        u = tasks.submit_turn(self.ctx, tid, "claude", "implement", f"CMD:WRITE|app.py|{app_content}")
        done = self.wait_turn(u["turn_id"])
        assert done["status"] == "COMPLETED"
        snap = tasks.snapshot(self.ctx, tid)
        return tid, snap["sha"]


@pytest.fixture
def h(tmp_path: Path):
    harness = Harness(tmp_path)
    try:
        yield harness
    finally:
        harness.close()


def _norm(p: str) -> str:
    return os.path.normcase(os.path.realpath(p))


def test_claude_fix_routing_session_reuse_and_retired_gemini_code_routes(h: Harness):
    h.start_controller()
    tid, sha_a = h.create_draft_snapshot("VALUE = 2\\n")
    task = h.store.task(tid)
    wt = Path(task["worktree"])
    draft_turn = h.store.q1("SELECT turn_id, session_pk FROM turns WHERE task_id=? AND role='claude'", (tid,))
    sess0 = h.store.q1("SELECT session_pk, provider_session_id FROM sessions WHERE task_id=? AND role='claude'",
                       (tid,))
    turns_before = h.store.q1("SELECT COUNT(*) AS n FROM turns WHERE task_id=?", (tid,))["n"]

    # Retired Gemini code routes are refused at CLI and submission with routing guidance; nothing is queued.
    code, err = h.run_cli("gemini", "review", "--task", tid, "--sha", sha_a, "--message", "x", "--no-autostart")
    assert code == 1 and err["error"] == "ROLE_ROUTING_POLICY" and "review prepare" in err["message"]
    code, err = h.run_cli("gemini", "fix", "--task", tid, "--sha", sha_a, "--message", "x", "--no-autostart")
    assert code == 1 and err["error"] == "ROLE_ROUTING_POLICY" and "claude fix" in err["message"]
    for role, kind in (("gemini", "review"), ("gemini-fix", "fix")):
        with pytest.raises(AutoDispatchError) as exc:
            tasks.submit_turn(h.ctx, tid, role, kind, "x", sha=sha_a)
        assert exc.value.code == "ROLE_ROUTING_POLICY"
    assert h.store.q1("SELECT COUNT(*) AS n FROM turns WHERE task_id=?", (tid,))["n"] == turns_before

    # Claude implement/continue stay pre-snapshot only; claude fix needs --sha and an explicit fix decision.
    for kind in ("implement", "continue"):
        with pytest.raises(AutoDispatchError) as exc:
            tasks.submit_turn(h.ctx, tid, "claude", kind, "after snapshot")
        assert exc.value.code == "ROLE_ROUTING_POLICY" and "claude fix" in exc.value.message
    code, err = h.run_cli("claude", "fix", "--task", tid, "--message", "x", "--no-autostart")
    assert code == 1 and err["error"] == "SHA_REQUIRED"
    code, err = h.run_cli("claude", "fix", "--task", tid, "--sha", sha_a, "--message", "x", "--no-autostart")
    assert code == 1 and err["error"] == "BAD_TASK_STATE"

    # Local Codex review requests changes; Codex decides fix; the next hint routes to Claude.
    rec = h.codex_review(tid, sha_a, "changes_requested", [{
        "id": "F1", "severity": "high", "file": "app.py", "line": 1, "title": "wrong value", "evidence": "VALUE = 2"}])
    assert rec["reviewer"] == "codex" and Path(rec["artifact"]).is_file()
    dec = tasks.decide(h.ctx, tid, "fix", "fix review finding", sha=sha_a)
    assert dec["status"] == "FIX_PENDING" and dec["rounds_used"] == 1
    assert dec["next"].startswith(f"nexus claude fix --task {tid} --sha {sha_a}")

    code, fix_sub = h.run_cli("claude", "fix", "--task", tid, "--sha", sha_a,
                              "--message", "CMD:WRITE|app.py|VALUE = 3\\n", "--no-autostart")
    assert code == 0 and fix_sub["role"] == "claude" and fix_sub["kind"] == "fix"
    fix_done = h.wait_turn(fix_sub["turn_id"])
    assert fix_done["status"] == "COMPLETED" and fix_done["gate"] == "PASS"
    assert h.store.task(tid)["status"] == "RUNNING"  # writer cannot self-approve
    waited = views.wait(h.ctx, tid, 0, 0.1)
    fix_notices = [n for n in waited["notices"] if n.get("turn_id") == fix_sub["turn_id"]]
    assert {"turn_queued", "turn_sent", "turn_finished"} <= {n["kind"] for n in fix_notices}
    assert all(n.get("turn_kind") == "fix" for n in fix_notices if n["kind"] in ("turn_queued", "turn_sent", "turn_finished"))

    # Same Claude role/session/worker/worktree as the draft: one launch, one session row, same provider session.
    claude_l = [x for x in h.launches() if x["provider"] == "claude"]
    assert len(claude_l) == 1 and _norm(claude_l[0]["cwd"]) == _norm(task["worktree"])
    assert [x for x in h.launches() if x["provider"] == "agy"] == []
    sessions = h.store.q("SELECT * FROM sessions WHERE task_id=?", (tid,))
    assert [s["role"] for s in sessions] == ["claude"]
    assert sessions[0]["provider_session_id"] == sess0["provider_session_id"]
    assert fix_done["session_pk"] == draft_turn["session_pk"] == sess0["session_pk"]
    # The resumed-session fix prompt restates its target SHA, findings location and test rule.
    sent = Path(fix_done["message_path"]).with_suffix(".sent.txt").read_text(encoding="utf-8")
    assert f"target_snapshot_sha: {sha_a}" in sent and "reviews/" in sent and "never weaken" in sent
    assert "base_commit:" not in sent

    # Legacy queued Gemini review/fix turns are refused at dispatch: never replayed or re-routed.
    sha_b = tasks.snapshot(h.ctx, tid)["sha"]
    leg_rev = h.inject_turn(tid, "gemini", "review", "QUEUED", f"CMD:REVIEW|pass|{sha_b}", sha=sha_b, queue=True)
    r = h.wait_turn(leg_rev)
    assert r["status"] == "REJECTED" and r["gate"] == "ROLE_ROUTING_POLICY" and r["sent_at"] is None
    assert h.store.q1("SELECT COUNT(*) AS n FROM reviews WHERE task_id=? AND sha=?", (tid, sha_b))["n"] == 0
    tasks.decide(h.ctx, tid, "fix", "second fix", sha=sha_b)
    leg_fix = h.inject_turn(tid, "gemini-fix", "fix", "QUEUED", "CMD:WRITE|app.py|VALUE = 99\\n", sha=sha_b,
                            queue=True)
    r = h.wait_turn(leg_fix)
    assert r["status"] == "REJECTED" and r["gate"] == "ROLE_ROUTING_POLICY" and r["sent_at"] is None
    assert h.store.task(tid)["status"] == "FIX_PENDING"
    assert (wt / "app.py").read_text(encoding="utf-8") == "VALUE = 3\n"
    assert [x for x in h.launches() if x["provider"] == "agy"] == []

    # Blocked Claude preflight rejects the fix with PREFLIGHT; no fallback to another provider.
    h.seed_preflight("claude", None, "BLOCKED")
    u_blk = h.claude_fix(tid, sha_b, "CMD:WRITE|app.py|VALUE = 4\\n")
    done_blk = h.wait_turn(u_blk["turn_id"])
    assert done_blk["status"] == "REJECTED" and done_blk["gate"] == "PREFLIGHT"
    assert h.store.task(tid)["status"] == "FIX_PENDING"
    assert [x for x in h.launches() if x["provider"] == "agy"] == []
    assert (wt / "app.py").read_text(encoding="utf-8") == "VALUE = 3\n"


def test_transactional_writer_exclusion_unknown_stopping_and_wrong_base_blocks(h: Harness):
    ctl = h.start_controller()
    tid, sha_a = h.create_draft_snapshot("VALUE = 2\\n")
    wt = Path(h.store.task(tid)["worktree"])
    tasks.decide(h.ctx, tid, "fix", "round 1", sha=sha_a)

    # Stale SHA, dirty worktree and wrong-base HEAD are rejected before starting fix.
    with pytest.raises(AutoDispatchError) as exc:
        tasks.submit_turn(h.ctx, tid, "claude", "fix", "fix", sha=h.base_sha)
    assert exc.value.code == "STALE_SHA"

    (wt / "app.py").write_text("DIRTY\n", encoding="utf-8")
    with pytest.raises(AutoDispatchError) as exc:
        tasks.submit_turn(h.ctx, tid, "claude", "fix", "fix", sha=sha_a)
    assert exc.value.code == "DIRTY_WORKTREE"
    gitops.git(["checkout", "--", "app.py"], wt)

    (wt / "rogue.txt").write_text("x\n", encoding="utf-8")
    gitops.git(["add", "rogue.txt"], wt)
    gitops.git(["commit", "-m", "rogue"], wt, identity=True)
    with pytest.raises(AutoDispatchError) as exc:
        tasks.submit_turn(h.ctx, tid, "claude", "fix", "fix", sha=sha_a)
    assert exc.value.code == "WRONG_BASE"
    gitops.git(["reset", "--hard", sha_a], wt)

    # Concurrent transactional submission on FIX_PENDING admits exactly one writer turn.
    ready = h.root / "fix_ready"
    go = h.root / "fix_go"
    hold_exit = h.root / "fix_hold_exit"
    msg_a = f"CMD:WAIT_FILE|{ready}|{go}\nCMD:HOLD_EXIT|{hold_exit}\nCMD:WRITE|app.py|VALUE = 3\\n"
    msg_b = "CMD:WRITE|app.py|VALUE = 4\\n"

    def _try_submit(msg: str):
        local_store = open_store(h.state)
        local_ctx = tasks.Ctx(h.state, h.cfg, local_store)
        try:
            return tasks.submit_turn(local_ctx, tid, "claude", "fix", msg, sha=sha_a)
        except AutoDispatchError as e:
            return e.code
        finally:
            local_store.close()

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_try_submit, msg_a)
        f2 = pool.submit(_try_submit, msg_b)
        r1, r2 = f1.result(), f2.result()
    results = [r1, r2]
    wins = [r for r in results if isinstance(r, dict)]
    fails = [r for r in results if isinstance(r, str)]
    # The loser may also see BAD_TASK_STATE if the winner was already dispatched (FIX_PENDING -> RUNNING).
    assert len(wins) == 1 and len(fails) == 1
    assert fails[0] in ("TURN_IN_FLIGHT", "WRITER_IN_FLIGHT", "BAD_TASK_STATE")
    if isinstance(r1, dict):
        win_turn = r1["turn_id"]
    else:
        assert isinstance(r2, dict)
        assert h.wait_turn(r2["turn_id"])["status"] == "COMPLETED"
        sha_a = tasks.snapshot(h.ctx, tid)["sha"]
        tasks.decide(h.ctx, tid, "fix", "round 2", sha=sha_a)
        win_turn = tasks.submit_turn(h.ctx, tid, "claude", "fix", msg_a, sha=sha_a)["turn_id"]

    h.wait_until(ready.exists)
    # While the first fix is SENT (task is now RUNNING), an injected second Claude fix turn fails closed
    # as BAD_TASK_STATE with zero extra launches/sends and no unauthorized file change.
    claude_before_inj = len([x for x in h.launches() if x["provider"] == "claude"])
    inj_id = h.inject_turn(tid, "claude", "fix", "QUEUED", "CMD:WRITE|app.py|VALUE = 99\\n", sha=sha_a, queue=True)
    inj_done = h.wait_turn(inj_id)
    assert inj_done["status"] == "REJECTED" and inj_done["gate"] == "BAD_TASK_STATE"
    assert inj_done["sent_at"] is None and inj_done["worker_id"] is None
    assert len([x for x in h.launches() if x["provider"] == "claude"]) == claude_before_inj
    inj_msg = Path(inj_done["message_path"])

    go.write_text("go", encoding="utf-8")
    assert h.wait_turn(win_turn)["status"] == "COMPLETED"
    assert (wt / "app.py").read_text(encoding="utf-8") == "VALUE = 3\n"
    sha_b = tasks.snapshot(h.ctx, tid)["sha"]
    tasks.decide(h.ctx, tid, "fix", "round stopping", sha=sha_b)

    # Transactional and controller-level cross-writer exclusion: a legacy in-flight gemini-fix turn
    # still blocks Claude fix submission AND defers an injected Claude fix turn while task is FIX_PENDING.
    legacy_sent = h.inject_turn(tid, "gemini-fix", "fix", "SENT", "legacy", sha=sha_b)
    with pytest.raises(AutoDispatchError) as exc:
        tasks.submit_turn(h.ctx, tid, "claude", "fix", "blocked by legacy writer", sha=sha_b)
    assert exc.value.code == "WRITER_IN_FLIGHT"
    claude_before_xw = len([x for x in h.launches() if x["provider"] == "claude"])
    xw_id = h.inject_turn(tid, "claude", "fix", "QUEUED", "CMD:WRITE|app.py|VALUE = 88\\n", sha=sha_b, queue=True)
    time.sleep(0.25)
    xw_row = h.store.q1("SELECT status, sent_at FROM turns WHERE turn_id=?", (xw_id,))
    assert xw_row["status"] == "QUEUED" and xw_row["sent_at"] is None
    assert len([x for x in h.launches() if x["provider"] == "claude"]) == claude_before_xw
    assert (wt / "app.py").read_text(encoding="utf-8") == "VALUE = 3\n"
    assert h.store.task(tid)["status"] == "FIX_PENDING"
    with h.store.tx():
        h.store.update("turns", {"turn_id": xw_id}, {"status": "CANCELED", "finished_at": now()})
        h.store.ex("UPDATE commands SET status='CANCELED', finished_at=? WHERE turn_id=?", (now(), xw_id))
        h.store.update("turns", {"turn_id": legacy_sent}, {"status": "CANCELED", "finished_at": now()})

    # STOPPING ownership stays held until old worker exits; blocks submit_turn, start_worker and queued dispatch.
    w_fix = ctl._worker(tid, "claude")
    assert w_fix is not None
    old_wid = w_fix.worker_id
    old_sid = h.store.q1("SELECT provider_session_id FROM sessions WHERE task_id=? AND role='claude'",
                         (tid,))["provider_session_id"]
    ctl._stop_async(w_fix, "test stopping ownership")
    assert h.store.q1("SELECT state FROM workers WHERE worker_id=?", (old_wid,))["state"] == "STOPPING"
    assert h.store.q1("SELECT owner_worker_id FROM sessions WHERE task_id=? AND role='claude'",
                      (tid,))["owner_worker_id"] == old_wid
    with pytest.raises(AutoDispatchError) as exc:
        tasks.submit_turn(h.ctx, tid, "claude", "fix", "blocked while stopping", sha=sha_b)
    assert exc.value.code == "WORKER_STOPPING"
    with pytest.raises(AutoDispatchError) as exc:
        ctl.start_worker(h.store.task(tid), "claude", str(wt))
    assert exc.value.code == "WORKER_STOPPING"

    # Queued turn injected while STOPPING must defer (no overlapping session), then dispatch once DEAD.
    before_claude = len([x for x in h.launches() if x["provider"] == "claude"])
    def_id = h.inject_turn(tid, "claude", "fix", "QUEUED", "CMD:WRITE|app.py|VALUE = 5\\n", sha=sha_b, queue=True)
    time.sleep(0.2)
    assert h.store.q1("SELECT status FROM turns WHERE turn_id=?", (def_id,))["status"] == "QUEUED"
    assert len([x for x in h.launches() if x["provider"] == "claude"]) == before_claude

    hold_exit.write_text("release", encoding="utf-8")
    h.wait_until(lambda: h.store.q1("SELECT state FROM workers WHERE worker_id=?", (old_wid,))["state"] == "DEAD")
    assert h.wait_turn(def_id)["status"] == "COMPLETED"
    sess_after = h.store.q1("SELECT provider_session_id, resumes FROM sessions WHERE task_id=? AND role='claude'",
                            (tid,))
    assert sess_after["provider_session_id"] == old_sid and sess_after["resumes"] >= 1
    sha_c = tasks.snapshot(h.ctx, tid)["sha"]
    tasks.decide(h.ctx, tid, "extend_rounds", "extra rounds for test")
    tasks.decide(h.ctx, tid, "fix", "round unknown", sha=sha_c)

    # A legacy gemini-fix OUTCOME_UNKNOWN still blocks writer submission and requires explicit reconcile.
    unk_id = h.inject_turn(tid, "gemini-fix", "fix", "OUTCOME_UNKNOWN", str(inj_msg), sha=sha_c)
    with pytest.raises(AutoDispatchError) as exc:
        tasks.submit_turn(h.ctx, tid, "claude", "fix", "blocked by unknown", sha=sha_c)
    assert exc.value.code == "OUTCOME_UNKNOWN_PENDING"
    assert [u["turn_id"] for u in tasks.recover_view(h.ctx, tid)["unknown_turns"]] == [unk_id]

    # Reconciling as failed never blesses dirty edits as attributed.
    (wt / "app.py").write_text("FAILED_EDIT\n", encoding="utf-8")
    rec = tasks.reconcile(h.ctx, unk_id, "failed", "interrupted")
    assert rec["attributed"] is False
    assert gitops.worktree_fingerprint(wt) != h.store.task(tid)["attributed_fingerprint"]
    assert h.store.task(tid)["status"] == "FIX_PENDING"


def test_claude_fix_attribution_normal_snapshot_and_error_or_unauthorized_blocked(h: Harness):
    h.start_controller()
    tid, sha_a = h.create_draft_snapshot("VALUE = 2\\n")
    task = h.store.task(tid)
    wt = Path(task["worktree"])

    # Successful authorized Claude fix -> attributed -> normal snapshot without --accept-unattributed.
    tasks.decide(h.ctx, tid, "fix", "clean fix", sha=sha_a)
    u1 = tasks.submit_turn(h.ctx, tid, "claude", "fix", "CMD:WRITE|app.py|VALUE = 10\\n", sha=sha_a)
    assert h.wait_turn(u1["turn_id"])["status"] == "COMPLETED"
    snap_b = tasks.snapshot(h.ctx, tid)
    assert snap_b["new"] is True and snap_b["parent"] == sha_a
    assert h.store.task(tid)["status"] == "REVIEW_TEST"
    assert (wt / "app.py").read_text(encoding="utf-8") == "VALUE = 10\n"

    # ERROR turn that mutates files must NOT update attributed_fingerprint and returns to FIX_PENDING (not REVIEW_TEST).
    sha_b = snap_b["sha"]
    tasks.decide(h.ctx, tid, "fix", "error fix", sha=sha_b)
    u2 = tasks.submit_turn(
        h.ctx, tid, "claude", "fix",
        "CMD:WRITE|app.py|VALUE = 11\\n\nCMD:FAIL_RESULT", sha=sha_b,
    )
    done_err = h.wait_turn(u2["turn_id"])
    assert done_err["status"] == "FAILED" and done_err["gate"] == "FAIL_RESULT"
    assert h.store.task(tid)["status"] == "FIX_PENDING"
    assert gitops.worktree_fingerprint(wt) != h.store.task(tid)["attributed_fingerprint"]
    with pytest.raises(AutoDispatchError) as exc:
        tasks.snapshot(h.ctx, tid)
    assert exc.value.code == "BAD_TASK_STATE"
    with pytest.raises(AutoDispatchError) as exc:
        tasks.submit_turn(h.ctx, tid, "claude", "fix", "dirty retry blocked", sha=sha_b)
    assert exc.value.code == "DIRTY_WORKTREE"
    gitops.git(["checkout", "--", "app.py"], wt)

    # Unauthorized write (denied .env + shared dir tampering) on COMPLETED turn is NOT attributed.
    # Commit clean state via fresh task so task is in FIX_PENDING at a clean SHA.
    tasks.decide(h.ctx, tid, "fail", "close first task")
    tid2, sha2 = h.create_draft_snapshot("VALUE = 2\\n")
    t2 = h.store.task(tid2)
    raw_req = Path(t2["shared_dir"]) / "request.raw.txt"
    tasks.decide(h.ctx, tid2, "fix", "unauthorized test", sha=sha2)
    u3 = tasks.submit_turn(
        h.ctx, tid2, "claude", "fix",
        f"CMD:WRITE|.env|SECRET=1\\n\nCMD:WRITE_ABS|{raw_req}|TAMPERED", sha=sha2,
    )
    done_unauth = h.wait_turn(u3["turn_id"])
    assert done_unauth["status"] == "COMPLETED"
    vios = h.store.q("SELECT * FROM violations WHERE task_id=?", (tid2,))
    assert len(vios) >= 1
    with pytest.raises(AutoDispatchError) as exc:
        tasks.snapshot(h.ctx, tid2)
    assert exc.value.code == "UNATTRIBUTED_CHANGES"
    with pytest.raises(AutoDispatchError) as exc:
        tasks.snapshot(h.ctx, tid2, accept_unattributed="even explicit must reject denied .env")
    assert exc.value.code == "SNAPSHOT_POLICY_VIOLATION"


def test_invalid_state_snapshot_cannot_commit(h: Harness):
    h.start_controller()
    tasks.activate(h.ctx, str(h.repo), None)
    t = tasks.create_task(h.ctx, str(h.repo), "State checks", "SnapState", None, "reject", None)
    tid = t["task_id"]
    wt = Path(t["worktree"])

    # QUEUED: must fail without committing or altering files.
    (wt / "app.py").write_text("QUEUED_EDIT\n", encoding="utf-8")
    head_before = gitops.head_sha(wt)
    with pytest.raises(AutoDispatchError) as exc:
        tasks.snapshot(h.ctx, tid, accept_unattributed="force")
    assert exc.value.code == "BAD_TASK_STATE"
    assert gitops.head_sha(wt) == head_before
    assert (wt / "app.py").read_text(encoding="utf-8") == "QUEUED_EDIT\n"
    gitops.git(["checkout", "--", "app.py"], wt)

    # Move to RUNNING with attributed change, then test PAUSED / BLOCKED / MANUAL / UNKNOWN.
    u = tasks.submit_turn(h.ctx, tid, "claude", "implement", "CMD:WRITE|app.py|DRAFT\\n")
    assert h.wait_turn(u["turn_id"])["status"] == "COMPLETED"
    head_before = gitops.head_sha(wt)

    tasks.pause(h.ctx, tid, "hold")
    with pytest.raises(AutoDispatchError) as exc:
        tasks.snapshot(h.ctx, tid)
    assert exc.value.code == "BAD_TASK_STATE"
    assert gitops.head_sha(wt) == head_before and (wt / "app.py").read_text(encoding="utf-8") == "DRAFT\n"
    tasks.resume(h.ctx, tid)

    tasks.decide(h.ctx, tid, "block", "blocked")
    with pytest.raises(AutoDispatchError) as exc:
        tasks.snapshot(h.ctx, tid)
    assert exc.value.code == "BAD_TASK_STATE"
    assert gitops.head_sha(wt) == head_before
    tasks.decide(h.ctx, tid, "unblock", "unblocked")

    tasks.manual(h.ctx, tid, "manual")
    with pytest.raises(AutoDispatchError) as exc:
        tasks.snapshot(h.ctx, tid, accept_unattributed="still manual")
    assert exc.value.code == "BAD_TASK_STATE"
    assert gitops.head_sha(wt) == head_before
    tasks.resume(h.ctx, tid)

    unk_id = new_id("u")
    with h.store.tx():
        h.store.insert("turns", {
            "turn_id": unk_id, "task_id": tid, "role": "claude", "kind": "continue",
            "idempotency_key": unk_id, "request_hash": "u", "input_delta_hash": "u",
            "message_path": str(wt / "app.py"), "msg_uuid": unk_id, "snapshot_sha": None,
            "support_id": None, "status": "OUTCOME_UNKNOWN", "submitted_at": now(),
        })
    with pytest.raises(AutoDispatchError) as exc:
        tasks.snapshot(h.ctx, tid)
    assert exc.value.code == "OUTCOME_UNKNOWN_PENDING"
    assert gitops.head_sha(wt) == head_before
    assert (wt / "app.py").read_text(encoding="utf-8") == "DRAFT\n"


def test_review_and_pass_on_a_cannot_accept_b_including_docs_only(h: Harness):
    h.start_controller()
    tid, sha_a = h.create_draft_snapshot("VALUE = 2\\n")

    # Passing Codex review + passing verification on SHA A.
    h.codex_review(tid, sha_a, "pass")
    tasks.verify_record(h.ctx, tid, sha_a, passed=True, command=["pytest"], exit_code=0)
    assert all(v["ok"] for v in tasks.acceptance_gates(h.ctx, tid, sha_a).values())

    # Docs-only snapshot SHA B must NOT inherit SHA A's review or verification.
    u_docs = tasks.submit_turn(h.ctx, tid, "gemini", "docs", "CMD:DOCS|README.md|# Updated\\n", sha=sha_a)
    assert h.wait_turn(u_docs["turn_id"])["status"] == "COMPLETED"
    tasks.docs_apply(h.ctx, tid, u_docs["turn_id"])
    snap_b = tasks.snapshot(h.ctx, tid)
    sha_b = snap_b["sha"]
    assert snap_b["docs_only"] is True and sha_b != sha_a

    with pytest.raises(AutoDispatchError) as exc:
        tasks.decide(h.ctx, tid, "accept", "try accept docs-only without own review", sha=sha_b)
    assert exc.value.code == "ACCEPT_GATES_FAILED"
    assert exc.value.details["gates"]["review"]["ok"] is False
    assert exc.value.details["gates"]["verification"]["ok"] is False

    # Even after verification on B, missing exact-SHA B review still blocks accept.
    tasks.verify_record(h.ctx, tid, sha_b, passed=True, command=["pytest"], exit_code=0)
    with pytest.raises(AutoDispatchError) as exc:
        tasks.decide(h.ctx, tid, "accept", "still missing B review", sha=sha_b)
    assert exc.value.code == "ACCEPT_GATES_FAILED"
    assert exc.value.details["gates"]["review"]["ok"] is False

    # A legacy Gemini PASS row on B, a waiver and a disputed Codex verdict never satisfy the review gate.
    with h.store.tx():
        h.store.insert("reviews", {
            "review_id": new_id("r"), "task_id": tid, "sha": sha_b, "turn_id": None, "verdict": "pass",
            "valid": 1, "findings_json": "[]", "errors_json": "[]", "created_at": now(), "reviewer": "gemini"})
    tasks.decide(h.ctx, tid, "waive_review", "legacy waiver", sha=sha_b)
    rej = h.codex_review(tid, sha_b, "changes_requested", [{
        "id": "D1", "severity": "medium", "file": "README.md", "title": "typo", "evidence": "# Updated"}])
    tasks.decide(h.ctx, tid, "dispute_review", "dispute the codex finding", review_id=rej["review_id"])
    gates = tasks.acceptance_gates(h.ctx, tid, sha_b)
    assert gates["review"]["ok"] is False and gates["review"]["waived"] is False
    assert gates["review"]["waiver_ignored"] is True and gates["review"]["legacy_reviews_ignored"] == 1
    with pytest.raises(AutoDispatchError) as exc:
        tasks.decide(h.ctx, tid, "accept", "legacy/waived/disputed evidence only", sha=sha_b)
    assert exc.value.code == "ACCEPT_GATES_FAILED"

    # Only a fresh exact-SHA Codex PASS plus passing verification accepts B.
    h.codex_review(tid, sha_b, "pass")
    assert tasks.decide(h.ctx, tid, "accept", "codex pass and tests", sha=sha_b)["status"] == "MERGING"


def test_pass_then_fail_invalidates_a_nonzero_rejected_and_integrate_rechecks(h: Harness):
    h.start_controller()
    tid, sha_a = h.create_draft_snapshot("VALUE = 2\\n")
    h.codex_review(tid, sha_a, "pass")

    # passed=True with nonzero exit_code is rejected.
    with pytest.raises(AutoDispatchError) as exc:
        tasks.verify_record(h.ctx, tid, sha_a, passed=True, command=["pytest"], exit_code=1)
    assert exc.value.code == "INVALID_TEST_RESULT"

    # Pass then fail on same SHA invalidates historical pass.
    tasks.verify_record(h.ctx, tid, sha_a, passed=True, command=["pytest"], exit_code=0)
    tasks.verify_record(h.ctx, tid, sha_a, passed=False, command=["pytest"], exit_code=1)
    with pytest.raises(AutoDispatchError) as exc:
        tasks.decide(h.ctx, tid, "accept", "should fail", sha=sha_a)
    assert exc.value.code == "ACCEPT_GATES_FAILED"
    assert exc.value.details["gates"]["verification"]["ok"] is False

    # Passing pytest plus failing lint still blocks accept.
    tasks.verify_record(h.ctx, tid, sha_a, passed=True, command=["pytest"], exit_code=0)
    tasks.verify_record(h.ctx, tid, sha_a, passed=False, command=["lint"], exit_code=2)
    with pytest.raises(AutoDispatchError) as exc:
        tasks.decide(h.ctx, tid, "accept", "lint failed", sha=sha_a)
    assert exc.value.code == "ACCEPT_GATES_FAILED"

    # All required checks passing -> accept succeeds -> MERGING.
    tasks.verify_record(h.ctx, tid, sha_a, passed=True, command=["lint"], exit_code=0)
    acc = tasks.decide(h.ctx, tid, "accept", "all green", sha=sha_a)
    assert acc["status"] == "MERGING"

    # Later failure on SHA A after accept must block integrate (gates rechecked before integrate).
    tasks.verify_record(h.ctx, tid, sha_a, passed=False, command=["pytest"], exit_code=1)
    with pytest.raises(AutoDispatchError) as exc:
        tasks.integrate(h.ctx, tid, sha_a, apply=True)
    assert exc.value.code == "ACCEPT_GATES_FAILED"
    assert gitops.head_sha(h.repo) == h.base_sha

    # Re-passing pytest allows integrate to fast-forward and mark DONE.
    tasks.verify_record(h.ctx, tid, sha_a, passed=True, command=["pytest"], exit_code=0)
    plan = tasks.integrate(h.ctx, tid, sha_a, apply=True)
    assert plan["ok"] is True and plan["applied"] is True
    assert gitops.head_sha(h.repo) == sha_a
    assert h.store.task(tid)["status"] == "DONE"


def test_pause_while_finalizing_preserves_ack_and_result(h: Harness):
    h.start_controller()
    tid, sha_a = h.create_draft_snapshot("VALUE = 2\\n")
    tasks.decide(h.ctx, tid, "fix", "pause mid-turn", sha=sha_a)

    ready = h.root / "pause_ready"
    go = h.root / "pause_go"
    u = tasks.submit_turn(
        h.ctx, tid, "claude", "fix",
        f"CMD:WAIT_FILE|{ready}|{go}\nCMD:WRITE|app.py|VALUE = 77\\n", sha=sha_a,
    )
    h.wait_until(ready.exists)

    # Authoritative ACK is persisted before result arrives.
    h.wait_until(lambda: h.store.q1("SELECT acked FROM turns WHERE turn_id=?", (u["turn_id"],))["acked"] == 1)
    assert h.store.q1("SELECT status FROM turns WHERE turn_id=?", (u["turn_id"],))["status"] == "SENT"

    # Pause task while worker is finalizing its response.
    tasks.pause(h.ctx, tid, "user paused mid-fix")
    assert h.store.task(tid)["status"] == "PAUSED"
    go.write_text("go", encoding="utf-8")

    done = h.wait_turn(u["turn_id"])
    assert done["status"] == "COMPLETED" and done["gate"] == "PASS" and done["acked"] == 1
    assert done["result_path"] and Path(done["result_path"]).is_file()
    assert h.store.task(tid)["status"] == "PAUSED"  # pause preserved, result not lost

    # Resuming allows immediate normal snapshot of the attributed Claude fix.
    assert tasks.resume(h.ctx, tid)["status"] == "RUNNING"
    snap_b = tasks.snapshot(h.ctx, tid)
    assert snap_b["new"] is True
    assert (Path(h.store.task(tid)["worktree"]) / "app.py").read_text(encoding="utf-8") == "VALUE = 77\n"


def test_inactive_project_owner_loss_and_controller_stop_prevent_dispatch(h: Harness):
    h.start_controller()
    tid, sha_a = h.create_draft_snapshot("VALUE = 2\\n")
    tasks.decide(h.ctx, tid, "fix", "dispatch gate checks", sha=sha_a)
    h.stop_controller()

    def _run_one_poll() -> Controller:
        ctl = Controller(h.state, Config.load(h.state))
        ctl.epoch = ctl.store.acquire_lease(
            ctl.owner_id, os.getpid(), process_identity(os.getpid()), 30.0, lambda p, i: True, force=True,
        )
        try:
            ctl.process_commands()
            return ctl
        finally:
            ctl.shutdown(graceful=True)
            ctl.store.release_lease(ctl.owner_id, ctl.epoch)
            ctl.store.close()

    before = len(h.launches())

    # 1) Inactive project prevents both submission and dispatch of already-queued turns.
    u_inact = tasks.submit_turn(h.ctx, tid, "claude", "fix", "CMD:WRITE|app.py|X\\n", sha=sha_a)
    # A queued Claude fix leaves the task FIX_PENDING; only actual dispatch moves it to RUNNING.
    assert h.store.task(tid)["status"] == "FIX_PENDING"
    tasks.deactivate(h.ctx, str(h.repo))
    with pytest.raises(AutoDispatchError) as exc:
        tasks.submit_turn(h.ctx, tid, "claude", "fix", "CMD:WRITE|app.py|Y\\n", sha=sha_a)
    assert exc.value.code == "NOT_ACTIVE"
    _run_one_poll()
    r1 = h.store.q1("SELECT status, gate FROM turns WHERE turn_id=?", (u_inact["turn_id"],))
    assert r1["status"] == "REJECTED" and r1["gate"] == "PROJECT_INACTIVE"
    assert h.store.task(tid)["status"] == "FIX_PENDING"
    assert len(h.launches()) == before

    # 2) Expired owner CLI heartbeat prevents dispatch.
    tasks.activate(h.ctx, str(h.repo), None)
    u_stale = tasks.submit_turn(h.ctx, tid, "claude", "fix", "CMD:WRITE|app.py|S\\n", sha=sha_a)
    with h.store.tx():
        h.store.update("owner", {"id": 1}, {"heartbeat_at": now() - 600})
    _run_one_poll()
    r2 = h.store.q1("SELECT status, gate FROM turns WHERE turn_id=?", (u_stale["turn_id"],))
    assert r2["status"] == "REJECTED" and r2["gate"] == "OWNER_INVALID"
    assert len(h.launches()) == before

    # 3) Dead --owner-pid prevents dispatch even after a fresh CLI heartbeat.
    dummy = subprocess.Popen(
        [sys.executable, "-c", "import sys; sys.stdin.read()"],
        stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        code, _ = h.run_cli("--owner-pid", str(dummy.pid), "status")
        assert code == 0
    finally:
        dummy.stdin.close()
        dummy.wait(timeout=10)
    code, u_dead = h.run_cli(
        "claude", "fix", "--task", tid, "--sha", sha_a,
        "--message", "CMD:WRITE|app.py|D\\n", "--no-autostart",
    )
    assert code == 0
    _run_one_poll()
    r3 = h.store.q1("SELECT status, gate FROM turns WHERE turn_id=?", (u_dead["turn_id"],))
    assert r3["status"] == "REJECTED" and r3["gate"] == "OWNER_INVALID"
    assert len(h.launches()) == before

    # 4) Pending controller_stop stops controller before dispatching queued turns.
    with h.store.tx():
        h.store.update("owner", {"id": 1}, {"owner_pid": None, "owner_identity": None, "heartbeat_at": now()})
    u_stop = tasks.submit_turn(h.ctx, tid, "claude", "fix", "CMD:WRITE|app.py|STOP\\n", sha=sha_a)
    with h.store.tx():
        tasks.queue_command(h.store, "controller_stop", None, {})
    ctl = _run_one_poll()
    assert ctl.stop_event.is_set()
    r4 = h.store.q1("SELECT status FROM turns WHERE turn_id=?", (u_stop["turn_id"],))
    assert r4["status"] == "QUEUED"
    assert len(h.launches()) == before


def test_claude_fix_no_change_quota_failure_and_old_evidence_invalidation(h: Harness):
    h.start_controller()
    tid, sha_a = h.create_draft_snapshot("VALUE = 2\\n")

    # Old Codex review + two passing checks on SHA A before deciding fix.
    h.codex_review(tid, sha_a, "pass")
    tasks.verify_record(h.ctx, tid, sha_a, passed=True, command=["pytest"], exit_code=0)
    tasks.verify_record(h.ctx, tid, sha_a, passed=True, command=["lint"], exit_code=0)

    # 1) No-change COMPLETED Claude fix returns cleanly to REVIEW_TEST (not stranded in RUNNING),
    #    and unchanged old review/verification cannot accept SHA A after decide fix.
    tasks.decide(h.ctx, tid, "fix", "scoped fix attempt", sha=sha_a)
    u_noop = tasks.submit_turn(h.ctx, tid, "claude", "fix", "no edits made", sha=sha_a)
    done_noop = h.wait_turn(u_noop["turn_id"])
    assert done_noop["status"] == "COMPLETED" and done_noop["gate"] == "PASS"
    assert h.store.task(tid)["status"] == "REVIEW_TEST"
    snap_noop = tasks.snapshot(h.ctx, tid)
    assert snap_noop["new"] is False and snap_noop["sha"] == sha_a and snap_noop["status"] == "REVIEW_TEST"

    with pytest.raises(AutoDispatchError) as exc:
        tasks.decide(h.ctx, tid, "accept", "stale pre-fix review must fail", sha=sha_a)
    assert exc.value.code == "ACCEPT_GATES_FAILED"
    assert exc.value.details["gates"]["review"]["ok"] is False
    assert exc.value.details["gates"]["verification"]["ok"] is False

    # Fresh Codex review plus only one re-run check is not enough: every check must postdate the fix.
    h.codex_review(tid, sha_a, "pass")
    tasks.verify_record(h.ctx, tid, sha_a, passed=True, command=["pytest"], exit_code=0)
    gates = tasks.acceptance_gates(h.ctx, tid, sha_a)
    assert gates["review"]["ok"] is True and gates["fix_attempt"]["ok"] is True
    assert gates["verification"]["ok"] is False
    assert [c["command"] for c in gates["verification"]["stale_checks"]] == [["lint"]]
    tasks.verify_record(h.ctx, tid, sha_a, passed=True, command=["lint"], exit_code=0)
    assert all(v["ok"] for v in tasks.acceptance_gates(h.ctx, tid, sha_a).values())

    # 2) FAIL_QUOTA pauses with FIX_PENDING saved so resume -> explicit retry works without stranding.
    tasks.decide(h.ctx, tid, "fix", "second fix round", sha=sha_a)
    assert tasks.acceptance_gates(h.ctx, tid, sha_a)["review"]["ok"] is False
    u_quota = tasks.submit_turn(h.ctx, tid, "claude", "fix", "CMD:FAIL_QUOTA", sha=sha_a)
    done_q = h.wait_turn(u_quota["turn_id"])
    assert done_q["status"] == "FAILED" and done_q["gate"] == "FAIL_QUOTA"
    assert h.store.task(tid)["status"] == "PAUSED"
    gates_q = tasks.acceptance_gates(h.ctx, tid, sha_a)
    assert gates_q["fix_attempt"]["ok"] is False and gates_q["review"]["ok"] is False

    res = tasks.resume(h.ctx, tid)
    assert res["status"] == "FIX_PENDING"

    # 3) FAIL_RESULT returns to FIX_PENDING (no auto-retry, unchanged old review still cannot prove SHA A).
    u_fail = tasks.submit_turn(h.ctx, tid, "claude", "fix", "CMD:FAIL_RESULT", sha=sha_a)
    done_f = h.wait_turn(u_fail["turn_id"])
    assert done_f["status"] == "FAILED" and done_f["gate"] == "FAIL_RESULT"
    assert h.store.task(tid)["status"] == "FIX_PENDING"
    gates_f = tasks.acceptance_gates(h.ctx, tid, sha_a)
    assert gates_f["fix_attempt"]["ok"] is False and gates_f["review"]["ok"] is False
    with pytest.raises(AutoDispatchError) as exc:
        tasks.snapshot(h.ctx, tid)
    assert exc.value.code == "BAD_TASK_STATE"

    # 4) Explicit retry after confirmed failure succeeds and snapshots into SHA B.
    u_ok = tasks.submit_turn(h.ctx, tid, "claude", "fix", "CMD:WRITE|app.py|VALUE = 42\\n", sha=sha_a)
    assert h.wait_turn(u_ok["turn_id"])["status"] == "COMPLETED"
    assert h.store.task(tid)["status"] == "RUNNING"
    snap_b = tasks.snapshot(h.ctx, tid)
    assert snap_b["new"] is True and snap_b["parent"] == sha_a
    assert h.store.task(tid)["status"] == "REVIEW_TEST"


def test_snapshot_docs_apply_serialized_with_submit_and_final_dispatch(h: Harness, monkeypatch):
    # A) snapshot holds SQLite tx across git commit; concurrent Claude continue cannot overlap or sneak past first snapshot.
    h.start_controller()
    tasks.activate(h.ctx, str(h.repo), None)
    t1 = tasks.create_task(h.ctx, str(h.repo), "Barrier draft 1", "B1", None, "reject", new_id("req"))
    tid = t1["task_id"]
    u_init = tasks.submit_turn(h.ctx, tid, "claude", "implement", "CMD:WRITE|app.py|VALUE = 2\\n")
    assert h.wait_turn(u_init["turn_id"])["status"] == "COMPLETED"
    h.stop_controller()

    orig_commit = gitops.commit_all
    in_commit = threading.Event()
    submit_entered = threading.Event()
    submit_done = threading.Event()
    release_commit = threading.Event()

    def gated_commit(wt, message, task_id):
        in_commit.set()
        if not submit_entered.wait(timeout=5.0):
            raise TimeoutError("timed out waiting for submit thread to enter")
        if not release_commit.wait(timeout=5.0):
            raise TimeoutError("timed out waiting for commit release")
        return orig_commit(wt, message, task_id)

    # Open both independent Store/Ctx connections before starting threads so schema init
    # cannot block behind snapshot's BEGIN IMMEDIATE transaction.
    s_snap = open_store(h.state)
    s_sub = open_store(h.state)
    ctx_snap = tasks.Ctx(h.state, h.cfg, s_snap)
    ctx_sub = tasks.Ctx(h.state, h.cfg, s_sub)
    snap_out: dict = {}
    sub_err: list[str] = []
    snap_exc: list[BaseException] = []
    sub_exc: list[BaseException] = []

    def run_snap():
        try:
            snap_out.update(tasks.snapshot(ctx_snap, tid))
        except BaseException as exc:
            snap_exc.append(exc)

    def run_sub():
        try:
            if not in_commit.wait(timeout=5.0):
                raise TimeoutError("timed out waiting for snapshot commit barrier")
            submit_entered.set()
            tasks.submit_turn(ctx_sub, tid, "claude", "continue", "late claude")
        except AutoDispatchError as exc:
            sub_err.append(exc.code)
        except BaseException as exc:
            sub_exc.append(exc)
        finally:
            submit_done.set()

    monkeypatch.setattr(gitops, "commit_all", gated_commit)
    th1 = threading.Thread(target=run_snap)
    th2 = threading.Thread(target=run_sub)
    started_a: list[threading.Thread] = []
    try:
        th1.start()
        started_a.append(th1)
        th2.start()
        started_a.append(th2)
        assert in_commit.wait(timeout=5.0)
        assert submit_entered.wait(timeout=5.0)
        assert not submit_done.wait(timeout=0.15)  # blocked by SQLite BEGIN IMMEDIATE while snapshot commits
        release_commit.set()
    finally:
        in_commit.set()
        submit_entered.set()
        release_commit.set()
        for th in started_a:
            th.join(timeout=10.0)
        monkeypatch.setattr(gitops, "commit_all", orig_commit)
        s_snap.close()
        s_sub.close()
    assert not th1.is_alive() and not th2.is_alive()
    assert not snap_exc, f"snapshot thread failed: {snap_exc[0]!r}"
    assert not sub_exc, f"submit thread failed: {sub_exc[0]!r}"
    assert snap_out.get("new") is True
    sha_a = snap_out["sha"]
    assert sub_err == ["ROLE_ROUTING_POLICY"]
    assert h.store.task(tid)["status"] == "REVIEW_TEST"

    # B) Stale prepared Claude continue in Controller.cmd_turn is revalidated inside final fenced tx and rejected after first snapshot.
    h.start_controller()
    t2 = tasks.create_task(h.ctx, str(h.repo), "Barrier draft 2", "B2", None, "reject", new_id("req"))
    tid2 = t2["task_id"]
    u2_init = tasks.submit_turn(h.ctx, tid2, "claude", "implement", "CMD:WRITE|app.py|VALUE = 3\\n")
    assert h.wait_turn(u2_init["turn_id"])["status"] == "COMPLETED"
    h.stop_controller()

    u_cont = tasks.submit_turn(h.ctx, tid2, "claude", "continue", "CMD:WRITE|app.py|VALUE = 999\\n")
    # While Claude continue is QUEUED, snapshot itself must refuse overlap.
    with pytest.raises(AutoDispatchError) as exc:
        tasks.snapshot(h.ctx, tid2)
    assert exc.value.code == "TURN_IN_FLIGHT"

    cmd_row = h.store.q1("SELECT * FROM commands WHERE turn_id=?", (u_cont["turn_id"],))
    orig_prompt = prompts.claude_turn
    prepared = threading.Event()
    release_send = threading.Event()

    def gated_prompt(*a, **kw):
        out = orig_prompt(*a, **kw)
        prepared.set()
        if not release_send.wait(timeout=5.0):
            raise TimeoutError("timed out waiting for prompt release")
        return out

    monkeypatch.setattr(prompts, "claude_turn", gated_prompt)
    ctl = Controller(h.state, Config.load(h.state))
    ctl.epoch = ctl.store.acquire_lease(
        ctl.owner_id, os.getpid(), process_identity(os.getpid()), 30.0, lambda p, i: True, force=True,
    )
    cmd_res: list = []
    cmd_exc: list[BaseException] = []

    def run_cmd():
        try:
            cmd_res.append(ctl.cmd_turn(cmd_row, {}))
        except BaseException as exc:
            cmd_exc.append(exc)

    th_cmd = threading.Thread(target=run_cmd)
    cmd_started = False
    try:
        th_cmd.start()
        cmd_started = True
        assert prepared.wait(timeout=5.0)
        # First snapshot lands while cmd_turn is paused between prompt prep and final fenced tx.
        wt2 = h.store.task(tid2)["worktree"]
        sha2 = gitops.commit_all(wt2, f"nexus snapshot {tid2} round 0", tid2)
        with h.store.tx():
            h.store.insert("snapshots", {
                "task_id": tid2, "sha": sha2, "parent_sha": h.base_sha, "round": 0,
                "files_json": canonical_json(["app.py"]), "policy_json": "{}", "docs_only": 0,
                "warnings_json": "[]", "created_at": now(),
            })
            h.store.update("tasks", {"task_id": tid2}, {
                "latest_snapshot_sha": sha2, "attributed_fingerprint": gitops.worktree_fingerprint(wt2),
                "updated_at": now(),
            })
            h.store.set_task_status(tid2, "REVIEW_TEST")
        release_send.set()
    finally:
        release_send.set()
        if cmd_started:
            th_cmd.join(timeout=10.0)
        monkeypatch.setattr(prompts, "claude_turn", orig_prompt)
        ctl.shutdown(graceful=True)
        ctl.store.release_lease(ctl.owner_id, ctl.epoch)
        ctl.store.close()
    assert not th_cmd.is_alive()
    assert not cmd_exc, f"cmd_turn thread failed: {cmd_exc[0]!r}"

    r_cont = h.store.q1("SELECT status, gate FROM turns WHERE turn_id=?", (u_cont["turn_id"],))
    assert r_cont["status"] == "REJECTED" and r_cont["gate"] == "ROLE_ROUTING_POLICY"
    assert gitops.is_clean(h.store.task(tid2)["worktree"])

    # C) docs_apply holds SQLite tx across file writes so concurrent decide fix / Claude fix cannot overlap.
    h.start_controller()
    u_docs = tasks.submit_turn(h.ctx, tid, "gemini", "docs", "CMD:DOCS|README.md|# Barrier Docs\\n", sha=sha_a)
    assert h.wait_turn(u_docs["turn_id"])["status"] == "COMPLETED"
    h.stop_controller()

    orig_write = tasks.atomic_write_text
    in_docs = threading.Event()
    dec_entered = threading.Event()
    dec_done = threading.Event()
    release_docs = threading.Event()

    def gated_write(path, content):
        in_docs.set()
        if not dec_entered.wait(timeout=5.0):
            raise TimeoutError("timed out waiting for decide thread to enter")
        if not release_docs.wait(timeout=5.0):
            raise TimeoutError("timed out waiting for docs write release")
        return orig_write(path, content)

    s_docs = open_store(h.state)
    s_dec = open_store(h.state)
    ctx_docs = tasks.Ctx(h.state, h.cfg, s_docs)
    ctx_dec = tasks.Ctx(h.state, h.cfg, s_dec)
    docs_exc: list[BaseException] = []
    dec_exc: list[BaseException] = []

    def run_docs():
        try:
            tasks.docs_apply(ctx_docs, tid, u_docs["turn_id"])
        except BaseException as exc:
            docs_exc.append(exc)

    def run_dec():
        try:
            if not in_docs.wait(timeout=5.0):
                raise TimeoutError("timed out waiting for docs_apply write barrier")
            dec_entered.set()
            tasks.decide(ctx_dec, tid, "fix", "after docs", sha=sha_a)
        except BaseException as exc:
            dec_exc.append(exc)
        finally:
            dec_done.set()

    monkeypatch.setattr(tasks, "atomic_write_text", gated_write)
    td1 = threading.Thread(target=run_docs)
    td2 = threading.Thread(target=run_dec)
    started_c: list[threading.Thread] = []
    try:
        td1.start()
        started_c.append(td1)
        td2.start()
        started_c.append(td2)
        assert in_docs.wait(timeout=5.0)
        assert dec_entered.wait(timeout=5.0)
        assert not dec_done.wait(timeout=0.15)  # blocked until docs_apply commits file + attributed_fingerprint
        release_docs.set()
    finally:
        in_docs.set()
        dec_entered.set()
        release_docs.set()
        for th in started_c:
            th.join(timeout=10.0)
        monkeypatch.setattr(tasks, "atomic_write_text", orig_write)
        s_docs.close()
        s_dec.close()
    assert not td1.is_alive() and not td2.is_alive()
    assert not docs_exc, f"docs_apply thread failed: {docs_exc[0]!r}"
    assert not dec_exc, f"decide thread failed: {dec_exc[0]!r}"
    with pytest.raises(AutoDispatchError) as exc:
        tasks.submit_turn(h.ctx, tid, "claude", "fix", "cannot fix dirty docs worktree", sha=sha_a)
    assert exc.value.code == "DIRTY_WORKTREE"


def test_start_worker_immediate_eof_before_and_during_registration(h: Harness, monkeypatch):
    from autodispatch.worker import PersistentWorker

    # Exercised on the agy (Gemini prose) worker: a read-only organize turn on a fresh task.
    tasks.activate(h.ctx, str(h.repo), None)
    tid = tasks.create_task(h.ctx, str(h.repo), "EOF checks", "EOF", None, "reject", new_id("req"))["task_id"]

    crash_now = h.root / "crash_now.py"
    crash_now.write_text(
        "import sys\n"
        "if 'models' in sys.argv[1:]:\n"
        "    sys.stdout.write('gemini-4-neon-xhigh\\n')\n"
        "    sys.exit(0)\n"
        "sys.exit(1)\n",
        encoding="utf-8",
    )
    crash_sig = h.root / "crash_sig.py"
    crash_sig.write_text(
        "import sys, time\nfrom pathlib import Path\n"
        "if 'models' in sys.argv[2:]:\n"
        "    sys.stdout.write('gemini-4-neon-xhigh\\n')\n"
        "    sys.exit(0)\n"
        "p = Path(sys.argv[1])\nwhile not p.exists(): time.sleep(0.01)\nsys.exit(1)\n",
        encoding="utf-8",
    )

    # A) Immediate EOF completes BEFORE start_worker enters its DB registration transaction.
    write_user_config(h.state, {"agy": {"exe": [sys.executable, "-u", str(crash_now)]}})
    h.seed_preflight("agy", "default", "PASS")
    orig_start = PersistentWorker.start

    def start_then_wait_eof(self_w):
        pid = orig_start(self_w)
        assert self_w.exited.wait(timeout=5.0)
        return pid

    monkeypatch.setattr(PersistentWorker, "start", start_then_wait_eof)
    u1 = tasks.submit_turn(h.ctx, tid, "gemini", "organize", "eof before reg")
    ctl = Controller(h.state, Config.load(h.state))
    ctl.epoch = ctl.store.acquire_lease(
        ctl.owner_id, os.getpid(), process_identity(os.getpid()), 30.0, lambda p, i: True, force=True,
    )
    try:
        ctl.process_commands()
    finally:
        monkeypatch.setattr(PersistentWorker, "start", orig_start)
        ctl.shutdown(graceful=True)
        ctl.store.release_lease(ctl.owner_id, ctl.epoch)
        ctl.store.close()

    r1 = h.store.q1("SELECT status, gate FROM turns WHERE turn_id=?", (u1["turn_id"],))
    assert r1["status"] == "REJECTED" and r1["gate"] == "FAIL_START"
    ws1 = h.store.q("SELECT state, exit_code FROM workers WHERE task_id=? AND role='gemini'", (tid,))
    assert len(ws1) == 1 and ws1[0]["state"] == "DEAD" and ws1[0]["exit_code"] == 1
    assert h.store.q1("SELECT owner_worker_id FROM sessions WHERE task_id=? AND role='gemini'",
                      (tid,))["owner_worker_id"] is None

    # B) Immediate EOF happens WHILE start_worker is inside its DB registration transaction.
    sig = h.root / "trigger_exit"
    write_user_config(h.state, {"agy": {"exe": [sys.executable, "-u", str(crash_sig), str(sig)]}})
    h.seed_preflight("agy", "default", "PASS")
    u2 = tasks.submit_turn(h.ctx, tid, "gemini", "organize", "eof during reg")
    ctl2 = Controller(h.state, Config.load(h.state))
    ctl2.epoch = ctl2.store.acquire_lease(
        ctl2.owner_id, os.getpid(), process_identity(os.getpid()), 30.0, lambda p, i: True, force=True,
    )
    orig_notice = ctl2.store.notice

    def notice_trigger_eof(task_id, kind, turn_id=None, /, **payload):
        orig_notice(task_id, kind, turn_id, **payload)
        if kind == "worker_started":
            sig.write_text("die", encoding="utf-8")
            w = ctl2.workers[payload["worker_id"]]
            assert w.exited.wait(timeout=5.0)

    ctl2.store.notice = notice_trigger_eof  # type: ignore[method-assign]
    try:
        ctl2.process_commands()
        h.wait_until(lambda: h.store.q1(
            "SELECT owner_worker_id FROM sessions WHERE task_id=? AND role='gemini'",
            (tid,))["owner_worker_id"] is None)
        assert ctl2._worker(tid, "gemini") is None
        assert all(
            r["state"] == "DEAD"
            for r in h.store.q("SELECT state FROM workers WHERE task_id=? AND role='gemini'", (tid,))
        )
    finally:
        ctl2.shutdown(graceful=True)
        ctl2.store.release_lease(ctl2.owner_id, ctl2.epoch)
        ctl2.store.close()

    r2 = h.store.q1("SELECT status, gate FROM turns WHERE turn_id=?", (u2["turn_id"],))
    assert r2["status"] == "REJECTED" and r2["gate"] == "FAIL_START"

    # C) Subsequent turn on healthy provider dispatches immediately (no stuck STOPPING/owner deferral).
    write_user_config(h.state, {"agy": {"exe": [sys.executable, "-u", str(h.fake_py), "agy", str(h.launch_log)]}})
    h.seed_preflight("agy", "default", "PASS")
    h.start_controller()
    u3 = tasks.submit_turn(h.ctx, tid, "gemini", "organize", "organize the request")
    done3 = h.wait_turn(u3["turn_id"])
    assert done3["status"] == "COMPLETED" and done3["gate"] == "PASS"
    assert (Path(h.store.task(tid)["shared_dir"]) / "organized.md").is_file()
    assert h.store.task(tid)["status"] == "QUEUED"
    assert gitops.is_clean(h.store.task(tid)["worktree"])


def test_support_request_idempotency_scoped_to_turn_and_snapshot(h: Harness):
    h.start_controller()
    tasks.activate(h.ctx, str(h.repo), None)
    tid = tasks.create_task(h.ctx, str(h.repo), "Support scope", "Scope", None, "reject", new_id("req"))["task_id"]
    u1 = tasks.submit_turn(h.ctx, tid, "claude", "implement", "CMD:WRITE|app.py|VALUE = 2\\n")
    assert h.wait_turn(u1["turn_id"])["status"] == "COMPLETED"

    payload_def = {
        "type": "research", "purpose": "Check API behavior", "inputs": {"topic": "auth"},
        "output_contract": "json", "blocking": False,
    }
    payload_exp = dict(payload_def, idempotency_key="fixed-explicit-key")

    # Same turn + snapshot deduplicates both default and explicit keys.
    r1 = support.request(h.store, tid, u1["turn_id"], "claude", payload_def)
    r1_dup = support.request(h.store, tid, u1["turn_id"], "claude", payload_def)
    assert not r1.get("deduplicated") and r1_dup["deduplicated"] is True and r1_dup["request_id"] == r1["request_id"]

    e1 = support.request(h.store, tid, u1["turn_id"], "claude", payload_exp)
    e1_dup = support.request(h.store, tid, u1["turn_id"], "claude", payload_exp)
    assert e1["request_id"] != r1["request_id"]
    assert e1_dup["deduplicated"] is True and e1_dup["request_id"] == e1["request_id"]

    # After FULFILLED / BLOCKED, a new turn gets fresh PENDING requests instead of obsolete results.
    support.fulfill(h.store, r1["request_id"], {"ans": "old"}, [], "agy-research")
    support.block(h.store, e1["request_id"], "old block")
    u2 = tasks.submit_turn(h.ctx, tid, "claude", "continue", "CMD:WRITE|app.py|VALUE = 3\\n")
    assert h.wait_turn(u2["turn_id"])["status"] == "COMPLETED"

    r2 = support.request(h.store, tid, u2["turn_id"], "claude", payload_def)
    e2 = support.request(h.store, tid, u2["turn_id"], "claude", payload_exp)
    assert r2["request_id"] != r1["request_id"] and r2["status"] == "PENDING" and not r2.get("deduplicated")
    assert e2["request_id"] != e1["request_id"] and e2["status"] == "PENDING" and not e2.get("deduplicated")
    support.cancel(h.store, r2["request_id"], "obsolete")

    # Across code snapshots (even with turn_id=None and the same explicit key), new code gets a new request.
    sha_a = tasks.snapshot(h.ctx, tid)["sha"]
    c1 = support.request(h.store, tid, None, "codex", payload_def)
    assert support.request(h.store, tid, None, "codex", payload_def)["request_id"] == c1["request_id"]
    support.fulfill(h.store, c1["request_id"], {"ans": "sha_a"}, [], "codex-main")
    ce1 = support.request(h.store, tid, None, "codex", payload_exp)
    support.cancel(h.store, ce1["request_id"], "canceled on sha_a")

    tasks.decide(h.ctx, tid, "fix", "round 1", sha=sha_a)
    u_fix = tasks.submit_turn(h.ctx, tid, "claude", "fix", "CMD:WRITE|app.py|VALUE = 4\\n", sha=sha_a)
    assert h.wait_turn(u_fix["turn_id"])["status"] == "COMPLETED"
    sha_b = tasks.snapshot(h.ctx, tid)["sha"]
    assert sha_b != sha_a

    c2 = support.request(h.store, tid, None, "codex", payload_def)
    ce2 = support.request(h.store, tid, None, "codex", payload_exp)
    assert c2["request_id"] != c1["request_id"] and c2["status"] == "PENDING" and not c2.get("deduplicated")
    assert ce2["request_id"] != ce1["request_id"] and ce2["status"] == "PENDING" and not ce2.get("deduplicated")


def test_cli_research_routing_atomic_validation(h: Harness):
    tasks.activate(h.ctx, str(h.repo), None)
    tid1 = tasks.create_task(h.ctx, str(h.repo), "Task 1", "T1", None, "reject", new_id("req"))["task_id"]
    tid2 = tasks.create_task(h.ctx, str(h.repo), "Task 2", "T2", None, "reject", new_id("req"))["task_id"]

    req_f = support.request(h.store, tid1, None, "codex", {"type": "research", "purpose": "fulfilled Q"})
    support.fulfill(h.store, req_f["request_id"], {"ans": "done"}, [], "codex-main")
    req_b = support.request(h.store, tid1, None, "codex", {"type": "research", "purpose": "blocked Q"})
    support.block(h.store, req_b["request_id"], "blocked")
    req_c = support.request(h.store, tid1, None, "codex", {"type": "research", "purpose": "canceled Q"})
    support.cancel(h.store, req_c["request_id"], "canceled")
    req_img = support.request(h.store, tid1, None, "codex", {"type": "image", "purpose": "image Q"})
    req_open = support.request(h.store, tid1, None, "codex", {"type": "research", "purpose": "valid Q"})

    def _counts():
        t_cnt = h.store.q1("SELECT COUNT(*) AS n FROM turns")["n"]
        c_cnt = h.store.q1("SELECT COUNT(*) AS n FROM commands WHERE kind='turn'")["n"]
        return t_cnt, c_cnt

    assert _counts() == (0, 0)

    # Closed requests (FULFILLED / BLOCKED / CANCELED) leave zero queued turns/commands.
    for closed in (req_f, req_b, req_c):
        code, err = h.run_cli(
            "gemini", "research", "--task", tid1, "--support", closed["request_id"],
            "--message", "should reject closed", "--no-autostart",
        )
        assert code == 1 and err["error"] == "BAD_SUPPORT_STATE"
        assert _counts() == (0, 0)

    # Wrong task rejected without queueing a turn or altering request status.
    code, err = h.run_cli(
        "gemini", "research", "--task", tid2, "--support", req_open["request_id"],
        "--message", "wrong task", "--no-autostart",
    )
    assert code == 1 and err["error"] == "SUPPORT_TASK_MISMATCH"
    assert _counts() == (0, 0) and support.get(h.store, req_open["request_id"])["status"] == "PENDING"

    # Wrong request type (image) rejected without queueing a turn.
    code, err = h.run_cli(
        "gemini", "research", "--task", tid1, "--support", req_img["request_id"],
        "--message", "wrong type", "--no-autostart",
    )
    assert code == 1 and err["error"] == "BAD_SUPPORT_TYPE"
    assert _counts() == (0, 0) and support.get(h.store, req_img["request_id"])["status"] == "PENDING"

    # Atomic rollback when submit_turn fails (project inactive): no turn queued AND request stays PENDING.
    tasks.deactivate(h.ctx, str(h.repo))
    code, err = h.run_cli(
        "gemini", "research", "--task", tid1, "--support", req_open["request_id"],
        "--message", "inactive project", "--no-autostart",
    )
    assert code == 1 and err["error"] == "NOT_ACTIVE"
    assert _counts() == (0, 0) and support.get(h.store, req_open["request_id"])["status"] == "PENDING"
    tasks.activate(h.ctx, str(h.repo), None)

    # Valid route atomically queues the research turn and marks request ROUTED.
    code, routed = h.run_cli(
        "gemini", "research", "--task", tid1, "--support", req_open["request_id"],
        "--message", "investigate topic", "--no-autostart",
    )
    assert code == 0 and routed["ok"] is True and routed["role"] == "gemini-research"
    assert routed["support_id"] == req_open["request_id"] and routed["support_status"] == "ROUTED"
    assert _counts() == (1, 1) and support.get(h.store, req_open["request_id"])["status"] == "ROUTED"

    # Second route on already-ROUTED request fails closed with no extra turn.
    code, err = h.run_cli(
        "gemini", "research", "--task", tid1, "--support", req_open["request_id"],
        "--message", "duplicate route", "--no-autostart",
    )
    assert code == 1 and err["error"] == "BAD_SUPPORT_STATE"
    assert _counts() == (1, 1)

    h.start_controller()
    done = h.wait_turn(routed["turn_id"])
    assert done["status"] == "COMPLETED"
    assert support.get(h.store, req_open["request_id"])["status"] == "FULFILLED"
    h.stop_controller()

    # Defense-in-depth: canceling a routed request before dispatch prevents model inference.
    req_race = support.request(h.store, tid1, None, "codex", {"type": "research", "purpose": "cancel race"})
    code, routed2 = h.run_cli(
        "gemini", "research", "--task", tid1, "--support", req_race["request_id"],
        "--message", "canceled before run", "--no-autostart",
    )
    assert code == 0
    support.cancel(h.store, req_race["request_id"], "canceled before dispatch")
    launches_before = len(h.launches())
    h.start_controller()
    done2 = h.wait_turn(routed2["turn_id"])
    assert done2["status"] == "REJECTED" and done2["gate"] == "SUPPORT_CLOSED"
    assert len(h.launches()) == launches_before


def test_cache_compute_key_directory_expansion_and_invalidation(h: Harness):
    (h.repo / "src" / "sub").mkdir(parents=True)
    (h.repo / "src" / "a.py").write_text("A = 1\n", encoding="utf-8")
    (h.repo / "src" / "sub" / "b.py").write_text("B = 1\n", encoding="utf-8")
    (h.repo / "other").mkdir()
    (h.repo / "other" / "x.py").write_text("X = 1\n", encoding="utf-8")
    gitops.git(["add", "-A"], h.repo)
    gitops.git(["commit", "-m", "add src and other"], h.repo, identity=True)
    sha = gitops.head_sha(h.repo)
    pid = tasks.project_id_for(str(h.repo))
    invs = list(h.cfg.get("cache.global_invalidators", []))

    def _ck(allow_dirty: bool):
        return cache.compute_key(
            h.store, pid, str(h.repo), sha, "analysis", "src-scope", "gemini:neon", "cfg1",
            ["src"], invs, allow_dirty,
        )

    k0 = _ck(False)
    assert _ck(False)["key"] == k0["key"]
    assert k0["file_hashes"]["src/a.py"] is not None
    assert k0["file_hashes"]["src/sub/b.py"] is not None
    assert "src" not in k0["file_hashes"] and "other/x.py" not in k0["file_hashes"]

    # Unrelated edits outside src do not invalidate key or trip dirty rejection.
    (h.repo / "other" / "x.py").write_text("X = 2\n", encoding="utf-8")
    (h.repo / "other" / "untracked.py").write_text("U = 1\n", encoding="utf-8")
    assert _ck(False)["key"] == k0["key"]

    # Editing a child under src rejects when allow_dirty=False and invalidates key when allow_dirty=True.
    (h.repo / "src" / "a.py").write_text("A = 2\n", encoding="utf-8")
    with pytest.raises(AutoDispatchError) as exc:
        _ck(False)
    assert exc.value.code == "DIRTY_SOURCES"
    k_edit = _ck(True)
    assert k_edit["key"] != k0["key"] and _ck(True)["key"] == k_edit["key"]

    # Adding an untracked child under src invalidates key (and rejects when allow_dirty=False).
    (h.repo / "src" / "new.py").write_text("N = 1\n", encoding="utf-8")
    with pytest.raises(AutoDispatchError) as exc:
        _ck(False)
    assert exc.value.code == "DIRTY_SOURCES"
    k_add = _ck(True)
    assert k_add["key"] not in (k0["key"], k_edit["key"])
    assert k_add["file_hashes"]["src/new.py"] is not None
    (h.repo / "src" / "new.py").write_text("N = 2\n", encoding="utf-8")
    k_add2 = _ck(True)
    assert k_add2["key"] != k_add["key"]

    # Removing a child under src invalidates key (and rejects when allow_dirty=False).
    (h.repo / "src" / "new.py").unlink()
    (h.repo / "src" / "sub" / "b.py").unlink()
    with pytest.raises(AutoDispatchError) as exc:
        _ck(False)
    assert exc.value.code == "DIRTY_SOURCES"
    k_del = _ck(True)
    assert k_del["key"] not in (k0["key"], k_edit["key"], k_add["key"], k_add2["key"])
    assert k_del["file_hashes"]["src/sub/b.py"] is None

    gitops.git(["checkout", "--", "src"], h.repo)
    assert _ck(False)["key"] == k0["key"]


def test_windows_update_opt_out_is_scoped_to_agy_probes_and_workers(h: Harness, monkeypatch):
    key = "AGY_CLI_DISABLE_AUTO_UPDATE"
    monkeypatch.setenv(key, "false")
    # Check the environment that actually reached each mock executable, including
    # the short-lived preflight and usage commands that exit before launch logging.
    env_log = h.root / "env.ndjson"
    env_log.touch()
    assert preflight.run_preflight(h.store, h.cfg, ["claude", "agy"], "default")["ok"]
    assert h.run_cli("usage", "--refresh-agy")[0] == 0
    h.start_controller()
    task = thin.create_session(h.ctx, str(h.repo), "check process scope")
    for kind in ("code", "research", "record"):
        turn_id = thin.submit(h.ctx, task["task_id"], kind, "Summarize current files")
        assert h.wait_turn(turn_id)["status"] == "COMPLETED"

    calls = [json.loads(line) for line in env_log.read_text(encoding="utf-8").splitlines()]
    probes = [arg for provider, arg, _ in calls if provider == "agy"]
    assert {"--help", "--version", "models", "usage"} <= set(probes)
    assert probes.count("usage") >= 2 and probes.count("models") >= 2
    assert sorted(l["provider"] for l in h.launches()) == ["agy", "agy", "claude"]
    for provider, arg, value in calls:
        assert value == ("true" if os.name == "nt" and provider == "agy" else "false"), (provider, arg)
    assert os.environ[key] == "false" and preflight.scrubbed_env()[key] == "false"


def test_preflight_binding_live_config_reload_and_entitlement_recheck(h: Harness):
    pf = preflight.run_preflight(h.store, Config.load(h.state), ["claude", "agy"], "default")
    assert pf["ok"] is True and pf["status"] in ("PASS", "DEGRADED")

    # Exercised on the agy (Gemini prose) worker with read-only docs turns on a QUEUED task.
    ctl = h.start_controller()
    tasks.activate(h.ctx, str(h.repo), None)
    tid = tasks.create_task(h.ctx, str(h.repo), "Docs preflight", "DocsPF", None, "reject", new_id("req"))["task_id"]
    u1 = tasks.submit_turn(h.ctx, tid, "gemini", "docs", "CMD:DOCS|README.md|# v1\\n")
    assert h.wait_turn(u1["turn_id"])["status"] == "COMPLETED"
    w1 = ctl._worker(tid, "gemini")
    assert w1 is not None
    w1_id = w1.worker_id
    agy_before = len([x for x in h.launches() if x["provider"] == "agy"])

    # Editing config.json while controller is running invalidates stale preflight until re-qualified.
    write_user_config(h.state, {"agy": {"fix_mode": "auto"}})
    # Delivery retries reuse the same idempotency_key (deduplicated); deliberate retries
    # after config/preflight/entitlement changes use a distinct explicit idempotency_key.
    stale_key = new_id("ik")
    u_stale = tasks.submit_turn(h.ctx, tid, "gemini", "docs", "CMD:DOCS|README.md|# v2\\n", idempotency_key=stale_key)
    done_stale = h.wait_turn(u_stale["turn_id"])
    assert done_stale["status"] == "REJECTED" and done_stale["gate"] == "PREFLIGHT"
    assert "stale" in (done_stale["error"] or "")
    assert h.store.task(tid)["status"] == "QUEUED"

    # Re-running preflight qualifies the new config: a transport retry with the SAME key still returns
    # the existing rejected turn, while an explicitly NEW key stops the stale idle worker and succeeds.
    pf2 = preflight.run_preflight(h.store, Config.load(h.state), ["agy"], "default")
    assert pf2["ok"] is True
    u_dup = tasks.submit_turn(h.ctx, tid, "gemini", "docs", "CMD:DOCS|README.md|# v2\\n", idempotency_key=stale_key)
    assert u_dup.get("deduplicated") is True and u_dup["turn_id"] == u_stale["turn_id"] and u_dup["status"] == "REJECTED"

    u_fresh = tasks.submit_turn(h.ctx, tid, "gemini", "docs", "CMD:DOCS|README.md|# v2\\n",
                                idempotency_key=new_id("ik"))
    assert not u_fresh.get("deduplicated") and u_fresh["turn_id"] != u_stale["turn_id"]
    done_fresh = h.wait_turn(u_fresh["turn_id"])
    assert done_fresh["status"] == "COMPLETED" and done_fresh["gate"] == "PASS"
    assert h.store.q1("SELECT state FROM workers WHERE worker_id=?", (w1_id,))["state"] == "DEAD"
    assert len([x for x in h.launches() if x["provider"] == "agy"]) == agy_before + 1

    # Live agy models entitlement loss or lookup failure fails closed despite recent PASS preflight.
    models_file = h.root / "agy_models.txt"
    models_file.write_text("gemini-4-hydrogen-xhigh\n", encoding="utf-8")
    u_nomodel = tasks.submit_turn(h.ctx, tid, "gemini", "docs", "CMD:DOCS|README.md|# v3\\n",
                                  idempotency_key=new_id("ik"))
    done_nm = h.wait_turn(u_nomodel["turn_id"])
    assert done_nm["status"] == "REJECTED" and done_nm["gate"] == "PREFLIGHT"
    assert "gemini-4-neon-xhigh" in (done_nm["error"] or "")

    models_file.write_text("__EXIT_ERROR__\n", encoding="utf-8")
    u_merr = tasks.submit_turn(h.ctx, tid, "gemini", "docs", "CMD:DOCS|README.md|# v3\\n",
                               idempotency_key=new_id("ik"))
    assert not u_merr.get("deduplicated") and u_merr["turn_id"] != u_nomodel["turn_id"]
    done_me = h.wait_turn(u_merr["turn_id"])
    assert done_me["status"] == "REJECTED" and done_me["gate"] == "PREFLIGHT"
    assert "lookup failed" in (done_me["error"] or "")
    models_file.unlink()

    # Corrupt on-disk config.json fails closed cleanly without crashing the live controller.
    cfg_path = h.state / "config.json"
    orig_cfg = cfg_path.read_text(encoding="utf-8")
    cfg_path.write_text("{corrupt json", encoding="utf-8")
    try:
        u_bad = tasks.submit_turn(h.ctx, tid, "gemini", "docs", "CMD:DOCS|README.md|# v4\\n",
                                  idempotency_key=new_id("ik"))
        done_bad = h.wait_turn(u_bad["turn_id"])
        assert done_bad["status"] == "REJECTED" and done_bad["gate"] == "CONFIG_INVALID"
    finally:
        cfg_path.write_text(orig_cfg, encoding="utf-8")

    # Live claude auth status logout / lookup failure fails closed before Claude dispatch.
    tid_c = tasks.create_task(h.ctx, str(h.repo), "Claude auth", "Auth", None, "reject", new_id("req"))["task_id"]
    auth_file = h.root / "claude_auth.json"
    auth_file.write_text(json.dumps({"loggedIn": False, "authMethod": "oauth"}), encoding="utf-8")
    try:
        u_c1 = tasks.submit_turn(
            h.ctx, tid_c, "claude", "implement", "CMD:WRITE|app.py|VALUE = 9\\n", idempotency_key=new_id("ik"),
        )
        done_c1 = h.wait_turn(u_c1["turn_id"])
        assert done_c1["status"] == "REJECTED" and done_c1["gate"] == "PREFLIGHT"
        assert "not logged in" in (done_c1["error"] or "")

        auth_file.write_text("__EXIT_ERROR__\n", encoding="utf-8")
        u_c2 = tasks.submit_turn(
            h.ctx, tid_c, "claude", "implement", "CMD:WRITE|app.py|VALUE = 9\\n", idempotency_key=new_id("ik"),
        )
        assert not u_c2.get("deduplicated") and u_c2["turn_id"] != u_c1["turn_id"]
        done_c2 = h.wait_turn(u_c2["turn_id"])
        assert done_c2["status"] == "REJECTED" and done_c2["gate"] == "PREFLIGHT"
        assert "auth status command failed" in (done_c2["error"] or "")
    finally:
        if auth_file.exists():
            auth_file.unlink()


def test_gitops_hooks_dir_rejects_nonempty_and_symlink_without_running_hook(h: Harness, tmp_path: Path):
    orig_hooks = h.state / "empty-hooks"
    link_hooks = tmp_path / "link-hooks"
    try:
        marker = tmp_path / "hook_ran.txt"
        dirty_hooks = tmp_path / "dirty-hooks"
        dirty_hooks.mkdir()
        hook1 = dirty_hooks / "pre-commit"
        hook1.write_text(f"#!/bin/sh\necho ran > \"{marker.as_posix()}\"\n", encoding="utf-8")
        try:
            os.chmod(hook1, 0o755)
        except OSError:
            pass

        with pytest.raises(AutoDispatchError) as exc:
            gitops.set_hooks_dir(dirty_hooks)
        assert exc.value.code == "INVALID_HOOKS_DIR"
        assert hook1.exists() and not marker.exists()

        # Even if configured empty, tampering before a git call fails closed without running or deleting the hook.
        tamper_hooks = tmp_path / "tamper-hooks"
        gitops.set_hooks_dir(tamper_hooks)
        hook2 = tamper_hooks / "pre-commit"
        hook2.write_text(f"#!/bin/sh\necho ran > \"{marker.as_posix()}\"\n", encoding="utf-8")
        try:
            os.chmod(hook2, 0o755)
        except OSError:
            pass
        with pytest.raises(AutoDispatchError) as exc:
            gitops.head_sha(h.repo)
        assert exc.value.code == "INVALID_HOOKS_DIR"
        with pytest.raises(AutoDispatchError) as exc:
            gitops.git(["commit", "--allow-empty", "-m", "must not run hook"], h.repo, identity=True)
        assert exc.value.code == "INVALID_HOOKS_DIR"
        assert hook2.exists() and not marker.exists()

        # Symlink or NTFS junction hooks directory is rejected.
        real_empty = tmp_path / "real-empty"
        real_empty.mkdir()
        link_created = False
        try:
            os.symlink(str(real_empty), str(link_hooks), target_is_directory=True)
            link_created = True
        except OSError:
            if os.name == "nt":
                cp = subprocess.run(
                    ["cmd", "/c", "mklink", "/J", str(link_hooks), str(real_empty)],
                    capture_output=True,  # Only the exit code is needed. cmd uses the console code page.
                )
                link_created = (cp.returncode == 0)
        assert link_created, "could not create symlink or NTFS junction for hooks test"
        with pytest.raises(AutoDispatchError) as exc:
            gitops.set_hooks_dir(link_hooks)
        assert exc.value.code == "INVALID_HOOKS_DIR"

        # Default fallback hooks directory is private/unique (never shared static temp path) and passes git ops.
        gitops._HOOKS_DIR = None
        fb = Path(gitops._hooks_dir())
        assert fb.is_dir() and list(fb.iterdir()) == []
        assert fb.name.startswith("nexus-empty-hooks-") and fb.name != "nexus-empty-hooks"
        assert gitops.head_sha(h.repo) == h.base_sha
    finally:
        if os.path.lexists(link_hooks):
            try:
                os.unlink(link_hooks)
            except OSError:
                try:
                    os.rmdir(link_hooks)
                except OSError:
                    pass
        gitops.set_hooks_dir(orig_hooks)

    # Normal worktree/snapshot operations still succeed with the validated empty hooks dir.
    h.start_controller()
    tid, sha_a = h.create_draft_snapshot("VALUE = 12\\n")
    assert sha_a != h.base_sha and h.store.task(tid)["status"] == "REVIEW_TEST"


def _png(path: Path, w: int, h: int) -> Path:
    import struct
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", w, h)
                     + bytes([8, 6, 0, 0, 0]) + b"\0" * 4)
    return path


def test_docs_export_case_variant_paths_cannot_bypass_stale_or_conflict(h: Harness, monkeypatch):
    monkeypatch.setattr(tasks, "_CASE_INSENSITIVE_FS", True)  # Windows/macOS filename semantics
    h.start_controller()
    tid, sha_a = h.create_draft_snapshot("VALUE = 2\\n")
    wt = Path(h.store.task(tid)["worktree"])

    # Proposal drafted from sha_a names readme.md; Claude then updates README.md -> stale, newer content kept.
    u_d = tasks.submit_turn(h.ctx, tid, "gemini", "docs", "CMD:DOCS|readme.md|# Old draft\\n")
    assert h.wait_turn(u_d["turn_id"])["status"] == "COMPLETED"
    tasks.decide(h.ctx, tid, "fix", "readme update", sha=sha_a)
    assert h.wait_turn(h.claude_fix(tid, sha_a, "CMD:WRITE|README.md|# Newer\\n")["turn_id"])["status"] == "COMPLETED"
    sha_b = tasks.snapshot(h.ctx, tid)["sha"]
    with pytest.raises(AutoDispatchError) as exc:
        tasks.docs_apply(h.ctx, tid, u_d["turn_id"])
    assert exc.value.code == "DOCS_STALE_SOURCE"
    assert exc.value.details["files"] == ["readme.md"] and exc.value.details["worktree_files"] == ["README.md"]
    assert (wt / "README.md").read_text(encoding="utf-8") == "# Newer\n"

    # Pending (unsnapshotted) Claude edit to README.md vs proposal Readme.md -> conflict, content kept.
    tasks.decide(h.ctx, tid, "fix", "pending readme", sha=sha_b)
    assert h.wait_turn(h.claude_fix(tid, sha_b, "CMD:WRITE|README.md|# Pending\\n")["turn_id"])["status"] == "COMPLETED"
    u_d2 = tasks.submit_turn(h.ctx, tid, "gemini", "docs", "CMD:DOCS|Readme.md|# Clobber\\n")
    assert h.wait_turn(u_d2["turn_id"])["status"] == "COMPLETED"
    with pytest.raises(AutoDispatchError) as exc:
        tasks.docs_apply(h.ctx, tid, u_d2["turn_id"])
    assert exc.value.code == "DOCS_CONFLICT" and exc.value.details["worktree_files"] == ["README.md"]
    assert (wt / "README.md").read_text(encoding="utf-8") == "# Pending\n"

    # Duplicate / case-colliding entries are refused before any write.
    prop_path = h.ctx.task_dir(tid) / "docs" / f"{u_d2['turn_id']}.json"
    for files in ([{"path": "docs/a.md", "content": "1"}, {"path": "docs/A.md", "content": "2"}],
                  [{"path": "docs/a.md", "content": "1"}, {"path": "docs/a.md", "content": "2"}]):
        prop_path.write_text(json.dumps({"protocol": "nexus/1", "kind": "docs_export", "files": files}),
                             encoding="utf-8")
        with pytest.raises(AutoDispatchError) as exc:
            tasks.docs_apply(h.ctx, tid, u_d2["turn_id"])
        assert exc.value.code == "DOCS_DUPLICATE_PATH"
        assert not (wt / "docs").exists()
    assert (wt / "README.md").read_text(encoding="utf-8") == "# Pending\n"


def test_native_image_routing_codex_verification_and_failure_blocking(h: Harness, tmp_path: Path):
    h.start_controller()
    tid, sha_a = h.create_draft_snapshot("VALUE = 2\\n")
    shared = Path(h.store.task(tid)["shared_dir"])
    req = support.request(h.store, tid, None, "codex", {"type": "image", "purpose": "hero image", "blocking": True})
    cap = h.store.q1("SELECT status FROM capabilities WHERE name='image'")
    assert cap["status"] == "UNKNOWN"  # never declared available by default

    # Atomic validation: missing id, wrong type, wrong task, closed request -> nothing queued.
    res_req = support.request(h.store, tid, None, "codex", {"type": "research", "purpose": "q"})
    code, err = h.run_cli("gemini", "image", "--task", tid, "--message", "x", "--no-autostart")
    assert code == 1 and err["error"] == "SUPPORT_ID_REQUIRED"
    code, err = h.run_cli("gemini", "image", "--support", res_req["request_id"], "--message", "x", "--no-autostart")
    assert code == 1 and err["error"] == "BAD_SUPPORT_TYPE"
    code, err = h.run_cli("gemini", "research", "--support", req["request_id"], "--message", "x", "--no-autostart")
    assert code == 1 and err["error"] == "BAD_SUPPORT_TYPE"
    other = tasks.create_task(h.ctx, str(h.repo), "Other", "O", None, "reject", new_id("req"))["task_id"]
    code, err = h.run_cli("gemini", "image", "--task", other, "--support", req["request_id"], "--message", "x",
                          "--no-autostart")
    assert code == 1 and err["error"] == "SUPPORT_TASK_MISMATCH"
    closed = support.request(h.store, tid, None, "codex", {"type": "image", "purpose": "closed"})
    support.cancel(h.store, closed["request_id"], "not needed")
    code, err = h.run_cli("gemini", "image", "--support", closed["request_id"], "--message", "x", "--no-autostart")
    assert code == 1 and err["error"] == "BAD_SUPPORT_STATE"
    assert h.store.q1("SELECT COUNT(*) AS n FROM turns WHERE role='gemini-research'")["n"] == 0
    assert support.get(h.store, req["request_id"])["status"] == "PENDING"

    # Valid route: same research role/session; success text never auto-fulfills.
    native = tmp_path / "agy-native" / "gen_1.jpg"
    code, out = h.run_cli("gemini", "image", "--task", tid, "--support", req["request_id"],
                          "--message", f"CMD:IMAGE|{native}", "--no-autostart")
    assert code == 0 and out["role"] == "gemini-research" and out["kind"] == "image"
    assert out["support_status"] == "ROUTED" and "support fulfill" in out["next"]
    done = h.wait_turn(out["turn_id"])
    assert done["status"] == "COMPLETED"
    assert support.get(h.store, req["request_id"])["status"] == "ROUTED"
    report = json.loads((h.ctx.task_dir(tid) / "images" / f"{out['turn_id']}.json").read_text(encoding="utf-8"))
    assert report["valid"] is True and report["verified"] is False
    assert report["report"]["artifact_paths"] == [str(native)]
    sent = Path(done["message_path"]).with_suffix(".sent.txt").read_text(encoding="utf-8")
    assert "native image-generator" in sent and "Do not run shell commands" in sent
    agy_l = [x for x in h.launches() if x["provider"] == "agy"]
    assert len(agy_l) == 1 and _norm(agy_l[0]["cwd"]) == _norm(str(h.ctx.task_dir(tid) / "research"))
    assert "command(*)" in agy_l[0]["settings"]["permissions"]["deny"]

    # Blocking ROUTED image blocks acceptance even with a Codex PASS and green verification.
    h.codex_review(tid, sha_a, "pass")
    tasks.verify_record(h.ctx, tid, sha_a, passed=True, command=["pytest"], exit_code=0)
    with pytest.raises(AutoDispatchError) as exc:
        tasks.decide(h.ctx, tid, "accept", "image still unverified", sha=sha_a)
    assert exc.value.code == "ACCEPT_GATES_FAILED"
    assert [r["request_id"] for r in exc.value.details["gates"]["support"]["open_blocking"]] == [req["request_id"]]

    # Codex fulfillment needs provenance plus at least one genuine nonzero-dimension image.
    prov = {"source": "native-agy-generation", "license": "subject to the image provider's terms of service",
            "image_model": "unknown"}
    txt = shared / "support" / "not_image.txt"
    txt.parent.mkdir(parents=True, exist_ok=True)
    txt.write_text("hello", encoding="utf-8")
    for result, paths, code_exp in (
            (prov, [], "ASSET_REQUIRED"),
            (prov, [str(txt)], "ASSET_NOT_IMAGE"),
            (prov, [str(_png(shared / "support" / "zero.png", 0, 16))], "ASSET_NOT_IMAGE"),
            ({"source": "native-agy-generation"}, [str(_png(shared / "support" / "ok.png", 16, 16))],
             "ASSET_PROVENANCE_REQUIRED")):
        with pytest.raises(AutoDispatchError) as exc:
            support.fulfill(h.store, req["request_id"], result, paths, "codex-main")
        assert exc.value.code == code_exp
    assert support.get(h.store, req["request_id"])["status"] == "ROUTED"
    ful = support.fulfill(h.store, req["request_id"], prov, [str(shared / "support" / "ok.png")], "codex-main")
    assert ful["status"] == "FULFILLED" and ful["result_paths"][0]["width"] == 16
    assert tasks.decide(h.ctx, tid, "accept", "image verified", sha=sha_a)["status"] == "MERGING"

    # Empty artifact list, failed turn and missing JSON each block the image request.
    for msg in ("CMD:IMAGE|", "CMD:FAIL_RESULT", "plain text, no report"):
        r = support.request(h.store, tid, None, "codex", {"type": "image", "purpose": f"bad {msg}"})
        u = tasks.route_image(h.ctx, r["request_id"], msg)
        h.wait_turn(u["turn_id"])
        h.wait_until(lambda: support.get(h.store, r["request_id"])["status"] == "BLOCKED")


def test_denied_image_turn_blocks_and_blocked_support_needs_explicit_cancel(h: Harness):
    h.start_controller()
    tid, sha_a = h.create_draft_snapshot("VALUE = 2\\n")
    req = support.request(h.store, tid, None, "codex", {"type": "image", "purpose": "hero", "blocking": True})

    # A tool denial plus a seemingly valid report is never trusted: COMPLETED/PASS_WITH_DENIALS -> BLOCKED.
    u = tasks.route_image(h.ctx, req["request_id"], f"CMD:DENY_TOOL\nCMD:IMAGE|{h.root / 'native.jpg'}")
    done = h.wait_turn(u["turn_id"])
    assert done["status"] == "COMPLETED" and done["gate"] == "PASS_WITH_DENIALS"
    h.wait_until(lambda: support.get(h.store, req["request_id"])["status"] == "BLOCKED")
    report = json.loads((h.ctx.task_dir(tid) / "images" / f"{u['turn_id']}.json").read_text(encoding="utf-8"))
    assert report["valid"] is False and report["report"] is None

    # A BLOCKED required request blocks acceptance until Codex explicitly cancels it with a reason.
    h.codex_review(tid, sha_a, "pass")
    tasks.verify_record(h.ctx, tid, sha_a, passed=True, command=["pytest"], exit_code=0)
    with pytest.raises(AutoDispatchError) as exc:
        tasks.decide(h.ctx, tid, "accept", "required image failed", sha=sha_a)
    assert exc.value.code == "ACCEPT_GATES_FAILED"
    assert exc.value.details["gates"]["support"]["open_blocking"] == [
        {"request_id": req["request_id"], "type": "image", "status": "BLOCKED"}]
    with pytest.raises(AutoDispatchError) as exc:
        support.cancel(h.store, req["request_id"], "  ")
    assert exc.value.code == "REASON_REQUIRED"
    assert support.cancel(h.store, req["request_id"], "user supplied replacement artwork")["status"] == "CANCELED"
    assert tasks.decide(h.ctx, tid, "accept", "image withdrawn explicitly", sha=sha_a)["status"] == "MERGING"


def test_read_only_completion_refuses_blocked_required_support_until_canceled(h: Harness):
    h.start_controller()
    tasks.activate(h.ctx, str(h.repo), None)
    tid = tasks.create_task(h.ctx, str(h.repo), "Notes + image", "RO2", None, "reject", new_id("req"))["task_id"]
    assert h.wait_turn(tasks.submit_turn(h.ctx, tid, "gemini", "organize", "notes")["turn_id"])["status"] == "COMPLETED"
    req = support.request(h.store, tid, None, "codex", {"type": "image", "purpose": "diagram", "blocking": True})
    h.wait_turn(tasks.route_image(h.ctx, req["request_id"], "CMD:IMAGE|")["turn_id"])
    h.wait_until(lambda: support.get(h.store, req["request_id"])["status"] == "BLOCKED")
    with pytest.raises(AutoDispatchError) as exc:
        tasks.decide(h.ctx, tid, "complete", "required image failed")
    assert exc.value.code == "SUPPORT_PENDING" and exc.value.details["status"] == "BLOCKED"
    support.cancel(h.store, req["request_id"], "diagram dropped by the user")
    assert tasks.decide(h.ctx, tid, "complete", "notes delivered; image withdrawn")["status"] == "DONE"


def test_capability_redeclaration_corrects_legacy_provider_without_silent_rewrite(h: Harness):
    support.ensure_capabilities(h.store)
    with h.store.tx():  # legacy default from before the agy image route
        h.store.update("capabilities", {"name": "image"}, {"provider": "codex-main"})
    rows = {c["name"]: c for c in support.capabilities(h.store)}
    assert rows["image"]["provider"] == "codex-main"  # reading never rewrites history
    out = support.set_capability(h.store, "image", "unknown", "native generation not yet verified this session",
                                 "codex")
    assert out["provider"] == "agy" and out["status"] == "UNKNOWN"


def test_read_only_completion_counts_image_only_after_codex_verification(h: Harness):
    h.start_controller()
    tasks.activate(h.ctx, str(h.repo), None)
    t = tasks.create_task(h.ctx, str(h.repo), "Make an image", "Img", None, "reject", new_id("req"))
    tid = t["task_id"]
    req = support.request(h.store, tid, None, "codex", {"type": "image", "purpose": "logo"})
    u = tasks.route_image(h.ctx, req["request_id"], f"CMD:IMAGE|{h.root / 'native.jpg'}")
    assert h.wait_turn(u["turn_id"])["status"] == "COMPLETED"
    with pytest.raises(AutoDispatchError) as exc:
        tasks.decide(h.ctx, tid, "complete", "image not verified yet")
    assert exc.value.code == "IMAGE_PENDING_VERIFICATION"
    img = _png(Path(t["shared_dir"]) / "support" / "logo.png", 8, 8)
    support.fulfill(h.store, req["request_id"], {"source": "native-agy-generation",
                                                 "license": "subject to the image provider's terms of service"},
                    [str(img)], "codex-main")
    out = tasks.decide(h.ctx, tid, "complete", "verified image delivered")
    assert out["status"] == "DONE" and out["completed"]["turns"] == [u["turn_id"]]


def test_codex_review_record_guards_and_provenance_migration(h: Harness, tmp_path: Path):
    import sqlite3

    # Additive migration: an older reviews table gains `reviewer`; existing rows stay labelled gemini.
    old_root = tmp_path / "old_state"
    old_root.mkdir()
    con = sqlite3.connect(str(old_root / "state.db"))
    con.execute("CREATE TABLE reviews(review_id TEXT PRIMARY KEY, task_id TEXT NOT NULL, sha TEXT NOT NULL, "
                "turn_id TEXT, verdict TEXT, valid INTEGER NOT NULL, findings_json TEXT, errors_json TEXT, "
                "disputed INTEGER NOT NULL DEFAULT 0, dispute_reason TEXT, created_at REAL NOT NULL)")
    con.execute("INSERT INTO reviews(review_id, task_id, sha, verdict, valid, created_at) "
                "VALUES('r-old', 't-old', ?, 'pass', 1, 1.0)", ("a" * 40,))
    con.commit()
    con.close()
    for _ in range(2):  # reopening is idempotent
        migrated = open_store(old_root)
        try:
            assert "reviewer" in {r["name"] for r in migrated.q("PRAGMA table_info(reviews)")}
            assert migrated.q1("SELECT reviewer FROM reviews WHERE review_id='r-old'")["reviewer"] == "gemini"
        finally:
            migrated.close()

    h.start_controller()
    tasks.activate(h.ctx, str(h.repo), None)
    tid = tasks.create_task(h.ctx, str(h.repo), "Review guards", "RG", None, "reject", new_id("req"))["task_id"]
    u = tasks.submit_turn(h.ctx, tid, "claude", "implement", "CMD:WRITE|app.py|VALUE = 2\\n")
    assert h.wait_turn(u["turn_id"])["status"] == "COMPLETED"
    with pytest.raises(AutoDispatchError) as exc:
        tasks.review_prepare(h.ctx, tid, h.base_sha)
    assert exc.value.code == "BAD_TASK_STATE"
    sha_a = tasks.snapshot(h.ctx, tid)["sha"]

    # Payload problems are rejected before any state is touched.
    high = [{"id": "H1", "severity": "high", "file": "app.py", "title": "bug", "evidence": "VALUE = 2"}]
    for bad in (h.review_obj(h.base_sha), h.review_obj(sha_a, summary="ok"), h.review_obj(sha_a, "pass", high),
                dict(h.review_obj(sha_a), verdict="lgtm"), dict(h.review_obj(sha_a), extra=1), ["not", "object"]):
        with pytest.raises(AutoDispatchError) as exc:
            tasks.review_record(h.ctx, tid, sha_a, bad)
        assert exc.value.code == "INVALID_REVIEW"
    with pytest.raises(AutoDispatchError) as exc:
        tasks.review_record(h.ctx, tid, sha_a, h.review_obj(sha_a))
    assert exc.value.code == "REVIEW_CHECKOUT_MISSING"

    prep = tasks.review_prepare(h.ctx, tid, sha_a)
    co = Path(prep["checkout"])
    assert _norm(prep["checkout"]) == _norm(str(h.ctx.checkout_dir(tid, "review"))) and gitops.head_sha(co) == sha_a
    (co / "app.py").write_text("TAMPER\n", encoding="utf-8")
    with pytest.raises(AutoDispatchError) as exc:
        tasks.review_record(h.ctx, tid, sha_a, h.review_obj(sha_a))
    assert exc.value.code == "CHECKOUT_MODIFIED"
    gitops.git(["checkout", "--", "app.py"], co)

    tasks.pause(h.ctx, tid, "hold")
    with pytest.raises(AutoDispatchError) as exc:
        tasks.review_record(h.ctx, tid, sha_a, h.review_obj(sha_a))
    assert exc.value.code == "BAD_TASK_STATE"
    tasks.resume(h.ctx, tid)

    unk = h.inject_turn(tid, "claude", "fix", "OUTCOME_UNKNOWN", sha=sha_a)
    with pytest.raises(AutoDispatchError) as exc:
        tasks.review_record(h.ctx, tid, sha_a, h.review_obj(sha_a))
    assert exc.value.code == "OUTCOME_UNKNOWN_PENDING"
    tasks.reconcile(h.ctx, unk, "abandoned", "test cleanup")

    act = h.inject_turn(tid, "claude", "fix", "SENT", sha=sha_a)
    with pytest.raises(AutoDispatchError) as exc:
        tasks.review_record(h.ctx, tid, sha_a, h.review_obj(sha_a))
    assert exc.value.code == "TURN_IN_FLIGHT"
    with h.store.tx():
        h.store.update("turns", {"turn_id": act}, {"status": "CANCELED", "finished_at": now()})

    tasks.deactivate(h.ctx, str(h.repo))
    with pytest.raises(AutoDispatchError) as exc:
        tasks.review_record(h.ctx, tid, sha_a, h.review_obj(sha_a))
    assert exc.value.code == "NOT_ACTIVE"
    h.wait_until(lambda: not h.store.q1("SELECT 1 FROM commands WHERE kind='stop_workers' AND status='PENDING'"))
    tasks.activate(h.ctx, str(h.repo), None)
    h.wait_until(lambda: not h.store.q1("SELECT 1 FROM workers WHERE task_id=? AND state IN ('BUSY','STOPPING')",
                                        (tid,)))
    assert h.store.q1("SELECT COUNT(*) AS n FROM reviews WHERE task_id=?", (tid,))["n"] == 0

    # CLI happy path (option order is free); provenance, artifact and notice are recorded.
    low = [{"id": "L1", "severity": "low", "file": "app.py", "title": "naming", "evidence": "VALUE"}]
    rf = tmp_path / "review.json"
    rf.write_text(json.dumps(h.review_obj(sha_a, "pass", low)), encoding="utf-8")
    code, _ = h.run_cli("review", "prepare", "--task", tid, "--sha", sha_a)
    assert code == 0
    code, out = h.run_cli("review", "record", "--sha", sha_a, "--result-file", str(rf), "--task", tid)
    assert code == 0 and out["reviewer"] == "codex" and out["verdict"] == "pass"
    row = h.store.q1("SELECT reviewer, turn_id, valid FROM reviews WHERE review_id=?", (out["review_id"],))
    assert row == {"reviewer": "codex", "turn_id": None, "valid": 1}
    rec_n = [n for n in h.store.notices_after(tid, 0) if n["kind"] == "review_recorded"]
    assert rec_n[-1]["payload"]["review_id"] == out["review_id"] and rec_n[-1]["payload"]["sha"] == sha_a
    assert json.loads(Path(out["artifact"]).read_text(encoding="utf-8"))["snapshot_sha"] == sha_a
    bad_f = tmp_path / "bad.json"
    bad_f.write_text("{nope", encoding="utf-8")
    code, err = h.run_cli("review", "record", "--task", tid, "--sha", sha_a, "--result-file", str(bad_f))
    assert code == 1 and err["error"] == "INVALID_REVIEW"

    # A newer snapshot makes the old SHA stale and the old PASS does not carry over.
    tasks.decide(h.ctx, tid, "fix", "follow-up", sha=sha_a)
    assert h.wait_turn(h.claude_fix(tid, sha_a, "CMD:WRITE|app.py|VALUE = 3\\n")["turn_id"])["status"] == "COMPLETED"
    sha_b = tasks.snapshot(h.ctx, tid)["sha"]
    with pytest.raises(AutoDispatchError) as exc:
        tasks.review_record(h.ctx, tid, sha_a, h.review_obj(sha_a))
    assert exc.value.code == "STALE_SHA"
    tasks.verify_record(h.ctx, tid, sha_b, passed=True, command=["pytest"], exit_code=0)
    assert tasks.acceptance_gates(h.ctx, tid, sha_b)["review"]["ok"] is False


def test_parallel_claude_coding_and_gemini_docs_draft_then_stale_export_refused(h: Harness):
    h.start_controller()
    tasks.activate(h.ctx, str(h.repo), None)
    t = tasks.create_task(h.ctx, str(h.repo), "Feature with notes", "Par", None, "reject", new_id("req"))
    tid, wt = t["task_id"], Path(t["worktree"])
    ready, go = h.root / "par_ready", h.root / "par_go"
    u_code = tasks.submit_turn(h.ctx, tid, "claude", "implement",
                               f"CMD:WAIT_FILE|{ready}|{go}\nCMD:WRITE|app.py|VALUE = 2\\n")
    h.wait_until(ready.exists)
    fp_before = gitops.worktree_fingerprint(wt)

    # While Claude is mid-turn, Gemini drafts docs on its own read-only checkout (never the worktree).
    u_docs = tasks.submit_turn(h.ctx, tid, "gemini", "docs", "CMD:DOCS|README.md|# Demo\\n\\nResults: pending.\\n")
    d = h.wait_turn(u_docs["turn_id"])
    assert d["status"] == "COMPLETED"
    assert h.store.q1("SELECT status FROM turns WHERE turn_id=?", (u_code["turn_id"],))["status"] == "SENT"
    assert gitops.worktree_fingerprint(wt) == fp_before and gitops.changed_paths(wt) == []
    agy_l = [x for x in h.launches() if x["provider"] == "agy"]
    assert len(agy_l) == 1 and _norm(agy_l[0]["cwd"]) == _norm(str(h.ctx.checkout_dir(tid, "prose")))
    assert "write_file(*)" in agy_l[0]["settings"]["permissions"]["deny"]
    assert json.loads(d["context_json"])["source_sha"] == h.base_sha
    assert not h.ctx.checkout_dir(tid, "review").exists()

    # Export is serialized with the code writer.
    with pytest.raises(AutoDispatchError) as exc:
        tasks.docs_apply(h.ctx, tid, u_docs["turn_id"])
    assert exc.value.code == "TURN_IN_FLIGHT"
    go.write_text("go", encoding="utf-8")
    assert h.wait_turn(u_code["turn_id"])["status"] == "COMPLETED"
    out = tasks.docs_apply(h.ctx, tid, u_docs["turn_id"])
    assert out["files"] == ["README.md"] and out["source_sha"] == h.base_sha
    snap = tasks.snapshot(h.ctx, tid)
    assert set(snap["files"]) == {"app.py", "README.md"} and snap["next"].startswith("nexus review prepare")
    sha_a = snap["sha"]

    # A proposal drafted from sha_a goes stale once Claude changes README.md in a fix: refused, nothing overwritten.
    u_docs2 = tasks.submit_turn(h.ctx, tid, "gemini", "docs", "CMD:DOCS|README.md|# Demo v2\\n")
    assert h.wait_turn(u_docs2["turn_id"])["status"] == "COMPLETED"
    tasks.decide(h.ctx, tid, "fix", "readme fix", sha=sha_a)
    assert h.wait_turn(h.claude_fix(tid, sha_a, "CMD:WRITE|README.md|# Claude edit\\n")["turn_id"])["status"] == "COMPLETED"
    tasks.snapshot(h.ctx, tid)
    with pytest.raises(AutoDispatchError) as exc:
        tasks.docs_apply(h.ctx, tid, u_docs2["turn_id"])
    assert exc.value.code == "DOCS_STALE_SOURCE" and exc.value.details["files"] == ["README.md"]
    assert (wt / "README.md").read_text(encoding="utf-8") == "# Claude edit\n"
    assert gitops.changed_paths(wt) == []


def test_docs_only_task_integrates_and_read_only_task_completes_explicitly(h: Harness):
    h.start_controller()
    tasks.activate(h.ctx, str(h.repo), None)

    # Read-only organize task: explicit completion, guarded against unfinished or pending work.
    t2 = tasks.create_task(h.ctx, str(h.repo), "Summarize requirements", "RO", None, "reject", new_id("req"))
    tid2, wt2 = t2["task_id"], Path(t2["worktree"])
    with pytest.raises(AutoDispatchError) as exc:
        tasks.decide(h.ctx, tid2, "complete", "nothing produced yet")
    assert exc.value.code == "NO_READ_ONLY_OUTPUT"
    u_org = tasks.submit_turn(h.ctx, tid2, "gemini", "organize", "organize the request")
    assert h.wait_turn(u_org["turn_id"])["status"] == "COMPLETED"
    sup = support.request(h.store, tid2, None, "codex", {"type": "research", "purpose": "blocking Q", "blocking": True})
    with pytest.raises(AutoDispatchError) as exc:
        tasks.decide(h.ctx, tid2, "complete", "blocking support still open")
    assert exc.value.code == "SUPPORT_PENDING"
    support.cancel(h.store, sup["request_id"], "not needed")
    (wt2 / "stray.txt").write_text("x\n", encoding="utf-8")
    with pytest.raises(AutoDispatchError) as exc:
        tasks.decide(h.ctx, tid2, "complete", "worktree has changes")
    assert exc.value.code == "WORKTREE_CHANGED"
    (wt2 / "stray.txt").unlink()
    assert tasks.decide(h.ctx, tid2, "complete", "requirements summary delivered")["status"] == "DONE"

    # A task where Claude wrote code cannot be closed through the read-only path.
    tid3 = tasks.create_task(h.ctx, str(h.repo), "Code task", "C", None, "reject", new_id("req"))["task_id"]
    assert h.wait_turn(tasks.submit_turn(h.ctx, tid3, "claude", "implement",
                                         "CMD:WRITE|app.py|VALUE = 7\\n")["turn_id"])["status"] == "COMPLETED"
    assert h.wait_turn(tasks.submit_turn(h.ctx, tid3, "gemini", "organize", "notes")["turn_id"])["status"] == "COMPLETED"
    with pytest.raises(AutoDispatchError) as exc:
        tasks.decide(h.ctx, tid3, "complete", "must not bypass review")
    assert exc.value.code == "CODE_WORK_PRESENT"
    assert h.store.task(tid3)["status"] == "RUNNING"

    # Docs-only task: no Claude draft, no provider review; export -> snapshot -> Codex review/verify -> integrate.
    t1 = tasks.create_task(h.ctx, str(h.repo), "Write a guide", "Docs", None, "reject", new_id("req"))
    tid1 = t1["task_id"]
    u_d = tasks.submit_turn(h.ctx, tid1, "gemini", "docs", "CMD:DOCS|docs/guide.md|# Guide\\n")
    assert h.wait_turn(u_d["turn_id"])["status"] == "COMPLETED"
    assert h.store.task(tid1)["status"] == "QUEUED"
    assert tasks.docs_apply(h.ctx, tid1, u_d["turn_id"])["files"] == ["docs/guide.md"]
    assert h.store.task(tid1)["status"] == "RUNNING"
    sha = tasks.snapshot(h.ctx, tid1)["sha"]
    assert h.store.task(tid1)["status"] == "REVIEW_TEST"
    h.codex_review(tid1, sha, "pass")
    tasks.verify_record(h.ctx, tid1, sha, passed=True, command=["docs-check"], exit_code=0)
    assert tasks.decide(h.ctx, tid1, "accept", "docs reviewed and checked", sha=sha)["status"] == "MERGING"
    plan = tasks.integrate(h.ctx, tid1, sha, apply=True)
    assert plan["ok"] is True and plan["applied"] is True
    assert (h.repo / "docs" / "guide.md").read_text(encoding="utf-8") == "# Guide\n"
    assert h.store.task(tid1)["status"] == "DONE"
    assert not [x for x in h.launches() if x["provider"] == "claude" and _norm(x["cwd"]) == _norm(t1["worktree"])]


def test_worker_reuse_follows_semantic_preflight_evidence_and_scoped_policy(h: Harness):
    ctl = h.start_controller()
    tasks.activate(h.ctx, str(h.repo), None)
    tid = tasks.create_task(h.ctx, str(h.repo), "Reuse", "Reuse", None, "reject", new_id("req"))["task_id"]
    n = iter(range(2, 100))

    def claude_turn(kind: str = "continue") -> dict:
        u = tasks.submit_turn(h.ctx, tid, "claude", kind, f"CMD:WRITE|app.py|VALUE = {next(n)}\\n",
                              idempotency_key=new_id("ik"))
        return h.wait_turn(u["turn_id"], timeout=20.0)

    def claude_launches() -> list[dict]:
        return [x for x in h.launches() if x["provider"] == "claude"]

    def provider_sid() -> str:
        return h.store.q1("SELECT provider_session_id FROM sessions WHERE task_id=? AND role='claude'",
                          (tid,))["provider_session_id"]

    assert claude_turn("implement")["status"] == "COMPLETED"
    w1 = ctl._worker(tid, "claude")
    assert w1 is not None and w1.preflight_evidence
    sid = provider_sid()
    assert len(claude_launches()) == 1

    # 1) Equivalent re-preflight: new row id/time, same binding/auth -> same PID and session.
    h.seed_preflight("claude", None, "PASS")
    assert claude_turn()["status"] == "COMPLETED"
    assert ctl._worker(tid, "claude").worker_id == w1.worker_id
    assert len(claude_launches()) == 1 and provider_sid() == sid

    # 2) Unrelated profile entry and Gemini docs policy changes do not touch Claude qualification or session.
    write_user_config(h.state, {"profiles": {"extra-test": {"label": "Extra", "agy_model": "gemini-4-extra-xhigh",
                                                           "opt_in": True}}})
    assert preflight.require_ok(h.store, Config.load(h.state), "agy", "default", live_check=False) is None
    write_user_config(h.state, {"policy": {"gemini_docs": {"allow": ["docs/**/*.md"]}}})
    cfg_now = Config.load(h.state)
    assert preflight.require_ok(h.store, cfg_now, "claude", None, live_check=False) is None
    assert "stale" in (preflight.require_ok(h.store, cfg_now, "agy", "default", live_check=False) or "")
    assert claude_turn()["status"] == "COMPLETED"
    assert ctl._worker(tid, "claude").worker_id == w1.worker_id
    assert len(claude_launches()) == 1 and provider_sid() == sid

    # 3) New preflight row with changed auth metadata restarts once (session resumed, never silently reused).
    new_auth = {"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty"}
    (h.root / "claude_auth.json").write_text(json.dumps(new_auth), encoding="utf-8")
    h.seed_preflight("claude", None, "PASS", auth_meta=new_auth)
    assert claude_turn()["status"] == "COMPLETED"
    w2 = ctl._worker(tid, "claude")
    assert w2.worker_id != w1.worker_id and len(claude_launches()) == 2
    assert h.store.q1("SELECT state FROM workers WHERE worker_id=?", (w1.worker_id,))["state"] == "DEAD"
    assert provider_sid() == sid and "--resume" in claude_launches()[-1]["argv"]
    # Only an opaque digest is kept on the worker; no auth fields leak onto it.
    assert "claude.ai" not in str(w2.preflight_evidence) and len(w2.preflight_evidence) == 64

    # 4) A real Claude write-policy change fails closed until re-qualified, then restarts the worker.
    deny = list(Config.load(h.state).get("policy.claude")["deny"]) + ["secrets/**"]
    write_user_config(h.state, {"policy": {"claude": {"deny": deny}}})
    stale = claude_turn()
    assert stale["status"] == "REJECTED" and stale["gate"] == "PREFLIGHT" and "stale" in (stale["error"] or "")
    assert len(claude_launches()) == 2
    h.seed_preflight("claude", None, "PASS", auth_meta=new_auth)
    assert claude_turn()["status"] == "COMPLETED"
    w3 = ctl._worker(tid, "claude")
    assert w3.worker_id != w2.worker_id and len(claude_launches()) == 3 and provider_sid() == sid

    # 5) Unknown start evidence on a live worker restarts exactly once, then the new worker is reused.
    w3.preflight_evidence = None
    assert claude_turn()["status"] == "COMPLETED"
    w4 = ctl._worker(tid, "claude")
    assert w4.worker_id != w3.worker_id and len(claude_launches()) == 4
    assert claude_turn()["status"] == "COMPLETED"
    assert ctl._worker(tid, "claude").worker_id == w4.worker_id and len(claude_launches()) == 4


def test_gemini_native_skill_roots_are_read_only_workspace_dirs(h: Harness, monkeypatch):
    from autodispatch.adapters import agy as agy_adapter

    home = h.root / "fakehome"
    skills = home / ".gemini" / "skills"
    (skills / "writer").mkdir(parents=True)
    (skills / "writer" / "SKILL.md").write_text("---\nname: writer\n---\n", encoding="utf-8")
    (home / ".gemini" / "config").mkdir(parents=True)
    (home / ".gemini" / "config" / "skills").write_text("not a dir", encoding="utf-8")  # ignored: not a directory
    monkeypatch.setattr(agy_adapter, "_user_home", lambda: home)
    skill_root = skills.resolve().as_posix()

    h.start_controller()
    tasks.activate(h.ctx, str(h.repo), None)
    tid = tasks.create_task(h.ctx, str(h.repo), "Skills", "Skills", None, "reject", new_id("req"))["task_id"]
    u = tasks.submit_turn(h.ctx, tid, "gemini", "organize", "organize the request")
    assert h.wait_turn(u["turn_id"])["status"] == "COMPLETED"

    launch = [x for x in h.launches() if x["provider"] == "agy"][-1]
    argv = launch["argv"]
    add_dirs = [argv[i + 1] for i, a in enumerate(argv) if a == "--add-dir"]
    assert _norm(add_dirs[0]) == _norm(h.store.task(tid)["shared_dir"])
    assert add_dirs[1:] == [skill_root]  # exactly the existing skill dir, never home itself
    assert "--disable-slash-commands" not in argv
    s = launch["settings"]
    allow, deny = s["permissions"]["allow"], s["permissions"]["deny"]
    assert f"read_file({skill_root}/**)" in allow
    assert not any(r.startswith("write_file(") for r in allow)
    assert not any(home.resolve().as_posix() + "/**" in r for r in allow)
    for rule in ("write_file(*)", "command(*)", "execute_url(*)", "read_url(*)", "mcp(*)",
                 f"write_file({skill_root})", f"write_file({skill_root}/**)", "read_file(**/.env)"):
        assert rule in deny
    assert s["allowNonWorkspaceAccess"] is False and s["useG1Credits"] is False
    # Every read root is either a workspace dir (cwd / --add-dir) or below one.
    roots = [_norm(launch["cwd"])] + [_norm(d) for d in add_dirs]
    for r in allow:
        path = r[len("read_file("):-len("/**)")]
        assert _norm(path) in roots
