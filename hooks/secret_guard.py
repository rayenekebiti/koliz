#!/usr/bin/env python3
"""PreToolUse hook: block tool calls that carry a live secret.

Matches high-confidence secret formats only (live payment keys, cloud and VCS tokens, private key
blocks). Test-mode and publishable keys pass. The secret itself is never echoed back.

Register it for ``Bash|Edit|MultiEdit|Write|NotebookEdit|mcp__.*`` (see the README).
"""
import json
import re
import sys

PATTERNS = {
    "a live Stripe secret key": re.compile(r"\b(?:sk|rk)_live_[0-9A-Za-z]{10,}"),
    "an AWS access key id": re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    "a GitHub token": re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[0-9A-Za-z]{30,}\b|\bgithub_pat_[0-9A-Za-z_]{40,}"),
    "a Slack token": re.compile(r"\bxox[abprs]-[0-9A-Za-z-]{20,}"),
    "an Anthropic or OpenAI API key": re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_-]{32,}"),
    "a private key": re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP |ENCRYPTED )?PRIVATE KEY"),
}


def texts(value):
    """Every string in the input. Not its JSON form: there a line break is "\\n", which hides a key at a line's start."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.items():
            yield from texts(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from texts(item)


def find_secret(tool_input):
    blob = "\n".join(texts(tool_input))
    for label, pattern in PATTERNS.items():
        if pattern.search(blob):
            return label
    return None


def main():
    try:
        event = json.loads(sys.stdin.buffer.read().decode("utf-8", "replace"))
    except Exception:
        return 0
    label = find_secret(event.get("tool_input")) if isinstance(event, dict) else None
    if label:
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": f"Blocked: this call contains {label}. Read secrets from environment "
                                        "variables by name; never write, print or send their values.",
        }}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
