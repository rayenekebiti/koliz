"""What acceptance tests import to reach the candidate, which runs in another container.

``run(["python3", "app.py", "--help"])`` runs a command there (``cli`` tasks).
``URL`` is the candidate's base address (``http`` tasks); use ``urllib.request`` with a timeout.
"""
from __future__ import annotations

import json
import os
import urllib.request
from typing import NamedTuple

URL = os.environ.get("KOLIZ_TARGET", "")


class Result(NamedTuple):
    exit: int | None  # None: the command timed out
    stdout: str
    stderr: str


def run(argv: list[str], stdin: str = "", timeout: float = 20) -> Result:
    body = json.dumps({"argv": argv, "stdin": stdin, "timeout": timeout}).encode()
    request = urllib.request.Request(URL, data=body, method="POST")
    with urllib.request.urlopen(request, timeout=timeout + 10) as reply:  # nosec B310 - judge sets URL
        data = json.loads(reply.read())
    return Result(data["exit"], data["stdout"], data["stderr"])
