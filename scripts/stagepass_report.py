"""Join a completed, Nexus-only Stagepass run with its later offline grade.

Usage: python scripts/stagepass_report.py RUN_DIRECTORY
Reads data only. Does not import the run's scripts or modify frozen artifacts.
Exit 0 for a clean pass, 1 for findings, 2 for missing or inconsistent inputs.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path


def _decode(data):
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError
        return result
    return json.loads(data, object_pairs_hook=unique)


def _counts(ids, rows):
    if not isinstance(ids, list) or not isinstance(rows, dict) or len(set(ids)) != len(ids) or rows.keys() - set(ids):
        raise ValueError
    counts = {"total": len(ids), "passed": 0, "failed": 0, "unverified": 0}
    for key in ids:
        status = rows.get(key, {}).get("status")
        counts[{"pass": "passed", "fail": "failed"}.get(status, "unverified")] += 1
    return counts


def _comparison_tokens(metrics, arm):
    """Stagepass comparison convention, not billing. Never add cache reads or reasoning twice."""
    providers = metrics.get("nexus_providers", {}).get("providers", {})
    claude = providers.get("claude", {}).get("tokens") or {}
    gemini = providers.get("gemini", {}).get("tokens") or {}
    fields = (arm.get("uncached_input_derived"), (arm.get("final_reported_native_usage_once") or {}).get("output"),
              claude.get("input"), claude.get("cache_write"), claude.get("output"), gemini.get("total"))
    return sum(fields) if all(type(n) is int and n >= 0 for n in fields) else None


def summarize(root: Path) -> dict:
    def read(name):
        return _decode((root / name).read_bytes())

    plan = read("measurement-plan.json")
    metrics = read("metrics.json")
    arm = metrics["arms"]["nexus"]
    others = [row for name, row in metrics["arms"].items() if name != "nexus"]
    if (plan["suite"] != "stagepass" or plan["fresh_current_arms"] != ["nexus"]
            or any(row["status"] != "not_started" or row.get("finalized") for row in others)
            or arm["status"] != "completed" or arm["finalized"] is not True
            or arm["frozen_inputs_match_at_completion"] is not True or arm["owned_workers_stopped"] is not True
            or arm["cleanup_error"] or arm["product_changed_during_cleanup"] is not False):
        raise ValueError
    protocol = "evaluator/protocol.json"
    raw = (root / protocol).read_bytes()
    if hashlib.sha256(raw).hexdigest() != read("oracle-frozen.json")["files"][protocol]:
        raise ValueError
    spec = _decode(raw)
    if not spec["cases"] or set(spec["cases"]) & set(spec["supplemental"]):
        raise ValueError

    # The metrics extractor and the browser harness use different filenames.
    # A shared results.json cannot identify an arm in a multi-arm experiment.
    candidates = [root / "evaluator" / name for name in ("nexus-grade.json", "results.json")]
    paths = [path for path in candidates if path.is_file()]
    if not paths or any(path.stat().st_mtime < arm["end_epoch"] for path in paths):
        raise ValueError
    data = paths[0].read_bytes()
    grade = _decode(data)
    if any(_decode(path.read_bytes()) != grade for path in paths[1:]) or grade["version"] != spec["version"]:
        raise ValueError
    common = _counts(spec["cases"], grade["records"])
    extra = _counts(spec["supplemental"], grade["extras"])
    if grade["summary"] != common or not all(isinstance(grade[k], list) for k in ("errors", "external")):
        raise ValueError
    errors = len(grade["errors"]) + int(bool(grade.get("error") or grade.get("fatalError")))
    external = len(grade["external"])
    complete = not (errors or common["unverified"] or extra["unverified"])
    return {"ok": complete and not (common["failed"] or extra["failed"] or external),
            "grading_complete": complete, "source": paths[0].name, "artifact_sha256": hashlib.sha256(data).hexdigest(),
            "common": common, "extra": extra, "errors": errors, "external": external,
            "wall_s": arm["wall_s"], "comparison_tokens": _comparison_tokens(metrics, arm)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_directory", type=Path)
    args = parser.parse_args()
    try:
        result = summarize(args.run_directory)
    except (OSError, AttributeError, TypeError, ValueError, KeyError, RecursionError):
        print(json.dumps({"ok": False, "grading_complete": False, "error": "Missing or inconsistent run evidence"}))
        return 2
    print(json.dumps(result))
    return int(not result["ok"])


if __name__ == "__main__":
    raise SystemExit(main())
