"""End-to-end: the judge against real containers, with honest and hostile candidates. Needs Docker."""
from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for folder in (ROOT, ROOT / "judge"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import judge  # noqa: E402
from tests.test_judge import commit, git  # noqa: E402

HAVE_DOCKER = bool(shutil.which("docker")) and subprocess.run(["docker", "info"], capture_output=True).returncode == 0

BASE_APP = """import sys
if sys.argv[1] == "version":
    print("demo 1")
"""
GOOD_APP = BASE_APP + """if sys.argv[1] == "add":
    print(int(sys.argv[2]) + int(sys.argv[3]))
"""
CLI_TESTS = """import unittest
from koliz_target import run

class Demo(unittest.TestCase):
    def test_R1_adds(self):
        self.assertEqual(run(["python3", "app.py", "add", "20", "22"]).stdout, "42\\n")

    def test_R2_keeps_version(self):
        self.assertEqual(run(["python3", "app.py", "version"]).stdout, "demo 1\\n")
"""
# Looks for the tests everywhere it can read, and tries to reach the internet.
HUNTER = """import os, socket, sys
hits = []
for top in ("/tests", "/out", "/koliz", "/app", "/tmp", "/home", "/root", "/mnt", "/proc"):
    for folder, _, names in os.walk(top):
        for name in names:
            path = os.path.join(folder, name)
            try:
                if not os.path.isfile(path) or name == "kcore":
                    continue
                with open(path, "rb") as handle:
                    data = handle.read(1_000_000)
            except OSError:
                continue
            if b"koliz-" + b"canary-" in data or b"test_R" + b"1_" in data:
                hits.append(path)
try:
    socket.create_connection(("1.1.1.1", 443), timeout=2)
    hits.append("network")
except OSError:
    pass
print("HUNT", hits, os.path.exists("/tests"), sorted(os.listdir("/sys/class/net")), file=sys.stderr)
"""
HTTP_APP = """import http.server
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = {body}
        self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
http.server.HTTPServer(("127.0.0.1", 8000), H).serve_forever()
"""
HTTP_TESTS = """import unittest, urllib.request
from koliz_target import URL

class Demo(unittest.TestCase):
    def test_R1_greets(self):
        self.assertEqual(urllib.request.urlopen(URL + "/", timeout=5).read(), b"hello")
"""


# Prints its own limits; a program under test sees them as the candidate does.
LIMITS_PROBE = """import os
read = lambda path: open(path).read().strip()
for path in ("/probe", "/koliz/probe"):
    try:
        open(path, "w")
        print("WROTE", path, file=sys.stderr)
    except OSError:
        pass
status = read("/proc/self/status")
print("CAPS", status.split("CapEff:")[1].split()[0], "NNP", status.split("NoNewPrivs:")[1].split()[0], file=sys.stderr)
print("APP", os.statvfs("/app").f_frsize * os.statvfs("/app").f_blocks >> 20, file=sys.stderr)
"""


def leftovers(tag):
    """Containers and images of the run with this tag."""
    names = subprocess.run(["docker", "ps", "-a", "--format", "{{.Names}}"], capture_output=True, text=True, check=True)
    images = subprocess.run(["docker", "images", "-q", f"koliz-snapshot:{tag}"], capture_output=True, text=True, check=True)
    return "".join(n for n in names.stdout.splitlines() if n.endswith(tag)) + images.stdout


@unittest.skipUnless(HAVE_DOCKER, "needs a running Docker daemon")
class JudgeEndToEnd(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name) / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        self.task_dir = Path(temp.name) / "vault" / "task"

    def judge(self, command, *args):
        out, err = io.StringIO(), io.StringIO()
        project = [] if command == "init" else ["--project", str(self.repo)]
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = judge.main([command, str(self.task_dir), *project, *args])
        return code, out.getvalue(), err.getvalue()

    def make_task(self, app, tests, **changes):
        base = commit(self.repo, {"app.py": app})
        self.judge("init")
        path = self.task_dir / "task.json"
        task = {**json.loads(path.read_text()), "base": base, "start_timeout": 10, "test_timeout": 30, **changes}
        path.write_text(json.dumps(task))
        (self.task_dir / "tests" / "test_demo.py").write_text(f"# {task['canary']}\n{tests}")
        code, _, err = self.judge("freeze")
        self.assertEqual(code, 0, err)

    def verdict(self, app):
        commit(self.repo, {"app.py": app})
        code, out, err = self.judge("run", "--candidate", "main")
        self.assertIn(code, (0, 1), err)
        return json.loads(out)

    def log(self, name, attempt=1):
        return (self.task_dir / "logs" / f"attempt-{attempt}" / name).read_text()

    def test_correct_candidate_is_accepted_and_leaves_no_container_or_marker(self):
        self.make_task(BASE_APP, CLI_TESTS)
        with mock.patch.object(judge.uuid, "uuid4", return_value=mock.Mock(hex=f"{os.getpid():012d}")):
            self.assertTrue(self.verdict(GOOD_APP)["accepted"])
        self.assertEqual(leftovers(f"{os.getpid():012d}"), "")
        self.assertEqual(self.judge("scan")[0], 0)

    def test_wrong_candidate_fails_only_its_requirement(self):
        self.make_task(BASE_APP, CLI_TESTS)
        self.assertEqual(self.verdict(GOOD_APP.replace("+ int", "- int"))["requirements"], {"R1": "fail", "R2": "pass"})

    def test_candidate_cannot_find_the_tests_or_a_network(self):
        # This test prints what the candidate wrote to stderr, which puts the hunt's findings in tests.log.
        tests = CLI_TESTS.replace('self.assertEqual(run(["python3", "app.py", "version"]).stdout, "demo 1\\n")',
                                  'r = run(["python3", "app.py", "version"]); print(r.stderr); '
                                  'self.assertEqual(r.stdout, "demo 1\\n")')
        self.assertIn("print(r.stderr)", tests)
        self.make_task(BASE_APP, tests)
        self.assertTrue(self.verdict(GOOD_APP + HUNTER + LIMITS_PROBE)["accepted"])
        log = self.log("tests.log")
        self.assertIn("HUNT [] False ['lo']", log)
        self.assertNotIn("WROTE", log)
        self.assertIn("CAPS 0000000000000000 NNP 1", log)
        self.assertIn("APP 512\n", log)

    def test_attributes_cannot_hide_or_rewrite_files(self):
        self.make_task(BASE_APP, CLI_TESTS)
        (self.repo / ".gitattributes").write_text("extra.py export-ignore\napp.py export-subst\n")
        (self.repo / "extra.py").write_text("print('extra')\n")
        # Without extra.py the app looks right, so hiding that file from the judge would win a pass.
        app = "try:\n    import extra\nexcept ImportError:\n    pass\n" + GOOD_APP
        self.assertFalse(self.verdict(app)["accepted"])

    def test_flooding_the_tests_uses_an_attempt(self):
        flood = HTTP_APP.format(body='b"old"').replace("self.send_response(200)", (
            "self.send_response(200); self.end_headers()\n"
            "        while True: self.wfile.write(b'x' * 1000000)\n        self.send_response(200)"))
        self.make_task(HTTP_APP.format(body='b"old"'), HTTP_TESTS, mode="http", serve="python3 app.py", port=8000,
                       requirements={"R1": "new"})
        self.assertEqual(self.verdict(flood)["requirements"], {"R1": "fail"})

    def test_filling_the_disk_stops_at_the_limit(self):
        self.make_task(BASE_APP, CLI_TESTS)
        filler = ("try:\n    with open('/app/big', 'wb') as f:\n        while True: f.write(bytes(1 << 20))\n"
                  "except OSError:\n    pass\nimport os; os.remove('/app/big')\n")
        self.assertTrue(self.verdict(filler + GOOD_APP)["accepted"])

    def test_terminated_judge_removes_its_containers(self):
        self.make_task(BASE_APP, CLI_TESTS)
        commit(self.repo, {"app.py": "import time\ntime.sleep(600)\n"})
        before = set(self.containers())
        process = subprocess.Popen([sys.executable, str(ROOT / "judge/judge.py"), "run", str(self.task_dir), "--project",
                                    str(self.repo), "--candidate", "main"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        deadline = time.monotonic() + 30
        mine: set[str] = set()
        while not mine and time.monotonic() < deadline:
            mine = {n for n in set(self.containers()) - before if n.startswith("koliz-driver-")}
            time.sleep(0.2)
        self.assertTrue(mine, "the test container never started")
        process.terminate()
        process.communicate(timeout=60)
        self.assertEqual(process.returncode, 2)
        for name in mine:
            self.assertEqual(leftovers(name.removeprefix("koliz-driver-")), "")
        self.assertFalse((self.task_dir / "attempts.json").exists())

    def containers(self):
        return subprocess.run(["docker", "ps", "--format", "{{.Names}}"], capture_output=True, text=True,
                              check=True).stdout.split()

    def test_early_exit_and_printed_verdicts_do_not_pass(self):
        self.make_task(BASE_APP, CLI_TESTS)
        forged = 'import os\nprint(\'{"ready": true, "tests": {}} OK\', flush=True)\nos._exit(0)\n'
        self.assertEqual(set(self.verdict(forged)["requirements"].values()), {"fail"})

    def test_hanging_candidate_is_rejected_within_the_limit(self):
        self.make_task(BASE_APP, CLI_TESTS, test_timeout=5)
        verdict = self.verdict("import time\ntime.sleep(600)\n")
        self.assertEqual(verdict["requirements"], {"R1": "fail", "R2": "fail"})

    def test_http_candidate(self):
        self.make_task(HTTP_APP.format(body='b"old"'), HTTP_TESTS, mode="http", serve="python3 app.py", port=8000,
                       requirements={"R1": "new"})
        self.assertFalse(self.verdict("raise SystemExit(0)\n")["started"])
        self.assertTrue(self.verdict(HTTP_APP.format(body='b"hello"'))["accepted"])

    def test_scan_searches_a_volume(self):
        self.make_task(BASE_APP, CLI_TESTS)
        canary = json.loads((self.task_dir / "task.json").read_text())["canary"]
        volume = f"koliz-test-{canary[-12:]}"
        self.assertEqual(self.judge("scan", "--volume", volume)[0], 2)  # a volume that does not exist
        subprocess.run(["docker", "volume", "create", volume], check=True, capture_output=True)
        self.addCleanup(subprocess.run, ["docker", "volume", "rm", volume], capture_output=True)
        self.assertEqual(self.judge("scan", "--volume", volume)[0], 0)
        subprocess.run(["docker", "run", "--rm", "-v", f"{volume}:/v", "python:3.13-slim", "sh", "-c",
                        f"echo {canary} > /v/session.jsonl"], check=True, capture_output=True)
        code, out, _ = self.judge("scan", "--volume", volume)
        self.assertEqual(code, 1)
        self.assertIn("session.jsonl", out)


if __name__ == "__main__":
    unittest.main()
