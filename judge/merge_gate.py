#!/usr/bin/env python3
"""Let only code that the judge accepted onto a branch. Run it on the host, like ``judge.py``.

  protect VAULT --project DIR [--branch main]
                          Install two git hooks in DIR that call this file.

VAULT is the folder that holds the task folders. A commit may go onto the branch if

- its files are exactly those of a commit that the judge accepted (so a merge that adds nothing is fine), and it
  builds on what the branch holds now, so that earlier accepted work is not lost,
- or the remote's copy of the branch already has it, or it only moves the branch back.

The branch cannot be deleted, because renaming another branch to its name deletes it first.

``KOLIZ_UNJUDGED="why"`` lets one command through, for a change that a person checked in another way.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import judge  # noqa: E402

HOOKS = ("reference-transaction", "pre-push")


def git(*args: str) -> str | None:
    """Output of a git command in the current repository, or ``None`` if it fails."""
    done = subprocess.run(["git", *args], capture_output=True, text=True, check=False)
    return done.stdout.strip() if done.returncode == 0 else None


def is_ancestor(commit: str, ref: str) -> bool:
    return git("rev-parse", "-q", "--verify", f"{ref}^{{commit}}") is not None and \
        git("merge-base", "--is-ancestor", commit, ref) is not None


def accepted_trees(vault: Path) -> set[str]:
    """The file trees of all accepted commits. A task whose tests changed after it was frozen does not count."""
    trees = set()
    for attempts in sorted(vault.glob("*/attempts.json")):
        try:
            frozen = json.loads((attempts.parent / "frozen.json").read_text(encoding="utf-8"))["sha256"]
            if judge.digest(attempts.parent) != frozen:
                raise judge.JudgeError("the task changed after it was frozen")
            accepted = [a["candidate"] for a in judge.load_attempts(attempts.parent) if a["accepted"] is True]
        except (judge.JudgeError, OSError, ValueError, KeyError, TypeError) as exc:
            print(f"koliz merge gate: ignoring {attempts.parent.name}: {exc}", file=sys.stderr)
            continue
        trees |= {tree for tree in (git("rev-parse", "-q", "--verify", f"{c}^{{tree}}") for c in accepted) if tree}
    return trees


def refusal(vault: Path, new: str, old: str | None, upstream: str) -> str | None:
    """Why ``new`` may not replace ``old`` as the tip of the branch, or ``None``. ``upstream``: the remote's copy."""
    if not new.strip("0"):
        return "it cannot be deleted or replaced by renaming another branch"
    if old and is_ancestor(new, old):
        return None
    if is_ancestor(new, upstream):
        return None
    if not vault.is_dir():
        return f"the vault {vault} is missing, so no verdict can be read"
    if git("rev-parse", "-q", "--verify", f"{new}^{{tree}}") not in accepted_trees(vault):
        return f"the judge has not accepted the files of {new[:12]}"
    if old and not is_ancestor(old, new):
        return f"{new[:12]} was accepted, but it lacks commits that the branch already has"
    return None


def is_being_packed(ref: str, commit: str) -> bool:
    """``git pack-refs`` and ``git gc`` delete a branch's own file once the shared file holds the same commit."""
    folder = Path(git("rev-parse", "--path-format=absolute", "--git-common-dir") or ".")
    try:
        return (folder / ref).is_file() and f"{commit} {ref}" in (folder / "packed-refs").read_text(encoding="utf-8").splitlines()
    except OSError:
        return False


def lost_branch(lines: list[str]) -> str:
    """How to restore the branch that a refused rename has already removed. Notes each removal for that purpose."""
    note = Path(git("rev-parse", "--path-format=absolute", "--git-common-dir") or ".") / "koliz-removed-branch"
    for old, new, ref in (f for f in map(str.split, lines) if len(f) == 3 and f[2].startswith("refs/heads/")):
        if old.strip("0") and not new.strip("0"):
            note.write_text(f"{ref} {old}", encoding="utf-8")
    if not note.exists():
        return ""
    ref, commit = note.read_text(encoding="utf-8").split()
    return "" if git("rev-parse", "-q", "--verify", ref) else f" If a rename removed {ref}, restore it: git update-ref {ref} {commit}"


def updates(hook: str, lines: list[str], branch: str) -> list[tuple[str, str | None]]:
    """``(new commit, current commit)`` for each change of the protected branch in the hook's input."""
    ref, found = f"refs/heads/{branch}", []
    for line in lines:
        fields = line.split()
        if hook == "pre-push" and len(fields) == 4 and fields[2] == ref:
            new, old = fields[1], fields[3]
        elif hook == "reference-transaction" and len(fields) == 3 and fields[2] == ref:
            new, old = fields[1], git("rev-parse", "-q", "--verify", ref) or ""
        else:
            continue
        if not new.strip("0") and hook == "reference-transaction" and is_being_packed(ref, old):
            continue
        if not new.startswith("ref:"):
            found.append((new, old if old.strip("0") else None))
    return found


def cmd_check(args: argparse.Namespace) -> int:
    # Git calls reference-transaction again after the change ("committed", "aborted"), when it is too late.
    if args.hook == "reference-transaction" and args.rest[:1] != ["prepared"]:
        return 0
    lines = sys.stdin.read().splitlines()
    remote = args.rest[0] if args.hook == "pre-push" and args.rest else git("config", f"branch.{args.branch}.remote") or "origin"
    lost = lost_branch(lines) if args.hook == "reference-transaction" else ""
    upstream = f"refs/remotes/{remote}/{args.branch}"
    for new, old in updates(args.hook, lines, args.branch):
        why = refusal(args.vault, new, old, upstream)
        if why and os.environ.get("KOLIZ_UNJUDGED"):
            print(f"koliz merge gate: NOT JUDGED ({why}). Let through: {os.environ['KOLIZ_UNJUDGED']}", file=sys.stderr)
        elif why:
            print(f"koliz merge gate: {args.branch} stays as it is: {why}. Judge that commit first (judge.py run). If "
                  f"{args.branch} has moved on, merge it into the candidate and judge the result. If a merge left "
                  f"files staged: git reset --merge.{lost}", file=sys.stderr)
            return 1
    return 0


def cmd_protect(args: argparse.Namespace) -> int:
    judge.git(args.project, "check-ref-format", f"refs/heads/{args.branch}")
    if not args.vault.is_dir():
        raise judge.JudgeError(f"{args.vault} is not a directory")
    folder = Path(judge.git(args.project, "rev-parse", "--path-format=absolute", "--git-path", "hooks"))
    common = Path(judge.git(args.project, "rev-parse", "--path-format=absolute", "--git-common-dir"))
    if not folder.resolve().is_relative_to(common.resolve()):
        raise judge.JudgeError(f"core.hooksPath points to {folder}, outside this repository's own hooks. Nothing was changed")
    taken = [name for name in HOOKS if (folder / name).exists() or (folder / name).is_symlink()]
    if taken:
        raise judge.JudgeError(f"{folder} already has: {', '.join(taken)}. Nothing was changed")
    folder.mkdir(parents=True, exist_ok=True)
    for name in HOOKS:
        command = [sys.executable, "-I", str(Path(__file__).resolve()), "check", str(args.vault), "--branch", args.branch, name]
        # If koliz has moved, stay closed for the protected branch, but do not break work on the others.
        (folder / name).write_text(
            f"#!/bin/sh\nif [ ! -f {shlex.quote(command[2])} ]; then\n  grep -q {shlex.quote(f' refs/heads/{args.branch}')} || exit 0\n"
            f'  echo "koliz merge gate: {command[2]} is missing" >&2\n  exit 1\nfi\nexec {shlex.join(command)} "$@"\n', encoding="utf-8")
        (folder / name).chmod(0o755)
    print(f"{args.branch} in {args.project} now takes only code that the judge accepted.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(required=True)
    absolute = lambda p: Path(p).expanduser().resolve()  # noqa: E731
    protect = commands.add_parser("protect")
    protect.set_defaults(handler=cmd_protect)
    protect.add_argument("--project", type=absolute, required=True)
    check = commands.add_parser("check", help="called by the hooks")
    check.set_defaults(handler=cmd_check)
    for sub in (protect, check):
        sub.add_argument("vault", type=absolute)
        sub.add_argument("--branch", default="main")
    check.add_argument("hook", choices=HOOKS)
    check.add_argument("rest", nargs="*")
    args = parser.parse_args(argv)
    try:
        return args.handler(args)
    except judge.JudgeError as exc:
        print(f"koliz merge gate: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
