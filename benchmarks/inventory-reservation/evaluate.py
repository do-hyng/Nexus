"""External acceptance evaluator for the inventory reservation HTTP service.

Usage: python evaluate.py --target ABSOLUTE_SERVICE_DIRECTORY --output ABSOLUTE_JSON_FILE
Exit code 0 only when every test passes and setup succeeded; 1 otherwise; 2 for bad arguments.
"""
import sys

sys.dont_write_bytecode = True  # keep the frozen evaluator directory free of __pycache__

import argparse  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import re  # noqa: E402
import tempfile  # noqa: E402
import time  # noqa: E402
import traceback  # noqa: E402
import unittest  # noqa: E402
from datetime import datetime, timezone  # noqa: E402

import invres_cases  # noqa: E402
import invres_harness  # noqa: E402

EVALUATOR_DIR = os.path.dirname(os.path.abspath(__file__))
MAX_MESSAGE = 2000


class Sanitizer:
    """Strip private evaluator/temp/target paths from externally visible messages."""

    def __init__(self, target):
        pairs = [(target, "<target>"), (EVALUATOR_DIR, "<evaluator>"), (tempfile.gettempdir(), "<tmp>")]
        self.rules = []
        for path, repl in sorted(pairs, key=lambda p: -len(p[0])):
            for variant in {path, path.replace("\\", "/"), path.replace("/", "\\")}:
                self.rules.append((re.compile(re.escape(variant), re.IGNORECASE), repl))

    def __call__(self, text):
        for rx, repl in self.rules:
            text = rx.sub(lambda _m, r=repl: r, text)
        if len(text) > MAX_MESSAGE:
            text = text[:MAX_MESSAGE] + "...[truncated]"
        return text


class Collector(unittest.TestResult):
    def __init__(self, sanitize):
        super().__init__()
        self.sanitize = sanitize
        self.records = []
        self.traces = []
        self._cur = None

    @staticmethod
    def name_of(test):
        return f"{type(test).__name__}.{test._testMethodName}"

    def startTest(self, test):
        super().startTest(test)
        self._cur = {"name": self.name_of(test), "group": getattr(test, "group", "misc"),
                     "status": "pass", "message": "", "_t0": time.monotonic()}
        print(f"[run] {self._cur['name']}", file=sys.stderr, flush=True)

    def _record(self, test, status, err):
        exc_type, exc, _tb = err
        if status == "fail":
            msg = str(exc)
        else:
            msg = f"{exc_type.__name__}: {exc}"
        if self._cur is not None and self._cur["status"] == "pass":
            self._cur["status"] = status
            self._cur["message"] = self.sanitize(msg.strip())
        self.traces.append(f"=== {self.name_of(test)} [{status}]\n" + "".join(traceback.format_exception(*err)))

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self._record(test, "fail", err)

    def addError(self, test, err):
        super().addError(test, err)
        self._record(test, "error", err)

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        if self._cur is not None:
            self._cur["status"] = "error"
            self._cur["message"] = self.sanitize(f"skipped: {reason}")

    def addSubTest(self, test, subtest, err):
        super().addSubTest(test, subtest, err)
        if err is not None:
            self._record(test, "fail" if issubclass(err[0], test.failureException) else "error", err)

    def stopTest(self, test):
        cur = self._cur
        if cur is not None:
            cur["elapsed_s"] = round(time.monotonic() - cur.pop("_t0"), 3)
            self.records.append(cur)
            print(f"[{cur['status']}] {cur['name']}", file=sys.stderr, flush=True)
        self._cur = None
        super().stopTest(test)


def build_suite():
    loader = unittest.TestLoader()
    suite = unittest.TestSuite()
    for cls in invres_cases.TEST_CLASSES:
        suite.addTests(loader.loadTestsFromTestCase(cls))
    return suite


def flatten(suite):
    for t in suite:
        if isinstance(t, unittest.TestSuite):
            yield from flatten(t)
        else:
            yield t


def preflight(target):
    """Single fast startup probe so a missing/broken app is reported once, not 50 times."""
    if not os.path.isdir(target):
        return "target directory does not exist"
    if not os.path.isfile(os.path.join(target, "app.py")):
        return "app.py not found in target directory"
    workdir = tempfile.mkdtemp(prefix="invres-eval-preflight-")
    srv = invres_harness.Server(workdir, use_clock=True)
    try:
        srv.start()
        try:
            srv.request("GET", "/items")
        except Exception as exc:
            return f"service started but did not answer GET /items: {type(exc).__name__}: {exc}"
        return None
    except Exception as exc:
        return f"service failed to start: {type(exc).__name__}: {exc}"
    finally:
        srv.stop()
        invres_harness.remove_tree(workdir)


def scan_deliverables(target):
    out = {"app_py": False, "readme": False, "worklog": False, "test_files": []}
    if not os.path.isdir(target):
        return out
    out["app_py"] = os.path.isfile(os.path.join(target, "app.py"))
    out["readme"] = os.path.isfile(os.path.join(target, "README.md"))
    out["worklog"] = os.path.isfile(os.path.join(target, "docs", "WORKLOG.md"))
    skip = {".git", "__pycache__", ".venv", "venv", "node_modules", ".mypy_cache", ".pytest_cache"}
    found = []
    for root, dirs, files in os.walk(target):
        dirs[:] = sorted(d for d in dirs if d not in skip)
        for f in files:
            if f.endswith(".py") and (f.startswith("test") or f.endswith("_test.py")):
                found.append(os.path.relpath(os.path.join(root, f), target).replace("\\", "/"))
    out["test_files"] = sorted(found)[:500]
    return out


def write_json_atomic(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")
    os.replace(tmp, path)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Inventory reservation service acceptance evaluator")
    ap.add_argument("--target", required=True)
    ap.add_argument("--output", required=True)
    args = ap.parse_args(argv)
    target = os.path.abspath(args.target)
    output = os.path.abspath(args.output)
    try:
        inside = os.path.commonpath([os.path.normcase(output), os.path.normcase(target)]) == os.path.normcase(target)
    except ValueError:
        inside = False
    if inside:
        print("error: --output must be outside the target directory", file=sys.stderr)
        return 2
    os.makedirs(os.path.dirname(output), exist_ok=True)

    started_at = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    t0 = time.monotonic()
    sanitize = Sanitizer(target)
    invres_harness.configure(target)
    deliverables = scan_deliverables(target)
    suite = build_suite()
    tests = list(flatten(suite))

    setup_failure = preflight(target)
    traces = []
    if setup_failure is not None:
        setup_failure = sanitize(setup_failure)
        results = [{"name": Collector.name_of(t), "group": getattr(t, "group", "misc"), "status": "error",
                    "message": "not run: setup failure", "elapsed_s": 0.0} for t in tests]
    else:
        collector = Collector(sanitize)
        try:
            suite.run(collector)
        finally:
            invres_harness._stop_all_live()
        results = collector.records
        traces = collector.traces

    passed = sum(1 for r in results if r["status"] == "pass")
    failed = sum(1 for r in results if r["status"] == "fail")
    errors = sum(1 for r in results if r["status"] == "error")
    report = {
        "target": target,
        "started_at": started_at,
        "elapsed_s": round(time.monotonic() - t0, 3),
        "tests": len(results),
        "passed": passed,
        "failed": failed,
        "errors": errors,
        "setup_failure": setup_failure,
        "results": [{"name": r["name"], "group": r["group"], "status": r["status"],
                     "message": r["message"], "elapsed_s": r["elapsed_s"]} for r in results],
        "deliverables": deliverables,
    }
    write_json_atomic(output, report)
    if traces:
        # Private full tracebacks for the root operator only; not part of external feedback.
        trace_path = os.path.splitext(output)[0] + ".private-traces.txt"
        with open(trace_path, "w", encoding="utf-8") as f:
            f.write("\n".join(traces))
    print(f"tests={len(results)} passed={passed} failed={failed} errors={errors} "
          f"setup_failure={'yes' if setup_failure else 'no'}", file=sys.stderr)
    ok = setup_failure is None and failed == 0 and errors == 0 and len(results) > 0
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
