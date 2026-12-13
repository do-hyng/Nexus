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

def result(messages, fail=False):
    global result_index
    result_index += 1
    emit({"type": "result", "uuid": str(uuid.uuid4()), "session_id": sid,
          "subtype": "error_during_execution" if fail else "success",
          "is_error": fail, "result": "simulated failure" if fail else "completed inputs",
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
    result(additions if split else [root, *additions], "FAIL_RESULT" in commands(root))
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
