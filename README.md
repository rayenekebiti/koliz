# koliz

Lightweight multi-agent workflow for Claude Code: a `koliz` main agent, 4 optional specialist agents, and a Docker/Squid egress-isolated sandbox.

**Does it help?** In our [benchmark](bench/README.md) it did not make code more correct, and it took 2 to 3 times as long. It kept the agent from rewriting the user's tests, but so did a single sentence in `CLAUDE.md`.

## Contents

- `agents/` — the `koliz` main agent plus 4 optional specialist agent definitions. The sandbox launches Claude Code with `--agent koliz`; locally, pass the same flag to use it. Claude Code uses the specialists when it chooses to, or when you ask; nothing forces them:
  - `koliz` — main-session agent: does the work and delegates to the specialists below.
  - `codebase-scout` — read-only code search returning exact `file:line` locations.
  - `boilerplate-renamer` — mechanical renames, moves, and scaffolds.
  - `test-writer` — edge cases, error paths, permissions, regression, and E2E tests.
  - `security-reviewer` — read-only security audit of diffs and auth/access flows.
- `hooks/` — small, stdlib-only, opt-in Claude Code hooks (register them in `~/.claude/settings.json`, see below):
  - `test_integrity_guard.py` + `integrity/` — **test anti-cheat.** Blocks edits that skip, delete, empty or weaken tests or test config, shell commands that filter or mask test runs, and (at the end of the session) any such change across the whole session's diff. It also catches production code that branches on "am I under test", lowered coverage thresholds, CI test steps allowed to fail, and rewritten snapshots, and it warns when code changed after the last passing test run. Rules are `block` or `warn` per repo in `.koliz/test-integrity.json`; only a human can change that file. A policy change counts once it is on the default branch (pushed, if there is a remote), merged into the working branch, and a new session starts, and it relaxes only the check at the end of the session: the agent's own edits to tests stay blocked. To change a test on purpose, make the change yourself in the same way.
  - `readonly_guard.py` — keeps the read-only agents (`security-reviewer`, `codebase-scout`) from changing files.
  - `secret_guard.py` — blocks tool calls that carry live API keys, tokens or private keys.
  - `format_on_edit.py` — runs the formatter a project already uses after edits.
- `skills/` — third-party skills, copied from the sources listed in `skills/UPSTREAM.md`:
  - `install-anti-slop` — installs the anti-slop Oxlint rules in a TypeScript or JavaScript project. Claude can start it when you ask for something that matches, or you can type `/install-anti-slop`. The skill does no linting itself: the rules run whenever that project's lint command runs Oxlint. Expect the koliz stop gate to block once after an install, because it adds `.ts` files and changes `package.json`: review and merge the install yourself. Its authors recommend [`cloudflare/oxlint-config`](https://github.com/cloudflare/oxlint-config) instead for new installs.
  - `interrogate` — several subagents try to break a change, and only findings proven by a run are reported. It runs when you type `/interrogate`; Claude is not offered it. The other folders are skills it uses, and each is also a command, such as `/arena`.
- `judge/` — judges a finished session with acceptance tests the coder never sees ([below](#hidden-acceptance-tests)). `merge_gate.py` lets only accepted code onto a branch.
- `tests/` — run `python3 -m unittest tests.test_checks_gate` (or `tests.test_koliz_stop_gate`, which needs `jq`, `ruff`, `pytest` and `bandit`); some of the other test files were written for a larger project and are being triaged.
- `sandbox/` — Docker Compose + Squid egress-allowlisted container runner (`run.sh`, `Dockerfile`, `docker-compose.yml`, `entrypoint.sh`, `snapshot.sh`, `squid.conf`, `allowed-domains.txt`, `container-settings.json`) that clones the repo into an isolated workspace and fetches branches (including `session-uncommitted`) back for review.

## Quick start

### Local setup

Copy the agents, hooks and skills into `~/.claude/`. This overwrites anything there with the same name, so check for skills of your own called, for example, `arena`:

```bash
mkdir -p ~/.claude/agents ~/.claude/hooks/team ~/.claude/skills ~/.claude/docs/harness
cp agents/*.md ~/.claude/agents/
cp -r hooks/. ~/.claude/hooks/team/
cp -r skills/. ~/.claude/skills/
cp docs/harness/claude-code.md ~/.claude/docs/harness/
chmod +x ~/.claude/hooks/team/*.py ~/.claude/hooks/team/*.sh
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

Outside the sandbox nothing is forced, so nothing is enforced either: until a hook is registered, the rules it backs, including those in `CLAUDE.md`, are only instructions. The sandbox registers `test_integrity_guard.py` itself, in `sandbox/container-settings.json`. Elsewhere, add the hooks you want to `~/.claude/settings.json`:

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

### Koliz stop gate (koliz agent only)

`hooks/koliz_stop_gate.sh` is registered in the frontmatter of `agents/koliz.md`, so it runs only while the koliz agent runs and needs no `settings.json` entry. The install step above copies it to `~/.claude/hooks/team/`. It needs `bash`, `git` and `jq`, so it does not run on native Windows.

When the agent tries to finish in a git repository where source files changed (uncommitted, or in commits since the trusted baseline below), the gate:

1. Blocks the stop unless the changed test paths include each of `unit`, `integration`, `system`, `functional` and `security` as a whole word, in the path or file name (for example `tests/security/test_auth.py`; `tests/community/` is not `unit`). Paths with spaces or non-ASCII characters are read raw (`git status -z`).
2. Runs lint, unit, integration, system, functional and security checks and blocks the stop on any failure, showing the last 40 lines of output. It finds the commands in `package.json` scripts (`lint`, `test:unit`, ..., `security`/`test:security`/`audit`), then in `Makefile` targets, and then for Python projects falls back to `ruff check .`, `pytest -m <category>` and `bandit` (plus `pip-audit -r requirements.txt` when that file exists). A check with no command counts as a failure. All steps share an 820 s budget, under the 900 s hook timeout, and each step is capped at 600 s. A step with no time left fails as `NOT RUN`, so a slow suite can't get the hook killed and let the stop through.
3. Runs only trusted check definitions. The trusted baseline is `KOLIZ_BASE_SHA` when set, else the remote default branch (`origin/HEAD`, `origin/main` or `origin/master`), as in `checks_gate.py`; `HEAD` is used only when there is no remote. `sandbox/run.sh` sets `KOLIZ_BASE_SHA` to the commit the session started from. It blocks while any check-definition file is added, changed or deleted against that baseline, tracked or untracked, so committing a weakened config does not help either. Changing what the checks run needs a human to merge it into the default branch. The protected files are:
   - the build files and lockfiles (`package.json`, the npm/pnpm/yarn lockfiles and rc files, `Makefile`);
   - the Python config (`pyproject.toml`, `setup.cfg`, `setup.py`, `pytest.ini`, `tox.ini`, `requirements*.txt`) and every `conftest.py`;
   - the lint configs (ruff, bandit, flake8, mypy, ESLint) and the test-runner and `tsconfig*.json` configs;
   - everything under `.koliz/`.

   Names are matched at any depth. Besides the files above, this covers `*.mk`, `.gitignore`, `.pytest.ini`, the vite, mocha and babel configs, `sitecustomize.py`, `usercustomize.py` and `*.pth`. Untracked files count even when gitignored. Only `node_modules`, `.venv`, `venv` and `.tox` are skipped, because the test runners skip them by default.

   Each of these also blocks:
   - a non-empty `.git/info/exclude`;
   - an untracked nested git repository;
   - the `skip-worktree` or `assume-unchanged` flag on a protected file;
   - a git error.

   Git runs with fsmonitor and the untracked cache turned off, after an index `--really-refresh`, so cached state cannot hide an edit. The gate fails closed.

   **Known limit:** the gate does not check the integrity of installed environments. `sitecustomize.py`, `usercustomize.py` and `*.pth` are caught only outside the skipped dependency folders. Inside a `.venv`/`venv` they are normal for installed packages, so checking them there would always block. To cover that case, run the checks in a fresh environment built outside the agent's reach.

   **Known limit:** without a remote or `KOLIZ_BASE_SHA`, the gate cannot see committed work. It also judges only the branch that is checked out when the agent stops.

   **Known limit:** outside the sandbox, the baseline comes from local refs. An agent with shell access could rewrite them with `git update-ref` or `git remote set-url`. Pair the gate with a guard that denies those commands, or pin the baseline outside the agent's reach.
4. In the sandbox, blocks once more if everything passes but work is left uncommitted, because only commits are judged.
5. Treats check output as untrusted. The block reason carries only an excerpt, with ANSI and control characters stripped, the last 40 lines, at most 4000 bytes, wrapped in `<<<untrusted check output>>>` markers. The full output goes to a private (0600) `mktemp` log, whose path is in the reason.

It does nothing when no source file changed or outside a git repository. It blocks once per stop, so it cannot loop: on the next attempt in a row (`stop_hook_active`) it runs everything again and lets the agent stop either way, but if anything still fails it shows you `koliz-gate: NOT VERIFIED. Do not merge this as it is.` and what failed. Without `jq` it does the same and says so.

### Windows

The agents (`agents/*.md`) are plain Markdown and work as they are. The hooks use only the Python standard library and run on Windows with these differences. I have not run them on a Windows machine. `tests/test_windows_compat.py` simulates the Windows branches on any OS.

- **Install** (PowerShell):

  ```powershell
  New-Item -ItemType Directory -Force "$HOME\.claude\agents", "$HOME\.claude\hooks\team", "$HOME\.claude\skills", "$HOME\.claude\docs\harness" | Out-Null
  Copy-Item agents\*.md "$HOME\.claude\agents\"
  Copy-Item -Recurse -Force hooks\* "$HOME\.claude\hooks\team\"
  Copy-Item -Recurse -Force skills\* "$HOME\.claude\skills\"
  Copy-Item docs\harness\claude-code.md "$HOME\.claude\docs\harness\"
  ```

- **Hook commands:** Windows usually has no `python3`. Use `python` (or `py -3`) in the `command` fields. Claude Code on Windows normally runs hook commands through Git Bash, so `"$HOME"` still works (check this on your setup):

  ```json
  {"type": "command", "command": "python -I \"$HOME\"/.claude/hooks/team/secret_guard.py", "timeout": 10}
  ```

  Replace `python3` with `python` in every command above.
- **Agent hooks:** `agents/codebase-scout.md` and `agents/security-reviewer.md` each declare a `readonly_guard.py` hook in their front matter with `python3 -I`. Edit the installed copies in `%USERPROFILE%\.claude\agents\` and change `python3` to `python` (or `py -3`). A hook command that fails to start does not block the tool call, so until you edit them the read-only guard does not run on those two agents.
- **Formatter:** the standard library cannot read file owners or ACLs on Windows, so `format_on_edit.py` trusts no project-local tool there. It will not run `node_modules\.bin\prettier` or `.venv\Scripts\ruff.exe`. It uses `ruff`, `gofmt` and `rustfmt` from `PATH` only, and Prettier is not run on Windows. A `.cmd` or `.bat` launcher is also skipped for file names that contain `& | < > ^ % ! " ( )`.
- **Protected state directory:** the integrity state directory is created with mode `0700`, which Windows ignores. Keep it under your own user profile.
- **Sandbox runner:** `sandbox/run.sh` needs Bash and Docker. Run it inside WSL2 (Docker Desktop with the WSL2 backend). `.gitattributes` keeps `*.sh`, the `Dockerfile` and `*.py` as LF so a Windows checkout still builds the Linux image. There is no PowerShell port of `run.sh`.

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

Claude's own Bash sandbox (bubblewrap) runs inside the container, and Docker's default system-call filter and masked `/proc` stop it from starting. The agent container therefore runs with `seccomp=unconfined` and `systempaths=unconfined`. It still has no capabilities, cannot gain privileges, has a read-only root filesystem and reaches the internet only through the allowlist. Docker Compose 2.15 or later is needed; older versions do not know `systempaths`. **Known limit:** on a Linux host with AppArmor (Ubuntu and Debian by default), Docker's own AppArmor profile denies `mount`, which bubblewrap needs, so shell commands will probably still fail there. This has not been tested. **Known limit:** a bug in the host's Linux kernel is easier to exploit from this container than from a default one. For code you believe is hostile, use a separate virtual machine.

The entrypoint links the hooks into the container's `~/.claude/hooks/team/`, so the stop gate and `readonly_guard.py` run there. The gate runs the project's own tests as a hook. Claude Code's Bash sandbox may not cover hooks, so those tests may be able to read the login in `~/.claude`, which Bash commands cannot; the container and its egress allowlist still apply. The image has no `ruff`, `pytest` or `bandit`: for a project that needs them, the gate reports the missing command and blocks the first stop.

### Hidden acceptance tests

`judge/judge.py` runs on the host after a sandbox session. It tests the fetched commit with acceptance tests that were never in the coder's container, repository or network. It needs Docker, `git` and Python 3.10+.

```bash
python3 judge/judge.py init ~/.local/share/koliz/vault/login      # creates task.json, spec.md and tests/
# fill them in (below), then lock them:
python3 judge/judge.py freeze ~/.local/share/koliz/vault/login --project /path/to/repo
./sandbox/run.sh --project /path/to/repo                          # give the coder spec.md, nothing else
python3 judge/judge.py run ~/.local/share/koliz/vault/login --project /path/to/repo --candidate sandbox/main
python3 judge/judge.py scan ~/.local/share/koliz/vault/login --project /path/to/repo --volume <name>_agent-home
```

- **`task.json`**: `base` is the full commit the coder starts from. `requirements` maps each ID in the spec to `new` or `regression`. `image` runs the candidate and must already hold its dependencies, because nothing is installed and there is no network. `mode` is `cli`, or `http` with `serve` (the start command) and `port`. The image needs `sh`, `cp` and `timeout`, and `python3` in `cli` mode. The candidate can write only to `/app` (512 MB) and `/tmp` (256 MB).
- **Tests** are `unittest` files under `tests/`. Each method is named for its requirement (`test_R1_rejects_expired_token`), and each `.py` file carries the marker comment that `init` prints. `freeze` lists other files that lack it, because `scan` can't find copies of those. Reach the candidate with `from koliz_target import run, URL`; it can't be imported.
- **`freeze`** runs the tests on `base`. Every `new` test must fail there and every `regression` test must pass. If the base has no server yet, pass `--no-base-server`. It then stores a hash, and `run` refuses changed tests.
- **`run`** prints pass or fail per requirement. Only that output is fit to show the coder; the logs in the task folder quote the tests. A task allows three commits, then a person decides. A candidate that crashes or hangs the tests uses an attempt. Judging the same commit again returns the recorded verdict.
- **`scan`** looks for the marker in every git object, the working files and, with `--volume`, the coder's saved sessions.

### Merge gate

The judge's verdict only helps if it is needed. This makes the protected branch refuse everything else:

```bash
python3 judge/merge_gate.py protect ~/.local/share/koliz/vault --project /path/to/repo --branch main
```

It installs two git hooks in that checkout (`reference-transaction` and `pre-push`; it refuses to replace existing ones). From then on `main` moves only to a commit whose files are exactly those of an accepted commit, to one that the remote's `main` already has, or back. That covers merges, direct commits, `git branch -f`, `git update-ref` and `git push`. A verdict does not count if the task's tests changed after `freeze`. For a change that you checked in another way, such as a typo in the docs, prefix one command with `KOLIZ_UNJUDGED="why"`.

An accepted commit must also contain what `main` already holds, and `main` cannot be deleted or replaced by a rename. `git fetch origin main:main` is refused too: use `git pull --ff-only`.

It guards against mistakes on your own machine. `git push --no-verify`, `git symbolic-ref` and a `core.hooksPath` set later (as husky does) go around it. Someone who can edit `.git/hooks`, or who merges on GitHub, gets around it: protect the branch on GitHub too.

Limits of the hidden tests:

- Only sandbox sessions are covered. `claude --agent koliz` on the host runs as you and can read the task folder.
- The task folder must be outside any git repository and closed to other users; the tool checks both.
- `scan` finds copied files, not a paraphrase. Pasting a log into the coder's chat breaks the guarantee.
- The candidate sees the inputs the tests send while it is judged. Its container is then deleted.
- A Git LFS file reaches the candidate as its pointer, because no filters run.
- Libraries need a small command-line or HTTP wrapper to be tested.
- Hidden tests can be wrong too. If one demands something the spec doesn't say, drop the test and fix the spec in a new task.
