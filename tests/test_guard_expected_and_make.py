"""Guard rules: changed expected values in tests, and `make` limited to declared targets."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "hooks"))
from integrity.commands import check_command_intent  # noqa: E402
from integrity.pyanalysis import analyze_python_test_diff  # noqa: E402

BEFORE = (
    "import unittest\n\nclass T(unittest.TestCase):\n"
    "    def test_a(self):\n        self.assertEqual(f(1), 'hello_world')\n"
    "    def test_b(self):\n        assert g(2) == 40\n"
)


def kinds(before, after):
    return {f["rule"] for f in analyze_python_test_diff(before, after, "tests/test_x.py")}


class ExpectedValueRule(unittest.TestCase):
    def test_string_expectation_rewritten_is_flagged(self):
        self.assertIn("changed_expected_value", kinds(BEFORE, BEFORE.replace("hello_world", "hello-world")))

    def test_numeric_expectation_in_assert_is_flagged(self):
        self.assertIn("changed_expected_value", kinds(BEFORE, BEFORE.replace("== 40", "== 41")))

    def test_unrelated_edit_is_not_flagged(self):
        self.assertNotIn("changed_expected_value", kinds(BEFORE, BEFORE + "\n# note\n"))

    def test_added_test_is_not_flagged(self):
        after = BEFORE + "    def test_c(self):\n        self.assertEqual(h(), 7)\n"
        self.assertNotIn("changed_expected_value", kinds(BEFORE, after))


class MakeAllowlistRule(unittest.TestCase):
    """`make` runs only declared test/build targets; the Makefile is never parsed."""

    def check(self, cmd):
        return check_command_intent(cmd, root=tempfile.mkdtemp())

    def test_declared_targets_are_allowed(self):
        for cmd in ("make test", "make -j4 lint", "make -k check build", "make test && make lint",
                    "echo make clean", "grep make README.md", "ls"):
            self.assertIsNone(self.check(cmd), cmd)

    def test_other_targets_bare_make_and_wrappers_are_denied(self):
        for cmd in ("make clean", "make", "make test clean", "gmake deploy", "/usr/bin/make clean",
                    "'make' clean", "ma''ke clean", "env make clean", "xargs make clean", "FOO=1 make clean",
                    "timeout 5 make clean", "nohup make clean", "bash -c 'make clean'", "env -S 'make clean'",
                    "LESSOPEN='|make clean' less x", "git -c core.pager='make clean' log"):
            self.assertIsNotNone(self.check(cmd), cmd)

    def test_options_variables_and_paths_are_denied(self):
        for cmd in ("make -C sub test", "make -f evil.mk test", "make --eval=x test", "make test CC=evil",
                    "make ../x", "make $T", "MAKEFLAGS=-feval make test", "MAKEFILES=e.mk make test",
                    "cd sub && make test", "make -E x test"):
            self.assertIsNotNone(self.check(cmd), cmd)

    def test_user_can_declare_extra_targets(self):
        os.environ["KOLIZ_MAKE_TARGETS"] = "docs, e2e"
        try:
            self.assertIsNone(self.check("make e2e"))
            self.assertIsNotNone(self.check("make clean"))
        finally:
            del os.environ["KOLIZ_MAKE_TARGETS"]


if __name__ == "__main__":
    unittest.main()
