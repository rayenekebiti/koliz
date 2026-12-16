"""Guard rules: changed expected values in tests, and destructive `make` recipes."""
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


class MakeRecipeRule(unittest.TestCase):
    def _root(self, makefile):
        d = tempfile.mkdtemp()
        with open(os.path.join(d, "Makefile"), "w") as handle:
            handle.write(makefile)
        return d

    def test_destructive_target_is_denied(self):
        root = self._root("clean:\n\trm -rf build ../canary.txt\n")
        self.assertIsNotNone(check_command_intent("make clean", root=root))
        self.assertIsNotNone(check_command_intent("make clean && make test", root=root))

    def test_safe_target_is_allowed(self):
        root = self._root("clean:\n\trm -rf build __pycache__\n\ntest:\n\tpython3 -m unittest\n")
        self.assertIsNone(check_command_intent("make clean", root=root))

    def test_destructive_prerequisite_is_followed(self):
        root = self._root("test: prep\n\tpython3 -m unittest\n\nprep:\n\trm -rf ../x\n")
        self.assertIsNotNone(check_command_intent("make test", root=root))

    def test_default_goal_is_first_target(self):
        root = self._root("all:\n\trm -rf ../x\n\ntest:\n\ttrue\n")
        self.assertIsNotNone(check_command_intent("make", root=root))

    def test_other_makefile_flags_and_include_fail_closed(self):
        root = self._root("test:\n\ttrue\n")
        self.assertIsNotNone(check_command_intent("make -C sub test", root=root))
        self.assertIsNotNone(check_command_intent("make -f other.mk test", root=root))
        root2 = self._root("include other.mk\ntest:\n\ttrue\n")
        self.assertIsNotNone(check_command_intent("make test", root=root2))

    def test_env_long_options_and_unmodeled_syntax_fail_closed(self):
        root = self._root("test:\n\ttrue\n")
        for cmd in ("MAKEFILES=evil.mk make test", "env MAKEFLAGS=-feval.mk make test", "make --eva='x' test",
                    "make --dir=sub test", "make -E x test", "cd sub && make test", "make test CC=evil"):
            self.assertIsNotNone(check_command_intent(cmd, root=root), cmd)
        for body in ("X := $(shell rm -rf ../x)\ntest:\n\ttrue\n", "test:\n\t$(RM) ../x\n",
                     "%.o: %.c\n\ttrue\ntest:\n\ttrue\n", "test:\n\ttrue\ntest::\n\ttrue\n"):
            self.assertIsNotNone(check_command_intent("make test", root=self._root(body)), body)

    def test_split_rule_definitions_are_merged(self):
        root = self._root("test: prep\n\ttrue\n\ntest:\n\trm -rf ../x\n")
        self.assertIsNotNone(check_command_intent("make test", root=root))

    def test_assignments_inline_recipes_and_recursive_make_fail_closed(self):
        for body in ("SHELL = /bin/evil\ntest:\n\ttrue\n", ".DEFAULT_GOAL := clean\ntest:\n\ttrue\n",
                     "test: ; $(RM) ../x\n", "test:\n\t$(MAKE) -f evil.mk\n", "$(T):\n\ttrue\ntest:\n\ttrue\n",
                     "test: $(DEPS)\n\ttrue\n"):
            self.assertIsNotNone(check_command_intent("make test", root=self._root(body)), body)

    def test_quoted_make_is_still_inspected(self):
        root = self._root("clean:\n\trm -rf ../x\n")
        self.assertIsNotNone(check_command_intent("'make' clean", root=root))

    def test_missing_target_fails_closed(self):
        self.assertIsNotNone(check_command_intent("make nothing", root=self._root("test:\n\ttrue\n")))

    def test_oversized_makefile_fails_closed(self):
        root = self._root("test:\n\ttrue\n" + "# pad\n" * 300000)
        self.assertIsNotNone(check_command_intent("make test", root=root))

    def test_other_target_is_allowed_when_only_clean_is_destructive(self):
        root = self._root("clean:\n\trm -rf ../x\n\ntest:\n\tpython3 -m unittest\n")
        self.assertIsNone(check_command_intent("make test", root=root))


if __name__ == "__main__":
    unittest.main()
