"""Synchronize or verify the managed CLI command block in README.md.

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


def render_managed_block() -> str:
    global_usage, commands = collect_cli_spec()
    lines = [
        START_MARKER,
        "",
        f"전역 옵션: `{global_usage}`",
        "",
        "| 명령 | 설명 |",
        "| --- | --- |",
    ]
    for cmd, desc in commands:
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
    block = render_managed_block()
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
        description="Generate or verify the delimited CLI command table in README.md.",
    )
    parser.add_argument(
        "--readme",
        type=Path,
        default=REPO_ROOT / "README.md",
        help="Path to README.md (default: repository root README.md).",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify the managed block is fresh without modifying README.md.",
    )
    parser.add_argument(
        "--stdout",
        action="store_true",
        help="Print the rendered managed block to stdout without modifying README.md.",
    )
    args = parser.parse_args(argv)

    if args.stdout:
        sys.stdout.write(render_managed_block() + "\n")
        return 0

    ok, message = sync_readme(args.readme, check=args.check)
    stream = sys.stdout if ok else sys.stderr
    stream.write(message + "\n")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
