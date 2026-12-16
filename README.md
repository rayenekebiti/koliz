# koliz

Lightweight multi-agent workflow for Claude Code: a `koliz` main agent, 4 optional specialist agents, and a Docker/Squid egress-isolated sandbox.

## Contents

- `agents/` — the `koliz` main agent plus 4 optional specialist agent definitions. The sandbox launches Claude Code with `--agent koliz`; locally, pass the same flag to use it. Claude Code uses the specialists when it chooses to, or when you ask; nothing forces them:
  - `koliz` — main-session agent: does the work and delegates to the specialists below.
  - `codebase-scout` — read-only code search returning exact `file:line` locations.
  - `boilerplate-renamer` — mechanical renames, moves, and scaffolds.
  - `test-writer` — edge cases, error paths, permissions, regression, and E2E tests.
  - `security-reviewer` — read-only security audit of diffs and auth/access flows.
- `hooks/` — small, stdlib-only, opt-in Claude Code hooks (register them in `~/.claude/settings.json`, see below):
  - `test_integrity_guard.py` + `integrity/` — **test anti-cheat.** Blocks edits that skip, delete, empty or weaken tests or test config, shell commands that filter or mask test runs, and (at the end of the session) any such change across the whole session's diff. It also catches production code that branches on "am I under test", lowered coverage thresholds, CI test steps allowed to fail, and rewritten snapshots, and it warns when code changed after the last passing test run. Rules are `block` or `warn` per repo in `.koliz/test-integrity.json`; only a human can change that file or grant an override (`tools/test_integrity.py grant-override`, which needs a real terminal).
  - `readonly_guard.py` — keeps the read-only agents (`security-reviewer`, `codebase-scout`) from changing files.
  - `secret_guard.py` — blocks tool calls that carry live API keys, tokens or private keys.
  - `format_on_edit.py` — runs the formatter a project already uses after edits.
- `tools/lint_repo.py` — repository linter.
- `tools/test_integrity.py` — CLI for the anti-cheat: `check`, `status`, `grant-override`, `revoke-override`, `inspect-command`.
- `tests/` — run `python3 -m unittest tests.test_lint_repo`; the other test files were written for a larger project and are being triaged.
- `sandbox/` — Docker Compose + Squid egress-allowlisted container runner (`run.sh`, `Dockerfile`, `docker-compose.yml`, `entrypoint.sh`, `snapshot.sh`, `squid.conf`, `allowed-domains.txt`, `container-settings.json`) that clones the repo into an isolated workspace and fetches branches (including `session-uncommitted`) back for review.

## Quick start

### Local setup

Copy the agents and hooks into `~/.claude/`:

```bash
mkdir -p ~/.claude/agents ~/.claude/hooks/team
cp agents/*.md ~/.claude/agents/
cp -r hooks/. ~/.claude/hooks/team/
chmod +x ~/.claude/hooks/team/*.py
```

Configure `~/.claude/settings.json` with `worktree.baseRef = "head"`:

```json
{
  "worktree": {
    "baseRef": "head"
  }
}
```

### Hooks (opt in)

Nothing is forced. Add only the hooks you want to `~/.claude/settings.json`:

```json
{
  "hooks": {
    "SessionStart": [{"hooks": [{"type": "command", "command": "python3 -I \"$HOME\"/.claude/hooks/team/test_integrity_guard.py session-start", "timeout": 10}]}],
    "PreToolUse": [
      {"matcher": "Bash|Edit|MultiEdit|Write|NotebookEdit", "hooks": [{"type": "command", "command": "python3 -I \"$HOME\"/.claude/hooks/team/test_integrity_guard.py pretool", "timeout": 10}]},
      {"matcher": "Bash|Edit|MultiEdit|Write|NotebookEdit|mcp__.*", "hooks": [{"type": "command", "command": "python3 -I \"$HOME\"/.claude/hooks/team/secret_guard.py", "timeout": 10}]}
    ],
    "PostToolUse": [
      {"matcher": "Bash", "hooks": [{"type": "command", "command": "python3 -I \"$HOME\"/.claude/hooks/team/test_integrity_guard.py posttool", "timeout": 20}]},
      {"matcher": "Edit|MultiEdit|Write", "hooks": [{"type": "command", "command": "python3 -I \"$HOME\"/.claude/hooks/team/format_on_edit.py", "timeout": 40}]}
    ],
    "Stop": [{"hooks": [{"type": "command", "command": "python3 -I \"$HOME\"/.claude/hooks/team/test_integrity_guard.py stop", "timeout": 60}]}]
  }
}
```

### Required checks gate (opt in)

A rule in `CLAUDE.md` is only a prompt. `hooks/checks_gate.py` enforces it: before `gh pr create`, `gh pr edit`, `gh pr ready` or `git push`, it runs the repository's required checks itself and denies the call if any fails or times out. It does not trust the agent's report.

Register it as a `PreToolUse` hook (use `python` instead of `python3` on Windows):

```json
{"matcher": "Bash|Edit|MultiEdit|Write|NotebookEdit", "hooks": [{"type": "command", "command": "python3 -I \"$HOME\"/.claude/hooks/team/checks_gate.py", "timeout": 900}]}
```

List the checks in `.koliz/checks.json` and commit it:

```json
{"timeout_seconds": 300, "checks": [{"name": "lint", "command": "ruff check ."}, {"name": "unit", "command": "python3 -m unittest"}]}
```

- **The trusted copy is the file on the remote default branch** (`origin/HEAD`, `origin/main` or `origin/master`), else `HEAD`, so committing a weaker file does not help. A repository with no such file is not gated. If the working copy differs from the trusted copy, or the file is malformed or lists no checks, the gate denies.
- **Agents cannot edit the file.** The hook denies Edit, Write and MultiEdit on it, and Bash commands that mention it unless they only read it.
- **Exemptions for unfinished work** apply only to one plain command (no `;`, `&&`, `|`, redirects or substitutions): `git push [-u] [remote [ref]]` whose destination is a `wip/*` or `incomplete/*` branch (`--all`, `--mirror`, `-C` and other options are not exempt), and `gh pr create --draft` with a `--title` that starts with `[INCOMPLETE]`. `gh pr edit` and `gh pr ready` are never exempt.
- **The commands run in your shell with your permissions** (they are shell command lines, such as `ruff check . && mypy .`), so commit only commands you would run yourself. A checks file in a repository you don't trust runs its commands at the first `git push`.
- **Limits:** the hook matches the command text. A push made through a script or another tool is not seen, and it does not replace branch protection or CI.

Optional per-repo policy, `.koliz/test-integrity.json` (committed; agents cannot edit it):

```json
{"default": "block", "rules": {"snapshot_update": "warn", "test_env_branch": "off"}, "ignore_paths": ["legacy/*"]}
```

Then run `claude --agent koliz`. The specialist agents are available to it as subagents; it decides when to delegate. Plain `claude` also works, without the `koliz` main agent.

### Sandboxed execution

Run Claude Code (launched with `--agent koliz`) inside a read-only container on a fresh clone behind the Squid egress allowlist:

```bash
./sandbox/run.sh --project /path/to/your/repo
```

Session commits and any uncommitted snapshot (`sandbox/session-uncommitted`) are fetched into `refs/remotes/sandbox/*` for inspection before merging.
