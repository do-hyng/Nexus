"""Pre-push privacy gate for Nexus (called by .githooks/pre-push).

Scans what a push would publish: author/committer/tagger, messages, ref names, file
names and file contents. Check the entire reachable history for every destination,
including former remotes. Never publish legacy private ancestry.

Standard library only (Python 3.10+), offline by default. The optional public
merge check sends no local data. Output never contains matched text.
Anything that cannot be inspected blocks the push.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import urllib.request
from collections import Counter
from collections.abc import Callable, Iterator
from functools import cache
from pathlib import Path
from typing import NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_repository import _FORBIDDEN_FILE_RE, _SAFE_HOME_NAMES, _SECRET_RULES, ensure_python_version  # noqa: E402

PUBLIC_OWNER = "do-hyng"
PUBLIC_REPO = f"{PUBLIC_OWNER}/Nexus"
# Reject private ancestry without publishing a private commit ID in the distribution.
_PRIVATE_ROOT_DIGEST = "745b4006bc0ca7c4bc8e33622b1953fd9465cf7c356de5f020a432942c96047e"

MAX_REPORTED = 30

_OID_RE = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
_DIFF_HEADER_RE = re.compile(r"^([0-9a-f]{40,64})(?: \(from [0-9a-f]+\))?$")
_IDENTITY_RE = re.compile(r"^(.*?) ?<([^<>]*)> -?\d+ [+-]\d{4}$")
_GITHUB_URL_RE = re.compile(
    r"^(?:https://(?:[^@/\s]+@)?github\.com/|ssh://git@github\.com/|git@github\.com:)"
    r"([A-Za-z0-9-]+)/([A-Za-z0-9._-]+?)(?:\.git)?/?$",
    re.IGNORECASE,
)

# Shared attribution and service addresses; none of them identifies a person.
_SHARED_EMAILS = frozenset({
    "codex@openai.com",
    "noreply@anthropic.com",
    "noreply@github.com",
    "git@github.com",
})
_RESERVED_DOMAIN_RE = re.compile(r"(?:^|\.)(?:example\.(?:com|net|org)|example|test|invalid|localhost)$")
_AT_RE = re.compile(r"@|%40")
_LOCAL_TAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+$")
_DOMAIN_RE = re.compile(r"(?:[A-Za-z0-9-]{1,63}\.)+[A-Za-z]{2,24}")
_SCALE_SUFFIX = re.compile(r"\d+(?:\.\d+)?x\.(?:png|jpe?g|gif|svg|webp|ico)", re.IGNORECASE)
_NEXUS_ID = re.compile(r"(?<![\w-])(?:t|u|w|ctl)-[a-f0-9]{12}\b")

_EXTRA_SECRET_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("secret_assignment", re.compile(
        r"""(?i)\b(?:[a-z0-9]+_)*(?:api[_-]?key|access[_-]?token|auth[_-]?token|password|client[_-]?secret)"""
        r"""["']?\s*[:=]\s*["']?([a-z0-9_./+=-]{15,512})""")),
    ("private_key_header", re.compile(r"-----BEGIN ENCRYPTED[ ]PRIVATE KEY-----")),
    ("google_oauth", re.compile(r"\b(?:ya29\.|GOCSPX-)[A-Za-z0-9_-]{20,}")),
    ("slack_token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{20,}")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{10,2000}\.eyJ[A-Za-z0-9_-]{10,4000}\.[A-Za-z0-9_-]{10,}")),
    ("url_credentials", re.compile(r"\bhttps?://[^\s/:@'\"<>]{1,128}:([^\s/:@'\"<>{}$%]{6,256})@(?!example\.)[A-Za-z0-9]")),
)
_PLACEHOLDER_RE = re.compile(r"example|placeholder|redacted|dummy|synthetic|your[-_]", re.IGNORECASE)

_NAME = r"([\w\ufffd][\w\ufffd.-]*)"
_HOME_RULES = (
    re.compile(r"[A-Za-z]:[\\/]+Users[\\/]+" + _NAME, re.IGNORECASE),
    re.compile(r"(?<![\w.-])(?:/mnt)?/[A-Za-z]/Users/" + _NAME),
    re.compile(r"(?<![A-Za-z0-9])[A-Za-z]--Users-([\w\ufffd]+)"),  # provider project slugs
)
_POSIX_HOME_RE = re.compile(r"(?<![\w.-])/(?:home|Users)/" + _NAME)
_HTTP_VERB_BEFORE_RE = re.compile(r"(?:^|[\s`\"'(])(?:GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)[ \t]+$")
_HOME_IN_TREE_RE = re.compile(r"^(?:[A-Za-z]/)?(?:Users|home)/" + _NAME + "/")
_SAFE_NAMES = _SAFE_HOME_NAMES | {
    "account", "alice", "bob", "codespace", "name", "runner", "shared", "someone", "someuser",
    "test", "tester", "testuser", "ubuntu", "vscode", "you", "your-name", "yourname",
}
# Account names too generic to search for as a bare word.
_GENERIC_ACCOUNTS = _SAFE_NAMES | {"admin", "administrator", "claude", "codex", "gemini", "nexus", "owner", "root"}

_PRIVATE_FILE_RE = re.compile(
    r"(?:^|/)(?:\.runtime|\.state)/|^config\.json$"
    r"|(?:^|/)(?:\.?credentials\.json|secrets\.json|oauth_creds\.json|\.npmrc|\.pypirc|\.netrc|\.git-credentials)$",
    re.IGNORECASE,
)
# Compressed containers hide their text from this scan.
_OPAQUE_MAGIC = (b"PK\x03\x04", b"\x1f\x8b", b"7z\xbc\xaf\x27\x1c", b"\xfd7zXZ\x00", b"BZh", b"Rar!", b"\x28\xb5\x2f\xfd", b"%PDF-")
_UTF16_RUN_RE = re.compile(rb"(?:[\x20-\x7e]\x00){6,}")


class CheckError(Exception):
    """The push could not be inspected. Messages must not contain repository text."""


class Finding(NamedTuple):
    rule: str
    where: str


class Update(NamedTuple):
    local_oid: str
    remote_ref: str
    remote_oid: str


# --- text rules -------------------------------------------------------------

def is_allowed_email(address: str) -> bool:
    local, _, domain = address.lower().rpartition("@")
    if not local or "@" in local or any(c.isspace() for c in address):
        return False
    return (
        f"{local}@{domain}" in _SHARED_EMAILS
        or domain == "users.noreply.github.com"
        or _RESERVED_DOMAIN_RE.search(domain) is not None
    )


def _emails(text: str, binary: bool) -> Iterator[tuple[int, int, bool]]:
    """Yield (start, end, allowed) for each email-shaped string."""
    for at in _AT_RE.finditer(text):
        domain_m = _DOMAIN_RE.match(text, at.end(), at.end() + 255)
        if domain_m is None or _SCALE_SUFFIX.fullmatch(domain_m.group()):
            continue
        before = text[max(0, at.start() - 64):at.start()]
        local_m = _LOCAL_TAIL_RE.search(before)
        local = local_m.group() if local_m else ""
        if not local and not (before and before[-1].isalnum()):
            continue
        domain = domain_m.group()
        if binary and (len(local) < 3 or len(domain.split(".")[-2]) < 3):
            continue  # random bytes
        allowed = is_allowed_email(f"{local}@{domain}")
        if not allowed and local[:1] in ("n", "r", "t") and before[:-len(local)].endswith("\\"):
            allowed = is_allowed_email(f"{local[1:]}@{domain}")  # "\n" escape in source text
        yield at.start() - len(local), domain_m.end(), allowed


def _is_placeholder(value: str) -> bool:
    return bool(_PLACEHOLDER_RE.search(value)) or len(set(value[-16:])) <= 2


def _homes(text: str) -> Iterator[re.Match[str]]:
    for pattern in _HOME_RULES:
        yield from pattern.finditer(text)
    for m in _POSIX_HOME_RE.finditer(text):
        before = text[max(0, m.start() - 3):m.start()]
        # "C:/home/..." is an ordinary Windows folder and "http://home/..." is a host.
        if re.search(r"(?:^|[^A-Za-z0-9])[A-Za-z]:$", before) or before.endswith(":/"):
            continue
        line_start = text.rfind("\n", 0, m.start()) + 1
        if _HTTP_VERB_BEFORE_RE.search(text[line_start:m.start()]):
            continue
        yield m


def scan_text(text: str, accounts: frozenset[str] = frozenset(), *, binary: bool = False) -> list[tuple[str, int]]:
    """Return (rule, offset) pairs. Callers must never print the text at the offset."""
    found: list[tuple[str, int]] = []
    found.extend(("session_id", m.start()) for m in _NEXUS_ID.finditer(text))
    for rule, pattern in (*_SECRET_RULES, *_EXTRA_SECRET_RULES):
        for m in pattern.finditer(text):
            if rule == "private_key_header" or not _is_placeholder(m.group(m.lastindex or 0)):
                found.append((rule, m.start()))
    allowed_spans: list[tuple[int, int]] = []
    for start, end, allowed in _emails(text, binary):
        if allowed:
            allowed_spans.append((start, end))
        else:
            found.append(("personal_email", start))
    for m in _homes(text):
        name = m.group(1).rstrip(".").lower()
        if name not in _SAFE_NAMES and set(name) != {"x"}:
            found.append(("personal_home_path", m.start()))
    for account in accounts:
        for m in re.finditer(rf"(?<![A-Za-z0-9]){re.escape(account)}(?![A-Za-z0-9])", text, re.IGNORECASE):
            if not any(start <= m.start() < end for start, end in allowed_spans):
                found.append(("local_account_name", m.start()))
    return found


def scan_path(path: str, accounts: frozenset[str]) -> set[str]:
    rules = {rule for rule, _ in scan_text(path, accounts)}
    home = _HOME_IN_TREE_RE.match(path)
    if home and home.group(1).lower() not in _SAFE_NAMES:
        rules.add("personal_home_path")
    base = path.rsplit("/", 1)[-1]
    if _PRIVATE_FILE_RE.search(path) or (_FORBIDDEN_FILE_RE.match(base) and base.lower() != ".env.example"):
        rules.add("private_file")
    return rules


def local_accounts(env: dict[str, str], owner: str | None) -> frozenset[str]:
    """Names of the account running the push, so it never has to be written in this repository."""
    names = {env.get(key, "") for key in ("USERNAME", "USER", "LOGNAME")}
    names |= {re.split(r"[\\/]", env.get(key, "").rstrip("\\/"))[-1] for key in ("USERPROFILE", "HOME")}
    owners = {(owner or "").lower(), PUBLIC_OWNER}
    return frozenset(
        n.lower() for n in names if len(n) >= 4 and n.lower() not in _GENERIC_ACCOUNTS and n.lower() not in owners
    )


# --- git access -------------------------------------------------------------

def _git_env() -> dict[str, str]:
    # Inspect the real objects, and never fetch missing ones.
    return {**os.environ, "GIT_NO_REPLACE_OBJECTS": "1", "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"}


def _git(args: list[str], stdin: str = "") -> bytes:
    cp = subprocess.run(["git", *args], input=stdin.encode(), capture_output=True, env=_git_env())
    if cp.returncode != 0:
        raise CheckError(f"git {args[0]} failed (exit {cp.returncode})")
    return cp.stdout


class ObjectReader:
    def __enter__(self) -> ObjectReader:
        self._proc = subprocess.Popen(
            ["git", "cat-file", "--batch"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=_git_env(),
        )
        return self

    def __exit__(self, *exc: object) -> None:
        self._proc.kill()
        self._proc.communicate()

    def read(self, oid: str) -> tuple[str, bytes]:
        assert self._proc.stdin is not None and self._proc.stdout is not None
        if not _OID_RE.fullmatch(oid):
            raise CheckError("invalid Git object identifier")
        self._proc.stdin.write(oid.encode() + b"\n")
        self._proc.stdin.flush()
        header = self._proc.stdout.readline().split()
        if len(header) != 3 or not header[2].isdigit():
            raise CheckError(f"object {oid[:12]} is not available locally")
        size = int(header[2])
        data = self._proc.stdout.read(size)
        if len(data) != size or self._proc.stdout.read(1) != b"\n":
            raise CheckError(f"object {oid[:12]} could not be read completely")
        return header[1].decode(), data


def github_repo(url: str) -> str | None:
    m = _GITHUB_URL_RE.match(url.strip())
    return f"{m.group(1)}/{m.group(2)}".lower() if m else None


def parse_updates(raw: str) -> list[Update]:
    """Read the pre-push stdin protocol and drop ref deletions, which publish nothing."""
    updates = []
    for line in raw.splitlines():
        parts = line.rsplit(" ", 3)
        if len(parts) != 4 or not _OID_RE.match(parts[1]) or not _OID_RE.match(parts[3]):
            raise CheckError("unexpected pre-push input")
        if set(parts[1]) != {"0"}:
            updates.append(Update(parts[1], parts[2], parts[3]))
    return updates


# --- opt-in verification of an existing public merge -------------------------

def _github_public(path: str):
    """Anonymous requests to fixed public listings. No redirects, auth or local input."""
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    client = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)
    request = urllib.request.Request("https://api.github.com" + path, headers={"User-Agent": "Nexus-public-merge"})
    with client.open(request, timeout=10) as response:
        return json.load(response)


def _listing(path: str) -> Iterator[dict]:
    for page in range(1, 11):
        rows = _github_public(f"/repos/{PUBLIC_REPO}/{path}&per_page=100&page={page}")
        yield from rows
        if len(rows) < 100:
            return
    raise CheckError("public listing limit reached; author verification incomplete")


def _public_merges() -> dict[str, tuple[str, str]]:
    """Bind each verified public author to just the signed squash commit it belongs to."""
    owner = _github_public("/users/" + PUBLIC_OWNER)
    if owner["login"] != PUBLIC_OWNER or not owner["name"] or not isinstance(owner["id"], int):
        raise CheckError("cannot verify the public owner")
    address = f"{owner['id']}+{PUBLIC_OWNER}@users.noreply.github.com"
    merged = {
        pr["merge_commit_sha"]: pr["number"]
        for pr in _listing("pulls?state=closed&base=main")
        if pr["merged_at"] and pr["base"]["ref"] == "main" and (pr["user"] or {}).get("id") == owner["id"]
        and pr["base"]["repo"]["full_name"] == PUBLIC_REPO and pr["base"]["repo"]["private"] is False
        and pr["base"]["repo"]["owner"]["id"] == owner["id"]
    }
    authors = {}
    for row in _listing("commits?sha=main"):
        oid = row["sha"]
        if oid not in merged:
            continue
        info = row["commit"]
        signature = info["verification"]
        if (
            len(row["parents"]) == 1
            and info["message"].splitlines()[0].endswith(f" (#{merged[oid]})")
            and signature["verified"] is True and signature["reason"] == "valid"
            and (row["committer"] or {}).get("login") == "web-flow"
            and info["committer"]["name"] == "GitHub" and info["committer"]["email"] == "noreply@github.com"
            and (row["author"] or {}).get("id") == owner["id"]
            and info["author"]["name"] == owner["name"] and info["author"]["email"] == address
        ):
            authors[oid] = (owner["name"], address)
    return authors


def _verified_authors(repo: str | None) -> dict[str, tuple[str, str]]:
    if repo != PUBLIC_REPO.lower():
        return {}
    opt_in = _git(["config", "--local", "--type=bool", "--default=false", "--get", "nexus.verifyPublicMerges"])
    if opt_in.strip() != b"true":
        return {}
    try:
        return _public_merges()
    except Exception as exc:
        raise CheckError("cannot verify the public merge; check GitHub access and retry") from exc


# --- object checks ----------------------------------------------------------

def _scan_metadata(kind: str, oid: str, data: bytes, accounts: frozenset[str],
                   public: Callable[[], dict[str, tuple[str, str]]] | None = None) -> Iterator[Finding]:
    where = f"{kind} {oid[:12]}"
    header, _, message = data.decode("utf-8", "replace").partition("\n\n")
    rest = []
    for line in header.split("\n"):
        role, _, value = line.partition(" ")
        if role not in ("author", "committer", "tagger"):
            rest.append(line)
            continue
        m = _IDENTITY_RE.match(value)
        if m is None or not is_allowed_email(m.group(2)):
            yield Finding("personal_email", f"{where} {role}")
        # The display name is chosen by the author, so only leaks inside it count.
        for rule, _pos in scan_text(m.group(1) if m else "", accounts):
            if (rule == "local_account_name" and kind == "commit" and role == "author" and m
                    and public and public().get(oid) == (m.group(1), m.group(2))):
                continue
            yield Finding(rule, f"{where} {role} name")
    for label, text in (("header", "\n".join(rest)), ("message", message)):
        for rule, _pos in scan_text(text, accounts):
            yield Finding(rule, f"{where} {label}")


def _scan_blob(oid: str, data: bytes, shown_path: str, accounts: frozenset[str]) -> Iterator[Finding]:
    where = f"file {shown_path} (blob {oid[:12]})"
    if data.startswith(_OPAQUE_MAGIC):
        yield Finding("uninspectable_archive", where)
        return
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        views = [(data.decode("utf-16", "replace"), False)]
    elif b"\x00" in data:
        wide = b"\n".join(_UTF16_RUN_RE.findall(data)).replace(b"\x00", b"")
        views = [(data.replace(b"\x00", b" ").decode("utf-8", "replace"), True), (wide.decode("ascii"), True)]
    else:
        views = [(data.decode("utf-8", "replace"), False)]
    for text, binary in views:
        for rule, pos in scan_text(text, accounts, binary=binary):
            line = "" if binary else f" line {text.count(chr(10), 0, pos) + 1}"
            yield Finding(rule, where + line)


def check_push(
    url: str,
    updates: list[Update],
    *,
    accounts: frozenset[str] | None = None,
    private_roots: frozenset[str] = frozenset(),
) -> list[Finding]:
    """Inspect every object the push would publish. Raises CheckError when that is impossible."""
    repo = github_repo(url)
    if accounts is None:
        accounts = local_accounts(dict(os.environ), repo.split("/")[0] if repo else None)
    findings: list[Finding] = []
    for u in updates:
        findings += [Finding(rule, "remote ref name") for rule, _ in scan_text(u.remote_ref, accounts)]
    if not updates:
        return findings

    if _git(["rev-parse", "--is-shallow-repository"]).strip() != b"false":
        raise CheckError("shallow clone: the complete history is required for this remote")

    @cache
    def verified_authors():
        return _verified_authors(repo)

    with ObjectReader() as reader:
        done: set[str] = set()
        for u in updates:  # annotated tags, possibly nested, down to their commit
            oid = u.local_oid
            kind, data = reader.read(oid)
            while kind == "tag":
                if oid not in done:
                    done.add(oid)
                    findings += _scan_metadata(kind, oid, data, accounts)
                oid = data.split(b"\n", 1)[0].removeprefix(b"object ").decode()
                kind, data = reader.read(oid)
            if kind != "commit":
                raise CheckError("only branches and tags that point to commits can be inspected")

        # A remote name, reported old tip or local tracking ref cannot prove privacy.
        revs = "".join(f"{u.local_oid}\n" for u in updates)
        names: dict[str, str] = {}
        for line in _git(["rev-list", "--objects", "--stdin"], revs).decode("utf-8", "replace").splitlines():
            oid, _, name = line.partition(" ")
            names.setdefault(oid, name)

        commits: list[str] = []
        for oid, name in names.items():
            if oid in done:
                continue
            kind, data = reader.read(oid)
            if kind in ("commit", "tag"):
                if kind == "commit":
                    commits.append(oid)
                findings += _scan_metadata(kind, oid, data, accounts, verified_authors)
            elif kind == "blob":
                shown = "<redacted name>" if scan_path(name, accounts) else ascii(name)
                findings += _scan_blob(oid, data, shown, accounts)

    for oid in commits:
        if oid in private_roots or hashlib.sha256(oid.encode("ascii")).hexdigest() == _PRIVATE_ROOT_DIGEST:
            findings.append(Finding("private_history", f"commit {oid[:12]}"))

    # rev-list names each blob once, so collect every added or changed path separately.
    if commits:
        raw = _git(
            ["diff-tree", "--stdin", "--root", "-m", "-r", "-z", "--no-renames", "--name-only", "--diff-filter=d"],
            "".join(f"{oid}\n" for oid in commits),
        )
        commit_set, current, seen = set(commits), "", set()
        for token in raw.decode("utf-8", "replace").split("\0"):
            header = _DIFF_HEADER_RE.match(token.strip())
            if header and header.group(1) in commit_set:
                current = header.group(1)
            elif token and token not in seen:
                seen.add(token)
                findings += [Finding(r, f"file name in commit {current[:12]}") for r in sorted(scan_path(token, accounts))]
    return list(dict.fromkeys(findings))


# --- entry point ------------------------------------------------------------

def _report(findings: list[Finding]) -> None:
    out = [f"[nexus-push-check] BLOCKED: {len(findings)} finding(s). Matched text is hidden."]
    out += [f"  {f.rule}: {f.where}" for f in findings[:MAX_REPORTED]]
    if len(findings) > MAX_REPORTED:
        counts = ", ".join(f"{rule}={n}" for rule, n in sorted(Counter(f.rule for f in findings).items()))
        out.append(f"  ... {len(findings) - MAX_REPORTED} more ({counts})")
    rules = {f.rule for f in findings}
    if "private_history" in rules:
        out.append("  Publish a separate snapshot; never merge or push the private main to this remote.")
    if any(f.rule == "personal_email" and f.where.endswith(("author", "committer", "tagger")) for f in findings):
        out.append("  Use a GitHub noreply address as this repository's user.email and recreate the commits.")
    out.append("  Removing the text in a later commit is not enough: the pushed commits must not contain it.")
    sys.stderr.write("\n".join(out) + "\n")


def main(argv: list[str] | None = None) -> int:
    ensure_python_version()
    args = sys.argv[1:] if argv is None else argv
    try:
        if len(args) != 2:
            raise CheckError("expected <remote-name> <remote-url> from git")
        findings = check_push(args[1], parse_updates(sys.stdin.buffer.read().decode("utf-8", "replace")))
    except CheckError as exc:
        sys.stderr.write(f"[nexus-push-check] BLOCKED: {exc}\n")
        return 1
    except Exception as exc:  # fail closed without echoing data that may be private
        sys.stderr.write(f"[nexus-push-check] BLOCKED: internal error ({type(exc).__name__})\n")
        return 1
    if findings:
        _report(findings)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
