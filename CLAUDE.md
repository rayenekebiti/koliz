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
