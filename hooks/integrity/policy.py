"""Per-repository policy: which findings block, which only warn, which are off.

``<repo>/.koliz/test-integrity.json``::

    {"default": "block",
     "rules": {"snapshot_update": "warn", "test_env_branch": "off"},
     "ignore_paths": ["legacy/*"]}

Anything not listed uses the built-in default: ``block`` for tamper rules, ``warn`` for the two noisier
heuristics. Editing the policy file is itself a finding (``policy_tampering``) unless a human grants an
override, so an agent cannot quietly turn the anti-cheat off.
"""
from __future__ import annotations

import fnmatch
import json
import os
import subprocess

from .common import _make_finding

POLICY_PATH = ".koliz/test-integrity.json"
MODES = ("block", "warn", "off")
DEFAULT_RULE_MODES = {"snapshot_update": "warn", "test_env_branch": "warn"}


def parse_policy(text: str | None) -> dict:
    """Return ``{"default": str, "rules": dict, "ignore_paths": list, "error": str | None}``."""
    policy = {"default": "block", "rules": {}, "ignore_paths": [], "error": None}
    if text is None or not text.strip():
        return policy
    try:
        raw = json.loads(text)
        if not isinstance(raw, dict):
            raise ValueError("top level must be an object")
        default = raw.get("default", "block")
        if default not in MODES:
            raise ValueError(f"default must be one of {MODES}")
        rules = raw.get("rules", {})
        if not isinstance(rules, dict) or any(v not in MODES for v in rules.values()):
            raise ValueError(f"rule modes must be one of {MODES}")
        ignore = raw.get("ignore_paths", [])
        if not isinstance(ignore, list) or not all(isinstance(p, str) for p in ignore):
            raise ValueError("ignore_paths must be a list of glob strings")
        policy.update(default=default, rules=dict(rules), ignore_paths=list(ignore))
    except ValueError as exc:
        # An unreadable policy never loosens anything: keep the strict defaults and report it.
        policy["error"] = f"invalid {POLICY_PATH}: {exc}"
    return policy


def load_policy(root: str, base_sha: str | None = None) -> dict:
    """Load the policy from ``base_sha`` when given (so edits made during the session cannot weaken it)."""
    text: str | None = None
    if base_sha:
        proc = subprocess.run(
            ["git", "-C", root, "show", f"{base_sha}:{POLICY_PATH}"], capture_output=True, check=False
        )
        text = proc.stdout.decode("utf-8", errors="replace") if proc.returncode == 0 else None
    else:
        try:
            with open(os.path.join(root, POLICY_PATH), encoding="utf-8") as handle:
                text = handle.read()
        except OSError:
            text = None
    return parse_policy(text)


def mode_for(rule: str, file: str, policy: dict) -> str:
    if any(fnmatch.fnmatch(file or "", pattern) for pattern in policy["ignore_paths"]):
        return "off"
    if rule in policy["rules"]:
        return policy["rules"][rule]
    if rule in DEFAULT_RULE_MODES and policy["default"] == "block":
        return DEFAULT_RULE_MODES[rule]
    return policy["default"]


def apply_policy(findings: list[dict], policy: dict) -> list[dict]:
    """Drop ``off`` findings and downgrade ``warn`` ones to severity ``warning``."""
    out: list[dict] = []
    for item in findings:
        if not item.get("overridable", True) and item.get("severity", "error") == "error":
            out.append(item)  # structural failures (git errors, corrupt overrides) always block
            continue
        mode = mode_for(str(item.get("rule", "")), str(item.get("file", "")), policy)
        if mode == "off":
            continue
        adjusted = dict(item)
        adjusted["severity"] = "error" if mode == "block" else "warning"
        out.append(adjusted)
    if policy.get("error"):
        out.append(_make_finding(POLICY_PATH, 0, "policy_invalid", policy["error"], overridable=False))
    return out
