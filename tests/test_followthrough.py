"""Review costs and local, non-authoritative handoff checks."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import pytest

from autodispatch import installer, prompts, review

SKILL = Path(installer.detect_source_layout()["skill_src"])


def helper(cwd, script, *args, code=0):
    result = subprocess.run(
        [sys.executable, "-B", str(SKILL / "scripts" / script), *args], cwd=cwd,
        capture_output=True, encoding="utf-8", timeout=15,
    )
    assert result.returncode == code, (result.stdout, result.stderr)
    return result.stdout


def test_writer_and_review_context_fit_below_previous_startup_cost():
    """Keep a complete implementation, but stop paying for repeated check scaffolding."""
    assert len(prompts.THIN_CLAUDE_SYSTEM.encode()) <= 2080
    assert len((SKILL / "SKILL.md").read_text(encoding="utf-8").encode()) <= 3420


def test_early_and_final_delivery_find_only_concrete_session_traces(tmp_path):
    pattern = ".nexus-captures-"
    (tmp_path / "readme.md").write_text("Usage", encoding="utf-8")
    (tmp_path / "run.mjs").write_text("line 1\nconst path = '" + pattern + "1234Abcd/out';\n")
    (tmp_path / "test.mjs").write_text("line 1\n// short\nconst dir = '" + pattern + "ABCDEF01';\n")
    (tmp_path / "keep.txt").write_text("\n".join(
        pattern + s for s in ["<id>", "deadbeef1", "01234567_more", "sample", "12345678-sample"]))
    files = ["--files", "run.mjs", "test.mjs", "keep.txt"]
    early = json.loads(helper(tmp_path, "delivery.py", ".", *files, code=1))
    final = json.loads(helper(tmp_path, "delivery.py", ".", "readme.md", *files, code=1))
    assert early["docs"] == 0 and final["docs"] == 1
    assert early["issues"] == final["issues"] == [
        {"file": 1, "line": 2, "kind": "capture"}, {"file": 2, "line": 3, "kind": "capture"}]
    assert "Abcd" not in str(early) and "ABCDEF" not in str(final)
    assert json.loads(helper(tmp_path, "delivery.py", ".", "--files", "keep.txt"))["issues"] == []
    for bad in ((), ("--files",), ("--files", "../bad")):
        assert "error" in json.loads(helper(tmp_path, "delivery.py", ".", *bad, code=2))


def test_review_read_once_omits_only_already_emitted_unchanged_lines(tmp_path):
    name = "module.py"
    (tmp_path / name).write_text("alpha\nbeta\ngamma\ndelta\n")
    folder = ".nexus-captures-local"
    log = tmp_path / folder
    log.mkdir()
    flag = ("--once", folder)
    first = helper(tmp_path, "ranges.py", *flag, name + ":2-3")
    second = helper(tmp_path, "ranges.py", *flag, name + ":1-")
    assert "beta" in first and "gamma" in first
    assert "alpha" in second and "delta" in second and "gamma" not in second and "beta" not in second
    assert "seen" in second
    assert "seen" in helper(tmp_path, "ranges.py", *flag, name + ":1-")
    assert "gamma" in helper(tmp_path, "ranges.py", name + ":1-")
    (tmp_path / name).write_text("alpha\nbeta\nGAMMA\ndelta\n")
    assert "GAMMA" in helper(tmp_path, "ranges.py", *flag, name + ":3-3")
    assert "beta" in helper(tmp_path, "ranges.py", *flag, name + ":2-3")
    assert all(b"beta" not in f.read_bytes() for f in log.iterdir())


def test_review_read_once_reports_eof_and_only_tracks_rendered_lines(tmp_path):
    name = "work.txt"
    folder = ".nexus-captures-case"
    (tmp_path / folder).mkdir()
    content = ["row-%03d %s" % (n, "a" * 1000) for n in range(45)]
    (tmp_path / name).write_text("\n".join(content))
    output = []
    flag = ("--once", folder)
    request = [name + ":1-"]
    for _ in range(5):
        part = helper(tmp_path, "ranges.py", *flag, *request)
        assert len(part.encode()) <= 24576
        output.extend(x for x in part.splitlines() if x.startswith("row-"))
        if "[remaining]" not in part:
            break
        request = json.loads(part.split("[remaining] ")[-1])
    assert output == content
    helper(tmp_path, "ranges.py", *flag, name + ":1-46", code=1)
    assert "seen" in helper(tmp_path, "ranges.py", *flag, name + ":1-45")


def test_review_read_once_fails_closed_outside_scratch(tmp_path):
    (tmp_path / "x").write_text("data\n")
    for directory in (".", "..", "missing", ".git", "arbitrary"):
        if directory not in (".", "..", "missing"):
            (tmp_path / directory).mkdir()
        assert not helper(tmp_path, "ranges.py", "--once", directory, "x:1-", code=1)
    assert not list((tmp_path / "arbitrary").iterdir())


def test_seen_is_local_content_bound_and_never_trusts_partial_or_damaged_reads(tmp_path):
    folder = ".nexus-captures-iso"
    capture = tmp_path / folder
    capture.mkdir()
    opts = ("--once", folder)
    for file in ["a.txt", "b.txt", ".env"]:
        (tmp_path / file).write_bytes(b"aaa\nbbb\nccc\n")
    helper(tmp_path, "ranges.py", *opts, "a.txt:1-", "b.txt:4-", code=1)
    assert not list(capture.iterdir())
    assert "aaa" in helper(tmp_path, "ranges.py", *opts, "a.txt:1-2")
    marker, = capture.iterdir()
    marker.write_bytes(b"x")
    assert "aaa" in helper(tmp_path, "ranges.py", *opts, "a.txt:1-2")
    text = helper(tmp_path, "ranges.py", *opts, "--near", "1", "bbb", "a.txt", "b.txt")
    assert text.count("aaa") == 1 and text.count("bbb") == 1 and text.count("ccc") == 2
    assert "[a.txt:3]" in text
    assert not helper(tmp_path, "ranges.py", *opts, ".env:1-", code=1)
    assert not helper(tmp_path, "ranges.py", *opts, "a.txt:3-", "a.txt:5-6", code=1)


def test_compare_reads_only_explicit_inputs_and_never_replays(tmp_path):
    entry = tmp_path / "runner.py"
    entry.write_text('from pathlib import Path\nPath("ran").touch()\nprint("not evidence")\n')
    dep = tmp_path / "data"
    dep.write_text("hello")
    job = ["--inputs", "runner.py", "data", "--", sys.executable, "runner.py", "private-argument"]
    receipt = json.loads(helper(tmp_path, "checks.py", *job))
    folder = tmp_path / receipt["dir"]
    (tmp_path / "ran").unlink()
    assert receipt["inputs_stable"] is True
    assert "private-argument" not in str(receipt) + "".join(p.read_text() for p in folder.iterdir())
    flags = ["--compare", folder.name]
    same = json.loads(helper(tmp_path, "checks.py", *flags, *job))
    assert same == {"matches": True, "ran": False}
    assert not (tmp_path / "ran").exists()
    (tmp_path / "unrelated").write_text("other")
    assert json.loads(helper(tmp_path, "checks.py", *flags, *job)) == same
    for other in [job[:-1], job[:2] + job[3:], [*job, "more"]]:
        assert json.loads(helper(tmp_path, "checks.py", *flags, *other, code=1))["matches"] is False
    dep.write_text("HELLO")
    assert json.loads(helper(tmp_path, "checks.py", *flags, *job, code=1))["matches"] is False
    dep.write_text("hello")
    (folder / "1.log").write_bytes(b"fake")
    assert json.loads(helper(tmp_path, "checks.py", *flags, *job, code=1))["matches"] is False
    assert not (tmp_path / "ran").exists()


@pytest.mark.parametrize("body", [
    "raise SystemExit(3)", "from pathlib import Path; Path('data').write_text('updated')",
])
def test_compare_never_reuses_failed_or_mutating_runs(tmp_path, body):
    (tmp_path / "data").write_text("start")
    job = ["--inputs", "data", "--", sys.executable, "-c", body]
    item = json.loads(helper(tmp_path, "checks.py", *job, code=int("Exit" in body)))
    assert json.loads(helper(tmp_path, "checks.py", "--compare", item["dir"], *job, code=1))["matches"] is False


def test_no_implicit_compare_or_private_project_files(tmp_path):
    (tmp_path / ".env").write_text("secret")
    (tmp_path / "x").write_text("input")
    for prefix in (["--inputs", ".env", "--"], ["--inputs", "../x", "--"], ["--compare", "."],
                   ["--inputs", "--"], ["--compare", ".nexus-captures-unavailable"]):
        helper(tmp_path, "checks.py", *prefix, sys.executable, "-c", "raise SystemExit(1)", code=1)
    assert not list(tmp_path.glob(".nexus-captures-*"))


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16"])
def test_pre_delivery_reports_all_lines_but_not_repeated_ids(tmp_path, encoding):
    ref = ".nexus-captures-" + "ab12cd34"
    target = tmp_path / "run.js"
    target.write_bytes((ref + " " + ref + "\r\nvar a=1;\r\n" + ref + "/x\n").encode(encoding))
    issue = json.loads(helper(tmp_path, "delivery.py", ".", "--files", target.name, code=1))
    assert issue == {"docs": 0, "checked": 0, "issues": [
        {"file": 1, "kind": "capture", "line": 1},
        {"file": 1, "kind": "capture", "line": 3},
    ]}
    assert ref not in str(issue)
    target.write_bytes(("\n".join([ref] * 27)).encode(encoding))
    many = json.loads(helper(tmp_path, "delivery.py", ".", "--files", target.name, code=1))
    assert len(many["issues"]) == 20 and many["omitted"] == 7


def test_many_distinct_failures_are_bounded_and_resolve_on_a_full_named_rerun():
    def batch(state, n):
        return [{"source_path": "sample.log", "data": "".join(
            f"{state} [nexus:sync] scenario {i}\n" for i in range(n)).encode()}]
    saved = {}
    assert review.evidence(["sync"], batch("FAIL", 130), conditions=saved) == {"failed": ["sync"]}
    assert len(json.dumps(saved)) < 1024
    assert review.evidence(["sync"], batch("PASS", 129), conditions=saved) == {"failed": ["sync"]}
    assert review.evidence(["sync"], batch("PASS", 130), conditions=saved) == {}
    assert saved == {}


def test_local_observations_use_real_file_and_line_after_examples():
    observed = {}
    logs = [{"source_path": "readme.md", "data": b"FAIL [nexus:focus] ignore"},
            {"source_path": "check.tap", "data": (
                b"Expected:\r\nFAIL [nexus:focus] example\r\n\r\n"
                b"\x1b[32mPASS [nexus:focus] close\x1b[0m\r\n"
                b"~~~\r\nFAIL [nexus:focus] example\r\n~~~\r\n")}]
    assert review.evidence(["focus"], logs, observed=observed) == {}
    assert observed == {"focus": {"file": 2, "line": 4, "result": "passed"}}


def test_explicit_scratch_tests_and_preview_assets_count_as_review_inputs(tmp_path):
    scratch = tmp_path / ".nexus-captures-original"
    scratch.mkdir()
    page = tmp_path / "index.html"
    page.write_text("<title>first</title>")
    script = scratch / "smoke.py"
    script.write_text("import sys, urllib.request\nassert b'first' in urllib.request.urlopen(sys.argv[1],timeout=3).read()\n")
    rel = script.relative_to(tmp_path).as_posix()
    cmd = ["--inputs", rel, "--", "--preview", "index.html", "--", sys.executable, rel, "{url}"]
    first = json.loads(helper(tmp_path, "checks.py", *cmd))
    assert first["inputs_stable"] and first["preview"]["closed"]
    compare = ["--compare", first["dir"], *cmd]
    assert json.loads(helper(tmp_path, "checks.py", *compare))["matches"]
    page.write_text("<title>second</title>")
    assert not json.loads(helper(tmp_path, "checks.py", *compare, code=1))["matches"]
    page.write_text("<title>first</title>")
    script.write_text("raise SystemExit(99)")
    assert not json.loads(helper(tmp_path, "checks.py", *compare, code=1))["matches"]
    unsafe = scratch / ".env"
    unsafe.write_text("test")
    helper(tmp_path, "checks.py", "--inputs", unsafe.relative_to(tmp_path).as_posix(),
           "--", sys.executable, "-V", code=1)
    assert len(list(tmp_path.glob(".nexus-captures-*"))) == 2


def test_comparison_rejects_changed_environment_and_missing_exits(tmp_path, monkeypatch):
    (tmp_path / "cli.py").write_text("print('test')")
    flags = ["--inputs", "cli.py", "--", sys.executable, "cli.py"]
    monkeypatch.setenv("TZ", "UTC")
    first = json.loads(helper(tmp_path, "checks.py", *flags))
    compare = ["--compare", first["dir"], *flags]
    monkeypatch.setenv("TZ", "Asia/Seoul")
    assert not json.loads(helper(tmp_path, "checks.py", *compare, code=1))["matches"]
    monkeypatch.setenv("TZ", "UTC")
    assert json.loads(helper(tmp_path, "checks.py", *compare))["matches"]
    (tmp_path / first["dir"] / first["evidence"]).unlink()
    assert not json.loads(helper(tmp_path, "checks.py", *compare, code=1))["matches"]


def test_review_delta_and_recovery_share_one_implementation_without_loading_workers():
    """Inspecting a settled workspace must never load the controller or provider adapters."""
    root = Path(__file__).resolve().parents[1]
    check = subprocess.run([sys.executable, "-B", "-c", """
import sys
from autodispatch import workspace_delta as delta
assert 'autodispatch.tasks' not in sys.modules
assert 'autodispatch.thin' not in sys.modules
assert 'autodispatch.controller' not in sys.modules
assert 'autodispatch.review_web' not in sys.modules
from autodispatch import tasks, thin
assert tasks.check_turn_delta is thin.check_turn_delta is delta.check_turn_delta
assert tasks.shared_changes is delta.shared_changes
assert tasks.writer_policy is delta.writer_policy
assert thin.turn_delta is delta.turn_delta and thin.capture_baseline is delta.capture_baseline
"""], capture_output=True, cwd=root, text=True, timeout=10)
    assert check.returncode == 0, check.stderr


def test_review_directory_accepts_conventional_project_spelling(tmp_path):
    folder = ".nexus-captures-ID"
    (tmp_path / folder).mkdir()
    (tmp_path / "check.txt").write_text("trigger\n")
    text = helper(tmp_path, "ranges.py", "--once", "./" + folder + "/", "check.txt:1-")
    assert "trigger" in text
    again = helper(tmp_path, "ranges.py", "--once", folder, "check.txt:1-")
    assert "seen" in again and "trigger" not in again
    assert not helper(tmp_path, "ranges.py", "--once", folder + "/../" + folder,
                      "check.txt:1-", code=1)


def test_terse_guidance_differentiates_an_attached_base_and_a_parallel_commit():
    record = prompts.THIN_GEMINI_SYSTEM + prompts._RECORD_FORMAT_STRUCTURED
    assert "omit base_sha256" in record and "attached" in record and '"absent"' in record
    assert "atomic" in prompts.THIN_CLAUDE_SYSTEM and "across clients" in prompts.THIN_CLAUDE_SYSTEM
    assert "simultaneous" in review.hint(["sync"])
    assert "simultaneous" not in review.hint(["focus", "scale", "history"])
    both = review.hint(["sync", "history"])
    assert "two tabs" in both and "reload" in both
    assert "two tabs" not in review.hint(["history"])
    assert "digits" in review.hint(["scale"]) and "10+" in review.hint(["scale"])
    assert len(review.hint(list(review._CUES)).encode()) <= 320


def test_receipt_reports_reusable_script_capture_literals_once_without_reopening_files(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from autodispatch import thin, gitops
    from autodispatch.controller import Controller
    from test_thin import Harness, receipt_fixture

    session = Harness(tmp_path)
    try:
        root = session.repo
        task = thin.create_session(session.ctx, str(root), "CLI fixture")
        old = root / "old.py"
        token = ".nexus-captures-" + "12cda7e9"
        old.write_text(token, encoding="utf-8")
        start = thin.capture_baseline(str(root), [])
        (root / "tests").mkdir()
        script = root / "tests" / "batch.py"
        script.write_text("# command\nfolder = '" + token + "'\n", encoding="utf-8")
        (root / "tests" / "another.mjs").write_text("#\n#\n" + token + "9" * 24, encoding="utf-8")
        (root / "third.txt").write_text(token + "suffix", encoding="utf-8")
        (root / token).mkdir()
        (root / token / "private.py").write_text(token, encoding="utf-8")
        (root / "packed.dat").write_bytes(b"\0" + token.encode())
        seen = []
        read = Path.read_bytes

        def count(path):
            if path == script:
                seen.append(path)
            return read(path)

        monkeypatch.setattr(Path, "read_bytes", count)
        turn = {"role": "claude", "context_json": json.dumps({"baseline": start})}
        post = Controller._thin_writer_report(SimpleNamespace(ctx=session.ctx), turn, task)
        assert len(seen) == 1
        assert post["capture_refs"] == ["tests/another.mjs:3", "tests/batch.py:2"]
        primary, _, _ = receipt_fixture(session, post=post)
        receipt = thin.brief_receipt(thin.result_view(session.ctx, primary))
        assert receipt["ok"] and "review_hint" not in receipt
        note = receipt["delivery_warning"]
        assert "tests/batch.py:2" in note and "tests/another.mjs:3" in note
        assert token not in note and "private" not in note
        assert session.launches() == []
        without_review = thin.turn_delta(str(root), start, [])
        assert not without_review.get("capture_refs")
        assert gitops.git(["remote"], root).strip() == ""
    finally:
        session.close()


def test_generated_capture_folders_keep_short_and_long_id_rules_in_sync(tmp_path):
    from autodispatch import record_context
    record_context.gitops.git(["init"], tmp_path)
    short = ".nexus-captures-" + "3B" * 4
    long = short + "0" * 24
    for folder in (short, long, "src/" + short, short + "1", short + "-docs"):
        p = tmp_path / folder
        p.mkdir(parents=True)
        (p / "notes.md").write_text("evidence-" + folder + "\n", encoding="utf-8")
    (tmp_path / "main.py").write_text("print(42)\n", encoding="utf-8")

    def build(**kw):
        return record_context.build_git_diff_source(
            tmp_path, record_request="Document the tool.", diff_summary=True, **kw)["data"].decode()

    brief = build()
    assert "evidence-" + short + "\n" not in brief and "evidence-" + long + "\n" not in brief
    assert "evidence-src/" + short in brief
    assert "evidence-" + short + "1" in brief and "evidence-" + short + "-docs" in brief
    assert "print(42)" in brief
    assert "evidence-" + short + "\n" in build(diff_paths=[short + "/notes.md"])


def test_review_note_combines_an_edited_retry_only_with_concurrent_persistence():
    import itertools

    for bits in itertools.product((False, True), repeat=len(review._CUES)):
        targets = [key for key, keep in zip(review._CUES, bits) if keep]
        note = review.note(targets)
        assert ("edited retry" in note) == {"sync", "history"}.issubset(targets)
        assert ("checkWrites" in note) == {"sync", "history"}.issubset(targets)
        assert ("old confirmation" in note) == ("focus" in targets)
        assert ("Enter" in note and "draft" in note) == ("focus" in targets)
        assert ("textIssues" in note) == ("scale" in targets)
        assert len(note.encode()) <= 160


def test_ownership_is_explicit_and_stale_confirmation_only_applies_to_joint_risks():
    code = prompts.THIN_CLAUDE_SYSTEM
    assert "Leave docs to Gemini" in code
    both = review.note(["sync", "reopen", "focus", "scale", "history"])
    assert "old confirmation" in both and "peer edit" in review.hint(["focus"]) and "textIssues" in both
    for subset in (["sync"], ["scale"], ["reopen"], ["history"], []):
        note = review.note(subset)
        assert "old confirmation" not in note
        assert ("textIssues" in note) == ("scale" in subset)
    assert "textIssues" not in code and len(both.encode()) <= 160


def test_whole_optional_reference_is_bounded_even_when_a_host_reads_it_anyway():
    docs = (SKILL / "references/commands.md").read_text(encoding="utf-8")
    assert len(docs.encode()) < 6_100
    for term in ("delivery_warning", "PROPOSAL_MODIFIED", "8/32", "delivery_ms", "denials_from",
                 "FAIL_MODEL", "4 MiB", "32 KiB", "never replay", "CONTEXT_IN_FLIGHT",
                 "changed_files_from", "covered_by", "split_before"):
        assert term in docs
    assert len((SKILL / "SKILL.md").read_text(encoding="utf-8").encode()) < 3_370


def test_review_group_stays_in_the_existing_capture_and_never_hides_other_reads(tmp_path):
    folder = ".nexus-captures-test"
    root = tmp_path / folder
    root.mkdir()
    (tmp_path / "notes.txt").write_bytes(b"header\nbody\n")

    def read(path, code=0):
        return helper(tmp_path, "ranges.py", "--once", path, "notes.txt:1-", code=code)

    group = folder + "/review"
    assert not helper(tmp_path, "ranges.py", "--once", group, "notes.txt:1-7", code=1)
    assert not (root / "review").exists()
    assert "body" in read(group)
    assert "body" not in read(group)
    assert "body" in read(folder)
    assert "body" in read(folder + "/second")
    assert "body" not in read(folder)
    (tmp_path / "notes.txt").write_bytes(b"changed\nbody\n")
    assert "body" in read(group)
    (root / "existing").write_bytes(b"user file")
    for path in (folder + "/existing", folder + "/.git", folder + "/../outside",
                 folder + "/sub/other", str(root / "absolute"), ".nexus-captures-missing/review"):
        assert not read(path, code=1)
    assert (root / "existing").read_bytes() == b"user file"
    assert not (tmp_path / "outside").exists() and not (tmp_path / ".nexus-captures-missing").exists()


def test_minimal_git_record_example_selects_snapshots_without_a_manual_patch(tmp_path):
    import re
    from autodispatch.cli import build_parser

    # Execute the minimal form a caller gets after omitting all optional groups.
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    example = next(line for line in text.splitlines() if line.startswith("<NEXUS> delegate record "))
    required = re.sub(r"\[[^\]]+\]", "", example).split()[1:]
    args = build_parser().parse_args(required)
    assert args.kind == "record" and args.context_only and args.structured
    assert args.from_git_diff and args.diff_summary and not args.diff_paths
    assert args.context_files == ["<LOG>"] and args.brief
    assert "non-Git" in text and "patches only on request" in text
    topic = helper(tmp_path, "ranges.py", "--topic", "record")
    assert "--from-git-diff --diff-summary" in topic and "patches only on request" in topic


def test_example_uses_bounded_evidence_and_reuses_the_same_checks_after_a_followup():
    entry = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    example = next(s for s in entry.splitlines() if s.startswith("<NEXUS> delegate record "))
    assert "--from-git-diff --diff-summary" in example and "--diff-path" not in example
    assert "case tables" in prompts.THIN_CLAUDE_SYSTEM
    assert "Reject same ID/new payload" in prompts.THIN_CLAUDE_SYSTEM
    body = "Change only the requested label.\n"
    later = prompts.thin_claude_turn({}, body, False)
    assert later.endswith("\n\n" + body) and "existing tests" in later.split("\n\n")[0]
    assert "same-ID" in review.hint(["sync"]) and "same-ID" not in review.hint(["scale"])
    browser = (SKILL / "references/browser.md").read_text(encoding="utf-8")
    assert "same-ID" in browser and "settled" in browser and "immediate" in browser


def test_ranges_first_visible_heading_shows_actual_eof_once_without_more_io(tmp_path):
    folder = ".nexus-captures-index"
    (tmp_path / folder).mkdir()
    plain = tmp_path / "notes.txt"
    plain.write_bytes(b"alpha\r\nbeta\r\ngamma")
    (tmp_path / "other.py").write_bytes(b"x\n\ny\nz\n")
    args = ("--once", folder)
    result = helper(tmp_path, "ranges.py", *args, "notes.txt:1-1", "notes.txt:3-3", "other.py:1-2")
    assert result.count("[EOF 3]") == 1 and result.count("[EOF 4]") == 1
    assert "beta" not in result and "gamma" in result and "[notes.txt:3]" in result
    left = helper(tmp_path, "ranges.py", *args, "notes.txt:1-")
    assert "[notes.txt:2] [EOF 3]" in left and "beta" in left
    assert "[EOF" not in helper(tmp_path, "ranges.py", *args, "notes.txt:1-3")
    assert "[EOF" not in helper(tmp_path, "ranges.py", "notes.txt:1-2")
    plain.write_bytes(b"new\nline\n")
    assert "[EOF 2]" in helper(tmp_path, "ranges.py", *args, "notes.txt:1-")
    assert not helper(tmp_path, "ranges.py", *args, "notes.txt:1-3", code=1)
    large = tmp_path / "large.txt"
    large.write_bytes((b"alpha\n" * 180000))
    assert "[EOF" not in helper(tmp_path, "ranges.py", *args, "large.txt:1-1")


def test_one_shot_http_check_frees_its_port_and_never_starts_a_child(tmp_path, monkeypatch, capsys):
    import runpy
    import socket

    root = tmp_path / "미리 보기! 😀"
    root.mkdir()
    monkeypatch.chdir(root)
    blob = "페이지 본문".encode()
    (root / "index.html").write_bytes(blob)
    checks = runpy.run_path(str(SKILL / "scripts/checks.py"))
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("external server"))
    port = 0
    for _ in range(3):
        assert checks["run"](["--get", str(port)]) == 0
        output = capsys.readouterr().out
        data = json.loads(output)
        assert "페이지" not in output and data["http"] == 200 and data["bytes"] == len(blob)
        assert data["preview"]["closed"] is True
        assert not port or data["preview"]["port"] == port
        port = data["preview"]["port"]
        assert 1024 <= port <= 65535
        with socket.socket() as s:
            s.settimeout(0.3)
            assert s.connect_ex(("127.0.0.1", port)) != 0
    assert [f.name for f in root.iterdir()] == ["index.html"]


def test_http_check_fails_closed_on_busy_port_and_invalid_input(tmp_path):
    import socket

    (tmp_path / "index.html").write_bytes(b"index")
    with socket.socket() as existing:
        existing.bind(("127.0.0.1", 0))
        existing.listen()
        port = str(existing.getsockname()[1])
        assert helper(tmp_path, "checks.py", "--get", port, code=1) == ""
        existing.settimeout(0.15)
        with pytest.raises(TimeoutError):
            existing.accept()
        with socket.create_connection(("127.0.0.1", int(port)), timeout=2):
            peer, _ = existing.accept()
            peer.close()
    for args in ((), ("-1",), ("443",), ("65536",), ("localhost",), ("0", "--", "python")):
        assert helper(tmp_path, "checks.py", "--get", *args, code=1) == ""
    (tmp_path / "index.html").write_bytes(b"")
    assert helper(tmp_path, "checks.py", "--get", "0", code=1) == ""
    (tmp_path / "index.html").unlink()
    assert helper(tmp_path, "checks.py", "--get", "0", code=1) == ""


def test_local_http_entry_distinguishes_a_root_check_from_a_browser_run():
    entry = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    browser = (SKILL / "references/browser.md").read_text(encoding="utf-8")
    assert "checks.py --get PORT" in entry and "checks.py --preview" in entry
    assert "0=free" in entry and "--get" in browser and "index.html" in browser
    assert "project-relative" in entry and len(entry.encode()) <= 3367
    assert "standalone server" in browser
    for name in ("README.md", "README.ko.md"):
        docs = (SKILL.parent / name).read_text(encoding="utf-8")
        assert "--get PORT" in docs and "--preview" in docs and "FAIL_QUOTA" in docs


@pytest.mark.parametrize("fault", ["timeout", "partial", "status", "length"])
def test_broken_http_check_never_claims_success_or_leaves_a_listener(tmp_path, monkeypatch, capsys, fault):
    from http.client import HTTPConnection, IncompleteRead
    import runpy
    import socket

    (tmp_path / "index.html").write_bytes(b"html")
    monkeypatch.chdir(tmp_path)
    checks = runpy.run_path(str(SKILL / "scripts/checks.py"))
    original = HTTPConnection.getresponse
    seen = []

    def fail(client):
        seen.append(client.port)
        if fault == "timeout":
            raise TimeoutError
        if fault == "partial":
            raise IncompleteRead(b"xx", 2)
        response = original(client)
        if fault == "status":
            response.status = 404
        else:
            response.headers.replace_header("Content-Length", "700")
        return response

    monkeypatch.setattr(HTTPConnection, "getresponse", fail)
    with pytest.raises((ValueError, OSError)):
        checks["run"](["--get", "0"])
    assert len(seen) == 1
    assert capsys.readouterr().out == ""
    with socket.socket() as connection:
        connection.settimeout(0.3)
        assert connection.connect_ex(("127.0.0.1", seen[0])) != 0


def test_packaged_command_outline_is_a_safe_topic_index(tmp_path):
    ref = SKILL / "references/commands.md"
    result = helper(tmp_path, "ranges.py", "--outline", str(ref))
    assert list(json.loads(result)) == ["references/commands.md"]
    card = next(iter(json.loads(result).values()))
    lines = ref.read_text(encoding="utf-8").splitlines()
    assert card["lines"] == len(lines)
    assert list(map(int, card["at"])) == [i for i, s in enumerate(lines, 1) if s.startswith("## ")]
    assert {"--topic filters", "--topic wait", "--topic record"} <= set(card["at"].values())
    assert "--message-file" not in result and str(SKILL) not in result and len(result.encode()) < 365
    for topic in card["at"].values():
        body = helper(tmp_path, "ranges.py", *topic.split())
        assert body.startswith("## ") and body.count("\n## ") == 0
    unrelated = tmp_path / "references/commands.md"
    unrelated.parent.mkdir()
    unrelated.write_text("## External file", encoding="utf-8")
    for bad in (unrelated, ref.with_name("audited.md"), ref.parent / ".." / "references/commands.md"):
        assert not helper(tmp_path, "ranges.py", "--outline", str(bad), code=1)
    assert not helper(tmp_path, "ranges.py", "--outline", str(ref), str(unrelated), code=1)


def test_one_shot_explicit_assets_share_listener_and_verify_actual_bytes(tmp_path, monkeypatch, capsys):
    from http.client import HTTPConnection
    import runpy
    import socket

    monkeypatch.chdir(tmp_path)
    (tmp_path / "index.html").write_bytes(b"html")
    (tmp_path / "a b").mkdir()
    (tmp_path / "a b/한%.css").write_bytes(b"body{}")
    (tmp_path / "app.js").write_bytes(b"app()")
    checks = runpy.run_path(str(SKILL / "scripts/checks.py"))
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("external process"))
    request, response = HTTPConnection.request, HTTPConnection.getresponse
    sent = []

    def track(client, method, path, *a, **kw):
        sent.append((client.host, client.port, method, path))
        return request(client, method, path, *a, **kw)

    monkeypatch.setattr(HTTPConnection, "request", track)
    args = ["--get", "0", "a b/한%.css", "app.js", "app.js", "index.html"]
    assert not checks["run"](args)
    result = json.loads(capsys.readouterr().out)
    port = result["preview"]["port"]
    assert result["http"] == 200 and result["bytes"] == 4 and result["assets"] == 2
    assert result["preview"]["closed"] is True
    assert sent == [("127.0.0.1", port, "GET", key) for key in ("/", "/a%20b/%ED%95%9C%25.css", "/app.js")]

    def tamper(client):
        current = response(client)
        if sent[-1][3] == "/app.js":
            current.read = lambda: b"bad()"
        return current

    monkeypatch.setattr(HTTPConnection, "getresponse", tamper)
    with pytest.raises(ValueError):
        checks["run"](args)
    assert len(sent) == 6 and not capsys.readouterr().out
    for port in {s[1] for s in sent}:
        with socket.socket() as sock:
            sock.settimeout(.3)
            assert sock.connect_ex(("127.0.0.1", port)) != 0
    (tmp_path / ".hidden.js").write_bytes(b"hidden")
    for bad in (".hidden.js", "../asset.js", str(tmp_path / "app.js"), "app.js?q", "missing.js"):
        with pytest.raises((ValueError, OSError)):
            checks["run"](["--get", "0", bad])
    assert len(sent) == 6 and not capsys.readouterr().out


def test_narrow_zoom_checks_use_combined_risks_before_wide_test_expansion():
    scale = review.hint(["scale"])
    assert "narrow" in scale and "together" in scale and "200%" in scale
    assert "narrow" not in review.hint(["history", "sync"])
    prefix = prompts.THIN_CLAUDE_SYSTEM
    assert "together" in prefix and "narrow" in prefix and "200%" in prefix
    assert "before expanding" in prefix and "case tables" in prefix
    assert len(prefix.encode()) < 2080  # previous verified prefix, retaining recovery and data safety
    entry = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    assert "bare" in entry and "http.server" in entry and len(entry.encode()) < 3366


@pytest.mark.parametrize("decl", [
    "function persist(k, v) { try { storage.setItem(k, v); } catch (e) { throw e; } }",
    "const persist = (k, v) => { storage.setItem(k, v); };",
])
@pytest.mark.parametrize("nested", [False, True])
def test_review_follows_local_storage_writers_to_the_update_without_expanding_the_batch(decl, nested):
    # The raw helper alone says nothing about concurrent modifications.
    join = "\n" * 27
    source = join.join([
        "const read = () => JSON.parse(storage.getItem(KEY));",
        decl,
        "function transfer(item) { persist(KEY, pack(item)); }" if nested else "persist(KEY, initial);",
        "function change(update) {\n  const next = update(read());\n  "
        + ("transfer(next);" if nested else "persist(KEY, next);") + "\n}",
        '/* persist(KEY, ignored); transfer(unused); */',
        'const text = "persist(KEY, secret); transfer(copy);";',
        "unrelated.persist(KEY, noise);",
    ])
    selected = review.ReviewRanges()
    for i in range(10):
        review.signals(f"theme{i}.css", b"@media(width < 31em){}", anchors=selected)
    flags = review.signals("lib/storage.js", source.encode(), anchors=selected)
    assert flags == (False, False, False, True)
    assert len(selected) <= 8 and len(" ".join(selected).encode()) <= 512
    seen = []
    for item in selected:
        if item.startswith("lib/storage.js:"):
            first, last = map(int, item.split(":")[1].split("-"))
            seen.extend(source.splitlines()[first - 1:last])
    snippet = "\n".join(seen)
    assert "storage.setItem" in snippet and "update(read())" in snippet
    assert all(key not in snippet for key in ("noise", "secret", "ignored"))
    assert all("persist" not in item and "KEY" not in item for item in selected)


def test_review_ignores_ambiguous_local_helpers_and_non_source_calls():
    pad = "\n" * 40
    body = ("let v = JSON.parse(db.getItem(key));\n"
            "function save(k, v) { db.setItem(k, v); }")
    for extra in ('function save(k,v) { sink(k,v); }', 'const o = { save: 0 }; // save(k,v)'):
        spans = []
        source = pad.join([body, extra, "save(key, changed);" if extra.startswith("function") else "o.save(key, v);"])
        review.signals("cache.js", source.encode(), anchors=spans)
        assert spans and all(int(item.rsplit("-", 1)[1]) < 30 for item in spans)
    for path in ("tests/cache.js", "dist/cache.js", "cache.test.js", ".env"):
        spans = []
        review.signals(path, (body + pad + "save(key,v);").encode(), anchors=spans)
        assert not spans


def test_concurrent_commit_and_layout_cues_stay_scoped_and_short():
    # Keep optional checks with the corresponding risks. No global checklist.
    targets = review.scope(dict(stored_records=True, client_sync=True, text_layout=True,
                                dialog_reentry=True))
    assert "same tick" in review.note(targets) and "checkWrites" in review.note(targets)
    assert "same tick" not in review.note(["sync"])
    assert "same tick" not in review.note(["history"])
    assert "3+ digits" in review.hint(["scale"])
    assert "3+ digits" not in review.hint(["sync"])
    assert len(review.hint(targets).encode()) <= 320 and len(review.note(targets).encode()) <= 160
    prefix = prompts.THIN_CLAUDE_SYSTEM
    assert "lock" in prefix and "reread" in prefix and "both" in prefix
    assert "3+ digits" in prefix and len(prefix.encode()) < 2079
    browser = (SKILL / "references/browser.md").read_text(encoding="utf-8")
    assert "Enter" in browser and "draft" in browser and "3+ digits" in browser


@pytest.mark.parametrize("prefix", ["root.", "host?.", "window.", "env.frame.", "globalThis?."])
def test_review_recognizes_qualified_lock_requests_without_expanding_receivers(prefix):
    snippet = f"{prefix}navigator?.locks?.request('channel', apply);"
    assert review.signals("lib/coord.ts", snippet.encode())[1]
    for other in ("mynavigator.locks.request('x', cb)", "bus.addEventListener('storage', cb)",
                  "navigator.locks.requested()", f"/*{snippet}*/", f'"{snippet}"'):
        assert not review.signals("lib/coord.ts", other.encode())[1]
    assert not review.signals("tests/coord.test.ts", snippet.encode())[1]


def test_review_keeps_the_enclosing_update_over_a_late_standalone_call():
    data = ("\n" * 30).join([
        "function read() { return store.getItem(key); }",
        "function write(v) { store.setItem(key, v); }",
        "function transfer(v) { write(v); }",
        "function change() { transfer(edit(read())); }",
        "write(anotherCopy);",
    ])
    anchors = review.ReviewRanges()
    review.signals("lib/save.js", data.encode(), anchors=anchors)
    lines = set()
    for span in anchors:
        start, stop = map(int, span.split(":")[1].split("-"))
        lines.update(range(start, stop + 1))
    assert 91 in lines and 121 not in lines
    assert len(anchors) <= 8 and len(" ".join(anchors).encode()) <= 512


def test_review_follows_a_shared_transaction_over_an_isolated_recovery_caller():
    data = ("\n" * 30).join([
        "function write(v) { store.setItem(key, v); }",
        "function put(v) { write(v); }",
        "function update(change) { return put(change(store.getItem(key))); }",
        "function edit() { update(modify); }",
        "function restore() { put(blank); }",
    ])
    anchors = review.ReviewRanges()
    review.signals("lib/save.js", data.encode(), anchors=anchors)
    regions = [list(map(int, span.split(":")[1].split("-"))) for span in anchors]
    assert any(start <= 61 <= stop for start, stop in regions)
    assert not any(start <= 121 <= stop for start, stop in regions)


def test_review_retains_mutations_after_reusable_initialization():
    data = ("\n" * 30).join([
        "function read() { load(); }",
        "function save(v) { store.setItem(key, v); }",
        "function load() { if (!store.getItem(key)) save(seed); }",
        "function change({value}) { save(value); }",
    ])
    anchors = review.ReviewRanges()
    review.signals("lib/database.js", data.encode(), anchors=anchors)
    assert any(a <= 91 <= b for a, b in (map(int, s.split(":")[1].split("-")) for s in anchors))


def test_default_review_uses_spans_and_preserves_edits_while_saves_wait():
    entry = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    first = prompts.thin_claude_turn({"worktree": "."}, "work", True)
    again = prompts.thin_claude_turn({"worktree": "."}, "update", False)
    assert "--once DIR <review_ranges...>" in entry and "Attach patches only on request" in entry
    assert "Retain new input during saves" in first and "lock reread-write or stop" in prompts.THIN_CLAUDE_SYSTEM
    assert "nonempty regular files" in prompts.thin_claude_turn({"worktree": "."}, "", True, tools=["Write", "Bash"])
    assert "during saves" not in again and "Use free ports" in first
    assert "Reject same ID" in prompts.THIN_CLAUDE_SYSTEM and "Measure digit splits" in prompts.THIN_CLAUDE_SYSTEM
    assert len(entry.encode()) <= 3353 and len(prompts.THIN_CLAUDE_SYSTEM.encode()) <= 2077


@pytest.mark.parametrize("guard", [
    "const api = root.navigator && root.navigator.locks;",
    "if (!navigator?.locks) return conflict();",
    "const queue = window.navigator.locks || null;",
])
def test_write_review_finds_lock_fallback_without_asserting_synchronization(guard):
    # The request can use a local alias. The availability check is a useful
    # navigation target, but it cannot establish that synchronization runs.
    padding = "\n" * 18
    later = "localStorage.setItem(key, value);\nlocalStorage.getItem(key);"
    source = f"{guard}\nif (!api) return persist();{padding}{later}"
    anchors = review.ReviewRanges()
    assert not review.signals("lib/repo.ts", source.encode(), anchors=anchors)[1]
    assert any(span.startswith("lib/repo.ts:1-") for span in anchors)
    assert len(anchors) == 2
    for text in (f"// {guard}", f"/* {guard} */", f"'{guard}'", "if (navigator.locksOnly) {}",
                 "const api = mynavigator.locks;", "const api = navigator.locks.requested();"):
        other = review.ReviewRanges()
        review.signals("lib/other.ts", (text + padding + later).encode(), anchors=other)
        assert not any(item.startswith("lib/other.ts:1-") for item in other)
    for path, body in (("lib/readonly.ts", guard), ("tests/save.ts", source), ("app.min.js", source)):
        skipped = review.ReviewRanges()
        review.signals(path, body.encode(), anchors=skipped)
        assert not skipped


def test_lock_absence_only_expands_a_concurrent_storage_check():
    targets = list(review._CUES)
    assert "±lock" in review.note(targets) and len(review.note(targets).encode()) <= 160
    assert all("±lock" not in review.note([scope]) for scope in targets)
    browser = (SKILL / "references/browser.md").read_text(encoding="utf-8")
    assert "without Web Locks" in browser and "both" in browser
    assert "without locks" in prompts.THIN_CLAUDE_SYSTEM
    assert "Reuse scripts" in prompts.THIN_CLAUDE_SYSTEM and "fixtures" in prompts.THIN_CLAUDE_SYSTEM
    assert len(prompts.THIN_CLAUDE_SYSTEM.encode()) <= 2077


def test_pending_navigation_and_compact_ui_checks_are_distinct_from_settled_reload():
    sync = review.hint(["sync"])
    prefix = prompts.THIN_CLAUDE_SYSTEM
    browser = (SKILL / "references/browser.md").read_text(encoding="utf-8")
    for layer in (browser, sync):
        assert "pending reload" in layer and "warn" in layer
    assert "pending reload" not in review.hint(["scale", "history", "focus", "reopen"])
    assert "pending reload" not in prefix and "pending reload" not in (SKILL / "SKILL.md").read_text(encoding="utf-8")
    assert "Retain new input during saves" in prompts.thin_claude_turn({"worktree": "."}, "", True)
    assert "checkStale" in sync and "checkUpdates" in sync and "back mid-save" in sync
    assert "pageOverflow" in browser and "fit:true" in browser
    assert "after reload" in browser and "after reload" in prefix
    assert "crops" in prefix and "templates" in prefix
    assert len(prefix.encode()) <= 2077 and len(browser.encode()) <= 2239


def test_inspection_starts_with_specific_gaps_and_preserves_explicit_requests():
    skill = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    assert "trace" in skill.lower() and "assertions" in skill and "--outline" in skill
    assert "diff spans" in prompts.THIN_GEMINI_SYSTEM
    assert "verified" in prompts.THIN_GEMINI_SYSTEM
    assert "--diff-exclude" in skill and "--from-git-diff --diff-summary --context-file" in skill
    assert len(skill.encode()) <= 3346


def test_peer_review_gives_a_measurable_race_and_a_separate_stale_action():
    # Starting two forms at once is compatible with sequential saves. Confirm
    # an intervening edit separately, before the first client can act on it.
    for flags in ([], ["sync"], ["history"], ["scale", "reopen"]):
        assert "checkRace" not in review.note(flags)
    joint = review.note(["sync", "history"])
    assert "checkRace" in joint and "checkWrites" in joint
    assert "checkRace" not in review.note(["reopen", "sync", "focus"])
    assert "peer edit" in review.hint(["focus"])
    assert "confirm" in review.hint(["focus"])
    assert "checkRace" in (SKILL / "references/browser.md").read_text(encoding="utf-8")
    assert "checkRace" not in (SKILL / "SKILL.md").read_text(encoding="utf-8")
    assert "checkRace" not in prompts.THIN_CLAUDE_SYSTEM
    assert len(review.hint(list(review._CUES)).encode()) <= 320


def test_implementation_uses_shared_setup_and_leaves_the_matrix_to_independent_review():
    # Preserve early feedback and product guarantees. The implementation role
    # should not build a second set of the reviewer's stress fixtures by default.
    worker = prompts.THIN_CLAUDE_SYSTEM
    assert "first runnable" in worker and "shared" in worker
    assert "Codex" in worker and "stress" in worker
    assert "lock reread-write or stop" in worker
    assert "recheck" in worker.lower() and "confirmation" in worker
    assert len(worker.encode()) < 1850
    for detail in ("checkWrites", "checkStale", "edit then revert", "Tab, arrows and dialog return"):
        assert detail not in worker
        assert detail in (SKILL / "references/browser.md").read_text(encoding="utf-8")
    for flag in ("Bash", "PowerShell"):
        msg = prompts.thin_claude_turn({}, "원문\n", True, tools=[flag, "Write"])
        assert msg.endswith("\n\n원문\n")
        assert "idempotent retries" in msg


def test_review_prioritizes_uncovered_assertions_before_recording():
    entry = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    assert "Test gaps before drafting" in entry and "review_hint" not in entry
    assert "checkRace" not in entry and "review_gaps" not in entry
    assert "final logs" in prompts.THIN_GEMINI_SYSTEM
    assert "diff spans only for gaps" in prompts.THIN_GEMINI_SYSTEM
    assert len(entry.encode()) < 3345


def test_verified_examples_travel_as_evidence_without_expanding_test_sources(tmp_path):
    """A passing summary can carry concrete examples without the source of the test."""
    from types import SimpleNamespace
    from autodispatch import record_context

    root = tmp_path / "state"
    shared = root / "shared"
    shared.mkdir(parents=True)
    log = tmp_path / "evidence.log"
    report = "python -m unittest\nexit=0\n2 passed\nnormal 3 -> 9\nboundary 0 -> 0\n"
    log.write_text(report, encoding="utf-8")
    rows = record_context.load_sources([str(log)])
    assert record_context.has_verification_log(rows)
    request = "Summarize the checks and include the verified normal and boundary examples."
    assert record_context._record_omissions(["calc.py", "tests/test_calc.py", "site.css"], request) == {
        "tests/test_calc.py", "site.css",
    }
    task = {"task_id": "local", "shared_dir": str(shared), "worktree": str(tmp_path)}
    index = record_context.stage_sources(SimpleNamespace(task_dir=lambda _: root), task, rows)
    draft = prompts.thin_gemini_turn(task, request + "\n" + index, True, context_only=True, structured=True)
    log.write_text("later, unrelated run", encoding="utf-8")
    manifest = json.loads(next(shared.rglob("manifest.json")).read_text(encoding="utf-8"))
    assert len(manifest["files"]) == 1
    assert Path(manifest["files"][0]["path"]).read_text(encoding="utf-8") == report
    assert "3 -> 9" not in draft and "0 -> 0" not in draft
    entry = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    for stage in (entry, prompts.THIN_CLAUDE_SYSTEM, prompts.THIN_GEMINI_SYSTEM):
        assert all(word in stage.lower() for word in ("verified", "normal", "boundary"))


def test_queued_save_handoff_distinguishes_pending_and_settled_results():
    browser = (SKILL / "references/browser.md").read_text(encoding="utf-8")
    assert "{reload:writer}" in browser and "loopback" in browser
    assert "settled" in browser and "pending reload" in browser
    assert "input mid-save" in browser and "after commit" in browser
    assert "{reload:writer}" not in (SKILL / "SKILL.md").read_text(encoding="utf-8")
    assert "mid-save" in prompts.THIN_CLAUDE_SYSTEM
