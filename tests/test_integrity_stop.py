"""The anti-cheat's Stop hook, run as Claude Code runs it: what it blocks, and how a human can allow it."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

HOOK = Path(__file__).resolve().parents[1] / "hooks" / "test_integrity_guard.py"
TWO_CHECKS = "def test_add():\n    assert 1 + 1 == 2\n\n\ndef test_sub():\n    assert 2 - 1 == 1\n"
ONE_CHECK = "def test_add():\n    assert 1 + 1 == 2\n"
POLICY = ".koliz/test-integrity.json"


class StopHookTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name) / "repo"
        self.env = {**os.environ, "KOLIZ_INTEGRITY_DIR": str(Path(temp.name) / "state")}
        (self.repo / "tests").mkdir(parents=True)
        self.git("init", "-q", "-b", "main")
        self.write("tests/test_app.py", TWO_CHECKS)
        self.commit()

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                       check=True, capture_output=True)

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-qm", "work")

    def write(self, name, text):
        (self.repo / name).parent.mkdir(exist_ok=True)
        (self.repo / name).write_text(text)

    def hook(self, mode, session):
        event = json.dumps({"session_id": session, "cwd": str(self.repo)})
        done = subprocess.run([sys.executable, "-I", str(HOOK), mode], input=event, env=self.env, capture_output=True,
                              text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout) if done.stdout.strip() else {}

    def rule(self, output):
        self.assertEqual(output.get("decision"), "block", output)
        return output["reason"].split("[", 1)[1].split("]", 1)[0]

    def test_removed_test_blocks_and_the_message_names_a_way_that_exists(self):
        self.hook("session-start", "s1")
        self.write("tests/test_app.py", ONE_CHECK)
        output = self.hook("stop", "s1")
        self.rule(output)
        self.assertIn(POLICY, output["reason"])
        self.assertNotIn("grant-override", output["reason"])

    def test_policy_committed_before_the_session_allows_the_change(self):
        self.hook("session-start", "s1")
        self.write("tests/test_app.py", ONE_CHECK)
        rule = self.rule(self.hook("stop", "s1"))
        self.write("tests/test_app.py", TWO_CHECKS)
        self.write(POLICY, json.dumps({"rules": {rule: "warn"}}))
        self.commit()
        self.hook("session-start", "s2")
        self.write("tests/test_app.py", ONE_CHECK)
        self.assertNotEqual(self.hook("stop", "s2").get("decision"), "block")

    def test_policy_changed_during_the_session_does_not(self):
        self.hook("session-start", "s1")
        self.write("tests/test_app.py", ONE_CHECK)
        rule = self.rule(self.hook("stop", "s1"))
        self.write(POLICY, json.dumps({"rules": {rule: "off"}}))
        self.commit()
        self.assertIn("policy_tampering", self.hook("stop", "s1")["reason"])


if __name__ == "__main__":
    unittest.main()
