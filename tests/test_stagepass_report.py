"""Offline report contract. Never execute a benchmark runner or a grader."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "stagepass_report.py"


def write(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")


@pytest.fixture
def run_dir(tmp_path):
    evaluator = tmp_path / "evaluator"
    evaluator.mkdir()
    protocol = evaluator / "protocol.json"
    write(protocol, {"version": "sample", "cases": ["a", "b"], "supplemental": ["c"]})
    write(tmp_path / "oracle-frozen.json", {"files": {
        "evaluator/protocol.json": hashlib.sha256(protocol.read_bytes()).hexdigest()}})
    write(tmp_path / "measurement-plan.json", {"suite": "stagepass", "fresh_current_arms": ["nexus"]})
    arm = {"status": "completed", "finalized": True, "wall_s": 123.5, "end_epoch": 1,
           "owned_workers_stopped": True, "cleanup_error": False, "product_changed_during_cleanup": False,
           "frozen_inputs_match_at_completion": True, "grading_complete": False,
           "frontend_assessment": {"status": "pending"}, "uncached_input_derived": 31,
           "final_reported_native_usage_once": {"output": 6, "cache_read": 9001}}
    providers = {"claude": {"tokens": {"input": 1, "cache_write": 45, "output": 15, "reasoning": 6}},
                 "gemini": {"tokens": {"total": 16, "cache_read": 999}}}
    write(tmp_path / "metrics.json", {"arms": {"nexus": arm}, "nexus_providers": {"providers": providers}})
    write(evaluator / "results.json", {
        "version": "sample", "summary": {"total": 2, "passed": 2, "failed": 0, "unverified": 0},
        "records": {"a": {"status": "pass", "evidence": "private"}, "b": {"status": "pass"}},
        "extras": {"c": {"status": "pass"}}, "errors": [], "external": []})
    return tmp_path


def report(root, code):
    result = subprocess.run([sys.executable, "-B", SCRIPT, root], capture_output=True, timeout=10)
    assert result.returncode == code, result
    assert b"private" not in result.stdout + result.stderr
    return json.loads(result.stdout)


@pytest.mark.parametrize("name", ["results.json", "nexus-grade.json"])
def test_late_grade_joins_without_mutating_frozen_run_or_double_counting_tokens(run_dir, name):
    if name != "results.json":
        (run_dir / "evaluator/results.json").rename(run_dir / "evaluator" / name)
    def files():
        return {p: p.read_bytes() for p in run_dir.rglob("*") if p.is_file()}
    original = files()
    summary = report(run_dir, 0)
    assert summary["grading_complete"] and summary["source"] == name
    assert summary["common"]["passed"] == 2 and summary["extra"]["passed"] == 1
    assert summary["comparison_tokens"] == 114 and summary["wall_s"] == 123.5
    assert files() == original


@pytest.mark.parametrize("issue", ["failed", "missing", "unverified", "error", "external"])
def test_grade_does_not_promote_incomplete_or_failed_evidence(run_dir, issue):
    path = run_dir / "evaluator/results.json"
    grade = json.loads(path.read_bytes())
    if issue in ("failed", "unverified"):
        grade["extras"]["c"]["status"] = "fail" if issue == "failed" else "unverified"
    elif issue == "missing":
        grade["extras"].clear()
    else:
        grade["errors" if issue == "error" else "external"].append("private")
    write(path, grade)
    result = report(run_dir, 1)
    assert result["ok"] is False
    if issue == "failed":
        assert result["extra"]["failed"] == 1
    if issue in ("missing", "unverified"):
        assert result["extra"]["unverified"] == 1 and not result["grading_complete"]


def test_incomplete_usage_cannot_be_mistaken_for_a_reduction(run_dir):
    path = run_dir / "metrics.json"
    data = json.loads(path.read_bytes())
    del data["nexus_providers"]["providers"]["claude"]["tokens"]["cache_write"]
    write(path, data)
    assert report(run_dir, 0)["comparison_tokens"] is None


@pytest.mark.parametrize("issue", ["wrong-arm", "second-run", "stale", "changed", "wrong-count", "different-cases",
                                   "conflict", "cleanup", "partial", "bad-errors", "duplicate"])
def test_report_refuses_ambiguous_stale_or_inconsistent_runs(run_dir, issue):
    path = run_dir / "evaluator/results.json"
    if issue == "wrong-arm":
        write(run_dir / "measurement-plan.json", {"suite": "stagepass", "fresh_current_arms": ["codex-solo"]})
    elif issue in ("second-run", "cleanup", "partial"):
        metrics = run_dir / "metrics.json"
        data = json.loads(metrics.read_bytes())
        if issue == "second-run":
            data["arms"]["codex-solo"] = {"status": "completed", "finalized": True}
        elif issue == "cleanup":
            data["arms"]["nexus"]["product_changed_during_cleanup"] = True
        else:
            data["arms"]["nexus"]["finalized"] = False
        write(metrics, data)
    elif issue == "duplicate":
        path.write_bytes(path.read_bytes().replace(b'"a": {', b'"a":{"status":"fail"}, "a": {'))
    elif issue == "stale":
        import os
        os.utime(path, (0, 0))
    elif issue == "changed":
        write(run_dir / "evaluator/protocol.json", {"version": "sample", "cases": ["a"]})
    elif issue == "conflict":
        write(path.with_name("nexus-grade.json"), {"error": "private"})
    else:
        grade = json.loads(path.read_bytes())
        if issue == "bad-errors":
            grade["errors"] = {}
        elif issue == "wrong-count":
            grade["summary"]["passed"] = 1
        else:
            grade["records"]["other"] = grade["records"].pop("b")
        write(path, grade)
    assert report(run_dir, 2)["ok"] is False
