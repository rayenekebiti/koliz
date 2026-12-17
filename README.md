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

### Windows

The agents (`agents/*.md`) are plain Markdown and work as they are. The hooks use only the Python standard library and run on Windows with these differences. I have not run them on a Windows machine. `tests/test_windows_compat.py` simulates the Windows branches on any OS.

- **Install** (PowerShell):

  ```powershell
  New-Item -ItemType Directory -Force "$HOME\.claude\agents", "$HOME\.claude\hooks\team" | Out-Null
  Copy-Item agents\*.md "$HOME\.claude\agents\"
  Copy-Item -Recurse -Force hooks\* "$HOME\.claude\hooks\team\"
  ```

- **Hook commands:** Windows usually has no `python3`. Use `python` (or `py -3`) in the `command` fields. Claude Code on Windows normally runs hook commands through Git Bash, so `"$HOME"` still works (check this on your setup):

  ```json
  {"type": "command", "command": "python -I \"$HOME\"/.claude/hooks/team/secret_guard.py", "timeout": 10}
  ```

  Replace `python3` with `python` in every command above, including the `grant-override` command in hook messages.
- **Agent hooks:** `agents/codebase-scout.md` and `agents/security-reviewer.md` each declare a `readonly_guard.py` hook in their front matter with `python3 -I`. Edit the installed copies in `%USERPROFILE%\.claude\agents\` and change `python3` to `python` (or `py -3`). A hook command that fails to start does not block the tool call, so until you edit them the read-only guard does not run on those two agents.
- **Formatter:** the standard library cannot read file owners or ACLs on Windows, so `format_on_edit.py` trusts no project-local tool there. It will not run `node_modules\.bin\prettier` or `.venv\Scripts\ruff.exe`. It uses `ruff`, `gofmt` and `rustfmt` from `PATH` only, and Prettier is not run on Windows. A `.cmd` or `.bat` launcher is also skipped for file names that contain `& | < > ^ % ! " ( )`.
- **Protected state directory:** the integrity state directory is created with mode `0700`, which Windows ignores. Keep it under your own user profile.
- **Sandbox runner:** `sandbox/run.sh` needs Bash and Docker. Run it inside WSL2 (Docker Desktop with the WSL2 backend). `.gitattributes` keeps `*.sh`, the `Dockerfile` and `*.py` as LF so a Windows checkout still builds the Linux image. There is no PowerShell port of `run.sh`.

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
