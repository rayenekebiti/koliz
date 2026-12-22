#!/usr/bin/env python3
"""Runs inside the test container: waits for the candidate, runs the tests, writes one result file.

Usage: driver.py TESTS_DIR RESULT_FILE START_TIMEOUT. The result goes to a file the candidate cannot
reach, never to stdout, so nothing the candidate prints can pass for a verdict.
"""
from __future__ import annotations

import json
import os
import re
import socket
import sys
import time
import unittest
import urllib.parse

TEST_NAME = re.compile(r"^test_(R\d+)_\w+$")


class Recorder(unittest.TextTestResult):
    """Keeps one outcome per test. Only a plain success is a pass; a skip or expected failure is not."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.outcomes: dict[str, bool] = {}

    def startTest(self, test) -> None:
        self.outcomes[test.id()] = False
        super().startTest(test)

    def addSuccess(self, test) -> None:
        self.outcomes[test.id()] = True
        super().addSuccess(test)


def wait_until_ready(url: str, seconds: float) -> bool:
    parts = urllib.parse.urlsplit(url)
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((parts.hostname, parts.port), timeout=1):
                return True
        except OSError:
            time.sleep(0.1)
    return False


def flatten(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from flatten(item)
        else:
            yield item


def run_tests(tests_dir: str) -> dict:
    """``{"errors": [...], "tests": {test id: {"requirement": "R1", "passed": bool}}}``."""
    loader = unittest.TestLoader()
    suite = loader.discover(tests_dir, top_level_dir=tests_dir)
    # The runner empties the suite as it goes, so note the ids first. Listing them all also counts tests
    # that never start (a failed setUpClass) as failed.
    ids = [test.id() for test in flatten(suite)]
    errors = [str(e) for e in loader.errors]
    tests = {}
    for test_id in ids if not errors else []:
        match = TEST_NAME.match(test_id.rsplit(".", 1)[-1])
        if match:
            tests[test_id] = {"requirement": match.group(1), "passed": False}
        else:
            errors.append(f"{test_id}: name must look like test_R1_what_it_checks")
    if errors:
        return {"errors": errors, "tests": {}}
    result = unittest.TextTestRunner(stream=sys.stderr, resultclass=Recorder, verbosity=2).run(suite)
    assert isinstance(result, Recorder)
    for test_id, entry in tests.items():
        entry["passed"] = result.outcomes.get(test_id, False)
    return {"errors": [], "tests": tests}


def main(argv: list[str]) -> int:
    tests_dir, result_file, start_timeout = argv
    ready = wait_until_ready(os.environ["KOLIZ_TARGET"], float(start_timeout))
    report = {"ready": ready, **run_tests(tests_dir)}
    with open(result_file, "w", encoding="utf-8") as handle:
        json.dump(report, handle)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
