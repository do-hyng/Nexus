"""Repository hygiene, documentation, version, PR metadata, and bounded secret checks.

Uses the Python standard library only (Python 3.10+). Does not contact network
services, GitHub, or provider CLIs, and never outputs matched secret text.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote

MIN_PYTHON = (3, 10)
REPO_ROOT = Path(__file__).resolve().parent.parent

REQUIRED_FILES = (
    "README.md",
    "README.ko.md",
    "AGENTS.md",
    "CONTRIBUTING.md",
    "CONTRIBUTING.ko.md",
    "CHANGELOG.md",
    "LICENSE.md",
    "SECURITY.md",
    "CODE_OF_CONDUCT.md",
    ".gitattributes",
    ".gitignore",
    ".githooks/pre-push",
    ".github/CODEOWNERS",
    ".github/pull_request_template.md",
    ".github/workflows/ci.yml",
    ".github/workflows/release.yml",
    "docs/README_RULES.md",
    "docs/README_TEMPLATE.md",
    "docs/RELEASING.md",
    "docs/ARCHITECTURE.md",
    "docs/images/workspace.png",
    "scripts/pre_push_check.py",
    "scripts/check_repository.py",
    "scripts/install_hooks.py",
    "scripts/run_tests.py",
    "scripts/verify_release.py",
    "scripts/publish.py",
    "packaging/windows/build.py",
    "packaging/windows/msi.py",
    "packaging/windows/test_installer.ps1",
    "requirements.txt",
    "requirements-build.txt",
    "nexus_desktop/__main__.py",
    "nexus_terminal/__main__.py",
    "nexus-terminal.cmd",
    "nexus_desktop/README.md",
    "nexus_desktop/README.ko.md",
    "nexus_terminal/README.md",
    "nexus_terminal/README.ko.md",
)
REQUIRED_PR_HEADINGS = ("## Changes", "## Verification", "## Release impact")

_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
_MD_LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)

_SKIP_DIRS = frozenset(
    {
        ".git",
        ".runtime",
        ".state",
        ".venv",
        "venv",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        "inputs",
    }
)

_FORBIDDEN_FILE_RE = re.compile(
    r"^(?:\.env(?:\..+)?|.*\.pem|.*\.key|id_rsa(?:\..*)?|id_ed25519(?:\..*)?)$",
    re.IGNORECASE,
)

# High-confidence secret patterns only; matched text is NEVER emitted in output.
_SECRET_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private_key_header", re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----")),
    ("anthropic_api_key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}\b")),
    ("openai_api_key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{24,}\b")),
    ("github_token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b")),
    ("github_pat", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
)

_PERSONAL_HOME_RE = re.compile(r"(?:^|[^A-Za-z0-9_])C:[\\/]Users[\\/]([A-Za-z0-9._-]+)", re.IGNORECASE)
_SAFE_HOME_NAMES = frozenset({"user", "username", "example", "public", "default", "runneradmin"})
_MAX_SCAN_BYTES = 1024 * 1024


def ensure_python_version() -> None:
    if sys.version_info < MIN_PYTHON:
        req = ".".join(str(x) for x in MIN_PYTHON)
        cur = ".".join(str(x) for x in sys.version_info[:3])
        raise SystemExit(f"Python {req}+ is required (running {cur}).")


def _strip_code_blocks(markdown: str) -> str:
    out: list[str] = []
    fence_char: str | None = None
    fence_len = 0
    for line in markdown.splitlines():
        s = line.lstrip()
        if fence_char is None:
            m = re.match(r"^(`{3,}|~{3,})", s)
            if m:
                fence_char = m.group(1)[0]
                fence_len = len(m.group(1))
                continue
            out.append(_INLINE_CODE_RE.sub("", line))
        else:
            if s.startswith(fence_char * fence_len) and s.strip(fence_char).strip() == "":
                fence_char = None
                fence_len = 0
    return "\n".join(out)


def _clean_link_target(raw: str) -> str:
    target = raw.strip()
    if target.startswith("<") and ">" in target:
        target = target[1 : target.index(">")].strip()
    else:
        target = re.split(r"\s+(?=[\"'])", target, maxsplit=1)[0].strip()
    return target


def _is_within(path: Path, root: Path) -> bool:
    base = os.path.normcase(os.path.realpath(str(root)))
    target = os.path.normcase(os.path.realpath(str(path)))
    try:
        return os.path.commonpath([base, target]) == base
    except ValueError:
        return False


def check_required_files(repo_root: Path) -> list[dict]:
    errors: list[dict] = []
    for rel in REQUIRED_FILES:
        if not (repo_root / rel).is_file():
            errors.append(
                {"check": "required_files", "path": rel, "message": f"missing required file: {rel}"}
            )
    return errors


def check_docs_links(repo_root: Path) -> list[dict]:
    errors: list[dict] = []
    md_files: list[Path] = []
    for name in ("README.md", "README.ko.md", "CONTRIBUTING.md", "AGENTS.md", "CHANGELOG.md"):
        p = repo_root / name
        if p.is_file():
            md_files.append(p)
    docs_dir = repo_root / "docs"
    if docs_dir.is_dir():
        md_files.extend(sorted(docs_dir.rglob("*.md")))

    for extra in ("nexus_desktop", "nexus_terminal", ".github"):
        md_files.extend(sorted((repo_root / extra).rglob("*.md")))
    md_files.extend(
        repo_root / name
        for name in ("CONTRIBUTING.ko.md", "SECURITY.md", "CODE_OF_CONDUCT.md", "LICENSE.md")
        if (repo_root / name).is_file()
    )
    for md_path in md_files:
        rel_md = md_path.relative_to(repo_root).as_posix()
        is_template = rel_md == "docs/README_TEMPLATE.md"
        try:
            text = md_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            errors.append({"check": "docs_links", "path": rel_md, "message": f"unreadable UTF-8 file: {exc}"})
            continue

        clean = _strip_code_blocks(text)
        for m in _MD_LINK_RE.finditer(clean):
            raw_match = m.group(1).strip()
            if is_template and (
                ("<" in raw_match and ">" in raw_match) or ("{" in raw_match and "}" in raw_match)
            ):
                continue
            raw = _clean_link_target(raw_match)
            if not raw or raw.startswith("#") or _SCHEME_RE.match(raw):
                continue
            path_only = unquote(raw.split("#", 1)[0].split("?", 1)[0].strip())
            if not path_only:
                continue
            if path_only.startswith("/") or re.match(r"^[A-Za-z]:", path_only):
                errors.append(
                    {
                        "check": "docs_links",
                        "path": rel_md,
                        "message": f"local markdown link must be relative: {raw!r}",
                    }
                )
                continue
            target = md_path.parent / path_only
            if not _is_within(target, repo_root):
                errors.append(
                    {
                        "check": "docs_links",
                        "path": rel_md,
                        "message": f"local markdown link escapes repository root: {raw!r}",
                    }
                )
                continue
            if not target.exists():
                errors.append(
                    {
                        "check": "docs_links",
                        "path": rel_md,
                        "message": f"broken local link {raw!r}",
                    }
                )
    return errors


def check_readme_freshness(repo_root: Path) -> list[dict]:
    """Require version-consistent guides, release notes and bidirectional language links."""
    errors = []
    version_file = (repo_root / "nexus_desktop/__init__.py").read_text(encoding="utf-8")
    version = re.search(r'^__version__ = "([0-9]+[.][0-9]+[.][0-9]+)"$', version_file, re.M)
    if not version:
        return [
            {"check": "version", "path": "nexus_desktop/__init__.py", "message": "Use a three-part version."}
        ]
    v = version[1]
    notes = f"docs/releases/v{v}.md"
    for path, expect in {
        "README.md": (
            "(README.ko.md)",
            "releases/latest",
            "Korean",
            "docs/images/workspace.png",
            "docs/images/usage-panel.png",
            "(CONTRIBUTING.md)",
        ),
        "README.ko.md": (
            "(README.md)",
            "releases/latest",
            "한국어",
            "docs/images/workspace.ko.png",
            "docs/images/usage-panel.ko.png",
            "(CONTRIBUTING.ko.md)",
        ),
        "CONTRIBUTING.md": ("CONTRIBUTING.ko.md", "README_RULES.md", "(#", "check"),
        "CONTRIBUTING.ko.md": ("CONTRIBUTING.md", "README_RULES.md", "(#", "check"),
        "nexus_desktop/README.ko.md": (v,),
        "CHANGELOG.md": (v, notes),
        notes: (v, "<details>", "한국어"),
    }.items():
        f = repo_root / path
        text = f.read_text(encoding="utf-8") if f.is_file() else ""
        if not all(key in text for key in expect):
            errors.append(
                {
                    "check": "guide",
                    "path": path,
                    "message": "Check the language links, version and release references.",
                }
            )
    return errors


def _extract_section(body: str, heading: str) -> str | None:
    lines = body.replace("\r\n", "\n").splitlines()
    start_idx: int | None = None
    for idx, line in enumerate(lines):
        if line.strip() == heading:
            start_idx = idx + 1
            break
    if start_idx is None:
        return None
    collected: list[str] = []
    for line in lines[start_idx:]:
        if line.startswith("## "):
            break
        collected.append(line)
    return "\n".join(collected)


def _meaningful_pr_text(section: str) -> str:
    cleaned = _HTML_COMMENT_RE.sub("", section)
    kept: list[str] = []
    for raw_line in cleaned.splitlines():
        s = raw_line.strip()
        if not s:
            continue
        if s.startswith("### "):
            continue
        if re.match(r"^-\s*\[\s*\]\s*", s):
            continue
        if s in ("-", "*", "- 명령: ``", "- 결과:", "- (변경 내용 기재)", "- 결과: (실제 결과 기재)"):
            continue
        if s.startswith("- (해당 시 기재"):
            continue
        kept.append(s)
    return "\n".join(kept)


def check_pr_body(body: str) -> list[dict]:
    errors: list[dict] = []
    if not body or not body.strip():
        return [{"check": "pr_body", "path": "pull_request.body", "message": "PR body is empty"}]
    for heading in REQUIRED_PR_HEADINGS:
        sec = _extract_section(body, heading)
        if sec is None:
            errors.append(
                {
                    "check": "pr_body",
                    "path": "pull_request.body",
                    "message": f"PR body is missing required heading: {heading}",
                }
            )
            continue
        meaningful = _meaningful_pr_text(sec)
        if len(re.sub(r"\s+", "", meaningful)) < 10:
            errors.append(
                {
                    "check": "pr_body",
                    "path": "pull_request.body",
                    "message": f"PR section {heading!r} must contain meaningful non-placeholder details",
                }
            )
    return errors


def check_pr_event(event_path: Path) -> list[dict]:
    if not event_path.is_file():
        return [{"check": "pr_body", "path": str(event_path), "message": "PR event file not found"}]
    try:
        data = json.loads(event_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [{"check": "pr_body", "path": str(event_path), "message": f"invalid PR event JSON: {exc}"}]
    pr = data.get("pull_request") if isinstance(data, dict) else None
    if not isinstance(pr, dict):
        return []
    body = str(pr.get("body") or "")
    title = str(pr.get("title") or "")
    errors = check_pr_body(body)
    if not re.fullmatch(
        r"(?:feat|fix|docs|test|chore|refactor|ci|build|perf|revert)(?:[(][a-z0-9_-]+[)])?!?: [A-Za-z][ -~]+",
        title,
    ) or re.search(r"[(]#\d+[)]$", title):
        errors.append(
            {
                "check": "pr_title",
                "path": "pull_request.title",
                "message": "Use an English conventional title without a PR suffix.",
            }
        )
    from pre_push_check import scan_text, local_accounts

    if scan_text(title + "\n" + body, local_accounts(dict(os.environ), None)):
        errors.append(
            {"check": "privacy", "path": "pull_request", "message": "Review the PR for private information."}
        )
    return errors


def check_secrets(repo_root: Path) -> list[dict]:
    """Bounded source secret exclusion check. Never outputs secret values."""
    errors: list[dict] = []
    for dirpath, dirnames, filenames in os.walk(repo_root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
        cur = Path(dirpath)
        for fname in sorted(filenames):
            fp = cur / fname
            rel = fp.relative_to(repo_root).as_posix()
            if _FORBIDDEN_FILE_RE.match(fname) and fname.lower() != ".env.example":
                errors.append(
                    {
                        "check": "secrets",
                        "path": rel,
                        "message": "forbidden secret or private key filename in source tree",
                    }
                )
                continue
            try:
                st = fp.stat()
            except OSError:
                continue
            if st.st_size == 0 or st.st_size > _MAX_SCAN_BYTES:
                continue
            try:
                raw = fp.read_bytes()
            except OSError:
                continue
            if b"\x00" in raw:
                continue
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                continue

            is_test = rel.startswith("tests/")
            for line_no, line in enumerate(text.splitlines(), 1):
                for rule_name, pattern in _SECRET_RULES:
                    if pattern.search(line):
                        errors.append(
                            {
                                "check": "secrets",
                                "path": rel,
                                "line": line_no,
                                "rule": rule_name,
                                "message": f"potential secret matched rule {rule_name!r} at {rel}:{line_no} (value redacted)",
                            }
                        )
                if not is_test:
                    for hm in _PERSONAL_HOME_RE.finditer(line):
                        acct = hm.group(1).lower()
                        if acct not in _SAFE_HOME_NAMES:
                            errors.append(
                                {
                                    "check": "secrets",
                                    "path": rel,
                                    "line": line_no,
                                    "rule": "personal_home_path",
                                    "message": f"hardcoded personal Windows user path at {rel}:{line_no} (value redacted)",
                                }
                            )
    return errors


def check_git_whitespace(repo_root: Path, diff_base: str) -> list[dict]:
    if not diff_base:
        return []
    try:
        cp = subprocess.run(
            ["git", "diff", "--check", f"{diff_base}..HEAD"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return [{"check": "whitespace", "path": "git", "message": f"git diff --check failed to run: {exc}"}]
    if cp.returncode == 0:
        return []
    detail = (cp.stdout or cp.stderr or "").strip().splitlines()[:20]
    return [
        {
            "check": "whitespace",
            "path": "git",
            "message": "whitespace errors detected in changed lines: " + "; ".join(detail),
        }
    ]


def run_checks(
    repo_root: Path,
    *,
    pr_event: Path | None = None,
    pr_body_file: Path | None = None,
    diff_base: str | None = None,
) -> dict:
    errors: list[dict] = []
    errors.extend(check_required_files(repo_root))
    errors.extend(check_docs_links(repo_root))
    errors.extend(check_readme_freshness(repo_root))
    errors.extend(check_secrets(repo_root))
    if pr_event is not None:
        errors.extend(check_pr_event(pr_event))
    if pr_body_file is not None:
        if not pr_body_file.is_file():
            errors.append(
                {"check": "pr_body", "path": str(pr_body_file), "message": "PR body file not found"}
            )
        else:
            errors.extend(check_pr_body(pr_body_file.read_text(encoding="utf-8")))
    if diff_base:
        errors.extend(check_git_whitespace(repo_root, diff_base))
    return {"ok": len(errors) == 0, "repo_root": str(repo_root), "error_count": len(errors), "errors": errors}


def main(argv: list[str] | None = None) -> int:
    ensure_python_version()
    parser = argparse.ArgumentParser(
        prog="check_repository.py",
        description="Verify Nexus repository structure, docs links, README sync, config example, PR body, and secret exclusions.",
    )
    parser.add_argument("--repo-root", type=Path, default=REPO_ROOT)
    parser.add_argument(
        "--pr-event", type=Path, default=None, help="GitHub event JSON path for pull_request body checks."
    )
    parser.add_argument(
        "--pr-body-file", type=Path, default=None, help="Markdown file containing a PR body to validate."
    )
    parser.add_argument(
        "--diff-base", default=None, help="Git base commit/ref for changed-line whitespace checks."
    )
    parser.add_argument("--json", action="store_true", help="Emit structured JSON report.")
    args = parser.parse_args(argv)

    report = run_checks(
        args.repo_root.resolve(),
        pr_event=args.pr_event,
        pr_body_file=args.pr_body_file,
        diff_base=args.diff_base,
    )

    if args.json:
        sys.stdout.write(json.dumps(report, ensure_ascii=True, indent=2) + "\n")
    elif report["ok"]:
        sys.stdout.write("Repository checks passed.\n")
    else:
        for err in report["errors"]:
            sys.stderr.write(f"[{err['check']}] {err['path']}: {err['message']}\n")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
