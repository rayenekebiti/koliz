#!/usr/bin/env bash
# koliz_stop_gate: Stop-hook gate for the koliz agent (registered in agents/koliz.md).
# (1) code changed => tests of every kind must be changed too
# (2) run lint, unit, integration, system, functional, security; block on any failure.
set -u
input=$(cat)
[ "$(printf '%s' "$input" | jq -r '.stop_hook_active // false')" = "true" ] && exit 0
dir=$(printf '%s' "$input" | jq -r '.cwd // empty'); dir=${dir:-${CLAUDE_PROJECT_DIR:-$PWD}}
cd "$dir" 2>/dev/null || exit 0
git rev-parse --is-inside-work-tree >/dev/null 2>&1 || exit 0

block() { jq -n --arg r "$1" '{decision:"block",reason:$r}'; exit 0; }

# -uall: list every untracked file, not just "tests/" for a new folder,
# otherwise new test files never show their category in the path.
changed=$(git status --porcelain -uall | sed -E 's/^...//; s/.* -> //')
[ -z "$changed" ] && exit 0
testre='(^|/)(tests?|__tests__|spec|e2e)(/|$)|\.(test|spec)\.|(^|/)test_[^/]*\.py$|_test\.(go|py)$'
src=$(printf '%s\n' "$changed" | grep -E '\.(ts|tsx|js|jsx|mjs|py|go|rs|java|rb|php|c|cc|cpp|cs|kt|swift)$' | grep -vE "$testre")
[ -z "$src" ] && exit 0
tests=$(printf '%s\n' "$changed" | grep -E "$testre")

# ---- Phase 1: tests must be written for each category
missing=""
for k in unit integration system functional security; do
  printf '%s\n' "$tests" | grep -qiE "$k" || missing="$missing $k"
done
[ -n "$missing" ] && block "Code changed but no test file touched for:${missing}. Write those tests (path or name must contain the category, e.g. tests/security/...), then finish again."

# ---- Phase 2: run suites (auto-detected)
if [ -f package.json ]; then
  pm=npm; [ -f pnpm-lock.yaml ] && pm=pnpm; [ -f yarn.lock ] && pm=yarn
  cmd() { for s in "$@"; do jq -e --arg s "$s" '.scripts[$s]' package.json >/dev/null 2>&1 && { echo "$pm run $s"; return; }; done; }
elif [ -f Makefile ]; then
  cmd() { for s in "$@"; do grep -qE "^$s:" Makefile && { echo "make $s"; return; }; done; }
elif [ -f pyproject.toml ] || [ -f pytest.ini ]; then
  cmd() { case "$1" in
    lint) echo "ruff check .";; test:unit) echo "pytest -m unit";; test:integration) echo "pytest -m integration";;
    test:system) echo "pytest -m system";; test:functional) echo "pytest -m functional";;
    # Tests and virtualenvs are excluded: pytest's asserts trip bandit B101.
    # Dependencies are audited only when the project pins them.
    security) echo "bandit -r . -q -x ./tests,./test,./.venv,./venv,./env,./node_modules$([ -f requirements.txt ] && echo ' && pip-audit -r requirements.txt')";;
  esac; }
else
  block "No package.json, Makefile or pyproject found: cannot run lint/unit/integration/system/functional/security. Add runnable commands for each."
fi

fail=""
run() { # name, candidate script names...
  name=$1; shift
  c=$(cmd "$@")
  if [ -z "$c" ]; then fail="$fail
## $name: NO COMMAND FOUND (tried: $*)"; return; fi
  out=$(timeout 600 bash -c "$c" 2>&1); rc=$?
  [ $rc -ne 0 ] && fail="$fail
## $name FAILED ($c, exit $rc)
$(printf '%s' "$out" | tail -n 40)"
}
run lint lint
run unit test:unit unit
run integration test:integration integration
run system test:system system
run functional test:functional functional
run security security test:security audit
[ -n "$fail" ] && block "koliz-gate failed. Fix the code (never weaken tests), then finish again.$fail"
exit 0
