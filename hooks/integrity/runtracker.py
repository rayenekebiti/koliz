"""Remember the last real test run of a session and notice when code changed afterwards.

Advisory only: it never blocks. ``PostToolUse`` records genuine, unfiltered test runs; ``Stop`` asks
:func:`stale_reason` whether the code in the working tree has been tested since it last changed.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex

from .common import has_test_files, is_test_config_file, is_test_file
from .commands import (
    _detect_runner,
    _split_shell_subcommands,
    _unwrap_command,
    parse_test_output,
    validate_test_command,
)
from .store import _atomic_write_json, _git, _git_root, override_dir

_NOT_RUNNERS = {"unknown", "other", "python", "synthetic", "npm", "bun"}


def _runs_dir() -> str:
    return os.path.join(override_dir(), "test-runs")


def _run_path(session_id: str, git_root: str) -> str:
    key = hashlib.sha256(f"{session_id}\0{git_root}".encode("utf-8", "surrogateescape")).hexdigest()[:20]
    return os.path.join(_runs_dir(), key + ".json")


def fingerprint(root: str) -> str:
    """Hash of HEAD plus every uncommitted change, including untracked files."""
    git_root = _git_root(root)
    digest = hashlib.sha256()
    digest.update(_git(git_root, "rev-parse", "HEAD", check=False).stdout.encode())
    digest.update(_git(git_root, "diff", "HEAD", check=False).stdout.encode("utf-8", "surrogateescape"))
    untracked = _git(git_root, "ls-files", "--others", "--exclude-standard", check=False).stdout.splitlines()
    for rel in sorted(untracked):
        digest.update(rel.encode("utf-8", "surrogateescape"))
        try:
            with open(os.path.join(git_root, rel), "rb") as handle:
                digest.update(handle.read(1_000_000))
        except OSError:
            pass
    return digest.hexdigest()


def _subcommands(command: str) -> list[list[str]]:
    try:
        return _split_shell_subcommands(command)
    except Exception:
        try:
            return [shlex.split(command)]
        except ValueError:
            return []


def record_test_run(session_id: str, root: str, command: str, output: str) -> dict | None:
    """Record a genuine test run. Returns the stored record, or ``None`` if the command wasn't one."""
    git_root = _git_root(root)
    if not has_test_files(git_root):
        return None
    for sub in _subcommands(command):
        runner = _detect_runner(_unwrap_command(sub))
        if runner in _NOT_RUNNERS:
            continue
        if not validate_test_command(sub, git_root).get("ok"):
            continue
        summary = parse_test_output(sub, output, git_root)
        record = {
            "fingerprint": fingerprint(git_root),
            "command": " ".join(sub)[:300],
            "runner": summary.get("runner"),
            "ran": summary.get("ran", 0),
            "failed": summary.get("failed", 0),
            "scoped": bool(summary.get("scoped")),
            "ok": bool(summary.get("ok")) and not summary.get("failed") and not summary.get("empty_run"),
        }
        _atomic_write_json(_run_path(session_id, git_root), record)
        return record
    return None


def load_last_run(session_id: str, root: str) -> dict | None:
    try:
        with open(_run_path(session_id, _git_root(root)), encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


_CODE_RE = re.compile(r"\.(py|js|jsx|ts|tsx|mjs|cjs|go|rs|java|kt|rb|php|c|cc|cpp|h|hpp|cs|swift)$")


def changed_code_files(root: str, base_sha: str | None) -> list[str]:
    """Non-test source files changed since ``base_sha`` (or uncommitted, without a base)."""
    git_root = _git_root(root)
    args = ["diff", "--name-only", base_sha] if base_sha else ["diff", "--name-only", "HEAD"]
    names = set(_git(git_root, *args, check=False).stdout.splitlines())
    names.update(_git(git_root, "ls-files", "--others", "--exclude-standard", check=False).stdout.splitlines())
    return sorted(n for n in names if _CODE_RE.search(n) and not is_test_file(n) and not is_test_config_file(n))


def stale_reason(session_id: str, root: str, base_sha: str | None) -> str | None:
    """Explain why the current code counts as untested, or ``None`` if there is nothing to say."""
    git_root = _git_root(root)
    if not has_test_files(git_root):
        return None
    code = changed_code_files(git_root, base_sha)
    if not code:
        return None
    last = load_last_run(session_id, git_root)
    shown = ", ".join(code[:3]) + (" ..." if len(code) > 3 else "")
    if last is None:
        return f"source changed ({shown}) and no test run was recorded this session"
    if last.get("fingerprint") != fingerprint(git_root):
        return f"source changed ({shown}) after the last recorded test run"
    if not last.get("ok"):
        return f"the last recorded test run did not pass: {last.get('command')}"
    if last.get("scoped"):
        return f"the last passing run was scoped to a subset of tests: {last.get('command')}"
    return None
