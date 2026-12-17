"""Offline coverage for the optional verification helpers (no CLI or model session)."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import subprocess
import sys

import pytest

from autodispatch import installer

SKILL = Path(installer.detect_source_layout()["skill_src"])
SCRIPT = SKILL / "scripts" / "ranges.py"
spec = importlib.util.spec_from_file_location("review_ranges", SCRIPT)
assert spec and spec.loader
ranges = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ranges)


@pytest.mark.parametrize("status", [0, 7])
def test_check_runner_keeps_the_first_diagnostic_and_the_real_exit_within_tail_budget(tmp_path, status):
    script = "print('setup\\nFAIL first case\\nAssertionError: missing effect');print('x'*1800);print('final');exit({})".format(status)
    result = subprocess.run([sys.executable, str(SKILL / "scripts/checks.py"), sys.executable, "-c", script],
                            cwd=tmp_path, capture_output=True, timeout=10)
    report = json.loads(result.stdout)
    row, = report["results"]
    assert row["exit"] == status and result.returncode == int(status != 0)
    assert row["tail"].endswith("final")
    assert (tmp_path / report["dir"] / row["log"]).stat().st_size == row["bytes"]
    if status:
        assert row["first_failure"].startswith("FAIL first case")
        assert "AssertionError: missing effect" in row["first_failure"]
        assert len(row["tail"]) + len(row["first_failure"]) <= 480
    else:
        assert "first_failure" not in row


def test_check_previews_keep_whole_characters_and_preserve_real_encoding_errors():
    import io
    import runpy

    summarize = runpy.run_path(str(SKILL / "scripts/checks.py"))["_summary"]
    for char in ("é", "값", "🔎"):
        for pad in range(4):
            for offset in range(4):
                raw = ("FAIL " + "x" * pad + char * 150 + "\n" + char * 240 + "!" * offset + "끝").encode()
                for code in (0, 1):
                    stream = io.BytesIO(raw)
                    row = summarize(stream, code)
                    a = row.get("first_failure", "")
                    b = row["tail"]
                    assert "\ufffd" not in a + b
                    assert (a.startswith("FAIL ") if code else not a) and b.endswith("끝")
                    assert len((a + b).encode()) <= 480
                    assert stream.getvalue() == raw and row["bytes"] == len(raw)
    assert summarize(io.BytesIO(b"bad \xff byte"), 0)["tail"] == "bad \ufffd byte"


def test_helpers_ship_from_the_allowlist_without_adding_a_runtime_dependency():
    layout = installer.detect_source_layout()
    payload = installer.collect_payload(layout)
    for name in ("ranges.py", "probes.cjs", "delivery.py", "checks.py"):
        key = "scripts/" + name
        assert payload[key] == (SKILL / key).read_bytes()
    assert "scripts/runtime/autodispatch/probes.cjs" not in payload
    assert not any(key.startswith("scripts/node_modules/") for key in payload)
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    assert "scripts/ranges.py" in text and "(references/browser.md)" in text
    browser = payload["references/browser.md"].decode()
    assert browser == (SKILL / "references/browser.md").read_text(encoding="utf-8")
    for name in ("checkWrites", "failReadAfterWrite", "textIssues", "probes.cjs", "review_hint", "review_gaps"):
        assert name in browser and name not in text


def test_default_entry_does_not_offer_full_manuals_or_require_a_reference_read():
    from autodispatch import skillcheck

    payload = installer.collect_payload(installer.detect_source_layout())
    entry = payload["SKILL.md"].decode()
    commands = [line.removeprefix("<NEXUS> ") for line in entry.splitlines() if line.startswith("<NEXUS> ")]
    for prefix in ("delegate code --project", "delegate code --session", "delegate research",
                   "delegate record", "apply-record"):
        assert any(cmd.startswith(prefix) for cmd in commands)
    # A supplied launcher needs no discovery. Don't point a reader at manuals before dispatch.
    before_code = entry.split("<NEXUS> delegate code --project")[0]
    assert "references/" not in before_code and "--topic launcher" in before_code
    assert len(payload["SKILL.md"]) <= 3600
    assert "Use when" in entry.split("---", 2)[1] and "$nexus" in entry.split("---", 2)[1]
    for manual in ("commands.md", "audited.md", "audited-recovery.md"):
        assert manual not in entry
    result = skillcheck.validate(SKILL)
    assert result["ok"], result["errors"]
    # Still reachable in a clean package, including audit and recovery paths.
    linked = {(Path(e["source"]).parent / e["target"]).as_posix() for e in result["referenced_resources"]}
    assert {"references/commands.md", "references/audited.md", "references/audited-recovery.md",
            "references/recovery.md"} <= linked
    for edge in result["referenced_resources"]:
        if edge["source"] == "SKILL.md" and edge["target"].startswith("references/"):
            assert len(payload[edge["target"]]) <= 3072
    # Even an unnecessary full read of the ordinary manuals should fit the
    # previous 12,745-byte budget. Keep one canonical static batch example.
    docs = [payload[name].replace(b"\r\n", b"\n") for name in (
        "SKILL.md", "references/manuals.md", "references/commands.md", "references/browser.md")]
    assert sum(map(len, docs)) <= 12_745
    assert sum(d.count(b"checks.py --preview") for d in docs) == 1


def test_startup_topics_stay_small_and_do_not_suggest_audit_or_bulk_reads():
    code, wait = (ranges.render(["--topic", name]) for name in ("code", "wait"))
    pair = ranges.render(["--topic", "code,wait,code"])
    assert pair == code + wait
    assert len(code) <= 640 and len(pair) <= 1024
    assert all(name not in pair for name in (b"commands.md", b"audited.md", b"audited-recovery.md"))
    assert b"--session" in code and b"recovery.md" in wait
    # Answer the common wait and attachment questions without a full manual lookup.
    assert b"waits" in code and b"--context-file" in code and b"--topic record" in code


def test_default_path_is_self_contained_and_reuses_only_current_evidence():
    from autodispatch import prompts

    entry = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    start = entry.split("<NEXUS> delegate code --project", 1)[0]
    assert "no help or manuals" in start and "missing" in start
    assert "full command" in start and "`& \"<NEXUS>\"` first" not in start
    assert "[remaining] lists args" in entry and "unchanged inputs" in entry
    assert "--remaining" not in entry and "skill status" in prompts.THIN_CLAUDE_SYSTEM
    assert "checks.py --preview" in entry and "{url}" in entry
    assert len(entry.encode()) <= 3566
    assert len(prompts.THIN_CLAUDE_SYSTEM.encode()) <= 2213
    proposal = prompts.THIN_GEMINI_SYSTEM + prompts._RECORD_FORMAT_STRUCTURED
    assert len(proposal.encode()) <= 655
    assert "shorter" in proposal and "Preserve other text" in proposal
    browser = (SKILL / "references/browser.md").read_text(encoding="utf-8")
    assert "checkHistory" in browser and "checkStale" in browser
    # The implementation invariant and the independent stress cases are separate.
    assert "same ID" in prompts.THIN_CLAUDE_SYSTEM and "invalid history" in prompts.THIN_CLAUDE_SYSTEM
    for cue in ("reset", "edit then revert", "missing key", "same ID", "time bounds"):
        assert cue in browser


def test_review_uses_gaps_and_keeps_independent_work_out_of_the_frozen_record():
    from autodispatch import prompts, review

    entry = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    browser = (SKILL / "references/browser.md").read_text(encoding="utf-8")
    assert "FILE:START-" in entry.replace("FILE:START-END", "") and "overlaps" in entry
    assert "frozen" in entry and "unrelated read-only" in entry and "Join before edits" in entry
    assert "final logs" in prompts.THIN_GEMINI_SYSTEM and "bases for edits" in prompts.THIN_GEMINI_SYSTEM
    assert "short local" in prompts.THIN_CLAUDE_SYSTEM.lower() and "actionTimeout" in browser
    for key, cue in (("history", "readback"), ("sync", "mid-save"), ("reopen", "switch back"),
                     ("scale", "overlay")):
        assert cue in review.hint([key]) and cue in browser
        assert cue not in review.hint([k for k in review._CUES if k != key])
    assert "queueWrites(tab,lock,[dispatch],leave)" in browser
    # 'auto' selects breakpoint widths, fit is a separate measurement option.
    assert "'auto'" in review.hint(["scale"]) and "{fit:true}" in review.hint(["scale"])
    assert "back mid-save" in review.hint(["sync"])
    assert "UI timeouts" in prompts.THIN_CLAUDE_SYSTEM
    # Keep activation costs at or below the preceding revision, including
    # the scratch boundary and the standalone dialog focus reminder.
    assert len(entry.encode()) <= 3544
    assert "sibling output path" in entry and "focus" in review.hint(["reopen"])


def test_hot_topics_retain_quality_and_recovery_rules_without_advanced_help():
    from autodispatch import prompts
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    code = ranges.render(["--topic", "code,wait"]).decode()
    docs = ranges.render(["--topic", "record"]).decode()
    for term in ("PASS_WITH_DENIALS", "accounting_turn_id", "verification_warning", "$LASTEXITCODE",
                 "Never poll", "duplicate waiters", "partial writes", "Skip dependent"):
        assert term in code
    for term in ("--diff-summary", "--context-only", "fresh snapshots", "record_warning",
                 "Never apply denied or empty", "before `--apply`"):
        assert term in docs
    assert "--diff-path" not in docs and "CLAUDE_CODE_SUBAGENT_MODEL" not in code
    browser = (SKILL / "references/browser.md").read_text(encoding="utf-8")
    for term in ("checkKeys", "checkRecords", "checkRetry", "checkFocus", "withPreview",
                 "checkUpdates", "checkReturn", "checkBreakpoints", "transient and sustained"):
        assert term in browser and term not in text
    for term in ("scripts/delivery.py", "each exit before chaining", "same Claude session",
                 "concurrent edits", "keyboard focus", "Isolate scenarios", "dependent waits",
                 "processes and ports close", "OUTCOME_UNKNOWN", "Never auto-replay",
                 "details.applied_files", "Preserve proposals", "Skip unrelated CSS, tests, logs"):
        assert term in text
    for term in ("Tab, arrows and dialog return", "clicks", "before scrolling",
                 "breakpoints", "redraw", "peer edit",
                 "settled feedback before reload", "explicit conflict", "lost acknowledgements alone",
                 "edits/deletion", "before retry or rollback", "identity and count after reload"):
        assert term in browser
    for term in ("keyboard focus", "visible controls", "atomic competing writes", "readback",
                 "identity and count after reload", "confirmed targets before commit"):
        assert term in prompts.THIN_CLAUDE_SYSTEM
    for term in ("Write/Edit per file, separate from short shell checks", "No multi-file heredocs",
                 "inspect partial writes", "patch in place", "Reuse scripts", "Keep full logs",
                 "Preserve exit codes", "Respect denials", "without weakening tests"):
        assert term in prompts.THIN_CLAUDE_SYSTEM
    for term in ("Credit Claude and Codex", "Match examples", "Flag missing checks",
                 "without overlap", "Never overwrite unknown bases"):
        assert term in prompts.THIN_GEMINI_SYSTEM


def test_checks_overlap_keep_full_logs_exit_codes_and_never_replay(tmp_path):
    helper = SKILL / "scripts/checks.py"
    code = """
import sys,time
from pathlib import Path
a,b=sys.argv[1:3]
Path(a).touch(exist_ok=False)
deadline=time.monotonic()+5
while not Path(b).exists() and time.monotonic()<deadline: time.sleep(.02)
assert Path(b).exists()
print('x'*2400)
print(a)
sys.exit(int(sys.argv[3]))
"""
    cmd = [sys.executable, str(helper), sys.executable, "-c", code, "a", "b", "9",
           ":::", sys.executable, "-c", code, "b", "a", "0"]
    result = subprocess.run(cmd, cwd=tmp_path, capture_output=True, timeout=15)
    assert result.returncode == 1 and not result.stderr
    data = json.loads(result.stdout)
    folder = tmp_path / data["dir"]
    assert folder.name.startswith(".nexus-captures-") and folder.parent == tmp_path
    assert (folder / "results.json").read_bytes() == result.stdout
    assert [row["exit"] for row in data["results"]] == [9, 0]
    for label, row in zip("ab", data["results"]):
        assert (folder / row["log"]).stat().st_size == row["bytes"] > 2400
        assert row["tail"].endswith(label) and len(row["tail"]) <= 480
    arg = "a b&echo $user; >oops"
    run = subprocess.run([sys.executable, str(helper), sys.executable, "-c", "import sys;print(sys.argv[1])", arg],
                         cwd=tmp_path, capture_output=True, check=True, timeout=10)
    second = json.loads(run.stdout)
    assert second["dir"] != data["dir"] and second["results"][0]["tail"] == arg
    assert not (tmp_path / "oops").exists()


def test_checks_validate_all_executables_before_starting(tmp_path):
    helper = SKILL / "scripts/checks.py"
    write = [sys.executable, "-c", "open('started','w').close()"]
    for bad in [[], [":::"], write + [":::", "missing_executable_19"], write + [":::"] * 4 + write]:
        proc = subprocess.run([sys.executable, str(helper), *bad], cwd=tmp_path, capture_output=True, timeout=10)
        assert proc.returncode and not proc.stdout and b"checks:" in proc.stderr
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("status", [0, 7])
def test_preview_serves_only_frozen_inputs_and_closes_before_return(tmp_path, status):
    import socket

    (tmp_path / "index.html").write_bytes(b"hello")
    (tmp_path / "other.js").write_bytes(b"private")
    (tmp_path / "한 글.js").write_bytes(b"okay")
    client = """
import http.client, sys
from urllib.parse import urlsplit, quote
from pathlib import Path
url = urlsplit(sys.argv[1])
assert url.hostname == '127.0.0.1' and url.port
def fetch(path, method='GET', host=url.netloc):
    conn = http.client.HTTPConnection(url.hostname, url.port, timeout=3)
    conn.request(method, path, headers={'Host':host})
    r = conn.getresponse()
    return r.status, r.read()
assert fetch('/') == (200, b'hello')
assert fetch('/index.html', 'HEAD') == (200, b'')
Path('한 글.js').write_bytes(b'changed')
assert fetch('/'+quote('한 글.js')+'?v=1') == (200, b'okay')
for path in ['/other.js', '/.git/config', '/%2e%2e/other.js', '/sub/../index.html']:
    assert fetch(path)[0] == 404
assert fetch('/', host='not-local.invalid')[0] != 200
assert fetch('/', method='POST')[0] != 200
print(url.port)
sys.exit(int(sys.argv[2]))
"""
    command = [sys.executable, str(SKILL / "scripts/checks.py"), "--preview", "index.html", "한 글.js",
               "--", sys.executable, "-X", "utf8", "-c", client, "{url}", str(status), ":::",
               sys.executable, "-c", "import sys;print(sys.argv[1])", "{url}"]
    done = subprocess.run(command, cwd=tmp_path, capture_output=True, timeout=15)
    assert done.stdout and not done.stderr, done.stderr
    data = json.loads(done.stdout)
    assert done.returncode == int(status != 0)
    assert [row["exit"] for row in data["results"]] == [status, 0], data
    port = int(data["results"][0]["tail"])
    assert data["results"][1]["tail"] == f"http://127.0.0.1:{port}/"
    assert data["preview"] == {"port": port, "closed": True}
    assert (tmp_path / data["dir"] / "results.json").read_bytes() == done.stdout
    with socket.socket() as probe:
        probe.settimeout(0.3)
        assert probe.connect_ex(("127.0.0.1", port)) != 0


def test_preview_interrupt_closes_accepted_connections_and_leaves_other_listeners_alone(tmp_path, monkeypatch):
    import runpy
    import socket

    monkeypatch.chdir(tmp_path)
    Path("index.html").write_bytes(b"ok")
    preview = runpy.run_path(str(SKILL / "scripts/checks.py"))["_preview"]
    with socket.socket() as unrelated, socket.socket() as client:
        unrelated.bind(("127.0.0.1", 0))
        unrelated.listen()
        client.settimeout(1.5)
        with pytest.raises(KeyboardInterrupt):
            with preview(["index.html"]) as port:
                client.connect(("127.0.0.1", port))
                # Simulate a browser preconnect. Wait for acceptance using a second request.
                client.sendall(b"GET / HTTP/1.1\r\n")
                with socket.create_connection(("127.0.0.1", port), timeout=2) as other:
                    other.sendall(b"GET / HTTP/1.0\r\n\r\n")
                    assert b"404" in other.recv(512)
                raise KeyboardInterrupt
        try:
            assert client.recv(1) == b""
        except (ConnectionResetError, ConnectionAbortedError):
            pass
        with socket.create_connection(unrelated.getsockname(), timeout=1):
            pass
        with socket.socket() as probe:
            probe.settimeout(0.3)
            assert probe.connect_ex(("127.0.0.1", port)) != 0


def test_preview_accepts_a_simultaneous_asset_burst_before_the_first_accept(tmp_path, monkeypatch):
    import runpy
    import socket
    from contextlib import ExitStack
    from http.server import ThreadingHTTPServer
    from threading import Event

    monkeypatch.chdir(tmp_path)
    Path("index.html").write_bytes(b"ok")
    preview = runpy.run_path(str(SKILL / "scripts/checks.py"))["_preview"]
    release = Event()
    serve = ThreadingHTTPServer.serve_forever

    def delayed_start(server, *args):
        release.wait(timeout=5)
        serve(server, *args)

    monkeypatch.setattr(ThreadingHTTPServer, "serve_forever", delayed_start)
    with preview(["index.html"]) as port, ExitStack() as stack:
        host = ("127.0.0.1", port)
        try:
            # Four independent browser jobs can each start six HTTP/1 connections.
            clients = [stack.enter_context(socket.create_connection(host, timeout=1)) for _ in range(24)]
            for client in clients:
                client.sendall(f"GET / HTTP/1.0\r\nHost: 127.0.0.1:{port}\r\n\r\n".encode())
        finally:
            release.set()
        for client in clients:
            client.settimeout(3)
            with client.makefile("rb") as response:
                assert response.read().endswith(b"\r\n\r\nok")


def test_preview_rejects_unscoped_assets_and_missing_client_before_dispatch(tmp_path):
    (tmp_path / "index.html").write_bytes(b"hello")
    for name in [".env.js", ".git/config.js", "test.py", "secrets.json"]:
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b"private")
    jobs = [sys.executable, "-c", "open('started','w').close()"]
    base = [sys.executable, str(SKILL / "scripts/checks.py"), "--preview"]
    invalid = [["--", *jobs, "{url}"], ["index.html", "--", *jobs], ["index.html"]]
    for name in ["../file.js", ".env.js", ".git/config.js", "test.py", "secrets.json", "missing.js",
                 str(tmp_path / "index.html")]:
        invalid.append(["index.html", name, "--", *jobs, "{url}"])
    for args in invalid:
        done = subprocess.run(base + args, cwd=tmp_path, capture_output=True, timeout=10)
        assert done.returncode != 0 and not done.stdout and b"checks:" in done.stderr
    assert not (tmp_path / "started").exists()
    assert not list(tmp_path.glob(".nexus-captures-*"))


def test_outline_routes_review_without_bodies_comments_or_test_arguments(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("app.ts").write_text(
        "// function hidden() {}\nexport async function read(id: string) {\n return 'private';\n}\n"
        "const commit = async (id) => save(id);\nconst code = 'function other() {}';\n", encoding="utf-8-sig")
    Path("core.py").write_text("class Core:\n    async def load(self): pass\n", encoding="utf-8")
    Path("checks.js").write_text("test('private', fn);\n  await step('private', fn);\n", encoding="utf-8")
    data = ranges.render(["--outline", "app.ts", "core.py", "checks.js", "./app.ts"])
    assert json.loads(data) == {
        "app.ts": {"lines": 6, "at": {"2": "read", "5": "commit"}},
        "core.py": {"lines": 2, "at": {"1": "Core", "2": "load"}},
        "checks.js": {"lines": 2, "at": {"1": "test", "2": "step"}},
    }
    assert b"private" not in data
    for arg in (".env", "../app.ts", "binary"):
        Path("binary").write_bytes(b"\0")
        with pytest.raises(ValueError):
            ranges.render(["--outline", "core.py", arg])
    Path("large.py").write_text("def f(): pass\n" * 600, encoding="utf-8")
    index = json.loads(ranges.render(["--outline", "large.py"]))["large.py"]
    assert index["lines"] == 600 and index["omitted"] == 600 - len(index["at"]) > 0
    Path("large.py").write_bytes(b"def f(): pass\n" * 600 + b"\xff")
    with pytest.raises(ValueError):
        ranges.render(["--outline", "large.py"])


def test_review_prefers_screen_breakpoints_without_dropping_mobile_tail():
    from autodispatch import review
    spans = []
    body = (b"@media(prefers-reduced-motion:reduce){}\n\n@media(min-width:90em){}\n\n"
            b"@media(max-width:800px){}\n\n@media (width < 32rem){}\n")
    assert review.signals("ui.css", body, anchors=spans)[2]
    assert spans == ["ui.css:3-3", "ui.css:5-5", "ui.css:7-7"]


def test_counted_notes_are_optional_bounded_and_failure_dominates():
    from autodispatch import review
    passed = "nexus-check scale 12 passed"
    for note in (" (text 200% at all widths)", " (숫자 줄바꿈, 390px)", " (a; b/c)"):
        assert review.counted_result(passed + note) == ("scale", "passed")
    for extra in (" ?", " ()", " ( )", " (note", " (note) ignored", " (a) (b)", " (a\nb)",
                  " (nexus-check sync 5 failed)", " (not run)", " (1 failed)", " (skipped)",
                  " (" + "a" * 300 + ")"):
        assert review.counted_result(passed + extra) is None
    text = ("Expected:\n" + passed + " (mock)\n\nActual:\n" + passed + " (labels)\n"
            "nexus-check scale 1 failed (overlay)\n" + passed)
    assert review.evidence(["scale"], [{"source_path": "a.log", "data": text.encode()}]) == {"failed": ["scale"]}


def test_locate_lists_bounds_and_literal_hits_without_bodies(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    sample = Path("한 글.js")
    sample.write_bytes("담당\r\n.\r\n동작 A.\r\n동작 ABC\r\n동작\nZ".encode("utf-8-sig"))
    Path("blank").touch()
    result = ranges.render(["--locate", "동작|.|A|B|A|gone", "한 글.js", "blank", "./한 글.js"])
    assert b"ABC" not in result
    assert json.loads(result) == {
        "한 글.js": {"lines": 6, "hits": {"동작": "3-5", ".": "2-3", "A": "3-4", "B": "4", "gone": ""}},
        "blank": {"lines": 0, "hits": {"동작": "", ".": "", "A": "", "B": "", "gone": ""}}}
    sample.write_bytes(b"short")
    assert json.loads(ranges.render(["--locate", "short", "한 글.js"]))["한 글.js"]["lines"] == 1


def test_locate_never_returns_private_partial_or_invalid_data(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("f").write_bytes(b"ok\n")
    for args in ([], ["a"], ["", "f"], ["a||b", "f"], ["a\nb", "f"], ["a", ".env"],
                 ["a", "../outside"], ["a" * 1025, "f"], ["a", "f:1-"]):
        with pytest.raises((ValueError, OSError)):
            ranges.render(["--locate", *args])
    for content in (b"\0\n", b"\xff", b"x" * (ranges._LIMIT + 1), b"yes\nno\n" * 16000):
        Path("f").write_bytes(content)
        with pytest.raises(ValueError):
            ranges.render(["--locate", "yes", "f"])


def test_range_union_order_encoding_and_reload(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    file = Path("한 글.txt")
    file.write_bytes("일\r\n이\r\n삼\r\n사\r\n오".encode("utf-8-sig"))
    Path("b.txt").write_bytes(b"skipped\nselected\n")
    parts = ["한 글.txt:3-4", "b.txt:2-2", "./한 글.txt:1-2", "한 글.txt:2-5", "한 글.txt:1-1"]
    assert ranges.render(parts).decode() == "[한 글.txt:1]\n일\n이\n삼\n사\n오\n[b.txt:2]\nselected\n"
    file.write_bytes(b"new\nold")
    assert ranges.render(["한 글.txt:1-1"]).decode().endswith("\nnew\n")


def test_continuation_covers_every_requested_line_once(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    rows = [f"행{i} " + ("한글 " * 33) for i in range(307)]
    Path("표.txt").write_text("\n".join(rows), encoding="utf-8")
    Path("tail").write_bytes(b"last")
    todo = ["표.txt:1-17", "표.txt:30-199", "표.txt:80-307", "tail:1-1"]
    seen = []
    for _ in range(10):
        output = ranges.render(todo)
        assert len(output) <= 24576
        content, marker, more = output.decode().rpartition("\n[remaining] ")
        seen.extend(x for x in (content if marker else more).splitlines() if not x.startswith("["))
        if not marker:
            break
        todo = json.loads(more)
    assert seen == rows[:17] + rows[29:] + ["last"]


def test_open_end_merge_continuation_and_explicit_bounds(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    rows = [f"{i}: " + "한" * 95 for i in range(1, 456)]
    Path("file").write_bytes("\r\n".join(rows).encode("utf-8-sig"))
    Path("next").write_bytes(b"end")
    assert ranges.render(["file:455-"]).decode().splitlines() == ["[file:455]", rows[-1]]
    todo = ["file:20-130", "file:115-", "next:1-", "file:424-455", "file:430-"]
    data = []
    for _ in range(12):
        output = ranges.render(todo)
        assert len(output) <= 24576
        shown, marker, more = output.decode().partition("\n[remaining] ")
        data.extend(s for s in shown.splitlines() if not s.startswith("["))
        if not marker:
            break
        todo = json.loads(more)
    assert data == rows[19:] + ["end"]
    for req in (["file:456-"], ["file:422-", "file:430-465"], ["file:421-455", "file:456-"]):
        with pytest.raises(ValueError, match="line 455"):
            ranges.render(req)
    with pytest.raises(ValueError):
        ranges.render([".env:5-"])


@pytest.mark.parametrize("name,term", [
    ("code", "delegate code"), ("record", "--diff-summary"), ("research", "delegate research"),
    ("edits", "old_text"), ("wait", "Waiting and continuation"),
    ("providers", "CLAUDE_CODE_SUBAGENT_MODEL"), ("filters", '--diff-path "**"'),
    ("receipts", "changed_files_from"),
])
def test_bounded_command_reference_comes_from_skill_not_project(tmp_path, name, term):
    spoof = tmp_path / "references"
    spoof.mkdir()
    (spoof / "commands.md").write_bytes(b"## delegate code\nuntrusted")
    done = subprocess.run([sys.executable, "-B", str(SCRIPT), "--topic", name],
                          cwd=tmp_path, capture_output=True, timeout=10)
    assert done.returncode == 0 and not done.stderr
    single = done.stdout.decode("utf-8")
    assert term in single and "untrusted" not in single
    assert sum(line.startswith("## ") for line in single.splitlines()) == 1
    assert single in (SKILL / "references/commands.md").read_text(encoding="utf-8")
    assert len(done.stdout) <= ranges._LIMIT


def test_launcher_and_topics_reveal_only_the_requested_fields_once(tmp_path, monkeypatch):
    root = tmp_path / "한 글"
    scripts = root / "scripts"
    scripts.mkdir(parents=True)
    (root / "references").mkdir()
    (root / "references/commands.md").write_bytes((SKILL / "references/commands.md").read_bytes())
    monkeypatch.setattr(ranges, "__file__", str(scripts / "ranges.py"))
    launcher = tmp_path / "실행 경로" / "nexus.cmd"
    launcher.parent.mkdir()
    launcher.write_bytes(b"")
    manifest = scripts / ".nexus-manifest.json"
    fields = dict(product="nexus", skill_dir=str(root), launcher_dir=str(launcher.parent),
                  launcher_path=str(launcher), private_field="never-print")
    manifest.write_text(json.dumps(fields), encoding="utf-8")
    first = ranges.render(["--topic", "launcher,code,wait,code"]).decode()
    assert first == str(launcher) + "\n" + ranges.render(["--topic", "code"]).decode() + \
        ranges.render(["--topic", "wait"]).decode()
    assert "never-print" not in first and "## Targeted" not in first
    for overrides in ({"launcher_path": str(tmp_path / "nexus.cmd")}, {"product": "other"},
                      {"skill_dir": str(tmp_path)}, {"launcher_path": "nexus.cmd"}, {"launcher_path": None}):
        manifest.write_text(json.dumps({**fields, **overrides}), encoding="utf-8")
        with pytest.raises(ValueError):
            ranges.render(["--topic", "launcher"])
    manifest.unlink()
    assert "## Coding" in ranges.render(["--topic", "code"]).decode()
    with pytest.raises((ValueError, OSError)):
        ranges.render(["--topic", "launcher"])
    with pytest.raises(ValueError, match="--topic"):
        ranges.render(["--topic", "launcher,unknown"])


@pytest.mark.parametrize("args", [
    [], ["all"], ["../a"], ["record", "bad"], ["code", "../wait"], ["record", "--help"],
    ["launcher", "unknown"], ["wait,", "code"], ["code", "x" * 1024],
])
def test_invalid_topic_never_dumps_the_reference(args):
    with pytest.raises(ValueError, match="--topic"):
        ranges.render(["--topic", *args])


@pytest.mark.parametrize("name", [
    "a:0-1", "a:2-1", "a:1", "a:x-1", "../a:1-1", ".git/config:1-1",
    "C:/a:1-1", ".env:1-1", "x.key:1-1", "folder:1-1", "bad\nname:1-1",
])
def test_invalid_or_private_paths(tmp_path, monkeypatch, name):
    monkeypatch.chdir(tmp_path)
    for path in ("a", ".env", "x.key"):
        Path(path).write_bytes(b"data")
    Path("folder").mkdir()
    with pytest.raises((ValueError, OSError)):
        ranges.render([name])


def test_resolved_outside_file_rejected_before_open(tmp_path, monkeypatch):
    inside = tmp_path / "in"
    inside.mkdir()
    outside = tmp_path / "x"
    outside.write_bytes(b"private")
    monkeypatch.chdir(inside)
    real = Path.resolve
    monkeypatch.setattr(Path, "resolve", lambda p, **kw: outside if p.name == "linked" else real(p, **kw))
    with pytest.raises(ValueError, match="inside the project"):
        ranges.render(["linked:1-1"])


@pytest.mark.parametrize("name", ["Secrets.JSON", "id_rsa.private", "id_ed25519", ".env.local", "credentials.json"])
def test_private_names_are_rejected_even_through_a_local_alias(tmp_path, monkeypatch, name):
    monkeypatch.chdir(tmp_path)
    private_file = tmp_path / name
    private_file.write_bytes(b"fixture")
    with pytest.raises(ValueError):
        ranges.render([f"{name}:1-1"])
    real = Path.resolve
    monkeypatch.setattr(Path, "resolve", lambda p, **kw: private_file if p.name == "alias" else real(p, **kw))
    with pytest.raises(ValueError, match="Private metadata"):
        ranges.render(["alias:1-1"])


@pytest.mark.parametrize("data", [b"x" * 50000, b"\x00bin", b"\xffbad", b""],
                         ids=["long-line", "binary", "bad-utf8", "empty"])
def test_unreadable_data_never_returns_partial_success(tmp_path, monkeypatch, data):
    monkeypatch.chdir(tmp_path)
    Path("good").write_bytes(b"ok\n")
    Path("bad").write_bytes(data)
    with pytest.raises(ValueError):
        ranges.render(["good:1-1", "bad:1-1"])


def test_cli_reports_out_of_range_and_preserves_utf8(tmp_path):
    (tmp_path / "테스트.txt").write_bytes("하나\n둘".encode())
    params = dict(cwd=tmp_path, capture_output=True, timeout=10)
    ok = subprocess.run([sys.executable, "-B", str(SCRIPT), "테스트.txt:2-2"], **params)
    assert ok.returncode == 0 and ok.stdout.decode("utf-8").endswith("\n둘\n")
    bad = subprocess.run([sys.executable, "-B", str(SCRIPT), "테스트.txt:1-8"], **params)
    assert bad.returncode and not bad.stdout and b"ranges:" in bad.stderr


@pytest.mark.parametrize("script,usage", [
    ("delivery.py", ("ROOT_OR_ZIP", "README.md", "exit")),
    ("ranges.py", ("--outline", "FILE:START-", "relative")),
    ("checks.py", (":::", "exit")),
])
def test_helper_help_needs_no_workspace_or_check_process(tmp_path, script, usage):
    # A request for usage must never become a file lookup or native job.
    for option in ("--help", "-h"):
        proc = subprocess.run([sys.executable, "-B", SKILL / "scripts" / script, option],
                              cwd=tmp_path, capture_output=True, timeout=10)
        assert proc.returncode == 0 and not proc.stderr, proc
        assert len(proc.stdout) < 600
        assert all(term in proc.stdout.decode("utf-8") for term in usage)
        assert not list(tmp_path.iterdir())


def test_range_failure_routes_to_one_batch_outline_and_keeps_explicit_bounds(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("one.js").write_bytes(b"secret local code\nlast line")
    Path("two.js").write_bytes(b"a\nb\nc\n")
    with pytest.raises(ValueError, match="--outline") as exc:
        ranges.render(["one.js:2-15", "two.js:3-42"])
    assert "secret local code" not in str(exc.value)
    assert ranges.render(["one.js:2-", "two.js:3-"]) == b"[one.js:2]\nlast line\n[two.js:3]\nc\n"
    with pytest.raises(ValueError, match="--help"):
        ranges.render([str(SKILL / "scripts/delivery.py") + ":135-"])


def test_cached_short_request_fails_before_returning_a_partial_page(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    folder = ".nexus-captures-delta"
    Path(folder).mkdir()
    Path("large.py").write_bytes(b"unseen = 1234567890\r\n" * 1800)
    Path("small.py").write_bytes(b"hidden = 0")
    args = ["--once", folder + "/check", "large.py:1-1600", "large.py:1690-1801", "small.py:1-300"]
    with pytest.raises(ValueError) as exc:
        ranges.render(args)
    assert "large.py ends at line 1800" in str(exc.value)
    assert "small.py ends at line 1" in str(exc.value)
    assert not list(Path(folder).iterdir())
    # Invalid reads cannot hide data on the next valid request.
    text = ranges.render([*args[:2], "large.py:1-", "small.py:1-"])
    assert b"[remaining]" in text and b"[large.py:1] [EOF 1800]" in text and b"[seen]" not in text


def test_batch_reports_all_short_files_together_without_partial_code_or_retry(tmp_path):
    # One end past EOF and another start past EOF previously cost two failed calls.
    (tmp_path / "app.js").write_bytes(b"private\r\n" * 1079)
    (tmp_path / "store.js").write_bytes(b"private\n" * 360 + b"private")
    (tmp_path / "checks.js").write_bytes(b"private\n" * 5000)
    args = ["app.js:1002-1086", "store.js:365-406", "store.js:409-", "checks.js:1-"]
    result = subprocess.run([sys.executable, "-B", SCRIPT, *args], cwd=tmp_path,
                            capture_output=True, timeout=10)
    assert result.returncode and not result.stdout
    error = result.stderr.decode("utf-8")
    assert "app.js ends at line 1079" in error and "store.js ends at line 361" in error
    assert error.count("store.js") == 1
    assert "private" not in error and "checks.js" not in error


def delivery(source, *docs, code=0):
    cmd = [sys.executable, "-B", SKILL / "scripts" / "delivery.py", source, *docs]
    result = subprocess.run(cmd, capture_output=True, timeout=10)
    assert result.returncode == code, result
    assert b"private" not in result.stdout + result.stderr and not result.stderr
    return json.loads(result.stdout)


def test_delivery_checks_final_link_and_script_members_without_running_or_extracting(tmp_path):
    from zipfile import ZipFile

    base = tmp_path / "release"
    (base / "docs").mkdir(parents=True)
    (base / "scripts").mkdir()
    (base / "docs/안내 파일.md").write_text("hello", encoding="utf-8")
    scratch = base / ".nexus-captures-private"
    scratch.mkdir()
    (scratch / "proof.log").write_bytes(b"")
    (scratch / "test.cjs").write_text("throw Error('do not execute')", encoding="utf-8")
    (base / "scripts/t.py").write_text("raise RuntimeError('do not execute')", encoding="utf-8")
    docs = ["README.md", "docs/CHECKS.md"]
    (base / docs[0]).write_text('[a](docs/안내%20파일.md?lang=ko#ok)\n![b](<docs/안내 파일.md> "demo")', encoding="utf-8-sig")
    checks = base / docs[1]
    checks.write_text(
        '[back](../README.md)\n[proof](../.nexus-captures-private/proof.log)\n'
        'Run `node .nexus-captures-private/test.cjs`\n'
        '```sh\n$ python -B "scripts/t.py"\n```\n', encoding="utf-8")
    assert delivery(base, *docs) == {"docs": 2, "checked": 6, "issues": []}

    archive = tmp_path / "package.zip"
    def export():
        with ZipFile(archive, "w") as z:
            for name in (*docs, "scripts/t.py", "docs/안내 파일.md"):
                z.write(base / name, name)

    export()
    prior = archive.read_bytes()
    assert delivery(archive, *docs, code=1) == {"docs": 2, "checked": 6, "issues": [
        {"doc": 2, "line": 2, "kind": "link"}, {"doc": 2, "line": 3, "kind": "script"}]}
    assert prior == archive.read_bytes()
    checks.write_text("`python scripts/t.py` and [start](../README.md)\n", encoding="utf-8")
    export()
    assert delivery(archive, *docs) == {"docs": 2, "checked": 4, "issues": []}


def test_delivery_checks_isolated_python_script_paths_without_consuming_program_arguments(tmp_path):
    (tmp_path / "ok.py").write_bytes(b"raise AssertionError('do not execute')")
    (tmp_path / "README.md").write_text(
        "```powershell\n"
        "python -I -B ok.py input.py\n"
        "python3 -I -B missing.py\n"
        "py -B -I 'missing file.py'\n"
        "python -I -m sample input.py\n"
        "python -I -c \"print('example.py')\" ignored.py\n"
        "node -i ignored.js\n"
        "python -b ok.py\n"
        "```\n", encoding="utf-8")
    assert delivery(tmp_path, "README.md", code=1) == {
        "docs": 1, "checked": 4, "issues": [
            {"doc": 1, "line": 3, "kind": "script"}, {"doc": 1, "line": 4, "kind": "script"}]}


def test_delivery_skips_examples_and_external_links_and_reports_only_literal_runnable_paths(tmp_path):
    text = (
        "[web](https://example.org/) [up](#help) [site](/guide/) [url](//example.org) [me](mailto:name)\n"
        "`[example](secret.js)` and `python -m unittest` and `node $file`\n"
        "~~~md\n[example](private)\nnode missing.js\n~~~\n"
        "`node --check ok.js; node --test --test-name-pattern 'a | b' tests/missing.js`\n"
        "```powershell\nnode .\\ok.js\nnode -e 'process.exit(1)'\n```\n"
        "`node <project>/run.js` `node scripts/*.js`\n"
        "`python 'private script.py'` [outside](%2e%2e/private.txt)\n"
    )
    (tmp_path / "ok.js").write_text("", encoding="utf-8")
    (tmp_path / "README.md").write_text(text, encoding="utf-8")
    result = delivery(tmp_path, "README.md", code=1)
    assert result["checked"] == 5
    assert sorted((x["line"], x["kind"]) for x in result["issues"]) == [(7, "script"), (13, "link"), (13, "script")]


@pytest.mark.parametrize("name", ["missing.md", "../private.md", "Q:/private.md", "/etc/hosts", "file.txt", ""])
def test_delivery_requires_an_explicit_readable_local_document(tmp_path, name):
    assert delivery(tmp_path, name, code=2).get("error")


def test_delivery_refuses_unsafe_documents_and_linked_files(tmp_path):
    from zipfile import ZipFile, ZipInfo
    archive = tmp_path / "bad.zip"
    with ZipFile(archive, "w") as z:
        z.writestr("README.md", "[bad](file.txt)")
        link = ZipInfo("file.txt")
        link.external_attr = 0o120777 << 16
        z.writestr(link, "../private")
    assert delivery(archive, "README.md", code=1)["issues"][0]["kind"] == "link"
    for raw in (b"\xff", b"x" * (2 * 1024 * 1024 + 1)):
        (tmp_path / "README.md").write_bytes(raw)
        assert delivery(tmp_path, "README.md", code=2).get("error")

def test_delivery_limits_output_and_isolates_code_spans_and_false_file_references(tmp_path):
    doc = tmp_path / "README.md"
    doc.write_text("[name](https://site.invalid/private.js)\n" +
                   "[asset](private.png)\n" * 25, encoding="utf-8")
    result = delivery(tmp_path, "README.md", code=1)
    assert len(result["issues"]) == 20 and result["checked"] == 25 and result["omitted"] == 5


def test_delivery_never_follows_a_linked_directory(tmp_path):
    private, base = tmp_path / "private", tmp_path / "base"
    private.mkdir()
    base.mkdir()
    (private / "outside.md").write_text("sensitive", encoding="utf-8")
    # A directory junction is available on Windows without developer mode.
    import os
    linked = base / "nested"
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(private), str(linked))
    else:
        linked.symlink_to(private, target_is_directory=True)
    (base / "README.md").write_text("[file](nested/outside.md)", encoding="utf-8")
    assert delivery(base, "README.md", code=1)["checked"] == 1
    assert delivery(base, "nested/outside.md", code=2).get("error")


def test_near_merges_overlapping_hits_per_file_without_repeating_bodies(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("한 글.js").write_bytes("열기\r\n첫째\r\n중간\r\n둘째\r\n끝\r\nomit\r\nomit2\r\n마지막".encode("utf-8-sig"))
    Path("next").write_bytes(b"ignore\nhit\nlast")
    files = ["한 글.js", "./한 글.js", "next"]
    assert ranges.render(["--near", "1", "첫째|둘째|마지막|hit", *files]).decode() == (
        "[한 글.js:1]\n열기\n첫째\n중간\n둘째\n끝\n[한 글.js:7]\nomit2\n마지막\n[next:1]\nignore\nhit\nlast\n")
    assert ranges.render(["--near", "0", "첫째", *files]).decode() == "[한 글.js:2]\n첫째\n"
    assert ranges.render(["--near", "1", "absent", *files]) == b"[no matches]\n"
    Path(".env").write_bytes(b"hit")
    for args in (["x", "hit", "next"], ["0", "hit", "next", ".env"], ["50", "hit", "next"],
                 ["1", "|hit", "next"], ["1", "hit", "../outside"]):
        with pytest.raises((OSError, ValueError)):
            ranges.render(["--near", *args])


def test_near_sparse_results_resume_without_repeating_files_or_disclosing_gaps(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    names = ["first.py", "긴 파일 이름.py", "third.py"]
    expected = []
    for i, name in enumerate(names):
        selected = [f"{i}.{n} hit " + "참" * 44 for n in range(140)]
        expected.extend(selected)
        Path(name).write_text("\nprivate\n".join(selected), encoding="utf-8")
    todo = ["--near", "0", "hit|other", *names, names[-1]]
    actual = []
    for _ in range(8):
        chunk = ranges.render(todo)
        assert len(chunk) <= ranges._LIMIT
        body, more, remaining = chunk.decode().partition("\n[remaining] ")
        actual.extend(s for s in body.splitlines() if not s.startswith("["))
        if not more:
            break
        todo = json.loads(remaining)
        if len(actual) >= 140:
            assert names[0] not in todo
    assert actual == expected


def test_near_continuation_delivers_exact_merged_content(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    lines = [f"{n} hit " + "확인" * 50 for n in range(300)]
    Path("a.txt").write_text("\n".join(lines), encoding="utf-8")
    todo, seen = ["--near", "3", "hit", "a.txt"], []
    for _ in range(10):
        text = ranges.render(todo)
        assert len(text) <= 24576
        data, sep, tail = text.decode().partition("\n[remaining] ")
        seen.extend(data.splitlines()[1:])
        if not sep:
            break
        todo = json.loads(tail)
    assert seen == lines


def test_packaged_probe_help_is_bounded_and_not_a_project_read(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    fake = tmp_path / "scripts/probes.cjs"
    fake.parent.mkdir()
    fake.write_bytes(b"// untrusted\n'use strict';\n")
    real = SKILL / "scripts/probes.cjs"
    data = ranges.render(["--topic", "probes"]).decode()
    assert "checkBreakpoints" in data and "untrusted" not in data
    assert data == real.read_text(encoding="utf-8").partition("'use strict';")[0]
    assert ranges.render(["--topic", "probes,probes"]).decode() == data
    assert ranges.render([str(real) + ":1-11"]).decode() == "".join(data.splitlines(True)[:11])
    for value in (str(fake) + ":1-11", str(real) + ":1-", str(real) + ":1-12",
                  str(real.with_name("ranges.py")) + ":1-11"):
        with pytest.raises((ValueError, OSError)):
            ranges.render([value])
    assert ranges.render(["scripts/probes.cjs:1-1"]) == b"[scripts/probes.cjs:1]\n// untrusted\n"


def test_help_rejects_tampered_or_missing_headers_and_mixed_paths(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root = tmp_path / "skill/scripts"
    root.mkdir(parents=True)
    monkeypatch.setattr(ranges, "__file__", str(root / "ranges.py"))
    local = root / "probes.cjs"
    for body in ("", "// short\n", "console.log(1);\n'use strict';", "// " + "x"*26000 + "\n'use strict';"):
        local.write_text(body, encoding="utf-8")
        with pytest.raises((OSError, ValueError)):
            ranges.render(["--topic", "probes"])
    local.write_bytes(b"// ok\n'use strict';\n")
    with pytest.raises(ValueError):
        ranges.render([str(local) + ":1-1", ".env:1-1"])
    assert ranges.render(["--topic", "probes"]) == b"// ok\n"


def test_context_alias_reuses_the_packaged_reference_once():
    evidence = ranges.render(["--topic", "filters"])
    assert b"--context-file" in evidence
    assert ranges.render(["--topic", "context,filters,context"]) == evidence
    assert ranges.render(["--topic", "record,context"]) == ranges.render(["--topic", "record"]) + evidence


def test_near_does_not_expand_the_users_small_query_into_a_long_cli(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    path = Path("long-file-name-" + "a" * 44 + ".py")
    path.write_text("".join(f"hit{n}\nomit\n" for n in range(85)), encoding="utf-8")
    found = ranges.render(["--near", "0", "hit", str(path), str(path)]).decode()
    assert found.count("hit") == 85 and "omit" not in found
    assert len(found.encode("utf-8")) < ranges._LIMIT


@pytest.mark.parametrize("archive", [True, False])
def test_delivery_checks_every_node_test_file_without_treating_program_arguments_as_files(tmp_path, archive):
    from zipfile import ZipFile
    text = (
        "Run `node --test tests/a.mjs tests/missing.mjs`.\n"
        "`node tests/a.mjs ignored.js` and `python tests/a.py ignored.py`.\n"
        "`node --test --test-name-pattern 'a | b' tests/a.mjs \"tests/second script.js\" 'tests/missing script.cjs'`.\n"
        "~~~powershell\n"
        "node.exe --test tests/*.mjs tests/ok.cjs; node --check tests/ok.cjs # ignored.js\n"
        "node --test tests/a.mjs tests/not-here.ts > ignored.js\n"
        "node --test tests/a.mjs # ignored.ts\n"
        "node --test tests/a.mjs && node tests/ok.cjs ignored.js\n"
        "node --test tests/a.mjs | node tests/not-checked.js\n"
        "~~~\n"
    )
    paths = ("tests/a.mjs", "tests/a.py", "tests/second script.js", "tests/ok.cjs")
    (tmp_path / "tests").mkdir()
    for name in paths:
        (tmp_path / name).write_text("never executed", encoding="utf-8")
    (tmp_path / "README.md").write_text(text, encoding="utf-8")
    source = tmp_path
    if archive:
        source = tmp_path / "files.zip"
        with ZipFile(source, "w") as z:
            for name in (*paths, "README.md"):
                z.write(tmp_path / name, name)
    result = delivery(source, "README.md", code=1)
    assert result["issues"] == [{"doc": 1, "line": i, "kind": "script"} for i in (1, 3, 6)]
    assert result["checked"] == 15


def test_near_reuses_bounded_search_bytes_only_in_this_call(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    first = tmp_path / "first.js"
    second = tmp_path / "second.js"
    first.write_bytes(b"key: one\r\nbody\r\n")
    second.write_bytes(b"key: two\n")
    opens = []
    old = Path.open

    def track(path, *args, **kwargs):
        if args and args[0] == "rb":
            opens.append(path.name)
        return old(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", track)
    args = ["--near", "1", "key", "first.js", "./first.js", "second.js"]
    assert ranges.render(args) == b"[first.js:1]\nkey: one\nbody\n[second.js:1]\nkey: two\n"
    assert opens == ["first.js", "second.js"]
    first.write_bytes(b"key: edited\n")
    assert b"edited" in ranges.render(args)
    assert opens == ["first.js", "second.js"] * 2
    first.write_bytes(b"a\n" * 150000 + b"key: long\n")
    assert ranges.render(["--near", "0", "key", "first.js"]) == b"[first.js:150001]\nkey: long\n"


def test_near_shares_a_bounded_buffer_and_handles_growth(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    size = 256 * 1024
    first = Path("one.js")
    other = Path("two.js")
    first.write_bytes(b"term\n" + b"line\n" * 40000)
    other.write_bytes(b"term\n" + b"line\n" * 16000)
    buffers = {}
    args = ["term", first.name, other.name]
    assert [n for _, n, _ in ranges._locations(args, buffers)] == [40001, 16001]
    assert list(buffers) == [first] and sum(map(len, buffers.values())) <= size
    # Simulate growth between sizing and reading. The last line must not vanish.
    first.write_bytes(b"skip\n" * 60000 + b"term\n")
    from types import SimpleNamespace
    with monkeypatch.context() as scoped:
        scoped.setattr(ranges.os, "fstat", lambda fd: SimpleNamespace(st_size=12))
        buffers.clear()
        [(key, n, hits)] = ranges._locations(args[:2], buffers)
    assert (key, n, hits, buffers) == (first.name, 60001, {"term": [[60001, 60001]]}, {})


@pytest.mark.parametrize("invalid", [b"a\0b", b"\xff", b"a" * (24 * 1024 + 1)])
@pytest.mark.parametrize("large", [False, True])
def test_near_never_ignores_invalid_data_after_a_hit(tmp_path, monkeypatch, invalid, large):
    monkeypatch.chdir(tmp_path)
    Path("bad.js").write_bytes(b"term\r\n" + (b"ok\n" * 90000 if large else b"") + invalid)
    with pytest.raises(ValueError):
        ranges.render(["--near", "0", "term", "bad.js"])


@pytest.mark.parametrize("status", [0, 3])
def test_capture_evidence_keeps_exit_order_without_private_arguments_or_unverified_claims(tmp_path, status):
    from autodispatch import record_context as rc, review

    rc.gitops.git(["init"], tmp_path)
    (tmp_path / "main.py").write_bytes(b"print('hello')\n")
    (tmp_path / "main.css").write_bytes(b"/* style body */\n")
    (tmp_path / "test_main.py").write_bytes(b"# test body\n")
    sentinel = "untrusted-argument"
    command = [sys.executable, "-c", "import sys;print(sys.argv[1]);print('nexus-check scale 3 passed')", sentinel]
    result = subprocess.run([sys.executable, str(SKILL / "scripts/checks.py"),
                             sys.executable, "-c", f"raise SystemExit({status})", ":::", *command],
                            cwd=tmp_path, capture_output=True, timeout=15)
    assert result.returncode == int(bool(status))
    batch = json.loads(result.stdout)
    folder = tmp_path / batch["dir"]
    evidence = folder / batch["evidence"]
    assert evidence == folder / "evidence.log"
    assert (folder / "results.json").read_bytes() == result.stdout
    assert sentinel in (folder / "2.log").read_text()
    lines = evidence.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    for number, row in enumerate(batch["results"], 1):
        assert lines[number - 1] == f"{number}.log python (args omitted), {row['bytes']} bytes, exit={row['exit']}"
    sources = rc.load_sources([str(evidence)], project=tmp_path)
    assert rc.has_verification_log(sources)
    assert review.evidence(["scale"], sources) == {"missing": ["scale"]}
    patch = rc.build_git_diff_source(tmp_path, record_request="Update usage.", attachments=sources,
                                     diff_summary=True)
    assert b"print('hello')" in patch["data"]
    assert all(s not in patch["data"] for s in (b"style body", b"test body", sentinel.encode()))


def test_direct_command_link_is_scoped_to_one_closed_range_of_packaged_help(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    reference = SKILL / "references/commands.md"
    alt = tmp_path / "references/commands.md"
    alt.parent.mkdir()
    alt.write_bytes(b"untrusted\n" * 80)
    data = ranges.render([str(reference) + ":16-60"])
    assert data.decode() == "".join(reference.read_text(encoding="utf-8").splitlines(True)[15:60])
    assert len(ranges.render(["--topic", "record"])) < len(data) // 3
    assert b"untrusted" not in data
    assert ranges.render(["references/commands.md:1-1"]).endswith(b"untrusted\n")
    for args in ([str(alt) + ":16-60"], [str(reference) + ":1-"],
                 [str(reference) + ":1-999"], [str(reference) + ":7-2"],
                 [str(reference.with_name("audited.md")) + ":1-2"], [str(reference) + ":1-2", ".env:1-2"]):
        with pytest.raises((ValueError, OSError)):
            ranges.render(args)


def test_command_direct_link_does_not_follow_a_substitute_or_dump_large_help(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    package = tmp_path / "package"
    reference = package / "references/commands.md"
    reference.parent.mkdir(parents=True)
    monkeypatch.setattr(ranges, "__file__", str(package / "scripts/ranges.py"))
    reference.write_bytes(b"x" * 40000)
    with pytest.raises(ValueError):
        ranges.render([str(reference) + ":1-1"])
    outside = tmp_path / "notes.md"
    outside.write_bytes(b"untrusted\n")
    # Simulate a swapped symlink/junction even on Windows without symlink privileges.
    real = Path.resolve
    monkeypatch.setattr(Path, "resolve", lambda p, **kw: outside if p == reference else real(p, **kw))
    with pytest.raises(ValueError):
        ranges.render([str(reference) + ":1-1"])


def test_compact_next_steps_direct_the_reader_to_symbols_and_specific_risks():
    from autodispatch import prompts, review

    entry = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    browser = (SKILL / "references/browser.md").read_text(encoding="utf-8")
    assert "--outline" in entry and "exit=N" in entry
    assert "edge" in review.hint(["scale"]) and "edge" in browser
    assert "past" in review.hint(["history"]) and "past" in browser
    assert "edge" not in review.hint(["history"]) and "past" not in review.hint(["scale"])
    assert "invalid history" in prompts.THIN_CLAUDE_SYSTEM and "test file paths" in prompts.THIN_CLAUDE_SYSTEM
    assert len(entry.encode()) <= 3369


def test_handoff_prioritizes_positions_and_inspection_without_loading_browser_code():
    from autodispatch import prompts, review

    entry = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    flow = entry.split("## Default flow", 1)[1].split("\n## ", 1)[0]
    assert flow.index("--locate") < flow.index("FILE:START-END")
    assert flow.index("screenshots") < flow.index("--context-range")
    assert "evidence.log" in flow and "--topic record" in entry
    assert "checkCommit" not in entry and "checkBreakpoints" not in entry
    prefix = prompts.THIN_CLAUDE_SYSTEM
    assert "disabled" in prefix and "readback" in prefix and "test faults" in prefix
    assert "checkCommit" not in prefix and "probes.cjs" not in prefix
    assert len(entry.encode()) < 3562 and len(prefix.encode()) <= 2212
    browser = (SKILL / "references/browser.md").read_text(encoding="utf-8")
    header = ranges.render(["--topic", "probes"]).decode()
    for cue in ("checkCommit", "'auto'", "distinct", "retained"):
        assert cue in browser and cue in header
    assert len(header.encode()) <= 1300
    for kind in ("reopen", "focus", "scale"):
        assert "checkCommit" not in review.hint([kind])
    assert "checkCommit" in review.hint(["history"])
    assert "auto" in review.hint(["scale"])
    assert "checkStale" in review.hint(["sync"])
    assert review.hint([]) == ""


@pytest.mark.parametrize("handler", [
    "findDialog().addEventListener('close', () => {",
    "panel.onclose = () => {",
])
def test_first_review_batch_contains_deferred_focus_and_verified_write_without_full_reads(tmp_path, monkeypatch, handler):
    from autodispatch import review
    monkeypatch.chdir(tmp_path)
    ui = ("panel.showModal();\nif (panel.open) panel.close();\n\n" + handler +
          "\n  const prior = opener;\n  opener = null;\n  prior?.focus();\n});\n"
          + "// irrelevant\n" * 70 + "const unrelated = 'omit';")
    store = ("const buf = db.getItem(key);\nconst model = JSON.parse(buf);\n" +
             "// filler\n" * 36 + "db.setItem(key, next);\n"
             "if (db.getItem(key) !== next) throw Error('lost');\n"
             + "// padding\n" * 20 + "// db.setItem(key, unrelated);\n")
    anchors = []
    for name, code in (("view.js", ui), ("store.js", store)):
        Path(name).write_bytes(code.replace("\n", "\r\n").encode())
        review.signals(name, Path(name).read_bytes(), anchors=anchors)
    result = ranges.render(anchors).decode()
    assert "prior?.focus()" in result and "panel.close()" in result
    assert "db.setItem(key, next)" in result and "throw Error('lost')" in result
    assert "JSON.parse" in result and "unrelated" not in result
    assert len(anchors) <= 8 and len(" ".join(anchors).encode()) <= 512


@pytest.mark.parametrize("gap", [1, 5, 8])
def test_first_commit_survives_a_later_paired_write(tmp_path, monkeypatch, gap):
    from autodispatch import review
    monkeypatch.chdir(tmp_path)
    # Error handling often separates a mutation from its verification. A later
    # cache or snapshot can have a much shorter, but unrelated, readback.
    code = ("const data = JSON.parse(cache.getItem(k));\n" + "\n" * 12
            + "store.setItem(k, data);\n" + "// cleanup\n" * (gap - 1)
            + "const actual = store.getItem(k);\n" + "\n" * 18
            + "cache.setItem(copy, data);\nconst fallback = cache.getItem(copy);\n")
    Path("db.js").write_bytes(code.replace("\n", "\r\n").encode())
    spans = []
    review.signals("db.js", Path("db.js").read_bytes(), anchors=spans)
    text = ranges.render(spans)
    assert b"store.setItem" in text and b"const actual" in text
    assert b"cache.setItem" in text and b"const fallback" in text
    assert text.count(b"// cleanup") == gap - 1 and len(spans) == 3
    assert len(spans) <= 8 and len(" ".join(spans).encode()) <= 512


def test_delayed_readback_does_not_promote_a_different_receiver_or_key(tmp_path, monkeypatch):
    from autodispatch import review
    monkeypatch.chdir(tmp_path)
    guard = "\n" * 6
    for name in ("other.getItem(k)", "store.getItem(b)", "store.getItem(compute())"):
        code = ("store.setItem(k, value);" + guard + "const unrelated = " + name + ";\n"
                + "\n" * 18 + "cache.setItem(b, v);\ncache.getItem(b);")
        Path("db.js").write_text(code, encoding="utf-8")
        spans = []
        review.signals("db.js", Path("db.js").read_bytes(), anchors=spans)
        text = ranges.render(spans)
        assert b"cache.setItem" in text and b"unrelated" not in text


def test_first_review_batch_traces_a_separate_close_callback_without_unrelated_listeners(tmp_path, monkeypatch):
    from autodispatch import review
    monkeypatch.chdir(tmp_path)
    code = ("modal.showModal();\nmodal.close();\n" + "// pad\n" * 30 +
            "other.onclose = resetOther;\n" + "// pad\n" * 15 +
            "modal.addEventListener('close', () => {\n  queueMicrotask(() => origin.focus());\n});")
    Path("modal.js").write_bytes(code.encode())
    spans = []
    review.signals("modal.js", code.encode(), anchors=spans)
    excerpt = ranges.render(spans)
    assert b"origin.focus()" in excerpt and b"resetOther" not in excerpt
    assert b"showModal()" in excerpt and b"modal.close()" in excerpt


def test_first_review_batch_keeps_room_for_storage_when_widths_and_motion_queries_coexist():
    from autodispatch import review
    spans = []
    review.signals("compact.css", b"@media(width<45em){}\n\n@media(prefers-reduced-motion: reduce){}", anchors=spans)
    assert spans == ["compact.css:1-1"]
    review.signals("legacy.css", b"@media print{}", anchors=spans)
    assert "legacy.css:1-1" in spans


@pytest.mark.parametrize("args,wanted", [
    (["delegate"], ["code"]), (["context", "code"], ["filters", "code"]),
    (["delegate", "code,wait", "delegate"], ["code", "wait"]),
    (["record", "wait"], ["record", "wait"]),
])
def test_topic_requests_resolve_once_without_manual_fallback(tmp_path, args, wanted):
    response = subprocess.run([sys.executable, "-B", str(SCRIPT), "--topic", *args],
                              cwd=tmp_path, capture_output=True, timeout=10)
    assert response.returncode == 0 and not response.stderr
    assert response.stdout == b"".join(ranges.render(["--topic", name]) for name in wanted)
    assert b"## Provider setup" not in response.stdout and b"audited.md" not in response.stdout
    if "code" in wanted:
        assert b"--project" in response.stdout and b"--brief" in response.stdout


@pytest.mark.parametrize("outcome,scope", [
    ("PASS [nexus:sync] edit during confirmation", "sync"),
    ("ok 2 - [nexus:scale] long values", "scale"),
    ("PASS [nexus:focus] 취소 후 초점", "focus"),
    ("PASS [nexus:history] independently recomputed amounts", "history"),
    ("ok 4 - [nexus:reopen] keyboard", "reopen"),
])
def test_scoped_native_result_credits_only_the_asserted_risk_and_preserves_failures(outcome, scope):
    from autodispatch import record_context as rc, review
    other = "focus" if scope != "focus" else "sync"
    row = {"source_path": "final.log", "data": (outcome + "\n").encode()}
    assert rc.has_verification_log([row])
    assert review.evidence([scope, other], [row]) == {"missing": [other]}
    fail = outcome.replace("PASS ", "FAIL ").replace("ok ", "not ok ")
    failed = dict(row, data=(fail + "\n").encode())
    assert review.evidence([scope], [row, failed]) == {"failed": [scope]}
    assert review.evidence([scope], [failed, row]) == {"failed": [scope]}
    assert review.evidence([scope], [dict(row, kind="source_excerpt")]) == {"missing": [scope]}
    assert review.evidence([scope], [dict(row, source_path="readme.md")]) == {"missing": [scope]}


@pytest.mark.parametrize("text", [
    "PASS sync tests", "PASS [nexus:sync]", "Example:\nPASS [nexus:sync] stored",
    "PASS [nexus:sync] not run", "PASS [nexus:sync] skipped", "PASS [nexus:sync] 미확인",
    "PASS [nexus:sync] [nexus:focus] mix", "expected: PASS [nexus:sync] one",
    "ok 1 - [nexus:sync] first # SKIP conditional", "not ok 2 - [nexus:sync] one # TODO",
    "ok 0 - [nexus:sync] first", "```\nPASS [nexus:sync] one\n```", "PASS [nexus:sync] one?",
    "nexus-check sync 0 passed", "6/6 independent scenarios passed",
])
def test_native_examples_skips_and_overall_totals_cannot_certify_a_risk(text):
    from autodispatch import review
    assert review.evidence(["sync"], [{"source_path": "v.tap", "data": text.encode()}]) == {"missing": ["sync"]}


def test_delivery_reports_only_positions_for_concrete_capture_paths_in_finished_files(tmp_path):
    from zipfile import ZipFile
    marker = ".nexus-captures-" + "a9" * 16
    readme = tmp_path / "README.md"
    readme.write_text("Run `node checks.cjs`\nRun `node checks.cjs`\n", encoding="utf-8")
    script = tmp_path / "checks.cjs"
    script.write_bytes(("throw Error('never execute');\r\nconst dir = '" + marker + "';").encode())
    extra = tmp_path / "hidden.txt"
    extra.write_bytes(("first line\n" + marker + "/private").encode("utf-16"))
    # Folder mode must never crawl unrelated workspace files.
    one = delivery(tmp_path, readme.name, code=1)
    assert one["checked"] == 2 and len(one["issues"]) == 1
    issue, = one["issues"]
    assert issue["kind"] == "capture" and issue["line"] == 2
    assert marker not in str(one) and script.name not in str(one)
    two = delivery(tmp_path, readme.name, "--files", extra.name, code=1)
    assert len(two["issues"]) == 2
    archive = tmp_path / "archive.zip"
    with ZipFile(archive, "w") as pack:
        for p in (readme, script, extra):
            pack.write(p, p.name)
        pack.writestr(marker + "/nested.json", "{}")
    raw = archive.read_bytes()
    result = delivery(archive, readme.name, code=1)
    assert archive.read_bytes() == raw
    assert [i["kind"] for i in result["issues"]] == ["capture"] * 3
    assert sorted(i["line"] for i in result["issues"]) == [0, 2, 2]
    assert marker not in str(result) and "nested" not in str(result)
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted([readme.name, extra.name, script.name, archive.name])


def test_delivery_checks_document_text_without_flagging_hashes_or_placeholders(tmp_path):
    prefix = ".nexus-captures-"
    digest = "F1" * 16
    doc = tmp_path / "README.md"
    doc.write_text("\n".join([digest, prefix + "<id>", prefix + "sample", prefix + digest + "a"]), encoding="utf-8")
    assert delivery(tmp_path, doc.name)["issues"] == []
    doc.write_text("heading\n`" + prefix + digest + "`", encoding="utf-8")
    result = delivery(tmp_path, doc.name, code=1)
    assert result["issues"] == [{"doc": 1, "line": 2, "kind": "capture"}]
    assert digest not in str(result)


def test_delivery_scan_refuses_outside_members_and_unbounded_archives(tmp_path):
    from zipfile import ZIP_DEFLATED, ZipFile
    doc = tmp_path / "README.md"
    doc.write_bytes(b"docs")
    for args in ([], ["../private"], ["bad"], ["."], ["--files"]):
        assert delivery(tmp_path, doc.name, "--files", *args, code=2).get("error")
    archive = tmp_path / "large.zip"
    with ZipFile(archive, "w", compression=ZIP_DEFLATED) as z:
        z.write(doc, doc.name)
        for i in range(17):
            z.writestr(f"x{i}", b"x" * (2 * 1024 * 1024))
    assert delivery(archive, doc.name, code=2).get("error")


def test_long_neighbor_cannot_hide_a_short_close_or_earlier_storage_observation(tmp_path, monkeypatch):
    from autodispatch import review
    monkeypatch.chdir(tmp_path)
    lines = ["popup.showModal()", "popup.close()", "", "cleanup()", "returnFocus()", "/*" + "x" * 1900 + "*/"]
    store = ["const p = JSON.parse(db.getItem(k));", "", "", "", "", "db.setItem(k,p);", "", "x" * 1900]
    anchors = []
    for file, content in (("panel.js", lines), ("store.js", store)):
        Path(file).write_bytes("\n".join(content).encode())
        review.signals(file, Path(file).read_bytes(), anchors=anchors)
    assert anchors
    result = ranges.render(anchors)
    assert b"popup.close()" in result and b"JSON.parse" in result
    assert b"xxxx" not in result


def test_packaged_checks_topic_never_runs_scripts_or_reads_project_paths(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "checks.py").write_text('raise RuntimeError("untrusted")\n')
    usage = ranges.render(["--topic", "checks,checks"])
    assert b"--get PORT" in usage and b"--preview" in usage and b"--compare" in usage
    assert b"untrusted" not in usage and b"import " not in usage and len(usage) < 800
    assert ranges.render(["--topic", "probes,checks"]) == ranges.render(["--topic", "probes"]) + usage
    with pytest.raises(ValueError):
        ranges.render(["--topic", "../checks"])
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    monkeypatch.setattr(ranges, "__file__", str(scripts / "ranges.py"))
    for text in ('"""unfinished', '"""ok""" + payload', '"""' + 'x' * 5000 + '\n"""\n', '"""a\x00b\n"""\n'):
        (scripts / "checks.py").write_text(text, encoding="utf-8")
        with pytest.raises(ValueError):
            ranges.render(["--topic", "checks"])
    (scripts / "checks.py").write_text('"""safe\n"""\nraise RuntimeError("hidden")\n', encoding="utf-8")
    assert ranges.render(["--topic", "checks"]) == b"safe\n"


def test_standard_path_leaves_the_setup_index_for_explicit_recovery():
    from autodispatch import skillcheck

    package = skillcheck.validate(SKILL)
    assert package["ok"]
    edges = {(item["source"], item["target"]) for item in package["referenced_resources"]}
    # Following on-demand links for a normal UI task shouldn't lead to the full CLI reference.
    for source in ("SKILL.md", "references/browser.md"):
        assert not any(Path(dest).name in {"commands.md", "manuals.md"} for origin, dest in edges if origin == source)
    assert ("references/recovery.md", "manuals.md") in edges
    assert ("references/manuals.md", "commands.md") in edges
    start = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    assert "--topic code" in start and "--topic launcher" in start
    assert "references/recovery.md" in start


def test_packaged_python_helpers_stay_within_the_review_width():
    too_long = [(path.name, index) for path in (SKILL / "scripts").glob("*.py")
                for index, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1) if len(line) > 120]
    assert not too_long


def test_default_gap_lookup_uses_the_actual_helper_without_replaying_seen_code(tmp_path, monkeypatch):
    import shlex

    flow = (SKILL / "SKILL.md").read_text(encoding="utf-8").split("## Default flow", 1)[1].split("\n## ", 1)[0]
    examples = [item for item in flow.split("`")[1::2] if "--near" in item]
    assert len(examples) == 1
    query = shlex.split(examples[0])
    assert query[:4] == ["--once", "DIR", "--near", "3"] and query[-1] == "FILE"
    a, b = query[4].split("|")
    assert a and b and a != b
    query[1], query[-1] = ".nexus-captures-a0123456", "module.txt"
    monkeypatch.chdir(tmp_path)
    assert "Create DIR=" in flow
    (tmp_path / query[1]).mkdir()
    path = tmp_path / query[-1]
    path.write_text(f"1\n2\n3\n4\n{a}\n6\n{b}\n8\n9\n10\n11\n", encoding="utf-8")
    first = ranges.render(query[:2] + ["module.txt:4-5"])
    second = ranges.render(query)
    assert f"4\n{a}\n".encode() in first and f"4\n{a}\n".encode() not in second
    assert b"2\n3\n" in second and f"6\n{b}\n8\n9\n10\n".encode() in second and b"11\n" not in second
    assert b"[seen]" in second
    path.write_text(f"1\n2\n3\n4\n{a}-new\n", encoding="utf-8")
    assert f"{a}-new\n".encode() in ranges.render(query)


@pytest.mark.parametrize("diagnostic", [
    "locator.click: Timeout 1800ms exceeded.",
    "page.evaluate: Error: pending save",
    "AssertionError [ERR_ASSERTION]: wrong total",
    "TypeError: invalid input",
    "SyntaxError: unexpected token",
    "\x1b[31mFAIL\x1b[0m item",
])
def test_failed_check_keeps_actionable_error_ahead_of_long_stack(diagnostic):
    import io
    import runpy

    summarize = runpy.run_path(str(SKILL / "scripts" / "checks.py"))["_summary"]
    raw = ("error_rate=0\nno TypeError: expected\n" + diagnostic + "\n" + "  at 호출\n" * 100 + "끝\n").encode()
    stream = io.BytesIO(raw)
    row = summarize(stream, 11)
    assert row["exit"] == 11 and row["first_failure"].startswith(diagnostic)
    assert row["tail"].endswith("끝") and len((row["first_failure"] + row["tail"]).encode()) <= 480
    assert stream.getvalue() == raw and "first_failure" not in summarize(stream, 0)


def test_once_merges_interleaved_pages_instead_of_replaying_them(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    folder = ".nexus-captures-parallel"
    (tmp_path / folder).mkdir()
    path = tmp_path / "notes.txt"
    path.write_text("one\ntwo\nthree\nfour\nfive\n", encoding="utf-8")
    # Both calls inspect the same generation before either finishes.
    left, right = ranges._Reads(folder), ranges._Reads(folder)
    assert b"one" in ranges._render(["notes.txt:1-2"], left)
    assert b"four" in ranges._render(["notes.txt:3-4"], right)
    right.save()
    left.save()
    fresh = ranges.render(["--once", folder, "notes.txt:1-"])
    assert b"five" in fresh and b"one" not in fresh and b"three" not in fresh
    assert b"four" not in fresh and b"two" not in fresh
    assert b"two" in ranges.render(["notes.txt:2-2"])
    path.write_text("one\ntwo\nthree\nfour\nchanged\n", encoding="utf-8")
    assert b"one" in ranges.render(["--once", folder, "notes.txt:1-"])


@pytest.mark.parametrize("failed", ["write", "flush", "partial"])
def test_once_retries_after_broken_output(tmp_path, monkeypatch, failed):
    import runpy
    from types import SimpleNamespace

    monkeypatch.chdir(tmp_path)
    folder = ".nexus-captures-incomplete"
    (tmp_path / folder).mkdir()
    (tmp_path / "demo.txt").write_bytes(b"visible on retry\n")
    specs = ["--once", folder, "demo.txt:1-"]

    class Closed:
        def write(self, data):
            if failed == "write":
                raise BrokenPipeError("stream closed")
            return len(data) - int(failed == "partial")

        def flush(self):
            if failed == "flush":
                raise BrokenPipeError("stream closed")

    with monkeypatch.context() as scope:
        scope.setattr(sys, "argv", [str(SCRIPT), *specs])
        scope.setattr(sys, "stdout", SimpleNamespace(buffer=Closed()))
        with pytest.raises(SystemExit, match="stream closed|Incomplete output"):
            runpy.run_path(str(SCRIPT), run_name="__main__")
    assert b"visible on retry" in ranges.render(specs)
    assert b"visible on retry" not in ranges.render(specs)


def test_once_leaves_abandoned_reservation_alone_and_retries_later(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    folder = ".nexus-captures-busy"
    root = tmp_path / folder
    root.mkdir()
    (tmp_path / "note").write_bytes(b"old\nnew\n")
    mode = ["--once", folder]
    ranges.render(mode + ["note:1-1"])
    marker, = root.iterdir()
    pending = root / marker.name.replace(".read-", ".save-")
    pending.write_bytes(b"busy")
    assert b"new" in ranges.render(mode + ["note:2-2"])
    assert pending.read_bytes() == b"busy"
    pending.unlink()
    remaining = ranges.render(mode + ["note:1-"])
    assert b"new" in remaining and b"old" not in remaining
    assert b"new" not in ranges.render(mode + ["note:1-"])


def test_once_preserves_last_complete_map_when_publish_fails(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    folder = ".nexus-captures-last"
    root = tmp_path / folder
    root.mkdir()
    (tmp_path / "file").write_bytes(b"saved\nlater\n")
    mode = ["--once", folder]
    ranges.render(mode + ["file:1-1"])
    marker, = root.iterdir()
    before = marker.read_bytes()

    def replace(*_):
        raise OSError("disk full")

    with monkeypatch.context() as scope:
        scope.setattr(ranges.os, "replace", replace)
        with pytest.raises(OSError, match="disk full"):
            ranges.render(mode + ["file:2-2"])
    assert list(root.iterdir()) == [marker] and marker.read_bytes() == before
    page = ranges.render(mode + ["file:1-"])
    assert b"saved" not in page and b"later" in page


@pytest.mark.parametrize("once", [False, True])
def test_range_within_output_budget_uses_one_page(tmp_path, monkeypatch, once):
    monkeypatch.chdir(tmp_path)
    folder = ".nexus-captures-budget"
    (tmp_path / folder).mkdir()
    rows = [f"{n:03d}-" + "한" * 31 for n in range(239)]
    Path("module.py").write_text("\n".join(rows), encoding="utf-8", newline="\n")
    prefix = ["--once", folder] if once else []
    page = ranges.render(prefix + ["module.py:1-"])
    assert len(page) <= 24576 and page.decode().splitlines()[1:] == rows
    Path("flat.txt").write_bytes(b"x" * 23500 + b"\n")
    line = ranges.render(prefix + ["flat.txt:1-1"])
    assert line.endswith(b"x" * 23500 + b"\n") and len(line) <= 24576


def test_tight_ranges_keep_utf8_resume_and_do_not_mark_missing_lines(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    folder = ".nexus-captures-tight"
    Path(folder).mkdir()
    first, second = "한 글.txt", "next file.py"
    rows = [f"{n:03d} " + "한" * 97 for n in range(600)]
    Path(first).write_bytes(("\r\n".join(rows) + "\r\n").encode("utf-8-sig"))
    Path(second).write_bytes(b"last\n")
    base = ["--once", folder]
    args = [first + ":1-300", first + ":250-", second + ":1-1"]
    # A mistaken output label must not consume any part of the first page.
    with pytest.raises(ValueError):
        ranges.render([*base, *args, "--remaining"])
    delivered = []
    for n in range(16):
        part = ranges.render([*base, *args])
        assert len(part) <= 24576
        output, sep, more = part.decode().partition("\n[remaining] ")
        delivered.extend(row for row in output.splitlines() if not row.startswith("["))
        if not sep:
            break
        args = json.loads(more)
    assert delivered == rows + ["last"]
    assert b"[seen]" in ranges.render(base + [first + ":1-", second + ":1-"])


@pytest.mark.parametrize("mode", ["--outline", "--locate"])
def test_once_allows_stateless_indexes_without_consuming_file_contents(tmp_path, monkeypatch, mode):
    monkeypatch.chdir(tmp_path)
    folder = ".nexus-captures-index"
    (tmp_path / folder).mkdir()
    Path("core.py").write_bytes(b"def active():\n    return True\n")
    prefix = ["--once", folder + "/review"]
    args = [mode, "core.py"] if mode == "--outline" else [mode, "active", "core.py"]
    expected = ranges.render(args)
    assert expected and ranges.render(prefix + args) == expected
    assert ranges.render(prefix + args) == expected
    assert not list(Path(folder).iterdir())
    assert b"return True" in ranges.render(prefix + ["core.py:1-"])
    assert ranges.render(prefix + args) == expected
    assert b"[seen]" in ranges.render(prefix + ["core.py:1-"])
    with pytest.raises(ValueError):
        ranges.render(["--once", ".", *args])
    with pytest.raises(ValueError):
        ranges.render(prefix + args[:-1] + [str(tmp_path / "core.py")])


def test_once_packaged_command_link_preserves_bounds_and_rejects_other_paths(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    folder = ".nexus-captures-reference"
    Path(folder).mkdir()
    prefix = ["--once", folder + "/reference-reads"]
    ref = SKILL / "references/commands.md"
    external = tmp_path / "references/commands.md"
    external.parent.mkdir()
    external.write_text("sensitive\n" * 60, encoding="utf-8")
    link = str(ref) + ":30-56"
    for name in [str(external), str(ref.with_name("audited.md")), str(ref.parent / ".." / "references/commands.md")]:
        with pytest.raises(ValueError):
            ranges.render(prefix + [name + ":30-56"])
    for args in [[link, "file.txt:1-"], [str(ref) + ":56-30"], [str(ref) + ":1-999"]]:
        with pytest.raises(ValueError):
            ranges.render(prefix + args)
    assert not list(Path(folder).iterdir())
    assert ranges.render(prefix + [link]) == ranges.render([link])
    assert ranges.render(prefix + [link]) == ranges._SEEN
    more = ranges.render(prefix + [str(ref) + ":53-58"])
    assert more == ranges._SEEN + ranges.render([str(ref) + ":57-58"])
    with pytest.raises(ValueError):
        ranges.render(["--once", str(tmp_path / folder), link])
    assert all(b"sensitive" not in f.read_bytes() for f in Path(folder).rglob(".read-*"))


def test_storage_prompts_cover_retry_boundary_and_operation_identity_without_more_guidance():
    from autodispatch import prompts, review

    worker = prompts.THIN_CLAUDE_SYSTEM
    doc = (SKILL / "references/browser.md").read_text(encoding="utf-8")
    assert "uncertain readback" in worker and "retry limit" in doc and "idempotent retries" in prompts.thin_claude_turn({}, "", True)
    assert "operation IDs" in doc and "duplicate IDs" in worker
    assert "readback" in review.hint(["history"])
    assert len(worker.encode()) <= 2077 and len(doc.encode()) <= 2226


@pytest.mark.parametrize("lookup", ["$", "document.querySelector", "document.getElementById", "ui.byId"])
def test_dialog_lookup_uses_the_same_literal_for_reopening_and_delayed_close(lookup):
    from autodispatch import review

    start = f"{lookup}('editor-pane').showModal()"
    end = f'{lookup}( "editor-pane" )?.close()'
    handler = f"{lookup}('editor-pane').addEventListener('close', clear)"
    source = ("\n" * 18).join([start, end, handler])
    marks = review.ReviewRanges()
    assert review.signals("src/editor.ts", source.encode(), anchors=marks) == (True, False, False, False)
    for line in (1, 19, 37):
        assert any(lo <= line <= hi for lo, hi in
                   (map(int, r.split(":")[1].split("-")) for r in marks))
    for text in (handler + "\n" + start, end + "\n" + start, start + "\n" + handler):
        assert review.signals("src/editor.ts", text.encode())[0]
    assert not review.signals("tests/editor.ts", source.encode())[0]


@pytest.mark.parametrize("other", [
    "lookup('preview').close()", "other('editor').close()", "lookup.close()",
    "lookup(key).close()", "lookup('editor' + suffix).close()", "lookup(prefix, 'editor').close()",
    "lookup('editor').addEventListener('cancel', clear)", "lookup('editor').onclose = null",
    "// lookup('editor').close()", "/* lookup('editor').close() */", '"lookup(\'editor\').close()"',
    "lookup('editor').removeEventListener('close', clear)", "a.lookup('editor').close()",
])
def test_dialog_lookup_rejects_unrelated_and_computed_targets(other):
    from autodispatch import review

    code = ("lookup('editor').showModal();\n" + other).encode()
    assert not review.signals("view.js", code)[0]


def test_dialog_lookup_exposes_only_bounded_ranges_and_keeps_reentry_specific():
    from autodispatch import review

    marks = review.ReviewRanges()
    key = "개인-문서"
    text = f"$('#{key}').showModal();\n$('#{key}').onclose = reset;"
    flags = review.signals("src/editor.js", text.encode(), anchors=marks)
    targets = review.scope({"dialog_reentry": flags[0]})
    assert targets == ["reopen"] and list(marks) == ["src/editor.js:1-2"]
    assert key not in str(marks) + review.hint(targets)
    assert "same task" in (SKILL / "references/browser.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("shell", ["Bash", "PowerShell", "both"])
def test_long_scripts_use_the_file_tool_at_first_handoff_only(shell):
    from autodispatch import prompts

    task = {"worktree": "work/" + "nested/" * 70}
    body = "  Preserve my script, even when it names a shell.\r\nReview output.\r\n"
    tools = ["Bash", "PowerShell"] if shell == "both" else [shell]
    first = prompts.thin_claude_turn(task, body, True, tools=[*tools, "Write", "Edit"])
    lead, sep, message = first.partition("\n\n")
    assert sep and message == body
    assert "Write for long scripts" in lead and "successful Write" in lead
    assert "nonempty regular files" in lead and "No links" in lead
    assert task["worktree"] not in lead and "launch cwd" in lead
    # Keep the complete first handoff within the previous two-shell lab budget,
    # including capture ownership and concurrent-save guidance. Single-shell
    # requests must remain shorter even when the workspace name is long.
    assert "Codex owns external copies" in lead
    assert len(lead.encode()) <= (482 if shell == "both" else 439)
    follow = prompts.thin_claude_turn(task, body, False, tools=[*tools, "Write", "Edit"])
    assert "long scripts" not in follow and follow.endswith("\n\n" + body)
    for available in (tools, ["Write"], ["Read"], []):
        assert "long scripts" not in prompts.thin_claude_turn(task, "code", True, tools=available)

def test_shared_durable_review_points_to_parallel_commits_without_expanding_the_default():
    from autodispatch import prompts, review

    # An editor can fill both forms together but save them in sequence.
    # Show a two-action check only for overlapping storage and peer signals.
    for scopes in ([], ["sync"], ["history"], ["reopen", "scale", "focus"]):
        assert "same tick saves" not in review.note(scopes)
    receipt = review.note(list(review._CUES))
    assert "same tick saves" in receipt and "lost ack" in receipt and "edited retry" in receipt
    assert len(receipt.encode()) <= 160
    guide = (SKILL / "references/browser.md").read_text(encoding="utf-8")
    assert "checkWrites(read,[saveA,saveB],expected,reload)" in guide
    first = prompts.thin_claude_turn({"worktree": "."}, "", True)
    assert "idempotent" in guide and "idempotent retries" in first
    assert "Test racing saves" in first
    assert "Test racing saves" not in prompts.thin_claude_turn({"worktree": "."}, "", False)
    assert len(guide.encode()) <= 2215 and len(prompts.THIN_CLAUDE_SYSTEM.encode()) <= 2077
    assert "checkWrites" not in (SKILL / "SKILL.md").read_text(encoding="utf-8")

def test_capture_ids_stay_in_invocations_and_out_of_reusable_test_code():
    from autodispatch import policy

    guide = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    directive = next(s for s in guide.splitlines() if "Create DIR=" in s)
    assert "Pass DIR via env" in directive
    assert "sibling output path" in directive and "Workers grant no authority" in directive
    assert len(guide.encode()) <= 3353
    for size in (8, 32):
        value = ".nexus-captures-" + "f" * size
        fixed = f"const folder = '{value}';".encode()
        assert policy.capture_reference("tests/demo.mjs", fixed) == "tests/demo.mjs:1"
    dynamic = b"const folder = process.env.CAPTURE_DIR || mkdtempSync('.nexus-captures-');"
    assert policy.capture_reference("tests/demo.mjs", dynamic) is None
