"""Offline pytest test runner with zero-test and unexpected-skip enforcement.

Collects both pytest function/fixture tests and unittest.TestCase suites via
`python -m pytest tests`, failing if zero tests run, any test fails/errors, or
any test is skipped for an unapproved reason.
"""
from __future__ import annotations

import argparse
import importlib.util
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

MIN_PYTHON = (3, 10)
REPO_ROOT = Path(__file__).resolve().parent.parent

# Optional environment skips that are explicitly expected (e.g. pwsh absent on
# Windows PowerShell-only machines, or explicit live-provider opt-in tests).
DEFAULT_ALLOWED_SKIP_REGEX = r"(?i)(?:\bpwsh\b|powershell\s*7|live\s+provider|NEXUS_LIVE|opt-in)"


def ensure_python_version() -> None:
    if sys.version_info < MIN_PYTHON:
        req = ".".join(str(x) for x in MIN_PYTHON)
        cur = ".".join(str(x) for x in sys.version_info[:3])
        raise SystemExit(f"Python {req}+ is required (running {cur}).")


def evaluate_junit_xml(
    xml_path: Path,
    *,
    allowed_skip_regex: str | None = DEFAULT_ALLOWED_SKIP_REGEX,
) -> dict:
    """Parse JUnit XML and validate counts and skip reasons."""
    tree = ET.parse(xml_path)
    root = tree.getroot()
    suites = [root] if root.tag == "testsuite" else list(root.findall("testsuite"))

    total = 0
    failures = 0
    errors = 0
    skipped = 0
    skipped_cases: list[dict] = []

    for suite in suites:
        total += int(suite.attrib.get("tests", 0))
        failures += int(suite.attrib.get("failures", 0))
        errors += int(suite.attrib.get("errors", 0))
        skipped += int(suite.attrib.get("skipped", 0))
        for tc in suite.findall("testcase"):
            skip_el = tc.find("skipped")
            if skip_el is not None:
                reason = (skip_el.attrib.get("message") or skip_el.text or "").strip()
                skipped_cases.append({
                    "name": f"{tc.attrib.get('classname', '')}::{tc.attrib.get('name', '')}".strip(":"),
                    "reason": reason,
                })

    passed = max(0, total - failures - errors - skipped)
    pattern = re.compile(allowed_skip_regex) if allowed_skip_regex else None
    unexpected_skips = [
        item for item in skipped_cases
        if pattern is None or not pattern.search(item["reason"])
    ]

    problems: list[str] = []
    if total == 0 or passed == 0:
        problems.append(f"expected at least one passing test (tests={total}, passed={passed})")
    if failures > 0 or errors > 0:
        problems.append(f"test failures/errors detected (failures={failures}, errors={errors})")
    for item in unexpected_skips:
        problems.append(f"unexpected skipped test {item['name']}: {item['reason'] or '(no reason)'}")

    return {
        "ok": len(problems) == 0,
        "tests": total,
        "passed": passed,
        "failures": failures,
        "errors": errors,
        "skipped": skipped,
        "unexpected_skips": unexpected_skips,
        "problems": problems,
    }


def main(argv: list[str] | None = None) -> int:
    ensure_python_version()
    parser = argparse.ArgumentParser(
        prog="run_tests.py",
        description="Run pytest on Nexus tests and fail on zero tests or unexpected skips.",
    )
    parser.add_argument("--tests-path", default="tests", help="Target tests path (default: tests).")
    parser.add_argument(
        "--allow-skip-regex",
        default=DEFAULT_ALLOWED_SKIP_REGEX,
        help="Regex matching expected optional-environment skip reasons.",
    )
    parser.add_argument(
        "--no-allow-skips",
        action="store_true",
        help="Fail on any skipped test regardless of reason.",
    )
    args, extra = parser.parse_known_args(argv)

    if importlib.util.find_spec("pytest") is None:
        sys.stderr.write(
            "pytest is a development-only dependency and is not installed.\n"
            "Install it with: python -m pip install -r requirements-dev.txt\n"
        )
        return 1

    with tempfile.TemporaryDirectory(prefix="nexus-pytest-") as tmp:
        xml_path = Path(tmp) / "junit.xml"
        cmd = [sys.executable, "-B", "-m", "pytest", args.tests_path, f"--junitxml={xml_path}", *extra]
        cp = subprocess.run(cmd, cwd=str(REPO_ROOT))
        if not xml_path.is_file():
            sys.stderr.write(f"pytest did not produce a JUnit report (exit code {cp.returncode}).\n")
            return cp.returncode or 1

        report = evaluate_junit_xml(
            xml_path,
            allowed_skip_regex=None if args.no_allow_skips else args.allow_skip_regex,
        )
        sys.stdout.write(
            f"[run_tests] tests={report['tests']} passed={report['passed']} "
            f"failures={report['failures']} errors={report['errors']} skipped={report['skipped']}\n"
        )
        if cp.returncode != 0 or not report["ok"]:
            for prob in report["problems"]:
                sys.stderr.write(f"[run_tests] FAIL: {prob}\n")
            return cp.returncode if cp.returncode != 0 else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
