"""Run only offline suites. Fail when a suite is missing, empty or skipped."""

from pathlib import Path
import argparse
import os
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from nexus_scratch import test_temp_dir  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("suite", nargs="?", choices=("desktop", "terminal", "release", "all"), default="all")
    args = parser.parse_args()
    os.chdir(ROOT)
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    os.environ["PYTHONUTF8"] = "1"
    paths = {"desktop": "nexus_desktop/tests", "terminal": "nexus_terminal/tests", "release": "tests"}
    with test_temp_dir():
        for name, dest in paths.items():
            if args.suite not in ("all", name):
                continue
            suite = unittest.TestLoader().discover(dest)
            result = unittest.TextTestRunner(verbosity=2).run(suite)
            if not result.testsRun or result.skipped or not result.wasSuccessful():
                return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
