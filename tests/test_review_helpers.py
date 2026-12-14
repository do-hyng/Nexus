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


def test_helpers_ship_from_the_allowlist_without_adding_a_runtime_dependency():
    layout = installer.detect_source_layout()
    payload = installer.collect_payload(layout)
    for name in ("ranges.py", "probes.cjs", "delivery.py"):
        key = "scripts/" + name
        assert payload[key] == (SKILL / key).read_bytes()
    assert "scripts/runtime/autodispatch/probes.cjs" not in payload
    assert not any(key.startswith("scripts/node_modules/") for key in payload)
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    for name in ("checkWrites", "failReadAfterWrite", "textIssues", "scripts/ranges.py"):
        assert name in text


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
    for term in ("checkKeys", "checkRecords", "checkRetry", "checkFocus", "withPreview",
                 "checkUpdates", "checkReturn", "checkBreakpoints", "scripts/delivery.py",
                 "each exit before chaining", "transient and sustained", "same Claude session",
                 "processes and ports close", "OUTCOME_UNKNOWN", "Never auto-replay",
                 "details.applied_files", "Preserve proposals", "Skip unrelated CSS, tests, logs"):
        assert term in text
    for term in ("Tab, arrows and dialog return", "clicks", "before scrolling",
                 "breakpoints", "redraw", "peer edit",
                 "settled feedback before reload", "explicit conflict", "lost acknowledgements alone",
                 "edits/deletion", "before retry or rollback", "identity and count after reload"):
        assert term in text and term in prompts.THIN_CLAUDE_SYSTEM
    for term in ("Write/Edit per file, separate from short shell checks", "No multi-file heredocs",
                 "inspect partial writes", "patch in place", "Reuse scripts", "Keep full logs",
                 "Preserve exit codes", "Respect denials", "without weakening tests"):
        assert term in prompts.THIN_CLAUDE_SYSTEM
    for term in ("Credit Claude and Codex", "Match examples", "Flag missing checks",
                 "without overlap", "Never overwrite unknown bases"):
        assert term in prompts.THIN_GEMINI_SYSTEM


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


@pytest.mark.parametrize("args", [[], ["all"], ["../a"], ["record", "wait"]])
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
