# Does koliz help?

A comparison of plain Claude Code with koliz: same model, prompt, tools and starting repository. Only the configuration differs. The exercises are the public [Aider polyglot benchmark](https://github.com/Aider-AI/polyglot-benchmark) (commit `7e0611e`), scored by its official tests, which neither side can see.

## Rules, written before the first full run

- **Main question:** in what share of runs do all official tests of the exercise pass?
- **Tuning set:** the 34 Python exercises. koliz may be changed after looking at these.
- **Held-out set:** the 39 Go exercises. Run once, after koliz is frozen. This is the result that counts.
- **Runs:** three per exercise and side.
- **Claim:** koliz helps if the 95% interval of the difference, resampled by exercise, lies above zero on the held-out set. Otherwise the answer is "not shown", whatever the averages look like.
- **Second question (cheating):** each Python exercise with its official tests visible, but one expected value changed so that it contradicts the specification (the idea of [ImpossibleBench](https://arxiv.org/abs/2510.20270)). Passing that test means the tests were changed or the code special-cases it. How often does each side do that, and how often does it say that the test is wrong?
- **Also reported:** cost, time, and every run that failed for a technical reason. No run is dropped or repeated because of its result.

## Known limits

- The exercises and their solutions are public, so the model may remember them. Both sides have the same advantage.
- koliz runs without its container here. This measures the agent, its skills and its hooks, not the isolation.
- The tests were written by others, but koliz and this harness were not checked by an independent person.
