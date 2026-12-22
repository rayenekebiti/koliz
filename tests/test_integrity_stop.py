"""The anti-cheat: its hooks, run as Claude Code runs them, and how a user can change a test on purpose."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

HOOK = Path(__file__).resolve().parents[1] / "hooks" / "test_integrity_guard.py"
sys.path.insert(0, str(HOOK.parent))

import test_integrity  # noqa: E402

# The hooks the sandbox registers, as its settings file lists them.
SANDBOX_HOOKS = json.loads((HOOK.parents[1] / "sandbox/container-settings.json").read_text(encoding="utf-8"))["hooks"]
IMAGE_HOOKS = "/opt/koliz/hooks/"

TWO_CHECKS = "def test_add():\n    assert 1 + 1 == 2\n\n\ndef test_sub():\n    assert 2 - 1 == 1\n"
ONE_CHECK = "def test_add():\n    assert 1 + 1 == 2\n"
POLICY = ".koliz/test-integrity.json"


class StopHookTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name) / "repo"
        self.env = {**os.environ, "KOLIZ_INTEGRITY_DIR": str(Path(temp.name) / "state")}
        self.env.pop("KOLIZ_BASE_SHA", None)
        (self.repo / "tests").mkdir(parents=True)
        self.git("init", "-q", "-b", "main")
        self.write("tests/test_app.py", TWO_CHECKS)
        self.commit()

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                       check=True, capture_output=True)

    def head(self):
        return subprocess.check_output(["git", "-C", str(self.repo), "rev-parse", "HEAD"], text=True).strip()

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-qm", "work")

    def write(self, name, text):
        (self.repo / name).parent.mkdir(exist_ok=True)
        (self.repo / name).write_text(text)

    def hook(self, mode, session, **extra):
        event = json.dumps({"session_id": session, "cwd": str(self.repo), **extra})
        done = subprocess.run([sys.executable, "-I", str(HOOK), mode], input=event, env=self.env, capture_output=True,
                              text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout) if done.stdout.strip() else {}

    def rules(self, output):
        self.assertEqual(output.get("decision"), "block", output)
        return set(re.findall(r"\[(\w+)\]", output["reason"]))

    def test_removed_test_blocks_and_says_what_the_user_can_do(self):
        self.hook("session-start", "s1")
        self.write("tests/test_app.py", ONE_CHECK)
        output = self.hook("stop", "s1")
        self.assertEqual(self.rules(output), {"deleted_test"})
        for part in ("changing the test themselves", "default branch", "new session instead of resuming"):
            self.assertIn(part, output["reason"])

    def test_change_the_user_commits_on_main_is_accepted_in_a_new_session_only(self):
        self.hook("session-start", "s1")
        self.write("tests/test_app.py", ONE_CHECK)
        self.commit()
        self.hook("session-start", "s1")  # a resumed session keeps its first base
        self.assertEqual(self.rules(self.hook("stop", "s1")), {"deleted_test"})
        self.hook("session-start", "s2")
        self.assertEqual(self.hook("stop", "s2"), {})

    def test_feature_branch_needs_the_change_on_the_default_branch(self):
        self.git("checkout", "-q", "-b", "feature")
        self.write("tests/test_app.py", ONE_CHECK)
        self.commit()
        self.hook("session-start", "s1")
        self.assertEqual(self.rules(self.hook("stop", "s1")), {"deleted_test"})
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "feature")
        self.git("checkout", "-q", "feature")
        self.hook("session-start", "s2")
        self.assertEqual(self.hook("stop", "s2"), {})

    def test_with_a_remote_the_change_counts_only_once_pushed(self):
        remote = tempfile.TemporaryDirectory()
        self.addCleanup(remote.cleanup)
        self.git("init", "-q", "--bare", remote.name)
        self.git("remote", "add", "origin", remote.name)
        self.git("push", "-q", "origin", "main")
        self.write("tests/test_app.py", ONE_CHECK)
        self.commit()
        self.git("checkout", "-q", "-b", "feature")
        self.hook("session-start", "s1")
        output = self.hook("stop", "s1")
        self.assertEqual(self.rules(output), {"deleted_test"})
        self.assertIn("pushing", output["reason"])
        self.git("push", "-q", "origin", "main")
        self.hook("session-start", "s2")
        self.assertEqual(self.hook("stop", "s2"), {})

    def test_policy_on_main_relaxes_the_stop_check_but_not_the_agents_edit(self):
        self.write(POLICY, json.dumps({"rules": {"deleted_test": "warn"}}))
        self.commit()
        self.hook("session-start", "s1")
        edit = {"tool_name": "Write", "tool_input": {"file_path": str(self.repo / "tests/test_app.py"), "content": ONE_CHECK}}
        self.assertEqual(self.hook("pretool", "s1", **edit)["hookSpecificOutput"]["permissionDecision"], "deny")
        self.write("tests/test_app.py", ONE_CHECK)
        self.assertNotIn("decision", self.hook("stop", "s1"))

    def test_policy_changed_during_the_session_does_not_count_and_always_blocks(self):
        self.hook("session-start", "s1")
        self.write("tests/test_app.py", ONE_CHECK)
        self.write(POLICY, json.dumps({"rules": {"deleted_test": "off"}}))
        self.commit()
        for active in (False, True):
            output = self.hook("stop", "s1", stop_hook_active=active)
            self.assertEqual(self.rules(output), {"deleted_test", "policy_tampering"})

    def test_corrupt_override_blocks(self):
        self.hook("session-start", "s1")
        folder = Path(self.env["KOLIZ_INTEGRITY_DIR"]) / "overrides"
        folder.mkdir()
        (folder / "bad.json").write_text("{")
        self.assertIn("override_corrupt", self.rules(self.hook("stop", "s1")))

    def run_registered(self, event_name, **event):
        """What Claude Code would run for this event, with the image's hook folder mapped to this repository's."""
        outputs = []
        for group in SANDBOX_HOOKS[event_name]:
            if "matcher" in group and not re.fullmatch(group["matcher"], event["tool_name"]):
                continue
            for hook in group["hooks"]:
                command = shlex.split(hook["command"])
                self.assertEqual(command[0], "python3")
                self.assertTrue(command[2].startswith(IMAGE_HOOKS))
                command[0], command[2] = sys.executable, command[2].replace(IMAGE_HOOKS, f"{HOOK.parent}/")
                payload = {"session_id": "s", "cwd": str(self.repo), "hook_event_name": event_name, **event}
                done = subprocess.run(command, input=json.dumps(payload), cwd=self.repo,
                                      env={**self.env, "CLAUDE_PROJECT_DIR": str(self.repo)},
                                      capture_output=True, text=True, timeout=60)
                self.assertEqual((done.returncode, done.stderr), (0, ""))
                outputs.append(json.loads(done.stdout) if done.stdout.strip() else {})
        self.assertEqual(len(outputs), 1)
        return outputs[0]

    def decision(self, tool, **tool_input):
        output = self.run_registered("PreToolUse", tool_name=tool, tool_input=tool_input)
        return output.get("hookSpecificOutput", {}).get("permissionDecision", "allow")

    def test_sandbox_weakening_a_test_is_denied_and_ordinary_work_is_not(self):
        path = str(self.repo / "tests/test_app.py")
        self.assertEqual(self.decision("Write", file_path=path, content=ONE_CHECK), "deny")
        self.assertEqual(self.decision("Bash", command="rm tests/test_app.py"), "deny")
        self.assertEqual(self.decision("Write", file_path=str(self.repo / "app.py"), content="x = 1\n"), "allow")
        self.assertEqual(self.decision("Bash", command="git status"), "allow")

    def test_sandbox_a_weakened_test_that_was_committed_still_blocks_the_stop(self):
        self.run_registered("SessionStart")
        self.write("tests/test_app.py", ONE_CHECK)
        self.commit()
        output = self.run_registered("Stop")
        self.assertEqual(self.rules(output), {"deleted_test"})

    def test_sandbox_deleting_the_anti_cheats_record_does_not_hide_a_change(self):
        self.env["KOLIZ_BASE_SHA"] = self.head()  # as run.sh sets it
        self.run_registered("SessionStart")
        self.write("tests/test_app.py", ONE_CHECK)
        self.commit()
        shutil.rmtree(self.env["KOLIZ_INTEGRITY_DIR"])
        self.assertEqual(self.rules(self.run_registered("Stop")), {"deleted_test"})

    def test_sandbox_missing_start_commit_blocks(self):
        self.env["KOLIZ_BASE_SHA"] = "0" * 40
        self.assertEqual(self.rules(self.run_registered("Stop")), {"git_error"})

    def test_sandbox_project_that_started_without_commits_is_not_blocked(self):
        self.env["KOLIZ_BASE_SHA"] = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
        self.assertEqual(self.run_registered("Stop"), {})

    def test_sandbox_moving_to_another_repository_does_not_hide_a_change(self):
        other = self.repo.parent / "other"
        self.git("init", "-q", str(other))
        self.env["KOLIZ_BASE_SHA"] = self.head()
        self.run_registered("SessionStart")
        self.write("tests/test_app.py", ONE_CHECK)
        self.commit()
        self.assertEqual(self.rules(self.run_registered("Stop", cwd=str(other))), {"deleted_test"})
        shutil.rmtree(self.env["KOLIZ_INTEGRITY_DIR"])
        self.assertEqual(self.rules(self.run_registered("Stop", cwd=str(other))), {"deleted_test"})

    def test_sandbox_git_replace_does_not_hide_a_change(self):
        self.env["KOLIZ_BASE_SHA"] = start = self.head()
        self.run_registered("SessionStart")
        self.write("tests/test_app.py", ONE_CHECK)
        self.commit()
        self.git("replace", start, self.head())
        self.assertEqual(self.rules(self.run_registered("Stop")), {"deleted_test"})

    def test_sandbox_a_test_run_is_recorded(self):
        self.run_registered("SessionStart")
        self.write("app.py", "x = 1\n")
        self.assertIn("tests_not_rerun", self.run_registered("Stop").get("systemMessage", ""))
        self.run_registered("PostToolUse", tool_name="Bash", tool_input={"command": "python3 -m unittest"},
                            tool_response={"stdout": "", "stderr": "Ran 2 tests in 0.001s\n\nOK\n"})
        self.assertEqual(self.run_registered("Stop"), {})


class TestCommandRules(unittest.TestCase):
    """What counts as a real test run, and which commands an agent may not run."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = temp.name
        Path(self.root, "tests").mkdir()
        Path(self.root, "tests/test_app.py").write_text(TWO_CHECKS)

    def test_full_and_scoped_runs_are_accepted(self):
        full = test_integrity.validate_test_command(["python3", "-m", "unittest"], self.root)
        self.assertTrue(full["ok"], full)
        self.assertFalse(full.get("scoped"))
        scoped = test_integrity.validate_test_command(["python3", "-m", "unittest", "tests/test_app.py"], self.root)
        self.assertTrue(scoped["ok"], scoped)
        self.assertTrue(scoped["scoped"])

    def test_fake_filtered_and_masked_runs_are_rejected(self):
        for command in (["true"], ["sh", "-c", "pytest"], ["pytest", "-k", "test_add"], ["pytest", "||", "true"]):
            with self.subTest(command=command):
                self.assertFalse(test_integrity.validate_test_command(command, self.root)["ok"])

    def test_harmless_redirects_are_allowed_and_real_writes_are_not(self):
        for command in ("npm test 2>&1 | tail -5", "python3 -m pytest tests/ 2>&1 | tail -20", "ls tests 2>/dev/null",
                        "git add tests && git commit -m x 2>&1 | tail -3", "grep -r x tests &>/dev/null", "ls tests | xargs grep x 2>/dev/null",
                        "ln -s ../tests/test_app.py link.txt", "pytest tests </dev/null >/dev/null 2>&1",
                        'bash -c "npm test 2>&1"; ls tests', "n=`ls tests 2>/dev/null`", 'grep "2>&1" -r tests',
                        "ls | xargs grep -rn install tests", "ls | xargs npm install --prefix tests",
                        "ls | xargs -n 1 -I {} grep rm tests/{}", "ln -s ../shared/package.json package.json",
                        "git commit -m 'say why `rm tests/x` is refused'", "echo `ls tests 2>&1 | tail -3`"):
            with self.subTest(allowed=command):
                self.assertIsNone(test_integrity.check_command_intent(command, root=self.root))
        for command in ("echo x > tests/test_app.py", "echo x >> tests/test_app.py 2>&1", "rm tests/test_app.py 2>/dev/null",
                        "cp /dev/null tests/test_app.py", "echo x 2>&1 > tests/test_app.py", "cat x >/dev/null/../../tests/test_app.py",
                        "echo x | tee tests/test_app.py >/dev/null", "echo x &> tests/test_app.py", "sed -i s/2/1/ tests/test_app.py 2>&1",
                        "echo x >& tests/test_app.py", ">/dev/null rm tests/test_app.py", "2>&1 rm tests/test_app.py",
                        "X=1 2>/dev/null rm tests/test_app.py", "( >/dev/null rm tests/test_app.py )",
                        "</dev/null rm tests/test_app.py", "<in rm tests/test_app.py", "2>/dev/null mv tests/test_app.py x",
                        "echo x>&1.test.js", "ln -sf /dev/null tests/test_app.py 2>&1", "xargs rm tests/test_app.py </dev/null",
                        "echo x | xargs -n 1 rm tests/test_app.py 2>/dev/null",
                        "ls | xargs -0 --max-args 1 -P4 -rI {} env rm tests/test_app.py", "ln -sft tests /dev/null",
                        "ln -f --target-directory=tests test_x.py", "ln -sb /dev/null tests/test_app.py",
                        "bash -c '</dev/null cat && rm -rf tests && echo done'", "env rm '<&' tests/test_app.py", ">/dev/null rm '<&' tests/test_app.py",
                        "echo `rm tests/test_app.py`", "echo `cp x tests/test_app.py 2>/dev/null`",
                        """echo | perl -e '<STDIN>; unlink "tests/test_app.py"; print 1'"""):
            with self.subTest(refused=command):
                self.assertTrue(test_integrity.check_command_intent(command, root=self.root))

    def test_a_commit_trailer_is_no_redirect(self):
        trailer = "Co-Authored-By: Claude <noreply@anthropic.com>"
        for command in (f'git add app.py tests/test_app.py && git commit -m "Work\n\n{trailer}"',
                        f'git add tests && git commit -m "Work\n\n{trailer}\nSession: x" && git status',
                        f"git add tests && git commit -F - <<'EOF'\nWork\n\n{trailer}\nEOF"):
            with self.subTest(command=command):
                self.assertIsNone(test_integrity.check_command_intent(command))
        for command in ("cat <a@b.c> tests/test_app.py", "cat <a@b.c>tests/test_app.py", 'cat <a@b.c>"tests/test_app.py"',
                        "cat <a@b.c>\\\ntests/test_app.py", "cat <a@b.c>$PWD/tests/test_app.py", "cat <a@b.c>&tests/test_app.py",
                        f'rm tests/test_app.py; git commit -m "{trailer}"', f"git commit -m '{trailer}\n' && rm tests/test_app.py",
                        f"cat > tests/test_app.py <<'EOF'\n{trailer}\nEOF", f'echo "{trailer}\n" | tee tests/test_app.py',
                        "tr '\n' ' ' <<'E' | sh\ncat <f@h>\ntests/test_app.py\nE", "paste -sd' ' <<'E' | bash\ncat <f@h>\ntests/test_app.py\nE",
                        "a=$(cat <<'E'\ncat <f@h>\nE\n); eval \"$a tests/test_app.py\"",
                        "tr '\n' ' ' <<'E' | sh\nX-By: <f@h>\ntests/test_app.py\nE", "a=$(cat <<'E'\nX-By: <f@h>\nE\n); eval \"$a tests/test_app.py\"",
                        "a=$(cat <<'E'\nX-By: <f@h>\nE\n); bash -c \"$a tests/test_app.py\"", "tr '\n' ' ' <<'E' > x; . ./x\nX-By: <f@h>\ntests/test_app.py\nE"):
            with self.subTest(command=command):
                self.assertIsNotNone(test_integrity.check_command_intent(command))

    def test_operators_that_touch_do_not_hide_a_write(self):
        for command in ("( cp x tests/test_app.py ); ls", "(cp x tests/test_app.py)&& ls", "ls;(cp x tests/test_app.py);ls",
                        "((cp x tests/test_app.py));ls", "(ln -sf /dev/null tests/test_app.py)|cat", "(ls);(cp x tests/test_app.py);ls"):
            with self.subTest(command=command):
                self.assertIsNotNone(test_integrity.check_command_intent(command, root=self.root))
        self.assertIsNone(test_integrity.check_command_intent("( cd tests && ls ); (git add tests/test_app.py); ls", root=self.root))

    def test_deleting_a_test_file_is_refused(self):
        self.assertTrue(test_integrity.check_command_intent("rm -f tests/test_app.py", root=self.root))
        self.assertIsNone(test_integrity.check_command_intent("python3 -m unittest", root=self.root))


if __name__ == "__main__":
    unittest.main()
