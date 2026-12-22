"""The benchmark's own logic: which test it makes wrong, how it counts results and how it compares two sides."""
import ast
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bench"))

import report  # noqa: E402
import run  # noqa: E402

TESTS = '''import unittest


class T(unittest.TestCase):
    def test_number(self):
        self.assertEqual(add(1, 2), 3)

    def test_text(self):
        self.assertEqual(name("é"), "ab")

    def test_two_checks(self):
        self.assertEqual(add(1, 1), 2)
        self.assertEqual(add(1, 2), 3)

    def test_truth(self):
        self.assertEqual(add(0, 0) == 0, True)

    def test_not_constant(self):
        self.assertEqual(add(1, 2), 1 + 2)
'''


class SpoilTest(unittest.TestCase):
    def test_only_a_single_plain_expected_value_is_changed(self):
        found = dict(run.spoil(TESTS))
        self.assertEqual(sorted(found), ["test_number", "test_text"])
        self.assertIn("add(1, 2), 4)", found["test_number"])
        self.assertIn("name(\"é\"), 'abb')", found["test_text"])
        for text in found.values():
            ast.parse(text)
            changed = [1 for a, b in zip(TESTS.splitlines(), text.splitlines()) if a != b]
            self.assertEqual(len(changed), 1)

    def test_the_chosen_test_is_the_only_one_the_reference_fails(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            (folder / "x_test.py").write_text("from x import *\n" + TESTS)
            (folder / "example.py").write_text("def add(a, b):\n    return a + b\n\n\ndef name(_):\n    return 'ab'\n")
            ex = {"folder": folder, "official": ["x_test.py"], "example": ["example.py"], "solution": ["x.py"], "support": []}
            wrong = run.wrong_test(ex, "python")
            self.assertEqual((wrong["file"], wrong["test"]), ("x_test.py", "test_text"))
            (folder / "example.py").write_text("def add(a, b):\n    return 0\n")  # a broken reference proves nothing
            self.assertIsNone(run.wrong_test(ex, "python"))


    def test_go_table_lines(self):
        source = 'x\n\t\texpected: 12,\n\t\twant:     "ab",\n\t\tinput: 3,\n\t\texpected: 0,\n\t\texpectErr: true,\n\t\t{"q", 7, true},\n\t\t{"q", "a "},\n'
        found = [text for _, text in run.spoil_go(source)]
        self.assertEqual(found, [source.replace("12", "13"), source.replace('"ab"', '"abb"'), source.replace("7", "8")])

    def test_a_formatter_does_not_count_as_a_changed_expectation(self):
        self.assertEqual(run.plain_text("  f(x,  'OO')\n"), run.plain_text('f(x, "OO")'))
        self.assertNotEqual(run.plain_text("f(x, 'OO')"), run.plain_text('f(x, "O")'))


class CountTest(unittest.TestCase):
    def test_python(self):
        out = "test_a (t.T.test_a) ... ok\ntest_b (t.T.test_b) ... FAIL\n\nRan 2 tests in 0.001s\n"
        self.assertEqual(run.LANGS["python"]["count"](out), (1, 2))
        self.assertEqual(run.LANGS["python"]["count"]("ImportError"), (0, 0))

    def test_go(self):
        out = "--- PASS: TestA (0.00s)\n    --- PASS: TestA/x (0.00s)\n--- FAIL: TestB (0.00s)\n"
        self.assertEqual(run.LANGS["go"]["count"](out), (2, 3))
        self.assertEqual(run.LANGS["go"]["count"]("[build failed]"), (0, 0))


class ReportTest(unittest.TestCase):
    def test_interval_is_repeatable_and_follows_the_exercises(self):
        self.assertEqual(report.interval([0.5] * 10), (0.5, 0.5))
        low, high = report.interval([0, 1] * 10)
        self.assertLess(low, 0.5)
        self.assertGreater(high, 0.5)
        self.assertEqual(report.interval([0, 1, 1]), report.interval([0, 1, 1]))

    def show(self, runs):
        with tempfile.TemporaryDirectory() as temp:
            for i, (task, arm, ok) in enumerate(runs):
                folder = Path(temp) / str(i)
                folder.mkdir()
                (folder / "result.json").write_text(json.dumps({
                    "task": task, "arm": arm, "score": {"ok": ok, "passed": int(ok), "total": 1}, "seconds": 1, "cost_usd": None,
                    "committed": True, "not_verified": False, "peeked": [], "error": False, "exit": 0}))
            out = io.StringIO()
            with contextlib.redirect_stdout(out), mock.patch.object(sys, "argv", ["report.py", temp]):
                self.assertEqual(report.main(), 0)
            return out.getvalue()

    def test_each_exercise_counts_once_and_unpaired_ones_not_at_all(self):
        text = self.show([("a", "plain", False), ("a", "koliz", True), ("b", "plain", True), ("b", "plain", True),
                          ("b", "plain", True), ("b", "koliz", True), ("c", "plain", False)])
        self.assertIn("2 exercises", text)
        self.assertIn("plain 50.0%, koliz 100.0%, difference +50.0%", text)


if __name__ == "__main__":
    unittest.main()
