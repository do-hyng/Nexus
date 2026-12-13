"""Synchronize or verify the English and Korean README command tables.

Reads the live argparse definition from autodispatch.cli.build_parser() in
memory without creating state directories or invoking any provider CLI.
Human-written prose outside the delimited markers is preserved verbatim.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

MIN_PYTHON = (3, 10)
START_MARKER = "<!-- nexus:cli:start -->"
END_MARKER = "<!-- nexus:cli:end -->"

REPO_ROOT = Path(__file__).resolve().parent.parent
README_NAMES = ("README.md", "README.ko.md")

# Both languages share live command signatures and ordering.
KO_HELP = {
    "delegate": "Claude에 구현, Neon에 기록·조사를 맡기고 결과 대기",
    "apply-record": "검토한 문서 제안 확인 및 `--apply`로 반영",
    "bootstrap": "상태 폴더 초기화",
    "config": "설정 조회 및 변경",
    "profile": "모델 프로필 목록 조회",
    "preflight": "모델 호출 없이 공급자 준비 상태 확인",
    "doctor": "로컬 상태 진단",
    "controller": "백그라운드 컨트롤러 관리",
    "activate": "프로젝트에 Nexus 활성화",
    "deactivate": "프로젝트 비활성화 및 워커 종료",
    "task": "작업 생성·조회·목록 확인",
    "claude": "감사 모드에서 첫 스냅샷 전 구현, 수정 결정 후 지정 SHA 수정",
    "gemini": "Gemini에 정리·문서·조사·이미지 작업 요청",
    "wait": "작업 이벤트를 최대 30초 대기",
    "result": "완료된 요청 결과 조회",
    "status": "전체 또는 개별 작업 상태 조회",
    "snapshot": "작업 트리 변경을 커밋해 스냅샷 생성",
    "verify": "지정한 스냅샷 검증",
    "review": "지정한 스냅샷의 Codex 로컬 리뷰 준비·기록",
    "decide": "Codex의 명시적 판단 기록",
    "integrate": "승인된 스냅샷 확인 및 `--apply`로 빠른 병합",
    "pause": "새 요청 전송 일시 정지",
    "resume": "작업 재개",
    "cancel": "파일을 보존하며 작업과 소유 프로세스 중단",
    "manual": "수동 작업으로 전환",
    "support": "지원 요청 대기열 관리",
    "capability": "사용 가능한 기능 조회·설정",
    "usage": "사용량과 한도 관측 기록 조회",
    "recover": "결과가 불명확한 요청 확인",
    "reconcile": "`OUTCOME_UNKNOWN` 요청의 처리 결과 확정",
    "cache": "로컬 분석 캐시 관리",
    "logs": "워커 실행 없이 상태 로그 조회",
    "benchmark": "A/B/C 벤치마크 실행·조회. 실제 호출에는 `--live` 필요",
    "skill": "스킬 패키지 검증",
    "install": "설치 계획 확인 및 `--execute`로 설치",
    "uninstall": "제거 계획 확인 및 `--execute`로 제거",
}


def ensure_python_version() -> None:
    if sys.version_info < MIN_PYTHON:
        req = ".".join(str(x) for x in MIN_PYTHON)
        cur = ".".join(str(x) for x in sys.version_info[:3])
        raise SystemExit(f"Python {req}+ is required (running {cur}).")


def _format_positional(action: argparse.Action) -> str | None:
    if action.nargs == argparse.REMAINDER:
        return None
    if isinstance(action.metavar, str) and action.metavar:
        token = action.metavar
    elif action.choices:
        token = "{" + ",".join(str(c) for c in action.choices) + "}"
    else:
        token = action.dest
    if action.nargs in ("?", "*"):
        return f"[{token}]"
    return token


def _escape_cell(text: str) -> str:
    return " ".join(text.split()).replace("|", "\\|")


def collect_cli_spec() -> tuple[str, list[tuple[str, str]]]:
    """Return (global_usage, [(command_signature, help_text), ...])."""
    repo_str = str(REPO_ROOT)
    if repo_str not in sys.path:
        sys.path.insert(0, repo_str)

    from autodispatch.cli import build_parser

    parser = build_parser()

    global_opts: list[str] = []
    sub_action: argparse._SubParsersAction | None = None
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            sub_action = action
            continue
        if not action.option_strings:
            continue
        if "-h" in action.option_strings or "--help" in action.option_strings:
            continue
        if action.help == argparse.SUPPRESS:
            continue
        opt = action.option_strings[0]
        if action.nargs == 0:
            global_opts.append(f"[{opt}]")
        else:
            mv = action.metavar if isinstance(action.metavar, str) and action.metavar else action.dest.upper()
            global_opts.append(f"[{opt} {mv}]")

    global_usage = " ".join(["nexus"] + global_opts + ["<command>", "..."])

    commands: list[tuple[str, str]] = []
    if sub_action is not None:
        for choice_action in sub_action._choices_actions:
            if choice_action.help == argparse.SUPPRESS:
                continue
            name = choice_action.dest
            help_text = choice_action.help or ""
            subparser = sub_action.choices.get(name)
            pos_tokens: list[str] = []
            if subparser is not None:
                for act in subparser._actions:
                    if act.option_strings or act.help == argparse.SUPPRESS:
                        continue
                    tok = _format_positional(act)
                    if tok:
                        pos_tokens.append(tok)
            cmd = " ".join(["nexus", name] + pos_tokens)
            commands.append((cmd, _escape_cell(help_text)))

    return global_usage, commands


def render_managed_block(*, korean: bool = False) -> str:
    global_usage, commands = collect_cli_spec()
    lines = [
        START_MARKER,
        "",
        ("전역 옵션" if korean else "Global options") + f" `{global_usage}`",
        "",
        "| 명령 | 설명 |" if korean else "| Command | Description |",
        "| --- | --- |",
    ]
    for cmd, desc in commands:
        if korean:
            desc = _escape_cell(KO_HELP.get(cmd.split()[1], desc))
        lines.append(f"| `{cmd}` | {desc} |")
    lines.extend(["", END_MARKER])
    return "\n".join(lines)


def replace_managed_block(text: str, new_block: str) -> str:
    start_count = text.count(START_MARKER)
    end_count = text.count(END_MARKER)
    if start_count != 1 or end_count != 1:
        raise ValueError(
            f"Expected exactly one {START_MARKER!r} and one {END_MARKER!r} "
            f"(found {start_count} start, {end_count} end)."
        )
    start_idx = text.index(START_MARKER)
    end_idx = text.index(END_MARKER)
    if end_idx < start_idx:
        raise ValueError(f"{END_MARKER!r} appears before {START_MARKER!r}.")
    end_after = end_idx + len(END_MARKER)
    return text[:start_idx] + new_block + text[end_after:]


def sync_readme(readme_path: Path, *, check: bool = False) -> tuple[bool, str]:
    """Update or verify README managed CLI block. Returns (ok, message)."""
    if not readme_path.is_file():
        return False, f"README file not found: {readme_path}"
    raw = readme_path.read_bytes()
    try:
        original = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        return False, f"README is not valid UTF-8: {exc}"

    newline = "\r\n" if "\r\n" in original else "\n"
    norm_original = original.replace("\r\n", "\n")
    block = render_managed_block(korean=readme_path.name == "README.ko.md")
    try:
        norm_updated = replace_managed_block(norm_original, block)
    except ValueError as exc:
        return False, str(exc)

    if norm_updated == norm_original:
        return True, f"README managed CLI block is up to date: {readme_path}"

    if check:
        return (
            False,
            f"README managed CLI block is out of date ({readme_path}). "
            "Run `python scripts/sync_readme.py` locally and commit the update.",
        )

    out_text = norm_updated.replace("\n", newline)
    readme_path.write_bytes(out_text.encode("utf-8"))
    return True, f"Updated managed CLI block in {readme_path}"


def main(argv: list[str] | None = None) -> int:
    ensure_python_version()
    parser = argparse.ArgumentParser(
        prog="sync_readme.py",
        description="Generate or check the English and Korean README command tables.",
    )
    parser.add_argument(
        "--readme",
        type=Path,
        help="Target only this file (default: both repository READMEs).",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify command tables without writing changes.",
    )
    parser.add_argument(
        "--stdout",
        action="store_true",
        help="Print one table. Use --readme README.ko.md for Korean.",
    )
    args = parser.parse_args(argv)

    if args.stdout:
        korean = args.readme is not None and args.readme.name == "README.ko.md"
        sys.stdout.write(render_managed_block(korean=korean) + "\n")
        return 0

    paths = [args.readme] if args.readme else [REPO_ROOT / name for name in README_NAMES]
    failed = False
    for path in paths:
        ok, message = sync_readme(path, check=args.check)
        print(message, file=sys.stdout if ok else sys.stderr)
        failed |= not ok
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
