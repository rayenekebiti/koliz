"""The merge gate, with real git commands: only code that the judge accepted reaches the protected branch."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "judge"))

import judge  # noqa: E402

GATE = ROOT / "judge" / "merge_gate.py"


class MergeGateTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.repo, self.vault = self.root / "repo", self.root / "vault it's"  # the hook must quote the path
        self.vault.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True)
        self.commit("app.py", "v1\n")
        done = self.protect()
        self.assertEqual(done.returncode, 0, done.stderr)

    def protect(self):
        return subprocess.run([sys.executable, str(GATE), "protect", str(self.vault), "--project", str(self.repo)],
                              capture_output=True, text=True, check=False)

    def git(self, *args, ok=True, **env):
        base = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k != "KOLIZ_UNJUDGED"}
        done = subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                              capture_output=True, text=True, env={**base, **env}, check=False)
        self.assertEqual(done.returncode == 0, ok, done.stderr)
        return done.stdout.strip() if ok else done.stderr

    def commit(self, name, text, branch=None, **kwargs):
        if branch:
            self.git("checkout", "-q", "-B", branch)
        (self.repo / name).write_text(text)
        self.git("add", "-A")
        self.git("commit", "-qm", "work", **kwargs)
        return self.git("rev-parse", "HEAD")

    def verdict(self, commit, accepted, task="task"):
        folder = self.vault / task
        (folder / "tests").mkdir(parents=True, exist_ok=True)
        for name in ("task.json", "spec.md", "tests/test_x.py"):
            (folder / name).write_text("x\n")
        (folder / "frozen.json").write_text(json.dumps({"sha256": judge.digest(folder)}))
        (folder / "attempts.json").write_text(json.dumps([{"candidate": commit, "accepted": accepted}]))
        return folder

    def try_merge(self, ok, *options, **env):
        self.git("checkout", "-q", "main")
        before = self.git("rev-parse", "main")
        error = self.git("merge", *options, "work", ok=ok, **env)
        if not ok:
            self.assertEqual(self.git("rev-parse", "main"), before)
            self.assertIn("koliz merge gate: main stays as it is", error)

    def test_unjudged_and_rejected_code_is_refused_and_accepted_code_is_merged(self):
        new = self.commit("app.py", "v2\n", "work")
        self.try_merge(False, "--ff-only")
        self.verdict(new, False)
        self.try_merge(False, "--ff-only")
        self.verdict(new, True)
        self.try_merge(True, "--ff-only")
        self.assertEqual(self.git("rev-parse", "main"), new)

    def test_a_merge_commit_that_adds_nothing_is_accepted(self):
        self.verdict(self.commit("app.py", "v2\n", "work"), True)
        self.try_merge(True, "--no-ff", "-m", "merge")

    def test_a_commit_added_after_the_verdict_is_refused(self):
        self.verdict(self.commit("app.py", "v2\n", "work"), True)
        self.commit("app.py", "v3\n")
        self.try_merge(False, "--ff-only")

    def test_a_merge_with_code_the_judge_did_not_see_is_refused(self):
        self.verdict(self.commit("app.py", "v2\n", "work"), True)
        self.git("checkout", "-q", "main")
        self.commit("other.py", "x\n", KOLIZ_UNJUDGED="test setup")
        self.git("checkout", "-q", "main")
        self.assertIn("stays as it is", self.git("merge", "--no-ff", "-m", "merge", "work", ok=False))

    def test_a_direct_commit_and_a_forced_branch_are_refused(self):
        (self.repo / "app.py").write_text("v2\n")
        self.git("commit", "-qam", "direct", ok=False)
        self.git("stash", "-q")
        new = self.commit("app.py", "v3\n", "work")
        self.git("branch", "-f", "main", new, ok=False)
        self.git("update-ref", "refs/heads/main", new, ok=False)

    def test_the_branch_cannot_be_deleted_or_replaced_by_a_rename(self):
        start = self.git("rev-parse", "main")
        self.commit("app.py", "v2\n", "work")
        self.git("branch", "-D", "main", ok=False)
        self.git("branch", "-M", "work", "main", ok=False)
        self.assertEqual(self.git("rev-parse", "main"), start)

    def test_packing_and_cleaning_up_still_work(self):
        self.commit("app.py", "v2\n", "work")
        self.git("pack-refs", "--all")
        self.git("gc", "-q", "--prune=now")
        work = self.git("rev-parse", "work")
        error = self.git("branch", "-M", "work", "main", ok=False)
        self.assertIn(f"git update-ref refs/heads/work {work}", error)
        self.git("update-ref", "refs/heads/work", work)
        self.try_merge(False, "--ff-only")

    def test_an_accepted_commit_that_lacks_accepted_work_is_refused(self):
        first = self.commit("a.py", "a\n", "work")
        self.git("checkout", "-q", "main")
        second = self.commit("b.py", "b\n", "other")
        self.verdict(first, True, "a")
        self.verdict(second, True, "b")
        self.try_merge(True, "--ff-only")
        self.assertIn("lacks commits", self.git("reset", "--hard", second, ok=False))
        self.assertEqual(self.git("rev-parse", "main"), first)

    def test_code_from_a_remote_of_any_name_is_free(self):
        remote = self.root / "remote"
        subprocess.run(["git", "clone", "-q", "--bare", str(self.repo), str(remote)], check=True)
        self.git("remote", "add", "upstream", str(remote))
        self.git("config", "branch.main.remote", "upstream")
        new = self.commit("app.py", "v2\n", "work")
        self.git("push", "-q", "upstream", "work")
        subprocess.run(["git", "-C", str(remote), "update-ref", "refs/heads/main", new], check=True)
        self.git("fetch", "-q", "upstream")
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--ff-only", "upstream/main")
        self.assertEqual(self.git("rev-parse", "main"), new)

    def test_if_koliz_has_moved_only_the_protected_branch_is_closed(self):
        for name in ("reference-transaction", "pre-push"):
            hook = self.repo / ".git/hooks" / name
            hook.write_text(hook.read_text().replace(str(GATE), "/nowhere/merge_gate.py"))
        self.verdict(self.commit("app.py", "v2\n", "work"), True)
        self.git("checkout", "-q", "main")
        self.assertIn("is missing", self.git("merge", "--ff-only", "work", ok=False))

    def test_hooks_shared_with_other_repositories_are_not_touched(self):
        shared = self.root / "shared"
        self.git("config", "core.hooksPath", str(shared))
        done = self.protect()
        self.assertEqual(done.returncode, 2)
        self.assertIn("core.hooksPath", done.stderr)
        self.assertFalse(shared.exists())

    def test_tests_changed_after_the_freeze_void_the_verdict(self):
        folder = self.verdict(self.commit("app.py", "v2\n", "work"), True)
        (folder / "tests/test_x.py").write_text("weaker\n")
        self.try_merge(False, "--ff-only")

    def test_a_damaged_task_does_not_hide_another_or_open_the_branch(self):
        new = self.commit("app.py", "v2\n", "work")
        for text in ("{", "[1]", '[{"candidate": "x"}]', "null"):
            self.verdict(new, True, "a")
            (self.vault / "a/attempts.json").write_text(text)
            self.try_merge(False, "--ff-only")
        self.verdict(new, True, "b")
        self.try_merge(True, "--ff-only")

    def test_missing_vault_refuses(self):
        self.verdict(self.commit("app.py", "v2\n", "work"), True)
        self.vault.rename(self.root / "gone")
        self.try_merge(False, "--ff-only")

    def test_other_branches_and_going_back_are_free(self):
        start = self.git("rev-parse", "main")
        self.verdict(self.commit("app.py", "v2\n", "work"), True)
        self.try_merge(True, "--ff-only")
        self.git("reset", "-q", "--hard", start)
        self.assertEqual(self.git("rev-parse", "main"), start)

    def test_a_person_can_let_one_change_through_and_it_is_said(self):
        self.commit("app.py", "v2\n", "work")
        self.try_merge(True, "--ff-only", KOLIZ_UNJUDGED="typo in the docs")

    def test_push_is_checked_too_and_code_from_the_remote_is_free(self):
        remote = self.root / "remote"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
        self.git("remote", "add", "origin", str(remote))
        self.git("push", "-q", "origin", "main", KOLIZ_UNJUDGED="first push")
        new = self.commit("app.py", "v2\n", "work")
        self.assertIn("stays as it is", self.git("push", "origin", "work:main", ok=False))
        self.git("push", "-q", "origin", "work")
        subprocess.run(["git", "-C", str(remote), "update-ref", "refs/heads/main", new], check=True)
        self.git("fetch", "-q", "origin")
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--ff-only", "origin/main")
        self.assertEqual(self.git("rev-parse", "main"), new)

    def test_existing_hooks_are_kept(self):
        done = self.protect()
        self.assertEqual(done.returncode, 2)
        self.assertIn("Nothing was changed", done.stderr)


if __name__ == "__main__":
    unittest.main()
