#!/usr/bin/env python3
"""Human-facing CLI for the test-integrity engine (``hooks/integrity``).

  check            Diff the project against its base commit and report weakened or gamed tests.
  status           Show the resolved base commit, the policy and active overrides.
  grant-override   Approve an intentional test change (humans only: needs a real terminal).
  revoke-override  Withdraw one override or all of them.
  inspect-command  Show whether a shell command would be allowed by the guard.

Exit codes: 0 ok, 1 blocking findings, 2 usage or environment error.
"""
from __future__ import annotations

import argparse
import json
import os
import shlex
import sys

HOOKS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "hooks")
sys.path.insert(0, os.path.abspath(HOOKS))
import test_integrity as ti  # noqa: E402


def _print_findings(title: str, items: list[dict]) -> None:
    if not items:
        return
    print(title)
    for item in items:
        where = f"{item['file']}:{item['line']}" if item.get("file") else "-"
        print(f"  {where}  [{item.get('rule')}] {item.get('message')}")


def cmd_check(args) -> int:
    report = ti.check_diff(args.project, base_sha=args.base)
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(f"base: {report.get('base_sha')}")
        _print_findings("Blocking:", report["blocking_findings"])
        _print_findings("Warnings:", report.get("warnings", []))
        _print_findings("Overridden:", report["overridden_findings"])
        if report["ok"]:
            print("ok")
        elif report.get("error"):
            print(f"error: {report['error']}", file=sys.stderr)
    if report.get("error") or any(f.get("rule") in {"git_error", "override_corrupt"} for f in report["blocking_findings"]):
        return 2
    return 0 if report["ok"] else 1


def cmd_status(args) -> int:
    try:
        root = ti._git_root(args.project)
        base = ti.resolve_base_sha(root, args.base)
        overrides = ti.active_overrides(root, base_sha=base)
    except ti.TestIntegrityError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    policy = ti.load_policy(root, base_sha=base)
    try:
        report = ti.check_diff(root, base_sha=base)
        summary = {
            "clean": bool(report["ok"]),
            "blocking": len(report["blocking_findings"]),
            "warnings": len(report.get("warnings", [])),
            "overridden": len(report["overridden_findings"]),
        }
    except ti.TestIntegrityError as exc:
        summary = {"clean": False, "error": str(exc)}
    data = {"root": root, "base_sha": base, "policy": policy, "active_overrides": overrides, "summary": summary}
    if args.json:
        print(json.dumps(data, indent=2, sort_keys=True))
    else:
        print(f"root: {root}\nbase: {base}\npolicy default: {policy['default']}")
        for oid in overrides:
            print(f"override {oid['id']}: {', '.join(oid['files'])} until {oid['expires_at']}")
        if not overrides:
            print("no active overrides")
    return 0


def cmd_grant(args) -> int:
    markers = [m for m in ti.AGENT_ENV_MARKERS if os.environ.get(m, "").strip()]
    if markers:
        print(f"error: refusing to grant an override inside an agent session ({', '.join(markers)})", file=sys.stderr)
        return 2
    if not sys.stdin.isatty():
        print("error: grant-override needs an interactive TTY; run it yourself in a terminal", file=sys.stderr)
        return 2
    files = [f.strip() for f in args.files.split(",") if f.strip()]
    try:
        record = ti.grant_override(
            args.project, files, args.reason, base_sha=args.base, plan_path=args.plan or "", ttl_hours=args.ttl_hours
        )
    except ti.TestIntegrityError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(f"Override granted: {record['id']} ({', '.join(record['files'])}) until {record['expires_at']}")
    return 0


def cmd_revoke(args) -> int:
    try:
        count = ti.revoke_override(args.project, args.id, all_overrides=args.all)
    except ti.TestIntegrityError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(f"Revoked {count} override(s)")
    return 0


def cmd_inspect(args) -> int:
    tokens = list(args.command)
    if tokens[:1] == ["--"]:
        tokens = tokens[1:]
    if not tokens or not os.path.isdir(args.project):
        print("error: inspect-command needs a command and an existing project", file=sys.stderr)
        return 2
    command = " ".join(shlex.quote(c) for c in tokens)
    intent = ti.check_command_intent(command, root=args.project) if command else "empty command"
    check = ti.validate_test_command(tokens, args.project) if tokens else {"ok": False, "reason": "empty command"}
    ok = not intent and bool(check.get("ok", True))
    result = {
        "ok": ok,
        "reason": intent or check.get("reason"),
        "runner": check.get("runner"),
        "scoped": bool(check.get("scoped")),
    }
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        print("allowed" if ok else f"blocked: {result['reason']}")
    return 0 if ok else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--project", default=".")
        return p

    p = common(sub.add_parser("check"))
    p.add_argument("--base")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_check)

    p = common(sub.add_parser("status"))
    p.add_argument("--base")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_status)

    p = common(sub.add_parser("grant-override"))
    p.add_argument("--files", required=True, help="comma-separated test files")
    p.add_argument("--reason", required=True)
    p.add_argument("--base")
    p.add_argument("--plan")
    p.add_argument("--ttl-hours", type=int, default=24)
    p.set_defaults(func=cmd_grant)

    p = common(sub.add_parser("revoke-override"))
    p.add_argument("--id")
    p.add_argument("--all", action="store_true")
    p.set_defaults(func=cmd_revoke)

    p = common(sub.add_parser("inspect-command"))
    p.add_argument("--json", action="store_true")
    p.add_argument("command", nargs=argparse.REMAINDER)
    p.set_defaults(func=cmd_inspect)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if getattr(args, "command", None) and args.command[:1] == ["--"]:
        args.command = args.command[1:]
    try:
        return args.func(args)
    except ti.TestIntegrityError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
