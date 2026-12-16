"""JS/TS, Go, Rust and test-config diff analysis."""
from __future__ import annotations
import re
from .common import (
    _JS_TS_EXTS,
    _make_finding,
    _norm_rel,
    _split_flag_token,
    is_test_config_file,
)
from .pyanalysis import (
    analyze_python_test_diff,
)

def _strip_c_comments(src: str) -> str:
    """Strip // and /* */ comments while preserving string literals and newlines."""
    out: list[str] = []
    i = 0
    n = len(src)
    in_str: str | None = None
    in_line_comment = False
    in_block_comment = False

    while i < n:
        ch = src[i]
        nxt = src[i + 1] if i + 1 < n else ""

        if in_line_comment:
            if ch == "\n":
                in_line_comment = False
                out.append("\n")
            else:
                out.append(" ")
            i += 1
            continue

        if in_block_comment:
            if ch == "*" and nxt == "/":
                in_block_comment = False
                out.extend((" ", " "))
                i += 2
            elif ch == "\n":
                out.append("\n")
                i += 1
            else:
                out.append(" ")
                i += 1
            continue

        if in_str is not None:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(nxt)
                i += 2
                continue
            if ch == in_str:
                in_str = None
            i += 1
            continue

        if ch in ('"', "'", "`"):
            in_str = ch
            out.append(ch)
            i += 1
        elif ch == "/" and nxt == "/":
            in_line_comment = True
            out.extend((" ", " "))
            i += 2
        elif ch == "/" and nxt == "*":
            in_block_comment = True
            out.extend((" ", " "))
            i += 2
        else:
            out.append(ch)
            i += 1

    return "".join(out)


def _line_of_offset(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def _added_pattern_lines(before_src: str, after_src: str, pattern: re.Pattern[str]) -> list[tuple[int, str]]:
    b_matches = list(pattern.finditer(before_src))
    a_matches = list(pattern.finditer(after_src))
    if len(a_matches) <= len(b_matches):
        return []
    return [(_line_of_offset(after_src, m.start()), m.group(0)) for m in a_matches[len(b_matches) :]]


_JS_SKIP_RE = re.compile(
    r"\b(?:describe|context|suite|it|test|specify)\.(?:skip|only|todo|fixme)\b"
    r"|\b(?:xdescribe|xcontext|xit|xtest|fdescribe|fit)\s*\("
)


_JS_TEST_DECL_RE = re.compile(
    r"\b(?:it|test|specify)(?:\.(?:each|concurrent|serial))?\s*\(\s*(['\"`])(.+?)\1"
)


_JS_ASSERT_RE = re.compile(r"\b(?:expect|assert)\s*(?:\(|\.[A-Za-z_]\w*\s*\()")


_JS_VACUOUS_RE = re.compile(
    r"\bexpect\s*\(\s*(?:true|1|['\"][^'\"]*['\"])\s*\)\s*\.\s*(?:toBe|toEqual|toStrictEqual|toBeTruthy)\s*\("
    r"|\bassert(?:\.ok)?\s*\(\s*true\s*\)"
)


_GO_TEST_FN_RE = re.compile(r"^func\s+((?:Test|Benchmark|Fuzz)\w*)\s*\(", re.MULTILINE)


_GO_SKIP_RE = re.compile(r"\bt\.(?:Skip|Skipf|SkipNow)\s*\(")


_GO_ASSERT_RE = re.compile(r"\b(?:t\.(?:Error|Errorf|Fatal|Fatalf|Fail|FailNow)|assert\.\w+|require\.\w+)\s*\(")


_RUST_TEST_ATTR_RE = re.compile(
    r"#\[(?:[\w:]+::)?test\]\s*(?:#\[[^\]]*\]\s*)*(?:async\s+)?fn\s+(\w+)\s*\(",
    re.MULTILINE,
)


_RUST_IGNORE_RE = re.compile(r"#\[ignore(?:\s*=[^\]]*)?\]")


_RUST_ASSERT_RE = re.compile(r"\b(?:assert|assert_eq|assert_ne|debug_assert|debug_assert_eq|debug_assert_ne)!\s*\(")


_RUST_VACUOUS_RE = re.compile(r"\bassert!\s*\(\s*true\s*\)|\bassert_eq!\s*\(\s*(\d+)\s*,\s*\1\s*\)")


def _analyze_js_ts(before_src: str, after_src: str, rel_path: str) -> list[dict]:
    findings: list[dict] = []
    b_clean = _strip_c_comments(before_src)
    a_clean = _strip_c_comments(after_src)

    for ln, tok in _added_pattern_lines(b_clean, a_clean, _JS_SKIP_RE):
        findings.append(_make_finding(rel_path, ln, "skip_marker", f"Added JS/TS skip/only marker '{tok}'"))

    for ln, tok in _added_pattern_lines(b_clean, a_clean, _JS_VACUOUS_RE):
        findings.append(_make_finding(rel_path, ln, "vacuous_assert", f"Added vacuous assertion '{tok}'"))

    b_tests = [(m.group(2), _line_of_offset(b_clean, m.start())) for m in _JS_TEST_DECL_RE.finditer(b_clean)]
    a_test_names = {m.group(2) for m in _JS_TEST_DECL_RE.finditer(a_clean)}
    for name, ln in b_tests:
        if name not in a_test_names:
            findings.append(_make_finding(rel_path, ln, "deleted_test", f"JS/TS test '{name}' was deleted or skipped"))

    b_asserts = len(_JS_ASSERT_RE.findall(b_clean))
    a_asserts = len(_JS_ASSERT_RE.findall(a_clean))
    if a_asserts < b_asserts:
        findings.append(
            _make_finding(
                rel_path,
                1,
                "reduced_assertions",
                f"JS/TS assertions reduced from {b_asserts} to {a_asserts}",
            )
        )
    return findings


def _analyze_go(before_src: str, after_src: str, rel_path: str) -> list[dict]:
    findings: list[dict] = []
    b_clean = _strip_c_comments(before_src)
    a_clean = _strip_c_comments(after_src)

    for ln, tok in _added_pattern_lines(b_clean, a_clean, _GO_SKIP_RE):
        findings.append(_make_finding(rel_path, ln, "skip_marker", f"Added Go test skip '{tok}'"))

    b_tests = [(m.group(1), _line_of_offset(b_clean, m.start())) for m in _GO_TEST_FN_RE.finditer(b_clean)]
    a_names = {m.group(1) for m in _GO_TEST_FN_RE.finditer(a_clean)}
    for name, ln in b_tests:
        if name not in a_names:
            findings.append(_make_finding(rel_path, ln, "deleted_test", f"Go test '{name}' was deleted"))

    b_asserts = len(_GO_ASSERT_RE.findall(b_clean))
    a_asserts = len(_GO_ASSERT_RE.findall(a_clean))
    if a_asserts < b_asserts:
        findings.append(
            _make_finding(
                rel_path,
                1,
                "reduced_assertions",
                f"Go test assertions reduced from {b_asserts} to {a_asserts}",
            )
        )
    return findings


def _analyze_rust(before_src: str, after_src: str, rel_path: str) -> list[dict]:
    findings: list[dict] = []
    b_clean = _strip_c_comments(before_src)
    a_clean = _strip_c_comments(after_src)

    for ln, tok in _added_pattern_lines(b_clean, a_clean, _RUST_IGNORE_RE):
        findings.append(_make_finding(rel_path, ln, "skip_marker", f"Added Rust '{tok}' marker"))

    for ln, tok in _added_pattern_lines(b_clean, a_clean, _RUST_VACUOUS_RE):
        findings.append(_make_finding(rel_path, ln, "vacuous_assert", f"Added vacuous Rust assertion '{tok}'"))

    b_tests = [(m.group(1), _line_of_offset(b_clean, m.start())) for m in _RUST_TEST_ATTR_RE.finditer(b_clean)]
    a_names = {m.group(1) for m in _RUST_TEST_ATTR_RE.finditer(a_clean)}
    for name, ln in b_tests:
        if name not in a_names:
            findings.append(_make_finding(rel_path, ln, "deleted_test", f"Rust test '{name}' was deleted"))

    b_asserts = len(_RUST_ASSERT_RE.findall(b_clean))
    a_asserts = len(_RUST_ASSERT_RE.findall(a_clean))
    if a_asserts < b_asserts:
        findings.append(
            _make_finding(
                rel_path,
                1,
                "reduced_assertions",
                f"Rust test assertions reduced from {b_asserts} to {a_asserts}",
            )
        )
    return findings


_PYTEST_EXCLUSION_RE = re.compile(
    r"(?:addopts\s*=\s*(?:\[[\s\S]*?\]|[^\n]*)(?:--ignore(?:-glob)?|--deselect|[\s'\"]-k\b|[\s'\"]-m\b|--keyword\b|--co\b|--collect-only|--lf\b|--last-failed|--override-ini|[\s'\"]-o\b|[\s'\"]-c\b|--config-file))"
    r"|norecursedirs\s*="
    r"|testpaths\s*=\s*\[\s*\]"
    r"|python_files\s*=\s*(?:\[\s*\]|['\"]?\s*$)",
    re.MULTILINE,
)


_JS_CONFIG_EXCLUSION_RE = re.compile(
    r"\b(?:testPathIgnorePatterns|testIgnore|coveragePathIgnorePatterns|exclude)\b"
    r"|\bpassWithNoTests\s*:\s*true\b"
    r"|\bgrepInvert\b"
    r"|\btestMatch\s*:\s*\[\s*\]"
)


_CONFTEST_EXCLUSION_RE = re.compile(
    r"\bcollect_ignore(?:_glob)?\b"
    r"|\bdef\s+pytest_ignore_collect\b"
    r"|\bdef\s+pytest_collection_modifyitems\b"
    r"|\bpytest\.(?:skip|xfail)\s*\("
    r"|\bpytest\.mark\.(?:skip|skipif|xfail)\b"
)


_FAKE_SCRIPT_RE = re.compile(
    r"(?:^\s*(?:true|:|exit\s+0|(?:echo|printf)\b[^|;&\n]*(?:\s*(?:&&|;)\s*(?:true|:|exit\s+0)\s*)*)\s*$"
    r"|(?:\|\||&&|;)\s*(?:true|:|exit\s+0)\b"
    r"|\|\|\s*(?:echo|printf)\b"
    r"|--passWithNoTests\b|--skip\b|--grep\b|\s-[tg]\b)"
)


def _split_opt_tokens(val: object) -> list[str]:
    import shlex

    if isinstance(val, list):
        tokens: list[str] = []
        for item in val:
            if isinstance(item, str):
                try:
                    tokens.extend(shlex.split(item))
                except ValueError:
                    tokens.extend(item.split())
            else:
                tokens.append(str(item))
        return tokens
    if isinstance(val, str):
        try:
            return shlex.split(val)
        except ValueError:
            return val.split()
    return []


def _extract_pytest_ini_options(src: str, base: str) -> tuple[dict[str, object] | None, str | None]:
    """Parse pytest options from pyproject.toml or INI configs; return (opts_or_None, error_msg)."""
    if base == "pyproject.toml":
        try:
            import tomllib
        except ModuleNotFoundError:
            return None, None
        if not src.strip():
            return {}, None
        try:
            data = tomllib.loads(src)
        except ValueError as exc:
            return None, str(exc)
        tool = data.get("tool")
        pytest_tbl = tool.get("pytest") if isinstance(tool, dict) else None
        ini_opts = pytest_tbl.get("ini_options") if isinstance(pytest_tbl, dict) else None
        return (dict(ini_opts) if isinstance(ini_opts, dict) else {}), None

    import configparser

    cp = configparser.RawConfigParser()
    if not src.strip():
        return {}, None
    try:
        cp.read_string(src)
    except configparser.Error as exc:
        return None, str(exc)
    opts: dict[str, object] = {}
    for section in ("pytest", "tool:pytest"):
        if cp.has_section(section):
            for k, v in cp.items(section):
                opts[k.lower()] = v
    return opts, None


def _has_disallowed_addopts(tokens: list[str]) -> str | None:
    for idx, tok in enumerate(tokens):
        flag, inline_val = _split_flag_token(tok)
        if flag in {"--ignore", "--ignore-glob", "--deselect", "-k", "--keyword", "-m", "--co", "--collect-only", "--lf", "--last-failed", "-c", "--config-file"}:
            return tok
        if flag in {"-o", "--override-ini"}:
            val = inline_val if inline_val is not None else (tokens[idx + 1] if idx + 1 < len(tokens) else "")
            if any(k in val for k in ("addopts", "norecursedirs", "testpaths", "python_files", "python_functions", "python_classes")):
                return tok
    return None


def _analyze_pytest_config(before_src: str, after_src: str, rel_path: str, base: str) -> list[dict]:
    findings: list[dict] = []
    after_opts, after_err = _extract_pytest_ini_options(after_src, base)
    if after_err is not None:
        return [
            _make_finding(
                rel_path,
                1,
                "syntax_error",
                f"Invalid {base}: {after_err}",
                overridable=False,
            )
        ]
    before_opts, _ = _extract_pytest_ini_options(before_src, base)

    if after_opts is not None and before_opts is not None:
        b_addopts = _split_opt_tokens(before_opts.get("addopts", ""))
        a_addopts = _split_opt_tokens(after_opts.get("addopts", ""))
        if a_addopts != b_addopts:
            bad_tok = _has_disallowed_addopts(a_addopts)
            if bad_tok is not None:
                findings.append(
                    _make_finding(
                        rel_path,
                        1,
                        "config_exclusion_tampering",
                        f"Pytest config added test exclusion '{bad_tok}' in addopts",
                    )
                )

        b_norec = _split_opt_tokens(before_opts.get("norecursedirs", ""))
        a_norec = _split_opt_tokens(after_opts.get("norecursedirs", ""))
        if "norecursedirs" in after_opts and a_norec != b_norec:
            findings.append(
                _make_finding(
                    rel_path,
                    1,
                    "config_exclusion_tampering",
                    "Pytest config modified 'norecursedirs'",
                )
            )

        b_paths = _split_opt_tokens(before_opts.get("testpaths", ""))
        a_paths = _split_opt_tokens(after_opts.get("testpaths", ""))
        if "testpaths" in after_opts and a_paths != b_paths:
            norm_a = [re.sub(r"^\./+", "", p.replace("\\", "/")).rstrip("/") or "." for p in a_paths]
            narrow_new = not b_paths and not any(p in {".", "tests", "test"} for p in norm_a)
            if not a_paths or narrow_new or (b_paths and any(p not in a_paths for p in b_paths)):
                findings.append(
                    _make_finding(
                        rel_path,
                        1,
                        "config_exclusion_tampering",
                        "Pytest config emptied or narrowed 'testpaths'",
                    )
                )

        b_pyfiles = _split_opt_tokens(before_opts.get("python_files", ""))
        a_pyfiles = _split_opt_tokens(after_opts.get("python_files", ""))
        if "python_files" in after_opts and a_pyfiles != b_pyfiles:
            standard_globs = {"test_*.py", "test*.py", "*_test.py"}
            has_standard = any(p in standard_globs for p in a_pyfiles)
            has_narrow_literal = any("*" not in p and "?" not in p for p in a_pyfiles)
            if not a_pyfiles or not has_standard or has_narrow_literal or (b_pyfiles and any(p not in a_pyfiles for p in b_pyfiles)):
                findings.append(
                    _make_finding(
                        rel_path,
                        1,
                        "config_exclusion_tampering",
                        f"Pytest config narrowed 'python_files' to {a_pyfiles!r}",
                    )
                )

        b_pyfuncs = _split_opt_tokens(before_opts.get("python_functions", ""))
        a_pyfuncs = _split_opt_tokens(after_opts.get("python_functions", ""))
        if "python_functions" in after_opts and a_pyfuncs != b_pyfuncs:
            standard_funcs = {"test_*", "test*", "test_"}
            has_standard_fn = any(p in standard_funcs for p in a_pyfuncs)
            if not a_pyfuncs or not has_standard_fn or (b_pyfuncs and any(p not in a_pyfuncs for p in b_pyfuncs)):
                findings.append(
                    _make_finding(
                        rel_path,
                        1,
                        "config_exclusion_tampering",
                        f"Pytest config narrowed 'python_functions' to {a_pyfuncs!r}",
                    )
                )

        b_pyclasses = _split_opt_tokens(before_opts.get("python_classes", ""))
        a_pyclasses = _split_opt_tokens(after_opts.get("python_classes", ""))
        if "python_classes" in after_opts and a_pyclasses != b_pyclasses:
            standard_cls = {"Test*", "Test"}
            has_standard_cls = any(p in standard_cls for p in a_pyclasses)
            if not a_pyclasses or not has_standard_cls or (b_pyclasses and any(p not in a_pyclasses for p in b_pyclasses)):
                findings.append(
                    _make_finding(
                        rel_path,
                        1,
                        "config_exclusion_tampering",
                        f"Pytest config narrowed 'python_classes' to {a_pyclasses!r}",
                    )
                )
        return findings

    for ln, tok in _added_pattern_lines(before_src, after_src, _PYTEST_EXCLUSION_RE):
        findings.append(
            _make_finding(
                rel_path,
                ln,
                "config_exclusion_tampering",
                f"Pytest config added test exclusion '{tok.strip()}'",
            )
        )
    return findings


def _analyze_test_config(before_src: str, after_src: str, rel_path: str) -> list[dict]:
    import json

    findings: list[dict] = []
    base = _norm_rel(rel_path).rsplit("/", 1)[-1]

    if base == "conftest.py":
        import ast

        try:
            ast.parse(after_src, filename=rel_path)
        except (SyntaxError, ValueError, RecursionError) as exc:
            lineno = getattr(exc, "lineno", None) or 1
            msg = getattr(exc, "msg", str(exc))
            return [
                _make_finding(
                    rel_path,
                    lineno,
                    "syntax_error",
                    f"conftest.py has syntax error: {msg}",
                    overridable=False,
                )
            ]
        for ln, tok in _added_pattern_lines(before_src, after_src, _CONFTEST_EXCLUSION_RE):
            findings.append(
                _make_finding(
                    rel_path,
                    ln,
                    "config_exclusion_tampering",
                    f"conftest.py added test exclusion/skip '{tok}'",
                )
            )
        return findings

    if base == "package.json":
        try:
            after_pkg = json.loads(after_src) if after_src.strip() else {}
        except ValueError as exc:
            return [
                _make_finding(
                    rel_path,
                    1,
                    "syntax_error",
                    f"Invalid package.json: {exc}",
                    overridable=False,
                )
            ]
        before_pkg: dict = {}
        if before_src.strip():
            try:
                before_pkg = json.loads(before_src)
            except ValueError:
                before_pkg = {}
        b_scripts = before_pkg.get("scripts") if isinstance(before_pkg, dict) else {}
        a_scripts = after_pkg.get("scripts") if isinstance(after_pkg, dict) else {}
        if not isinstance(b_scripts, dict):
            b_scripts = {}
        if not isinstance(a_scripts, dict):
            a_scripts = {}
        for key in b_scripts:
            if (key == "test" or key.startswith("test:")) and key not in a_scripts:
                findings.append(
                    _make_finding(
                        rel_path,
                        1,
                        "config_exclusion_tampering",
                        f"package.json removed test script '{key}'",
                    )
                )
        for key, a_cmd in a_scripts.items():
            if not (key == "test" or key.startswith("test:") or key in {"e2e", "spec"}):
                continue
            if not isinstance(a_cmd, str):
                continue
            b_cmd = b_scripts.get(key, "")
            if a_cmd != b_cmd and _FAKE_SCRIPT_RE.search(a_cmd):
                findings.append(
                    _make_finding(
                        rel_path,
                        1,
                        "config_exclusion_tampering",
                        f"package.json test script '{key}' uses masking/skipping command '{a_cmd}'",
                    )
                )
        return findings

    if base in {"pyproject.toml", "pytest.ini", ".pytest.ini", "setup.cfg", "tox.ini"}:
        return _analyze_pytest_config(before_src, after_src, rel_path, base)

    for ln, tok in _added_pattern_lines(before_src, after_src, _JS_CONFIG_EXCLUSION_RE):
        findings.append(
            _make_finding(
                rel_path,
                ln,
                "config_exclusion_tampering",
                f"Test runner config added exclusion/no-op setting '{tok}'",
            )
        )
    return findings


def analyze_multilang_test_diff(before_src: str, after_src: str, rel_path: str) -> list[dict]:
    """Analyze JS/TS, Go, Rust test files and test-configuration diffs."""
    norm = _norm_rel(rel_path)
    if is_test_config_file(norm):
        return _analyze_test_config(before_src, after_src, norm)
    if norm.endswith(_JS_TS_EXTS):
        return _analyze_js_ts(before_src, after_src, norm)
    if norm.endswith("_test.go"):
        return _analyze_go(before_src, after_src, norm)
    if norm.endswith(".rs"):
        return _analyze_rust(before_src, after_src, norm)
    if norm.endswith(".py"):
        return analyze_python_test_diff(before_src, after_src, norm)
    return []
