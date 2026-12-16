"""Shared constants, findings and test-file classification."""
from __future__ import annotations
import os
import re

SKIP_WALK_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        "__pycache__",
        ".venv",
        "venv",
        "env",
        "node_modules",
        ".tox",
        ".nox",
        "build",
        "dist",
        "target",
        ".mypy_cache",
        ".ruff_cache",
        ".pytest_cache",
        ".next",
    }
)


_HEX_ID_RE = re.compile(r"^[0-9a-f]{32}$")


_JS_TS_EXTS: tuple[str, ...] = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts")


_TEST_DIR_NAMES: frozenset[str] = frozenset({"test", "tests", "__tests__", "spec", "e2e"})


_CONFIG_EXACT_NAMES: frozenset[str] = frozenset(
    {
        "pyproject.toml",
        "pytest.ini",
        ".pytest.ini",
        "setup.cfg",
        "tox.ini",
        "conftest.py",
        "package.json",
        "mocha.opts",
    }
)


_CONFIG_PREFIX_RE = re.compile(
    r"^(?:jest|vitest|playwright)\.config\.[^/]+$|^\.mocharc(?:\.[^/]+)?$"
)


_OVERRIDE_CMD_RE = re.compile(r"(?:^|[\s/;|&.])(?:grant[-_]override|revoke[-_]override)\b")


_TOLERANCE_INCREASE_KEYS: frozenset[str] = frozenset({"abs_tol", "rel_tol", "abs", "rel", "delta"})


_BENIGN_MOCK_ROOTS: frozenset[str] = frozenset(
    {
        "os",
        "sys",
        "time",
        "datetime",
        "io",
        "builtins",
        "urllib",
        "http",
        "socket",
        "subprocess",
        "shutil",
        "tempfile",
        "pathlib",
        "logging",
        "uuid",
        "random",
        "json",
        "getpass",
        "platform",
        "importlib",
        "environ",
    }
)


_REPO_SOURCE_GUARD_PATHS: tuple[str, ...] = (
    "hooks/test_integrity.py",
    "hooks/test_integrity_guard.py",
    "tools/test_integrity.py",
    ".koliz/test-integrity.json",
)


class TestIntegrityError(Exception):
    """Fail-closed error raised on invalid git baselines, override state, or paths."""


def _norm_rel(path: str) -> str:
    norm = path.replace("\\", "/").strip()
    while norm.startswith("./"):
        norm = norm[2:]
    return norm.lstrip("/")


def _make_finding(
    file: str,
    line: int,
    rule: str,
    message: str,
    *,
    overridable: bool = True,
    severity: str = "error",
) -> dict[str, object]:
    return {
        "file": file,
        "line": max(0, int(line)),
        "rule": rule,
        "severity": severity,
        "overridable": overridable,
        "message": message,
    }


def is_test_config_file(rel_path: str) -> bool:
    """Return True if ``rel_path`` is a test runner or harness configuration file."""
    norm = _norm_rel(rel_path)
    if not norm:
        return False
    base = norm.rsplit("/", 1)[-1]
    if base in _CONFIG_EXACT_NAMES:
        return True
    return bool(_CONFIG_PREFIX_RE.match(base))


def is_test_file(rel_path: str) -> bool:
    """Return True if ``rel_path`` is a test file in Python, JS/TS, Go, or Rust."""
    norm = _norm_rel(rel_path)
    if not norm or norm in _REPO_SOURCE_GUARD_PATHS or is_test_config_file(norm):
        return False
    parts = [p for p in norm.split("/") if p]
    if any(p in SKIP_WALK_DIRS for p in parts[:-1]):
        return False
    base = parts[-1]
    in_test_dir = any(p.lower() in _TEST_DIR_NAMES for p in parts[:-1])

    if base.endswith(".py"):
        if base == "conftest.py":
            return False
        return (
            base.startswith("test_")
            or base.endswith("_test.py")
            or base == "tests.py"
            or in_test_dir
        )

    for ext in _JS_TS_EXTS:
        if base.endswith(ext):
            if ".config." in base:
                return False
            stem = base[: -len(ext)]
            return stem.endswith(".test") or stem.endswith(".spec") or in_test_dir

    if base.endswith("_test.go"):
        return True

    if base.endswith(".rs"):
        return base.endswith("_test.rs") or in_test_dir

    return False


def has_test_files(root: str) -> bool:
    """Return True if ``root`` contains at least one non-ignored test file."""
    if not root or not os.path.isdir(root):
        return False
    abs_root = os.path.abspath(root)
    for dirpath, dirnames, filenames in os.walk(abs_root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_WALK_DIRS]
        rel_dir = os.path.relpath(dirpath, abs_root)
        for name in filenames:
            rel = name if rel_dir == "." else os.path.join(rel_dir, name)
            if is_test_file(rel):
                return True
    return False


_GO_BAD_FLAGS: frozenset[str] = frozenset({"-run", "--run", "-skip", "--skip", "-short", "--short"})


_SHORT_ARG_FLAGS: frozenset[str] = frozenset({"k", "m", "o", "c", "t", "g", "p", "s", "f"})


def _split_flag_token(tok: str, short_flags: frozenset[str] | None = None) -> tuple[str, str | None]:
    """Normalize `--flag=val`, attached short flags like `-kfoo`, and clustered `-qkfoo` into `(flag, inline_val)`."""
    if tok.startswith("--"):
        if "=" in tok:
            flag, val = tok.split("=", 1)
            return flag, val
        return tok, None
    if tok.startswith("-") and len(tok) > 2:
        if tok in _GO_BAD_FLAGS:
            return tok, None
        if "=" in tok:
            lhs, rhs = tok.split("=", 1)
            if lhs in _GO_BAD_FLAGS:
                return lhs, rhs
        targets = _SHORT_ARG_FLAGS if short_flags is None else short_flags
        m = re.match(r"^-([A-Za-z]+)", tok)
        if m:
            letters = m.group(1)
            for idx, ch in enumerate(letters):
                if ch in targets:
                    rest = tok[1 + idx + 1 :]
                    if not rest:
                        return f"-{ch}", None
                    if rest.startswith("="):
                        return f"-{ch}", rest[1:]
                    return f"-{ch}", rest
        if "=" in tok:
            flag, val = tok.split("=", 1)
            return flag, val
    return tok, None
