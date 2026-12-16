#!/usr/bin/env python3
"""PreToolUse hook: no pull request and no push until the repository's required checks pass.

The hook runs the checks itself, so it does not rely on the agent's report or on a recorded exit code.

Required checks live in ``.koliz/checks.json`` at the git root:

    {"timeout_seconds": 300, "checks": [{"name": "lint", "command": "ruff check ."}]}

The hook reads the file from ``HEAD``, so an agent cannot weaken it without committing the change, and
it denies any edit of the file. A repository with no committed ``checks.json`` is not gated.

Gated calls:
- ``gh pr create``, ``gh pr edit``, ``gh pr ready``: allowed without running checks only for a draft
  whose title starts with ``[INCOMPLETE]``.
- ``git push``: allowed without running checks only from a branch named ``wip/*`` or ``incomplete/*``.

Register it for ``Bash|Edit|MultiEdit|Write|NotebookEdit`` (see the README).
"""
import json
import os
import re
import subprocess
import sys

CONFIG = ".koliz/checks.json"
DEFAULT_TIMEOUT = 300
TAIL_LINES = 25

_PR_RE = re.compile(r"\bgh\b[^;&|\n]*?\bpr\b[^;&|\n]*?\b(?:create|edit|ready)\b")
_PUSH_RE = re.compile(r"\bgit\b[^;&|\n]*?\bpush\b")
_INCOMPLETE_TITLE_RE = re.compile(r"""(?:--title|-t)[ =]+['"]?\[INCOMPLETE\]""")
_DRAFT_RE = re.compile(r"(?:^|\s)(?:--draft|-d)(?:\s|$)")
_EXEMPT_BRANCH_RE = re.compile(r"^(?:wip|incomplete)/")
_EDIT_TOOLS = {"Edit", "MultiEdit", "Write", "NotebookEdit"}
_READ_ONLY_RE = re.compile(r"^\s*(cat|less|head|tail|grep|rg|ls|stat|wc|git\s+(diff|show|log|status))\s[^;&|<>`$()]*$")


def deny(reason):
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": reason,
    }}))
    return 0


def git(cwd, *args):
    return subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, timeout=30)


def git_root(cwd):
    try:
        out = git(cwd, "rev-parse", "--show-toplevel")
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() if out.returncode == 0 and out.stdout.strip() else None


def touches_config_path(file_path, cwd):
    expanded = os.path.expanduser(file_path)
    absolute = expanded if os.path.isabs(expanded) else os.path.join(cwd, expanded)
    for cand in (file_path, absolute, os.path.realpath(absolute)):
        if os.path.normpath(cand).replace(os.sep, "/").casefold().endswith(CONFIG):
            return True
    return False


def load_config(root):
    """The committed config, ``None`` when the repository has none, or an error string."""
    shown = git(root, "show", f"HEAD:{CONFIG}")
    if shown.returncode != 0:
        return None
    try:
        data = json.loads(shown.stdout)
        checks = data["checks"]
        timeout = int(data.get("timeout_seconds", DEFAULT_TIMEOUT))
        parsed = [(str(c["name"]), str(c["command"])) for c in checks]
    except (ValueError, KeyError, TypeError):
        return f"{CONFIG} is not valid. Expected {{\"checks\": [{{\"name\": ..., \"command\": ...}}]}}."
    if not parsed or timeout <= 0:
        return f"{CONFIG} lists no checks or has a bad timeout."
    try:
        with open(os.path.join(root, CONFIG), encoding="utf-8") as handle:
            working = handle.read()
    except OSError:
        working = None
    if working != shown.stdout:
        return f"{CONFIG} differs from the committed version. Only a human can change it."
    return {"timeout": timeout, "checks": parsed}


def run_checks(root, config):
    failures = []
    env = {**os.environ, "KOLIZ_CHECKS_GATE_RUNNING": "1"}
    for name, command in config["checks"]:
        try:
            done = subprocess.run(command, shell=True, cwd=root, env=env, capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=config["timeout"])
        except subprocess.TimeoutExpired:
            failures.append(f"- {name}: timed out after {config['timeout']}s ({command})")
            continue
        except OSError as exc:
            failures.append(f"- {name}: could not run ({command}): {exc}")
            continue
        if done.returncode != 0:
            tail = "\n".join((done.stdout + done.stderr).strip().splitlines()[-TAIL_LINES:])
            failures.append(f"- {name}: exit {done.returncode} ({command})\n{tail}")
    return failures


def gated_reason(command, root):
    """Why this Bash command needs the checks to pass, or ``None`` when it is not gated or is exempt."""
    if _PR_RE.search(command):
        if _DRAFT_RE.search(command) and _INCOMPLETE_TITLE_RE.search(command):
            return None
        return "opening or editing a pull request"
    if _PUSH_RE.search(command):
        branch = git(root, "branch", "--show-current").stdout.strip()
        if _EXEMPT_BRANCH_RE.match(branch):
            return None
        return "pushing"
    return None


def main():
    try:
        event = json.loads(sys.stdin.buffer.read().decode("utf-8", "replace"))
    except Exception:
        return 0
    if os.environ.get("KOLIZ_CHECKS_GATE_RUNNING"):
        return 0
    tool = event.get("tool_name")
    tool_input = event.get("tool_input") or {}
    cwd = event.get("cwd") or os.getcwd()
    if not isinstance(cwd, str) or not os.path.isdir(cwd):
        return 0
    root = git_root(cwd)
    if not root:
        return 0

    if tool in _EDIT_TOOLS:
        target = tool_input.get("file_path") or tool_input.get("notebook_path") or ""
        if isinstance(target, str) and touches_config_path(target, cwd):
            return deny(f"Blocked: {CONFIG} can only be changed by a human, not by an agent.")
        return 0
    if tool != "Bash":
        return 0
    command = tool_input.get("command")
    if not isinstance(command, str):
        return 0
    if CONFIG in command.replace("\\", "/").casefold() and not _READ_ONLY_RE.match(command):
        return deny(f"Blocked: {CONFIG} can only be changed by a human, not by an agent.")

    config = load_config(root)
    if config is None:
        return 0
    if isinstance(config, str):
        return deny(f"Blocked: {config}")
    why = gated_reason(command, root)
    if why is None:
        return 0
    failures = run_checks(root, config)
    if not failures:
        return 0
    return deny(
        f"Blocked {why}: {len(failures)} of {len(config['checks'])} required checks failed. Fix the code and "
        "retry. To share unfinished work, push from a wip/ or incomplete/ branch and open a draft PR whose title "
        "starts with [INCOMPLETE].\n" + "\n".join(failures))


if __name__ == "__main__":
    sys.exit(main())
