#!/usr/bin/env python3
"""Runs inside the candidate container in ``cli`` mode: turns an HTTP request into one command run.

The tests live in another container, so this is how they reach a command-line program. It holds no
secrets and no expected results. Request body: ``{"argv": [...], "stdin": str, "timeout": seconds}``.
Reply: ``{"exit": int | null, "stdout": str, "stderr": str}``; ``exit`` is null after a timeout.
"""
from __future__ import annotations

import http.server
import json
import os
import signal
import subprocess
import tempfile

PORT = 8765
MAX_OUTPUT = 1_000_000


def run_command(argv: list[str], stdin: str, timeout: float) -> dict:
    # Output goes to files, so a flood cannot fill memory here and a leftover child cannot block a pipe.
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err, tempfile.TemporaryFile() as given:
        given.write(stdin.encode("utf-8", "surrogateescape"))
        given.seek(0)
        code: int | None
        try:
            proc = subprocess.Popen(argv, stdin=given, stdout=out, stderr=err, start_new_session=True)
        except (OSError, ValueError) as exc:
            return {"exit": 127, "stdout": "", "stderr": f"cannot run: {exc}"}
        try:
            code = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            code = None
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait()
        texts = []
        for stream in (out, err):
            stream.seek(0)
            texts.append(stream.read(MAX_OUTPUT).decode("utf-8", "replace"))
        return {"exit": code, "stdout": texts[0], "stderr": texts[1]}


class Handler(http.server.BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        body = json.dumps(run_command(request["argv"], request["stdin"], request["timeout"])).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        """Keep requests out of the container log."""


if __name__ == "__main__":
    http.server.ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
