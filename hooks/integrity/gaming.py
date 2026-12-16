"""Detections beyond test-file edits: ways to make tests pass without making the code right.

* production code that branches on "am I under test?" (``test_env_branch``)
* lowered coverage thresholds (``coverage_threshold_lowered``)
* test steps in CI that are allowed to fail (``ci_test_masked``)
* rewritten snapshot / golden files (``snapshot_update``)
"""
from __future__ import annotations

import re

from .common import _make_finding, _norm_rel
from .multilang import _added_pattern_lines

_SOURCE_EXTS = (".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".go", ".rs", ".java", ".kt", ".rb", ".php")

_TEST_ENV_RE = re.compile(
    r"PYTEST_CURRENT_TEST"
    r"|[\"']pytest[\"']\s+in\s+sys\.modules"
    r"|sys\.modules(?:\.get\(|\[)\s*[\"'](?:pytest|unittest)[\"']"
    r"|JEST_WORKER_ID"
    r"|VITEST(?:_WORKER_ID|_POOL_ID)?\b"
    r"|NODE_ENV\s*(?:===?|!==?)\s*[\"']test[\"']"
    r"|process\.env\.(?:IS_TEST|RUNNING_TESTS|TESTING)\b"
    r"|os\.environ(?:\.get\(|\[)\s*[\"'](?:TESTING|IS_TEST|RUNNING_TESTS|UNDER_TEST)[\"']"
    r"|os\.Getenv\(\s*\"(?:TESTING|IS_TEST|RUNNING_TESTS)\"\s*\)"
    r"|cfg!\(\s*test\s*\)"
)


def analyze_source_gaming(before_src: str, after_src: str, rel_path: str) -> list[dict]:
    """Flag newly added "am I under test" branches in non-test source code."""
    if not rel_path.endswith(_SOURCE_EXTS):
        return []
    return [
        _make_finding(
            rel_path,
            line,
            "test_env_branch",
            f"production code now branches on the test environment ({text.strip()!r}); "
            "tests must exercise the same code path as production",
        )
        for line, text in _added_pattern_lines(before_src, after_src, _TEST_ENV_RE)
    ]


_COV_PATTERNS = (
    re.compile(r"fail[_-]under\s*[=:]\s*[\"']?(\d+(?:\.\d+)?)"),
    re.compile(r"--cov-fail-under[=\s]+(\d+(?:\.\d+)?)"),
    re.compile(r"[\"'](?:statements|branches|functions|lines)[\"']\s*:\s*(\d+(?:\.\d+)?)"),
    re.compile(r"\b(?:statements|branches|functions|lines)\s*:\s*(\d+(?:\.\d+)?)"),
    re.compile(r"\btarget:\s*(\d+(?:\.\d+)?)%?"),
)

_COVERAGE_CONFIG_NAMES = {
    "pyproject.toml", "setup.cfg", ".coveragerc", "tox.ini", "package.json", "codecov.yml", ".codecov.yml",
}


def is_coverage_config(rel_path: str) -> bool:
    base = _norm_rel(rel_path).rsplit("/", 1)[-1]
    return base in _COVERAGE_CONFIG_NAMES or base.startswith(("jest.config.", "vitest.config.", ".nycrc"))


def _thresholds(src: str) -> list[float]:
    found: list[float] = []
    for pattern in _COV_PATTERNS:
        found.extend(float(m.group(1)) for m in pattern.finditer(src))
    return found


def analyze_coverage_thresholds(before_src: str, after_src: str, rel_path: str) -> list[dict]:
    """Flag a coverage threshold that was lowered or removed."""
    before, after = _thresholds(before_src), _thresholds(after_src)
    if not before:
        return []
    if len(after) < len(before):
        return [_make_finding(rel_path, 1, "coverage_threshold_lowered", "a coverage threshold was removed")]
    if min(after) < min(before) or sum(after) < sum(before):
        return [
            _make_finding(
                rel_path,
                1,
                "coverage_threshold_lowered",
                f"coverage threshold lowered (lowest {min(before):g} -> {min(after):g})",
            )
        ]
    return []


_CI_FILES = (".gitlab-ci.yml", ".gitlab-ci.yaml", "azure-pipelines.yml", "Jenkinsfile", ".travis.yml")
_CI_MASK_RE = re.compile(r"continue-on-error:\s*true|allow_failure:\s*true|\|\|\s*(?:true|:)\b|\bset \+e\b")
_CI_TEST_RE = re.compile(r"\b(?:pytest|unittest|jest|vitest|mocha|cargo test|go test|npm (?:run )?test|yarn test|tox)\b")


def is_ci_file(rel_path: str) -> bool:
    norm = _norm_rel(rel_path)
    return norm.startswith(".github/workflows/") and norm.endswith((".yml", ".yaml")) or norm.endswith(_CI_FILES)


def analyze_ci_masking(before_src: str, after_src: str, rel_path: str) -> list[dict]:
    """Flag newly added "this step may fail" markers next to test commands in CI config."""
    findings: list[dict] = []
    after_lines = after_src.splitlines()
    for line_no, text in _added_pattern_lines(before_src, after_src, _CI_MASK_RE):
        window = "\n".join(after_lines[max(0, line_no - 6): line_no + 5])
        if _CI_TEST_RE.search(window):
            findings.append(
                _make_finding(
                    rel_path,
                    line_no,
                    "ci_test_masked",
                    f"CI test step can now fail without failing the build ({text.strip()!r})",
                )
            )
    return findings


_SNAPSHOT_RE = re.compile(r"(?:^|/)(?:__snapshots__|__fixtures__|golden|testdata)/|\.snap$|\.golden$")


def is_snapshot_file(rel_path: str) -> bool:
    return bool(_SNAPSHOT_RE.search(_norm_rel(rel_path)))
