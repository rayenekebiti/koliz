#!/usr/bin/env python3
"""Judge a finished koliz session with acceptance tests the coder never sees. Run it on the host.

  init TASK_DIR                       Create a task folder to fill in.
  freeze TASK_DIR --project DIR       Check the tests against the base commit, then lock them.
  run TASK_DIR --project DIR --candidate REF
                                      Judge one commit and record the attempt.
  scan TASK_DIR --project DIR [--volume NAME]
                                      Look for the tests' marker where the coder could have seen it.

The candidate runs in a container with no network and no tests. The tests run in a second container
that shares only the candidate's loopback interface. ``run`` prints pass/fail per requirement and
nothing else on stdout; that is the only output fit to show the coder. The logs stay in TASK_DIR.

Exit codes: 0 accepted (or ok), 1 rejected (or marker found), 2 usage or environment error.
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import re
import signal
import stat
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any, Iterator

RUNTIME = Path(__file__).resolve().parent / "judge_runtime"
MAX_ATTEMPTS = 3
CLI_PORT = 8765  # judge_runtime/bridge.py
KINDS = ("new", "regression")
REQUIREMENT = re.compile(r"R\d+")
LIMITS = ["--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--pids-limit", "256",
          "--memory", "1g", "--cpus", "2", "--log-driver", "json-file", "--log-opt", "max-size=1m"]
# The candidate's root filesystem is read-only, so it can only fill these, and they count as its memory.
SCRATCH = ["--read-only", "--tmpfs", "/app:exec,size=512m", "--tmpfs", "/tmp:exec,size=256m"]  # nosec B108
# Copies the commit from the image into the writable /app, then runs "$@" for at most $0 seconds.
START = 'cp -a /src/. /app/ && cd /app && exec timeout -s KILL "$0" "$@"'


class JudgeError(Exception):
    """The judge could not reach a verdict. Never counts as an attempt."""


def docker(*args: str, stdin: Any = None, timeout: float = 120, check: bool = True) -> subprocess.CompletedProcess:
    try:
        done = subprocess.run(["docker", *args], stdin=stdin, capture_output=True, timeout=timeout, check=False)
    except FileNotFoundError as exc:
        raise JudgeError("docker is not installed") from exc
    if check and done.returncode != 0:
        raise JudgeError(f"docker {args[0]} failed: {done.stderr.decode(errors='replace').strip()}")
    return done


def git(project: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(project), *args], capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise JudgeError(f"git {args[0]} failed: {done.stderr.strip()}")
    return done.stdout.strip()


def resolve_commit(project: Path, ref: str) -> str:
    return git(project, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}")


# ---- The task folder


def check_location(task_dir: Path) -> None:
    """The folder must be private and outside every git repository, or a clone could carry it to the coder."""
    if not task_dir.is_dir():
        raise JudgeError(f"{task_dir} is not a directory")
    # Look for .git as well: git itself refuses to answer inside another user's repository.
    inside = subprocess.run(["git", "-C", str(task_dir), "rev-parse", "--git-dir"], capture_output=True, check=False)
    if inside.returncode == 0 or any((folder / ".git").exists() for folder in (task_dir, *task_dir.parents)):
        raise JudgeError(f"{task_dir} is inside a git repository; keep acceptance tests outside of any")
    if stat.S_IMODE(task_dir.stat().st_mode) & 0o077:
        raise JudgeError(f"{task_dir} is open to other users; run: chmod 700 {task_dir}")


def load_task(task_dir: Path) -> dict:
    """Read and validate ``task.json``."""
    try:
        task = json.loads((task_dir / "task.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise JudgeError(f"cannot read task.json: {exc}") from exc
    if not isinstance(task, dict):
        raise JudgeError("task.json must hold an object")
    for key in ("base", "canary", "image", "driver_image"):
        if not isinstance(task.get(key), str) or not task[key] or task[key].startswith("-"):
            raise JudgeError(f"task.json: {key} must be a non-empty string that does not start with '-'")
    if task.get("mode") not in ("cli", "http"):
        raise JudgeError("task.json: mode must be cli or http")
    if task["mode"] == "http":
        if not isinstance(task.get("serve"), str) or not task["serve"]:
            raise JudgeError("task.json: http mode needs serve, the shell command that starts the server")
        if type(task.get("port")) is not int or not 0 < task["port"] < 65536:
            raise JudgeError("task.json: http mode needs port, a number from 1 to 65535")
    for key in ("start_timeout", "test_timeout"):
        if type(task.get(key)) is not int or task[key] <= 0:
            raise JudgeError(f"task.json: {key} must be a positive number of seconds")
    wanted = task.get("requirements")
    if not isinstance(wanted, dict) or not wanted:
        raise JudgeError('task.json: requirements must be an object such as {"R1": "new"}')
    for name, kind in wanted.items():
        if not REQUIREMENT.fullmatch(name) or kind not in KINDS:
            raise JudgeError(f"task.json: bad requirement {name!r}: {kind!r} (use R<number> and {' or '.join(KINDS)})")
    return task


def digest(task_dir: Path) -> str:
    """Hash of task.json, spec.md and every file under tests/."""
    files = [task_dir / "task.json", task_dir / "spec.md"]
    for path in sorted((task_dir / "tests").rglob("*")):
        if path.is_symlink():
            raise JudgeError(f"{path} is a symlink; use a real file")
        if path.is_file():
            files.append(path)
    total = hashlib.sha256()
    for path in files:
        try:
            content = path.read_bytes()
        except OSError as exc:
            raise JudgeError(f"cannot read {path}: {exc}") from exc
        name = path.relative_to(task_dir).as_posix().encode()
        total.update(b"%d:%s%d:%s" % (len(name), name, len(content), content))
    return total.hexdigest()


def check_canary(task_dir: Path, canary: str) -> None:
    tests = [p for p in (task_dir / "tests").rglob("*.py")]
    if not tests:
        raise JudgeError("tests/ holds no .py file")
    for path in tests:
        if canary not in path.read_text(encoding="utf-8"):
            raise JudgeError(f"{path} lacks the marker; add the comment: # {canary}")


def unmarked_files(task_dir: Path, canary: str) -> list[str]:
    """Files under tests/ that ``scan`` could not recognise if they leaked."""
    return [str(p.relative_to(task_dir)) for p in sorted((task_dir / "tests").rglob("*"))
            if p.is_file() and canary.encode() not in p.read_bytes()]


@contextlib.contextmanager
def locked(task_dir: Path) -> Iterator[None]:
    """One command per task at a time, so that parallel runs cannot lose or exceed attempts."""
    with open(task_dir / ".lock", "w", encoding="utf-8") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise JudgeError("another judge command is using this task") from exc
        yield


def load_attempts(task_dir: Path) -> list[dict]:
    path = task_dir / "attempts.json"
    if not path.exists():
        return []
    try:
        attempts = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise JudgeError(f"cannot read {path}: {exc}") from exc
    if not isinstance(attempts, list):
        raise JudgeError(f"{path} must hold a list")
    return attempts


def save_json(path: Path, data: Any) -> None:
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    temp.replace(path)


# ---- Running the tests against one commit


def execute(task: dict, tests_dir: Path, project: Path, commit: str, logs: Path) -> dict:
    """Run the tests against ``commit``. Returns ``{"ready": bool, "errors": [...], "tests": {...}}``."""
    logs.mkdir(parents=True, exist_ok=True)
    out = logs / "out"
    out.mkdir(exist_ok=True)
    result_file = out / "result.json"
    result_file.unlink(missing_ok=True)
    # Fetch the images first, so a slow download never counts against the candidate's time.
    for image in (task["image"], task["driver_image"]):
        if docker("image", "inspect", image, check=False).returncode != 0:
            docker("pull", image, timeout=600)
    tag = uuid.uuid4().hex[:12]
    candidate, driver, snapshot = f"koliz-candidate-{tag}", f"koliz-driver-{tag}", f"koliz-snapshot:{tag}"
    if task["mode"] == "cli":
        port, command = CLI_PORT, ["python3", "/koliz/bridge.py"]
    else:
        port, command = task["port"], ["sh", "-c", task["serve"]]
    limit = task["start_timeout"] + task["test_timeout"]
    try:
        # The commit goes into a throwaway image, because files can't be copied into a read-only container.
        docker("create", "--name", candidate, "--network", "none", "--entrypoint", "true", task["image"])
        copy_commit(project, commit, candidate)
        docker("commit", candidate, snapshot, timeout=600)
        docker("rm", "--force", "--volumes", candidate)
        docker("run", "--detach", "--name", candidate, "--network", "none", "--init", *LIMITS, *SCRATCH,
               "--mount", f"type=bind,src={RUNTIME / 'bridge.py'},dst=/koliz/bridge.py,readonly",
               "--entrypoint", "sh", snapshot, "-c", START, str(limit + 60), *command)
        try:
            ran = docker("run", "--name", driver, "--network", f"container:{candidate}", "--init", "--read-only",
                         "--tmpfs", "/tmp", *LIMITS,  # nosec B108 - a path inside the container
                         "--user", f"{os.getuid()}:{os.getgid()}",
                         "--env", f"KOLIZ_TARGET=http://127.0.0.1:{port}",
                         "--env", "NO_PROXY=127.0.0.1", "--env", "no_proxy=127.0.0.1",
                         "--env", "PYTHONPATH=/koliz", "--env", "PYTHONDONTWRITEBYTECODE=1",
                         "--mount", f"type=bind,src={RUNTIME},dst=/koliz,readonly",
                         "--mount", f"type=bind,src={tests_dir},dst=/tests,readonly",
                         "--mount", f"type=bind,src={out},dst=/out",
                         "--entrypoint", "python3", task["driver_image"],
                         "/koliz/driver.py", "/tests", "/out/result.json", str(task["start_timeout"]),
                         timeout=limit, check=False)
        except subprocess.TimeoutExpired:
            # A candidate that hangs is a failing candidate, not a judge error.
            return {"ready": True, "errors": [], "tests": {}}
        if ran.returncode == 0:
            return json.loads(result_file.read_text(encoding="utf-8"))
        # A candidate that exits at once takes the shared network with it, so the tests cannot start.
        if not is_running(candidate):
            return {"ready": False, "errors": [], "tests": {}}
        if ran.returncode in (125, 126, 127):  # docker could not start the tests
            raise JudgeError(f"the test container did not start: {ran.stderr.decode(errors='replace').strip()}")
        # The tests ran on the base commit, so a crash here (such as out of memory) is the candidate's doing.
        return {"ready": True, "errors": [], "tests": {}}
    finally:
        try:
            for name, log in ((candidate, "candidate.log"), (driver, "tests.log")):
                shown = docker("logs", name, check=False)
                (logs / log).write_bytes(shown.stdout + shown.stderr)
        except (OSError, JudgeError, subprocess.TimeoutExpired) as exc:
            print(f"judge: could not save the logs: {exc}", file=sys.stderr)
        finally:
            docker("rm", "--force", "--volumes", driver, candidate, check=False)
            docker("image", "rm", "--force", snapshot, check=False)


def copy_commit(project: Path, commit: str, container: str) -> None:
    """Stream the commit's exact files into the container. Nothing from it is written to the host."""
    objects = git(project, "rev-parse", "--path-format=absolute", "--git-path", "objects")
    object_format = git(project, "rev-parse", "--show-object-format")
    with tempfile.TemporaryDirectory() as temp:
        # The candidate's .gitattributes could hide or rewrite files, or run a filter set up on this host. This
        # empty repository borrows the objects, and its info/attributes override what the commit says.
        git(project, "init", "-q", "--bare", f"--object-format={object_format}", temp)
        (Path(temp) / "objects/info/alternates").write_text(objects + "\n", encoding="utf-8")
        (Path(temp) / "info").mkdir(exist_ok=True)
        (Path(temp) / "info/attributes").write_text(
            "* -export-ignore -export-subst -filter -text -ident -working-tree-encoding\n", encoding="utf-8")
        archive = subprocess.Popen(["git", f"--git-dir={temp}", "archive", "--format=tar", "--prefix=src/", commit],
                                   stdout=subprocess.PIPE)
        try:
            docker("cp", "-", f"{container}:/", stdin=archive.stdout)
        finally:
            assert archive.stdout
            archive.stdout.close()
            code = archive.wait()
    if code != 0:
        raise JudgeError(f"git archive failed for {commit}")


def is_running(container: str) -> bool:
    return docker("inspect", "--format", "{{.State.Running}}", container).stdout.strip() == b"true"


def score(task: dict, report: dict) -> dict[str, str]:
    """``pass`` for a requirement only when it has tests and all of them passed."""
    if report["errors"]:
        raise JudgeError("the tests could not be loaded:\n" + "\n".join(report["errors"]))
    by_requirement: dict[str, list[bool]] = {name: [] for name in task["requirements"]}
    for test_id, entry in report["tests"].items():
        if entry["requirement"] not in by_requirement:
            raise JudgeError(f"{test_id} names a requirement that task.json does not list")
        by_requirement[entry["requirement"]].append(entry["passed"])
    return {name: "pass" if report["ready"] and passed and all(passed) else "fail"
            for name, passed in by_requirement.items()}


# ---- Commands


def cmd_init(args: argparse.Namespace) -> int:
    args.task_dir.mkdir(mode=0o700, parents=True, exist_ok=False)
    check_location(args.task_dir)
    canary = f"koliz-canary-{uuid.uuid4().hex}"
    (args.task_dir / "tests").mkdir()
    save_json(args.task_dir / "task.json", {
        "base": "FULL_SHA_THE_CODER_STARTS_FROM", "canary": canary, "mode": "cli",
        "image": "python:3.13-slim", "driver_image": "python:3.13-slim",
        "start_timeout": 30, "test_timeout": 300, "requirements": {"R1": "new", "R2": "regression"},
    })
    (args.task_dir / "spec.md").write_text("# Requirements\n\n- **R1:** \n- **R2:** \n", encoding="utf-8")
    print(f"Created {args.task_dir}. Put this comment in every test file:\n# {canary}")
    return 0


def cmd_freeze(args: argparse.Namespace) -> int:
    task = load_task(args.task_dir)
    if load_attempts(args.task_dir):
        raise JudgeError("this task already has judged attempts; make a new task instead of changing its tests")
    check_canary(args.task_dir, task["canary"])
    before = digest(args.task_dir)
    base = resolve_commit(args.project, task["base"])
    if base != task["base"]:
        raise JudgeError(f"task.json: base must be the full commit id: {base}")
    report = execute(task, args.task_dir / "tests", args.project, base, args.task_dir / "logs" / "base")
    score(task, report)
    if not report["ready"] and not args.no_base_server:
        raise JudgeError("nothing answered on the base commit; check serve and port in task.json, or pass "
                         "--no-base-server if the base really has no server yet")
    problems = []
    covered = {entry["requirement"] for entry in report["tests"].values()}
    if not report["tests"]:
        raise JudgeError("no test ran against the base commit; see logs/base")
    for name in task["requirements"]:
        if name not in covered:
            problems.append(f"{name} has no test")
    for test_id, entry in report["tests"].items():
        kind = task["requirements"][entry["requirement"]]
        if kind == "new" and entry["passed"]:
            problems.append(f"{test_id} already passes on the base commit, so it does not test new behaviour")
        if kind == "regression" and not entry["passed"]:
            problems.append(f"{test_id} fails on the base commit, so it is not a regression test")
    if problems:
        print("Not frozen:\n" + "\n".join(f"- {p}" for p in problems), file=sys.stderr)
        return 1
    if digest(args.task_dir) != before:
        raise JudgeError("the task changed while it was being checked; run freeze again")
    save_json(args.task_dir / "frozen.json", {"sha256": before})
    print(f"Frozen {len(report['tests'])} tests for {len(covered)} requirements.")
    unmarked = unmarked_files(args.task_dir, task["canary"])
    if unmarked:
        print(f"Without the marker, so scan cannot find a copy of them: {', '.join(unmarked)}")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    task = load_task(args.task_dir)
    try:
        frozen = json.loads((args.task_dir / "frozen.json").read_text(encoding="utf-8"))["sha256"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise JudgeError("the task is not frozen; run freeze first") from exc
    if digest(args.task_dir) != frozen:
        raise JudgeError("the task changed after it was frozen; restore it, or review it and freeze again")
    commit = resolve_commit(args.project, args.candidate)
    attempts = load_attempts(args.task_dir)
    # Judging a commit again returns the recorded verdict, so a flaky test cannot be retried until it passes.
    verdict = next((a for a in attempts if a["candidate"] == commit), None)
    if verdict is None:
        if len(attempts) >= MAX_ATTEMPTS:
            raise JudgeError(f"all {MAX_ATTEMPTS} attempts are used; a person has to decide what happens next")
        if git(args.project, "merge-base", task["base"], commit) != task["base"]:
            raise JudgeError("the candidate is not built on the task's base commit")
        number = len(attempts) + 1
        report = execute(task, args.task_dir / "tests", args.project, commit, args.task_dir / "logs" / f"attempt-{number}")
        requirements = score(task, report)
        verdict = {"candidate": commit, "attempt": number, "max_attempts": MAX_ATTEMPTS,
                   "started": report["ready"], "requirements": requirements,
                   "accepted": all(r == "pass" for r in requirements.values())}
        save_json(args.task_dir / "attempts.json", [*attempts, verdict])
        print(f"Logs (never show these to the coder): {args.task_dir / 'logs' / f'attempt-{number}'}", file=sys.stderr)
    print(json.dumps(verdict, indent=2))
    return 0 if verdict["accepted"] else 1


def stream_contains(stream: Any, needle: bytes) -> bool:
    tail = b""
    while chunk := stream.read(1 << 20):
        if needle in tail + chunk:
            return True
        tail = chunk[-len(needle):]
    return False


def cmd_scan(args: argparse.Namespace) -> int:
    canary = load_task(args.task_dir)["canary"]
    found = []
    # Every object in the repository, reachable or not: all branches, tags, stashes and dropped commits.
    objects = subprocess.Popen(["git", "-C", str(args.project), "cat-file", "--batch-all-objects", "--batch",
                                "--unordered"], stdout=subprocess.PIPE)
    assert objects.stdout
    if stream_contains(objects.stdout, canary.encode()):
        found.append(f"git objects of {args.project}")
        objects.kill()
        objects.communicate()
    else:
        objects.stdout.close()
        if objects.wait() != 0:
            raise JudgeError("could not read the repository's objects")
    searched = ["git objects"]
    # File names only: the marker itself would otherwise be copied into whatever shows this output.
    listed = subprocess.run(["grep", "-rlF", "--", canary, str(args.project)], capture_output=True, text=True, check=False)
    if listed.returncode > 1:
        raise JudgeError(f"could not search {args.project}: {listed.stderr.strip()}")
    found += listed.stdout.splitlines()
    searched.append("working files")
    if args.volume:
        # A mistyped name would otherwise create an empty volume and report it clean.
        docker("volume", "inspect", args.volume)
        inside = docker("run", "--rm", "--network", "none", "--mount", f"type=volume,src={args.volume},dst=/scan,readonly",
                        "--entrypoint", "grep", "python:3.13-slim", "-rlF", "--", canary, "/scan", check=False)
        if inside.returncode > 1:
            raise JudgeError(f"could not search the volume: {inside.stderr.decode(errors='replace').strip()}")
        found += [f"volume {args.volume}: {line}" for line in inside.stdout.decode(errors="replace").splitlines()]
        searched.append(f"volume {args.volume}")
    if found:
        print("The tests' marker was found, so the coder may have seen them:\n" + "\n".join(found))
        return 1
    print(f"Marker not found in: {', '.join(searched)}.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    for name, handler in (("init", cmd_init), ("freeze", cmd_freeze), ("run", cmd_run), ("scan", cmd_scan)):
        sub = commands.add_parser(name)
        sub.set_defaults(handler=handler)
        sub.add_argument("task_dir", type=lambda p: Path(p).expanduser().resolve())
        if name != "init":
            sub.add_argument("--project", type=lambda p: Path(p).expanduser().resolve(), required=True)
        if name == "freeze":
            sub.add_argument("--no-base-server", action="store_true", help="the base commit has no server to start")
        if name == "run":
            sub.add_argument("--candidate", required=True, help="branch or commit, such as sandbox/main")
        if name == "scan":
            sub.add_argument("--volume", help="the sandbox's home volume (docker volume ls | grep agent-home)")
    args = parser.parse_args(argv)
    os.umask(0o077)
    try:
        if args.command == "init":
            return args.handler(args)
        check_location(args.task_dir)
        with locked(args.task_dir):
            return args.handler(args)
    except JudgeError as exc:
        print(f"judge: {exc}", file=sys.stderr)
    except FileExistsError as exc:
        print(f"judge: already exists: {exc.filename}", file=sys.stderr)
    except subprocess.TimeoutExpired as exc:
        print(f"judge: timed out: docker {exc.cmd[1]}", file=sys.stderr)
    except Exception as exc:  # exit code 1 means rejected, so a crash must not end with it
        print(f"judge: internal error: {type(exc).__name__}: {exc}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(2))  # unwind, so that the containers are removed
    sys.exit(main())
