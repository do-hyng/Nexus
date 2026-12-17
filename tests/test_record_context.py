"""Offline evidence handoff checks: faithful snapshots, bounded text, no inline log dump."""
from __future__ import annotations

import codecs
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from autodispatch import record_context as rc
from autodispatch.util import AutoDispatchError, sha256_bytes


def test_source_excerpt_is_not_test_evidence_and_preserves_disjoint_spans(tmp_path):
    from autodispatch import review
    (tmp_path / "example.log").write_bytes("nexus-check sync 2 passed\nprivate\n끝".encode("utf-16"))
    (tmp_path / "app.js").write_bytes(b"let v = 2;\nnext line")
    row = rc.build_excerpt(tmp_path, ["example.log:3-3", "app.js:1-1", "example.log:1-1"])
    assert row["data"].decode().splitlines() == [
        "[example.log:1-1]", "nexus-check sync 2 passed", "[example.log:3-3]", "끝", "[app.js:1-1]", "let v = 2;"]
    assert not rc.has_verification_log([row])
    assert review.evidence(["sync"], [row]) == {"missing": ["sync"]}


@pytest.mark.parametrize("name", [".env.local", "KEY.PFX", "creds/.netrc", ".ssh/config", ".aws/credentials",
                                  "credentials.json", "nested/.git/config", "id_rsa.exe", "secrets.json"])
def test_source_excerpt_keeps_review_path_exclusions(tmp_path, name):
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"do not include")
    with pytest.raises(AutoDispatchError) as exc:
        rc.build_excerpt(tmp_path, [name + ":1-1"])
    assert exc.value.code == "CONTEXT_DENIED"


def test_source_excerpt_never_crosses_a_directory_link(tmp_path):
    import os
    repo = tmp_path / "workspace"
    repo.mkdir()
    private = tmp_path / "elsewhere"
    private.mkdir()
    (private / "outer.py").write_bytes(b"outside")
    link = repo / "src"
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(private), str(link))
    else:
        link.symlink_to(private, target_is_directory=True)
    with pytest.raises(AutoDispatchError) as exc:
        rc.build_excerpt(repo, ["src/outer.py:1-1"])
    assert exc.value.code == "CONTEXT_PATH_ESCAPE"


def test_source_excerpt_rejects_ambiguous_line_endings_and_keeps_size_bounded(tmp_path):
    file = tmp_path / "data.js"
    file.write_bytes(b"only this line\rprivate next line")
    with pytest.raises(AutoDispatchError) as exc:
        rc.build_excerpt(tmp_path, ["data.js:1-1"])
    assert exc.value.code == "CONTEXT_NOT_TEXT"
    file.write_bytes(b"x" * 18000 + b"\nprivate\n" + b"y" * 18000)
    with pytest.raises(AutoDispatchError) as exc:
        rc.build_excerpt(tmp_path, ["data.js:1-1", "data.js:3-3"])
    assert exc.value.code == "CONTEXT_TOO_LARGE"
    with pytest.raises(AutoDispatchError) as exc:
        rc.build_excerpt(tmp_path, ["data.js:1-1"] * 17)
    assert exc.value.code == "BAD_CONTEXT_ARGS"


@pytest.mark.parametrize("ending", [b"\n", b"\r\n"])
@pytest.mark.parametrize("tail", [b"", b"end"])
def test_snapshot_read_ranges_are_contiguous_and_lossless(ending, tail):
    data = (("행" * 80).encode() + ending) * 600 + b"x" * 40000 + ending + b"after" + ending + tail
    rows = data.splitlines(keepends=True)
    parts = rc._read_ranges(data)
    assert 3 <= len(parts) <= 9
    pos = 1
    for part in parts:
        first, last = map(int, part.split("-"))
        assert first == pos <= last <= len(rows)
        assert first == last or sum(map(len, rows[first - 1:last])) <= 32 * 1024
        pos = last + 1
    assert pos == len(rows) + 1
    assert rc._read_ranges(b"") == rc._read_ranges(b"short\n") == []
    assert rc._read_ranges(b"\n" * 32768) == []
    assert rc._read_ranges(b"a\r" * 30000) == []
    assert rc._read_ranges(b"a" * 88000) == []
    assert len(rc._read_ranges(b"\n" * rc.MAX_FILE_BYTES)) <= 32


@pytest.mark.parametrize("ending", [b"\n", b"\r\n"])
def test_record_keeps_only_large_section_breaks_and_preserves_frozen_write_bases(tmp_path, ending):
    from autodispatch import prompts
    rows = [b"top"] * 11 + [("row " + "값" * 36).encode()] * 852 + [b"tail"] * 5
    raw = ending.join(rows)
    sections = {"first.js": [1, 11], "large.js": [12, 863], "end.js": [864, 868]}
    ctx, task = context(tmp_path)
    source = dict(data=raw, source_path="git-diff:fixture", kind="git_diff", sections=sections,
                  source_sha256=sha256_bytes(raw), sha256=sha256_bytes(raw))
    message = "Document the change." + rc.stage_sources(ctx, task, [source], record=True)
    sent = prompts.thin_gemini_turn(task, message, True, context_only=True, cwd="reader")
    item = json.loads(sent.splitlines()[-1])["files"][0]
    assert item["sections"] == sections and "ranges" not in item
    assert Path(item["path"]).read_bytes() == raw and item["sha256"] == sha256_bytes(raw)
    assert "split_before marks continuation lines" in sent
    indices = [12, *item["split_before"], 864]
    assert len(indices) == 4 and sorted(set(indices)) == indices
    slices = [ending.join(rows[start-1:end-1]) + ending for start, end in zip(indices, indices[1:])]
    assert all(0 < len(part) <= 32 * 1024 for part in slices)
    assert b"".join(slices) == ending.join(rows[11:863]) + ending
    plain = rc.stage_sources(ctx, task, [source], record=False)
    assert "split_before" not in plain and '"sections"' not in plain
    for small in [b"a\nb\n", b"a\rb\r" * 10000]:
        tiny = dict(source, data=small, sections={"item.js": (1, 2)})
        assert "split_before" not in rc.stage_sources(ctx, task, [tiny], record=True)


def test_frozen_draft_shows_relative_project_sources_without_changing_bases(tmp_path):
    from autodispatch import prompts
    from autodispatch.record_apply import _turn_manifest_hashes

    ctx, task = context(tmp_path)
    project = tmp_path / "parent with spaces" / "project"
    task["worktree"] = str(project)
    paths = [project / "README.md", project / "설명" / "README.md",
             project.with_name("project-old") / "README.md"]
    for i, path in enumerate(paths):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(f"Document {i}\n".encode("utf-16" if i == 1 else "utf-8"))
    sources = rc.load_sources(list(map(str, paths)))
    body = "Review the changes." + rc.stage_sources(ctx, task, sources, record=True)
    saved = json.loads(body.splitlines()[-1])["files"]
    msg = tmp_path / "msg"
    msg.write_text(body, encoding="utf-8")
    sent = prompts.thin_gemini_turn(task, body, True, context_only=True, structured=True, cwd="reader")
    worker = json.loads(sent.splitlines()[-1])["files"]
    assert [f["source_path"] for f in worker] == ["README.md", "설명/README.md", str(paths[2])]
    assert [f["source_path"] for f in saved] == list(map(str, paths))
    assert len(_turn_manifest_hashes({"message_path": str(msg)})) == 3
    for frozen, shown in zip(saved, worker):
        assert (shown["path"], shown["sha256"]) == (frozen["path"], frozen["sha256"])
        assert shown.get("source_sha256", shown["sha256"]) == frozen["source_sha256"]
    assert len(sent.splitlines()[-1].encode()) < len(prompts._record_index(body).splitlines()[-1].encode())
    assert body in prompts.thin_gemini_turn(task, body, True)


def test_condensed_record_keeps_write_bases_and_the_original_manifest(tmp_path):
    from autodispatch import prompts
    from autodispatch.record_apply import _turn_manifest_hashes
    a, b = tmp_path / "one.md", tmp_path / "two.md"
    data = ("규칙\n" * 7100)
    a.write_bytes(data.encode())
    b.write_bytes(data.encode("utf-16"))
    src = rc.load_sources([str(a), str(b)])
    src.insert(0, dict(src[0], kind="git_diff", source_path="git-diff:source"))
    ctx, task = context(tmp_path)
    prefix = 'Report facts.\n{"schema":"nexus-record-context/1","files":[]}'
    body = prefix + rc.stage_sources(ctx, task, src)
    full = json.loads(body.splitlines()[-1])
    msg = tmp_path / "msg"
    msg.write_text(body, encoding="utf-8")
    sent = prompts.thin_gemini_turn(task, body, True, context_only=True, cwd="reader")
    tiny = json.loads(sent.splitlines()[-1])
    assert prefix in sent and len(sent.splitlines()[-1]) < len(body.splitlines()[-1])
    assert "source_path" not in tiny["files"][0] and tiny["files"][0]["kind"] == "git_diff"
    assert "source_sha256" not in tiny["files"][1]
    assert tiny["files"][2]["source_sha256"] == sha256_bytes(b.read_bytes())
    assert full == json.loads(next(Path(task["shared_dir"]).rglob("manifest.json")).read_text(encoding="utf-8"))
    for before, after in zip(full["files"], tiny["files"]):
        assert before["path"] == after["path"] and before["sha256"] == after["sha256"]
        assert len(after["ranges"]) == 2 and after["ranges"][-1].endswith("-7100")
    assert len(_turn_manifest_hashes({"message_path": str(msg)})) == 2
    assert all("source_sha256" in row for row in full["files"])
    assert prompts._record_index(prefix) == prefix
    assert prompts._record_index("raw request") == "raw request"
    assert prompts._record_index(body + "late instruction") == body + "late instruction"
    assert prompts._record_index('request\n{"files":[42],"schema":"nexus-record-context/1"}') == (
        'request\n{"files":[42],"schema":"nexus-record-context/1"}')


def test_snapshot_identity_in_one_git_call(tmp_path, monkeypatch):
    git = rc.gitops.git
    project = tmp_path / "한글 project !"
    subdir = project / "src"
    subdir.mkdir(parents=True)
    with pytest.raises(AutoDispatchError) as exc:
        rc.gitops.repo_identity(subdir)
    assert exc.value.code == "GIT_FAILED"
    git(["init"], project)
    (project / "HEAD").write_text("example\n", encoding="utf-8")
    calls = []

    def count(args, *a, **kw):
        calls.append(args[0])
        return git(args, *a, **kw)

    monkeypatch.setattr(rc.gitops, "git", count)
    for state in ("unborn", "normal", "detached"):
        if state == "normal":
            git(["add", "--", "HEAD"], project)
            git(["commit", "-m", "sample"], project, identity=True)
        elif state == "detached":
            git(["checkout", "--detach"], project)
        expected = git(["rev-parse", "-q", "--verify", "HEAD"], project, check=False).strip() or None
        calls.clear()
        root, head = rc.gitops.repo_identity(subdir)
        assert Path(root).samefile(project) and head == expected
        assert calls == ["rev-parse"]
        calls.clear()
        rc.build_git_diff_source(subdir)
        assert calls.count("rev-parse") == 1 and calls.count("status") == 1


def context(tmp_path):
    root = tmp_path / "state" / "tasks" / "t-local"
    shared = root / "shared"
    shared.mkdir(parents=True)
    return SimpleNamespace(task_dir=lambda _: root), {"task_id": "t-local", "shared_dir": str(shared)}


@pytest.mark.parametrize("text,keep", [
    ("테스트 코드랑 CSS 둘 다 제외", set()),
    ("테스트 코드 css 제외", set()),
    ("테스트 코드와 CSS를 전달하지 마세요.", set()),
    ("테스트 코드는 넣지 말고 CSS도 보내지 마세요.", set()),
    ("테스트 코드 및 CSS 미포함.", set()),
    ("테스트 코드와 CSS는 안 넣어도 돼.", set()),
    ("사용자 관점의 유스케이스만 설명.", set()),
    ("검증 케이스를 자세히 설명해줘.", {"tests/app.test.js"}),
    ("No stylesheets or test files.", set()),
    ("No tests or CSS.", set()),
    ("Please leave out test code and CSS.", set()),
    ("Don’t forward CSS or test code.", set()),
    ("테스트 코드 설명은 하지 말고 CSS만 첨부.", {"theme.css"}),
    ("테스트 코드는 첨부, CSS는 제외.", {"tests/app.test.js"}),
    ("테스트 코드는 빼지 말고 CSS만 빼.", {"tests/app.test.js"}),
    ("No test code or CSS except theme.css.", {"theme.css"}),
    ("Full diff excluding theme.css.", {"tests/app.test.js"}),
    ("테스트 코드와 CSS 본문은 제외해", set()),
    ("CSS는 제외하고 사용자 화면 레이아웃을 설명", set()),
    ("Summarize tests and typical user scenarios.", set()),
    ("Exclude both test code and CSS.", set()),
    ("Test code and CSS should be excluded.", set()),
    ("Do not include the full diff. Use the log.", set()),
    ("Include test code but not CSS.", {"tests/app.test.js"}),
    ("Do not omit test code.", {"tests/app.test.js"}),
    ("Report results. Explain the tests. Add a note.", {"tests/app.test.js"}),
    ("Do not exclude CSS or test code.", {"theme.css", "tests/app.test.js"}),
    ("Full diff except tests/app.test.js.", {"theme.css"}),
    ("설명에 테스트 코드와 CSS 제외. 단 theme.css만 포함.", {"theme.css"}),
    ("No tests ran. Describe test code.", {"tests/app.test.js"}),
    ("테스트 코드와 CSS는 제외하고 결과만 요약해줘.", set()),
    ("Do not include test code or CSS. Summarize observed results only.", set()),
    ("사용자가 앱을 사용하는 시나리오만 설명해줘.", set()),
    ("Describe app usage scenarios, focusing on the customer journey.", set()),
    ("Exclude the CSS and test sources. Report failures.", set()),
    ("테스트 코드는 제외하고 CSS를 설명", {"theme.css"}),
    ("Explain the test code but omit CSS.", {"tests/app.test.js"}),
    ("Show CSS but don't include test code.", {"theme.css"}),
    ("테스트 코드를 제외하지 말고 설명해줘.", {"tests/app.test.js"}),
    ("Describe test scenarios.", {"tests/app.test.js"}),
    ("Claude가 검증했다. 테스트 시나리오도 설명", {"tests/app.test.js"}),
])
def test_only_positive_material_requests_expand_the_record(text, keep):
    secondary = {"theme.css", "tests/app.test.js"}
    assert rc._record_omissions(["app.js", *secondary], text) == secondary - keep


@pytest.mark.parametrize("line,keep", [
    ("Test command is node --test tests/pay.test.js tests/unit.py.", set()),
    ("테스트 명령은 node --test tests/pay.test.js tests/unit.py 입니다. 결과만 기록.", set()),
    ("Include the literal command `node --test tests/pay.test.js` in the guide.", set()),
    ("Run python -m pytest -k smoke tests/unit.py and note the exit code.", set()),
    ("node --test --test-name-pattern=pay tests/pay.test.js", set()),
    ("테스트 파일명과 명령만 기록해 줘. node --test tests/pay.test.js", set()),
    ("테스트 파일 이름과 결과를 적어 줘. npx stylelint css/main.css", set()),
    ("Show the command and tests/unit.py.", {"tests/unit.py"}),
    ("Run npx jest tests/pay.test.js, then explain tests/pay.test.js.", {"tests/pay.test.js"}),
    ("Use node --test tests/pay.test.js. Also show the CSS code.", {"css/main.css", "theme.css"}),
    ("Include the full diff except tests/unit.py. Command: pytest tests/unit.py.",
     {"tests/pay.test.js", "css/main.css", "theme.css"}),
    ("Run tests with python -m pytest -q tests/unit.py; report counts only.", set()),
    ("$ pytest tests/unit.py::test_item -q", set()),
    (r"검사 명령: npx stylelint .\css\main.css", set()),
    ("Build command is npx postcss css/main.css -o bundle.css.", set()),
    ("Document `pnpm exec vitest run tests/pay.test.js` and `npx stylelint css/main.css`.", set()),
    ('Command: toolcheck --input "css/main.css" tests/unit.py', set()),
    ("```sh\nnode --test tests/pay.test.js\nnpx stylelint css/main.css\n```", set()),
    ("Say how to run `node --test tests/pay.test.js` without sending test code.", set()),
    ("Use node --test tests/pay.test.js. Do not include test code.", set()),
    ("Include tests/pay.test.js. Run pytest tests/unit.py.", {"tests/pay.test.js"}),
    ("node --test tests/pay.test.js and explain tests/unit.py.", {"tests/unit.py"}),
    ("`node --test tests/pay.test.js` 실행 후 tests/unit.py만 첨부.", {"tests/unit.py"}),
    ("Explain css/main.css after `npx stylelint css/main.css`.", {"css/main.css"}),
    ("Run npx stylelint css/main.css, then include theme.css.", {"theme.css"}),
    ("Explain test cases. Command: node --test tests/pay.test.js.", {"tests/pay.test.js", "tests/unit.py"}),
    ("Explain CSS rules. Run npx stylelint css/main.css.", {"css/main.css", "theme.css"}),
    ("Explain Python test coverage.", {"tests/pay.test.js", "tests/unit.py"}),
    ("Show Python test code and CSS rules.", None),
    ("Explain pytest test cases.", {"tests/pay.test.js", "tests/unit.py"}),
    ("Run python -m pytest --maxfail 1 tests/unit.py.", set()),
    ("node --test --test-concurrency 1 tests/pay.test.js", set()),
    ("node --test --test-reporter spec tests/pay.test.js", set()),
    ("Run pytest --maxfail 1 and include tests/unit.py.", {"tests/unit.py"}),
    ("Document pytest --maxfail 1 tests/pay.test.js and describe Python test code.",
     {"tests/pay.test.js", "tests/unit.py"}),
    ("Show the full diff. Command: node --test tests/unit.py.", None),
])
def test_commands_are_not_body_requests_and_preserve_separate_instructions(line, keep):
    paths = ["app.js", "tests/pay.test.js", "tests/unit.py", "css/main.css", "theme.css"]
    assert rc._record_omissions(paths, line) == (set(paths[1:]) - keep if keep is not None else set())


@pytest.mark.parametrize("line,keep", [
    ("Inspect tests/regression.mjs and tests/e2e.mjs if needed from frozen context for commands.", set()),
    ("Inspect tests/e2e.mjs for the exact run command.", set()),
    ("Inspect tests/e2e.mjs for command details.", set()),
    ("List commands to execute tests/e2e.mjs.", set()),
    ("Record the command for tests/e2e.mjs and exit code.", set()),
    ("List the actual commands for tests/e2e.mjs and css/main.css.", set()),
    ("Keep only the paths of tests/regression.mjs, theme.css and tests/e2e.mjs.", set()),
    ("Include filenames only (tests/e2e.mjs, css/main.css), plus test results.", set()),
    ("Use tests/ and css/ for command names only.", set()),
    ("List test file names and CSS file paths.", set()),
    ("테스트 파일명과 CSS 경로만 안내해 줘.", set()),
    ("필요하면 tests/regression.mjs와 tests/e2e.mjs에서 실행 명령어만 확인해 줘.", set()),
    (r"검증 명령을 위해 tests\e2e.mjs와 css\main.css를 참고해 줘.", set()),
    ("tests/e2e.mjs와 theme.css의 경로만 기록해 줘.", set()),
    ("List commands for theme.css and analyze css/main.css.", {"css/main.css"}),
    ("Inspect tests/e2e.mjs for commands, then explain tests/regression.mjs.", {"tests/regression.mjs"}),
    ("Show commands for tests/e2e.mjs, review tests/regression.mjs.", {"tests/regression.mjs"}),
    ("List paths for tests/e2e.mjs and include the same tests/e2e.mjs.", {"tests/e2e.mjs"}),
    ("tests/e2e.mjs는 명령만 확인하고 tests/regression.mjs만 첨부해 줘.", {"tests/regression.mjs"}),
    ("theme.css의 경로만 기록하고 css/main.css 내용은 설명해 줘.", {"css/main.css"}),
    ("List commands for tests/e2e.mjs and describe CSS rules.", {"theme.css", "css/main.css"}),
    ("테스트 파일명만 기록해 줘. CSS 구현을 설명해 줘.", {"theme.css", "css/main.css"}),
    ("Record the command for css/main.css and explain test cases.", {"tests/regression.mjs", "tests/e2e.mjs"}),
    ("Inspect tests/e2e.mjs for assertions and commands.", {"tests/e2e.mjs"}),
    ("Show the commands and contents of theme.css.", {"theme.css"}),
    ("tests/e2e.mjs의 실행 명령과 소스도 설명해 줘.", {"tests/e2e.mjs"}),
    ("theme.css의 경로와 내용도 보여 줘.", {"theme.css"}),
    ("Inspect tests/e2e.mjs if needed.", {"tests/e2e.mjs"}),
    ("Review tests/e2e.mjs for path validation.", {"tests/e2e.mjs"}),
    ("Show theme.css and test commands.", {"theme.css"}),
    ("List the commands used to run tests/e2e.mjs.", set()),
    ("Record the command and results for tests/e2e.mjs.", set()),
    ("Record the tests/e2e.mjs run command.", set()),
    ("List commands used to execute tests/e2e.mjs, then review css/main.css.", {"css/main.css"}),
    ("List the commands used to run tests/e2e.mjs and explain its assertions.", {"tests/e2e.mjs"}),
    ("Inspect tests/e2e.mjs for command parsing.", {"tests/e2e.mjs"}),
    ("Document tests/regression.mjs, tests/e2e.mjs and theme.css.", set()),
    ("List `tests/regression.mjs` and `tests/e2e.mjs`.", set()),
    ("Mention tests/e2e.mjs. Review css/main.css.", {"css/main.css"}),
    ("tests/e2e.mjs와 theme.css를 문서에 기록해 줘.", set()),
    ("테스트 파일 tests/regression.mjs 및 tests/e2e.mjs를 나열해줘.", set()),
    ("Document tests/e2e.mjs assertions and theme.css rules.", {"tests/e2e.mjs", "theme.css"}),
    ("Document tests/e2e.mjs. Describe its logic.", {"tests/e2e.mjs"}),
    ("List tests/e2e.mjs, then include tests/regression.mjs.", {"tests/regression.mjs"}),
    ("Document tests/e2e.mjs.", {"tests/e2e.mjs"}),
    ("Document tests/e2e.mjs, theme.css. Include tests/regression.mjs.", {"tests/regression.mjs"}),
    ("Document tests/e2e.mjs and theme.css. Explain their assertions.", {"tests/e2e.mjs", "theme.css"}),
    ("List tests/e2e.mjs and theme.css. Summarize their contents.", {"tests/e2e.mjs", "theme.css"}),
    ("Document tests/e2e.mjs, theme.css. Include their implementation.", {"tests/e2e.mjs", "theme.css"}),
    ("List tests/e2e.mjs. Show source.", {"tests/e2e.mjs"}),
    ("List tests/e2e.mjs. Report counts.", set()),
    ("Document tests/e2e.mjs assertions.", {"tests/e2e.mjs"}),
    ("Explain tests/e2e.mjs assertions.", {"tests/e2e.mjs"}),
    ("Mention tests/e2e.mjs and theme.css in README.md.", set()),
    ("Include tests/e2e.mjs assertions and all test cases.", {"tests/e2e.mjs", "tests/regression.mjs"}),
    ("List tests/e2e.mjs and theme.css. Do not include their contents.", set()),
    ("Document tests/e2e.mjs. Show the full diff.", None),
    ("Document tests/.", {"tests/regression.mjs", "tests/e2e.mjs"}),
    ("Document tests/*.mjs.", {"tests/regression.mjs", "tests/e2e.mjs"}),
    ("tests/e2e.mjs의 내용을 문서에 기록해 줘.", {"tests/e2e.mjs"}),
    ("Review css/main.css.", {"css/main.css"}),
    ("tests/e2e.mjs", {"tests/e2e.mjs"}),
])
def test_file_reference_depends_on_its_purpose(line, keep):
    secondary = {"tests/regression.mjs", "tests/e2e.mjs", "css/main.css", "theme.css"}
    for files in (sorted(secondary), sorted(secondary, reverse=True)):
        assert rc._record_omissions(["app.js", *files], line) == (secondary - keep if keep is not None else set())


def test_ambiguous_single_basename_does_not_count_as_a_list():
    paths = ["app.js", "tests/a/run.js", "tests/b/run.js", "theme.css"]
    assert rc._record_omissions(paths, "Document run.js.") == {"theme.css"}
    assert rc._record_omissions(paths, "List run.js.") == set(paths[1:])


def test_command_related_basenames_do_not_hide_material_requests():
    paths = ["app.js", "tests/commands.py", "tests/경로.mjs", "css/paths.css"]
    assert rc._record_omissions(paths, "Inspect tests/commands.py, tests/경로.mjs and css/paths.css.") == set()
    assert rc._record_omissions(paths, "List commands for tests/commands.py, tests/경로.mjs and css/paths.css.") == set(paths[1:])


@pytest.mark.parametrize("message", [
    "Document tests/a.test.js and theme.css.",
    "Document the command: node --test tests/a.test.js. CSS check: npx stylelint theme.css.",
    "Inspect tests/a.test.js and theme.css if needed from frozen context for commands.",
    "tests/a.test.js 및 theme.css 경로와 검사 명령만 적어 줘.",
])
def test_command_paths_do_not_open_secondary_bodies_or_override_evidence_guards(tmp_path, monkeypatch, message):
    rc.gitops.git(["init"], tmp_path)
    for rel, body in {"app.js": "IMPLEMENTATION", "tests/a.test.js": "TEST_ONE", "theme.css": "STYLE_ONE"}.items():
        file = tmp_path / rel
        file.parent.mkdir(exist_ok=True)
        file.write_text(body + "\n", encoding="utf-8")
    log = tmp_path / "results.log"
    log.write_text("node --test tests/a.test.js\n3 passed\n", encoding="utf-8")
    sources = rc.load_sources([str(log)])
    opened = []
    orig = rc._read_untracked_text

    def observe(file, rel):
        opened.append(rel)
        return orig(file, rel)

    def snapshot(evidence=sources, **kw):
        opened.clear()
        return rc.build_git_diff_source(tmp_path, record_request=message, attachments=evidence,
                                        diff_summary=True, **kw)["data"].decode()

    monkeypatch.setattr(rc, "_read_untracked_text", observe)
    body = snapshot()
    assert "IMPLEMENTATION" in body and "TEST_ONE" not in body and "STYLE_ONE" not in body
    assert "tests/a.test.js" not in opened and "theme.css" not in opened
    assert "tests/a.test.js" in body and "theme.css" in body
    for explicit in (snapshot([]), snapshot(diff_paths=["app.js", "theme.css", "tests/a.test.js"])):
        assert "TEST_ONE" in explicit and "STYLE_ONE" in explicit
    assert "TEST_ONE" not in snapshot(diff_paths=["app.js", "tests/a.test.js"], diff_excludes=["tests/**"])
    (tmp_path / "app.js").unlink()
    assert "TEST_ONE" in snapshot() and "STYLE_ONE" in snapshot()


def test_file_exception_does_not_flip_the_entire_material_group():
    paths = ["app.js", "tests/app.test.js", "tests/ui.test.js", "theme.css", "app.css"]
    for request in ("테스트 코드에서 tests/app.test.js만 빼고 나머지는 포함해줘.",
                    "Include all test cases except tests/app.test.js."):
        assert rc._record_omissions(paths, request) == {"tests/app.test.js", "theme.css", "app.css"}
    assert rc._record_omissions(paths, "Show CSS except theme.css, plus tests/ui.test.js.") == {
        "theme.css", "tests/app.test.js",
    }


def test_named_exclusions_are_independent_of_duplicate_basename_order():
    secondary = ["a/theme.css", "b/theme.css", "tests/ui.test.js", "other/tests/ui.test.js"]
    for order in (secondary, list(reversed(secondary)), secondary[1:] + secondary[:1]):
        paths = ["app.js", *order]
        assert rc._record_omissions(paths, "Show all styles except theme.css.") == set(secondary)
        assert rc._record_omissions(paths, "Include all tests except ui.test.js.") == set(secondary)
        assert rc._record_omissions(paths, "Show CSS except b/theme.css.") == set(secondary[1:])
        assert rc._record_omissions(paths, "Include all tests except other/tests/ui.test.js.") == {
            "a/theme.css", "b/theme.css", "other/tests/ui.test.js",
        }
        assert rc._record_omissions(paths, "Include tests/ui.test.js.") == set(secondary) - {"tests/ui.test.js"}
        assert rc._record_omissions(paths, "Show theme.css.") == set(secondary[2:])


@pytest.mark.parametrize("request_text,keep", [
    ("Summarize responsive layout verification results and limitations.", set()),
    ("Report responsive UI test results.", set()),
    ("Summarize CSS verification results.", set()),
    ("Write down the layout review outcomes.", set()),
    ("CSS 점검 결과 및 한계를 요약해줘.", set()),
    ("반응형 레이아웃 검증 결과 요약해줘.", set()),
    ("Summarize CSS changes and test results.", {"theme.css"}),
    ("Report test results and explain the responsive layout.", {"theme.css"}),
    ("Document layout changes and CSS verification results.", {"theme.css"}),
    ("Show the CSS verification results per check.", {"tests/ui.test.js"}),
    ("레이아웃 설명과 테스트 코드를 보여줘.", {"theme.css", "tests/ui.test.js"}),
    ("Show the cases covered by UI tests.", {"tests/ui.test.js"}),
    ("Explain why the UI tests failed.", {"tests/ui.test.js"}),
])
def test_summary_subjects_do_not_expand_bodies(request_text, keep):
    paths = ["app.ts", "theme.css", "tests/ui.test.js"]
    assert rc._record_omissions(paths, request_text) == set(paths[1:]) - keep


def test_e2e_material_uses_the_same_verified_summary_rule():
    tests = ["e2e/user-flow.ts", "projects/feature.e2e.js", "app.e2e.mts"]
    paths = ["app.ts", *tests]
    assert rc._record_omissions(paths, "Report pass counts.") == set(tests)
    assert rc._record_omissions(paths, "Show test cases.") == set()
    assert rc._record_omissions(paths, "Include e2e/user-flow.ts.") == set(tests[1:])
    assert rc._record_omissions(tests, "Report pass counts.") == set()


def test_equal_attachments_keep_provenance_and_use_one_copy_per_turn(tmp_path):
    from autodispatch.record_apply import _turn_manifest_hashes
    import os

    text = "pytest\n12 passed\n"
    a, b = tmp_path / "A.log", tmp_path / "B.log"
    a.write_bytes(text.encode())
    b.write_bytes(text.encode("utf-16"))
    sources = rc.load_sources([str(a), str(b), str(a)])
    assert len(sources) == 2
    ctx, task = context(tmp_path)
    msg = tmp_path / "message"
    msg.write_text(rc.stage_sources(ctx, task, sources), encoding="utf-8")
    hashes = _turn_manifest_hashes({"message_path": str(msg)})
    for p in (a,b):
        info = hashes[os.path.normcase(str(p.resolve()))]
        assert info["source_sha256"] == sha256_bytes(p.read_bytes())
        assert info["sha256"] == sha256_bytes(text.encode())
    copies = list(Path(task["shared_dir"]).rglob("*.txt"))
    assert len(copies) == 1 and copies[0].read_bytes() == text.encode()
    assert "shared snapshot path only once" in msg.read_text(encoding="utf-8")


@pytest.mark.parametrize("mode", ["untracked", "intent", "staged", "changed", "stale"])
def test_new_attached_doc_is_referenced_once_but_real_hunks_are_retained(tmp_path, mode):
    from autodispatch.gitops import git
    git(["init"], tmp_path)
    doc = tmp_path / "README.md"
    if mode == "changed":
        doc.write_bytes(b"old body\n")
        git(["add", "README.md"], tmp_path)
    git(["commit", "--allow-empty", "-m", "base"], tmp_path, identity=True)
    doc.write_bytes(b"NEW_BODY\n")
    if mode in {"intent", "staged"}:
        git(["add", *(["-N"] if mode == "intent" else []), "README.md"], tmp_path)
    sources = rc.load_sources([str(doc)])
    if mode == "stale":
        doc.write_bytes(b"NEW_BODY changed\n")
    data = rc.build_git_diff_source(tmp_path, attachments=sources)["data"]
    assert b"README.md" in data
    if mode in {"changed", "stale"}:
        assert b"NEW_BODY" in data
        if mode == "changed":
            assert b"-old body" in data
    else:
        assert b"NEW_BODY" not in data and sources[0]["source_sha256"].encode() in data
    explicit = rc.build_git_diff_source(tmp_path, attachments=sources, diff_paths=["**"])["data"]
    assert b"NEW_BODY" in explicit


def test_automatic_new_source_can_use_its_own_attachment_only_when_identical(tmp_path, monkeypatch):
    root = tmp_path / "project"
    root.mkdir()
    app = root / "main.js"
    app.write_bytes(b"const body = 'NEW_APP';\n" + b"// test\n" * 100)
    log = tmp_path / "check.log"
    log.write_bytes(b"3 passed\n")
    sources = rc.load_sources([str(log), str(app)])
    monkeypatch.setattr(rc.gitops, "repo_identity", lambda repo: (str(root), None))
    monkeypatch.setattr(rc.gitops, "status_entries", lambda repo: [("??", app.name)])

    def snapshot(request="Write usage", attachments=sources, **opts):
        return rc.build_git_diff_source(root, record_request=request, attachments=attachments,
                                        diff_summary=True, **opts)["data"]

    auto = snapshot()
    assert b"NEW_APP" not in auto and b"## Untracked Text Files" not in auto
    assert b"main.js" in auto and sources[1]["source_sha256"].encode() in auto
    assert sources[1]["data"] == app.read_bytes()
    for explicit in (snapshot("Explain main.js"), snapshot("Include full diff"),
                     snapshot(diff_paths=["main.js"]), snapshot(diff_paths=["**"]),
                     snapshot(attachments=sources[1:])):
        assert b"NEW_APP" in explicit
    app.write_bytes(app.read_bytes() + b"// later\n")
    assert b"// later" in snapshot()
    assert b"// later" not in sources[1]["data"]


@pytest.mark.parametrize("state", ["untracked", "intent", "staged", "mixed", "changed", "unborn"])
def test_source_log_inside_aggregate_is_referenced_only_when_complete(tmp_path, state):
    git = rc.gitops.git
    git(["init"], tmp_path)
    log = tmp_path / "ui.log"
    if state == "changed":
        log.write_bytes(b"original\n")
        git(["add", "ui.log"], tmp_path)
    if state != "unborn":
        git(["commit", "--allow-empty", "-m", "base"], tmp_path, identity=True)
    (tmp_path / "app.js").write_bytes(b"// PRODUCT\n")
    log.write_bytes(b"CHECK_UI\r\n3 passed, 1 failed\r\n")
    if state in {"intent", "staged", "mixed", "unborn"}:
        git(["add", *(["-N"] if state == "intent" else []), log.name], tmp_path)
    if state == "mixed":
        log.write_bytes(b"CHECK_UI\n3 passed, 1 failed\nEXTRA_FAILURE\n")
    aggregate = tmp_path / "report.log"
    aggregate.write_bytes(("pytest\nCHECK_UI\n3 passed, 1 failed\n" +
                           ("EXTRA_FAILURE\n" if state == "mixed" else "") + "exit 1\n").encode("utf-16"))
    sources = rc.load_sources([str(aggregate)])
    assert rc.has_verification_log(sources)

    def snapshot(msg="Report the outcome", **flags):
        return rc.build_git_diff_source(tmp_path, attachments=sources, record_request=msg, **flags)["data"]

    data = snapshot()
    assert b"PRODUCT" in data and b"ui.log" in data
    if state == "changed":
        assert b"-original" in data and b"+CHECK_UI" in data
        return
    assert b"CHECK_UI" not in data and sha256_bytes(log.read_bytes()).encode() in data
    assert b"CHECK_UI\n3 passed, 1 failed\n" in sources[0]["data"]
    for text in ("Show ui.log.", "Include the full git diff.", "전체 본문", None):
        assert b"CHECK_UI" in snapshot(text)
    assert b"CHECK_UI" in snapshot(diff_paths=["**"])
    assert b"CHECK_UI" in snapshot(diff_excludes=["*.css"])
    assert b"CHECK_UI" not in snapshot(diff_stat_only=True)
    log.write_bytes(b"CHECK_UI\n3 passed, 1 failed\nNEW_ERROR\n")
    assert b"NEW_ERROR" in snapshot()


def test_aggregate_dedup_never_guesses_from_similar_or_fragmented_results(tmp_path):
    rc.gitops.git(["init"], tmp_path)
    folder = tmp_path / "tests"
    folder.mkdir()
    (tmp_path / "app.ts").write_bytes(b"PRODUCT\n")
    aggregate = tmp_path / "combined.log"
    aggregate.write_bytes(b"pytest\nFIRST\nSECOND\n2 passed\nexit 0\n")
    bodies = {
        "matching.log": b"FIRST\r\nSECOND\r\n2 passed\r\n",
        "matching.tap": b"FIRST\nSECOND\n2 passed",
        "matching.out": b"FIRST\nSECOND\n2 passed\n",
        "fragment.log": b"IRST\nSECOND\n2 passed\n",
        "truncated.log": b"FIRST\nSECOND\n2 pass",
        "whitespace.log": b"FIRST \nSECOND\n2 passed",
        "extra.log": b"FIRST\nSECOND\n2 passed\nfailed\n",
        "changed.log": b"FIRST\nSECOND\n3 passed",
        "common.log": b"exit 0\n",
        "readme.md": b"FIRST\nSECOND\n2 passed\n",
    }
    for name, value in bodies.items():
        (folder / name).write_bytes(value)
    sources = rc.load_sources([str(aggregate)])
    data = rc.build_git_diff_source(tmp_path, record_request="results", attachments=sources)["data"]
    for name, value in bodies.items():
        header = f"### New File: tests/{name} ".encode()
        assert (header not in data) == name.startswith("matching."), name
        if name.startswith("matching."):
            assert sha256_bytes(value).encode() in data
    # Separate evidence files cannot jointly imply a complete run.
    other = tmp_path / "extra.log"
    aggregate.write_bytes(b"pytest\nFIRST\n")
    other.write_bytes(b"SECOND\n2 passed\n")
    sources = rc.load_sources([str(aggregate), str(other)])
    data = rc.build_git_diff_source(tmp_path, record_request="results", attachments=sources)["data"]
    assert b"### New File: tests/matching.log " in data


def test_record_selection_reuses_one_observed_attachment_and_never_drops_unverified_sources(tmp_path, monkeypatch):
    rc.gitops.git(["init"], tmp_path)
    for path, body in {"app.js": b"PRODUCT", "test_it.py": b"CASES", "theme.css": b"STYLE",
                       "raw.log": b"RUN\n2 failed\n", "note.txt": b"section\nbody\n"}.items():
        (tmp_path / path).write_bytes(body)
    memo = tmp_path / "notes.md"
    memo.write_bytes(b"Section\nRUN\n2 failed\n")
    log = tmp_path / "evidence.log"
    log.write_bytes(b"pytest\nRUN\n2 failed\nsection\nbody\n")
    sources = rc.load_sources([str(memo), str(log)])

    def snapshot(files):
        return rc.build_git_diff_source(tmp_path, record_request="Report results", attachments=files)["data"]

    for files in ([], sources[:1]):
        data = snapshot(files)
        assert all(fragment in data for fragment in (b"PRODUCT", b"STYLE", b"CASES", b"### New File: raw.log"))
    checks = []
    detect = rc._has_observed_result

    def inspect(text):
        checks.append(text)
        return detect(text)

    monkeypatch.setattr(rc, "_has_observed_result", inspect)
    data = snapshot(sources)
    assert checks.count(sources[1]["data"].decode()) == 1
    assert b"PRODUCT" in data and b"STYLE" not in data and b"CASES" not in data
    assert b"### New File: note.txt" in data and b"### New File: raw.log" not in data
    assert b"in context-file 2" in data and b"2 failed" in sources[1]["data"]
    (tmp_path / "app.js").write_bytes(b"  \n")
    data = snapshot(sources)
    assert b"STYLE" in data and b"CASES" in data


def test_snapshots_preserve_selected_evidence_without_inlining_or_mutating_workspace(tmp_path):
    tmp_path = tmp_path / "작업 폴더"
    tmp_path.mkdir()
    workspace = tmp_path / "project"
    workspace.mkdir()
    log = workspace / "checks.txt"
    original = "command: unittest\nexit_code: 1\nFAILED: a real failure\n" + "detail\n" * 2000
    log.write_text(original, encoding="utf-8")
    sources = rc.load_sources([str(log), str(log.parent / "." / log.name)])
    assert len(sources) == 1
    log.write_text("later execution", encoding="utf-8")
    ctx, task = context(tmp_path)
    prompt = rc.stage_sources(ctx, task, sources)
    manifest_path = next(Path(task["shared_dir"]).rglob("manifest.json"))
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    copied = Path(manifest["files"][0]["path"])
    assert copied.read_text(encoding="utf-8") == original
    assert manifest["files"][0]["sha256"] == sha256_bytes(copied.read_bytes())
    assert original not in prompt and "FAILED: a real failure" not in prompt
    assert json.loads(prompt.splitlines()[-1]) == manifest and len(prompt) < 2500
    assert log.read_text(encoding="utf-8") == "later execution"
    assert set(workspace.iterdir()) == {log}
    # A second pass gets a separate snapshot, preserving the first evidence.
    rc.stage_sources(ctx, task, rc.load_sources([str(log)]))
    assert len(list(Path(task["shared_dir"]).rglob("manifest.json"))) == 2
    assert copied.read_text(encoding="utf-8") == original


@pytest.mark.parametrize("encoding,bom", [("utf-8", b""), ("utf-8", codecs.BOM_UTF8),
                                          ("utf-16-le", codecs.BOM_UTF16_LE)])
def test_windows_text_encoding_is_normalized_once(tmp_path, encoding, bom):
    path = tmp_path / "test-output.txt"
    text = "테스트: 12 passed\n"
    raw = bom + text.encode(encoding)
    path.write_bytes(raw)
    source = rc.load_sources([str(path)])[0]
    assert source["data"] == text.encode("utf-8")
    assert source["source_sha256"] == sha256_bytes(raw)


@pytest.mark.parametrize("name,data,code", [
    (".env", b"DO_NOT_READ", "CONTEXT_DENIED"),
    (".git/config", b"DO_NOT_READ", "CONTEXT_DENIED"),
    ("private.key", b"DO_NOT_READ", "CONTEXT_DENIED"),
    ("binary.txt", b"a\x00b", "CONTEXT_NOT_TEXT"),
    ("invalid.txt", b"\xff", "CONTEXT_NOT_TEXT"),
])
def test_invalid_or_protected_inputs_are_rejected(tmp_path, name, data, code):
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    with pytest.raises(AutoDispatchError) as err:
        rc.load_sources([str(path)])
    assert err.value.code == code


def test_bounds_and_missing_files_fail_without_truncation(tmp_path, monkeypatch):
    monkeypatch.setattr(rc, "MAX_FILE_BYTES", 16)
    monkeypatch.setattr(rc, "MAX_TOTAL_BYTES", 20)
    a, b = tmp_path / "a.txt", tmp_path / "b.txt"
    a.write_bytes(b"x" * 17)
    with pytest.raises(AutoDispatchError, match="exceeds"):
        rc.load_sources([str(a)])
    a.write_bytes(b"x" * 11)
    b.write_bytes(b"y" * 11)
    with pytest.raises(AutoDispatchError, match="exceed"):
        rc.load_sources([str(a), str(b)])
    with pytest.raises(AutoDispatchError) as err:
        rc.load_sources([str(tmp_path / "missing.txt")])
    assert err.value.code == "CONTEXT_READ_FAILED"
    with pytest.raises(AutoDispatchError) as err:
        rc.load_sources([str(tmp_path)])
    assert err.value.code == "CONTEXT_NOT_FILE"
    with pytest.raises(AutoDispatchError, match="at most"):
        rc.load_sources([str(a)] * (rc.MAX_FILES + 1))


def test_empty_handoff_has_no_side_effects_and_escape_is_refused(tmp_path):
    ctx, task = context(tmp_path)
    assert rc.stage_sources(ctx, task, []) == ""
    assert list(Path(task["shared_dir"]).iterdir()) == []
    path = tmp_path / "checks.txt"
    path.write_text("PASS", encoding="utf-8")
    task["shared_dir"] = str(tmp_path / "outside")
    with pytest.raises(AutoDispatchError) as err:
        rc.stage_sources(ctx, task, rc.load_sources([str(path)]))
    assert err.value.code == "CONTEXT_PATH_ESCAPE"
    assert not (tmp_path / "outside").exists()


def test_git_diff_source_captures_diff_and_new_text_while_excluding_secrets_and_binaries(tmp_path):
    from autodispatch import gitops

    repo = tmp_path / "repo"
    repo.mkdir()
    gitops.git(["init"], repo)
    (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    gitops.git(["add", "app.py"], repo)
    gitops.git(["commit", "-m", "initial"], repo, identity=True)

    clean_src = rc.build_git_diff_source(repo)
    assert clean_src["kind"] == "git_diff"
    assert "clean - no uncommitted" in clean_src["data"].decode("utf-8")

    (repo / "app.py").write_text("VALUE = 42\n", encoding="utf-8")
    (repo / "new_feature.py").write_text("def greet():\n    return 'hi'\n", encoding="utf-8")
    (repo / ".env").write_text("SECRET_TOKEN=must-not-leak\n", encoding="utf-8")
    (repo / "binary.dat").write_bytes(b"\x00\x01\x02binary")

    src = rc.build_git_diff_source(repo)
    rendered = src["data"].decode("utf-8")
    assert "VALUE = 42" in rendered
    assert "### New File: new_feature.py" in rendered
    assert "def greet():" in rendered
    assert "must-not-leak" not in rendered
    assert "- protected: .env" in rendered
    assert "- binary: binary.dat" in rendered


def test_git_diff_source_supports_exclude_include_and_stat_only_filters(tmp_path):
    from autodispatch import gitops

    repo = tmp_path / "repo"
    repo.mkdir()
    gitops.git(["init"], repo)
    (repo / "app.js").write_text("const v = 1;\n", encoding="utf-8")
    (repo / "styles.css").write_text("body { color: black; }\n", encoding="utf-8")
    (repo / "tests").mkdir()
    (repo / "tests" / "e2e.mjs").write_text("console.log('old');\n", encoding="utf-8")
    gitops.git(["add", "app.js", "styles.css", "tests/e2e.mjs"], repo)
    gitops.git(["commit", "-m", "initial"], repo, identity=True)

    (repo / "app.js").write_text("const v = 2;\n", encoding="utf-8")
    (repo / "styles.css").write_text("body { color: red; }\n", encoding="utf-8")
    (repo / "tests" / "e2e.mjs").write_text("console.log('new e2e body');\n", encoding="utf-8")
    (repo / "new_logic.js").write_text("export const ok = true;\n", encoding="utf-8")
    (repo / "extra.css").write_text(".box { margin: 0; }\n", encoding="utf-8")
    (repo / ".env").write_text("SECRET=never-expose\n", encoding="utf-8")

    # 1. --diff-exclude omits CSS and tests bodies while keeping Status/Diff Stat and excluded listing.
    excl = rc.build_git_diff_source(repo, diff_excludes=["*.css", "tests/**"])["data"].decode("utf-8")
    assert "const v = 2;" in excl
    assert "export const ok = true;" in excl
    assert "color: red" not in excl
    assert "new e2e body" not in excl
    assert ".box { margin: 0; }" not in excl
    assert "never-expose" not in excl
    assert "M styles.css" in excl and "M tests/e2e.mjs" in excl and "?? extra.css" in excl
    assert "- filtered: styles.css" in excl
    assert "- filtered: tests/e2e.mjs" in excl
    assert "- filtered: extra.css (" in excl
    assert "- protected: .env" in excl

    # 2. --diff-path keeps only matching paths' hunks/bodies.
    incl = rc.build_git_diff_source(repo, diff_paths=["app.js"])["data"].decode("utf-8")
    assert "const v = 2;" in incl
    assert "export const ok = true;" not in incl
    assert "color: red" not in incl
    assert "- filtered: new_logic.js (" in incl
    assert "- filtered: styles.css" in incl

    # 3. --diff-stat-only omits all hunks and untracked bodies while keeping Status/Diff Stat/sizes.
    stat_only = rc.build_git_diff_source(repo, diff_stat_only=True)["data"].decode("utf-8")
    assert "## Status" in stat_only and "## Diff Stat" in stat_only
    assert "## Unified Diff" not in stat_only and "## Untracked Text Files" not in stat_only
    assert "const v = 2;" not in stat_only and "export const ok = true;" not in stat_only
    assert "- stat-only: app.js" in stat_only
    assert "- stat-only: new_logic.js (" in stat_only
    assert "- protected: .env" in stat_only

    # 4. Invalid/conflicting filter combinations fail closed.
    with pytest.raises(AutoDispatchError) as err:
        rc.build_git_diff_source(repo, diff_paths=["app.js"], diff_stat_only=True)
    assert err.value.code == "BAD_CONTEXT_ARGS"
    for bad in ("", "../outside", "/abs/path"):
        with pytest.raises(AutoDispatchError) as err2:
            rc.build_git_diff_source(repo, diff_excludes=[bad])
        assert err2.value.code == "BAD_CONTEXT_ARGS"


def test_record_filter_respects_requested_detail_and_explicit_diff_selection(tmp_path):
    from autodispatch import gitops

    gitops.git(["init"], tmp_path)
    css = tmp_path / "theme.css"
    css.write_text("/* before */\n", encoding="utf-8")
    gitops.git(["add", "theme.css"], tmp_path)
    gitops.git(["commit", "-m", "base"], tmp_path, identity=True)
    css.write_text("/* STYLE_DETAIL */\n", encoding="utf-8")
    (tmp_path / "검색.spec.ts").write_text("/* CASE_DETAIL */\n", encoding="utf-8")
    (tmp_path / ".env").write_text("PRIVATE_DETAIL\n", encoding="utf-8")

    def snapshot(request="verified results", **kwargs):
        data = rc.build_git_diff_source(tmp_path, record_request=request, **kwargs)["data"].decode()
        assert "PRIVATE_DETAIL" not in data
        return data

    # Tests and styles are primary evidence when no other implementation changed.
    primary = snapshot()
    assert "STYLE_DETAIL" in primary and "CASE_DETAIL" in primary
    (tmp_path / "app.ts").write_text("/* PRODUCT_DETAIL */\n", encoding="utf-8")
    compact = snapshot()
    assert "PRODUCT_DETAIL" in compact and "## Diff Stat" in compact
    assert "- filtered: theme.css" in compact and "- filtered: 검색.spec.ts" in compact
    assert "STYLE_DETAIL" not in compact and "CASE_DETAIL" not in compact
    assert "STYLE_DETAIL" in snapshot("CSS를 설명해 줘")
    assert "CASE_DETAIL" in snapshot("테스트 케이스를 문서화")
    assert "CASE_DETAIL" in snapshot("테스트를 설명해 줘")
    assert "CASE_DETAIL" in snapshot("CSS와 테스트 변경을 모두 설명")
    primary_with_code = rc.build_git_diff_source(tmp_path)["data"].decode()
    assert snapshot("모든 파일의 본문을 확인해 줘") == primary_with_code
    assert snapshot("Include the full diff") == primary_with_code
    assert "CASE_DETAIL" in snapshot("Explain the tests")
    named = snapshot("Summarize 검색.spec.ts")
    assert "CASE_DETAIL" in named and "STYLE_DETAIL" not in named
    explicit = snapshot(diff_paths=["**"])
    assert "STYLE_DETAIL" in explicit and "CASE_DETAIL" in explicit
    assert "CASE_DETAIL" in snapshot(diff_excludes=["theme.css"])
    assert "PRODUCT_DETAIL" not in snapshot(diff_stat_only=True)


def test_verification_detection_ignores_empty_logs_and_unrelated_text(tmp_path):
    def detected(name, body):
        file = tmp_path / name
        file.write_text(body, encoding="utf-8")
        return rc.has_verification_log(rc.load_sources([str(file)]))

    assert not detected("final-verification.txt", " \n")
    assert not detected("latest.txt", "checkout instructions")
    assert not detected("notes.txt", "Please run the tests and check the layout later.")
    assert not detected("request.txt", "검증 요청. 테스트 파일을 작성할 것.")
    assert not detected("test-plan.txt", "Discuss planned implementation")
    assert not detected("final-verification.txt", "실행 결과 없음")
    assert not detected("source.txt", "if ok: pass")
    assert not detected("test.py", "# 2 passed")
    assert detected("results.out", "2 passed, 1 failed")
    assert detected("results.txt", "Command ended with exit 0")
    assert detected("실행.txt", "검증 결과 25건 통과")
    assert detected("run.log", "exit_code: 1")
    assert detected("results.tap", "not ok 2 - mismatch")
    assert detected("검증.log", "pytest -q\nOK")


@pytest.mark.parametrize("body", [
    "OK, 테스트는 나중에",
    "OK\n테스트는 나중에",
    "npm test 나중에 실행\nOK",
    "검증 성공 조건은 무엇인가요?",
    "테스트 실패 시 대응 방법을 정리",
    "테스트 통과",
    "3개 실패 케이스를 추가해 주세요",
    "25건 통과했나요?",
    "목표: 25건 통과",
    "통과: 3 이상",
    "Pass the config file to the parser",
    "FAILED tests should be listed later",
    "12 failed login attempts lock the account",
    "Should it finish with exit 0?",
    "exit code 1이면 어떻게 하나요?",
    "exit code 2 on invalid input",
    "cleanup || exit 1",
    "We need 10 passed, 0 failed",
    "make sure tests are ready\nOK",
    "예상 출력: 2 passed, 1 failed",
    "아직 0 passed",
    "Example: exit_code: 1",
    "예상 결과:\n2개 통과",
    "Expected output:\n$ pytest -q\n1 passed in 0.1s",
    "Sample output:\nok 1 - feature works",
])
def test_memos_and_questions_are_not_verification_logs(body):
    assert not rc.has_verification_log([{"source_path": "memo.txt", "data": body.encode()}])


@pytest.mark.parametrize("body", [
    "Ran 12 tests in 0.512s\n\nOK",
    "Ran 0 tests\nFAILED (failures=1)",
    "===== 1 failed, 24 passed in 3.21s =====",
    "\x1b[32m\x1b[1m25 passed\x1b[0m\x1b[32m in 3.21s\x1b[0m",
    "Tests:       1 failed, 2 passed, 3 total",
    "FAILED tests/test_app.py::test_save - AssertionError",
    "tests/test_app.py::test_save PASSED   [ 50%]",
    "PASS src/app.test.ts (5.1 s)",
    "FAIL src/app.test.ts",
    "ok  \texample.com/pkg\t0.012s",
    "--- FAIL: TestSave (0.00s)",
    "ok 1 - saves",
    "# pass 12\n# fail 0",
    "test result: ok. 5 passed; 0 failed",
    "Process exited with code 1",
    '{"command": "pytest", "exit_code": 0}',
    "pytest -q -> exit 0 (3.2s)",
    "$ python scripts/check.py\nexit 0",
    "command: npm test\nPASS",
    "python -m pytest\n테스트 통과",
    "통과: 25, 실패: 0",
    "25건 통과했습니다.",
    "나중에 추가 확인 예정\n2 passed in 0.1s",
    "exit 0",
    "Exit code 1",
    "Expected results:\n1 passed\n\nActual results:\n1 failed",
    "예상 출력:\n통과: 4\n실제 결과: 3건 통과",
    "ℹ tests 34\nℹ pass 34\nℹ fail 0",
])
def test_runner_output_is_a_verification_log_even_on_failure(body):
    assert rc.has_verification_log([{"source_path": "run.log", "data": body.encode()}])


@pytest.mark.parametrize("request_text,kept", [
    ("테스트별 검증 항목을 README에 표로 만들어줘", True),
    ("테스트 소스를 읽고 사례별로 정리", True),
    ("테스트 실행 흐름과 준비물을 설명해 줘", True),
    ("테스트 결과만 요약하고 테스트 코드의 구조도 설명", True),
    ("각 검증 항목을 정리", True),
    ("각 테스트의 결과를 정리", True),
    ("검증 결과를 항목별로 정리", True),
    ("테스트 결과와 시나리오를 적어줘", True),
    ("README에 테스트 섹션 추가", True),
    ("무엇을 확인하는지 설명", True),
    ("tests를 설명", True),
    ("테스트가 실패하는 조건을 설명", True),
    ("Add a table of what each test verifies", True),
    ("Add a Testing section", True),
    ("Summarize edge cases", True),
    ("Explain test reporting logic and show the fixtures", True),
    ("List what each of the 12 executed tests in this run verifies", True),
    ("Report test results per scenario", True),
    ("README 기능 설명을 갱신해줘", False),
    ("테스트 결과를 README에 반영", False),
    ("테스트 실행 결과만 요약해 주세요", False),
    ("Explain the test results only", False),
    ("검증 로그를 근거로 변경 사항을 기록하고 미검증 범위를 표시", False),
    ("테스트 25건 통과 사실을 기록", False),
    ("Update the latest notes from verified facts", False),
    ("Use the verification log; all tests passed", False),
    ("Record the test results and command output", False),
    ("After review/verification, keep test reporting accurate. Do not claim skipped tests ran. "
     "Include 12 reported tests in the last run.", False),
    ("Record the 8 completed tests in this run and the exit code.", False),
    ("Record 28 successful tests (24-suite rerun plus 4 independent checks). Distinguish test dependencies from "
     "the runtime and do not claim coverage beyond evidence.", False),
    ("Record the changes, actual verification and limitations with accurate author attribution.", False),
    ("Summarize the fix, final observed verification and honest limitations.", False),
    ("Report observed verification and caveats.", False),
    ("Explain actual verification.", True),
    ("Record observed verification and limitations per module.", True),
    ("Record observed verification and limitations. Explain each test.", True),
    ("Describe the fixtures for actual verification and limitations.", True),
    ("Show how you performed the actual verification and limitations.", True),
    ("Record actual verification and limitations. Include coverage and scenarios.", True),
    ("Describe the procedure for actual verification and limitations.", True),
    ("Report observed verification and limitations. Include the fixtures.", True),
    ("Report actual verification and limitations. List source code.", True),
    ("Record work, actual verification and limitations. Add steps for each check.", True),
    ("Report observed verification and limitations. 각 단계별 입력값도 기록", True),
    ("Record verification results and limitations. Do not invent verification, omit unsupported claims.", False),
    ("Use the verification log. Never fabricate verification.", False),
    ("Report actual verification and limitations. Don't make up verification.", False),
    ("검증 결과와 한계만 요약하세요. 검증 사실을 지어내지 마세요.", False),
    ("Do not invent verification.", False),
    ("Use the verification log. Do not invent verification methods.", True),
    ("Record verification results. Never fabricate verification. Explain each test.", True),
    ("Use the verification log. Do not invent verification. Describe fixtures.", True),
    ("검증 결과만 요약. 검증을 꾸며내지 마세요. 테스트 소스도 설명해 주세요.", True),
    ("Explain the coverage of each area", True),
    ("Explain coverage beyond the happy path", True),
    ("List test dependencies and setup logic", True),
    ("Explain test requirements", True),
    ("테스트 의존성 변경 사항", True),
    ("테스트 의존성과 시나리오를 설명", True),
    ("Report command names. Distinguish 12 suite tests from the separate browser checks.", False),
    ("Separate the 7 unit tests from manual results in the totals.", False),
    ("Distinguish each of the 12 suite tests from the separate browser checks.", True),
    ("Distinguish 12 suite tests from other checks and explain the test fixtures.", True),
    ("Explain the 12 suite tests and their inputs.", True),
    ("Distinguish 12 suite tests from other checks and list scenarios.", True),
])
def test_record_selects_test_bodies_for_explicit_detail(request_text, kept):
    paths = ["src/app.ts", "tests/app.test.ts", "theme.css"]
    omitted = rc._record_omissions(paths, request_text)
    assert ("tests/app.test.ts" not in omitted) is kept
    assert "theme.css" in omitted


@pytest.mark.parametrize("text", [
    "Claude가 검증을 담당했다.",
    "Claude가 확인을 담당했다.",
    "검증을 마친 뒤 클로드와 코덱스의 역할을 구분해 기록해 줘.",
    "테스트와 독립 검증은 담당자별로 구분하고, 확인하지 못한 범위는 밝혀 줘.",
    "코덱스가 검증했고 Claude가 테스트를 수행했다. 사용법을 자세히 적어 줘.",
    "verification",
    "independent verification",
    "After verification, explain the implementation in detail.",
    "Implementation by Claude followed by verification.",
    "Run the build followed by testing.",
    "Attribute implementation and implementation-owned verification to Claude, "
    "independent review/additional verification to Codex, and the proposal to Neon. "
    "Return the structured proposal for Codex verification and apply-record.",
    "Report tests run by Claude and verification by Codex.",
    "Claude ran the test suite. Summarize the test suite totals.",
    "검증을 담당한 사람과 테스트 통과 건수를 기록해 줘.",
    "테스트",
    "test",
    "Summarize verification results and limitations for each contributor.",
    "Use the test log and describe how to install the app.",
])
def test_role_and_summary_wording_does_not_select_source(text):
    paths = ["src/app.ts", "tests/app.test.ts", "tests/auth.test.ts", "theme.css"]
    assert rc._record_omissions(paths, text) == set(paths[1:])


@pytest.mark.parametrize("context", [
    "Claude가 테스트 코드를 작성했다. 결과만 요약해줘.",
    "Claude가 레이아웃을 점검했다. 검증 결과만 기록해줘.",
    "Claude가 반응형 화면을 점검했다. 검증 결과만 기록해줘.",
    "테스트 코드는 개발자가 작성했고 CSS는 리뷰어가 검토했습니다.",
    "구현 담당자가 테스트 케이스를 설계하고 반응형 레이아웃을 확인했음.",
    "Claude wrote the test code. Summarize the results only.",
    "The test code was written by the developer and the layout was checked independently.",
    "Codex inspected the responsive layout. Summarize the verification results only.",
    "The author added test cases and a reviewer checked the CSS.",
    "Implementation included CSS, test code and fixtures. Report totals only.",
    "Claude는 테스트 코드 작성, Codex는 CSS 검토. 결과만 기록해줘.",
    "테스트 코드와 CSS 점검 결과를 요약해줘.",
    "테스트 코드를 누가 작성했는지 알려 줘.",
    "CSS 담당자와 테스트 코드 작성자만 알려줘.",
    "Claude가 작성한 테스트 코드의 통과 여부만 기록.",
    "Report who wrote the test code. Record the results of the layout review.",
    "Record whether the CSS and test code passed.",
    "Document that the developer wrote test code and checked CSS.",
])
def test_attribution_does_not_expand_a_separate_request(context):
    paths = ["src/app.ts", "tests/a.test.ts", "tests/b.test.ts", "app.css", "print.scss"]
    tests, styles = set(paths[1:3]), set(paths[3:])
    for instruction, omitted in [
        ("", tests | styles), ("Show the CSS.", tests), ("테스트 코드를 자세히 설명해 줘.", styles),
        ("Explain both the test code and responsive layout.", set()),
        ("Include tests/a.test.ts.", styles | {paths[2]}), ("Show print.scss.", tests | {paths[3]}),
    ]:
        for text in (f"{context} {instruction}", f"{instruction} {context}"):
            assert rc._record_omissions(paths, text) == omitted, text


@pytest.mark.parametrize("text,keep", [
    ("Claude가 테스트 코드를 작성했으니 결과만 적어 줘.", set()),
    ("Claude가 레이아웃을 확인했고 테스트 코드만 보여줘.", {"tests/a.js"}),
    ("Claude wrote test code and checked CSS, show the layout.", {"theme.css"}),
    ("After reviewing the CSS, explain the test cases.", {"tests/a.js"}),
    ("테스트 코드", {"tests/a.js"}), ("CSS 레이아웃", {"theme.css"}),
    ("Test code and CSS", {"tests/a.js", "theme.css"}),
    ("왜 테스트가 실패했는지 설명해줘.", {"tests/a.js"}),
    ("Which test cases failed?", {"tests/a.js"}),
    ("Explain how the layout works.", {"theme.css"}),
    ("Document styles for high contrast.", {"theme.css"}),
    ("Describe CSS variables.", {"theme.css"}),
    ("Explain layout constraints and spacing.", {"theme.css"}),
    ("Verify CSS naming changes.", {"theme.css"}),
    ("Include the responsive design rationale.", {"theme.css"}),
    ("CSS의 주요 변경 내용을 설명해줘.", {"theme.css"}),
    ("레이아웃 구성 방식을 설명해줘.", {"theme.css"}),
    ("스타일시트 세부사항을 설명해줘.", {"theme.css"}),
    ("CSS가 어떻게 바뀌었는지 알려 줘.", {"theme.css"}),
    ("반응형 디자인 변경 요약", {"theme.css"}),
    ("스타일을 단계별로 분석해 주세요.", {"theme.css"}),
    ("반응형 레이아웃을 검토해 주세요.", {"theme.css"}),
    ("문서에 테스트 코드와 CSS를 모두 넣어주세요.", {"theme.css", "tests/a.js"}),
    ("Describe the layout and list test methods.", {"theme.css", "tests/a.js"}),
    ("CSS도 알려주세요.", {"theme.css"}),
    ("실제 CSS 파일을 포함시켜주세요.", {"theme.css"}),
    ("Test code and responsive design", {"theme.css", "tests/a.js"}),
    ("CSS 변경점", {"theme.css"}), ("테스트 코드 예시", {"tests/a.js"}),
    ("테스트 코드가 필요합니다.", {"tests/a.js"}),
    ("테스트 코드 작성자만 기록하고 CSS 추가해줘.", {"theme.css"}),
    ("CSS 설명과 테스트 코드 예시를 보여주세요.", {"tests/a.js", "theme.css"}),
    ("Include tests and explain the CSS layout.", {"tests/a.js", "theme.css"}),
    ("Explain the test code, including who wrote it.", {"tests/a.js"}),
    ("Show CSS and name the test code author.", {"theme.css"}),
    ("Do not describe the test code.", set()),
    ("테스트 코드와 CSS 본문은 불필요해.", set()),
])
def test_material_is_the_object_of_the_request(text, keep):
    paths = ["app.ts", "tests/a.js", "theme.css"]
    assert rc._record_omissions(paths, text) == set(paths[1:]) - keep


@pytest.mark.parametrize("detail", [
    "Include tests/ in the appendix.",
    r"Show tests\*.",
    "Describe the test code.",
    "Include the test cases and fixtures.",
    "Document verification steps.",
    "Explain why the test failed.",
    "Why did the tests fail?",
    "Describe how the tests work.",
    "Include details of the tests.",
    "Explain the test implementation.",
    "Show the verification results in detail.",
    "List assertions for every test.",
    "List each unit test.",
    "Break down results by test.",
    "Explain how to run tests.",
    "Explain which changes the tests cover.",
    "Document coverage.",
    "Show the test coverage.",
    "Show a per-test breakdown.",
    "테스트 코드도 함께 정리해 줘.",
    "검증 항목별로 결과를 나눠 줘.",
    "테스트가 왜 실패했는지 설명해 줘.",
    "테스트가 실패한 원인을 분석해 줘.",
    "테스트 설계와 구현을 정리해 줘.",
    "테스트도 문서화",
    "테스트도 README에 담아 줘.",
    "어떤 검증을 했는지 단계별로 설명해 줘.",
    "테스트의 준비 절차와 입력값을 포함해 줘.",
    "시나리오와 커버리지도 설명해 줘.",
])
def test_explicit_detail_survives_attribution_and_results(detail):
    paths = ["src/app.ts", "tests/app.test.ts", "tests/auth.test.ts", "theme.css"]
    summary = "Claude가 검증을 담당했다. Report verification results and limitations."
    for text in (detail, summary + " " + detail, detail + " " + summary):
        assert rc._record_omissions(paths, text) == {"theme.css"}


def test_explicit_request_for_every_file_body_preserves_styles_and_tests():
    paths = ["src/app.ts", "tests/app.test.ts", "theme.css"]
    for message in ("Provide the full git diff including all file bodies", "전체 Git diff를 첨부"):
        assert not rc._record_omissions(paths, message)


@pytest.mark.parametrize("extension", ["cjs", "mjs", "cts", "mts"])
def test_module_tests_follow_the_same_evidence_rules_as_plain_js(tmp_path, extension):
    rc.gitops.git(["init"], tmp_path)
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / f"browser.{extension}").write_bytes(b"// BROWSER_BODY\n")
    (tmp_path / f"cart.test.{extension}").write_bytes(b"// CART_BODY\n")
    (tmp_path / "ui.css").write_bytes(b"/* STYLE_BODY */\n")

    def evidence(request):
        return rc.build_git_diff_source(tmp_path, record_request=request)["data"]

    summary = "Summarize the attached verification log."
    only_tests = evidence(summary)
    assert all(b in only_tests for b in (b"BROWSER_BODY", b"CART_BODY", b"STYLE_BODY"))
    (tmp_path / f"cart.{extension}").write_bytes(b"// PRODUCT_BODY\n")
    small = evidence(summary)
    # Outcome summaries and an explicit request for details can use the same log.
    for scope in ("검증 결과와 한계", "verification results and limitations"):
        assert evidence(scope) == small
        requested = evidence(f"{scope}. Explain each test in detail.")
        assert b"BROWSER_BODY" in requested and b"CART_BODY" in requested
        assert b"STYLE_BODY" not in requested
    assert b"PRODUCT_BODY" in small
    assert not any(b in small for b in (b"BROWSER_BODY", b"CART_BODY", b"STYLE_BODY"))
    detail = evidence("Explain the test cases")
    assert b"BROWSER_BODY" in detail and b"CART_BODY" in detail and b"STYLE_BODY" not in detail
    named = evidence(f"Document browser.{extension}")
    assert b"BROWSER_BODY" in named and b"CART_BODY" not in named


def test_naming_one_secondary_file_does_not_request_its_entire_category(tmp_path):
    rc.gitops.git(["init"], tmp_path)
    for name, body in {
        "app.ts": "PRODUCT_BODY", "ui.css": "UI_BODY", "print-ui.css": "PRINT_BODY",
        "tests/cart.test.ts": "CART_BODY", "tests/검색.spec.ts": "SEARCH_BODY",
    }.items():
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(body + "\n", encoding="utf-8")

    def bodies(request):
        snapshot = rc.build_git_diff_source(tmp_path, record_request=request)["data"]
        assert b"PRODUCT_BODY" in snapshot
        return {key for key in ("CART", "SEARCH", "UI", "PRINT") if f"{key}_BODY".encode() in snapshot}

    assert bodies("Summarize cart.test.ts and ui.css.") == {"CART", "UI"}
    assert bodies(r"Include tests\cart.test.ts with verification results.") == {"CART"}
    assert bodies("첨부한 검증 결과와 ./tests/검색.spec.ts를 요약") == {"SEARCH"}
    assert bodies("독립 검증은 Codex 담당. tests/cart.test.ts만 포함") == {"CART"}
    assert bodies("After verification, include tests/ and ui.css.") == {"CART", "SEARCH", "UI"}
    assert bodies("Explain all tests, including cart.test.ts.") == {"CART", "SEARCH"}
    assert bodies("Describe print-ui.css.") == {"PRINT"}
    assert bodies("Describe the layout, including print-ui.css.") == {"UI", "PRINT"}
    assert bodies("Include the full git diff, especially ui.css.") == {"CART", "SEARCH", "UI", "PRINT"}


@pytest.mark.parametrize("tracked", [True, False])
def test_auto_summary_uses_the_same_implementation_bytes_it_checked(tmp_path, monkeypatch, tracked):
    from autodispatch import gitops

    gitops.git(["init"], tmp_path)
    (tmp_path / "base.md").write_bytes(b"base\n")
    gitops.git(["add", "base.md"], tmp_path)
    gitops.git(["commit", "-m", "base"], tmp_path, identity=True)
    (tmp_path / "app.py").write_bytes(b"print('original')\n")
    (tmp_path / "ui.css").write_bytes(b".data{color:blue}\n")
    if tracked:
        gitops.git(["add", "-N", "app.py", "ui.css"], tmp_path)

    reads = []
    diff, load = gitops.diff_for_paths, rc._read_untracked_text

    def changed_after_read(*args, **kwargs):
        result = (diff if tracked else load)(*args, **kwargs)
        if not kwargs.get("stats"):
            reads.append(args[1])
            (tmp_path / "app.py").write_bytes(b"")
        return result

    if tracked:
        monkeypatch.setattr(gitops, "diff_for_paths", changed_after_read)
    else:
        monkeypatch.setattr(rc, "_read_untracked_text", changed_after_read)
    data = rc.build_git_diff_source(tmp_path, record_request="검증 결과 요약")["data"]
    assert b"original" in data and b"color:blue" not in data
    assert len(reads) == 1


def test_scoped_summary_keeps_explicit_style_and_reads_product_only_once(tmp_path, monkeypatch):
    git = rc.gitops.git
    git(["init"], tmp_path)
    git(["commit", "--allow-empty", "-m", "base"], tmp_path, identity=True)
    (tmp_path / "widget.js").write_bytes(b"const initial = 1;\n")
    (tmp_path / "style.css").write_bytes(b".box{color:blue}\n")
    git(["add", "."], tmp_path)
    log = tmp_path / "checks.log"
    log.write_bytes(b"2 passed\n")
    reader = rc.gitops.diff_for_paths
    reads = []

    def capture(*args, **kwargs):
        data = reader(*args, **kwargs)
        if not kwargs.get("stats"):
            reads.extend(args[1])
        return data

    monkeypatch.setattr(rc.gitops, "diff_for_paths", capture)
    data = rc.build_git_diff_source(
        tmp_path, record_request="Summarize results", attachments=rc.load_sources([str(log)]),
        diff_paths=["**", "style.css"], diff_summary=True,
    )["data"]
    assert b"color:blue" in data and b"initial" in data
    assert sorted(reads) == ["style.css", "widget.js"]


def _without_body(state, root, git):
    """Put app.py into a state that Git lists as changed."""
    app = root / "app.py"
    if state in ("mode", "rename", "deleted", "blank-lines", "tracked-binary", "modified"):
        app.write_bytes(b"\x00old" if state == "tracked-binary" else b"print(77)\n")
        git(["add", "app.py"], root)
        git(["commit", "-m", "app"], root, identity=True)
    if state == "intent-deleted":
        app.write_bytes(b"print(77)\n")
        git(["add", "-N", "app.py"], root)
        app.unlink()
    elif state == "staged-deleted":
        app.write_bytes(b"print(77)\n")
        git(["add", "app.py"], root)
        app.unlink()
    elif state == "intent-empty":
        app.touch()
        git(["add", "-N", "app.py"], root)
    elif state == "untracked-empty":
        app.write_bytes(b" \r\n")
    elif state == "untracked-binary":
        app.write_bytes(b"\x00\x01")
    elif state == "tracked-binary":
        app.write_bytes(b"\x00new")
    elif state == "mode":
        git(["update-index", "--chmod=+x", "app.py"], root)
        git(["config", "core.fileMode", "false"], root)
    elif state == "rename":
        git(["mv", "app.py", "renamed.py"], root)
    elif state == "blank-lines":
        app.write_bytes(b"print(77)\n\n\n")
    elif state == "deleted":
        app.unlink()
    elif state == "modified":
        app.write_bytes(b"print(78)\n")
    elif state == "intent":
        app.write_bytes(b"print(77)\n")
        git(["add", "-N", "app.py"], root)
    elif state == "untracked":
        app.write_bytes(b"print(77)\n")


_NEW_FILE_STATES = [("intent-deleted", False), ("staged-deleted", False), ("intent-empty", False),
                    ("untracked-empty", False), ("untracked-binary", False), ("intent", True), ("untracked", True)]
_COMMITTED_STATES = [("tracked-binary", False), ("mode", False), ("rename", False), ("blank-lines", False),
                     ("modified", True), ("deleted", True)]


@pytest.mark.parametrize("state,compact,unborn", [
    *((s, c, False) for s, c in _NEW_FILE_STATES + _COMMITTED_STATES), *((s, c, True) for s, c in _NEW_FILE_STATES),
])
def test_listed_code_without_a_body_never_hides_real_evidence(tmp_path, state, compact, unborn):
    from autodispatch import gitops

    gitops.git(["init"], tmp_path)
    if not unborn:
        (tmp_path / "notes.md").write_text("base\n", encoding="utf-8")
        gitops.git(["add", "-A"], tmp_path)
        gitops.git(["commit", "-m", "base"], tmp_path, identity=True)
    _without_body(state, tmp_path, gitops.git)
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "case.py").write_bytes(b"print('CASE_BODY')\n")
    (tmp_path / "ui.css").write_bytes(b".data{color:blue} /* STYLE_BODY */\n")
    gitops.git(["add", "-N", "tests/case.py", "ui.css"], tmp_path)

    data = rc.build_git_diff_source(tmp_path, record_request="변경 사항과 검증 결과를 기록")["data"].decode("utf-8")
    assert ("CASE_BODY" not in data) is compact and ("STYLE_BODY" not in data) is compact
    assert ("automatic record summary" in data) is compact
    if compact:
        assert "print(7" in data  # the implementation that justified the trimming is really there
    # Real code next to the empty entry still allows the smaller snapshot.
    (tmp_path / "other.py").write_bytes(b"print('OTHER_BODY')\n")
    data = rc.build_git_diff_source(tmp_path, record_request="변경 사항과 검증 결과를 기록")["data"].decode("utf-8")
    assert "OTHER_BODY" in data and "CASE_BODY" not in data and "STYLE_BODY" not in data


def test_git_diff_source_treats_bracket_filenames_literally(tmp_path):
    from autodispatch import gitops

    repo = tmp_path / "repo"
    repo.mkdir()
    gitops.git(["init"], repo)
    route = repo / "[id].ts"
    sibling = repo / "i.ts"
    route.write_bytes(b"old route\n")
    sibling.write_bytes(b"old sibling\n")
    gitops.git(["add", "--all"], repo)

    # Works on unborn HEAD (staged files only) without glob expansion.
    unborn = rc.build_git_diff_source(repo, diff_paths=["[id].ts"])["data"].decode("utf-8")
    assert "old route" in unborn
    assert "old sibling" not in unborn
    assert "- filtered: i.ts" in unborn

    gitops.git(["commit", "-m", "routes"], repo, identity=True)
    route.write_bytes(b"ROUTE_CHANGE\n")
    sibling.write_bytes(b"UNRELATED_CHANGE\n")
    rendered = rc.build_git_diff_source(repo, diff_paths=["[id].ts"])["data"].decode("utf-8")
    assert "ROUTE_CHANGE" in rendered
    assert "UNRELATED_CHANGE" not in rendered
    assert "- filtered: i.ts" in rendered


def test_git_diff_source_skips_untracked_large_binary_but_rejects_large_text(tmp_path):
    from autodispatch import gitops

    repo = tmp_path / "repo"
    repo.mkdir()
    gitops.git(["init"], repo)
    (repo / "app.py").write_bytes(b"VALUE = 1\n")
    gitops.git(["add", "app.py"], repo)
    gitops.git(["commit", "-m", "init"], repo, identity=True)

    (repo / "app.py").write_bytes(b"VALUE = 2\n")
    (repo / "image.bin").write_bytes(bytes(rc.MAX_FILE_BYTES + 1))
    (repo / "utf16_nul.bin").write_bytes(b"\xff\xfe" + b"\x00" * (rc.MAX_FILE_BYTES + 10))
    data = rc.build_git_diff_source(repo)["data"]
    assert b"VALUE = 2" in data and b"\x00" not in data
    assert b"- binary: image.bin" in data
    assert b"- binary: utf16_nul.bin" in data

    # Valid untracked text exceeding MAX_FILE_BYTES still fails closed.
    (repo / "huge.txt").write_bytes(b"a" * (rc.MAX_FILE_BYTES + 1))
    with pytest.raises(AutoDispatchError) as err:
        rc.build_git_diff_source(repo)
    assert err.value.code == "CONTEXT_TOO_LARGE"


def test_credential_files_are_excluded_from_context_and_git_diff(tmp_path):
    from autodispatch import gitops

    repo = tmp_path / "repo"
    repo.mkdir()
    gitops.git(["init"], repo)
    (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    gitops.git(["add", "app.py"], repo)
    gitops.git(["commit", "-m", "init"], repo, identity=True)

    secret_files = [
        ("credentials.json", '{"client_secret":"' + "SUPER_SECRET_CRED" + '"}\n'),
        ("config/secrets.json", '{"token":"SUPER_SECRET_JSON"}\n'),
        (".npmrc", "//registry.npmjs.org/:_authToken=SUPER_SECRET_NPM\n"),
        ("sub/.pypirc", "password = " + "SUPER_SECRET_PYPI\n"),
    ]
    for rel, content in secret_files:
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        with pytest.raises(AutoDispatchError) as err:
            rc.load_sources([str(p)])
        assert err.value.code == "CONTEXT_DENIED", rel

    (repo / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    rendered = rc.build_git_diff_source(repo)["data"].decode("utf-8")
    assert "VALUE = 2" in rendered
    assert "SUPER_SECRET_" not in rendered
    for rel, _ in secret_files:
        assert f"- protected: {rel}" in rendered


@pytest.mark.parametrize("unborn", [True, False])
def test_diff_batches_preserve_filters_and_one_summary(tmp_path, monkeypatch, unborn):
    from autodispatch import gitops

    gitops.git(["init"], tmp_path)
    names = ["한글 [id].ts", "한글 i.ts", "keep me.ts", "other.ts"]
    for index, name in enumerate(names):
        (tmp_path / name).write_bytes(f"OLD_{index}\n".encode())
    gitops.git(["add", "--all"], tmp_path)
    if not unborn:
        gitops.git(["commit", "-m", "initial"], tmp_path, identity=True)
    for index, name in enumerate(names):
        (tmp_path / name).write_bytes(f"NEW_{index}\n".encode())
    (tmp_path / "credentials.json").write_bytes(b"PRIVATE_BODY\n")
    gitops.git(["add", "-f", "credentials.json"], tmp_path)
    monkeypatch.setattr(gitops, "_DIFF_PATH_BUDGET", 10)
    selected = rc.build_git_diff_source(tmp_path, diff_paths=[names[0], names[2]])["data"]
    assert b"NEW_0" in selected and b"NEW_2" in selected
    assert b"NEW_1" not in selected and b"NEW_3" not in selected and b"PRIVATE_BODY" not in selected
    assert selected.count(b"4 files changed") == 1
    stat = rc.build_git_diff_source(tmp_path, diff_stat_only=True)["data"]
    assert b"4 files changed" in stat and b"NEW_" not in stat and b"OLD_" not in stat


def test_oversize_text_prefix_does_not_hide_late_binary_marker(tmp_path):
    f = tmp_path / "data"
    for marker in (b"\0", b"\xff", b"\xe2\x82"):
        f.write_bytes(b"x" * (rc.MAX_FILE_BYTES + 65539) + marker)
        assert rc._read_untracked_text(f, "data") is None
    f.write_bytes(b"x" * (rc.MAX_FILE_BYTES + 65539))
    with pytest.raises(AutoDispatchError) as err:
        rc._read_untracked_text(f, "data")
    assert err.value.code == "CONTEXT_TOO_LARGE"


def test_git_command_size_error_is_not_a_missing_executable(tmp_path, monkeypatch):
    import errno
    from autodispatch import gitops

    def too_long(*args, **kwargs):
        raise OSError(errno.E2BIG, "command too long")

    monkeypatch.setattr(gitops.subprocess, "run", too_long)
    with pytest.raises(AutoDispatchError) as err:
        gitops.git(["status"], tmp_path)
    assert err.value.code == "GIT_ARGS_TOO_LONG"


@pytest.mark.parametrize("to_dir", [True, False])
@pytest.mark.parametrize("name", ["route", "한글 [id]"])
def test_diff_file_directory_transition_keeps_protected_and_excluded_children_out(tmp_path, to_dir, name):
    from autodispatch import gitops

    gitops.git(["init"], tmp_path)
    target = tmp_path / "src" / name
    target.parent.mkdir()
    for i, directory in enumerate([not to_dir, to_dir]):
        if directory:
            if i:
                target.unlink()
            target.mkdir()
            (target / "credentials.json").write_bytes(b"PRIVATE_BODY\n")
            (target / "public.md").write_bytes(b"PUBLIC_BODY\n")
        else:
            if i:
                (target / "credentials.json").unlink()
                (target / "public.md").unlink()
                target.rmdir()
            target.write_bytes(b"FILE_BODY\n")
        gitops.git(["add", "--all"], tmp_path)
        if not i:
            gitops.git(["commit", "-m", "base"], tmp_path, identity=True)

    full = rc.build_git_diff_source(tmp_path)["data"]
    assert b"PRIVATE_BODY" not in full
    assert full.count(b"FILE_BODY") == full.count(b"PUBLIC_BODY") == 1
    filtered = rc.build_git_diff_source(tmp_path, diff_excludes=[f"src/{name}/public.md"])["data"]
    assert b"FILE_BODY" in filtered and b"PUBLIC_BODY" not in filtered and b"PRIVATE_BODY" not in filtered
    stat = rc.build_git_diff_source(tmp_path, diff_stat_only=True)["data"]
    assert b"credentials.json" not in stat.split(b"## Diff Stat")[1].split(b"## Excluded Paths")[0]


@pytest.mark.parametrize("text", [
    "Report responsive/enlarged-text and keyboard checks. Distinguish CSS font enlargement from browser zoom.",
    "Describe CSS text scaling vs page zoom. Include responsive check results.",
    "Summarize responsive layout checks and timing.",
    "Report CSS and testing outcomes.",
    "Summarize the responsive, layout and keyboard checks.",
    "Describe layout validation and responsive measurements.",
    "Record CSS and test verification results, commands and gaps.",
    "확대는 CSS 방식이라고 기록해줘.",
    "Report layout verification and keyboard checks. Include CSS zoom measurements.",
    "Record the responsive design review results.",
    "반응형/키보드 점검을 기록해 줘. CSS 글자 확대와 브라우저 확대를 구분해서 설명.",
    "레이아웃 점검과 키보드 검증을 요약해 줘.",
])
def test_verification_method_is_not_a_request_for_style_source(text):
    paths = ["app.js", "theme.css", "tests/a.js"]
    assert rc._record_omissions(paths, text) == set(paths[1:])
    assert rc._record_omissions(paths, text + " Explain the CSS rules.") == {"tests/a.js"}
    assert rc._record_omissions(paths, text + " 테스트 코드도 보여줘.") == {"theme.css"}


@pytest.mark.parametrize("mode", ["untracked", "staged", "mixed", "tracked"])
def test_scoped_summary_keeps_proof_and_never_uses_an_excluded_product(tmp_path, mode):
    git = lambda args, **kw: rc.gitops.git(args, tmp_path, **kw)
    git(["init"])
    files = {"src/ok.ts": "PRODUCT", "lib/other.ts": "OUT_OF_SCOPE", "a.css": "STYLE_BODY",
             "tests/a.test.ts": "TEST_BODY", "tests/b.test.ts": "OTHER_TEST"}
    if mode == "tracked":
        for rel in files:
            p = tmp_path / rel
            p.parent.mkdir(exist_ok=True)
            p.write_bytes(b"old\n")
        git(["add", "."])
    if mode != "staged":
        git(["commit", "--allow-empty", "-m", "base"], identity=True)
    for rel, data in files.items():
        p = tmp_path / rel
        p.parent.mkdir(exist_ok=True)
        p.write_bytes((data + "\n").encode())
    if mode == "mixed":
        git(["add", "--", "src", "lib", "tests/a.test.ts"])
    elif mode == "staged":
        git(["add", "."])
    log = tmp_path / "run.log"
    log.write_bytes(b"pytest\n2 passed\n")
    sources = rc.load_sources([str(log)])
    globs = ["src/**", "*.css", "tests/**"]

    def bodies(paths=globs, excludes=None, request="Report verification results.", **kw):
        data = rc.build_git_diff_source(
            tmp_path, diff_summary=True, diff_paths=paths, diff_excludes=excludes, record_request=request,
            attachments=kw.get("logs", sources),
        )["data"].decode()
        assert all(name in data for name in files)
        return {value for value in files.values() if value in data}

    all_scoped = set(files.values()) - {"OUT_OF_SCOPE"}
    secondary = all_scoped - {"PRODUCT"}
    assert bodies() == {"PRODUCT"}
    assert bodies(["**"], ["lib/**"]) == {"PRODUCT"}
    assert bodies(["**"], ["lib/**", "src/**"]) == secondary
    assert bodies(["tests/**", "*.css"]) == secondary
    assert bodies(globs + ["tests/a.test.ts"]) == {"PRODUCT", "TEST_BODY"}
    assert bodies(globs + ["a.css"], ["tests/**"]) == {"PRODUCT", "STYLE_BODY"}
    assert bodies(request="Document responsive layout changes.") == {"PRODUCT", "STYLE_BODY"}
    assert bodies(request="Explain test cases.") == all_scoped - {"STYLE_BODY"}
    assert bodies(request="Full diff.") == all_scoped
    assert bodies(logs=[]) == all_scoped
    log.write_bytes(b"Plan: 2 tests pending\n")
    assert bodies(logs=rc.load_sources([str(log)])) == all_scoped
    manual = rc.build_git_diff_source(tmp_path, diff_paths=globs, record_request="Results.", attachments=sources)
    assert {v for v in files.values() if v.encode() in manual["data"]} == all_scoped


def test_summary_only_skips_untracked_scratch_bound_to_actual_evidence(tmp_path):
    rc.gitops.git(["init"], tmp_path)
    scratch = tmp_path / ".nexus-captures-run_1"
    scratch.mkdir()
    (scratch / "tracked.md").write_bytes(b"tracked material\n")
    rc.gitops.git(["add", "."], tmp_path)
    log = scratch / "verified.log"
    log.write_bytes(b"pytest\n3 passed\n")
    (scratch / "draft.txt").write_bytes(b"repeated instruction\n")
    (scratch / "check.js").write_bytes(b"temporary program\n")
    (tmp_path / "theme.css").write_bytes(b"STYLE_TEXT\n")
    for rel in (".nexus-captures-other", "src/.nexus-captures-run_1", ".nexus-captures-"):
        folder = tmp_path / rel
        folder.mkdir(parents=True)
        (folder / "notes.md").write_bytes(b"unrelated notes\n")

    def snapshot(request="Describe verified changes.", evidence=log, **kw):
        return rc.build_git_diff_source(tmp_path, record_request=request,
                                        attachments=rc.load_sources([str(evidence)]), **kw)["data"]

    small = snapshot()
    assert small.count(b"unrelated notes") == 3 and b"tracked material" in small
    assert b"repeated instruction" not in small and b"temporary program" not in small
    assert b"STYLE_TEXT" in small  # The scratch script cannot justify trimming the primary stylesheet.
    assert b"draft.txt" not in small and b"scratch" in small
    assert b"repeated instruction" in snapshot("Include the full diff.")
    assert b"repeated instruction" not in snapshot("Do not include the full diff.")
    assert b"repeated instruction" in snapshot("Include .nexus-captures-run_1/draft.txt.")
    assert b"repeated instruction" in snapshot(diff_paths=["**"])
    assert b"repeated instruction" in snapshot(diff_paths=["**", ".nexus-captures-run_1/draft.txt"], diff_summary=True)
    assert b"repeated instruction" not in snapshot(diff_paths=["**"], diff_summary=True)
    other = tmp_path / "other.log"
    other.write_bytes(log.read_bytes())
    assert b"repeated instruction" in snapshot(evidence=other)
    log.write_bytes(b"Results pending\n")
    assert b"repeated instruction" in snapshot()


def test_scoped_summary_ignores_oversized_text_outside_scope(tmp_path, monkeypatch):
    rc.gitops.git(["init"], tmp_path)
    (tmp_path / "app.js").write_bytes(b"PRODUCT\n")
    (tmp_path / "app.css").write_bytes(b"STYLE_BODY\n")
    (tmp_path / "large.log").write_bytes(b"x" * 8192)
    log = tmp_path / "ok.log"
    log.write_bytes(b"pytest\n3 passed\n")
    monkeypatch.setattr(rc, "MAX_FILE_BYTES", 4096)
    data = rc.build_git_diff_source(tmp_path, diff_excludes=["large.log"], diff_summary=True,
                                    record_request="Summarize.", attachments=rc.load_sources([str(log)]))["data"]
    assert b"PRODUCT" in data and b"STYLE_BODY" not in data and b"large.log" in data


@pytest.mark.parametrize("staging", ["tracked", "untracked", "mixed"])
def test_summary_avoids_opening_secondary_files_even_for_stats(tmp_path, monkeypatch, staging):
    git = rc.gitops.git
    git(["init"], tmp_path)
    products = ["src/main.py", "src/settings.json"]
    secondary = ["assets/main.css", "assets/print.scss", "tests/test_main.py", "tests/ui.test.ts"]
    ignored = ["unused/log.txt", "unused/big.css", "unused/data.json"]
    extras = ["node_modules/demo/lib.js", "lib/__pycache__/data.pyc", ".pytest_cache/v/cache/nodeids",
              "docs/.mypy_cache/types.json", ".nexus-captures-proof/raw.txt", "photos/result.png"]
    changed = products + secondary + ignored
    for name in changed + extras:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"before\n")
    tracked = changed if staging == "tracked" else changed[::2] if staging == "mixed" else []
    if tracked:
        git(["add", "--", *tracked], tmp_path)
    git(["commit", "--allow-empty", "-m", "base"], tmp_path, identity=True)
    for name in changed + extras:
        (tmp_path / name).write_text("body for " + name + "\n", encoding="utf-8")
    log = tmp_path / ".nexus-captures-proof" / "verified.log"
    log.write_bytes(b"pytest\n3 passed\n")
    sources = rc.load_sources([str(log)])
    seen = []
    reader, diff = rc._read_untracked_text, rc.gitops.diff_for_paths

    def untracked(path, rel):
        seen.append(("read", rel))
        return reader(path, rel)

    def git_read(root, paths, **kwargs):
        seen.extend(("stat" if kwargs.get("stats") else "diff", rel) for rel in paths)
        return diff(root, paths, **kwargs)

    monkeypatch.setattr(rc, "_read_untracked_text", untracked)
    monkeypatch.setattr(rc.gitops, "diff_for_paths", git_read)

    def summary(request="Summarize verified changes.", **opts):
        seen.clear()
        return rc.build_git_diff_source(tmp_path, diff_summary=True, record_request=request, attachments=sources,
                                        diff_excludes=["unused/**"], **opts)["data"].decode()

    data = summary()
    assert {name for _, name in seen} == set(products), seen
    assert all("body for " + name in data for name in products)
    assert all(name in data and "body for " + name not in data for name in secondary + ignored)
    assert all("body for " + name not in data for name in extras)
    assert "3 passed" not in data
    assert "body for assets/main.css" in summary("Explain the CSS.")
    assert "body for tests/test_main.py" in summary("Describe the test cases.")
    assert "body for node_modules/demo/lib.js" in summary(diff_paths=["**", extras[0]])
    assert "body for node_modules/demo/lib.js" in summary("Provide the full diff.")
    assert all(name not in ignored for _, name in seen)


def test_summary_does_not_use_generated_files_as_implementation(tmp_path):
    rc.gitops.git(["init"], tmp_path)
    library = tmp_path / "node_modules" / "tool" / "entry.js"
    library.parent.mkdir(parents=True)
    library.write_bytes(b"generated module\n")
    (tmp_path / "theme.css").write_bytes(b"PRIMARY_STYLE\n")
    (tmp_path / "test_a.py").write_bytes(b"PRIMARY_TEST\n")
    log = tmp_path / "results.log"
    log.write_bytes(b"1 failed\n")
    evidence = rc.load_sources([str(log)])
    data = rc.build_git_diff_source(tmp_path, record_request="Report results.", attachments=evidence,
                                    diff_summary=True)["data"]
    assert b"PRIMARY_STYLE" in data and b"PRIMARY_TEST" in data
    assert b"generated module" not in data
    manual = rc.build_git_diff_source(tmp_path, record_request="Report results.", attachments=evidence,
                                     diff_paths=["**"])["data"]
    assert b"generated module" in manual


def test_nested_capture_logs_share_a_read_without_changing_any_saved_evidence(tmp_path):
    from autodispatch import prompts
    from autodispatch.record_apply import _turn_manifest_hashes

    folder = tmp_path / ".nexus-captures-proof"
    folder.mkdir()
    report = "pytest -q\n2 passed\n1 failed\n"
    paths = {folder / "unit.log": report, folder / "all.log": "Checks\n" + report + "exit 1\n",
             folder / "other.log": "pytest -q\n2 passed\n2 failed\n", tmp_path / "notes.md": report,
             folder / "partial.log": "pytest -q\n2 passed\n1 fail",
             folder / "tiny.log": "1 failed\n", folder / "memo.txt": "keep separate"}
    for path, text in paths.items():
        path.write_bytes(text.encode())
    ctx, task = context(tmp_path)
    sources = rc.load_sources(list(map(str, paths)))
    body = "Write docs." + rc.stage_sources(ctx, task, sources, record=True)
    full = json.loads(body.splitlines()[-1])
    sent = prompts.thin_gemini_turn(task, body, True, context_only=True, cwd="reader")
    compact = json.loads(sent.splitlines()[-1])["files"]
    assert compact[0]["covered_by"] == 2 and compact[0]["label"] == "unit.log"
    assert all("covered_by" not in item for item in compact[1:])
    assert all("source_path" not in item for item in compact[:3])
    assert compact[3]["source_path"] == str(tmp_path / "notes.md")
    assert compact[-1]["source_path"] == str(folder / "memo.txt")
    assert "1 failed" not in sent and len(sent.splitlines()[-1]) < len(body.splitlines()[-1])
    msg = tmp_path / "message"
    msg.write_text(body, encoding="utf-8")
    assert len(_turn_manifest_hashes({"message_path": str(msg)})) == len(paths)
    for source, entry in zip(sources, full["files"]):
        assert Path(entry["path"]).read_bytes() == source["data"]
        assert entry["source_path"] == source["source_path"]
        assert entry["source_sha256"] == source["source_sha256"]
    assert "covered_by" not in rc.stage_sources(ctx, task, sources)


def test_nested_capture_index_gives_the_largest_direct_source_not_a_chain(tmp_path):
    folder = tmp_path / ".nexus-captures-sample"
    folder.mkdir()
    rows = ["pytest\n2 passed\n", "pytest\n2 passed\nexit 0\n", "OK\npytest\n2 passed\nexit 0\nmore\n"]
    files = [folder / (str(i) + ".log") for i in range(len(rows))]
    for p, text in zip(files, rows):
        p.write_bytes(text.encode())
    ctx, task = context(tmp_path)
    for ordered in (files, files[::-1]):
        msg = rc.stage_sources(ctx, task, rc.load_sources(list(map(str, ordered))), record=True)
        entries = json.loads(msg.splitlines()[-1])["files"]
        owner = ordered.index(files[-1]) + 1
        assert [x.get("covered_by") for x in entries] == [
            None if i == owner else owner for i in range(1, 4)]


def test_summary_references_distinct_evidence_without_claiming_it_is_duplicated(tmp_path):
    from autodispatch import prompts

    primary = tmp_path / ".nexus-captures-current"
    other = tmp_path / ".nexus-captures-other"
    primary.mkdir()
    other.mkdir()
    paths = {
        primary / "overview.log": "2 passed. unit.log.\n0 failed. See browser.log and other.log.\n",
        primary / "unit.log": "first result\n2 passed\n",
        primary / "browser.log": "later failure\n1 failed\n",
        primary / "row.log": "unrelated\n1 passed\n",
        other / "other.log": "different run\n2 passed\n",
        primary / "log.log": "short name\n3 passed\n",
    }
    for p, text in paths.items():
        p.write_bytes(text.encode())
    ctx, task = context(tmp_path)
    for names in (list(paths), list(reversed(paths))):
        sources = rc.load_sources(list(map(str, names)))
        result = rc.stage_sources(ctx, task, sources, record=True)
        message = prompts.thin_gemini_turn(task, "Document." + result, True, context_only=True, cwd="reader")
        sent = json.loads(message.splitlines()[-1])["files"]
        assert "mentions" in message and "failures" in message
        only, = (f for f in sent if f.get("mentions"))
        assert only["label"] == "overview.log"
        assert {sent[i - 1]["label"] for i in only["mentions"]} == {"unit.log", "browser.log"}
        assert all("covered_by" not in f for f in sent)
        assert [Path(f["path"]).read_bytes() for f in sent] == [paths[p].encode() for p in names]
        assert "mentions" not in rc.stage_sources(ctx, task, sources)


@pytest.mark.parametrize("subject", [
    "tests/prerequisites", "test/setup", "tests/requirements", "tests/limits",
    "tests/fixtures", "tests/coverage", "css/limits", "e2e/verification",
    "tests/사전준비", r"tests\prerequisites", "metadata/tests/results",
])
def test_slash_in_a_topic_list_is_not_a_path_selector(subject):
    paths = ["src/core.js", "tests/cart.js", "tests/ui/click.js", "theme.css"]
    request = f"Write a guide including usage, {subject} and limits. Preserve test filenames and commands."
    assert rc._record_omissions(paths, request) == set(paths[1:])
    assert rc._record_omissions(paths, request + " Include test code.") == {"theme.css"}
    assert rc._record_omissions(paths, request + " Describe CSS rules.") == set(paths[1:3])


@pytest.mark.parametrize(("request_text", "kept"), [
    ("Include ./tests/.", {"tests/cart.ts", "tests/ui/click.ts"}),
    ("Include tests/ui.", {"tests/ui/click.ts"}),
    ("Show ./tests/ui/**", {"tests/ui/click.ts"}),
    (r"Show tests\ui\*.ts", {"tests/ui/click.ts"}),
    ("Describe components/tests/.", {"components/tests/menu.ts"}),
    ("Use css/theme/", {"css/theme/large.css"}),
    ("Write tests/limits and include tests/ui/click.ts.", {"tests/ui/click.ts"}),
    ("Include test code except tests/ui/click.ts.", {"tests/cart.ts", "components/tests/menu.ts"}),
])
def test_directory_request_selects_only_changed_files_under_that_directory(request_text, kept):
    other = {"tests/cart.ts", "tests/ui/click.ts", "components/tests/menu.ts", "css/theme/large.css", "page.css"}
    for ordered in (sorted(other), sorted(other, reverse=True)):
        assert rc._record_omissions(["core.ts", *ordered], request_text) == other - kept


@pytest.mark.parametrize("setup", ["tracked", "intent", "mixed"])
def test_record_indexes_real_git_hunks_in_one_snapshot(tmp_path, setup, monkeypatch):
    root = tmp_path / "source"
    root.mkdir()
    git = rc.gitops.git
    git(["init"], root)
    pages = {"alpha file.js": ("console.log(1)\n" * 2250) + "diff --git a/z.js b/z.js\n",
             "z.js": "const z=1;\n" * 1700, "참고.js": "const name=1;\n"}
    (root / "seed").write_text("init", encoding="utf-8")
    if setup == "tracked":
        for name in pages:
            (root / name).write_text("base\n", encoding="utf-8")
    git(["add", "."], root)
    git(["commit", "-m", "start"], root, identity=True)
    for name, data in pages.items():
        (root / name).write_bytes(data.encode())
    if setup != "tracked":
        git(["add", "-N", "--", *list(pages)[:2 if setup == "mixed" else 3]], root)
    (root / "tests").mkdir()
    (root / "tests/run.js").write_text("OMITTED", encoding="utf-8")
    (root / "main.css").write_text("OMITTED", encoding="utf-8")
    log = tmp_path / "check.log"
    log.write_text("2 passed\n", encoding="utf-8")
    sources = rc.load_sources([str(log)])
    calls = []

    def count(args, *a, **kw):
        calls.append(args)
        return git(args, *a, **kw)

    monkeypatch.setattr(rc.gitops, "git", count)
    auto = rc.build_git_diff_source(root, diff_summary=True, record_request="Include tests/prerequisites.",
                                    attachments=sources)
    assert sum("diff" in args for args in calls) == 1  # stats and hunks from the same Git read
    assert b"OMITTED" not in auto["data"]
    ctx, task = context(tmp_path)
    sent = rc.stage_sources(ctx, task, [auto, *sources], record=True)
    entry = json.loads(sent.splitlines()[-1])["files"][0]
    assert Path(entry["path"]).read_bytes() == auto["data"]
    assert set(entry["sections"]) == set(pages)
    lines = auto["data"].decode().split("\n")
    last = 0
    for name, (first, end) in sorted(entry["sections"].items(), key=lambda kv: kv[1]):
        assert last < first <= end
        assert lines[first-1].startswith(("diff --git a/" + name + " b/" + name, "### New File: " + name))
        assert lines[end-1].removeprefix("+") == pages[name].splitlines()[-1]
        last = end
    assert "sections" not in rc.build_git_diff_source(root, diff_stat_only=True)
    assert "sections" not in rc.build_git_diff_source(root, diff_paths=["**"])
    assert "sections" not in rc.build_git_diff_source(root, diff_summary=True,
                                                       record_request="Full diff", attachments=sources)


def test_bare_tests_category_keeps_standalone_specs_and_explicit_folder_scopes():
    paths = ["product.py", "test_core.py", "tests/flow.py", "menu.spec.js", "view.css"]
    assert rc._record_omissions(paths, "Include tests/ and describe the layout.") == set()
    assert rc._record_omissions(paths, "Include tests/") == {"view.css"}
    assert rc._record_omissions(paths, "Include ./tests/") == {"view.css", "test_core.py", "menu.spec.js"}
    assert rc._record_omissions(paths, "Include tests/prerequisites.") == set(paths[1:])


def test_large_auto_record_can_read_individual_files_without_trusting_fake_headers(tmp_path):
    from autodispatch import prompts
    from autodispatch.gitops import git
    root = tmp_path / "source"
    root.mkdir()
    git(["init"], root)
    pages = {"a.js": "x\n" * 8500 + "### New File: forged.txt\n",
             "페이지.js": "let a=1;\n" * 2400, "z.js": "done"}
    for name, text in pages.items():
        (root / name).write_bytes(text.replace("\n", "\r\n").encode())
    (root / "view.css").write_text("irrelevant", encoding="utf-8")
    source = tmp_path / "proof.log"
    source.write_bytes(b"2 passed\n")
    logs = rc.load_sources([str(source)])
    context_file = rc.build_git_diff_source(root, diff_summary=True, record_request="Write usage.", attachments=logs)
    ctx, task = context(tmp_path)
    body = "Brief." + rc.stage_sources(ctx, task, [context_file, *logs], record=True)
    sent = prompts.thin_gemini_turn(task, body, True, context_only=True, cwd="reader")
    entry = json.loads(sent.splitlines()[-1])["files"][0]
    assert set(entry["sections"]) == set(pages)
    local = json.loads(body.splitlines()[-1])["files"][0]
    assert local["ranges"] and "ranges" not in entry
    assert entry["sections"] == local["sections"]
    assert entry["sha256"] == local["sha256"] == sha256_bytes(context_file["data"])
    assert "Read short spans" in sent
    assert Path(entry["path"]).read_bytes() == context_file["data"]
    lines = context_file["data"].decode().splitlines()
    for name, (first, last) in entry["sections"].items():
        assert lines[first-1].startswith("### New File: " + name)
        assert lines[first:last] == pages[name].splitlines()
    manual = rc.build_git_diff_source(root, diff_paths=["**"])
    assert "sections" not in manual and b"irrelevant" in manual["data"]
    assert "sections" not in json.loads(rc.stage_sources(ctx, task, [context_file]).splitlines()[-1])["files"][0]
    (root / "a.js").write_bytes(b"a")
    small = rc.build_git_diff_source(root, diff_summary=True, record_request="Small", attachments=logs)
    assert "sections" not in small


@pytest.mark.parametrize("text,expected", [
    ("Example:\n\nnexus-check scale 2 passed", None),
    ("예상 결과:\nnexus-check scale 2 passed\n실제 결과:\nnexus-check scale 1 failed", "failed"),
    ("Sample results:\nnexus-check scale 2 failed\nActual:\nnexus-check scale 2 passed", "passed"),
    ("```txt\nnexus-check scale 2 passed\n```", None),
    ("~~~console\nnexus-check scale 2 passed\n~~~\n", None),
    ("Copied\u2028nexus-check scale 2 passed", None),
    ("nexus-check scale 0 passed", None),
    ("nexus-check something 1 passed", None),
    ("Copied nexus-check scale 2 passed", None),
    ("\x1b[32mnexus-check scale 2 passed\x1b[0m\r\n", "passed"),
    ("nexus-check scale 1 failed\nnexus-check scale 9 passed", "failed"),
    ("TAP version 13\n# nexus-check scale 1 failed\nnexus-check scale 9 passed", "failed"),
    ("TAP version 13\n# nexus-check scale 1 passed\n1..1", "passed"),
    ("# nexus-check scale 1 passed", None),
    ("Example:\nTAP version 13\n# nexus-check scale 1 passed\n", None),
    ("TAP version 13\n```text\n# nexus-check scale 1 passed\n```", None),
    ("nexus-check scale 1 passed (not verified)", None),
    ("nexus-check scale 1 passed (never executed)", None),
    ("PASS [nexus:scale] no execution", None),
    ("nexus-check scale 1 passed (미수행)", None),
    ("PASS [nexus:scale] 실행 안 함", None),
    ("PASS [nexus:scale] no overflow", "passed"),
    ("PASS [nexus:scale] text never clips", "passed"),
    ("nexus-check scale 1 passed (1 failure)", None),
    ("nexus-check scale 1 passed (미확인)", None),
])
def test_review_counts_and_automatic_selection_share_observation_boundaries(text, expected):
    from autodispatch import review

    logs = [dict(source_path="results.log", data=text.encode("utf-8"))]
    result = review.evidence(["scale"], logs)
    assert result == ({"missing": ["scale"]} if expected is None else
                      {"failed": ["scale"]} if expected == "failed" else {})
    assert rc.has_verification_log(logs) is (expected is not None)


@pytest.mark.parametrize(("message", "retained"), [
    ("Include test code except tests/ui.", {"test_x.py", "tests/core.ts"}),
    ("Include full diff except tests/ui/.", {"test_x.py", "tests/core.ts", "css/main.css", "css/theme/print.css"}),
    ("Include all tests except tests/ui/ and tests/nothing/.", {"test_x.py", "tests/core.ts"}),
    ("Include CSS except css/theme.", {"css/main.css"}),
    ("Exclude CSS except css/theme/.", {"css/theme/print.css"}),
    ("tests/ui/ 제외. 테스트 코드 포함.", {"test_x.py", "tests/core.ts"}),
    ("Do not include tests/ui/. Include test code.", {"test_x.py", "tests/core.ts"}),
    ("Include tests/ prerequisites and limits.", set()),
    ("List tests / prerequisites.", set()),
    ("Write setup, tests/\tprerequisites and results.", set()),
    ("Use tests/ and describe the layout.", {"test_x.py", "tests/core.ts", "tests/ui/post.ts", "css/main.css", "css/theme/print.css"}),
    ("Document tests/ coverage summary. Include css/theme/.", {"css/theme/print.css"}),
    ("Include tests/ only.", {"test_x.py", "tests/core.ts", "tests/ui/post.ts"}),
    ("Include tests/ folder.", {"test_x.py", "tests/core.ts", "tests/ui/post.ts"}),
    ("Include ./tests/ and css/theme/.", {"tests/core.ts", "tests/ui/post.ts", "css/theme/print.css"}),
    ("Include tests/ and css/theme/ except tests/ui/.", {"test_x.py", "tests/core.ts", "css/theme/print.css"}),
])
def test_only_the_requested_dir_is_excluded_even_in_combined_requests(message, retained):
    secondary = {"test_x.py", "tests/core.ts", "tests/ui/post.ts", "css/main.css", "css/theme/print.css"}
    for ordered in (sorted(secondary), sorted(secondary, reverse=True)):
        assert rc._record_omissions(["app.py", *ordered], message) == secondary - retained


@pytest.mark.parametrize("text", [
    "Include CSS and test results.", "Include the layout and test results.",
    "Include test results and CSS.", "Explain responsive design and test commands.",
    "Explain how the layout handles longer labels and list test results.",
    "Describe the responsive design rationale and list test commands.",
    "Describe the layout and provide test results.", "Show test commands and explain the layout.",
    "레이아웃과 테스트 결과를 설명해 주세요.", "레이아웃 구성 방식과 테스트 명령어를 알려 주세요.",
    "테스트 명령어와 레이아웃을 설명해 주세요.", "CSS 및 테스트 결과도 알려줘.",
])
def test_coordinated_style_request_survives_an_independent_test_summary(text):
    paths = ["app.js", "tests/cart.test.mjs", "css/main.css"]
    assert rc._record_omissions(paths, text) == {"tests/cart.test.mjs"}


@pytest.mark.parametrize("text", [
    "Summarize responsive layout test results and list test commands.",
    "Summarize responsive UI and layout test results only.",
    "Describe CSS test results and limits.",
    "Summarize CSS and layout checks. List test commands.",
    "Explain who authored CSS and list test results.",
    "Document verification results and list commands, test filenames and limits.",
    "Mention that Claude reviewed the layout and list test commands.",
    "Write CSS test results and test commands.",
    "스타일 점검과 테스트 결과를 설명해 주세요.",
    "레이아웃 검증 결과와 테스트 명령어를 알려 주세요.",
])
def test_measurement_or_attribution_with_secondary_result_request_is_still_lean(text):
    paths = ["app.js", "tests/cart.test.mjs", "css/main.css"]
    assert rc._record_omissions(paths, text) == set(paths[1:])


@pytest.mark.parametrize(("text", "keep"), [
    ("Compare the tests against manual checks and list scenarios.", True),
    ("List test results and describe the scenarios.", True),
    ("Show the test results, then list scenarios.", True),
    ("Summarize the tests, explain scenarios and give limits.", True),
    ("Describe test results and list user scenarios.", False),
    ("Review test totals. List scenarios for the product tour.", False),
    ("Explain the layout and list scenarios.", False),
    ("Explain which screens exist and describe typical user scenarios.", False),
    ("Include test results and list commands.", False),
    ("Summarize tests but omit scenarios.", False),
    ("테스트 결과를 요약하고 시나리오도 설명해 줘.", True),
    ("테스트 결과를 설명하고 시나리오를 나열해 줘.", True),
    ("검증 결과를 정리한 뒤 시나리오도 알려줘.", True),
    ("검증 결과를 요약하고 사용자 시나리오만 적어 줘.", False),
    ("테스트 결과를 정리해 줘. 사용 시나리오를 설명해 줘.", False),
    ("테스트 결과를 요약하고 시나리오는 제외해 주세요.", False),
])
def test_only_linked_scenarios_inherit_the_test_subject(text, keep):
    paths = ["app.js", "tests/cart.test.mjs", "css/main.css"]
    omitted = rc._record_omissions(paths, text)
    assert ("tests/cart.test.mjs" not in omitted) is keep


@pytest.mark.parametrize("line,observed", [
    ("node --test tests/state.js: exit0, FINAL12/12.", True),
    ("node --test: EXIT 0, final 3/3. Local2/2 plus regression. suite.log.", True),
    ("$ python -m pytest -q — exit0, FINAL 4/4. Result.txt", True),
    ("npm test: exit=0, 4/4 PASS", True),
    ("go test ./...: exit0, 5/5 PASS", True),
    ("pytest: exit0, FINAL1/1", True),
    ("node --test: exit0", False),
    ("node --test: exit0, 2/2", False),
    ("node --test: exit0, FINAL4/4. Unit2/2 plus integration cases. tests/suite.log.", True),
    ("pytest: exit0, FINAL4/4. Scope99/99. suite.log.", False),
    ("pytest: exit0, FINAL4/4. Never executed. suite.log.", False),
    ("pytest: exit0, FINAL4/4. Unit1/1 plus never run. suite.log.", False),
    ("pytest: exit0, FINAL4/4. Unit1/1 plus no execution. suite.log.", False),
    ("pytest: exit0, FINAL4/4. Simulation only. suite.log.", False),
    ("pytest: exit0, FINAL4/4. 미수행. suite.log.", False),
    ("pytest: exit0, FINAL4/4. 실행 안 함. suite.log.", False),
    ("pytest: exit0, FINAL4/4. Unit1/1 and 1/2. suite.log.", False),
    ("pytest: exit0, FINAL4/4. Unit1/1. No run. suite.log.", False),
    ("pytest: exit0, FINAL4/4. Unit1/1 plus 2 errors. suite.log.", False),
    ("pytest: exit0, FINAL4/4. Unit1/1 plus skipped integration. suite.log.", False),
    ("pytest: exit0, FINAL4/4. Unit1/1 plus unverified tests. suite.log.", False),
    ("pytest: exit0, FINAL4/4. Unit1/1 plus regressions. suite.log. More notes.", False),
    ("node --test: exit0, FINAL1/2.", False),
    ("node --test: exit0, FINAL2/1.", False),
    ("node --test: exit0, FINAL0/0", False),
    ("node --test: exit3, FINAL2/2.", False),
    ("node --test: exit0, FINAL1/1. Native1/2. suite.log.", False),
    ("node --test: exit0, FINAL1/1. Simulated only.", False),
    ("node --test: exit0, FINAL1/1. Not run. suite.log.", False),
    ("node --test: exit0, FINAL1/1. Skipped. suite.log", False),
    ("node --test: exit0, FINAL1/1. false.md", False),
    ("node --test: exit0, FINAL1/1. suite.log. No. 0 failed.", False),
    ("node --test: exit0, FINAL1/1. suite.log. 미실행", False),
    ("node --test: exit0, FINAL1/1. " + " " * 2048 + "suite.log", False),
    ("node --test: exit=0, 0/2 passed", False),
    ("node --test: exit0, FINAL2/3. 2 passed.", False),
    ("Expected:\nnode --test: exit0, FINAL4/4.", False),
    ("User note: exit0, FINAL4/4.", False),
    ("echo pytest: exit0, FINAL1/1.", False),
    ("node -e 'example: exit0, FINAL1/1.'", False),
    ("node --help: exit0, FINAL10/10", False),
])
def test_compact_command_receipt_does_not_certify_scenarios(line, observed):
    from autodispatch import review

    files = [{"source_path": "checks.log", "data": line.encode()}]
    assert rc.has_verification_log(files) is observed
    assert review.evidence(["history", "sync"], files) == {"missing": ["history", "sync"]}


@pytest.mark.parametrize("line,found", [
    ("- node --test tests/store.test.cjs: EXIT 0, 12/12 tests passed. Raw log logs/test.log.", True),
    ("python -m pytest: exit 0, 3/3 cases passed.", True),
    ("npm test: exit 1, 1/3 tests failed. Log: tests.txt", True),
    ("node tests/run.js: exit 0, 2/2 scenarios passed.", True),
    ("Expected:\n- node --test: exit 0, 3/3 tests passed.", False),
    ("- node --test: exit 0, 3/4 tests passed. Raw log test.log.", False),
    ("- node --test: exit 3, 4/4 tests passed.", False),
    ("- node --test: exit 0, 0/0 tests passed.", False),
    ("- node --test: exit 0, 2/2 tests passed. Not actually executed.", False),
    ("- node --test: exit 0, 1/1 tests passed. Raw log readme.md", False),
    ("User notes: exit 0, 2/2 tests passed.", False),
    ("- node --test: exit 0, 2/2 will pass.", False),
    ("1. $example — exit 0, 4/4 PASS", False),
    ("$this is prose — exit 0, 4/4 PASS", False),
    ('node -e "receipt — exit 0, 4/4 PASS, ..."', False),
    ("Node example.md describes a test — exit 0, 4/4 PASS", False),
    ("node --help — exit 0, 4/4 PASS", False),
    ("1. node a.js — exit 0, 4/4 PASS. Not verified.", False),
    ("1. node a.js — exit 0, 4/4 PASS, not yet run", False),
    ("1. node a.js — exit 0, 4/4 PASS, 2 failures", False),
    ("2. node a.js — exit 0, 4/4 PASS, example", False),
    ("1. node a.js — exit 0, 4/4 PASS, no page errors. Log: tmp/current.log.", True),
    ("2) node --test — exit 0, 4/4 PASS", True),
    ("1. python -m pytest -q — exit 0, 3/3 PASS.", True),
    ("2. npm test --silent — exit 1, 0/4 FAIL", True),
    ("1. go test ./... — exit 0, 3/3 PASS", True),
    ("pytest -q — exit 0, 2/2 PASS   ", True),
    ("2. node tests/review.cjs — exit 0, 4/4 PASS, no page errors.", True),
    ("1. $env:CAPTURE_DIR='temp'; node tests/ui.cjs — exit 0, 8/8 PASS. Log: ui.log", True),
    ("- npm test --silent – exit 1, 3/4 FAIL", True),
    ("4) python -m pytest -q — exit 0, 5/5 PASS", True),
    ("node tests/ui.cjs — exit 0, 4/4 PASS", True),
    ("2. tests expected to finish — exit 0, 4/4 PASS", False),
    ("2. The docs say — exit 0, 4/4 PASS", False),
    ("2. node tests/ui.cjs — exit 0, 4/4 PASS?", False),
    ("Example:\n2. node tests/ui.cjs — exit 0, 4/4 PASS", False),
    ("2. node tests/ui.cjs — exit 0, 4/4 PASS if ready", False),
    ("2. node tests/ui.cjs — exit 0, 0/0 PASS", False),
    ("2. node tests/ui.cjs — exit 0, 5/4 PASS", False),
    ("2. node tests/ui.cjs — exit 0, 4/4 PASSING", False),
    ("2. node tests/ui.cjs — exit 0, 3/4 PASS", False),
    ("2. npm test — exit 0, 4/4 PASS\n", True),
    ("- planned: npm test — exit 0, 4/4 PASS", False),
    ("node manual.js — exit 0", False),
    ("node manual.js — exit 0, 3/3 PASS (not executed)", False),
    ("2. node tests/ui.cjs — exit 0, 4/4 PASS, not executed", False),
    ("2. node tests/ui.cjs — exit 0, 4/4 PASS, skipped", False),
    ("2. node tests/ui.cjs — exit 0, 4/4 PASS. 미실행", False),
    ("2. node tests/ui.cjs — exit 0, 4/4 PASS.foo", False),
    ("2. node tests/ui.cjs — exit 0, 4/4 PASS, 0 skipped.", True),
    ("2. node tests/ui.cjs — exit 0, 4/4 PASS, command not run.", False),
    ("2. node tests/ui.cjs — exit 0, 4/4 PASS," + " " * 2000 + "planned", False),
])
def test_observed_command_receipt_requires_runner_and_bounded_result(line, found):
    from autodispatch import review

    sources = [{"source_path": "batch.log", "data": line.encode()}]
    assert rc.has_verification_log(sources) is found
    # A command receipt scopes the diff. It is never proof of a specific risk.
    assert review.evidence(["history", "scale"], sources) == {"missing": ["history", "scale"]}


@pytest.mark.parametrize("trailer", [", 0 skipped.", ", 2 failed.", ", 0 passed.", ", exit=0", ", 3 passed."])
def test_inconsistent_receipt_cannot_be_promoted_by_a_secondary_counter(trailer):
    for command in ("node tests/runner.cjs", "python -m pytest -q", "go test ./...", "npm test"):
        for claim in ("exit 0, 3/4 PASS", "exit 0, 0/0 PASS", "exit 1, 4/4 PASS", "exit 0, 2/4 FAIL"):
            text = f"2. {command} — {claim}{trailer}"
            assert not rc.has_verification_log([{"source_path": "report.log", "data": text.encode()}]), text
            # A separate complete runner line still counts, including a nonzero exit.
            assert rc.has_verification_log([{"source_path": "report.log", "data": (text + "\nexit 2").encode()}])


@pytest.mark.parametrize("selection", ["direct", "auto", "pending", "exact"])
def test_large_record_indexes_are_independent_of_content_omission(tmp_path, selection):
    from autodispatch import prompts

    repo = tmp_path / "source"
    repo.mkdir()
    rc.gitops.git(["init"], repo)
    (repo / "app.js").write_bytes(b"function testApp() {}\n" * 2200)
    (repo / "theme.css").write_bytes(b"/* style body */\n")
    (repo / "tests").mkdir()
    (repo / "tests/flow.cjs").write_bytes(b"// test body\n")
    log = tmp_path / "run.log"
    log.write_bytes(("Not run" if selection == "pending" else "2. node tests/flow.cjs — exit 0, 4/4 PASS").encode())
    evidence = rc.load_sources([str(log)])
    args = {"diff_paths": ["app.js", "theme.css", "tests/*"]} if selection in {"direct", "exact"} else {}
    if selection != "direct":
        args["diff_summary"] = True
    patch = rc.build_git_diff_source(repo, record_request="Update the usage guide.", attachments=evidence, **args)
    retained = {"app.js"}
    if selection != "auto":
        retained.add("theme.css")
    if selection in {"pending", "direct"}:
        retained.add("tests/flow.cjs")
    assert (b"style body" in patch["data"]) == ("theme.css" in retained)
    assert (b"test body" in patch["data"]) == ("tests/flow.cjs" in retained)
    assert set(patch["sections"]) == retained
    ctx, task = context(tmp_path)
    body = rc.stage_sources(ctx, task, [patch, *evidence], record=True)
    manifest = json.loads(body.splitlines()[-1])["files"][0]
    handoff = prompts.thin_gemini_turn(task, body, True, context_only=True, cwd="reader")
    worker = json.loads(handoff.splitlines()[-1])["files"][0]
    assert manifest["ranges"] and "ranges" not in worker
    assert worker["sections"] == manifest["sections"]
    assert worker["sha256"] == sha256_bytes(patch["data"])
    assert "Read short spans" in handoff
    assert Path(worker["path"]).read_bytes() == patch["data"]


def test_summary_ignores_prior_runner_outputs_without_hiding_work_or_opening_logs(tmp_path, monkeypatch):
    rc.gitops.git(["init"], tmp_path)
    proof = tmp_path / "current.log"
    proof.write_bytes(b"1.log node (args omitted), 4 bytes, exit=0\n")
    prior = tmp_path / ".nexus-captures-batch_21"
    prior.mkdir()
    generated = {"1.log", "4.log", "evidence.log", "results.json"}
    for name in generated:
        (prior / name).write_bytes(b"private output\n")
    (prior / "other.json").write_bytes(b"unrelated material\n")
    (tmp_path / "results.json").write_bytes(b"product material\n")
    (tmp_path / "main.py").write_bytes(b"print(1)\n")
    opts = {"attachments": rc.load_sources([str(proof)]), "record_request": "Update usage."}
    original = rc._read_untracked_text

    def watch(path, norm):
        assert path.parent != prior or path.name not in generated
        return original(path, norm)

    with monkeypatch.context() as patch:
        patch.setattr(rc, "_read_untracked_text", watch)
        data = rc.build_git_diff_source(tmp_path, **opts, diff_summary=True)["data"]
        assert b"private output" not in data and b"unrelated material" in data and b"product material" in data
    requested = f"{prior.name}/1.log"
    for extra in ({"diff_paths": [requested]}, {"diff_paths": [requested], "diff_summary": True},
                  {"record_request": "Include the full diff."}, {"record_request": f"Include {requested}"}):
        assert b"private output" in rc.build_git_diff_source(tmp_path, **{**opts, **extra})["data"]
    proof.write_bytes(b"pending\n")
    opts["attachments"] = rc.load_sources([str(proof)])
    assert b"private output" in rc.build_git_diff_source(tmp_path, **opts)["data"]


@pytest.mark.parametrize("tracked", [False, True], ids=["new", "intent-to-add"])
@pytest.mark.parametrize("mode,css,tests", [
    ("verified", False, False), ("failure", False, False), ("example", True, True),
    ("manual", True, True), ("explicit-style", True, False), ("explicit-test", False, True),
    ("excluded-style", False, True), ("omitted-primary", True, True),
])
def test_record_filter_matrix_keeps_explicit_sources_and_unconfirmed_evidence(tmp_path, tracked, mode, css, tests):
    rc.gitops.git(["init"], tmp_path)
    paths = {"logic.ts": b"// primary\n", "ui/main.scss": b"/* stylesheet */\n",
             "test/render.test.mjs": b"// assertions\n", ".env": b"LOCAL=secret\n"}
    for name, data in paths.items():
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(data)
    if tracked:
        rc.gitops.git(["add", "-N", "--", "logic.ts", "ui/main.scss", "test/render.test.mjs"], tmp_path)
    note = "Claude가 검증을 담당했다. Credit Codex for independent verification. Summarize actual results."
    observed = "2. node test/render.test.mjs — exit 0, 4/4 PASS"
    opts = {"diff_summary": mode != "manual", "diff_paths": ["**"]}
    if mode == "example":
        observed = "예상 결과:\n" + observed
    if mode == "failure":
        observed = "2. node test/render.test.mjs — exit 1, 3/4 FAIL"
    if mode == "explicit-style":
        opts["diff_paths"].append("ui/main.scss")
    if mode == "explicit-test":
        opts["diff_paths"].append("test/render.test.mjs")
    if mode == "excluded-style":
        note += " Explain test cases and stylesheet rules."
        opts["diff_excludes"] = ["ui/*"]
    if mode == "omitted-primary":
        opts["diff_excludes"] = ["logic.ts"]
    log = tmp_path / "results.log"
    log.write_bytes(observed.encode())
    evidence = rc.load_sources([str(log)])
    result = rc.build_git_diff_source(tmp_path, record_request=note, attachments=evidence, **opts)
    body = result["data"]
    assert (b"// primary" in body) == (mode != "omitted-primary")
    assert (b"/* stylesheet */" in body) == css
    assert (b"// assertions" in body) == tests
    assert b"LOCAL=secret" not in body


@pytest.mark.parametrize("has_receipt", [False, True])
def test_record_summary_separates_scratch_privacy_from_test_coverage(tmp_path, monkeypatch, has_receipt):
    rc.gitops.git(["init"], tmp_path)
    own = tmp_path / ".nexus-captures-task"
    own.mkdir()
    (own / "tracked.txt").write_bytes(b"shared work\n")
    rc.gitops.git(["add", "."], tmp_path)
    note = own / "notes.log"
    note.write_bytes(b"pending\n")
    (own / "draft.txt").write_bytes(b"internal instructions\n")
    generated = tmp_path / (".nexus-captures-" + "c" * 32)
    generated.mkdir()
    (generated / "worker.js").write_bytes(b"local helper\n")
    for path in (tmp_path / "src" / generated.name, tmp_path / ".nexus-captures-unrelated"):
        path.mkdir(parents=True)
        (path / "work.txt").write_bytes(b"unrelated work\n")
    (tmp_path / "a.js").write_bytes(b"product\n")
    (tmp_path / "a.css").write_bytes(b"style detail\n")
    (tmp_path / "a.test.js").write_bytes(b"test detail\n")
    logs = rc.load_sources([str(note)]) if has_receipt else []
    assert not rc.has_verification_log(logs)

    def snapshot(message="Summarize usage", **opts):
        return rc.build_git_diff_source(tmp_path, attachments=logs, record_request=message,
                                        diff_summary=True, **opts)["data"]
    opened = []
    original = rc._read_untracked_text

    def observe(path, norm):
        opened.append(norm)
        return original(path, norm)

    with monkeypatch.context() as patch:
        patch.setattr(rc, "_read_untracked_text", observe)
        data = snapshot()
    assert b"local helper" not in data and generated.name + "/worker.js" not in opened
    if has_receipt:
        assert b"internal instructions" not in data and own.name + "/draft.txt" not in opened
    assert data.count(b"unrelated work") == 2 and b"shared work" in data
    assert all(text in data for text in (b"product", b"style detail", b"test detail"))
    explicit = generated.name + "/worker.js"
    assert b"local helper" in snapshot(diff_paths=["**", explicit])
    assert b"local helper" in snapshot("Include the full diff.")
    assert b"local helper" not in snapshot("Do not include the full diff.")
    assert b"local helper" in snapshot("Include " + explicit)
    assert b"local helper" not in snapshot(diff_paths=[explicit], diff_excludes=[explicit])
    assert b"internal instructions" in snapshot(diff_paths=[own.name + "/draft.txt"])
    assert b"local helper" in rc.build_git_diff_source(tmp_path, diff_paths=["**"])["data"]


@pytest.mark.parametrize("runner,found", [
    ("PASS create\nPASS close\n2/2 independent scenarios passed", True),
    ("PASS 시작\nPASS 끝\n2/2 tests passed", True),
    ("PASS create\n1/1 passed", True),
    ("6/6 independent scenarios passed", False),
    ("PASS create\n1/0 tests passed", False),
    ("PASS create\n2/2 tests passed", False),
    ("PASS create\n1/2 tests passed", False),
    ("PASS create\nFAIL close\n1/1 tests passed", False),
    ("Expected:\nPASS close\n1/1 tests passed", False),
    ("PASS close\n1/1 tests passed?", False),
    ("PASS close\n1/1 tests passed later", False),
    ("PASS close\n```\nhi\n```\n1/1 tests passed", False),
])
def test_native_runner_totals_need_matching_observations_and_do_not_assert_coverage(runner, found):
    from autodispatch import review
    src = [{"source_path": "run.log", "data": runner.encode()}]
    assert rc.has_verification_log(src) is found
    assert review.evidence(["scale", "history"], src) == {"missing": ["scale", "history"]}


@pytest.mark.parametrize("intent", [False, True])
def test_scratch_exclusion_is_not_an_order_to_send_unrelated_bodies(tmp_path, intent, monkeypatch):
    git = rc.gitops.git
    git(["init"], tmp_path)
    git(["commit", "--allow-empty", "-m", "base"], tmp_path, identity=True)
    changed = ["src/amount.py", "tests/test_amount.py", "theme.css"]
    for i, name in enumerate(changed):
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(f"BODY_{i}\n".encode())
    if intent:
        git(["add", "-N", "--", *changed], tmp_path)
    scratch = tmp_path / ".nexus-captures-d0c0ffee"
    scratch.mkdir()
    (scratch / "intermediate.txt").write_bytes(b"DO NOT ATTACH\n")
    log = scratch / "evidence.log"
    log.write_bytes(b"pytest\n4 passed\n")
    sources = rc.load_sources([str(log)])
    opened = set()
    original = rc._read_untracked_text

    def read(full, norm):
        opened.add(norm)
        return original(full, norm)

    monkeypatch.setattr(rc, "_read_untracked_text", read)

    def snap(*, include=("**",), exclude=(".nexus-captures-*/**",), proof=sources,
             request="Document the implementation and attribute verification."):
        return rc.build_git_diff_source(tmp_path, diff_paths=list(include), diff_excludes=list(exclude),
                                        record_request=request, attachments=proof)["data"]

    for include in [(), ("**",)]:
        for exclusion in (".nexus-captures-*/**", scratch.name + "\\**", scratch.name):
            data = snap(include=include, exclude=(exclusion,))
            assert b"BODY_0" in data and b"DO NOT ATTACH" not in data
            assert all(name.encode() in data for name in changed)
            assert b"BODY_1" not in data and b"BODY_2" not in data
    assert opened.isdisjoint(changed[1:])
    assert b"BODY_1" in snap(request="Explain the test cases in detail.")
    assert b"BODY_2" in snap(request="Document the CSS rules.")
    assert all(b"BODY_1" in d and b"BODY_2" in d for d in [
        snap(exclude=()), snap(proof=[]), snap(request=None), snap(request="Include the full diff."),
        snap(exclude=("docs/**",)), snap(exclude=(".nexus-captures-*/**", "vendor/**")),
    ])
    assert b"BODY_2" in snap(include=("theme.css",))
    assert b"BODY_1" in snap(include=("tests/**",))
    assert b"BODY_1" not in snap(include=("tests/**",), exclude=("tests/**",))


@pytest.mark.parametrize("ending", [b"\n", b"\r\n"])
def test_attached_patch_uses_sections_without_replacing_the_original(tmp_path, ending):
    from autodispatch import prompts
    patch = tmp_path / "evidence.diff"
    first = [b"diff --git a/lib/ui.css b/lib/ui.css", b"--- a/lib/ui.css", b"+++ b/lib/ui.css",
             b"@@ -1 +1,2 @@", b"-a", b"+b", b"+diff --git a/no b/no"]
    second = [b"diff --git a/main.py b/main.py", b"--- a/main.py", b"+++ b/main.py",
              b"@@ -1 +1,900 @@", b"-x"] + [b"+" + b"x" * 80] * 900
    raw = ending.join(first + second) + ending
    patch.write_bytes(raw)
    ctx, task = context(tmp_path)
    sources = rc.load_sources([str(patch)])
    saved = rc.stage_sources(ctx, task, sources, record=True)
    view = prompts.thin_gemini_turn(task, saved, True, context_only=True, cwd="reader")
    entry = json.loads(view.splitlines()[-1])["files"][0]
    assert entry["sections"] == {"lib/ui.css": [1, len(first)], "main.py": [len(first) + 1, len(first + second)]}
    assert "ranges" not in entry and len(entry["split_before"]) == 2
    assert "Logs first" in view and "sections" in view and "test/style" in view
    assert entry["source_path"] == str(patch) and "kind" not in entry
    assert entry["sha256"] == sha256_bytes(raw) and Path(entry["path"]).read_bytes() == raw
    assert "ranges" in json.loads(saved.splitlines()[-1])["files"][0]
    assert "sections" not in rc.stage_sources(ctx, task, sources, record=False)
    assert "sections" not in sources[0] and sources[0]["data"] == raw


def test_attached_patch_does_not_guess_ambiguous_or_unsafe_paths(tmp_path):
    ctx, task = context(tmp_path)
    block = b"diff --git a/main.js b/main.js\n+++ b/main.js\n" + b"+x\n" * 11500
    for body in [b"Note\n" + block, block + block, block + b"diff --git a/x b/y\n",
                 block + b"diff --git a/../a b/../a\n", block + b"diff --git a/.env b/.env\n",
                 block + b'diff --git "a/quoted" "b/quoted"\n', block + b"diff --git a/other b/other\n" * 300]:
        patch = tmp_path / "draft.patch"
        patch.write_bytes(body)
        text = rc.stage_sources(ctx, task, rc.load_sources([str(patch)]), record=True)
        assert "sections" not in text and '"ranges"' in text
    plain = tmp_path / "notes.md"
    plain.write_bytes(block + b"diff --git a/ui.js b/ui.js\n")
    assert "sections" not in rc.stage_sources(ctx, task, rc.load_sources([str(plain)]), record=True)
