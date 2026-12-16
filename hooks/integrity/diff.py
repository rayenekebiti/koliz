"""Whole-diff integrity check."""
from __future__ import annotations
import os
from .common import (
    TestIntegrityError,
    _make_finding,
    _norm_rel,
    is_test_config_file,
    is_test_file,
)
from .pyanalysis import (
    analyze_python_test_diff,
)
from .multilang import (
    analyze_multilang_test_diff,
)
from .gaming import (
    analyze_ci_masking,
    analyze_coverage_thresholds,
    analyze_source_gaming,
    is_ci_file,
    is_coverage_config,
    is_snapshot_file,
)
from .policy import POLICY_PATH, apply_policy, load_policy
from .store import (
    _git_root,
    _git_show_optional,
    active_overrides,
    resolve_base_sha,
)


def check_diff(
    root: str,
    base_sha: str | None = None,
    *,
    include_overrides: bool = True,
) -> dict:
    """Inspect committed, staged, unstaged, and untracked changes against ``base_sha``."""
    import subprocess

    try:
        git_root = _git_root(root)
        resolved_base = resolve_base_sha(git_root, base_sha)
    except TestIntegrityError as exc:
        err = _make_finding("", 0, "git_error", str(exc), overridable=False)
        return {
            "ok": False,
            "root": os.path.abspath(root),
            "base_sha": base_sha,
            "findings": [err],
            "blocking_findings": [err],
            "overridden_findings": [],
            "active_overrides": [],
            "error": str(exc),
        }

    try:
        diff_raw = subprocess.run(
            ["git", "-C", git_root, "diff", "--name-status", "-z", "--no-renames", resolved_base],
            check=True,
            capture_output=True,
        ).stdout
        untracked_raw = subprocess.run(
            ["git", "-C", git_root, "ls-files", "-z", "--others", "--exclude-standard"],
            check=True,
            capture_output=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError) as exc:
        detail = getattr(exc, "stderr", b"")
        if isinstance(detail, bytes):
            detail = detail.decode("utf-8", errors="replace")
        msg = f"git diff failed: {detail.strip() or exc}"
        err = _make_finding("", 0, "git_error", msg, overridable=False)
        return {
            "ok": False,
            "root": git_root,
            "base_sha": resolved_base,
            "findings": [err],
            "blocking_findings": [err],
            "overridden_findings": [],
            "active_overrides": [],
            "error": msg,
        }

    changed: dict[str, str] = {}
    tokens = [t.decode("utf-8", errors="surrogateescape") for t in diff_raw.split(b"\0") if t]
    i = 0
    while i + 1 < len(tokens):
        status = tokens[i][0]
        rel = _norm_rel(tokens[i + 1])
        changed[rel] = status
        i += 2

    for raw_u in untracked_raw.split(b"\0"):
        if raw_u:
            rel = _norm_rel(raw_u.decode("utf-8", errors="surrogateescape"))
            changed.setdefault(rel, "A")

    findings: list[dict] = []
    for rel in sorted(changed):
        if not (is_test_file(rel) or is_test_config_file(rel)):
            continue
        status = changed[rel]
        before_src = "" if status == "A" else _git_show_optional(git_root, resolved_base, rel)
        full_path = os.path.join(git_root, rel)
        if status == "D" or not os.path.isfile(full_path):
            after_src = ""
        else:
            try:
                with open(full_path, encoding="utf-8", errors="replace") as f:
                    after_src = f.read()
            except OSError as exc:
                findings.append(
                    _make_finding(rel, 0, "unreadable_file", f"Cannot read modified test file: {exc}", overridable=False)
                )
                continue

        if is_test_config_file(rel):
            file_findings = analyze_multilang_test_diff(before_src, after_src, rel)
        elif rel.endswith(".py"):
            file_findings = analyze_python_test_diff(before_src, after_src, rel)
        else:
            file_findings = analyze_multilang_test_diff(before_src, after_src, rel)

        if status == "D" and not file_findings:
            file_findings.append(
                _make_finding(rel, 1, "deleted_test_file", f"Test or config file '{rel}' was deleted")
            )
        findings.extend(file_findings)

    for rel in sorted(changed):
        status = changed[rel]
        if rel == POLICY_PATH:
            findings.append(
                _make_finding(rel, 0, "policy_tampering", "the test-integrity policy file was changed; a human must approve it")
            )
            continue
        if is_test_file(rel) or is_test_config_file(rel):
            continue
        if is_snapshot_file(rel):
            findings.append(_make_finding(rel, 0, "snapshot_update", f"snapshot/golden file '{rel}' was changed; confirm the new output is intended"))
            continue
        if status == "D" or not os.path.isfile(os.path.join(git_root, rel)):
            continue
        checks = []
        if is_coverage_config(rel):
            checks.append(analyze_coverage_thresholds)
        if is_ci_file(rel):
            checks.append(analyze_ci_masking)
        checks.append(analyze_source_gaming)
        before_src = "" if status == "A" else _git_show_optional(git_root, resolved_base, rel)
        try:
            with open(os.path.join(git_root, rel), encoding="utf-8", errors="replace") as f:
                after_src = f.read()
        except OSError:
            continue
        for check in checks:
            findings.extend(check(before_src, after_src, rel))

    findings = apply_policy(findings, load_policy(git_root, base_sha=resolved_base))

    overrides: list[dict] = []
    error: str | None = None
    if include_overrides:
        try:
            overrides = active_overrides(git_root, base_sha=resolved_base)
        except TestIntegrityError as exc:
            error = str(exc)
            findings.append(_make_finding("", 0, "override_corrupt", error, overridable=False))

    covered_files: set[str] = set()
    for ov in overrides:
        covered_files.update(_norm_rel(f) for f in ov.get("files", []) if isinstance(f, str))

    blocking: list[dict] = []
    overridden: list[dict] = []
    warnings: list[dict] = []
    for item in findings:
        if item.get("overridable", True) and item.get("file") in covered_files:
            overridden.append(item)
        elif item.get("severity", "error") == "warning":
            warnings.append(item)
        else:
            blocking.append(item)

    return {
        "ok": len(blocking) == 0 and error is None,
        "root": git_root,
        "base_sha": resolved_base,
        "findings": findings,
        "blocking_findings": blocking,
        "overridden_findings": overridden,
        "warnings": warnings,
        "active_overrides": overrides,
        "error": error,
    }
