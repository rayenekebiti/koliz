# koliz

Lightweight multi-agent workflow for Claude Code: a `team-lead` coordinator, 8 specialist agents, a bounded auto-continue hook, an event-sourced task tracker, and a Docker/Squid egress-isolated sandbox.

## Contents

- `agents/` — `team-lead.md` plus 8 specialist agent definitions:
  - `feature-planner` — turns a request into acceptance criteria and ordered one-commit steps.
  - `codebase-scout` — read-only code search returning exact `file:line` locations.
  - `feature-builder` — implements one plan step of application logic (including auth/access logic paired with `security-reviewer`) using TDD.
  - `frontend-ux` — presentation layer, responsiveness, and WCAG 2.2 AA accessibility.
  - `boilerplate-renamer` — mechanical renames, moves, and scaffolds.
  - `test-writer` — edge cases, error paths, permissions, regression, and E2E tests.
  - `code-reviewer` — read-only correctness, plan compliance, and test-quality review of the integrated diff.
  - `security-reviewer` — read-only security audit of diffs and auth/access flows.
- `hooks/team_loop.py` — stdlib-only `Stop` and `UserPromptSubmit` hook enforcing a bounded `STATUS` loop (`IN PROGRESS`, `NEEDS YOU`, `BLOCKED`, `VERIFIED`) with turn limits (`TEAM_LOOP_MAX`, default `12`), wall-clock limits (`TEAM_LOOP_MAX_MINUTES`, default `60`), and repeat-step detection.
- `tools/task_state.py` — stdlib-only event-sourced task tracker and crash-resilient checkpoint tool storing JSON events outside the git worktree (`KOLIZ_TASK_STATE_DIR`, default `~/.local/state/koliz/projects`).
- `sandbox/` — Docker Compose + Squid egress-allowlisted container runner (`run.sh`, `Dockerfile`, `docker-compose.yml`, `entrypoint.sh`, `snapshot.sh`, `squid.conf`, `allowed-domains.txt`, `container-settings.json`) that clones the repo into an isolated workspace and fetches branches (including `session-uncommitted`) back for review.

## Quick start

### Local setup

Copy the agents, hook, and task-state tool into `~/.claude/`:

```bash
mkdir -p ~/.claude/agents ~/.claude/hooks/team ~/.claude/tools/koliz
cp agents/*.md ~/.claude/agents/
cp hooks/team_loop.py ~/.claude/hooks/team/
cp tools/task_state.py ~/.claude/tools/koliz/
chmod +x ~/.claude/hooks/team/team_loop.py ~/.claude/tools/koliz/task_state.py
```

Configure `~/.claude/settings.json` with `worktree.baseRef = "head"` and the `team_loop.py` hooks:

```json
{
  "worktree": {
    "baseRef": "head"
  },
  "hooks": {
    "Stop": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "python3 -I \"$HOME\"/.claude/hooks/team/team_loop.py stop",
            "timeout": 60
          }
        ]
      }
    ],
    "UserPromptSubmit": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "python3 -I \"$HOME\"/.claude/hooks/team/team_loop.py reset",
            "timeout": 10
          }
        ]
      }
    ]
  }
}
```

Then start the coordinator:

```bash
claude --agent team-lead
```

### Task state CLI

```bash
python3 -I tools/task_state.py init --project . --goal "Implement feature X" --plan docs/plans/plan.md
python3 -I tools/task_state.py task create --project . --id step-1 --title "Add endpoint" --owner feature-builder
python3 -I tools/task_state.py task update --project . --id step-1 --status done --commit <sha>
python3 -I tools/task_state.py checkpoint --project . --summary "Step 1 integrated" --next "Run test-writer"
python3 -I tools/task_state.py resume --project .
```

### Sandboxed execution

Run Claude Code inside a read-only container on a fresh clone behind the Squid egress allowlist:

```bash
./sandbox/run.sh --project /path/to/your/repo
```

Session commits and any uncommitted snapshot (`sandbox/session-uncommitted`) are fetched into `refs/remotes/sandbox/*` for inspection before merging.
