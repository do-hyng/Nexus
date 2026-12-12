"""Record a pre-edit source baseline atomically; no provider or product execution."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys
import time
import uuid

STAGES = ("initial_code", "addition1_code", "addition2_code", "final_verify")


def source_snapshot(target: Path) -> dict[str, str] | None:
    try:
        return {
            path.relative_to(target).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(target.rglob("*.py"))
            if not any(part in (".git", ".venv", "__pycache__")
                       for part in path.relative_to(target).parts)
        }
    except (FileNotFoundError, PermissionError):
        return None


def read_markers(logs: Path) -> list[dict]:
    path = logs / "stages.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()]


def baseline_digest(baseline: dict[str, str]) -> str:
    data = json.dumps(baseline, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def record_stage(stage: str, target: Path, logs: Path, run_id: str) -> dict:
    """The caller waits for this function to finish before permitting a code edit."""
    if stage not in STAGES or not run_id:
        raise ValueError("valid stage and fresh run ID required")
    target = target.resolve(strict=True)
    logs = logs.resolve(strict=True)
    lock = logs / "stages.lock"
    lock_fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    temporary = logs / ("stages." + uuid.uuid4().hex + ".tmp")
    try:
        previous = read_markers(logs)
        if [row["stage"] for row in previous] != list(STAGES[:len(previous)]):
            raise ValueError("existing stage sequence is invalid")
        if len(previous) >= len(STAGES) or stage != STAGES[len(previous)]:
            raise ValueError("stage must be recorded once in the prescribed order")
        if any(row.get("run_id") != run_id for row in previous):
            raise ValueError("stage log belongs to another run")
        baseline = source_snapshot(target)
        if baseline is None or source_snapshot(target) != baseline:
            raise RuntimeError("source changed while capturing the pre-edit baseline")
        row = {
            "schema": "nexus-stage/2", "run_id": run_id, "stage": stage,
            "target": str(target), "epoch": time.time(),
            "monotonic_ns": time.monotonic_ns(), "source_baseline": baseline,
            "source_baseline_sha256": baseline_digest(baseline),
        }
        with temporary.open("x", encoding="utf-8", newline="\n") as stream:
            for entry in [*previous, row]:
                stream.write(json.dumps(entry, ensure_ascii=True) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        # A Windows reader can briefly hold the destination without delete sharing.
        # The caller still waits here before writing product files; publish only once.
        deadline = time.monotonic() + 1
        while True:
            try:
                os.replace(temporary, logs / "stages.jsonl")
                break
            except PermissionError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(.01)
        return row
    finally:
        temporary.unlink(missing_ok=True)
        os.close(lock_fd)
        lock.unlink()


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("usage: stage.py STAGE")
    record_stage(sys.argv[1], Path(os.environ["MEASUREMENT_TARGET"]),
                 Path(__file__).resolve().parent, os.environ["MEASUREMENT_RUN_ID"])
    print("stage recorded:", sys.argv[1], flush=True)


if __name__ == "__main__":
    main()
