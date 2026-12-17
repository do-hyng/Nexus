"""Offline active-input integration using real controller, worker, and SQLite.

The fake provider reads stdin while a simulated tool is blocked. This exercises
delivery before the original result, merged/split result coverage, and the race
where the original response finishes before an addition is written. No live AI,
network, credentials, or provider installation is used.
"""
from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from autodispatch import gitops, tasks, thin
from autodispatch.util import AutoDispatchError, canonical_json
from test_role_flow import FAKE_PROVIDER_SRC, Harness


# Reuse the harness's metadata/preflight/init fixture, replacing only inference.
STREAMING_PROVIDER_SRC = FAKE_PROVIDER_SRC.split("hold_exit = None", 1)[0] + r'''
import queue, threading

inbox = queue.Queue()
received = launch_log.parent / "received.ndjson"

def read_input():
    for raw in sys.stdin:
        if not raw.strip():
            continue
        msg = json.loads(raw)
        with received.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"uuid": msg["uuid"]}) + "\n")
        inbox.put(msg)
    inbox.put(None)

threading.Thread(target=read_input, daemon=True).start()
result_index = 0

def acknowledge(msg):
    emit({"type": "user", "uuid": msg["uuid"], "session_id": sid,
          "isReplay": True, "message": {"role": "user", "content": ""}})

def commands(msg):
    return [line[4:] for line in msg["message"]["content"].splitlines()
            if line.startswith("CMD:")]

def wait_file(ready, go):
    Path(ready).write_text("ready", encoding="utf-8")
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline and not Path(go).exists():
        time.sleep(0.01)
    if not Path(go).exists():
        raise RuntimeError("test release gate timed out")

def execute(msg):
    for command in commands(msg):
        if command.startswith("WRITE|"):
            _, rel, data = command.split("|", 2)
            target = Path.cwd() / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(data.replace("\\n", "\n"), encoding="utf-8")
        elif command.startswith("WAIT_FILE|"):
            _, ready, go = command.split("|", 2)
            wait_file(ready, go)

def result(messages, fail=False, quota=False):
    global result_index
    result_index += 1
    emit({"type": "result", "uuid": str(uuid.uuid4()), "session_id": sid,
          "subtype": "error_during_execution" if fail else "success",
          "api_error_status": 429 if quota else None,
          "is_error": fail or quota, "result": "simulated failure" if fail else "completed inputs",
          "user_message_uuids": [message["uuid"] for message in messages],
          "result_index": result_index,
          "model_usage_since_last_result": {model: {"inputTokens": 11,
              "outputTokens": 3, "cacheReadInputTokens": 5, "cacheCreationInputTokens": 0}}})

while True:
    root = inbox.get()
    if root is None:
        break
    acknowledge(root)
    execute(root)
    additions = []
    while not inbox.empty():
        msg = inbox.get_nowait()
        if msg is None:
            break
        acknowledge(msg)
        additions.append(msg)
    split = next((c for c in commands(root) if c.startswith("SPLIT_AFTER_ROOT|")), None)
    if split:
        result([root])
        _, ready, go = split.split("|", 2)
        wait_file(ready, go)
    if "EXIT_BEFORE_RESULT" in commands(root):
        sys.exit(9)
    for addition in additions:
        if "START" in commands(addition):
            emit({"type": "command_lifecycle", "uuid": str(uuid.uuid4()), "session_id": sid,
                  "state": "started", "command_uuid": addition["uuid"]})
        execute(addition)
    quota = "FAIL_QUOTA" in commands(root)
    if quota:
        emit({"type": "rate_limit_event", "uuid": str(uuid.uuid4()), "session_id": sid,
              "rate_limit_info": {"status": "rejected", "rateLimitType": "five_hour",
                                  "isUsingOverage": False}})
    result(additions if split else [root, *additions], "FAIL_RESULT" in commands(root), quota)
'''


@pytest.fixture
def h(tmp_path):
    harness = Harness(tmp_path)
    harness.fake_py.write_text(STREAMING_PROVIDER_SRC, encoding="utf-8")
    try:
        yield harness
    finally:
        harness.close()


def row(h, turn_id):
    return h.store.q1("SELECT * FROM turns WHERE turn_id=?", (turn_id,))


def wait_received(h, count):
    path = h.root / "received.ndjson"
    return h.wait_until(lambda: path.exists() and len(path.read_text(encoding="utf-8").splitlines()) >= count)


def blocked_root(h, *, extra=""):
    task = thin.create_session(h.ctx, str(h.repo), "initial request")
    ready, go = h.root / "ready", h.root / "go"
    root = thin.submit(h.ctx, task["task_id"], "code",
                       f"CMD:WRITE|app.py|INITIAL\\n\nCMD:WAIT_FILE|{ready}|{go}\n{extra}")
    h.wait_until(ready.exists)
    return task, root, go


def test_two_active_additions_join_one_response_without_second_writer(h, monkeypatch):
    (h.repo / "user-notes.txt").write_text("preserve user data\n", encoding="utf-8")
    baseline_calls = []
    capture = thin.capture_baseline

    def capture_once(*args, **kwargs):
        baseline_calls.append(args[0])
        return capture(*args, **kwargs)

    monkeypatch.setattr(thin, "capture_baseline", capture_once)
    h.start_controller()
    task, root, go = blocked_root(h)
    first = thin.submit(h.ctx, task["task_id"], "code", "  추가 요청\r\nCMD:START\r\nCMD:WRITE|date.py|DATE = True\\n\r\n   ")
    second = thin.submit(h.ctx, task["task_id"], "code", "CMD:WRITE|backup.py|BACKUP = True\\n")
    wait_received(h, 3)
    assert all(row(h, turn)["status"] == "SENT" for turn in (root, first, second))
    assert not (h.repo / "date.py").exists()  # tool boundary has not been reached
    go.touch()

    completed = [h.wait_turn(turn) for turn in (root, first, second)]
    assert all(turn["status"] == "COMPLETED" and turn["gate"] == "PASS" for turn in completed)
    assert len({turn["worker_id"] for turn in completed}) == 1
    assert len({turn["result_path"] for turn in completed}) == 1
    assert thin.turn_context(completed[1])["joined_to"] == root
    assert thin.turn_context(completed[2])["joined_to"] == root
    assert len(h.launches()) == 1 and len(baseline_calls) == 1
    assert (h.repo / "app.py").read_text(encoding="utf-8") == "INITIAL\n"
    assert (h.repo / "date.py").read_text(encoding="utf-8") == "DATE = True\n"
    assert (h.repo / "backup.py").read_text(encoding="utf-8") == "BACKUP = True\n"
    assert (h.repo / "user-notes.txt").read_text(encoding="utf-8") == "preserve user data\n"
    assert gitops.head_sha(h.repo) == h.base_sha
    usage = h.store.q("SELECT * FROM usage_events")
    assert len(usage) == 1 and usage[0]["turn_id"] == root
    assert json.loads(usage[0]["normalized_json"])["input"] == 11
    for turn in (root, first, second):
        receipt = thin.result_view(h.ctx, turn)
        assert receipt["ok"] is True
        assert receipt["accounting_turn_id"] == root
        message = Path(row(h, turn)["message_path"])
        sent = message.with_suffix(".sent.txt").read_bytes().decode("utf-8")
        assert sent.endswith("\n\n" + message.read_bytes().decode("utf-8"))
        if turn != root:
            assert receipt["delivery_ms"]["submit_to_send"] >= 0
            if turn == first:
                assert receipt["delivery_ms"]["send_to_start"] >= 0
            else:
                assert receipt["delivery_ms"]["send_to_start"] is None
            assert "Edit changed sections" in sent and "INITIAL" not in sent
            assert "nexus-check" not in sent  # no repeat of the initial scratch paths
        else:
            assert "delivery_ms" not in receipt
        assert set(receipt["changed_files"]) == {"app.py", "date.py", "backup.py"}


def test_ack_and_first_native_result_do_not_complete_pending_addition(h):
    h.start_controller()
    partial, final = h.root / "partial-result", h.root / "final-result"
    task, root, go = blocked_root(h, extra=f"CMD:SPLIT_AFTER_ROOT|{partial}|{final}")
    addition = thin.submit(h.ctx, task["task_id"], "code", "CMD:WRITE|addition.py|FINISHED\\n")
    wait_received(h, 2)
    go.touch()
    h.wait_until(partial.exists)
    h.wait_until(lambda: row(h, addition)["acked"] == 1)
    assert row(h, root)["status"] == row(h, addition)["status"] == "SENT"
    assert row(h, root)["result_path"] is None
    assert not (h.repo / "addition.py").exists()
    final.touch()
    assert h.wait_turn(root)["status"] == "COMPLETED"
    assert h.wait_turn(addition)["status"] == "COMPLETED"
    usage = h.store.q("SELECT * FROM usage_events")
    assert len(usage) == 2  # two native results, not copied once per logical request
    assert {u["turn_id"] for u in usage} == {root}
    assert sum(json.loads(u["normalized_json"])["input"] for u in usage) == 22
    assert len(h.launches()) == 1


def test_result_before_addition_delivery_continues_same_session_next_turn(h, monkeypatch):
    ctl = h.start_controller()
    task, root, go = blocked_root(h)
    release_dispatch = threading.Event()
    dispatch = ctl.cmd_turn

    def delay_additions(command, args):
        queued = row(h, command["turn_id"])
        if thin.turn_context(queued).get("append_to") and not release_dispatch.is_set():
            return "DEFER", None, None
        return dispatch(command, args)

    monkeypatch.setattr(ctl, "cmd_turn", delay_additions)
    addition = thin.submit(h.ctx, task["task_id"], "code", "CMD:WRITE|late.py|LATE\\n")
    go.touch()
    first = h.wait_turn(root)
    assert first["status"] == "COMPLETED"
    assert row(h, addition)["status"] == "QUEUED"
    release_dispatch.set()
    second = h.wait_turn(addition)
    assert second["status"] == "COMPLETED", second
    assert first["worker_id"] == second["worker_id"] and len(h.launches()) == 1
    assert first["result_path"] != second["result_path"]
    assert not thin.turn_context(second).get("joined_to")
    assert (h.repo / "late.py").read_text(encoding="utf-8") == "LATE\n"
    session = h.store.q1("SELECT * FROM sessions WHERE task_id=? AND role='claude'", (task["task_id"],))
    assert session["starts"] == 1 and session["resumes"] == 0


def test_other_session_cannot_join_active_workspace_writer(h):
    h.start_controller()
    _, root, go = blocked_root(h)
    other = thin.create_session(h.ctx, str(h.repo), "unrelated owner")
    before = h.store.q1("SELECT COUNT(*) n FROM turns")["n"]
    with pytest.raises(AutoDispatchError) as exc:
        thin.submit(h.ctx, other["task_id"], "code", "CMD:WRITE|wrong.py|NO\\n")
    assert exc.value.code == "WRITER_IN_FLIGHT"
    assert h.store.q1("SELECT COUNT(*) n FROM turns")["n"] == before
    go.touch()
    assert h.wait_turn(root)["status"] == "COMPLETED"
    assert not (h.repo / "wrong.py").exists() and len(h.launches()) == 1


def test_record_inputs_and_audited_tasks_do_not_use_active_code_join(h):
    task = thin.create_session(h.ctx, str(h.repo), "documents")
    first = thin.submit(h.ctx, task["task_id"], "record", "draft")
    with pytest.raises(AutoDispatchError) as exc:
        thin.submit(h.ctx, task["task_id"], "record", "second draft")
    assert exc.value.code == "TURN_IN_FLIGHT"
    assert row(h, first)["status"] == "QUEUED"
    h.store.update("tasks", {"task_id": task["task_id"]}, {"mode": "audited"})
    with pytest.raises(AutoDispatchError) as exc:
        thin.submit(h.ctx, task["task_id"], "code", "no implicit conversion")
    assert exc.value.code == "NOT_THIN_SESSION"
    assert h.launches() == []


def interrupted_group(h, reason):
    h.start_controller()
    task, root, go = blocked_root(h, extra="CMD:" + reason)
    tid = task["task_id"]
    first = thin.submit(h.ctx, tid, "code", "CMD:WRITE|one.py|ONE = True\\n")
    last = thin.submit(h.ctx, tid, "code", "CMD:WRITE|two.py|TWO = True\\n")
    wait_received(h, 3)
    go.touch()
    rows = [h.wait_turn(turn) for turn in (root, first, last)]
    assert all(t["status"] == "OUTCOME_UNKNOWN" for t in rows)
    h.wait_until(lambda: h.store.q1("SELECT state FROM workers WHERE worker_id=?",
                                    (rows[0]["worker_id"],))["state"] == "DEAD")
    assert len(h.launches()) == 1
    return tid, root, first, last


def test_joined_quota_pauses_with_unknown_outcomes_and_one_usage_record(h):
    tid, root, first, last = interrupted_group(h, "FAIL_QUOTA")
    assert h.store.task(tid)["status"] == "PAUSED"
    for key in (root, first, last):
        saved = row(h, key)
        assert saved["gate"] == "FAIL_QUOTA" and saved["acked"] and not saved["reconciled_as"]
        assert saved["retry_count"] == 0
        view = thin.result_view(h.ctx, key)
        assert not view["ok"] and "reconcile" in view["next"] and "resume" in view["next"]
    assert [r["turn_id"] for r in h.store.q("SELECT turn_id FROM usage_events")] == [root]
    assert tasks.resume(h.ctx, tid)["status"] == "RUNNING"
    with pytest.raises(AutoDispatchError) as exc:
        thin.submit(h.ctx, tid, "code", "must not replay on resume")
    assert exc.value.code == "OUTCOME_UNKNOWN_PENDING"
    assert len(h.launches()) == 1
    assert len((h.root / "received.ndjson").read_text(encoding="utf-8").splitlines()) == 3


@pytest.mark.parametrize("reason", ["FAIL_RESULT", "EXIT_BEFORE_RESULT"])
def test_reconcile_joined_unknown_individually_without_unlocking_group(h, reason):
    tid, root, first, last = interrupted_group(h, reason)
    assert h.store.task(tid)["status"] == "RUNNING"
    assert (h.repo / "app.py").read_text(encoding="utf-8") == "INITIAL\n"
    if reason == "FAIL_RESULT":
        assert row(h, first)["gate"] == "FAIL_RESULT"
        assert (h.repo / "one.py").read_text(encoding="utf-8") == "ONE = True\n"
        tasks.reconcile(h.ctx, first, "completed", "checked one.py against the shared baseline")
        assert not row(h, root)["reconciled_as"] and not row(h, last)["reconciled_as"]
        tasks.reconcile(h.ctx, root, "failed", "root work incomplete")
    else:
        tasks.reconcile(h.ctx, root, "failed", "provider exited")
        assert not row(h, first)["reconciled_as"] and not row(h, last)["reconciled_as"]
        tasks.reconcile(h.ctx, first, "abandoned", "no evidence of execution")
    with pytest.raises(AutoDispatchError) as exc:
        thin.submit(h.ctx, tid, "code", "cannot start until last input is reviewed")
    assert exc.value.code == "OUTCOME_UNKNOWN_PENDING"
    tasks.reconcile(h.ctx, last, "abandoned", "reviewed incomplete output")
    assert tasks.workspace_writer_conflict(h.store, h.store.task(tid)) is None
    assert len(h.launches()) == 1
    assert all(row(h, k)["status"] == "OUTCOME_UNKNOWN" for k in (root, first, last))


def test_joined_recovery_does_not_trust_planned_other_or_active_inputs(h):
    tid, root, first, last = interrupted_group(h, "FAIL_RESULT")
    child = row(h, last)
    context = thin.turn_context(child)
    # Only a recorded delivery to this exact root may share its baseline.
    for mutation in (
        {"context_json": canonical_json({"append_to": root})},
        {"context_json": canonical_json(dict(context, joined_to=first))},
        {"context_json": canonical_json(dict(context, delivery="queued"))},
        {"context_json": "[]"},
        {"result_path": None},
        {"worker_id": None},
        {"session_pk": None},
        {"status": "SENT"},
    ):
        h.store.update("turns", {"turn_id": last}, mutation)
        with pytest.raises(AutoDispatchError) as exc:
            tasks.reconcile(h.ctx, root, "failed", "other unknown or active writer")
        assert exc.value.code == ("WRITER_IN_FLIGHT" if "status" in mutation else "OUTCOME_UNKNOWN_PENDING")
        assert not row(h, root)["reconciled_as"]
        h.store.update("turns", {"turn_id": last}, {k: child[k] for k in mutation})
    # A split decision still checks the original writer's protected-path policy.
    gitops.git(["add", "one.py"], h.repo)
    with pytest.raises(AutoDispatchError) as exc:
        tasks.reconcile(h.ctx, first, "completed", "staged after the shared baseline")
    assert exc.value.code == "POLICY_VIOLATION"
    assert not row(h, first)["reconciled_as"]
    assert tasks.workspace_writer_conflict(h.store, h.store.task(tid))["conflict"] == "OUTCOME_UNKNOWN_PENDING"


def test_joined_recovery_without_result_file_still_requires_link_and_baseline(h):
    tid, root, first, last = interrupted_group(h, "EXIT_BEFORE_RESULT")
    for key in (root, first, last):
        h.store.update("turns", {"turn_id": key}, {"result_path": None})
    tasks.reconcile(h.ctx, root, "failed", "root incomplete")
    tasks.reconcile(h.ctx, last, "abandoned", "last request did not run")
    old = row(h, root)["context_json"]
    h.store.update("turns", {"turn_id": root}, {"context_json": "{}"})
    with pytest.raises(AutoDispatchError) as exc:
        tasks.reconcile(h.ctx, first, "completed", "cannot certify without original baseline")
    assert exc.value.code == "POLICY_VIOLATION"
    h.store.update("turns", {"turn_id": root}, {"context_json": old})
    tasks.reconcile(h.ctx, first, "failed", "inspected partial tree")
    assert tasks.workspace_writer_conflict(h.store, h.store.task(tid)) is None


@pytest.mark.parametrize("reason", ["provider_eof", "caller_exit", "explicit_cancel"])
def test_joined_inputs_share_failure_and_never_replay(h, reason):
    h.start_controller()
    task, root, go = blocked_root(h, extra="CMD:EXIT_BEFORE_RESULT" if reason == "provider_eof" else "")
    addition = thin.submit(h.ctx, task["task_id"], "code", "CMD:WRITE|addition.py|UNCONFIRMED\\n")
    wait_received(h, 2)
    if reason == "caller_exit":
        context = thin.turn_context(row(h, addition))
        context["waiter"] = {"pid": 2147483000, "identity": None}
        h.store.update("turns", {"turn_id": addition}, {"context_json": canonical_json(context)})
    elif reason == "explicit_cancel":
        tasks.cancel(h.ctx, task["task_id"], "explicit cancellation")
    else:
        go.touch()
    first, second = h.wait_turn(root), h.wait_turn(addition)
    expected = "CANCELED" if reason == "explicit_cancel" else "OUTCOME_UNKNOWN"
    assert first["status"] == second["status"] == expected, (first, second)
    assert (h.repo / "app.py").read_text(encoding="utf-8") == "INITIAL\n"
    assert not (h.repo / "addition.py").exists()
    assert len(h.launches()) == 1
    if reason != "explicit_cancel":
        with pytest.raises(AutoDispatchError) as exc:
            thin.submit(h.ctx, task["task_id"], "code", "must not replay")
        assert exc.value.code == "OUTCOME_UNKNOWN_PENDING"


def test_paused_after_quota_settlement_blocks_work_before_evidence_and_preflight(h, monkeypatch):
    tid, root, first, last = interrupted_group(h, "FAIL_QUOTA")
    launches = h.launches()
    for key in (last, root, first):
        decision = tasks.reconcile(h.ctx, key, "failed", "examined partial work")
        assert decision["reconciled_as"] == "failed"
        if key != first:
            assert "next" not in decision
    assert h.store.task(tid)["status"] == "PAUSED"

    def forbidden(*args, **kwargs):
        pytest.fail("paused session reached evidence capture, preflight or controller startup")

    monkeypatch.setattr("autodispatch.record_context.load_sources", forbidden)
    monkeypatch.setattr("autodispatch.record_context.build_git_diff_source", forbidden)
    monkeypatch.setattr("autodispatch.controller.ensure_controller", forbidden)
    monkeypatch.setattr(thin, "ensure_preflight", forbidden)
    for kind in ("code", "record", "research"):
        options = {} if kind == "code" else {"context_files": ["missing"], "from_git_diff": True}
        with pytest.raises(AutoDispatchError) as exc:
            thin.delegate(h.ctx, kind, "new work", session=tid, **options)
        assert exc.value.code == "BAD_TASK_STATE"
        assert "PAUSED" in str(exc.value) and "resume" in str(exc.value)
    assert "resume --task " + tid in decision["next"]
    assert decision["status"] == "PAUSED"
    assert h.store.task(tid)["status"] == "PAUSED"
    assert len(h.launches()) == len(launches) == 1
    assert len(h.store.q("SELECT * FROM turns")) == 3


def test_pause_during_preflight_still_prevents_submission(h, monkeypatch):
    tid = thin.create_session(h.ctx, str(h.repo), "test pause")["task_id"]

    def pause(*args, **kwargs):
        h.store.set_task_status(tid, "PAUSED", reason="test", remember_prev=True)

    monkeypatch.setattr(thin, "ensure_preflight", pause)
    monkeypatch.setattr("autodispatch.controller.ensure_controller", lambda *_: None)
    with pytest.raises(AutoDispatchError) as exc:
        thin.delegate(h.ctx, "code", "must stay local", session=tid)
    assert exc.value.code == "BAD_TASK_STATE"
    assert not h.store.q("SELECT * FROM turns")


def test_quota_pause_does_not_direct_immediate_resume_or_leak_pause_reasons(h):
    tid, root, first, last = interrupted_group(h, "FAIL_QUOTA")
    for key in (first, root, last):
        decision = tasks.reconcile(h.ctx, key, "failed", "reviewed saved changes")
    assert decision["status"] == "PAUSED"
    for kind in ("code", "record", "research"):
        with pytest.raises(AutoDispatchError) as error:
            thin.delegate(h.ctx, kind, "work", session=tid)
        assert error.value.code == "BAD_TASK_STATE"
        assert "FAIL_QUOTA" in str(error.value) and "capacity" in str(error.value)
        assert "resume --task" not in str(error.value)
        assert "resume" in str(error.value)
    assert len(h.launches()) == 1 and h.store.task(tid)["status"] == "PAUSED"
    assert tasks.resume(h.ctx, tid)["status"] == "RUNNING"
    tasks.pause(h.ctx, tid, "confidential reason")
    with pytest.raises(AutoDispatchError) as error:
        thin.delegate(h.ctx, "code", "hold", session=tid)
    assert "confidential" not in str(error.value)
    assert "resume --task" in str(error.value) and "FAIL_QUOTA" not in str(error.value)
    assert len(h.store.q("SELECT * FROM turns")) == 3
