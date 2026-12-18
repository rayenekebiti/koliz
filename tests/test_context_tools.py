#!/usr/bin/env python3
"""Tests for Repomix MCP config and Langfuse context/token tracing hooks."""
import importlib.util
import os
import sys
import unittest

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from tests.mocks import MockLangfuseServer  # noqa: E402


def _load_langfuse_trace():
    spec = importlib.util.spec_from_file_location(
        "langfuse_trace",
        os.path.join(REPO, "hooks", "langfuse_trace.py"),
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestContextTools(unittest.TestCase):
    def test_langfuse_send_batch_rejects_non_http_schemes_and_posts_to_http(self):
        langfuse_trace = _load_langfuse_trace()
        batch = {"batch": [{"id": "trace-b310", "type": "trace-create"}]}

        for bad_url in ("file:///etc/passwd", "ftp://example.com", "http://"):
            with self.subTest(bad_url=bad_url):
                with self.assertRaises(ValueError):
                    langfuse_trace.send_batch(batch, "pk-lf-test", "sk-lf-test", bad_url)

        with MockLangfuseServer(status_code=207) as server:
            status = langfuse_trace.send_batch(batch, "pk-lf-test", "sk-lf-test", server.base_url)
            self.assertEqual(status, 207)
            self.assertEqual(len(server.requests), 1)
            req = server.requests[0]
            self.assertEqual(req["method"], "POST")
            self.assertEqual(req["path"], "/api/public/ingestion")
            self.assertEqual(req["json"], batch)
            self.assertTrue(req["headers"]["Authorization"].startswith("Basic "))


if __name__ == "__main__":
    unittest.main()
