"""The checks gate runs the repo's required checks before a PR or a push and denies when one fails."""
import json
import os
import subprocess
import sys
import tempfile
import unittest

HOOK = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hooks", "checks_gate.py")
PASS = f'{sys.executable} -c "import sys; sys.exit(0)"'
FAIL = f'{sys.executable} -c "import sys; print(\'boom\'); sys.exit(3)"'


def git(cwd, *args):
    subprocess.run(["git", "-C", cwd, *args], check=True, capture_output=True, text=True)


def make_repo(checks=None, branch="main", raw=None):
    """A temporary git repo whose HEAD commits ``.koliz/checks.json``."""
    root = tempfile.mkdtemp()
    git(root, "init", "-q", "-b", branch)
    git(root, "config", "user.email", "t@example.com")
    git(root, "config", "user.name", "t")
    os.makedirs(os.path.join(root, ".koliz"))
    if checks is not None or raw is not None:
        with open(os.path.join(root, ".koliz", "checks.json"), "w", encoding="utf-8") as handle:
            handle.write(raw if raw is not None else json.dumps({"checks": checks}))
    with open(os.path.join(root, "README.md"), "w", encoding="utf-8") as handle:
        handle.write("x\n")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "init")
    return root


def run_hook(root, tool, **tool_input):
    event = {"tool_name": tool, "tool_input": tool_input, "cwd": root}
    done = subprocess.run([sys.executable, "-I", HOOK], input=json.dumps(event).encode("utf-8"),
                          capture_output=True, timeout=60)
    assert done.returncode == 0, done.stderr.decode("utf-8", "replace")
    out = done.stdout.decode("utf-8").strip()
    return json.loads(out)["hookSpecificOutput"] if out else None


def bash(root, command):
    return run_hook(root, "Bash", command=command)


class Gate(unittest.TestCase):
    def test_repo_without_config_is_not_gated(self):
        self.assertIsNone(bash(make_repo(), "gh pr create --title x"))

    def test_passing_checks_allow_pr_and_push(self):
        root = make_repo([{"name": "unit", "command": PASS}])
        self.assertIsNone(bash(root, "gh pr create --title x --body y"))
        self.assertIsNone(bash(root, "git push origin main"))

    def test_failing_check_denies_pr_create_with_output(self):
        root = make_repo([{"name": "unit", "command": FAIL}, {"name": "lint", "command": PASS}])
        out = bash(root, "gh pr create --title x")
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertIn("1 of 2 required checks failed", out["permissionDecisionReason"])
        self.assertIn("unit: exit 3", out["permissionDecisionReason"])
        self.assertIn("boom", out["permissionDecisionReason"])

    def test_failing_check_denies_pr_edit_and_ready(self):
        root = make_repo([{"name": "unit", "command": FAIL}])
        self.assertEqual(bash(root, "gh pr edit 5 --body y")["permissionDecision"], "deny")
        self.assertEqual(bash(root, "gh pr ready 5")["permissionDecision"], "deny")

    def test_failing_check_denies_push(self):
        root = make_repo([{"name": "unit", "command": FAIL}])
        self.assertEqual(bash(root, "git push -u origin main")["permissionDecision"], "deny")

    def test_wrapped_command_is_still_gated(self):
        root = make_repo([{"name": "unit", "command": FAIL}])
        self.assertEqual(bash(root, "bash -c 'gh pr create --title x'")["permissionDecision"], "deny")
        self.assertEqual(bash(root, "cd sub && git push")["permissionDecision"], "deny")

    def test_incomplete_draft_pr_is_exempt(self):
        root = make_repo([{"name": "unit", "command": FAIL}])
        self.assertIsNone(bash(root, 'gh pr create --draft --title "[INCOMPLETE] wip" --body y'))

    def test_incomplete_title_without_draft_is_not_exempt(self):
        root = make_repo([{"name": "unit", "command": FAIL}])
        self.assertEqual(bash(root, 'gh pr create --title "[INCOMPLETE] wip"')["permissionDecision"], "deny")

    def test_wip_branch_push_is_exempt(self):
        root = make_repo([{"name": "unit", "command": FAIL}], branch="wip/thing")
        self.assertIsNone(bash(root, "git push -u origin wip/thing"))

    def test_other_commands_do_not_run_the_checks(self):
        marker = os.path.join(tempfile.mkdtemp(), "ran")
        touch = f'{sys.executable} -c "open(r\'{marker}\', \'w\').close()"'
        root = make_repo([{"name": "unit", "command": touch}])
        self.assertIsNone(bash(root, "ls -la"))
        self.assertFalse(os.path.exists(marker))
        self.assertIsNone(bash(root, "git status"))
        self.assertFalse(os.path.exists(marker))

    def test_timeout_is_a_failure(self):
        sleeper = f'{sys.executable} -c "import time; time.sleep(30)"'
        root = make_repo(raw=json.dumps({"timeout_seconds": 1, "checks": [{"name": "slow", "command": sleeper}]}))
        out = bash(root, "gh pr create --title x")
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertIn("timed out", out["permissionDecisionReason"])


class ExemptionBypasses(unittest.TestCase):
    """Findings from the security review: an exemption must not cover a different action."""

    def setUp(self):
        self.root = make_repo([{"name": "unit", "command": FAIL}], branch="wip/thing")

    def test_wip_branch_cannot_push_another_branch(self):
        for cmd in ("git push origin main", "git push origin HEAD:main", "git push origin wip/thing:main",
                    "git push origin main:wip/thing", "git push --all origin", "git push --mirror",
                    "git -C /elsewhere push origin wip/thing", "git push origin wip/thing main"):
            self.assertEqual(bash(self.root, cmd)["permissionDecision"], "deny", cmd)

    def test_wip_push_forms_that_stay_exempt(self):
        for cmd in ("git push", "git push -u origin wip/thing", "git push origin HEAD",
                    "git push origin wip/thing:wip/thing"):
            self.assertIsNone(bash(self.root, cmd), cmd)

    def test_compound_command_is_not_exempt(self):
        self.assertEqual(bash(self.root, "git push origin wip/thing && git push origin main")["permissionDecision"],
                         "deny")
        self.assertEqual(bash(self.root, "git push origin wip/thing; git push origin main")["permissionDecision"],
                         "deny")

    def test_draft_exemption_needs_real_flags_and_a_single_command(self):
        title = '--title "[INCOMPLETE] x"'
        for cmd in (f"gh pr create {title}",
                    f"gh pr create --draft {title} && gh pr create --title real",
                    f"gh pr create --body '--draft {title}'",
                    f"gh pr ready 5 --draft {title}",
                    f"gh pr edit 5 --draft {title}"):
            self.assertEqual(bash(self.root, cmd)["permissionDecision"], "deny", cmd)
        self.assertIsNone(bash(self.root, 'gh pr create --draft --title "[INCOMPLETE] x" --body y'))

    def test_gh_api_pulls_and_send_pack_are_gated(self):
        self.assertEqual(bash(self.root, "gh api repos/o/r/pulls -f title=x")["permissionDecision"], "deny")
        self.assertEqual(bash(self.root, "git send-pack origin main")["permissionDecision"], "deny")

    def test_less_and_output_flags_are_not_read_only(self):
        root = make_repo([{"name": "unit", "command": PASS}])
        self.assertEqual(bash(root, "git diff --output=.koliz/checks.json")["permissionDecision"], "deny")
        self.assertEqual(bash(root, "less .koliz/checks.json")["permissionDecision"], "deny")


class BaselineFromRemote(unittest.TestCase):
    def test_committing_a_weaker_config_does_not_help(self):
        root = make_repo([{"name": "unit", "command": FAIL}])
        git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
        weaker = json.dumps({"checks": [{"name": "unit", "command": PASS}]})
        with open(os.path.join(root, ".koliz", "checks.json"), "w", encoding="utf-8") as handle:
            handle.write(weaker)
        git(root, "commit", "-qam", "weaken")
        out = bash(root, "gh pr create --title x")
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertIn("differs from the committed version", out["permissionDecisionReason"])


class ConfigProtection(unittest.TestCase):
    def test_edit_tools_cannot_touch_the_config(self):
        root = make_repo([{"name": "unit", "command": PASS}])
        for tool in ("Edit", "Write", "MultiEdit"):
            out = run_hook(root, tool, file_path=os.path.join(root, ".koliz", "checks.json"))
            self.assertEqual(out["permissionDecision"], "deny", tool)

    def test_shell_cannot_rewrite_the_config_but_can_read_it(self):
        root = make_repo([{"name": "unit", "command": PASS}])
        self.assertEqual(bash(root, "sed -i 's/pass/ok/' .koliz/checks.json")["permissionDecision"], "deny")
        self.assertEqual(bash(root, "echo {} > .koliz/checks.json")["permissionDecision"], "deny")
        self.assertIsNone(bash(root, "cat .koliz/checks.json"))

    def test_uncommitted_change_to_the_config_denies_the_gate(self):
        root = make_repo([{"name": "unit", "command": FAIL}])
        with open(os.path.join(root, ".koliz", "checks.json"), "w", encoding="utf-8") as handle:
            handle.write(json.dumps({"checks": [{"name": "unit", "command": PASS}]}))
        out = bash(root, "gh pr create --title x")
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertIn("differs from the committed version", out["permissionDecisionReason"])

    def test_malformed_config_fails_closed(self):
        root = make_repo(raw="{not json")
        out = bash(root, "gh pr create --title x")
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertIn("not valid", out["permissionDecisionReason"])

    def test_empty_check_list_fails_closed(self):
        root = make_repo(checks=[])
        self.assertEqual(bash(root, "git push")["permissionDecision"], "deny")


if __name__ == "__main__":
    unittest.main()
