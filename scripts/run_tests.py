"""Run only offline suites. Fail when a suite is missing, empty or skipped."""

from pathlib import Path
import argparse
import os
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from nexus_scratch import test_temp_dir  # noqa: E402


def part(text):
    number, _, count = text.partition("/")
    if not (number.isdecimal() and count.isdecimal() and 1 <= int(number) <= int(count)):
        raise argparse.ArgumentTypeError("use N/M, such as 1/3")
    return int(number), int(count)


def split(suite, number, count):
    """Every test belongs to exactly one of the parts 1/count to count/count."""
    def single(tests):
        for test in tests:
            if isinstance(test, unittest.TestSuite):
                yield from single(test)
            else:
                yield test

    return unittest.TestSuite(list(single(suite))[number - 1::count])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("suite", nargs="?", choices=("desktop", "terminal", "release", "all"), default="all")
    parser.add_argument("--part", type=part, default=(1, 1), help="run one of several parts at the same time, such as 1/3")
    args = parser.parse_args()
    os.chdir(ROOT)
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    os.environ["PYTHONUTF8"] = "1"
    paths = {"desktop": "nexus_desktop/tests", "terminal": "nexus_terminal/tests", "release": "tests"}
    with test_temp_dir():
        for name, dest in paths.items():
            if args.suite not in ("all", name):
                continue
            suite = split(unittest.TestLoader().discover(dest), *args.part)
            result = unittest.TextTestRunner(verbosity=2).run(suite)
            if not result.testsRun or result.skipped or not result.wasSuccessful():
                return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
