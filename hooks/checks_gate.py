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
import shlex
import subprocess
import sys

CONFIG = ".koliz/checks.json"
DEFAULT_TIMEOUT = 300
TAIL_LINES = 25

_PR_RE = re.compile(r"\bgh\b[^;&|\n]*?\bpr\b[^;&|\n]*?\b(?:create|edit|ready)\b"
                    r"|\bgh\b[^;&|\n]*?\bapi\b[^;&|\n]*?\bpulls?\b")
_PUSH_RE = re.compile(r"\bgit\b[^;&|\n]*?\b(?:push|send-pack)\b")
_EXEMPT_BRANCH_RE = re.compile(r"^(?:wip|incomplete)/[\w./-]+$")
_EXEMPT_REF_RE = re.compile(r"^(?:refs/heads/)?(?:wip|incomplete)/[\w./-]+$")
_COMPOUND_RE = re.compile(r"[;&|\n`<>]|\$\(")
_EDIT_TOOLS = {"Edit", "MultiEdit", "Write", "NotebookEdit"}
_READ_ONLY_RE = re.compile(r"^\s*(cat|head|tail|grep|rg|ls|stat|wc|git\s+(diff|show|log|status))\s[^;&|<>`$()]*$")
_WRITING_FLAG_RE = re.compile(r"(?:^|\s)(?:-o\b|--output|--ext-diff|--textconv)")
_BASELINE_REFS = ("origin/HEAD", "origin/main", "origin/master")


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
    # The trusted copy is the one on the remote default branch, so committing a weaker file does not
    # help. Without one (a new repository, or the PR that adds the file) HEAD is the baseline.
    shown = None
    for ref in (*_BASELINE_REFS, "HEAD"):
        candidate = git(root, "show", f"{ref}:{CONFIG}")
        if candidate.returncode == 0:
            shown = candidate
            break
    if shown is None:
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
        return f"{CONFIG} differs from the committed version (the trusted copy is on the remote default branch, else HEAD). Only a human can change it."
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


def _simple_argv(command):
    """argv of a single plain command, or ``None`` for pipelines, lists, substitutions and redirects."""
    if _COMPOUND_RE.search(command):
        return None
    try:
        return shlex.split(command)
    except ValueError:
        return None


def _is_incomplete_draft_create(argv):
    """True only for ``gh pr create`` that is a draft and whose title starts with ``[INCOMPLETE]``."""
    if argv[:3] != ["gh", "pr", "create"]:
        return False
    rest = argv[3:]
    title = None
    for i, tok in enumerate(rest):
        if tok in ("--title", "-t") and i + 1 < len(rest):
            title = rest[i + 1]
        elif tok.startswith("--title="):
            title = tok.split("=", 1)[1]
    return ("--draft" in rest or "-d" in rest) and title is not None and title.startswith("[INCOMPLETE]")


def _is_exempt_push(argv, root):
    """True only for ``git push [-u] [remote [ref]]`` whose destination is a wip/ or incomplete/ branch."""
    if argv[:2] != ["git", "push"]:
        return False
    positional = []
    for tok in argv[2:]:
        if tok in ("-u", "--set-upstream"):
            continue
        if tok.startswith("-"):
            return False
        positional.append(tok)
    if len(positional) > 2:
        return False
    current = git(root, "branch", "--show-current").stdout.strip()
    if len(positional) < 2:
        return bool(_EXEMPT_BRANCH_RE.match(current))
    src, _, dst = positional[1].partition(":")
    if dst:
        return bool(_EXEMPT_REF_RE.match(dst)) and (src == "HEAD" or bool(_EXEMPT_REF_RE.match(src)))
    if src == "HEAD":
        return bool(_EXEMPT_BRANCH_RE.match(current))
    return bool(_EXEMPT_REF_RE.match(src))


def gated_reason(command, root):
    """Why this Bash command needs the checks to pass, or ``None`` when it is not gated or is exempt."""
    argv = _simple_argv(command)
    if _PR_RE.search(command):
        if argv is not None and _is_incomplete_draft_create(argv):
            return None
        return "opening or editing a pull request"
    if _PUSH_RE.search(command):
        if argv is not None and _is_exempt_push(argv, root):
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
    if CONFIG in command.replace("\\", "/").casefold() and (
            not _READ_ONLY_RE.match(command) or _WRITING_FLAG_RE.search(command)):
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
