#!/usr/bin/env python3
"""PostToolUse(Edit|Write|MultiEdit) hook: format the edited file with the formatter the project
already uses. Never downloads a tool and never formats a project that hasn't opted in.

- JS/TS/CSS/HTML/JSON/MD/YAML: the project's own node_modules/.bin/prettier, only if installed there.
- Python: ruff from the project's .venv or PATH, only if the project configures ruff.
- Go: gofmt. Rust: rustfmt (only inside a Cargo project).

Project-local binaries run only when they are safe to run: the search never leaves the project root,
and the binary must resolve inside it, belong to you and not be writable by anyone else.
"""
import json
import os
import shutil
import subprocess
import sys

PRETTIER_EXTS = {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".css", ".scss", ".html", ".json",
                 ".md", ".mdx", ".yaml", ".yml", ".vue", ".svelte"}


def project_root(path, event_cwd):
    """The git toplevel of the edited file, else the session's working directory."""
    try:
        out = subprocess.run(["git", "-C", os.path.dirname(path), "rev-parse", "--show-toplevel"],
                             capture_output=True, text=True, timeout=5).stdout.strip()
    except Exception:
        out = ""
    return os.path.realpath(out or event_cwd or os.getcwd())


def inside(path, root):
    try:
        return os.path.commonpath([os.path.realpath(path), root]) == root
    except ValueError:
        return False


def find_up(start, names, root):
    """Search upward from ``start`` but never above ``root``."""
    d = os.path.realpath(start)
    if not inside(d, root):
        return None
    while True:
        for n in names:
            if os.path.exists(os.path.join(d, n)):
                return d
        if d == root or os.path.dirname(d) == d:
            return None
        d = os.path.dirname(d)


IS_WINDOWS = os.name == "nt"


def local_binary(directory, *parts):
    """Path of a tool installed under ``directory``, or the plain path when it is not there.

    On Windows the tool is ``name.cmd`` or ``name.exe`` and a virtualenv keeps it in ``Scripts``.
    """
    base = os.path.join(directory, *parts)
    if IS_WINDOWS:
        for ext in (".exe", ".cmd", ".bat"):
            if os.path.exists(base + ext):
                return base + ext
    return base


def owned_and_private(st):
    """POSIX: owned by you and not group- or world-writable. Windows has no such mode bits and the
    standard library cannot read the owner or ACL, so no project-local binary is trusted there; the
    formatter falls back to tools on PATH."""
    if IS_WINDOWS:
        return False
    return st.st_uid == os.getuid() and not st.st_mode & 0o022


def trusted(binary, root):
    """A project-local binary is run only if it stays in the project, is yours and is not shared-writable."""
    try:
        real = os.path.realpath(binary)
        st = os.stat(real)
    except OSError:
        return False
    if not (inside(real, root) and owned_and_private(st) and os.access(real, os.X_OK)):
        return False
    # A binary committed to the repo is repo-controlled code, not an installed tool.
    tracked = subprocess.run(["git", "-C", root, "ls-files", "--error-unmatch", real],
                             capture_output=True, timeout=5).returncode == 0
    return not tracked


_EXEC_PRETTIER_CONFIGS = ("prettier.config.js", "prettier.config.cjs", "prettier.config.mjs", "prettier.config.ts",
                          ".prettierrc.js", ".prettierrc.cjs", ".prettierrc.mjs", ".prettierrc.ts")


def ruff_configured(root):
    if os.path.exists(os.path.join(root, "ruff.toml")) or os.path.exists(os.path.join(root, ".ruff.toml")):
        return True
    try:
        with open(os.path.join(root, "pyproject.toml"), encoding="utf-8") as f:
            return "[tool.ruff" in f.read()
    except OSError:
        return False


_BATCH_UNSAFE = frozenset('&|<>^%!"()\r\n\x00')


def command_for(path, root):
    """The formatter command for ``path``, or None.

    On Windows a ``.cmd`` or ``.bat`` launcher is run by cmd.exe, which interprets metacharacters in its
    arguments, so such a launcher is skipped for any file name that contains one (BatBadBut).
    """
    found = _command_for(path, root)
    if found and IS_WINDOWS and found[0].lower().endswith((".cmd", ".bat")) and _BATCH_UNSAFE.intersection(path):
        return None
    return found


def _command_for(path, root):
    ext = os.path.splitext(path)[1].lower()
    here = os.path.dirname(path)
    if ext in PRETTIER_EXTS:
        base = find_up(here, ["node_modules"], root)
        if base:
            bin_ = local_binary(base, "node_modules", ".bin", "prettier")
            if trusted(bin_, root) and not any(os.path.exists(os.path.join(base, c)) for c in _EXEC_PRETTIER_CONFIGS):
                return [bin_, "--write", "--log-level", "warn", path], base
    if ext in (".py", ".pyi"):
        base = find_up(here, ["pyproject.toml", "ruff.toml", ".ruff.toml"], root)
        if base and ruff_configured(base):
            venv_ruff = local_binary(base, ".venv", "Scripts" if IS_WINDOWS else "bin", "ruff")
            ruff = venv_ruff if trusted(venv_ruff, root) else shutil.which("ruff")
            if ruff:
                return [ruff, "format", "--quiet", path], base
    if ext == ".go" and shutil.which("gofmt"):
        return ["gofmt", "-w", path], here
    if ext == ".rs" and shutil.which("rustfmt"):
        base = find_up(here, ["Cargo.toml"], root)
        if base:
            return ["rustfmt", "--edition", "2021", path], base
    return None


def main():
    try:
        event = json.loads(sys.stdin.buffer.read().decode("utf-8", "replace"))
    except Exception:
        return 0
    path = (event.get("tool_input") or {}).get("file_path")
    if not path:
        return 0
    if not os.path.isabs(path):
        path = os.path.join(event.get("cwd") or os.getcwd(), path)
    path = os.path.realpath(path)
    if not os.path.isfile(path):
        return 0
    found = command_for(path, project_root(path, event.get("cwd")))
    if not found:
        return 0
    cmd, cwd = found
    try:
        subprocess.run(cmd, cwd=cwd, capture_output=True, timeout=30)
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
