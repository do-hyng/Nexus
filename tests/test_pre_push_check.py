"""Offline tests for the pre-push privacy gate, using temporary repositories and synthetic data.

Sensitive-looking samples are assembled at run time so this file itself stays publishable.
"""
from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "pre_push_check.py"

_spec = importlib.util.spec_from_file_location("nexus_pre_push_check", SCRIPT)
assert _spec is not None and _spec.loader is not None
gate = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = gate
_spec.loader.exec_module(gate)

PUBLIC = "https://github.com/do-hyng/Nexus.git"
RETIRED = "https://github.com/do-hyng/Nexus-private.git"
ZERO = "0" * 40
NOREPLY = "1234+dev" + "@users.noreply.github.com"
PERSONAL = "jane.roe" + "@" + "gmail.com"
TOKEN = "ghp_" + "A1b2C3d4" * 3
HOME = "C:" + "\\Users\\" + "janeroe"
NO_ACCOUNTS: frozenset[str] = frozenset()


class Repo:
    def __init__(self, path: Path) -> None:
        self.path = path
        path.mkdir()
        self.git("init", "-q", "-b", "main")

    def git(self, *args: str, author: str = NOREPLY, committer: str = NOREPLY, check: bool = True):
        env = {
            **os.environ,
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "Dev", "GIT_AUTHOR_EMAIL": author,
            "GIT_COMMITTER_NAME": "Dev", "GIT_COMMITTER_EMAIL": committer,
        }
        cp = subprocess.run(["git", *args], cwd=self.path, env=env, capture_output=True, timeout=60)
        if check:
            assert cp.returncode == 0, cp.stderr.decode("utf-8", "replace")
        return cp

    def commit(self, files: dict[str, str | bytes | None] | None = None, message: str = "change", **ident: str) -> str:
        for rel, body in (files or {}).items():
            target = self.path / rel
            if body is None:
                target.unlink()
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(body if isinstance(body, bytes) else body.encode("utf-8"))
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", message, **ident)
        return self.head()

    def head(self, ref: str = "HEAD") -> str:
        return self.git("rev-parse", ref).stdout.decode().strip()


@pytest.fixture
def repo(tmp_path, monkeypatch) -> Repo:
    for key in [k for k in os.environ if k.startswith("GIT_")]:
        monkeypatch.delenv(key)
    r = Repo(tmp_path / "work")
    monkeypatch.chdir(r.path)
    return r


def _push(url: str, local: str, remote: str = ZERO, ref: str = "refs/heads/main", **kw) -> list:
    kw.setdefault("accounts", NO_ACCOUNTS)
    return gate.check_push(url, [gate.Update(local, ref, remote)], **kw)


def _rules(findings) -> set[str]:
    return {f.rule for f in findings}


RETIRED_URLS = [
    RETIRED,
    "https://github.com/do-hyng/Nexus-private",
    "https://user:pw" + "@github.com/DO-HYNG/nexus-PRIVATE.git/",
    "git@github.com:do-hyng/Nexus-private.git",
    "ssh://git@github.com/do-hyng/Nexus-private.git",
]


@pytest.mark.parametrize("url", RETIRED_URLS)
def test_retired_remote_forms_are_recognized(url):
    assert gate.github_repo(url) == "do-hyng/nexus-private"


@pytest.mark.parametrize("url", [
    *RETIRED_URLS,
    PUBLIC,
    "git@github.com:do-hyng/Nexus.git",
    "https://github.com/do-hyng/Nexus-private2.git",
    "https://github.com/do-hyng/Nexus-private/extra.git",
    "https://github.com/someone/Nexus-private.git",
    "https://github.com.example.net/do-hyng/Nexus-private.git",
    "https://example.net/github.com/do-hyng/Nexus-private.git",
    "https://example.net/@github.com/do-hyng/Nexus-private.git",
    "http://github.com/do-hyng/Nexus-private.git",
    "git@work-alias:do-hyng/Nexus-private.git",
    "../Nexus-private",
])
def test_every_remote_gets_the_full_history_check(repo, url):
    repo.commit({"a.txt": "a\n"}, author=PERSONAL)
    old = repo.head()
    new = repo.commit({"a.txt": "b\n"})

    assert "personal_email" in _rules(_push(url, new, old))


def test_email_rules_allow_shared_and_reserved_addresses_only():
    allowed = [
        NOREPLY, "49699333+dependabot[bot]@users.noreply.github.com", "noreply@github.com",
        "Codex@openai.com", "noreply@anthropic.com", "a@example.com", "a@sub.example.org", "a@host.test",
    ]
    blocked = [PERSONAL, "someone" + "@openai.com", "a" + "@example.com.co", "a" + "@notexample.com", "a@DESKTOP-1.(none)", ""]
    assert all(gate.is_allowed_email(a) for a in allowed)
    assert not any(gate.is_allowed_email(a) for a in blocked)

    clean = (
        "Co-authored-by: Codex <codex@openai.com>\n" r'"\ncodex@openai.com"' " codex@openai.com으로 "
        "git@github.com:o/r.git icon@2x.png actions/checkout@v7 @pytest.mark.skip"
    )
    assert gate.scan_text(clean) == []
    for leak in (PERSONAL, PERSONAL.replace("@", "%40"), f"메일:{PERSONAL}으로", "홍길동" + "@" + "naver.com"):
        assert [r for r, _ in gate.scan_text(leak)] == ["personal_email"], "missed an address form"


def test_home_path_rules_separate_real_homes_from_synthetic_paths():
    name = "janeroe"
    leaks = [
        HOME, HOME.replace("\\", "\\\\"), HOME.replace("\\", "/"), "/c/Users/" + name, "/mnt/c/Users/" + name,
        "/home/" + name + "/x", "file:///home/" + name, "D--Users-" + name + "--claude", "C:\\Users\\" + "홍길동",
    ]
    for text in leaks:
        assert "personal_home_path" in {r for r, _ in gate.scan_text(text)}, "missed a home path form"
    for text in (
        "C:/home/.gemini/skills", "C:/home/project/x", r"C:\Users\<USER>\x", "%USERPROFILE%\\x", r"C:\Users\username",
        "/home/user/x", "/Users/runner/work", r"D:\Works\outputs\sample", "https://example.com/home/page", "http://home/page",
    ):
        assert gate.scan_text(text) == [], text


def test_secret_rules_catch_tokens_but_not_placeholders():
    assert [r for r, _ in gate.scan_text(f"x={TOKEN}")] == ["github_token"]
    assert "url_credentials" in {r for r, _ in gate.scan_text("https://me:" + "s3cr3tvalue" + "@git.corp.io/x")}
    assert gate.scan_text("AKIA" + "IOSFODNN7EXAMPLE " + "ghp_" + "x" * 30) == []


def test_email_in_an_image_name_is_not_a_scale_suffix():
    assert gate.scan_text("avatar@2x.png") == []
    assert gate.scan_path("avatar-" + PERSONAL + ".png", NO_ACCOUNTS) == {"personal_email"}
    assert not gate.is_allowed_email(PERSONAL + "@users.noreply.github.com")


def test_unprefixed_secrets_local_identity_and_session_ids_are_blocked(repo):
    value = "R2s3a5D9" * 3
    for key in ("CUSTOM_API_KEY", "access_token", "password", "client_secret"):
        rules = {r for r, _ in gate.scan_text(f'"{key}": "{value}"')}
        assert "secret_assignment" in rules
    for prefix in ("t", "u", "w", "ctl"):
        assert gate.scan_text(prefix + "-" + "a0123bc456de") == [("session_id", 0)]
    tip = repo.commit()
    assert {f.where.split()[-2] for f in _push(PUBLIC, tip, accounts=frozenset({"dev"}))
            if f.rule == "local_account_name"} == {"author", "committer"}


def test_public_push_reports_every_location_including_removed_content(repo):
    repo.commit({"ok.txt": "fine\n"})
    author = repo.commit(author=PERSONAL)
    committer = repo.commit(committer=PERSONAL)
    message = repo.commit(message=f"note\n\nSigned-off-by: J <{PERSONAL}>")
    body = repo.commit({"notes.md": f"one\npath {HOME}\n{TOKEN}\n"})
    named = repo.commit({f"log-{PERSONAL}.txt": "x\n", ".env": "A=1\n"})
    tip = repo.commit({"notes.md": None, f"log-{PERSONAL}.txt": None, ".env": None}, message="remove leaks")

    found = _push(PUBLIC, tip)
    wheres = {(f.rule, f.where) for f in found}
    blob = repo.head(f"{body}:notes.md")[:12]
    assert wheres == {
        ("personal_email", f"commit {author[:12]} author"),
        ("personal_email", f"commit {committer[:12]} committer"),
        ("personal_email", f"commit {message[:12]} message"),
        ("personal_home_path", f"file 'notes.md' (blob {blob}) line 2"),
        ("github_token", f"file 'notes.md' (blob {blob}) line 3"),
        ("personal_email", f"file name in commit {named[:12]}"),
        ("private_file", f"file name in commit {named[:12]}"),
    }


def test_merging_private_main_into_the_public_branch_is_blocked(repo):
    private_root = repo.commit({"old.txt": "old\n"}, author=PERSONAL)
    repo.git("checkout", "-q", "--orphan", "public")
    snapshot = repo.commit({"old.txt": "new\n"}, message="public snapshot")
    assert _push(PUBLIC, snapshot) == []

    repo.git("merge", "-q", "--no-edit", "--allow-unrelated-histories", "-X", "ours", "main")
    assert "personal_email" in _rules(_push(PUBLIC, repo.head(), snapshot))
    # The lineage rule holds even if every identity in the private history were clean.
    lineage = _push(PUBLIC, repo.head(), snapshot, private_roots=frozenset({private_root}))
    assert ("private_history", f"commit {private_root[:12]}") in lineage


def test_lineage_rule_blocks_clean_private_history_on_every_remote(repo):
    root = frozenset({repo.commit({"a.txt": "a\n"})})
    tip = repo.commit({"a.txt": "b\n"})
    assert _rules(_push(PUBLIC, tip, private_roots=root)) == {"private_history"}
    assert _rules(_push(RETIRED, tip, private_roots=root)) == {"private_history"}


def test_tracking_refs_never_exempt_old_commits_from_inspection(repo):
    old = repo.commit({"a.txt": "a\n"}, author=PERSONAL)
    repo.git("remote", "add", "origin", RETIRED)
    repo.git("update-ref", "refs/remotes/origin/main", old)
    clean = repo.commit({"a.txt": "b\n"})
    assert "personal_email" in _rules(_push(RETIRED, clean, ref="refs/heads/feat/new"))

    leaking = repo.commit({"a.txt": f"{PERSONAL}\n"}, author=PERSONAL)
    assert {f.where.split()[0] for f in _push(RETIRED, leaking, old)} == {"commit", "file"}

    # Changing the configured origin must not change the result either.
    repo.git("remote", "set-url", "origin", PUBLIC)
    assert "personal_email" in _rules(_push(RETIRED, clean, ref="refs/heads/feat/new"))


def test_file_added_only_by_a_merge_commit_is_checked(repo):
    repo.commit({"a.txt": "a\n"})
    repo.git("checkout", "-q", "-b", "side")
    repo.commit({"b.txt": "b\n"})
    repo.git("checkout", "-q", "main")
    repo.commit({"c.txt": "c\n"})
    repo.git("merge", "-q", "--no-commit", "--no-ff", "side")
    merge = repo.commit({".state/session.json": "{}\n"}, message="merge")
    assert ("private_file", f"file name in commit {merge[:12]}") in _push(PUBLIC, merge)


def test_annotated_tag_and_ref_name_are_checked(repo):
    repo.commit({"a.txt": "a\n"})
    repo.git("tag", "-a", "v1", "-m", f"by {PERSONAL}", committer=PERSONAL)
    found = _push(PUBLIC, repo.head("refs/tags/v1"), ref=f"refs/heads/{PERSONAL}")
    assert {f.where.split(" ", 2)[-1] if f.where.startswith("tag") else f.where for f in found} == {
        "tagger", "message", "remote ref name",
    }


def test_encoded_and_compressed_files_are_not_silently_accepted(repo):
    tip = repo.commit({
        "bom.txt": f"메일 {PERSONAL}\r\n".encode("utf-16"),
        "wide.bin": b"\x00\x01" + PERSONAL.encode("utf-16-le") + b"\x00\x02",
        "c.bin": b"\x00abc\x00" + TOKEN.encode() + b"\x00",
        "a.zip": b"PK\x03\x04rest",
        "icon.png": b"\x89PNG\r\n\x1a\n\x00\x00a" + b"@b.cd\x00",
    })
    found = {(f.where.split("'")[1], f.rule) for f in _push(PUBLIC, tip)}
    assert found == {
        ("bom.txt", "personal_email"), ("wide.bin", "personal_email"),
        ("c.bin", "github_token"), ("a.zip", "uninspectable_archive"),
    }


def test_local_account_name_is_derived_at_run_time(repo):
    env = {"USERNAME": "JaneRoe", "USERPROFILE": HOME, "HOME": "/home/" + "jr"}
    assert gate.local_accounts(env, None) == {"janeroe"}
    assert gate.local_accounts(env, "janeroe") == frozenset()
    assert gate.local_accounts({"USERNAME": "runneradmin", "USER": "root"}, None) == frozenset()

    tip = repo.commit({"t.py": 'assert "janeroe" not in text\n', "u.txt": "xjaneroes janeroe@users.noreply.github.com\n"})
    found = _push(PUBLIC, tip, accounts=frozenset({"janeroe"}))
    assert [(f.rule, f.where.split("'")[1]) for f in found] == [("local_account_name", "t.py")]


def _run_script(stdin: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-I", "-B", str(SCRIPT), *args], input=stdin.encode(), capture_output=True, timeout=60,
    )


def test_command_output_never_contains_the_matched_text(repo):
    tip = repo.commit(
        {f"{PERSONAL}.txt": f"{TOKEN}\n{HOME}\n"}, message=f"hi {PERSONAL}", author=PERSONAL, committer=PERSONAL,
    )
    url = "https://me:" + "s3cr3tvalue" + "@example.net/r.git"
    cp = _run_script(f"refs/heads/main {tip} refs/heads/{PERSONAL} {ZERO}\n", "origin", url)
    out = (cp.stdout + cp.stderr).decode("utf-8")
    assert cp.returncode == 1 and "BLOCKED" in out and "<redacted name>" in out
    for secret in (PERSONAL, "jane.roe", TOKEN, "janeroe", "s3cr3tvalue"):
        assert secret not in out


def test_uninspectable_pushes_fail_closed(repo, tmp_path):
    tip = repo.commit({"a.txt": "a\n"})
    line = f"refs/heads/main {tip} refs/heads/main {ZERO}\n"
    assert _run_script(line, "origin", PUBLIC).returncode == 0
    assert _run_script("", "origin", PUBLIC).returncode == 0
    assert _run_script(f"(delete) {ZERO} refs/heads/old {tip}\n", "origin", PUBLIC).returncode == 0

    assert _run_script("garbage\n", "origin", PUBLIC).returncode == 1
    assert _run_script(line, "origin").returncode == 1
    assert _run_script(line.replace(tip, "1" * 40), "origin", PUBLIC).returncode == 1
    repo.git("tag", "blob-tag", repo.head("HEAD:a.txt"))
    assert _run_script(line.replace(tip, repo.head("blob-tag")), "origin", PUBLIC).returncode == 1

    repo.commit({"a.txt": "b\n"})
    repo.git("clone", "-q", "--depth", "1", repo.path.as_uri(), str(tmp_path / "shallow"))
    os.chdir(tmp_path / "shallow")
    for url in (PUBLIC, RETIRED):
        cp = _run_script(line.replace(tip, repo.head()), "origin", url)
        assert cp.returncode == 1 and b"shallow" in cp.stderr


def test_ordinary_git_push_runs_the_copied_hook(repo, tmp_path, monkeypatch):
    """Plain `git push` to a local bare repository, with the three files copied as documented in the hook."""
    monkeypatch.setenv("NEXUS_PYTHON", sys.executable)
    hooks = repo.path / ".git" / "hooks"
    hooks.mkdir(exist_ok=True)
    for source in (REPO_ROOT / ".githooks" / "pre-push", SCRIPT, REPO_ROOT / "scripts" / "check_repository.py"):
        shutil.copyfile(source, hooks / source.name)
    (hooks / "pre-push").chmod(0o755)
    repo.git("init", "-q", "--bare", str(tmp_path / "remote.git"))
    repo.git("remote", "add", "pub", str(tmp_path / "remote.git"))

    clean = repo.commit({"a.txt": "a\n"})
    repo.git("push", "-q", "pub", "main")
    repo.commit({"a.txt": "b\n"}, author=PERSONAL)
    blocked = repo.git("push", "pub", "main", check=False)
    assert blocked.returncode != 0 and b"personal_email" in blocked.stderr
    assert repo.git("ls-remote", "pub", "refs/heads/main").stdout.split()[0].decode() == clean

    (hooks / "pre_push_check.py").unlink()
    assert b"not found" in repo.git("push", "pub", "main", check=False).stderr


def test_hook_is_portable_shell():
    raw = (REPO_ROOT / ".githooks" / "pre-push").read_bytes()
    assert raw.startswith(b"#!/bin/sh\n") and b"\r" not in raw


@pytest.mark.skipif(not (REPO_ROOT / ".git").exists(), reason="requires a git checkout")
def test_current_repository_files_are_publishable():
    listed = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=REPO_ROOT, capture_output=True, check=True,
    ).stdout.decode("utf-8")
    bad = []
    for rel in filter(None, listed.split("\0")):
        path = REPO_ROOT / rel
        if path.is_file():
            bad += [(rule, rel) for rule in gate.scan_path(rel, NO_ACCOUNTS)]
            bad += [tuple(f) for f in gate._scan_blob("working-tree", path.read_bytes(), ascii(rel), NO_ACCOUNTS)]
    assert bad == []
