"""Offline tests for `--from-git-diff` record evidence and `nexus apply-record`."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from autodispatch import gitops, thin
from autodispatch.util import sha256_bytes
from test_role_flow import Harness
from test_thin import delegate, message_file


@pytest.fixture
def h(tmp_path: Path):
    harness = Harness(tmp_path)
    try:
        yield harness
    finally:
        harness.close()


def _delegate_with_diff(h: Harness, kind: str, text: str, session: str | None = None, *,
                        context_files: list[str] | None = None, context_only: bool = False,
                        from_git_diff: bool = False, structured: bool = False):
    target = ["--session", session] if session else ["--project", str(h.repo)]
    extra = []
    for path in context_files or []:
        extra.extend(("--context-file", path))
    if context_only:
        extra.append("--context-only")
    if from_git_diff:
        extra.append("--from-git-diff")
    if structured:
        extra.append("--structured")
    return h.run_cli("delegate", kind, *target, "--message-file", message_file(h, text), *extra)


def _seed_record_turn(h: Harness, proposal_text: str, *, gate: str = "PASS", status: str = "COMPLETED",
                      denials: list | None = None, context_files: list[str] | None = None) -> tuple[str, str]:
    from autodispatch.record_context import load_sources, stage_sources

    task = thin.create_session(h.ctx, str(h.repo), "record apply test")
    turn_id = h.inject_turn(task["task_id"], "gemini", "record", status)
    msg_path = h.ctx.task_dir(task["task_id"]) / "turns" / f"{turn_id}.message.txt"
    msg_body = "Generate docs"
    if context_files:
        msg_body += stage_sources(h.ctx, task, load_sources(context_files))
    msg_path.write_text(msg_body, encoding="utf-8")

    turns_dir = h.ctx.task_dir(task["task_id"]) / "turns"
    text_path = turns_dir / f"{turn_id}.result.txt"
    ev_path = turns_dir / f"{turn_id}.result.json"
    text_path.write_text(proposal_text, encoding="utf-8")
    evidence = {
        "result_text_path": str(text_path),
        "model": "gemini-4-neon-xhigh",
        "effort": "xhigh",
        "post": {},
        "outcome": {"denials": denials or [], "result": {"permission_denials": []}},
    }
    ev_path.write_text(json.dumps(evidence), encoding="utf-8")
    h.store.update("turns", {"turn_id": turn_id}, {
        "gate": gate, "result_path": str(ev_path), "message_path": str(msg_path),
    })
    return task["task_id"], turn_id


def test_from_git_diff_satisfies_context_only_and_rejects_code_kind(h: Harness):
    code_err, rejected = _delegate_with_diff(h, "code", "do not run", from_git_diff=True)
    assert code_err != 0 and rejected["error"] == "BAD_CONTEXT_KIND", rejected
    assert h.launches() == []

    (h.repo / "app.py").write_text("VALUE = 99\n", encoding="utf-8")
    (h.repo / ".env").write_text("API_SECRET=do-not-expose\n", encoding="utf-8")
    h.start_controller()

    exit_code, result = _delegate_with_diff(
        h, "record", "CMD:DOCS|docs/WORKLOG.md|Updated VALUE to 99\\n",
        context_only=True, from_git_diff=True,
    )
    assert exit_code == 0 and result["ok"] is True and result["context_only"] is True, result
    shared = h.ctx.task_dir(result["session"]) / "shared"
    manifests = list(shared.rglob("manifest.json"))
    assert len(manifests) == 1
    manifest = json.loads(manifests[0].read_text(encoding="utf-8"))
    assert len(manifest["files"]) == 1
    assert manifest["files"][0]["kind"] == "git_diff"
    diff_text = Path(manifest["files"][0]["path"]).read_text(encoding="utf-8")
    assert "VALUE = 99" in diff_text
    assert "do-not-expose" not in diff_text
    assert "- protected: .env" in diff_text


@pytest.mark.parametrize("kind,attach_log,compact", [
    ("record", True, True), ("record", False, False), ("research", True, False),
])
def test_automatic_summary_only_for_record_with_verification(h: Harness, kind, attach_log, compact):
    (h.repo / "app.py").write_text("VALUE = 98\n", encoding="utf-8")
    (h.repo / "test_app.py").write_text("assert PRODUCT_TEST_BODY\n", encoding="utf-8")
    (h.repo / "ui.css").write_text("/* STYLE_BODY */\n", encoding="utf-8")
    log = h.root / "final-verification.txt"
    log.write_text("2 passed, 1 failed\n", encoding="utf-8")
    before = gitops.worktree_fingerprint(h.repo)
    h.start_controller()
    rc, result = _delegate_with_diff(
        h, kind, "Summarize changes and verified test commands.",
        context_files=[str(log)] if attach_log else [], context_only=True,
        from_git_diff=True, structured=(kind == "record"),
    )
    assert rc == 0 and result["ok"], result
    shared = h.ctx.task_dir(result["session"]) / "shared"
    files = json.loads(next(shared.rglob("manifest.json")).read_text(encoding="utf-8"))["files"]
    diff = Path(files[0]["path"]).read_text(encoding="utf-8")
    assert "VALUE = 98" in diff and "test_app.py" in diff and "ui.css" in diff
    assert ("automatic record summary" in diff) == compact
    assert ("PRODUCT_TEST_BODY" in diff) != compact and ("STYLE_BODY" in diff) != compact
    if attach_log:
        assert Path(files[1]["path"]).read_bytes() == log.read_bytes()
    assert gitops.worktree_fingerprint(h.repo) == before


def test_apply_record_dry_run_and_atomic_write_and_targeted_replacements(h: Harness):
    readme = h.repo / "README.md"
    readme.write_bytes(b"# Demo\r\n\r\nOld summary line.\r\n\r\nFooter.\r\n")
    base_sha = sha256_bytes(readme.read_bytes())

    proposal = "Here is the verified prose proposal:\n```json\n" + json.dumps({
        "protocol": "nexus/1",
        "kind": "record_proposal",
        "files": [
            {
                "path": "README.md",
                "base_sha256": base_sha,
                "replacements": [
                    {"old_text": "Old summary line.", "new_text": "Verified updated summary line."},
                ],
            },
            {
                "path": "docs/WORKLOG.md",
                "base_sha256": "absent",
                "content": "# Worklog\n\n- Verified change.\n",
            },
        ],
    }) + "\n```\n"
    _, turn_id = _seed_record_turn(h, proposal, context_files=[str(readme)])

    # 1. Default invocation is dry-run: validates without writing anything.
    code, plan = h.run_cli("apply-record", "--turn", turn_id)
    assert code == 0 and plan["ok"] is True and plan["applied"] is False, plan
    assert [f["path"] for f in plan["files"]] == ["README.md", "docs/WORKLOG.md"]
    assert plan["files"][0]["mode"] == "replace" and plan["files"][0]["replacements"] == 1
    assert plan["files"][1]["mode"] == "write" and plan["files"][1]["existed"] is False
    assert b"Old summary line." in readme.read_bytes()
    assert not (h.repo / "docs" / "WORKLOG.md").exists()

    # 2. --apply replaces each validated file atomically and preserves README CRLF.
    code, applied = h.run_cli("apply-record", "--turn", turn_id, "--apply")
    assert code == 0 and applied["ok"] is True and applied["applied"] is True, applied
    updated_raw = readme.read_bytes()
    assert updated_raw == b"# Demo\r\n\r\nVerified updated summary line.\r\n\r\nFooter.\r\n"
    assert (h.repo / "docs" / "WORKLOG.md").read_text(encoding="utf-8") == "# Worklog\n\n- Verified change.\n"


def test_shorter_rewrite_keeps_identical_bytes_and_still_checks_the_reviewed_base(h: Harness):
    path = h.repo / "README.md"
    original = "# Header\n" + "Old paragraph. " * 80 + "\nKeep this footer.\n"
    updated = "# Header\nVerified.\nKeep this footer.\n"
    base = original.replace("\n", "\r\n").encode()
    path.write_bytes(base)
    entry = {"path": "README.md", "base_sha256": sha256_bytes(base)}
    edits = dict(entry, replacements=[{"old_text": "Old paragraph. " * 80, "new_text": "Verified."}])
    rewrite = dict(entry, content=updated)
    assert len(json.dumps(rewrite)) < len(json.dumps(edits))
    expected = updated.replace("\n", "\r\n").encode()
    for file in (edits, rewrite):
        proposal = json.dumps({"protocol": "nexus/1", "kind": "record_proposal", "files": [file]})
        _, turn = _seed_record_turn(h, proposal, context_files=[str(path)])
        code, plan = h.run_cli("apply-record", "--turn", turn)
        assert code == 0 and plan["files"][0]["sha256"] == sha256_bytes(expected)
        assert path.read_bytes() == base
    path.write_bytes(base + b"Added during review.\r\n")
    code, denied = h.run_cli("apply-record", "--turn", turn, "--apply")
    assert code != 0 and denied["error"] == "TARGET_MODIFIED"
    assert path.read_bytes() == base + b"Added during review.\r\n"


def test_apply_record_rejects_modified_target_ambiguity_overlap_and_policy_atomically(h: Harness):
    readme = h.repo / "README.md"
    readme.write_text("# Demo\nrepeat\nrepeat\n", encoding="utf-8")
    snap_proposal = "```json\n" + json.dumps({
        "protocol": "nexus/1",
        "kind": "record_proposal",
        "files": [
            {"path": "docs/NEW.md", "content": "must not be written\n"},
            {"path": "README.md", "replacements": [{"old_text": "# Demo", "new_text": "# Changed"}]},
        ],
    }) + "\n```"
    _, turn_drift = _seed_record_turn(h, snap_proposal, context_files=[str(readme)])
    # User edits README.md after snapshot -> apply-record must refuse without writing docs/NEW.md.
    readme.write_text("# Demo\nuser edit\nrepeat\nrepeat\n", encoding="utf-8")
    code, res = h.run_cli("apply-record", "--turn", turn_drift, "--apply")
    assert code != 0 and res["error"] == "TARGET_MODIFIED", res
    assert not (h.repo / "docs" / "NEW.md").exists()

    # Ambiguous replacement (matches twice) -> refused atomically.
    ambig = "```json\n" + json.dumps({
        "protocol": "nexus/1",
        "kind": "record_proposal",
        "files": [
            {"path": "docs/NEW.md", "content": "must not be written\n"},
            {"path": "README.md", "replacements": [{"old_text": "repeat", "new_text": "once"}]},
        ],
    }) + "\n```"
    _, turn_ambig = _seed_record_turn(h, ambig, context_files=[str(readme)])
    code, res = h.run_cli("apply-record", "--turn", turn_ambig, "--apply")
    assert code != 0 and res["error"] == "REPLACEMENT_AMBIGUOUS", res
    assert not (h.repo / "docs" / "NEW.md").exists()

    # Overlapping replacements -> refused.
    overlap = "```json\n" + json.dumps({
        "protocol": "nexus/1",
        "kind": "record_proposal",
        "files": [
            {
                "path": "README.md",
                "replacements": [
                    {"old_text": "# Demo\nuser", "new_text": "A"},
                    {"old_text": "user edit", "new_text": "B"},
                ],
            },
        ],
    }) + "\n```"
    _, turn_overlap = _seed_record_turn(h, overlap, context_files=[str(readme)])
    code, res = h.run_cli("apply-record", "--turn", turn_overlap, "--apply")
    assert code != 0 and res["error"] == "REPLACEMENT_OVERLAP", res

    # Protected / code path -> refused by policy.gemini_docs.
    for forbidden in ("app.py", "AGENTS.md", ".env", "../escape.md"):
        bad = "```json\n" + json.dumps({
            "protocol": "nexus/1",
            "kind": "record_proposal",
            "files": [{"path": forbidden, "content": "nope"}],
        }) + "\n```"
        _, turn_bad = _seed_record_turn(h, bad)
        code, res = h.run_cli("apply-record", "--turn", turn_bad, "--apply")
        assert code != 0 and res["error"] == "DOCS_POLICY_VIOLATION", (forbidden, res)

    # Denied record turn -> refused.
    valid_json = "```json\n" + json.dumps({
        "protocol": "nexus/1",
        "kind": "record_proposal",
        "files": [{"path": "docs/NEW.md", "content": "ok\n"}],
    }) + "\n```"
    _, turn_denied = _seed_record_turn(h, valid_json, denials=[{"tool_name": "write_file"}])
    code, res = h.run_cli("apply-record", "--turn", turn_denied, "--apply")
    assert code != 0 and res["error"] == "TURN_HAS_DENIALS", res
    assert not (h.repo / "docs" / "NEW.md").exists()


def test_apply_record_refuses_active_writer_or_unknown_outcome(h: Harness):
    valid_json = "```json\n" + json.dumps({
        "protocol": "nexus/1",
        "kind": "record_proposal",
        "files": [{"path": "docs/NEW.md", "content": "ok\n"}],
    }) + "\n```"
    session, turn_id = _seed_record_turn(h, valid_json)
    h.inject_turn(session, "claude", "code", "SENT")
    code, res = h.run_cli("apply-record", "--turn", turn_id, "--apply")
    assert code != 0 and res["error"] == "TURN_IN_FLIGHT", res
    assert not (h.repo / "docs" / "NEW.md").exists()


def test_delegate_research_runs_read_only_in_parallel_with_active_claude_writer(h: Harness):
    h.start_controller()
    task = thin.create_session(h.ctx, str(h.repo), "parallel research and coding")
    session = task["task_id"]
    ready, release = h.root / "code-ready", h.root / "code-release"
    code_turn = thin.submit(
        h.ctx, session, "code",
        f"CMD:WRITE|app.py|VALUE = 77\\n\nCMD:WAIT_FILE|{ready}|{release}",
    )
    h.wait_until(ready.exists)

    try:
        # Read-only research runs concurrently on its own gemini-research session while Claude writes.
        res_code, research = _delegate_with_diff(
            h, "research", "Summarize API constraints and relevant files.", session,
        )
        assert res_code == 0 and research["ok"] is True, research
        assert research["role"] == "gemini-research" and research["provider"] == "agy"
        assert "read-only research brief" in research["note"]
        agy_launch = next(row for row in h.launches() if row["provider"] == "agy")
        deny = agy_launch["settings"]["permissions"]["deny"]
        assert "write_file(*)" in deny and "command(*)" in deny and "mcp(*)" in deny
        assert "read_url(*)" not in deny  # web/doc research allowed
        assert "execute_url(*)" in deny
    finally:
        release.write_text("go", encoding="utf-8")

    completed = h.wait_turn(code_turn)
    assert completed["status"] == "COMPLETED" and completed["gate"] == "PASS", completed
    assert (h.repo / "app.py").read_text(encoding="utf-8") == "VALUE = 77\n"
    assert sorted(row["provider"] for row in h.launches()) == ["agy", "claude"]


def test_frozen_record_can_overlap_a_local_reader_without_replaying_the_draft(h: Harness):
    from autodispatch.record_context import load_sources

    h.start_controller()
    session = thin.create_session(h.ctx, str(h.repo), "final evidence")["task_id"]
    readme, log = h.repo / "README.md", h.root / "final.log"
    readme.write_text("Old result: 5 tests.\n", encoding="utf-8")
    log.write_text("7 passed in 0.1s\n", encoding="utf-8")
    before = gitops.worktree_fingerprint(h.repo)
    ready, release = h.root / "drafting", h.root / "release"
    turn = thin.submit(h.ctx, session, "record",
                       f"CMD:WAIT_FILE|{ready}|{release}\nCMD:DOCS|README.md|7 passed\\n",
                       context_sources=load_sources([str(log), str(readme)]), context_only=True, structured=True)
    try:
        h.wait_until(ready.exists)
        # A read-only delivery check can finish while the record worker is waiting.
        # It must not need a second provider, consult a partial response or edit the inputs.
        assert gitops.worktree_fingerprint(h.repo) == before
        assert h.store.q1("SELECT status FROM turns WHERE turn_id=?", (turn,))["status"] == "SENT"
        shared = Path(h.store.task(session)["shared_dir"]) / "record-context"
        frozen = [p.read_bytes() for p in shared.rglob("*.txt")]
        assert sorted(frozen) == sorted([readme.read_bytes(), log.read_bytes()])
    finally:
        release.touch()
    assert h.wait_turn(turn)["gate"] == "PASS"
    result = thin.brief_receipt(thin.result_view(h.ctx, turn))
    assert result["ok"] and result["structured"] and result["context_only"]
    assert [row["provider"] for row in h.launches()] == ["agy"]
    assert gitops.worktree_fingerprint(h.repo) == before


def test_delegate_record_structured_passes_json_schema_and_rejects_non_record(h: Harness):
    bad_code, rejected = _delegate_with_diff(h, "code", "no schema", structured=True)
    assert bad_code != 0 and rejected["error"] == "BAD_CONTEXT_KIND", rejected
    bad_res, rejected_r = _delegate_with_diff(h, "research", "no schema", structured=True)
    assert bad_res != 0 and rejected_r["error"] == "BAD_CONTEXT_KIND", rejected_r

    h.start_controller()
    code, first = _delegate_with_diff(
        h, "record", "CMD:DOCS|docs/WORKLOG.md|Structured output\\n",
        context_only=True, from_git_diff=True, structured=True,
    )
    assert code == 0 and first["ok"] is True and first["structured"] is True, first
    launches = [row for row in h.launches() if row["provider"] == "agy"]
    assert len(launches) == 1
    argv1 = launches[0]["argv"]
    assert "--json-schema" in argv1
    schema_path = Path(argv1[argv1.index("--json-schema") + 1])
    assert schema_path.name == "record_proposal.schema.json" and schema_path.is_file()

    # Switching structured off restarts agy cleanly in the same --conversation.
    code2, second = _delegate_with_diff(
        h, "record", "CMD:DOCS|docs/WORKLOG.md|Plain prose\\n", first["session"],
        context_only=True, from_git_diff=True, structured=False,
    )
    assert code2 == 0 and second["ok"] is True and second["structured"] is False, second
    launches2 = [row for row in h.launches() if row["provider"] == "agy"]
    assert len(launches2) == 2
    argv2 = launches2[1]["argv"]
    assert "--json-schema" not in argv2 and "--conversation" in argv2


@pytest.mark.parametrize("change", [
    {"content": "# Rewritten\n"},
    {"replacements": [{"old_text": "# Demo", "new_text": "# Rewritten"}]},
])
def test_apply_record_requires_a_known_base_for_existing_documents(h: Harness, change):
    readme = h.repo / "README.md"
    original = b"# Demo\nUser changes must survive.\n"
    readme.write_bytes(original)
    proposal = json.dumps({"protocol": "nexus/1", "kind": "record_proposal", "files": [
        {"path": "docs/NEW.md", "base_sha256": "absent", "content": "New record\n"},
        {"path": "README.md", **change},
    ]})
    _, turn_id = _seed_record_turn(h, proposal)
    code, result = h.run_cli("apply-record", "--turn", turn_id, "--apply")
    assert code != 0 and result["error"] == "BASE_REQUIRED", result
    assert readme.read_bytes() == original
    assert not (h.repo / "docs" / "NEW.md").exists()


def test_apply_record_rechecks_all_targets_before_the_first_write(h: Harness, monkeypatch):
    from autodispatch import record_apply
    from autodispatch.util import AutoDispatchError

    readme = h.repo / "README.md"
    readme.write_bytes(b"# Demo\nOriginal\n")
    proposal = json.dumps({"protocol": "nexus/1", "kind": "record_proposal", "files": [
        {"path": "docs/NEW.md", "base_sha256": "absent", "content": "New record\n"},
        {"path": "README.md", "base_sha256": sha256_bytes(readme.read_bytes()), "content": "# Rewritten\n"},
    ]})
    _, turn_id = _seed_record_turn(h, proposal)
    check_writer = record_apply._check_writer_clear
    calls = 0

    def edit_while_waiting_for_writer_lock(ctx, task):
        nonlocal calls
        check_writer(ctx, task)
        calls += 1
        if calls == 2:
            readme.write_bytes(b"# Demo\nConcurrent user edit\n")

    monkeypatch.setattr(record_apply, "_check_writer_clear", edit_while_waiting_for_writer_lock)
    with pytest.raises(AutoDispatchError) as error:
        record_apply.apply_record(h.ctx, turn_id, apply=True)
    assert error.value.code == "TARGET_MODIFIED"
    assert readme.read_bytes() == b"# Demo\nConcurrent user edit\n"
    assert not (h.repo / "docs" / "NEW.md").exists()


def test_apply_record_rejects_absent_proposal_for_renamed_context_file(h: Harness):
    readme = h.repo / "README.md"
    proposal = json.dumps({"protocol": "nexus/1", "kind": "record_proposal", "files": [
        {"path": "README.md", "base_sha256": "absent", "content": "# Recreated\n"},
    ]})
    _, turn_id = _seed_record_turn(h, proposal, context_files=[str(readme)])
    readme.rename(h.repo / "GUIDE.md")
    code, result = h.run_cli("apply-record", "--turn", turn_id, "--apply")
    assert code != 0 and result["error"] == "TARGET_MODIFIED", result
    assert not readme.exists()
    assert (h.repo / "GUIDE.md").is_file()


def test_apply_record_rechecks_each_file_and_creates_new_files_exclusively(h: Harness, monkeypatch):
    from autodispatch import record_apply
    from autodispatch.util import AutoDispatchError, atomic_create_new_text

    # 1. Editor creates second (new) file after first file is written -> second file survives.
    second = h.repo / "docs" / "notes.md"
    proposal = json.dumps({"protocol": "nexus/1", "kind": "record_proposal", "files": [
        {"path": "README.md", "content": "first\n"},
        {"path": "docs/notes.md", "base_sha256": "absent", "content": "second\n"},
    ]})
    _, turn_id = _seed_record_turn(h, proposal, context_files=[str(h.repo / "README.md")])
    orig_write = record_apply.atomic_write_text

    def create_second_during_first(path, text):
        orig_write(path, text)
        if Path(path).name == "README.md":
            second.parent.mkdir(parents=True, exist_ok=True)
            second.write_bytes(b"EDITOR_SAVE")

    monkeypatch.setattr(record_apply, "atomic_write_text", create_second_during_first)
    code, result = h.run_cli("apply-record", "--turn", turn_id, "--apply")
    assert code != 0 and result["error"] == "TARGET_MODIFIED", result
    assert result["details"]["applied_files"] == ["README.md"]
    assert second.read_bytes() == b"EDITOR_SAVE"

    # 2. Editor modifies second (existing) file between writes -> second file survives.
    guide = h.repo / "docs" / "guide.md"
    guide.write_bytes(b"# Guide\nold\n")
    proposal2 = json.dumps({"protocol": "nexus/1", "kind": "record_proposal", "files": [
        {"path": "README.md", "base_sha256": sha256_bytes((h.repo / "README.md").read_bytes()), "content": "next\n"},
        {"path": "docs/guide.md", "base_sha256": sha256_bytes(guide.read_bytes()), "content": "overwritten\n"},
    ]})
    _, turn_id2 = _seed_record_turn(h, proposal2)

    def edit_guide_during_first(path, text):
        orig_write(path, text)
        if Path(path).name == "README.md":
            guide.write_bytes(b"# Guide\neditor edit\n")

    monkeypatch.setattr(record_apply, "atomic_write_text", edit_guide_during_first)
    code2, result2 = h.run_cli("apply-record", "--turn", turn_id2, "--apply")
    assert code2 != 0 and result2["error"] == "TARGET_MODIFIED", result2
    assert result2["details"]["applied_files"] == ["README.md"]
    assert guide.read_bytes() == b"# Guide\neditor edit\n"

    # 3. Direct O_EXCL race right before exclusive create raises TARGET_MODIFIED without overwriting.
    monkeypatch.setattr(record_apply, "atomic_write_text", orig_write)
    raced = h.repo / "docs" / "raced.md"
    proposal3 = json.dumps({"protocol": "nexus/1", "kind": "record_proposal", "files": [
        {"path": "docs/raced.md", "base_sha256": "absent", "content": "proposal\n"},
    ]})
    _, turn_id3 = _seed_record_turn(h, proposal3)

    def race_before_excl(path, text):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_bytes(b"RACED_CONTENT")
        atomic_create_new_text(path, text)

    monkeypatch.setattr(record_apply, "atomic_create_new_text", race_before_excl)
    with pytest.raises(AutoDispatchError) as err3:
        record_apply.apply_record(h.ctx, turn_id3, apply=True)
    assert err3.value.code == "TARGET_MODIFIED"
    assert raced.read_bytes() == b"RACED_CONTENT"


@pytest.mark.parametrize("save_during_retry", [True, False])
def test_record_retry_rechecks_original_base_and_reports_partial_batch(h, monkeypatch, save_during_retry):
    from autodispatch import util

    readme = h.repo / "README.md"
    guide = h.repo / "guide.md"
    guide.write_bytes(b"Original")
    proposal = {"protocol": "nexus/1", "kind": "record_proposal", "files": [
        {"path": "README.md", "content": "First"},
        {"path": "guide.md", "content": "Second"},
    ]}
    _, turn = _seed_record_turn(h, json.dumps(proposal), context_files=[str(readme), str(guide)])
    replace = util.os.replace
    attempts = []

    def locked_once(tmp, dest):
        if Path(dest) == guide:
            attempts.append(dest)
            if len(attempts) == 1:
                if save_during_retry:
                    guide.write_bytes(b"Editor save")
                raise PermissionError("editor holds target")
        return replace(tmp, dest)

    monkeypatch.setattr(util.os, "replace", locked_once)
    code, res = h.run_cli("apply-record", "--turn", turn, "--apply")
    assert readme.read_bytes() == b"First"
    if save_during_retry:
        assert code != 0 and res["error"] == "TARGET_MODIFIED"
        assert res["details"]["applied_files"] == ["README.md"]
        assert guide.read_bytes() == b"Editor save" and len(attempts) == 1
    else:
        assert code == 0 and guide.read_bytes() == b"Second" and len(attempts) == 2
    assert not list(h.repo.glob("*.tmp"))


def test_record_save_error_returns_machine_readable_partial_result(h, monkeypatch):
    from autodispatch import util

    readme = h.repo / "README.md"
    guide = h.repo / "guide.md"
    guide.write_bytes(b"Original")
    proposal = {"protocol": "nexus/1", "kind": "record_proposal", "files": [
        {"path": "README.md", "content": "First"}, {"path": "guide.md", "content": "Second"},
    ]}
    _, turn = _seed_record_turn(h, json.dumps(proposal), context_files=[str(readme), str(guide)])
    replace = util.os.replace

    def fail_second(tmp, dest):
        if Path(dest) == guide:
            raise OSError("storage unavailable")
        return replace(tmp, dest)

    monkeypatch.setattr(util.os, "replace", fail_second)
    code, res = h.run_cli("apply-record", "--turn", turn, "--apply")
    assert code != 0 and res["error"] == "RECORD_IO_ERROR"
    assert res["details"]["path"] == "guide.md" and res["details"]["applied_files"] == ["README.md"]
    assert readme.read_bytes() == b"First" and guide.read_bytes() == b"Original"
    assert not list(h.repo.glob("*.tmp"))


@pytest.mark.parametrize("already_exists", [True, False])
def test_record_invalid_parent_rejected_before_any_write(h, already_exists):
    readme = h.repo / "README.md"
    original = readme.read_bytes()
    parent = h.repo / "docs" / "archive.md"
    files = [{"path": "README.md", "content": "First"},
             {"path": "docs/archive.md/guide.md", "content": "Second"}]
    if already_exists:
        parent.parent.mkdir(exist_ok=True)
        parent.write_bytes(b"existing")
    else:
        files.append({"path": "docs/ARCHIVE.md", "content": "Third"})
    proposal = {"protocol": "nexus/1", "kind": "record_proposal", "files": files}
    _, turn = _seed_record_turn(h, json.dumps(proposal), context_files=[str(readme)])
    for flags in ([], ["--apply"]):
        code, res = h.run_cli("apply-record", "--turn", turn, *flags)
        assert code != 0
        assert res["error"] == ("TARGET_PARENT_NOT_DIRECTORY" if already_exists else "DOCS_PATH_CONFLICT")
        assert readme.read_bytes() == original
        assert parent.is_file() == already_exists


@pytest.mark.parametrize("change", [
    {"content": ""}, {"content": " \r\n\t"}, {"content": "\ufeff  "},
    {"replacements": [{"old_text": "# Demo", "new_text": ""}]},
])
def test_record_blank_batch_keeps_both_targets(h, change):
    readme = h.repo / "README.md"
    original = readme.read_bytes()
    proposal = {"protocol": "nexus/1", "kind": "record_proposal", "files": [
        {"path": "docs/new.md", "content": "First\n"}, {"path": "README.md", **change}]}
    _, turn = _seed_record_turn(h, json.dumps(proposal), context_files=[str(readme)])
    for flags in ([], ["--apply"]):
        code, result = h.run_cli("apply-record", "--turn", turn, *flags)
        assert code and result["error"] == "EMPTY_RECORD_DOCUMENT"
        assert readme.read_bytes() == original and not (h.repo / "docs/new.md").exists()


def test_record_snapshot_collects_matching_stats_and_patch_once(h, monkeypatch):
    from autodispatch import record_context

    (h.repo / "app.py").write_bytes(b"VALUE = 3\n# diff --git fake\n")
    git = gitops.git
    expected_stat = gitops.diff_for_paths(h.repo, ["app.py"], revision=h.base_sha, stats=True)
    expected_patch = gitops.diff_for_paths(h.repo, ["app.py"], revision=h.base_sha)
    reads = []

    def count(args, *rest, **kw):
        if "diff" in args:
            reads.append(args)
        return git(args, *rest, **kw)

    monkeypatch.setattr(gitops, "git", count)
    data = record_context.build_git_diff_source(h.repo, diff_summary=True)["data"].decode()
    assert data.endswith(f"## Diff Stat\n{expected_stat.rstrip()}\n\n## Unified Diff\n{expected_patch.rstrip()}\n")
    assert len(reads) == 1


def test_record_preview_pins_proposal_across_cli_calls(h):
    readme = h.repo / "README.md"
    original = readme.read_bytes()
    proposal = {"protocol": "nexus/1", "kind": "record_proposal", "files": [
        {"path": "README.md", "content": "Reviewed\n"}]}
    session, turn = _seed_record_turn(h, json.dumps(proposal), context_files=[str(readme)])
    path = h.ctx.task_dir(session) / "turns" / f"{turn}.result.txt"
    code, preview = h.run_cli("apply-record", "--turn", turn)
    assert code == 0
    digest = sha256_bytes(path.read_bytes())
    proposal["files"][0]["content"] = "Updated\n"
    path.write_text(json.dumps(proposal), encoding="utf-8")
    code, result = h.run_cli("apply-record", "--turn", turn, "--apply")
    assert code and result["error"] == "PROPOSAL_MODIFIED"
    assert readme.read_bytes() == original and preview["proposal_sha256"] == digest
    code, second = h.run_cli("apply-record", "--turn", turn)
    assert code == 0 and second["proposal_sha256"] != digest
    code, applied = h.run_cli("apply-record", "--turn", turn, "--apply")
    assert code == 0 and applied["proposal_sha256"] == second["proposal_sha256"]
    assert readme.read_text(encoding="utf-8") == "Updated\n"


@pytest.mark.parametrize("state", ["QUEUED", "SENT", "OUTCOME_UNKNOWN"])
@pytest.mark.parametrize("same_session", [True, False])
def test_record_snapshot_checks_workspace_before_reading(h, monkeypatch, state, same_session):
    from autodispatch import record_context

    first = thin.create_session(h.ctx, str(h.repo), "first")
    session = first if same_session else thin.create_session(h.ctx, str(h.repo), "second")
    h.inject_turn(first["task_id"], "claude", "code", state)
    monkeypatch.setattr(record_context, "load_sources", lambda *_: pytest.fail("read log while writing"))
    monkeypatch.setattr(record_context, "build_git_diff_source", lambda *_a, **_k: pytest.fail("read partial diff"))
    code, result = _delegate_with_diff(h, "record", "Document", session["task_id"],
                                       context_files=[str(h.repo / "README.md")], from_git_diff=True)
    expected = "OUTCOME_UNKNOWN_PENDING" if state == "OUTCOME_UNKNOWN" else "CONTEXT_IN_FLIGHT"
    assert code and result["error"] == expected
    assert not (Path(session["shared_dir"]) / "record-context").exists()


@pytest.mark.parametrize("excerpt", [False, True])
def test_record_snapshot_rejects_writer_that_finished_during_preflight(h, monkeypatch, excerpt):
    from autodispatch import controller

    task = thin.create_session(h.ctx, str(h.repo), "document")
    other = thin.create_session(h.ctx, str(h.repo), "writer")
    sid = task["task_id"]

    def finish_writer(*args):
        turn = thin.submit(h.ctx, other["task_id"], "code", "finished while checking provider")
        (h.repo / "app.py").write_text("VALUE = 3\n", encoding="utf-8")
        h.store.update("turns", {"turn_id": turn}, {"status": "COMPLETED", "gate": "PASS"})
        h.store.notice(other["task_id"], "turn_finished", turn, role="claude", turn_kind="code")

    monkeypatch.setattr(thin, "ensure_preflight", finish_writer)
    monkeypatch.setattr(controller, "ensure_controller", lambda *_: None)
    monkeypatch.setattr(thin, "wait_turn", lambda *_a, **_k: pytest.fail("stale evidence dispatched"))
    if excerpt:
        code, result = h.run_cli("delegate", "record", "--session", sid, "--context-only",
                                 "--context-range", "app.py:1-1", "--message-file", str(h.repo / "README.md"))
    else:
        code, result = _delegate_with_diff(h, "record", "Document", sid, from_git_diff=True)
    assert code and result["error"] == "CONTEXT_STALE"
    assert not (Path(task["shared_dir"]) / "record-context").exists()


def test_writer_lookup_skips_inactive_session_paths(h, monkeypatch):
    from autodispatch import tasks

    task = thin.create_session(h.ctx, str(h.repo), "active")
    old = thin.create_session(h.ctx, str(h.repo), "inactive")
    dormant = str(h.root / "retired")
    h.store.update("tasks", {"task_id": old["task_id"]}, {"worktree": dormant})
    h.inject_turn(old["task_id"], "claude", "code", "COMPLETED")
    real_key = tasks.workspace_key

    def checked_key(path):
        assert path != dormant, "idle paths should not incur filesystem access"
        return real_key(path)

    monkeypatch.setattr(tasks, "workspace_key", checked_key)
    assert tasks.workspace_writer_conflict(h.store, task) is None
    h.inject_turn(task["task_id"], "claude", "code", "SENT")
    assert tasks.workspace_writer_conflict(h.store, task)["conflict"] == "WRITER_IN_FLIGHT"


def test_new_record_publishes_only_after_sync_and_never_clobbers(tmp_path, monkeypatch):
    from autodispatch import util

    target = tmp_path / "new.md"
    sync = util.os.fsync

    def race_after_sync(fd):
        sync(fd)
        assert not target.exists()
        target.write_bytes(b"User save")

    monkeypatch.setattr(util.os, "fsync", race_after_sync)
    with pytest.raises(FileExistsError):
        util.atomic_create_new_text(target, "Proposal")
    assert target.read_bytes() == b"User save"
    assert not list(tmp_path.glob("*.tmp"))


def test_provider_record_is_pinned_before_its_first_preview(h):
    h.start_controller()
    code, result = _delegate_with_diff(
        h, "record", "CMD:DOCS|docs/WORKLOG.md|Original\n",
        context_only=True, from_git_diff=True, structured=True,
    )
    assert code == 0 and result["ok"]
    turn = result["turn_id"]
    path = Path(result["result_text_path"])
    original = path.read_bytes()
    target = h.repo / "docs" / "NEW.md"
    path.write_text(json.dumps({"protocol": "nexus/1", "kind": "record_proposal", "files": [
        {"path": "docs/NEW.md", "base_sha256": "absent", "content": "Changed\n"}
    ]}), encoding="utf-8")
    for args in ((), ("--apply",)):
        code, result = h.run_cli("apply-record", "--turn", turn, *args)
        assert code and result["error"] == "PROPOSAL_MODIFIED"
        assert not target.exists()
    path.write_bytes(original)
    row = h.store.q1("SELECT context_json FROM turns WHERE turn_id=?", (turn,))
    flags = json.loads(row["context_json"])
    assert flags["provider_text_sha256"] == sha256_bytes(original)
    assert flags["record_context_only"] is True
    assert len([row for row in h.launches() if row["provider"] == "agy"]) == 1


def test_exact_new_json_attachment_is_one_snapshot_even_when_the_result_is_long(h):
    from autodispatch.record_context import build_git_diff_source, load_sources
    log = h.repo / "verify.log"
    log.write_text("pytest -q\n17 passed in 0.41s\n", encoding="utf-8")
    path = h.repo / "observations.json"
    path.write_text(json.dumps({"samples": ["opaque-marker"] * 78}), encoding="utf-8")
    attachments = load_sources([str(path), str(log)])

    def render(**overrides):
        return build_git_diff_source(h.repo, attachments=attachments,
                                     record_request="Describe changes.", **overrides)["data"].decode()

    body = render(diff_summary=True)
    assert "opaque-marker" not in body
    assert "observations.json" in body and sha256_bytes(path.read_bytes()) in body
    assert b"opaque-marker" in attachments[0]["data"]
    assert "opaque-marker" in render(diff_paths=["observations.json"])
    path.write_text(json.dumps({"samples": ["newer-marker"] * 64}), encoding="utf-8")
    assert "newer-marker" in render(diff_summary=True)


def test_attached_document_survives_base_omission_but_rejects_a_wrong_hash(h):
    target = h.repo / "README.md"
    original = target.read_bytes()
    entry = {"path": "README.md", "content": "Changed\n"}
    body = {"protocol": "nexus/1", "kind": "record_proposal", "files": [entry]}

    def preview():
        _, turn = _seed_record_turn(h, json.dumps(body), context_files=[str(target)])
        return h.run_cli("apply-record", "--turn", turn)

    assert preview()[0] == 0
    entry["base_sha256"] = "a" * 64
    code, response = preview()
    assert code and response["error"] == "TARGET_MODIFIED"
    assert target.read_bytes() == original
