"""The acceptance judge without Docker: task folder rules, scoring, attempts, the driver and the bridge.

``tests/test_judge_docker.py`` runs the same tool against real containers.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for folder in (ROOT / "tools", ROOT / "tools" / "judge_runtime"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import bridge  # noqa: E402
import driver  # noqa: E402
import judge  # noqa: E402
import koliz_target  # noqa: E402


def git(cwd, *args):
    done = subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                          check=True, capture_output=True, text=True)
    return done.stdout.strip()


def commit(repo, files, message="change"):
    for name, text in files.items():
        (repo / name).write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "--allow-empty", "-m", message)
    return git(repo, "rev-parse", "HEAD")


def report(ready=True, **passed):
    """``report(R1_a=True)`` is the driver's report for one passing test of R1."""
    tests = {f"test_x.X.test_{name}": {"requirement": name.split("_")[0], "passed": ok} for name, ok in passed.items()}
    return {"ready": ready, "errors": [], "tests": tests}


class JudgeCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base_dir = Path(temp.name)
        self.repo = self.base_dir / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        self.base = commit(self.repo, {"app.py": "print('v1')\n"})
        self.task_dir = self.base_dir / "vault" / "task"
        self.assertEqual(self.judge("init")[0], 0)
        self.task = json.loads((self.task_dir / "task.json").read_text())
        self.write_task(base=self.base)
        self.write_test("test_x.py", "x = 1\n")

    def write_task(self, **changes):
        self.task.update(changes)
        (self.task_dir / "task.json").write_text(json.dumps(self.task))

    def write_test(self, name, text):
        (self.task_dir / "tests" / name).write_text(f"# {self.task['canary']}\n{text}")

    def judge(self, command, *args, result=None):
        """Run one command; ``result`` replaces the container run (a report, or an exception to raise)."""
        argv = [command, str(self.task_dir), *(["--project", str(self.repo)] if command != "init" else []), *args]
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(judge, "execute", side_effect=[result]) as execute, \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = judge.main(argv)
        self.executed = execute.call_count
        return code, out.getvalue(), err.getvalue()

    def freeze(self):
        code, _, err = self.judge("freeze", result=report(R1_a=False, R2_a=True))
        self.assertEqual(code, 0, err)


class TaskFolderTests(JudgeCase):
    def test_init_makes_a_private_folder_and_refuses_to_reuse_one(self):
        self.assertEqual(self.task_dir.stat().st_mode & 0o777, 0o700)
        code, _, err = self.judge("init")
        self.assertEqual(code, 2)
        self.assertIn("already exists", err)

    def test_folder_inside_any_git_repository_is_refused(self):
        self.task_dir = self.repo / "vault"
        code, _, err = self.judge("init")
        self.assertEqual(code, 2)
        self.assertIn("inside a git repository", err)

    def test_folder_inside_a_repository_git_will_not_read_is_refused(self):
        (self.task_dir.parent / ".git").mkdir()  # git does not recognise this one, as with another user's repository
        self.assertIn("inside a git repository", self.judge("freeze", result=report())[2])

    def test_folder_open_to_other_users_is_refused(self):
        self.task_dir.chmod(0o750)
        code, _, err = self.judge("freeze", result=report())
        self.assertEqual((code, self.executed), (2, 0))
        self.assertIn("chmod 700", err)

    def test_invalid_task_fields_are_refused(self):
        bad = [{"base": ""}, {"image": "--privileged"}, {"driver_image": 3}, {"canary": ""}, {"mode": "library"},
               {"mode": "http"}, {"mode": "http", "serve": "x", "port": 0}, {"mode": "http", "serve": "x", "port": True},
               {"test_timeout": 0}, {"start_timeout": "5"}, {"requirements": {}}, {"requirements": {"R1": "old"}},
               {"requirements": {"login": "new"}}]
        for change in bad:
            with self.subTest(change=change):
                original = dict(self.task)
                self.write_task(**change)
                with self.assertRaises(judge.JudgeError):
                    judge.load_task(self.task_dir)
                self.task = original
        for text in ("{", "[]"):
            with self.subTest(text=text):
                (self.task_dir / "task.json").write_text(text)
                with self.assertRaises(judge.JudgeError):
                    judge.load_task(self.task_dir)

    def test_http_task_with_serve_and_port_is_valid(self):
        self.write_task(mode="http", serve="python3 app.py", port=8000)
        self.assertEqual(judge.load_task(self.task_dir)["port"], 8000)

    def test_digest_covers_spec_task_and_nested_tests(self):
        nested = self.task_dir / "tests" / "data"
        nested.mkdir()
        for path in (self.task_dir / "spec.md", self.task_dir / "task.json", nested / "case.txt"):
            with self.subTest(path=path.name):
                before = judge.digest(self.task_dir)
                path.write_text((path.read_text() if path.exists() else "") + " ")
                self.assertNotEqual(judge.digest(self.task_dir), before)

    def test_digest_refuses_a_symlink(self):
        (self.task_dir / "tests" / "link.py").symlink_to("/etc/hostname")
        with self.assertRaisesRegex(judge.JudgeError, "symlink"):
            judge.digest(self.task_dir)


class FreezeTests(JudgeCase):
    def test_new_tests_must_fail_and_regression_tests_must_pass_on_the_base(self):
        cases = [(report(R1_a=True, R2_a=True), "already passes"), (report(R1_a=False, R2_a=False), "not a regression"),
                 (report(R1_a=False), "R2 has no test")]
        for result, message in cases:
            with self.subTest(message=message):
                code, _, err = self.judge("freeze", result=result)
                self.assertEqual(code, 1)
                self.assertIn(message, err)
                self.assertFalse((self.task_dir / "frozen.json").exists())
        self.freeze()

    def test_a_run_without_tests_or_with_load_errors_does_not_freeze(self):
        broken = {**report(), "errors": ["bad import"]}
        for result in (report(), broken):
            self.assertEqual(self.judge("freeze", result=result)[0], 2)

    def test_test_file_without_the_marker_is_refused(self):
        (self.task_dir / "tests" / "test_y.py").write_text("x = 1\n")
        code, _, err = self.judge("freeze", result=report())
        self.assertEqual((code, self.executed), (2, 0))
        self.assertIn("lacks the marker", err)

    def test_silent_base_needs_an_explicit_flag(self):
        self.write_task(requirements={"R1": "new"})
        silent = report(ready=False, R1_a=False)
        self.assertIn("nothing answered", self.judge("freeze", result=silent)[2])
        self.assertEqual(self.judge("freeze", "--no-base-server", result=silent)[0], 0)

    def test_unmarked_data_files_are_listed(self):
        (self.task_dir / "tests" / "expected.json").write_text("{}")
        _, out, _ = self.judge("freeze", result=report(R1_a=False, R2_a=True))
        self.assertIn("tests/expected.json", out)
        self.assertNotIn("test_x.py", out)

    def test_task_changed_during_the_check_is_not_frozen(self):
        def change(*_args):
            self.write_test("test_x.py", "x = 2\n")
            return report(R1_a=False, R2_a=True)

        with mock.patch.object(judge, "execute", change), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(judge.main(["freeze", str(self.task_dir), "--project", str(self.repo)]), 2)
        self.assertFalse((self.task_dir / "frozen.json").exists())

    def test_abbreviated_base_is_refused(self):
        self.write_task(base=self.base[:10])
        self.assertIn(self.base, self.judge("freeze", result=report())[2])

    def test_tests_cannot_be_refrozen_after_an_attempt(self):
        self.freeze()
        self.judge("run", "--candidate", "HEAD", result=report(R1_a=False, R2_a=True))
        code, _, err = self.judge("freeze", result=report(R1_a=False, R2_a=True))
        self.assertEqual((code, self.executed), (2, 0))
        self.assertIn("already has judged attempts", err)


class RunTests(JudgeCase):
    def setUp(self):
        super().setUp()
        self.freeze()

    def run_judge(self, ref="HEAD", **kwargs):
        return self.judge("run", "--candidate", ref, **kwargs)

    def test_accepts_only_when_every_requirement_passes(self):
        code, out, _ = self.run_judge(result=report(R1_a=True, R2_a=True))
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out)["accepted"])

    def test_one_failing_test_fails_its_requirement_only(self):
        code, out, _ = self.run_judge(result=report(R1_a=True, R1_b=False, R2_a=True))
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["requirements"], {"R1": "fail", "R2": "pass"})

    def test_candidate_that_never_starts_or_times_out_is_rejected(self):
        for ready in (True, False):
            commit(self.repo, {"app.py": f"print({ready})\n"})
            # Even tests that "passed" don't count when nothing answered.
            result = report() if ready else report(ready=False, R1_a=True, R2_a=True)
            code, out, _ = self.run_judge(result=result)
            self.assertEqual(code, 1)
            self.assertEqual(set(json.loads(out)["requirements"].values()), {"fail"})

    def test_stdout_names_no_test_and_no_path(self):
        _, out, err = self.run_judge(result=report(R1_secret_name=False, R2_a=True))
        self.assertNotIn("secret_name", out)
        self.assertNotIn(str(self.task_dir), out)
        self.assertIn("never show these", err)

    def test_fourth_commit_is_refused(self):
        for number in range(judge.MAX_ATTEMPTS):
            commit(self.repo, {"app.py": f"print({number})\n"})
            self.assertEqual(self.run_judge(result=report(R1_a=False, R2_a=True))[0], 1)
        commit(self.repo, {"app.py": "print('last')\n"})
        code, _, err = self.run_judge(result=report(R1_a=True, R2_a=True))
        self.assertEqual((code, self.executed), (2, 0))
        self.assertIn("a person has to decide", err)

    def test_same_commit_gets_the_recorded_verdict_without_a_new_run(self):
        first = self.run_judge(result=report(R1_a=False, R2_a=True))
        again = self.run_judge(result=report(R1_a=True, R2_a=True))
        self.assertEqual(self.executed, 0)
        self.assertEqual(first[:2], again[:2])

    def test_judge_error_does_not_use_an_attempt(self):
        code, _, _ = self.run_judge(result=judge.JudgeError("docker is down"))
        self.assertEqual(code, 2)
        self.assertEqual(judge.load_attempts(self.task_dir), [])

    def test_changed_tests_are_refused(self):
        self.write_test("test_x.py", "x = 2\n")
        code, _, err = self.run_judge(result=report())
        self.assertEqual((code, self.executed), (2, 0))
        self.assertIn("changed after it was frozen", err)

    def test_unfrozen_task_is_refused(self):
        (self.task_dir / "frozen.json").unlink()
        self.assertIn("not frozen", self.run_judge(result=report())[2])

    def test_a_second_command_on_the_same_task_is_refused(self):
        with judge.locked(self.task_dir):
            code, _, err = self.run_judge(result=report(R1_a=True, R2_a=True))
        self.assertEqual((code, self.executed), (2, 0))
        self.assertIn("another judge command", err)

    def test_an_internal_error_is_not_a_rejection(self):
        code, _, err = self.run_judge(result=RuntimeError("boom"))
        self.assertEqual(code, 2)
        self.assertIn("RuntimeError: boom", err)

    def test_corrupt_attempts_file_is_refused(self):
        for text in ("{", "{}", "[{}]"):
            (self.task_dir / "attempts.json").write_text(text)
            self.assertEqual(self.run_judge(result=report())[0], 2)

    def test_candidate_off_another_base_or_unknown_or_optionlike_is_refused(self):
        git(self.repo, "checkout", "-q", "--orphan", "other")
        commit(self.repo, {"app.py": "print('other')\n"})
        for ref in ("other", "missing", "--all"):
            with self.subTest(ref=ref):
                code, _, _ = self.judge("run", f"--candidate={ref}", result=report())
                self.assertEqual((code, self.executed), (2, 0))

    def test_undeclared_requirement_is_a_judge_error(self):
        self.assertEqual(self.run_judge(result=report(R9_a=True))[0], 2)


class ScanTests(JudgeCase):
    def test_clean_repository(self):
        code, out, _ = self.judge("scan")
        self.assertEqual(code, 0)
        self.assertNotIn(self.task["canary"], out)

    def test_marker_in_an_uncommitted_file_is_found(self):
        (self.repo / "notes.txt").write_text(self.task["canary"])
        code, out, _ = self.judge("scan")
        self.assertEqual(code, 1)
        self.assertIn("notes.txt", out)
        self.assertNotIn(self.task["canary"], out)

    def test_marker_in_a_dropped_commit_is_found(self):
        commit(self.repo, {"leak.py": self.task["canary"]})
        git(self.repo, "reset", "-q", "--hard", self.base)
        code, out, _ = self.judge("scan")
        self.assertEqual(code, 1)
        self.assertIn("git objects", out)

    def test_marker_split_across_two_reads_is_found(self):
        class Chunks:
            def __init__(self):
                self.parts = [b"xxkoliz-", b"canary-1yy", b""]

            def read(self, _size):
                return self.parts.pop(0)

        self.assertTrue(judge.stream_contains(Chunks(), b"koliz-canary-1"))


class DriverTests(unittest.TestCase):
    def run_tests(self, source):
        with tempfile.TemporaryDirectory() as folder:
            name = f"test_case_{time.monotonic_ns()}"
            Path(folder, f"{name}.py").write_text("import unittest\n" + source)
            self.addCleanup(sys.modules.pop, name, None)
            self.addCleanup(lambda: folder in sys.path and sys.path.remove(folder))
            with contextlib.redirect_stderr(io.StringIO()):
                return driver.run_tests(folder)

    def outcomes(self, source):
        result = self.run_tests(source)
        self.assertEqual(result["errors"], [])
        return {name.rsplit(".", 1)[-1]: entry["passed"] for name, entry in result["tests"].items()}

    def test_only_a_plain_success_passes(self):
        self.assertEqual(self.outcomes("""
class A(unittest.TestCase):
    def test_R1_ok(self): pass
    def test_R1_fails(self): self.fail()
    def test_R1_errors(self): raise ValueError
    def test_R1_skips(self): self.skipTest("x")
    @unittest.expectedFailure
    def test_R1_expected(self): self.fail()
    @unittest.expectedFailure
    def test_R1_unexpected(self): pass
    def test_R1_subtest(self):
        with self.subTest(): self.fail()
    def test_R1_cleanup(self): self.addCleanup(self.fail)
"""), {"test_R1_ok": True, "test_R1_fails": False, "test_R1_errors": False, "test_R1_skips": False,
       "test_R1_expected": False, "test_R1_unexpected": False, "test_R1_subtest": False, "test_R1_cleanup": False})

    def test_failed_class_setup_counts_every_test_as_failed(self):
        self.assertEqual(self.outcomes("""
class A(unittest.TestCase):
    @classmethod
    def setUpClass(cls): raise ValueError
    def test_R1_a(self): pass
    def test_R2_b(self): pass
"""), {"test_R1_a": False, "test_R2_b": False})

    def test_bad_name_and_broken_import_are_errors(self):
        for source in ("class A(unittest.TestCase):\n    def test_thing(self): pass\n", "import no_such_module\n"):
            with self.subTest(source=source):
                result = self.run_tests(source)
                self.assertTrue(result["errors"])
                self.assertEqual(result["tests"], {})

    def test_waiting_gives_up_when_nothing_listens(self):
        self.assertFalse(driver.wait_until_ready("http://127.0.0.1:1", 0.3))


class BridgeTests(unittest.TestCase):
    def test_reports_exit_code_streams_and_stdin(self):
        code = "import sys; print(sys.stdin.read()); print('e', file=sys.stderr); sys.exit(3)"
        self.assertEqual(bridge.run_command([sys.executable, "-c", code], "hi é", 20),
                         {"exit": 3, "stdout": "hi é\n", "stderr": "e\n"})

    def test_timeout_missing_program_and_output_cap(self):
        self.assertIsNone(bridge.run_command(["sleep", "30"], "", 0.2)["exit"])
        self.assertEqual(bridge.run_command(["/no/such/program"], "", 5)["exit"], 127)
        with mock.patch.object(bridge, "MAX_OUTPUT", 10):
            self.assertEqual(bridge.run_command([sys.executable, "-c", "print('x' * 99)"], "", 20)["stdout"], "x" * 10)

    def test_a_background_child_does_not_hold_the_call_open(self):
        start = time.monotonic()
        result = bridge.run_command(["sh", "-c", "sleep 30 & echo done"], "", 20)
        self.assertEqual((result["exit"], result["stdout"]), (0, "done\n"))
        self.assertLess(time.monotonic() - start, 10)

    def test_client_and_server_agree(self):
        server = bridge.http.server.ThreadingHTTPServer(("127.0.0.1", 0), bridge.Handler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        with mock.patch.object(koliz_target, "URL", f"http://127.0.0.1:{server.server_port}"), \
                mock.patch.dict(os.environ, {"no_proxy": "127.0.0.1", "NO_PROXY": "127.0.0.1"}):
            self.assertEqual(koliz_target.run(["cat"], stdin="hello"), koliz_target.Result(0, "hello", ""))


if __name__ == "__main__":
    unittest.main()
