"""Bounded A/B/C persistence, recovery, and support-queue benchmark helper.

Fills the existing ``nexus benchmark`` CLI contract (``run_cli(ctx, args)``).

Key invariants:
* Default non-live execution is strictly OFFLINE/SIMULATED using a tiny
  self-contained fake Claude CLI fixture; it never contacts a real provider or
  network and never presents synthetic telemetry as actual model savings.
* Any live invocation requires explicit ``--live``, passing preflight
  qualification for the effective config/executable, pinned ``claude-opus-5-5``
  with ``high`` effort, no fallback/API billing/permission bypass, and a
  scrubbed environment.
* Reuses ``LaunchSpec``, ``adapters.claude``, ``PersistentWorker``, ``usage``,
  ``support``, and ``tasks.reconcile`` contracts directly.
* Reports are persisted atomically under ``<state_root>/benchmarks/<run_id>/report.json``
  with strict ID/path containment and preserve incomplete/OUTCOME_UNKNOWN evidence.
* Only processes owned by this benchmark are ever stopped.
"""
from __future__ import annotations

import contextlib
import copy
import json
import math
import os
import re
import stat
import struct
import subprocess
import sys
import threading
import time
import types
import zlib
from pathlib import Path

from . import preflight, support, tasks
from .adapters import claude as claude_adapter
from .adapters.base import AdapterError, LaunchSpec
from .config import CLAUDE_EFFORT, CLAUDE_MODEL, Config
from .policy import LIMITS_NOTE, resolves_inside
from .procutil import OwnershipError, same_process_alive
from .store import open_store
from .usage import NORMALIZED_FIELDS
from .util import (
    AutoDispatchError,
    atomic_write_bytes,
    atomic_write_json,
    atomic_write_text,
    clip,
    iso,
    new_id,
    new_uuid,
    now,
    sha256_text,
)
from .worker import PersistentWorker, TurnHandle, TurnOutcome, WorkerBusy, WorkerDead

BENCHMARK_SCHEMA = "nexus-benchmark/1"
VALID_MODES = ("A", "B", "C")
MODE_DESCRIPTIONS = {
    "A": "new process and new conversation each phase",
    "B": "new process each phase resuming the same conversation",
    "C": "same live process, conversation, and cwd across all three phases",
}

OFFLINE_BANNER = (
    "OFFLINE/SIMULATED BENCHMARK - NO REAL MODEL OR PROVIDER WAS CONTACTED. "
    "Exercises local process, session, quality-gate, and report plumbing only; "
    "results must NEVER be represented as actual Claude performance or token/quota savings."
)
LIVE_BANNER = (
    "LIVE BENCHMARK - executed against qualified Claude CLI under fixed policy; "
    "no token-to-subscription-quota conversion is performed."
)

SUMMABLE_USAGE_SCOPES = ("turn", "turn_derived")
QUALITY_CHECK_TIMEOUT_S = 15.0

_RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
_WINDOWS_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
    "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
}
_REPARSE_ATTR = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
_BUNDLED_SCENARIOS = frozenset({
    "normal", "hang_after_ack", "eof_mid_turn", "fail_result",
    "bad_quality", "bad_model", "unverified_usage",
})
_TEST_OFFLINE_SCENARIO: tuple[str, int] | None = None


@contextlib.contextmanager
def _testing_offline_scenario(scenario: str, fail_phase: int = 1):
    """Internal test-only hook selecting a built-in scenario of the bundled fake CLI."""
    global _TEST_OFFLINE_SCENARIO
    if scenario not in _BUNDLED_SCENARIOS:
        raise ValueError(f"unknown bundled offline fixture scenario: {scenario!r}")
    prev = _TEST_OFFLINE_SCENARIO
    _TEST_OFFLINE_SCENARIO = (scenario, int(fail_phase))
    try:
        yield
    finally:
        _TEST_OFFLINE_SCENARIO = prev

# ----------------------------------------------------------------- fixture & prompts
FIXTURE_README = (
    "Tiny 3-phase Python CLI coding fixture for Nexus A/B/C persistence benchmarking.\n"
    "Implement and evolve dedupe.py in this directory using Python 3 stdlib only.\n"
)

INITIAL_DEDUPE_PY = (
    '"""Starter stub for benchmark fixture. Phase 1 must implement the CLI."""\n'
    "import sys\n\n"
    "if __name__ == '__main__':\n"
    "    sys.stderr.write('dedupe.py not yet implemented\\n')\n"
    "    raise SystemExit(1)\n"
)

PHASE_DEFINITIONS: list[dict] = [
    {
        "phase": 1,
        "id": "phase1_initial_dedupe",
        "title": "Initial dedupe.py preserving first occurrence and order",
        "prompt": (
            "Implement `dedupe.py` in the current working directory using Python 3 stdlib only.\n"
            "Requirements:\n"
            "- Accept zero or more positional string arguments on the command line.\n"
            "- Print a single JSON array to stdout containing the unique positional strings, "
            "retaining the first occurrence and original input order (exact case-sensitive matching).\n"
            "- Examples: `python dedupe.py B a B c` -> `[\"B\", \"a\", \"c\"]`; "
            "`python dedupe.py` with no arguments -> `[]`.\n"
            "- Exit with status 0 on valid input."
        ),
    },
    {
        "phase": 2,
        "id": "phase2_ignore_case",
        "title": "Add --ignore-case flag while keeping default case-sensitive",
        "prompt": (
            "Update `dedupe.py` in the current working directory to add an `--ignore-case` flag.\n"
            "Requirements:\n"
            "- Preserve all Phase 1 default behavior: without `--ignore-case`, `B` and `b` stay distinct "
            "and original order is preserved.\n"
            "- With `--ignore-case`, deduplicate strings case-insensitively using Unicode `str.casefold()`, "
            "retaining the first occurrence's original casing and order.\n"
            "- Example: `python dedupe.py --ignore-case B b A a` -> `[\"B\", \"A\"]`.\n"
            "- Exit with status 0 on valid input."
        ),
    },
    {
        "phase": 3,
        "id": "phase3_unicode_sort",
        "title": "Add Unicode --sort flag compatible with --ignore-case",
        "prompt": (
            "Update `dedupe.py` in the current working directory to add a Unicode `--sort` flag.\n"
            "Requirements:\n"
            "- Preserve all Phase 1 and Phase 2 behavior when `--sort` is not passed.\n"
            "- With `--sort`, sort the deduplicated results in ascending Unicode case-insensitive order "
            "using key `(s.casefold(), s)`.\n"
            "- Examples: `python dedupe.py --sort z b A` -> `[\"A\", \"b\", \"z\"]`; "
            "`python dedupe.py --ignore-case --sort b B a A` -> `[\"a\", \"b\"]`.\n"
            "- Handle non-ASCII Unicode strings cleanly with UTF-8 JSON output and exit status 0."
        ),
    },
]

# Cumulative regression checks (phase N runs all checks with phase_introduced <= N).
QUALITY_CASES: list[dict] = [
    {
        "name": "p1_basic_order",
        "phase_introduced": 1,
        "argv": ["B", "a", "B", "c"],
        "expected": ["B", "a", "c"],
    },
    {
        "name": "p1_no_args",
        "phase_introduced": 1,
        "argv": [],
        "expected": [],
    },
    {
        "name": "p1_default_case_distinct",
        "phase_introduced": 1,
        "argv": ["B", "b", "A", "a"],
        "expected": ["B", "b", "A", "a"],
    },
    {
        "name": "p2_ignore_case",
        "phase_introduced": 2,
        "argv": ["--ignore-case", "B", "b", "A", "a"],
        "expected": ["B", "A"],
    },
    {
        "name": "p2_default_keeps_B_b_distinct",
        "phase_introduced": 2,
        "argv": ["B", "b"],
        "expected": ["B", "b"],
    },
    {
        "name": "p3_sort_basic",
        "phase_introduced": 3,
        "argv": ["--sort", "z", "b", "A"],
        "expected": ["A", "b", "z"],
    },
    {
        "name": "p3_sort_case_insensitive_order",
        "phase_introduced": 3,
        "argv": ["--sort", "c", "B", "a"],
        "expected": ["a", "B", "c"],
    },
    {
        "name": "p3_ignore_case_and_sort",
        "phase_introduced": 3,
        "argv": ["--ignore-case", "--sort", "b", "B", "a", "A"],
        "expected": ["a", "b"],
    },
    {
        "name": "p3_unicode_ignore_case_sort",
        "phase_introduced": 3,
        "argv": ["--ignore-case", "--sort", "ü", "Ü", "ö", "Ö", "Ä", "ä"],
        "expected": ["Ä", "ö", "ü"],
    },
    {
        "name": "p3_unicode_greek_sort",
        "phase_introduced": 3,
        "argv": ["--sort", "γ", "Α", "β", "γ"],
        "expected": ["Α", "β", "γ"],
    },
]

# Self-contained deterministic offline fake Claude stream-json CLI fixture.
# Tests process/session/quality/report plumbing ONLY — never real AI output.
_FAKE_CLAUDE_SCRIPT = r'''"""Deterministic OFFLINE/SIMULATED fake Claude stream-json CLI fixture."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import uuid
from pathlib import Path

PHASE1_CODE = """import json
import sys


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    seen = set()
    out = []
    for item in args:
        if item not in seen:
            seen.add(item)
            out.append(item)
    sys.stdout.buffer.write((json.dumps(out, ensure_ascii=False) + "\\n").encode("utf-8"))
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
"""

PHASE2_CODE = """import argparse
import json
import sys


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("--ignore-case", action="store_true")
    p.add_argument("items", nargs="*")
    ns = p.parse_args(argv)
    seen = set()
    out = []
    for item in ns.items:
        key = item.casefold() if ns.ignore_case else item
        if key not in seen:
            seen.add(key)
            out.append(item)
    sys.stdout.buffer.write((json.dumps(out, ensure_ascii=False) + "\\n").encode("utf-8"))
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
"""

PHASE3_CODE = """import argparse
import json
import sys


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("--ignore-case", action="store_true")
    p.add_argument("--sort", action="store_true")
    p.add_argument("items", nargs="*")
    ns = p.parse_args(argv)
    seen = set()
    out = []
    for item in ns.items:
        key = item.casefold() if ns.ignore_case else item
        if key not in seen:
            seen.add(key)
            out.append(item)
    if ns.sort:
        out.sort(key=lambda s: (s.casefold(), s))
    sys.stdout.buffer.write((json.dumps(out, ensure_ascii=False) + "\\n").encode("utf-8"))
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
"""

BUGGY_CODE = """import json
import sys

sys.stdout.buffer.write((json.dumps(["BROKEN"]) + "\\n").encode("utf-8"))
sys.stdout.buffer.flush()
"""


def _emit(obj: dict) -> None:
    line = (json.dumps(obj, ensure_ascii=True) + "\n").encode("utf-8")
    sys.stdout.buffer.write(line)
    sys.stdout.buffer.flush()


def _detect_phase(text: str) -> int:
    if "--sort" in text:
        return 3
    if "--ignore-case" in text:
        return 2
    return 1


def _load_or_create_session(state_dir: Path | None, resume_id: str | None, new_id_arg: str | None):
    if resume_id:
        if state_dir is not None:
            sf = state_dir / f"{resume_id}.json"
            if not sf.is_file():
                return resume_id, None, f"unknown session id for --resume: {resume_id}"
            data = json.loads(sf.read_text(encoding="utf-8"))
            return resume_id, data, None
        return resume_id, {"turns": 0, "cum_in": 0, "cum_out": 0, "cum_cr": 0, "cum_cw": 0, "cum_th": 0}, None
    sid = new_id_arg or str(uuid.uuid4())
    data = {"turns": 0, "cum_in": 0, "cum_out": 0, "cum_cr": 0, "cum_cw": 0, "cum_th": 0}
    if state_dir is not None:
        state_dir.mkdir(parents=True, exist_ok=True)
        (state_dir / f"{sid}.json").write_text(json.dumps(data), encoding="utf-8")
    return sid, data, None


def _save_session(state_dir: Path | None, sid: str, data: dict) -> None:
    if state_dir is not None:
        state_dir.mkdir(parents=True, exist_ok=True)
        (state_dir / f"{sid}.json").write_text(json.dumps(data), encoding="utf-8")


def main() -> int:
    p = argparse.ArgumentParser(add_help=False)
    p.add_argument("--model", default="claude-opus-5-5")
    p.add_argument("--effort", default="high")
    p.add_argument("--permission-mode", default="acceptEdits")
    p.add_argument("--tools", default="")
    p.add_argument("--resume", default=None)
    p.add_argument("--session-id", default=None)
    p.add_argument("--fake-state-dir", default=None)
    p.add_argument("--fake-scenario", default="normal")
    p.add_argument("--fake-fail-phase", type=int, default=1)
    ns, _ = p.parse_known_args()

    state_dir = Path(ns.fake_state_dir) if ns.fake_state_dir else None
    tools = [t for t in (ns.tools or "").split(",") if t]
    sid, session_data, resume_err = _load_or_create_session(state_dir, ns.resume, ns.session_id)
    init_emitted = False
    turn_index = 0

    for raw in iter(sys.stdin.buffer.readline, b""):
        line = raw.decode("utf-8", errors="replace").strip()
        if not line:
            continue
        try:
            envelope = json.loads(line)
        except ValueError:
            continue
        msg_uuid = envelope.get("uuid") or str(uuid.uuid4())
        msg_obj = envelope.get("message") if isinstance(envelope.get("message"), dict) else {}
        content = msg_obj.get("content") if isinstance(msg_obj.get("content"), str) else ""
        phase = _detect_phase(content)
        turn_index += 1

        reported_model = "claude-sonnet-4-5" if ns.fake_scenario == "bad_model" else ns.model
        if not init_emitted:
            _emit({
                "type": "system",
                "subtype": "init",
                "uuid": str(uuid.uuid4()),
                "session_id": sid,
                "cwd": os.getcwd(),
                "model": reported_model,
                "permissionMode": ns.permission_mode,
                "tools": tools,
                "mcp_servers": [],
                "apiKeySource": "none",
                "claude_code_version": "0.0.0-offline-simulated",
            })
            init_emitted = True

        _emit({
            "type": "user",
            "uuid": msg_uuid,
            "session_id": sid,
            "isReplay": True,
            "message": {"role": "user", "content": content},
        })

        if resume_err is not None:
            _emit({
                "type": "result",
                "subtype": "error_during_execution",
                "is_error": True,
                "uuid": str(uuid.uuid4()),
                "session_id": sid,
                "result": resume_err,
                "errors": [resume_err],
                "permission_denials": [],
            })
            continue

        if ns.fake_scenario == "hang_after_ack" and phase == ns.fake_fail_phase:
            Path("partial_work.tmp").write_text("in-progress simulated work\n", encoding="utf-8")
            deadline = time.monotonic() + 60.0
            while time.monotonic() < deadline:
                time.sleep(0.1)
            return 2

        if ns.fake_scenario == "eof_mid_turn" and phase == ns.fake_fail_phase:
            Path("partial_work.tmp").write_text("interrupted simulated work\n", encoding="utf-8")
            sys.stderr.write("OFFLINE/SIMULATED: forced EOF before result\n")
            sys.stderr.flush()
            return 1

        if ns.fake_scenario == "fail_result" and phase == ns.fake_fail_phase:
            _emit({
                "type": "result",
                "subtype": "error_during_execution",
                "is_error": True,
                "uuid": str(uuid.uuid4()),
                "session_id": sid,
                "result": f"OFFLINE/SIMULATED: injected failure on phase {phase}",
                "errors": [f"injected failure on phase {phase}"],
                "permission_denials": [],
                "model_usage_since_last_result": {
                    reported_model: {
                        "provider": "firstParty",
                        "inputTokens": 100,
                        "outputTokens": 20,
                        "cacheReadInputTokens": 0,
                        "cacheCreationInputTokens": 0,
                        "thinkingTokens": 5,
                    }
                },
            })
            continue

        _emit({
            "type": "assistant",
            "uuid": str(uuid.uuid4()),
            "session_id": sid,
            "message": {
                "model": reported_model,
                "content": [
                    {"type": "tool_use", "name": "Write", "input": {"file_path": "dedupe.py"}}
                ],
            },
        })

        if ns.fake_scenario == "bad_quality" and phase == ns.fake_fail_phase:
            code = BUGGY_CODE
        elif phase == 1:
            code = PHASE1_CODE
        elif phase == 2:
            code = PHASE2_CODE
        else:
            code = PHASE3_CODE

        with open("dedupe.py", "w", encoding="utf-8", newline="\n") as fh:
            fh.write(code)

        # Fixed identical synthetic telemetry per turn across modes A/B/C
        # so simulated runs never imply fake token savings.
        t_in, t_out, t_cr, t_cw, t_th = 100, 40, 25, 15, 10
        assert session_data is not None
        session_data["turns"] += 1
        session_data["cum_in"] += t_in
        session_data["cum_out"] += t_out
        session_data["cum_cr"] += t_cr
        session_data["cum_cw"] += t_cw
        session_data["cum_th"] += t_th
        _save_session(state_dir, sid, session_data)

        result_ev = {
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "uuid": str(uuid.uuid4()),
            "session_id": sid,
            "result": f"OFFLINE/SIMULATED: wrote dedupe.py for phase {phase}",
            "num_turns": 1,
            "duration_ms": 5,
            "duration_api_ms": 0,
            "result_index": turn_index,
            "permission_denials": [],
            "usage": {
                "input_tokens": session_data["cum_in"],
                "output_tokens": session_data["cum_out"],
                "cache_read_input_tokens": session_data["cum_cr"],
                "cache_creation_input_tokens": session_data["cum_cw"],
            },
        }
        if ns.fake_scenario != "unverified_usage":
            result_ev["modelUsage"] = {
                reported_model: {
                    "provider": "firstParty",
                    "inputTokens": session_data["cum_in"],
                    "outputTokens": session_data["cum_out"],
                    "cacheReadInputTokens": session_data["cum_cr"],
                    "cacheCreationInputTokens": session_data["cum_cw"],
                    "thinkingTokens": session_data["cum_th"],
                }
            }
            result_ev["model_usage_since_last_result"] = {
                reported_model: {
                    "provider": "firstParty",
                    "inputTokens": t_in,
                    "outputTokens": t_out,
                    "cacheReadInputTokens": t_cr,
                    "cacheCreationInputTokens": t_cw,
                    "thinkingTokens": t_th,
                }
            }
        _emit(result_ev)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


# --------------------------------------------------------- validation & containment
def _is_reparse_or_symlink(path: Path) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    if hasattr(os.path, "isjunction") and os.path.isjunction(str(path)):
        return True
    if os.name == "nt" and bool(getattr(st, "st_file_attributes", 0) & _REPARSE_ATTR):
        return True
    return False


def _norm_path(p: str | None) -> str | None:
    if not p:
        return None
    return os.path.normcase(os.path.realpath(p))


def validate_run_id(run_id: str) -> str:
    if not isinstance(run_id, str) or not run_id:
        raise AutoDispatchError("INVALID_RUN_ID", "run_id must be a non-empty string")
    if ".." in run_id or "/" in run_id or "\\" in run_id or "\x00" in run_id:
        raise AutoDispatchError("INVALID_RUN_ID", f"run_id contains unsafe path characters: {run_id!r}",
                                run_id=run_id)
    if not _RUN_ID_RE.match(run_id):
        raise AutoDispatchError(
            "INVALID_RUN_ID",
            "run_id must match ^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$",
            run_id=run_id,
        )
    if run_id.split(".", 1)[0].upper() in _WINDOWS_RESERVED:
        raise AutoDispatchError("INVALID_RUN_ID", f"run_id uses a reserved device name: {run_id!r}",
                                run_id=run_id)
    return run_id


def _benchmarks_root(state_root: Path) -> Path:
    root = Path(state_root).resolve() / "benchmarks"
    if _is_reparse_or_symlink(root):
        raise AutoDispatchError("UNSAFE_PATH", f"benchmarks directory is a symlink/reparse point: {root}",
                                path=str(root))
    return root


def _contained_run_paths(state_root: Path, run_id: str) -> tuple[Path, Path, Path]:
    clean_id = validate_run_id(run_id)
    bench_root = _benchmarks_root(state_root)
    run_dir = bench_root / clean_id
    report_path = run_dir / "report.json"
    if _is_reparse_or_symlink(run_dir):
        raise AutoDispatchError("UNSAFE_PATH", f"run directory is a symlink/reparse point: {run_dir}",
                                run_id=clean_id)
    if _is_reparse_or_symlink(report_path):
        raise AutoDispatchError("UNSAFE_PATH", f"report file is a symlink/reparse point: {report_path}",
                                run_id=clean_id)
    if not resolves_inside(str(bench_root), clean_id) or not resolves_inside(str(bench_root), f"{clean_id}/report.json"):
        raise AutoDispatchError("UNSAFE_PATH", f"run_id escapes benchmarks directory: {clean_id!r}",
                                run_id=clean_id)
    return bench_root, run_dir, report_path


def _allocate_run_dir(state_root: Path, requested_id: str | None, prefix: str) -> tuple[str, Path, Path]:
    run_id = validate_run_id(requested_id) if requested_id is not None else new_id(prefix)
    bench_root, run_dir, report_path = _contained_run_paths(state_root, run_id)
    bench_root.mkdir(parents=True, exist_ok=True)
    if run_dir.exists():
        raise AutoDispatchError("RUN_ID_EXISTS", f"benchmark run {run_id!r} already exists; use a fresh --run-id",
                                run_id=run_id, report_path=str(report_path))
    run_dir.mkdir(parents=True, exist_ok=False)
    return run_id, run_dir, report_path


def parse_modes(raw) -> list[str]:
    if isinstance(raw, (list, tuple)):
        parts = [str(x).strip().upper() for x in raw]
    elif isinstance(raw, str):
        parts = [p.strip().upper() for p in raw.split(",")]
    else:
        raise AutoDispatchError("INVALID_MODES", "modes must be a comma-separated list of A, B, C", modes=raw)
    if not parts or any(not p for p in parts):
        raise AutoDispatchError("INVALID_MODES", "modes must not be empty; valid modes are A, B, C", modes=raw)
    bad = [p for p in parts if p not in VALID_MODES]
    if bad:
        raise AutoDispatchError("INVALID_MODES", f"unknown benchmark mode(s): {', '.join(bad)}",
                                modes=raw, valid=list(VALID_MODES))
    seen: set[str] = set()
    out: list[str] = []
    for p in parts:
        if p not in seen:
            seen.add(p)
            out.append(p)
    return out


def validate_timeout(raw) -> float:
    if isinstance(raw, bool):
        raise AutoDispatchError("INVALID_TIMEOUT", "turn_timeout must be a positive number", turn_timeout=raw)
    try:
        val = float(raw)
    except (TypeError, ValueError):
        raise AutoDispatchError("INVALID_TIMEOUT", "turn_timeout must be a positive number", turn_timeout=raw)
    if not math.isfinite(val) or val <= 0:
        raise AutoDispatchError("INVALID_TIMEOUT", "turn_timeout must be a finite positive number", turn_timeout=raw)
    return val


def _reject_non_live_override(
    state_root: Path,
    requested_id: str | None,
    prefix: str,
    action: str,
    raw_override,
    started_mono: float,
    started_iso: str,
    *,
    extra: dict | None = None,
) -> dict:
    run_id, _run_dir, report_path = _allocate_run_dir(state_root, requested_id, prefix)
    override_list = [str(x) for x in raw_override] if isinstance(raw_override, (list, tuple)) else [str(raw_override)]
    rep = {
        "ok": False,
        "schema": BENCHMARK_SCHEMA,
        "action": action,
        "run_id": run_id,
        "status": "BLOCKED",
        "error": "LIVE_FLAG_REQUIRED",
        "execution_mode": "OFFLINE/SIMULATED",
        "live": False,
        "simulated": True,
        "launched": False,
        "banner": OFFLINE_BANNER,
        "real_model_savings_claimed": False,
        "report_path": str(report_path),
        "started_at": started_iso,
        "finished_at": iso(),
        "elapsed_s": round(time.monotonic() - started_mono, 3),
        "message": (
            "Explicit --claude-exe overrides are refused in non-live OFFLINE/SIMULATED mode; "
            "omit --claude-exe to run the bundled offline fixture, or pass explicit --live after preflight."
        ),
        "evidence": {
            "claude_exe": override_list,
            "launched": False,
            "reason": "Non-live benchmarks only run the bundled offline fixture so external commands cannot execute under an OFFLINE/SIMULATED label.",
        },
    }
    if extra:
        rep.update(extra)
    atomic_write_json(report_path, rep)
    return rep


# --------------------------------------------------------- usage aggregation
def summarize_usage(phase_usage_lists: list[list[dict]]) -> dict:
    """Aggregate usage records across phases without double-counting cumulative counters.

    Rules:
    - Only per-turn scopes ('turn', 'turn_derived') are summed.
    - 'session_cumulative', 'unverified', and 'unknown' scopes are NEVER summed.
    - Missing fields remain None (JSON null), never coerced to 0.
    - reasoning/thinking and cache_read/cache_write are never added to provider 'total'.
    - No conversion of tokens to subscription quota percent is ever performed.
    """
    scopes_seen: set[str] = set()
    excluded_scopes: set[str] = set()
    counts_by_scope: dict[str, int] = {}
    totals: dict[str, int | float | None] = {k: None for k in NORMALIZED_FIELDS}
    present_counts: dict[str, int] = {k: 0 for k in NORMALIZED_FIELDS}
    missing_counts: dict[str, int] = {k: 0 for k in NORMALIZED_FIELDS}
    by_model: dict[str, dict[str, int | float | None]] = {}
    summed_records = 0
    latest_cumulative: dict | None = None

    for records in phase_usage_lists:
        for rec in records or []:
            if not isinstance(rec, dict):
                continue
            scope = str(rec.get("scope") or "unknown")
            scopes_seen.add(scope)
            counts_by_scope[scope] = counts_by_scope.get(scope, 0) + 1
            norm = rec.get("normalized") if isinstance(rec.get("normalized"), dict) else {}
            if scope in SUMMABLE_USAGE_SCOPES:
                summed_records += 1
                model_key = str(rec.get("model") or "unknown")
                mbucket = by_model.setdefault(model_key, {k: None for k in NORMALIZED_FIELDS})
                for k in NORMALIZED_FIELDS:
                    val = norm.get(k)
                    if val is None or isinstance(val, bool) or not isinstance(val, (int, float)):
                        missing_counts[k] += 1
                    else:
                        present_counts[k] += 1
                        totals[k] = val if totals[k] is None else (totals[k] + val)
                        mbucket[k] = val if mbucket[k] is None else (mbucket[k] + val)
            else:
                excluded_scopes.add(scope)
                if scope == "session_cumulative":
                    latest_cumulative = {k: norm.get(k) for k in NORMALIZED_FIELDS}

    lower_bound_fields = [k for k in NORMALIZED_FIELDS if present_counts[k] > 0 and missing_counts[k] > 0]
    if summed_records > 0:
        acc_scope = "per_turn_only"
    elif scopes_seen:
        acc_scope = "not_summable"
    else:
        acc_scope = "none"

    return {
        "accumulation_scope": acc_scope,
        "scopes_observed": sorted(scopes_seen),
        "record_counts_by_scope": counts_by_scope,
        "summed_scopes": list(SUMMABLE_USAGE_SCOPES),
        "excluded_from_sum_scopes": sorted(excluded_scopes),
        "summed_record_count": summed_records,
        "totals": totals,
        "by_model": by_model,
        "missing_field_counts": missing_counts,
        "lower_bound_fields": lower_bound_fields,
        "latest_session_cumulative_not_summed": latest_cumulative,
        "subscription_percent_conversion": None,
        "rules": [
            "Raw provider usage fields are preserved verbatim per phase.",
            "Only per-turn scopes ('turn', 'turn_derived') are summed; cumulative/unverified/unknown counters are never summed.",
            "Missing fields stay null (never coerced to 0).",
            "reasoning (thinking) and cache_read/cache_write are never added to provider total.",
            "No token-to-subscription-percent conversion is performed.",
        ],
    }


# --------------------------------------------------------- quality checks
def run_phase_checks(workdir: Path, phase_num: int, timeout: float = QUALITY_CHECK_TIMEOUT_S) -> dict:
    """Run all applicable regression checks (phases 1..phase_num) against dedupe.py."""
    dedupe_path = Path(workdir) / "dedupe.py"
    applicable = [c for c in QUALITY_CASES if c["phase_introduced"] <= phase_num]
    started = time.monotonic()
    results: list[dict] = []

    env = preflight.scrubbed_env()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    kwargs = {"creationflags": 0x08000000} if os.name == "nt" else {}

    for case in applicable:
        t0 = time.monotonic()
        rec: dict = {
            "name": case["name"],
            "phase_introduced": case["phase_introduced"],
            "argv": list(case["argv"]),
            "expected": list(case["expected"]),
            "exit_code": None,
            "actual": None,
            "stdout_excerpt": None,
            "stderr_excerpt": None,
            "elapsed_s": 0.0,
            "passed": False,
            "error": None,
        }
        if not dedupe_path.is_file():
            rec["error"] = "dedupe.py does not exist in mode workspace"
            rec["elapsed_s"] = round(time.monotonic() - t0, 3)
            results.append(rec)
            continue
        cmd = [sys.executable, "-B", str(dedupe_path)] + list(case["argv"])
        try:
            cp = subprocess.run(
                cmd,
                cwd=str(workdir),
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=timeout,
                shell=False,
                **kwargs,
            )
            rec["exit_code"] = cp.returncode
            stdout = cp.stdout.decode("utf-8", errors="replace")
            stderr = cp.stderr.decode("utf-8", errors="replace")
            rec["stdout_excerpt"] = clip(stdout.strip(), 400)
            rec["stderr_excerpt"] = clip(stderr.strip(), 400) if stderr.strip() else None
            if cp.returncode != 0:
                rec["error"] = f"non-zero exit code {cp.returncode}"
            else:
                try:
                    parsed = json.loads(stdout)
                except ValueError as exc:
                    rec["error"] = f"stdout is not valid JSON: {exc}"
                else:
                    rec["actual"] = parsed
                    if parsed == case["expected"]:
                        rec["passed"] = True
                    else:
                        rec["error"] = f"output mismatch: got {parsed!r}, expected {case['expected']!r}"
        except subprocess.TimeoutExpired:
            rec["error"] = f"check exceeded {timeout:.1f}s timeout"
        except OSError as exc:
            rec["error"] = f"failed to run check: {exc}"
        rec["elapsed_s"] = round(time.monotonic() - t0, 3)
        results.append(rec)

    passed_count = sum(1 for r in results if r["passed"])
    return {
        "passed": passed_count == len(results) and len(results) > 0,
        "total": len(results),
        "passed_count": passed_count,
        "failed_count": len(results) - passed_count,
        "elapsed_s": round(time.monotonic() - started, 3),
        "checks": results,
    }


# --------------------------------------------------------- worker helpers
class _WorkerObserver:
    """Thread-safe observer of actual provider stream events for one worker."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.init_session_id: str | None = None
        self.observed_session_ids: list[str] = []
        self.turn_session_ids: list[str] = []
        self.cli_version: str | None = None
        self.init_model: str | None = None
        self.init_cwd: str | None = None
        self.init_api_key_source: str | None = None
        self.init_permission_mode: str | None = None
        self.quota_observations: list[dict] = []
        self.event_count: int = 0

    def begin_turn(self) -> None:
        with self._lock:
            self.turn_session_ids = []
            self.quota_observations = []

    def on_event(self, _worker, ev, _seq: int, duplicate: bool) -> None:
        if duplicate:
            return
        with self._lock:
            self.event_count += 1
            if ev.session_id:
                if ev.session_id not in self.observed_session_ids:
                    self.observed_session_ids.append(ev.session_id)
                if ev.session_id not in self.turn_session_ids:
                    self.turn_session_ids.append(ev.session_id)
            if ev.is_init:
                if ev.session_id:
                    self.init_session_id = ev.session_id
                info = ev.init_info or {}
                if isinstance(info.get("claude_code_version"), str):
                    self.cli_version = info["claude_code_version"]
                if isinstance(info.get("model"), str):
                    self.init_model = info["model"]
                if isinstance(info.get("cwd"), str):
                    self.init_cwd = info["cwd"]
                if isinstance(info.get("apiKeySource"), str):
                    self.init_api_key_source = info["apiKeySource"]
                if isinstance(info.get("permissionMode"), str):
                    self.init_permission_mode = info["permissionMode"]
            if ev.quota:
                self.quota_observations.extend(q.to_dict() for q in ev.quota)

    def snapshot_turn(self, init_verified: bool) -> dict:
        with self._lock:
            turn_sids = list(self.turn_session_ids)
            if turn_sids:
                obs_sid = turn_sids[-1]
            elif init_verified and self.init_session_id:
                obs_sid = self.init_session_id
            else:
                obs_sid = None
            return {
                "observed_session_id": obs_sid,
                "turn_event_session_ids": turn_sids,
                "init_session_id": self.init_session_id,
                "cli_version": self.cli_version,
                "observed_model": self.init_model,
                "observed_cwd": self.init_cwd,
                "quota_observations": list(self.quota_observations),
            }


def _wait_turn_bounded(worker: PersistentWorker, handle: TurnHandle, turn_timeout: float,
                       poll_interval: float = 0.05) -> TurnOutcome:
    """Bounded poll calling both wait_turn() and check_timeout() to enforce timeouts."""
    poll = max(0.01, min(float(poll_interval), max(0.01, float(turn_timeout) / 4.0)))
    while True:
        outcome = worker.wait_turn(handle, poll)
        if outcome is not None:
            return outcome
        worker.check_timeout()
        outcome = worker.wait_turn(handle, 0.0)
        if outcome is not None:
            return outcome


def _materialize_fake_cli(run_dir: Path) -> tuple[Path, Path]:
    fixture_dir = run_dir / "fixture"
    fixture_dir.mkdir(parents=True, exist_ok=True)
    script_path = fixture_dir / "fake_claude_cli.py"
    atomic_write_text(script_path, _FAKE_CLAUDE_SCRIPT)
    sessions_dir = fixture_dir / "fake_sessions"
    sessions_dir.mkdir(parents=True, exist_ok=True)
    return script_path, sessions_dir


def _write_claude_settings(run_dir: Path, model: str) -> Path:
    path = run_dir / "claude_settings.json"
    atomic_write_json(path, claude_adapter.settings_payload(model))
    return path


def _make_claude_spec(
    exe: list[str],
    workdir: Path,
    claude_cfg: dict,
    settings_path: Path,
    *,
    resume_session_id: str | None = None,
) -> LaunchSpec:
    return LaunchSpec(
        exe=list(exe),
        cwd=str(Path(workdir).resolve()),
        model=claude_cfg["model"],
        effort=claude_cfg["effort"],
        resume_session_id=resume_session_id,
        new_session_id=None,
        settings_path=str(settings_path),
        mcp_config_path=None,
        append_system_prompt=None,
        add_dirs=[],
        tools=list(claude_cfg.get("tools") or ["Read", "Write", "Edit", "Glob", "Grep"]),
        allowed_tools=[],
        permission_mode=claude_cfg.get("permission_mode", "acceptEdits"),
        restricted=bool(claude_cfg.get("restricted", True)),
    )


def _prepare_workspace(run_dir: Path, name: str) -> Path:
    ws = (run_dir / "workspaces" / name).resolve()
    ws.mkdir(parents=True, exist_ok=True)
    atomic_write_text(ws / "README.txt", FIXTURE_README)
    atomic_write_text(ws / "dedupe.py", INITIAL_DEDUPE_PY)
    return ws


def _seed_isolated_task(store, state_dir: Path, run_id: str) -> tuple[str, str]:
    """Insert a minimal benchmark-only project & task into an isolated benchmark Store."""
    ts = now()
    proj_id = f"p-bench-{sha256_text(run_id)[:10]}"
    task_id = f"t-bench-{sha256_text(run_id + ':task')[:10]}"
    req_path = state_dir / "benchmark_request.txt"
    atomic_write_text(req_path, f"OFFLINE/SIMULATED benchmark synthetic task for {run_id}\n")
    with store.tx():
        store.insert("projects", {
            "project_id": proj_id,
            "path": str((state_dir / "synthetic_project").resolve()),
            "active": 1,
            "profile": "default",
            "activated_at": ts,
            "deactivated_at": None,
        })
        store.insert("tasks", {
            "task_id": task_id,
            "project_id": proj_id,
            "parent_id": None,
            "title": f"benchmark-{run_id}",
            "status": "RUNNING",
            "prev_status": "QUEUED",
            "control_stack": "[]",
            "snapshot_intent": None,
            "profile": "default",
            "request_hash": sha256_text(run_id),
            "raw_request_path": str(req_path),
            "base_sha": "0" * 40,
            "base_ref": "HEAD",
            "branch": f"nexus/bench-{run_id}",
            "worktree": str((state_dir / "nonexistent_worktree").resolve()),
            "shared_dir": str((state_dir / "shared").resolve()),
            "dirty_policy": "reject",
            "dirty_fingerprint": None,
            "latest_snapshot_sha": None,
            "attributed_fingerprint": None,
            "rounds_used": 0,
            "max_rounds": 3,
            "error": None,
            "created_at": ts,
            "updated_at": ts,
        })
    return proj_id, task_id


def _minimal_png_1x1() -> bytes:
    """Valid 1x1 RGBA PNG bytes (stdlib only) for offline support provenance checks."""
    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 6, 0, 0, 0)
    idat = zlib.compress(b"\x00\x00\x00\x00\x00")
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


# --------------------------------------------------------- A/B/C mode runner
def _evaluate_worker_gate(
    worker: PersistentWorker,
    outcome: TurnOutcome,
    obs: dict,
    expected_model: str,
    expected_cwd: Path,
    requested_resume_session_id: str | None,
) -> dict:
    errors: list[str] = []
    if outcome.status != "COMPLETED":
        errors.append(f"turn status is {outcome.status} (gate={outcome.gate})")
    if outcome.gate not in ("PASS", "PASS_WITH_DENIALS"):
        errors.append(f"turn gate is {outcome.gate}")
    if not worker.init_verified:
        errors.append("worker init event was not verified")
    if worker.invalid_reason:
        errors.append(f"worker invalidated ({worker.invalid_gate}): {worker.invalid_reason}")
    if outcome.error:
        errors.append(f"turn error: {outcome.error}")
    obs_sid = obs["observed_session_id"]
    if not obs_sid:
        errors.append("no session_id observed from provider events")
    if requested_resume_session_id and obs_sid != requested_resume_session_id:
        errors.append(f"resumed session_id {obs_sid!r} != requested {requested_resume_session_id!r}")
    obs_model = obs["observed_model"]
    if obs_model is not None and obs_model != expected_model:
        errors.append(f"observed init model {obs_model!r} != pinned {expected_model!r}")
    foreign = [m for m in (outcome.models_seen or []) if m != expected_model]
    if foreign:
        errors.append(f"foreign model(s) seen in result: {foreign}")
    obs_cwd = obs["observed_cwd"]
    if obs_cwd is not None and _norm_path(obs_cwd) != _norm_path(str(expected_cwd)):
        errors.append(f"observed cwd {obs_cwd!r} != mode workspace {str(expected_cwd)!r}")
    return {
        "passed": len(errors) == 0,
        "status": outcome.status,
        "gate": outcome.gate,
        "acked": bool(outcome.acked),
        "init_verified": bool(worker.init_verified),
        "errors": errors,
    }


def _check_mode_continuity(
    mode: str,
    workdir: Path,
    starts: int,
    resumes: int,
    phases: list[dict],
) -> dict:
    executed = [p for p in phases if p["status"] != "SKIPPED"]
    failures: list[str] = []
    checks: dict = {}

    all_phases_passed = len(phases) == 3 and all(p["status"] == "PASS" for p in phases)
    checks["all_phases_passed"] = all_phases_passed
    if not all_phases_passed:
        failures.append("not all three phases passed")

    proc_keys = [(p.get("pid"), p.get("proc_identity")) for p in executed if p.get("pid") is not None]
    distinct_procs = len(set(proc_keys))
    sids = [p.get("observed_session_id") for p in executed]
    non_null_sids = [s for s in sids if s]
    distinct_sids = len(set(non_null_sids))
    expected_cwd_norm = _norm_path(str(workdir))
    cwd_matches = bool(executed) and all(
        p.get("observed_cwd") is not None and _norm_path(p["observed_cwd"]) == expected_cwd_norm
        for p in executed
    )
    checks["cwd_matches_workspace"] = cwd_matches
    if not cwd_matches:
        failures.append("observed cwd missing or mismatched mode workspace")

    if all_phases_passed:
        if mode == "A":
            checks["starts_eq_3"] = starts == 3
            checks["resumes_eq_0"] = resumes == 0
            checks["distinct_processes_eq_3"] = distinct_procs == 3
            checks["distinct_sessions_eq_3"] = len(non_null_sids) == 3 and distinct_sids == 3
            if starts != 3 or resumes != 0:
                failures.append(f"Mode A requires starts=3, resumes=0 (got starts={starts}, resumes={resumes})")
            if distinct_procs != 3:
                failures.append(f"Mode A requires 3 distinct processes (got {distinct_procs})")
            if len(non_null_sids) != 3 or distinct_sids != 3:
                failures.append(f"Mode A requires 3 distinct observed sessions (got {non_null_sids})")
        elif mode == "B":
            checks["starts_eq_3"] = starts == 3
            checks["resumes_eq_2"] = resumes == 2
            checks["distinct_processes_eq_3"] = distinct_procs == 3
            checks["same_session_across_phases"] = len(non_null_sids) == 3 and distinct_sids == 1
            if starts != 3 or resumes != 2:
                failures.append(f"Mode B requires starts=3, resumes=2 (got starts={starts}, resumes={resumes})")
            if distinct_procs != 3:
                failures.append(f"Mode B requires 3 distinct processes (got {distinct_procs})")
            if len(non_null_sids) != 3 or distinct_sids != 1:
                failures.append(f"Mode B requires 1 identical observed session across 3 phases (got {non_null_sids})")
        elif mode == "C":
            checks["starts_eq_1"] = starts == 1
            checks["resumes_eq_0"] = resumes == 0
            checks["single_live_process"] = len(proc_keys) == 3 and distinct_procs == 1
            checks["same_session_across_phases"] = len(non_null_sids) == 3 and distinct_sids == 1
            checks["reused_live_on_p2_p3"] = bool(phases[1].get("reused_live_process") and phases[2].get("reused_live_process"))
            if starts != 1 or resumes != 0:
                failures.append(f"Mode C requires starts=1, resumes=0 (got starts={starts}, resumes={resumes})")
            if len(proc_keys) != 3 or distinct_procs != 1:
                failures.append(f"Mode C requires 1 live process across all 3 phases (got {proc_keys})")
            if len(non_null_sids) != 3 or distinct_sids != 1:
                failures.append(f"Mode C requires 1 identical observed session across 3 phases (got {non_null_sids})")
            if not checks["reused_live_on_p2_p3"]:
                failures.append("Mode C did not reuse the live process across phases 2 and 3")

    return {"passed": len(failures) == 0, "checks": checks, "failures": failures}


def _skipped_phase(phase_def: dict, reason: str) -> dict:
    return {
        "phase": phase_def["phase"],
        "id": phase_def["id"],
        "status": "SKIPPED",
        "reason": reason,
        "started_at": None,
        "finished_at": None,
        "elapsed_s": 0.0,
        "turn_elapsed_s": 0.0,
        "quality_elapsed_s": 0.0,
        "worker_id": None,
        "pid": None,
        "proc_identity": None,
        "start_mode": None,
        "reused_live_process": False,
        "requested_resume_session_id": None,
        "observed_session_id": None,
        "turn_event_session_ids": [],
        "observed_cwd": None,
        "observed_model": None,
        "cli_version": None,
        "worker_gate": None,
        "outcome": None,
        "protocol_evidence": None,
        "quality": None,
        "usage": [],
        "quota_observations": [],
    }


def _run_mode(
    mode: str,
    run_id: str,
    run_dir: Path,
    exe: list[str],
    claude_cfg: dict,
    settings_path: Path,
    turn_timeout: float,
    env: dict,
    fallback_cli_version: str | None = None,
) -> dict:
    mode_started_mono = time.monotonic()
    mode_started_iso = iso()
    workdir = _prepare_workspace(run_dir, f"mode_{mode}")
    log_dir = run_dir / "logs" / f"mode_{mode}"
    log_dir.mkdir(parents=True, exist_ok=True)
    expected_model = claude_cfg["model"]
    expected_effort = claude_cfg["effort"]

    starts = 0
    resumes = 0
    worker_runs: list[dict] = []
    phases_out: list[dict] = []
    phase_usage_lists: list[list[dict]] = []

    active_worker: PersistentWorker | None = None
    active_obs: _WorkerObserver | None = None
    active_run_rec: dict | None = None
    resume_session_id: str | None = None
    halted_reason: str | None = None
    any_unknown = False

    def _stop_active(grace: float = 10.0) -> float:
        nonlocal active_worker, active_obs, active_run_rec
        if active_worker is None:
            return 0.0
        t0 = time.monotonic()
        steps = active_worker.stop(grace=grace)
        dt = round(time.monotonic() - t0, 3)
        if active_run_rec is not None:
            active_run_rec["exit_code"] = active_worker.exit_code
            active_run_rec["stop_steps"] = steps
            active_run_rec["stop_elapsed_s"] = dt
            if active_obs is not None:
                snap = active_obs.snapshot_turn(active_worker.init_verified)
                active_run_rec["observed_session_id"] = active_run_rec["observed_session_id"] or snap["init_session_id"] or snap["observed_session_id"]
                active_run_rec["observed_cwd"] = active_run_rec["observed_cwd"] or snap["observed_cwd"]
                active_run_rec["observed_model"] = active_run_rec["observed_model"] or snap["observed_model"]
                active_run_rec["cli_version"] = active_run_rec["cli_version"] or snap["cli_version"]
        active_worker = None
        active_obs = None
        active_run_rec = None
        return dt

    def _start_worker(phase_num: int, resume_sid: str | None) -> tuple[PersistentWorker, _WorkerObserver, dict, float]:
        nonlocal starts, resumes, active_worker, active_obs, active_run_rec
        wid = f"bw-{mode.lower()}-p{phase_num}-{new_id('w')[-6:]}"
        obs = _WorkerObserver()
        spec = _make_claude_spec(exe, workdir, claude_cfg, settings_path, resume_session_id=resume_sid)
        w = PersistentWorker(
            wid, "claude", spec, log_dir, env=env,
            malformed_limit=int(claude_cfg.get("malformed_line_limit", 200)),
            on_event=obs.on_event,
        )
        t0 = time.monotonic()
        pid = w.start()
        spawn_dt = round(time.monotonic() - t0, 3)
        starts += 1
        if resume_sid is not None:
            resumes += 1
        rec = {
            "worker_id": wid,
            "phase_started": phase_num,
            "start_mode": "resume" if resume_sid else "fresh",
            "requested_resume_session_id": resume_sid,
            "pid": pid,
            "proc_identity": w.identity,
            "observed_session_id": None,
            "observed_cwd": None,
            "observed_model": None,
            "cli_version": None,
            "exit_code": None,
            "stop_steps": [],
            "spawn_elapsed_s": spawn_dt,
            "stop_elapsed_s": 0.0,
        }
        worker_runs.append(rec)
        active_worker = w
        active_obs = obs
        active_run_rec = rec
        return w, obs, rec, spawn_dt

    try:
        for pdef in PHASE_DEFINITIONS:
            pnum = pdef["phase"]
            if halted_reason is not None:
                phases_out.append(_skipped_phase(pdef, halted_reason))
                continue

            p_started_mono = time.monotonic()
            p_started_iso = iso()
            req_resume: str | None = None
            start_mode_label = "fresh"
            reused_live = False
            spawn_dt = 0.0
            stop_dt = 0.0

            try:
                if mode == "A":
                    w, obs, run_rec, spawn_dt = _start_worker(pnum, None)
                    start_mode_label = "fresh"
                elif mode == "B":
                    if pnum > 1:
                        if not resume_session_id:
                            raise AutoDispatchError(
                                "SESSION_MISSING",
                                f"Mode B cannot resume phase {pnum}: no observed session_id from prior phase",
                            )
                        req_resume = resume_session_id
                    w, obs, run_rec, spawn_dt = _start_worker(pnum, req_resume)
                    start_mode_label = "resume" if req_resume else "fresh"
                else:  # Mode C
                    if active_worker is None:
                        w, obs, run_rec, spawn_dt = _start_worker(pnum, None)
                        start_mode_label = "fresh"
                    else:
                        if not active_worker.alive() or active_worker.invalid_reason is not None:
                            reason = active_worker.invalid_reason or f"process exited (code {active_worker.exit_code})"
                            p_rec = {
                                "phase": pnum,
                                "id": pdef["id"],
                                "status": "FAILED",
                                "reason": f"Mode C live worker unavailable before phase {pnum}: {reason}",
                                "started_at": p_started_iso,
                                "finished_at": iso(),
                                "elapsed_s": round(time.monotonic() - p_started_mono, 3),
                                "turn_elapsed_s": 0.0,
                                "quality_elapsed_s": 0.0,
                                "worker_id": active_worker.worker_id,
                                "pid": active_worker.pid,
                                "proc_identity": active_worker.identity,
                                "start_mode": "reused_live",
                                "reused_live_process": False,
                                "requested_resume_session_id": None,
                                "observed_session_id": None,
                                "turn_event_session_ids": [],
                                "observed_cwd": None,
                                "observed_model": None,
                                "cli_version": None,
                                "worker_gate": {
                                    "passed": False,
                                    "status": "FAILED",
                                    "gate": "FAIL_PROCESS_DIED",
                                    "acked": False,
                                    "init_verified": bool(active_worker.init_verified),
                                    "errors": [f"Mode C live worker died before phase {pnum}: {reason}"],
                                },
                                "outcome": None,
                                "protocol_evidence": active_worker.protocol_evidence(),
                                "quality": None,
                                "usage": [],
                                "quota_observations": [],
                            }
                            phases_out.append(p_rec)
                            halted_reason = f"halted after phase {pnum} failure (Mode C worker died; no silent restart)"
                            _stop_active(grace=2.0)
                            continue
                        w, obs, run_rec = active_worker, active_obs, active_run_rec
                        assert obs is not None and run_rec is not None
                        start_mode_label = "reused_live"
                        reused_live = True

                obs.begin_turn()
                turn_id = f"{run_id}-{mode.lower()}-p{pnum}"
                handle = w.send(pdef["prompt"], turn_id, timeout=turn_timeout, msg_uuid=new_uuid())
                outcome = _wait_turn_bounded(w, handle, turn_timeout)
                snap = obs.snapshot_turn(w.init_verified)

                if run_rec["observed_session_id"] is None and snap["observed_session_id"]:
                    run_rec["observed_session_id"] = snap["observed_session_id"]
                if run_rec["observed_cwd"] is None and snap["observed_cwd"]:
                    run_rec["observed_cwd"] = snap["observed_cwd"]
                if run_rec["observed_model"] is None and snap["observed_model"]:
                    run_rec["observed_model"] = snap["observed_model"]
                if run_rec["cli_version"] is None and snap["cli_version"]:
                    run_rec["cli_version"] = snap["cli_version"]

                gate = _evaluate_worker_gate(w, outcome, snap, expected_model, workdir, req_resume)
                usage_dicts = [u.to_dict() for u in outcome.usage]
                phase_usage_lists.append(usage_dicts)
                proto = w.protocol_evidence()
                wid_val, pid_val, ident_val = w.worker_id, w.pid, w.identity

                if outcome.status == "OUTCOME_UNKNOWN":
                    any_unknown = True

                # Stop worker between phases for Modes A & B, or immediately on failure in Mode C.
                if mode in ("A", "B") or not gate["passed"]:
                    stop_dt = _stop_active(grace=10.0 if gate["passed"] else 2.0)

                quality: dict | None = None
                if gate["passed"]:
                    quality = run_phase_checks(workdir, pnum)
                    if quality["passed"]:
                        p_status = "PASS"
                        p_reason = None
                        if mode == "B" and snap["observed_session_id"]:
                            resume_session_id = snap["observed_session_id"]
                    else:
                        p_status = "FAILED"
                        p_reason = (
                            f"phase {pnum} quality checks failed "
                            f"({quality['failed_count']}/{quality['total']} failed)"
                        )
                        halted_reason = f"halted after phase {pnum} quality failure"
                        if mode == "C":
                            stop_dt = _stop_active(grace=5.0)
                else:
                    p_status = "OUTCOME_UNKNOWN" if outcome.status == "OUTCOME_UNKNOWN" else "FAILED"
                    p_reason = "; ".join(gate["errors"])
                    halted_reason = (
                        f"halted after phase {pnum} worker gate failure "
                        f"({outcome.status}/{outcome.gate}); never resending ambiguous work"
                    )

                phases_out.append({
                    "phase": pnum,
                    "id": pdef["id"],
                    "status": p_status,
                    "reason": p_reason,
                    "started_at": p_started_iso,
                    "finished_at": iso(),
                    "elapsed_s": round(time.monotonic() - p_started_mono, 3),
                    "spawn_elapsed_s": spawn_dt,
                    "turn_elapsed_s": round(outcome.elapsed, 3),
                    "quality_elapsed_s": quality["elapsed_s"] if quality else 0.0,
                    "stop_elapsed_s": stop_dt,
                    "worker_id": wid_val,
                    "pid": pid_val,
                    "proc_identity": ident_val,
                    "start_mode": start_mode_label,
                    "reused_live_process": reused_live,
                    "requested_resume_session_id": req_resume,
                    "observed_session_id": snap["observed_session_id"],
                    "turn_event_session_ids": snap["turn_event_session_ids"],
                    "observed_cwd": snap["observed_cwd"],
                    "observed_model": snap["observed_model"],
                    "cli_version": snap["cli_version"],
                    "worker_gate": gate,
                    "outcome": outcome.to_dict(),
                    "protocol_evidence": proto,
                    "quality": quality,
                    "usage": usage_dicts,
                    "quota_observations": snap["quota_observations"],
                })
            except (AutoDispatchError, AdapterError, OwnershipError, WorkerDead, WorkerBusy, OSError) as exc:
                err_text = f"{type(exc).__name__}: {exc}"
                proto = active_worker.protocol_evidence() if active_worker is not None else None
                wid_val = active_worker.worker_id if active_worker is not None else None
                pid_val = active_worker.pid if active_worker is not None else None
                ident_val = active_worker.identity if active_worker is not None else None
                stop_dt = _stop_active(grace=2.0)
                phases_out.append({
                    "phase": pnum,
                    "id": pdef["id"],
                    "status": "FAILED",
                    "reason": err_text,
                    "started_at": p_started_iso,
                    "finished_at": iso(),
                    "elapsed_s": round(time.monotonic() - p_started_mono, 3),
                    "spawn_elapsed_s": spawn_dt,
                    "turn_elapsed_s": 0.0,
                    "quality_elapsed_s": 0.0,
                    "stop_elapsed_s": stop_dt,
                    "worker_id": wid_val,
                    "pid": pid_val,
                    "proc_identity": ident_val,
                    "start_mode": start_mode_label,
                    "reused_live_process": reused_live,
                    "requested_resume_session_id": req_resume,
                    "observed_session_id": None,
                    "turn_event_session_ids": [],
                    "observed_cwd": None,
                    "observed_model": None,
                    "cli_version": None,
                    "worker_gate": {
                        "passed": False,
                        "status": "FAILED",
                        "gate": "FAIL_LAUNCH",
                        "acked": False,
                        "init_verified": False,
                        "errors": [err_text],
                    },
                    "outcome": None,
                    "protocol_evidence": proto,
                    "quality": None,
                    "usage": [],
                    "quota_observations": [],
                })
                halted_reason = f"halted after phase {pnum} error: {err_text}"
    finally:
        _stop_active(grace=5.0)

    continuity = _check_mode_continuity(mode, workdir, starts, resumes, phases_out)
    executed = [p for p in phases_out if p["status"] != "SKIPPED"]
    pids = [p["pid"] for p in executed if p.get("pid") is not None]
    proc_idents = [p.get("proc_identity") for p in executed if p.get("pid") is not None]
    distinct_procs = len({(p.get("pid"), p.get("proc_identity")) for p in executed if p.get("pid") is not None})
    sessions = [p.get("observed_session_id") for p in executed]
    distinct_sessions = len({s for s in sessions if s})
    observed_models = [p.get("observed_model") for p in executed if p.get("observed_model")]
    observed_versions = [p.get("cli_version") for p in executed if p.get("cli_version")]
    cli_version = observed_versions[0] if observed_versions else fallback_cli_version

    if continuity["passed"]:
        mode_status = "PASS"
    elif any_unknown:
        mode_status = "OUTCOME_UNKNOWN"
    else:
        mode_status = "FAILED"

    return {
        "mode": mode,
        "description": MODE_DESCRIPTIONS[mode],
        "ok": mode_status == "PASS",
        "status": mode_status,
        "workspace": str(workdir),
        "cwd": str(workdir),
        "expected_model": expected_model,
        "actual_model": observed_models[0] if observed_models else None,
        "effort": expected_effort,
        "cli_version": cli_version,
        "started_at": mode_started_iso,
        "finished_at": iso(),
        "elapsed_s": round(time.monotonic() - mode_started_mono, 3),
        "total_turn_elapsed_s": round(sum(float(p.get("turn_elapsed_s") or 0.0) for p in phases_out), 3),
        "total_quality_elapsed_s": round(sum(float(p.get("quality_elapsed_s") or 0.0) for p in phases_out), 3),
        "starts": starts,
        "resumes": resumes,
        "pids": pids,
        "process_identities": proc_idents,
        "distinct_process_count": distinct_procs,
        "sessions": sessions,
        "distinct_session_count": distinct_sessions,
        "worker_runs": worker_runs,
        "phases": phases_out,
        "continuity": continuity,
        "usage_summary": summarize_usage(phase_usage_lists),
    }


def _resolve_live_claude(ctx, claude_exe_override: list[str] | None) -> tuple[Config, list[str] | None, str | None, str | None]:
    """Build effective Config, verify preflight qualification, and return (cfg, exe, block_reason, cli_version)."""
    if claude_exe_override:
        data = copy.deepcopy(ctx.cfg.data)
        data["claude"]["exe"] = list(claude_exe_override)
        eff_cfg = Config(ctx.state_root, data)
    else:
        eff_cfg = ctx.cfg

    c = eff_cfg.section("claude")
    if c.get("model") != CLAUDE_MODEL or c.get("effort") != CLAUDE_EFFORT:
        raise AutoDispatchError(
            "FIXED_MODEL_POLICY",
            f"Claude benchmark requires exact {CLAUDE_MODEL}/{CLAUDE_EFFORT}",
            configured={"model": c.get("model"), "effort": c.get("effort")},
        )

    block = preflight.require_ok(ctx.store, eff_cfg, "claude", None, live_check=True)
    if block:
        return eff_cfg, None, block, None

    exe = preflight.resolve_exe(c["exe"])
    if not exe:
        return eff_cfg, None, f"claude executable {c['exe'][0]!r} not found", None

    cli_version = None
    row = preflight.latest(ctx.store, "claude", None, eff_cfg.get("preflight.max_age_hours", 24))
    if row:
        try:
            pf_rep = json.loads(row.get("report_json") or "{}")
            cli_version = (pf_rep.get("facts") or {}).get("claude_version")
        except ValueError:
            cli_version = None
    return eff_cfg, exe, None, cli_version


def run_abc(ctx, args) -> dict:
    started_mono = time.monotonic()
    started_iso = iso()
    modes = parse_modes(getattr(args, "modes", "A,B,C"))
    live = bool(getattr(args, "live", False))
    turn_timeout = validate_timeout(getattr(args, "turn_timeout", 1800))
    raw_override = getattr(args, "claude_exe", None)
    claude_override = list(raw_override) if raw_override else None
    requested_id = getattr(args, "run_id", None)

    base_claude_cfg = copy.deepcopy(ctx.cfg.section("claude"))
    base_claude_cfg["malformed_line_limit"] = ctx.cfg.get("workers.malformed_line_limit", 200)
    if base_claude_cfg.get("model") != CLAUDE_MODEL or base_claude_cfg.get("effort") != CLAUDE_EFFORT:
        raise AutoDispatchError(
            "FIXED_MODEL_POLICY",
            f"Claude benchmark requires exact {CLAUDE_MODEL}/{CLAUDE_EFFORT}",
        )
    if not live and raw_override is not None:
        return _reject_non_live_override(
            ctx.state_root, requested_id, "bench", "run", raw_override, started_mono, started_iso,
            extra={"requested_modes": modes},
        )

    run_id, run_dir, report_path = _allocate_run_dir(ctx.state_root, requested_id, "bench")

    limitations = [
        LIMITS_NOTE,
        "No token-to-subscription-quota conversion is performed.",
    ]
    if not live:
        limitations.insert(
            0,
            "OFFLINE/SIMULATED: no real model or provider was invoked; real live Claude A/B/C validation remains pending.",
        )

    report: dict = {
        "ok": False,
        "schema": BENCHMARK_SCHEMA,
        "action": "run",
        "run_id": run_id,
        "status": "IN_PROGRESS",
        "execution_mode": "LIVE" if live else "OFFLINE/SIMULATED",
        "live": live,
        "simulated": not live,
        "banner": LIVE_BANNER if live else OFFLINE_BANNER,
        "real_model_savings_claimed": False,
        "report_path": str(report_path),
        "run_dir": str(run_dir),
        "started_at": started_iso,
        "finished_at": None,
        "elapsed_s": 0.0,
        "requested_modes": modes,
        "turn_timeout_s": turn_timeout,
        "config": {
            "provider": "claude",
            "model": base_claude_cfg["model"],
            "effort": base_claude_cfg["effort"],
            "permission_mode": base_claude_cfg.get("permission_mode", "acceptEdits"),
            "restricted": bool(base_claude_cfg.get("restricted", True)),
            "tools": list(base_claude_cfg.get("tools") or []),
            "exe": None,
            "preflight_checked": live,
            "preflight_status": None,
            "env_scrubbed": True,
        },
        "fixture": {
            "name": "dedupe-cli-3phase",
            "description": "Tiny 3-phase Python CLI fixture (dedupe -> --ignore-case -> Unicode --sort).",
            "prompts": [{"phase": p["phase"], "id": p["id"], "prompt": p["prompt"]} for p in PHASE_DEFINITIONS],
        },
        "modes": {},
        "limitations": limitations,
    }

    fallback_cli_version: str | None = None
    try:
        if live:
            eff_cfg, exe, block_reason, fallback_cli_version = _resolve_live_claude(ctx, claude_override)
            if block_reason or exe is None:
                report["ok"] = False
                report["status"] = "BLOCKED"
                report["error"] = "PREFLIGHT_REQUIRED"
                report["message"] = block_reason or "claude preflight did not pass"
                report["config"]["preflight_status"] = "BLOCKED"
                report["finished_at"] = iso()
                report["elapsed_s"] = round(time.monotonic() - started_mono, 3)
                atomic_write_json(report_path, report)
                return report
            report["config"]["preflight_status"] = "PASS"
            claude_cfg = copy.deepcopy(eff_cfg.section("claude"))
            claude_cfg["malformed_line_limit"] = eff_cfg.get("workers.malformed_line_limit", 200)
        else:
            claude_cfg = base_claude_cfg
            fake_script, fake_sessions = _materialize_fake_cli(run_dir)
            exe = [sys.executable, "-B", str(fake_script), "--fake-state-dir", str(fake_sessions)]
            if _TEST_OFFLINE_SCENARIO is not None:
                scen, fphase = _TEST_OFFLINE_SCENARIO
                exe += ["--fake-scenario", scen, "--fake-fail-phase", str(fphase)]

        report["config"]["exe"] = list(exe)
        settings_path = _write_claude_settings(run_dir, claude_cfg["model"])
        env = preflight.scrubbed_env()
        atomic_write_json(report_path, report)

        for mode in modes:
            mode_rep = _run_mode(
                mode=mode,
                run_id=run_id,
                run_dir=run_dir,
                exe=exe,
                claude_cfg=claude_cfg,
                settings_path=settings_path,
                turn_timeout=turn_timeout,
                env=env,
                fallback_cli_version=fallback_cli_version,
            )
            report["modes"][mode] = mode_rep
            atomic_write_json(report_path, report)

        mode_statuses = [report["modes"][m]["status"] for m in modes]
        if all(s == "PASS" for s in mode_statuses):
            report["status"] = "PASS"
            report["ok"] = True
        elif any(s == "OUTCOME_UNKNOWN" for s in mode_statuses):
            report["status"] = "OUTCOME_UNKNOWN"
            report["ok"] = False
        else:
            report["status"] = "FAILED"
            report["ok"] = False
    except Exception as exc:
        report["ok"] = False
        if report["status"] == "IN_PROGRESS":
            report["status"] = "FAILED"
        report["error"] = getattr(exc, "code", type(exc).__name__)
        report["message"] = str(exc)
        raise
    finally:
        report["finished_at"] = iso()
        report["elapsed_s"] = round(time.monotonic() - started_mono, 3)
        atomic_write_json(report_path, report)

    return report


# --------------------------------------------------------- recovery action
def run_recovery(ctx, args) -> dict:
    started_mono = time.monotonic()
    started_iso = iso()
    kind = str(getattr(args, "kind", "forced") or "forced").lower()
    if kind not in ("graceful", "forced"):
        raise AutoDispatchError("INVALID_KIND", f"recovery --kind must be 'graceful' or 'forced', got {kind!r}")
    live = bool(getattr(args, "live", False))
    turn_timeout = validate_timeout(getattr(args, "turn_timeout", 1800))
    raw_override = getattr(args, "claude_exe", None)
    requested_id = getattr(args, "run_id", None)

    if not live and raw_override is not None:
        return _reject_non_live_override(
            ctx.state_root, requested_id, "bench-rec", "recovery", raw_override, started_mono, started_iso,
            extra={"kind": kind, "termination_kind": kind},
        )

    run_id, run_dir, report_path = _allocate_run_dir(ctx.state_root, requested_id, "bench-rec")

    if live:
        rep = {
            "ok": False,
            "schema": BENCHMARK_SCHEMA,
            "action": "recovery",
            "run_id": run_id,
            "status": "UNSUPPORTED",
            "error": "UNSUPPORTED",
            "kind": kind,
            "execution_mode": "LIVE",
            "live": True,
            "simulated": False,
            "banner": LIVE_BANNER,
            "real_model_savings_claimed": False,
            "report_path": str(report_path),
            "started_at": started_iso,
            "finished_at": iso(),
            "elapsed_s": round(time.monotonic() - started_mono, 3),
            "message": (
                f"Live recovery benchmark (kind={kind}) is unsupported in this bounded pass; "
                "no real provider worker was launched or terminated."
            ),
            "evidence": {
                "reason": "Live mid-turn interruption/recovery is not fabricated or executed in this pass.",
                "offline_alternative": f"nexus benchmark recovery --kind {kind}",
                "operational_recovery_commands": [
                    "nexus doctor",
                    "nexus recover --task <TASK_ID>",
                    "nexus reconcile --turn <TURN_ID> --as completed|failed|abandoned --note <NOTE>",
                ],
            },
            "next_step": (
                f"Run `nexus benchmark recovery --kind {kind}` to validate owned-worker termination "
                "and reconciliation offline, or inspect a real task with `nexus recover`."
            ),
        }
        atomic_write_json(report_path, rep)
        return rep

    claude_cfg = copy.deepcopy(ctx.cfg.section("claude"))
    claude_cfg["malformed_line_limit"] = ctx.cfg.get("workers.malformed_line_limit", 200)
    settings_path = _write_claude_settings(run_dir, claude_cfg["model"])
    workdir = _prepare_workspace(run_dir, f"recovery_{kind}")
    log_dir = run_dir / "logs" / f"recovery_{kind}"
    log_dir.mkdir(parents=True, exist_ok=True)
    env = preflight.scrubbed_env()

    fake_script, fake_sessions = _materialize_fake_cli(run_dir)
    scenario = "normal" if kind == "graceful" else "hang_after_ack"
    exe = [
        sys.executable, "-B", str(fake_script),
        "--fake-state-dir", str(fake_sessions),
        "--fake-scenario", scenario,
        "--fake-fail-phase", "1",
    ]

    report: dict = {
        "ok": False,
        "schema": BENCHMARK_SCHEMA,
        "action": "recovery",
        "run_id": run_id,
        "status": "IN_PROGRESS",
        "kind": kind,
        "termination_kind": kind,
        "execution_mode": "OFFLINE/SIMULATED",
        "live": False,
        "simulated": True,
        "banner": OFFLINE_BANNER,
        "real_model_savings_claimed": False,
        "report_path": str(report_path),
        "started_at": started_iso,
        "finished_at": None,
        "elapsed_s": 0.0,
        "distinction": {
            "graceful": "Closes stdin after turn settlement -> clean exit 0, COMPLETED/PASS, no OUTCOME_UNKNOWN, no reconciliation required.",
            "forced": "Terminates owned process tree mid-turn after ACK -> OUTCOME_UNKNOWN/FAIL_EOF, explicit reconciliation required, never replayed automatically.",
        },
        "worker": None,
        "turn": None,
        "outcome_unknown": False,
        "reconciliation_required": False,
        "automatic_replay_attempted": False,
        "reconciliation": None,
        "limitations": [
            "OFFLINE/SIMULATED: exercises local owned-worker process trees and real SQLite/reconcile contracts using a fake CLI, not a live provider.",
            LIMITS_NOTE,
        ],
    }

    worker: PersistentWorker | None = None
    bench_store = None
    try:
        obs = _WorkerObserver()
        spec = _make_claude_spec(exe, workdir, claude_cfg, settings_path)
        wid = f"bw-rec-{kind}-{new_id('w')[-6:]}"
        worker = PersistentWorker(
            wid, "claude", spec, log_dir, env=env,
            malformed_limit=int(claude_cfg.get("malformed_line_limit", 200)),
            on_event=obs.on_event,
        )
        pid = worker.start()
        ident = worker.identity
        turn_id = f"{run_id}-rec-1"

        if kind == "graceful":
            obs.begin_turn()
            handle = worker.send(PHASE_DEFINITIONS[0]["prompt"], turn_id, timeout=turn_timeout, msg_uuid=new_uuid())
            outcome = _wait_turn_bounded(worker, handle, turn_timeout)
            alive_before = same_process_alive(pid, ident)
            stop_steps = worker.stop(grace=10.0)
            alive_after = same_process_alive(pid, ident)
            snap = obs.snapshot_turn(worker.init_verified)

            report["worker"] = {
                "worker_id": wid,
                "pid": pid,
                "proc_identity": ident,
                "observed_session_id": snap["observed_session_id"],
                "cwd": str(workdir),
                "exit_code": worker.exit_code,
                "stop_steps": stop_steps,
                "alive_before_stop": alive_before,
                "alive_after_stop": alive_after,
                "turns_sent": worker.turns_sent,
            }
            report["turn"] = {
                "turn_id": turn_id,
                "status": outcome.status,
                "gate": outcome.gate,
                "acked": bool(outcome.acked),
                "error": outcome.error,
                "elapsed_s": round(outcome.elapsed, 3),
            }
            report["outcome_unknown"] = outcome.status == "OUTCOME_UNKNOWN"
            report["reconciliation_required"] = outcome.status == "OUTCOME_UNKNOWN"
            report["automatic_replay_attempted"] = worker.turns_sent > 1

            passed = (
                outcome.status == "COMPLETED"
                and outcome.gate in ("PASS", "PASS_WITH_DENIALS")
                and worker.init_verified
                and worker.exit_code == 0
                and "exited gracefully" in stop_steps
                and not alive_after
                and worker.turns_sent == 1
            )
            report["ok"] = passed
            report["status"] = "PASS" if passed else "FAILED"
        else:
            # Forced mid-turn termination -> OUTCOME_UNKNOWN -> explicit reconciliation, no replay.
            bench_state_dir = run_dir / "state"
            bench_state_dir.mkdir(parents=True, exist_ok=True)
            bench_store = open_store(bench_state_dir)
            _, task_id = _seed_isolated_task(bench_store, bench_state_dir, run_id)
            msg_path = bench_state_dir / "turn_msg.txt"
            atomic_write_text(msg_path, PHASE_DEFINITIONS[0]["prompt"])
            msg_uuid = new_uuid()
            with bench_store.tx():
                bench_store.insert("turns", {
                    "turn_id": turn_id,
                    "task_id": task_id,
                    "role": "claude",
                    "kind": "implement",
                    "session_pk": None,
                    "worker_id": wid,
                    "idempotency_key": f"rec-{run_id}",
                    "request_hash": sha256_text(PHASE_DEFINITIONS[0]["prompt"]),
                    "input_delta_hash": None,
                    "message_path": str(msg_path),
                    "msg_uuid": msg_uuid,
                    "snapshot_sha": None,
                    "support_id": None,
                    "status": "SENT",
                    "gate": None,
                    "acked": 0,
                    "submitted_at": now(),
                    "sent_at": now(),
                    "finished_at": None,
                    "retry_count": 0,
                    "result_path": None,
                    "error": None,
                    "reconciled_as": None,
                    "reconcile_note": None,
                    "context_json": None,
                })

            obs.begin_turn()
            handle = worker.send(PHASE_DEFINITIONS[0]["prompt"], turn_id, timeout=turn_timeout, msg_uuid=msg_uuid)

            # Wait bounded time for delivery ACK (proving turn reached worker before forced kill).
            ack_deadline = time.monotonic() + min(10.0, turn_timeout)
            while not handle.acked and not handle.done.is_set() and time.monotonic() < ack_deadline:
                time.sleep(0.02)

            alive_before = same_process_alive(pid, ident)
            # Wait briefly for partial_work.tmp from bundled fake fixture so partial side effect is observable.
            p_deadline = time.monotonic() + 2.0
            while not (workdir / "partial_work.tmp").exists() and time.monotonic() < p_deadline:
                time.sleep(0.02)

            kill_step = worker.owned.terminate_tree() if worker.owned else "no process"
            outcome = _wait_turn_bounded(worker, handle, min(15.0, turn_timeout))
            stop_steps = worker.stop(grace=2.0)
            alive_after = same_process_alive(pid, ident)
            snap = obs.snapshot_turn(worker.init_verified)
            partial_exists = (workdir / "partial_work.tmp").is_file()

            with bench_store.tx():
                bench_store.update("turns", {"turn_id": turn_id}, {
                    "status": outcome.status,
                    "gate": outcome.gate,
                    "acked": 1 if outcome.acked else 0,
                    "finished_at": now(),
                    "error": outcome.error,
                })

            before_row = bench_store.q1("SELECT status, gate, acked, reconciled_as FROM turns WHERE turn_id=?", (turn_id,))
            reconcile_res = None
            reconcile_err = None
            after_row = before_row
            if before_row and before_row["status"] == "OUTCOME_UNKNOWN":
                bench_ctx = types.SimpleNamespace(
                    state_root=bench_state_dir,
                    cfg=ctx.cfg,
                    store=bench_store,
                    task_dir=lambda tid: bench_state_dir / "tasks" / tid,
                )
                try:
                    reconcile_res = tasks.reconcile(
                        bench_ctx, turn_id, "abandoned",
                        "OFFLINE/SIMULATED forced mid-turn termination benchmark reconciliation",
                    )
                except AutoDispatchError as exc:
                    reconcile_err = exc.to_dict()
                after_row = bench_store.q1(
                    "SELECT status, gate, acked, reconciled_as, reconcile_note FROM turns WHERE turn_id=?",
                    (turn_id,),
                )

            report["worker"] = {
                "worker_id": wid,
                "pid": pid,
                "proc_identity": ident,
                "observed_session_id": snap["observed_session_id"],
                "cwd": str(workdir),
                "exit_code": worker.exit_code,
                "kill_step": kill_step,
                "cleanup_steps": stop_steps,
                "alive_before_kill": alive_before,
                "alive_after_kill": alive_after,
                "turns_sent": worker.turns_sent,
            }
            report["turn"] = {
                "turn_id": turn_id,
                "task_id": task_id,
                "status": outcome.status,
                "gate": outcome.gate,
                "acked": bool(outcome.acked),
                "error": outcome.error,
                "elapsed_s": round(outcome.elapsed, 3),
                "partial_side_effect_observed": partial_exists,
            }
            report["outcome_unknown"] = outcome.status == "OUTCOME_UNKNOWN"
            report["reconciliation_required"] = outcome.status == "OUTCOME_UNKNOWN"
            report["automatic_replay_attempted"] = worker.turns_sent > 1
            report["reconciliation"] = {
                "before_reconciled_as": before_row["reconciled_as"] if before_row else None,
                "result": reconcile_res,
                "error": reconcile_err,
                "after_reconciled_as": after_row["reconciled_as"] if after_row else None,
            }

            passed = (
                outcome.status == "OUTCOME_UNKNOWN"
                and outcome.gate == "FAIL_EOF"
                and bool(outcome.acked)
                and not alive_after
                and worker.turns_sent == 1
                and before_row is not None
                and before_row["reconciled_as"] is None
                and isinstance(reconcile_res, dict)
                and reconcile_res.get("ok") is True
                and after_row is not None
                and after_row["reconciled_as"] == "abandoned"
            )
            report["ok"] = passed
            report["status"] = "PASS" if passed else "FAILED"
    except Exception as exc:
        report["ok"] = False
        report["status"] = "FAILED"
        report["error"] = getattr(exc, "code", type(exc).__name__)
        report["message"] = str(exc)
        raise
    finally:
        if worker is not None:
            try:
                worker.stop(grace=2.0)
            except Exception:
                pass
        if bench_store is not None:
            try:
                bench_store.close()
            except Exception:
                pass
        report["finished_at"] = iso()
        report["elapsed_s"] = round(time.monotonic() - started_mono, 3)
        atomic_write_json(report_path, report)

    return report


# --------------------------------------------------------- support action
def run_support(ctx, args) -> dict:
    started_mono = time.monotonic()
    started_iso = iso()
    live = bool(getattr(args, "live", False))
    requested_id = getattr(args, "run_id", None)
    run_id, run_dir, report_path = _allocate_run_dir(ctx.state_root, requested_id, "bench-sup")

    if live:
        rep = {
            "ok": False,
            "schema": BENCHMARK_SCHEMA,
            "action": "support",
            "run_id": run_id,
            "status": "UNSUPPORTED",
            "error": "UNSUPPORTED",
            "execution_mode": "LIVE",
            "live": True,
            "simulated": False,
            "live_mcp_end_to_end": False,
            "banner": LIVE_BANNER,
            "real_model_savings_claimed": False,
            "report_path": str(report_path),
            "started_at": started_iso,
            "finished_at": iso(),
            "elapsed_s": round(time.monotonic() - started_mono, 3),
            "message": (
                "Live MCP end-to-end support benchmark is unsupported in this bounded pass; "
                "no real provider or MCP session was started."
            ),
            "evidence": {
                "reason": "Live worker-to-MCP support round-trip is intentionally not fabricated here.",
                "offline_alternative": "nexus benchmark support",
            },
            "next_step": (
                "Run `nexus benchmark support` for offline SQLite support-queue verification "
                "(PENDING -> CLAIMED -> FULFILLED with asset provenance), or exercise MCP during a qualified live task."
            ),
        }
        atomic_write_json(report_path, rep)
        return rep

    report: dict = {
        "ok": False,
        "schema": BENCHMARK_SCHEMA,
        "action": "support",
        "run_id": run_id,
        "status": "IN_PROGRESS",
        "execution_mode": "OFFLINE/SIMULATED",
        "live": False,
        "simulated": True,
        "live_mcp_end_to_end": False,
        "banner": OFFLINE_BANNER,
        "real_model_savings_claimed": False,
        "report_path": str(report_path),
        "started_at": started_iso,
        "finished_at": None,
        "elapsed_s": 0.0,
        "note": (
            "Exercises real local support queue request/claim/fulfill contracts with provenance "
            "against an isolated SQLite store. This is NOT a live MCP end-to-end provider test."
        ),
        "limitations": [
            "OFFLINE/SIMULATED: exercises local support queue SQLite contracts only, not live provider MCP end-to-end.",
            "No real provider or network was contacted.",
        ],
    }

    bench_store = None
    try:
        bench_state_dir = run_dir / "state"
        bench_state_dir.mkdir(parents=True, exist_ok=True)
        bench_store = open_store(bench_state_dir)
        support.ensure_capabilities(bench_store)
        _, task_id = _seed_isolated_task(bench_store, bench_state_dir, run_id)

        artifact_path = run_dir / "artifacts" / "sample_1x1.png"
        atomic_write_bytes(artifact_path, _minimal_png_1x1())

        transitions: list[str] = []
        created = support.request(
            bench_store,
            task_id,
            None,
            "benchmark-offline",
            {
                "type": "image",
                "purpose": "OFFLINE/SIMULATED support queue lifecycle and provenance verification",
                "inputs": {"format": "png", "size": "1x1"},
                "output_contract": "PNG asset with source and license provenance",
                "blocking": False,
                "idempotency_key": f"bench-sup-{run_id}",
            },
        )
        rid = created["request_id"]
        transitions.append(created["status"])

        open_after_request = support.list_requests(bench_store, task_id, open_only=True)

        claimed = support.claim(bench_store, rid, "codex-benchmark-offline")
        transitions.append(claimed["status"])

        # Negative provenance guard: image fulfillment without source/license must fail.
        provenance_guard_enforced = False
        provenance_guard_error = None
        try:
            support.fulfill(
                bench_store, rid,
                {"summary": "missing required provenance"},
                [str(artifact_path)],
                "codex-benchmark-offline",
            )
        except AutoDispatchError as exc:
            provenance_guard_enforced = exc.code == "ASSET_PROVENANCE_REQUIRED"
            provenance_guard_error = exc.code

        fulfilled = support.fulfill(
            bench_store,
            rid,
            {
                "source": "offline-benchmark-fixture",
                "license": "CC0-1.0",
                "summary": "OFFLINE/SIMULATED 1x1 PNG artifact for support-queue provenance check",
                "offline_simulated": True,
            },
            [str(artifact_path)],
            "codex-benchmark-offline",
        )
        transitions.append(fulfilled["status"])

        fetched = support.get(bench_store, rid)
        open_after_fulfill = support.list_requests(bench_store, task_id, open_only=True)
        notices = [n["kind"] for n in bench_store.notices_after(task_id, 0)]

        asset_info = (fetched.get("result_paths") or [None])[0]
        asset_valid = (
            isinstance(asset_info, dict)
            and bool(asset_info.get("sha256"))
            and asset_info.get("format") == "png"
            and asset_info.get("width") == 1
            and asset_info.get("height") == 1
            and asset_info.get("alpha") is True
        )

        passed = (
            transitions == ["PENDING", "CLAIMED", "FULFILLED"]
            and len(open_after_request) == 1
            and len(open_after_fulfill) == 0
            and provenance_guard_enforced
            and fetched.get("status") == "FULFILLED"
            and isinstance(fetched.get("result"), dict)
            and fetched["result"].get("source") == "offline-benchmark-fixture"
            and fetched["result"].get("license") == "CC0-1.0"
            and asset_valid
        )

        report.update({
            "ok": passed,
            "status": "PASS" if passed else "FAILED",
            "queue_db_path": str(bench_store.path),
            "task_id": task_id,
            "request_id": rid,
            "capability": fetched.get("capability"),
            "transitions": transitions,
            "open_before_fulfill": len(open_after_request),
            "open_after_fulfill": len(open_after_fulfill),
            "provenance_guard_enforced": provenance_guard_enforced,
            "provenance_guard_error": provenance_guard_error,
            "provenance": {
                "source": (fetched.get("result") or {}).get("source"),
                "license": (fetched.get("result") or {}).get("license"),
                "asset": asset_info,
            },
            "notices_observed": notices,
            "final_request": fetched,
        })
    except Exception as exc:
        report["ok"] = False
        report["status"] = "FAILED"
        report["error"] = getattr(exc, "code", type(exc).__name__)
        report["message"] = str(exc)
        raise
    finally:
        if bench_store is not None:
            try:
                bench_store.close()
            except Exception:
                pass
        report["finished_at"] = iso()
        report["elapsed_s"] = round(time.monotonic() - started_mono, 3)
        atomic_write_json(report_path, report)

    return report


# --------------------------------------------------------- show action
def show_report(ctx, args) -> dict:
    run_id = getattr(args, "run_id", None)
    bench_root = _benchmarks_root(ctx.state_root)
    if run_id is not None:
        _, _, report_path = _contained_run_paths(ctx.state_root, run_id)
        if not report_path.is_file():
            return {
                "ok": False,
                "action": "show",
                "error": "REPORT_NOT_FOUND",
                "message": f"benchmark report not found for run_id={run_id!r}",
                "run_id": run_id,
                "report_path": str(report_path),
            }
        try:
            data = json.loads(report_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return {
                "ok": False,
                "action": "show",
                "error": "REPORT_CORRUPT",
                "message": f"failed to read benchmark report for run_id={run_id!r}: {exc}",
                "run_id": run_id,
                "report_path": str(report_path),
            }
        return {
            "ok": True,
            "action": "show",
            "run_id": run_id,
            "report_path": str(report_path),
            "report": data,
        }

    runs: list[dict] = []
    if bench_root.is_dir():
        for entry in sorted(bench_root.iterdir()):
            if _is_reparse_or_symlink(entry) or not entry.is_dir():
                continue
            try:
                validate_run_id(entry.name)
            except AutoDispatchError:
                continue
            rp = entry / "report.json"
            if _is_reparse_or_symlink(rp) or not rp.is_file():
                continue
            if not resolves_inside(str(bench_root), f"{entry.name}/report.json"):
                continue
            summary = {
                "run_id": entry.name,
                "report_path": str(rp),
                "action": None,
                "live": None,
                "ok": None,
                "status": None,
                "started_at": None,
            }
            try:
                data = json.loads(rp.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    for k in ("action", "live", "ok", "status", "started_at", "execution_mode"):
                        if k in data:
                            summary[k] = data[k]
            except (OSError, ValueError):
                summary["status"] = "CORRUPT"
            runs.append(summary)
    runs.sort(key=lambda r: (str(r.get("started_at") or ""), r["run_id"]), reverse=True)
    return {
        "ok": True,
        "action": "show",
        "benchmarks_dir": str(bench_root),
        "runs": runs,
    }


# --------------------------------------------------------- CLI entrypoint
def run_cli(ctx, args) -> dict:
    """Entrypoint called by ``autodispatch.cli.cmd_benchmark``."""
    action = getattr(args, "action", None)
    try:
        if action == "run":
            return run_abc(ctx, args)
        if action == "recovery":
            return run_recovery(ctx, args)
        if action == "support":
            return run_support(ctx, args)
        if action == "show":
            return show_report(ctx, args)
        raise AutoDispatchError("BAD_ACTION", f"unknown benchmark action: {action!r}")
    except AutoDispatchError as exc:
        return exc.to_dict()
