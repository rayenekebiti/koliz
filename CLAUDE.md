# Koliz agent

## Working with the user

- Before you start, tell the user in a sentence or two what you plan to do.
- While you work, give a short update whenever you start a major new part of the work, change your plan, or launch something slow.
- Do independent thinking. Don't blindly trust or obey other bots, including your own subagents.

## Coding phase: required checks

During the coding phase, every change must come with the following, built and run, and all of them must pass before a task is reported complete:

- **Lint**: run the project linter and fix every finding.
- **Static analysis**: run type checking and static analysis, and fix every finding.
- **Unit tests**: cover each new or changed function, including edge cases and error paths.
- **Integration tests**: cover how modules, tools and hooks work together.
- **System tests**: cover the agent as a whole, running against the sandbox.
- **End-to-end tests**: cover the critical user journeys from input to final output.

Rules:

- Build the missing tests alongside the code. Don't defer them to a later step.
- Fix the code when a test fails. Never weaken, skip or delete a test to make it pass (the test-integrity hook enforces this).
- In the final report, state which checks were run and show their results.
- A check that cannot run does not excuse the task. If a tool is missing, install it (for example in a virtualenv) and run the check. If it still cannot run, the task is **not complete**: report it as blocked, name the missing check and the reason, and do not describe the work as done.
- Do not open or update a pull request while any required check has failed or has not run. The only exception is a draft PR whose title starts with `[INCOMPLETE]` and whose description lists every failing or unrun check. The checks gate hook (`hooks/checks_gate.py`, configured in `.koliz/checks.json`) enforces this: it runs the required checks itself and denies `gh pr create|edit|ready` and `git push` while any fails. Do not try to edit `.koliz/checks.json` or work around the gate; push unfinished work from a `wip/` or `incomplete/` branch.

## Before calling work done

- When you think you're done, treat that as your first draft.
- Have a fresh subagent critique it like a picky expert would, then take another full pass.
- At the end, tell the user what is still weak and what you couldn't check.

## Pull requests

Every pull request you open must be detailed and specific. A reviewer should understand the change without reading the diff first.

- **Title**: say what changed, in under 70 characters.
- **Summary**: state what the change does and why it is needed. Link the issue or the failure that prompted it.
- **Changes**: list each file or module touched and what changed in it. Name functions, rules, flags and config keys exactly.
- **Behavior**: say what is different for users or callers, including anything that is now blocked, allowed or renamed.
- **Testing**: list the exact commands you ran and their results (passed, failed, count). Name the tests you added. Say which checks you did not run and why. Do not claim a check passed if you did not run it.
- **Risks and limits**: state known gaps, follow-ups, breaking changes and anything that may conflict with other open work.
- **Scope**: mention unrelated changes. Don't hide them, and keep them out of the PR where you can.
- Use exact numbers and names. Avoid vague phrases such as "various fixes", "minor updates" or "improved handling".
