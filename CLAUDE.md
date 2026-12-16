# Koliz agent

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
- In the final report, state which checks were run and show their results. If a check could not be run, say so and say why.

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
