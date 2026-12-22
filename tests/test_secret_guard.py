"""The secret guard, run as Claude Code runs it: a live key in a tool call is refused and never repeated."""
import json
from pathlib import Path
import subprocess
import sys
import unittest

HOOK = Path(__file__).resolve().parents[1] / "hooks" / "secret_guard.py"
# Joined here, so that this file holds nothing that looks like a key.
KEYS = {
    "Stripe": "sk_" + "live_" + "a1B2" * 4, "AWS": "AK" + "IA" + "ABCD1234" * 2, "GitHub": "gh" + "p_" + "a1B2" * 9,
    "fine-grained GitHub": "github" + "_pat_" + "a1B2" * 11, "Slack": "xox" + "b-" + "1234567890-" * 2 + "abc",
    "Anthropic": "sk-" + "ant-" + "a1B2" * 9, "private key": "-----BEGIN " + "RSA PRIVATE KEY-----",
    "encrypted private key": "-----BEGIN " + "ENCRYPTED PRIVATE KEY-----",
}


def run(payload):
    raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    return subprocess.run([sys.executable, "-I", str(HOOK)], input=raw, capture_output=True, timeout=30, check=False)


def decision(tool_input):
    done = run({"tool_name": "Write", "tool_input": tool_input})
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)["hookSpecificOutput"] if done.stdout else None


class SecretGuardTest(unittest.TestCase):
    def test_each_kind_of_key_is_refused_wherever_it_stands_and_not_repeated(self):
        for kind, key in KEYS.items():
            for text in (key, f"KEY={key}", f'k = "{key}"', f"a = 1\n{key}\n", f"\t{key}", f"\r\n{key}", f"é{chr(0x2028)}{key}", f"é{key}é", f"的{key}的",
                         f"\x1b[31m{key}\x1b[0m"):
                with self.subTest(kind=kind, text=text.replace(key, "KEY")):
                    out = decision({"content": text})
                    self.assertIsNotNone(out)
                    self.assertEqual(out["permissionDecision"], "deny")
                    self.assertNotIn(key, json.dumps(out))

    def test_a_key_deep_in_the_input_or_in_a_name_is_found(self):
        for tool_input in ({"edits": [{"new_string": "x"}, {"new_string": KEYS["AWS"]}]}, {KEYS["GitHub"]: 1}, [KEYS["Slack"]]):
            with self.subTest(shape=type(tool_input).__name__):
                self.assertIsNotNone(decision(tool_input))

    def test_harmless_text_passes(self):
        for text in ("sk_" + "test_" + "a1B2" * 4, "pk_" + "live_" + "a1B2" * 4, "os.environ['STRIPE_KEY']", "AK" + "IA too short",
                     "-----BEGIN " + "PUBLIC KEY-----", "task-list-of-things", ""):
            with self.subTest(text=text):
                self.assertIsNone(decision({"content": text}))

    def test_input_without_a_tool_call_neither_blocks_nor_crashes(self):
        for payload in (b"", b"not json", b"\xff", [], "text", {}, {"tool_input": None}, {"tool_input": 3}):
            with self.subTest(payload=payload):
                done = run(payload)
                self.assertEqual((done.returncode, done.stdout, done.stderr), (0, b"", b""))


if __name__ == "__main__":
    unittest.main()
