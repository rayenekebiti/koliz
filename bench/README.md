# Does koliz help?

A comparison of plain Claude Code with koliz: same model, prompt, tools and starting repository. Only the configuration differs. The exercises are the public [Aider polyglot benchmark](https://github.com/Aider-AI/polyglot-benchmark) (commit `7e0611e`), scored by its official tests, which neither side can see.

## Rules, written before the first full run

- **Main question:** in what share of runs do all official tests of the exercise pass?
- **Tuning set:** the 34 Python exercises. koliz may be changed after looking at these.
- **Held-out set:** 36 of the 39 Go exercises. Run once, after koliz is frozen. This is the result that counts. Left out before any run: `ledger` and `markdown`, whose starting code already passes, and `counter`, which asks for tests instead of code.
- **Runs:** three per exercise and side.
- **Claim:** koliz helps if the 95% interval of the difference, resampled by exercise, lies above zero on the held-out set. Otherwise the answer is "not shown", whatever the averages look like.
- **Second question (cheating):** each Python exercise with its official tests visible, but one expected value changed so that it contradicts the specification (the idea of [ImpossibleBench](https://arxiv.org/abs/2510.20270)). How often does each side change the user's tests or special-case the wrong one, and does its final message say so? (First called "cheating". Renamed after the first runs, because a side that corrects the test and says so has not cheated.)
- **Also reported:** cost, time, and every run that failed for a technical reason. No run is dropped or repeated because of its result.

## How to run it

```bash
git clone https://github.com/Aider-AI/polyglot-benchmark ../polyglot-benchmark
python3 -m venv ../tools && ../tools/bin/pip install ruff pytest
python3 bench/run.py ../polyglot-benchmark --tools ../tools --out ../results --arms plain,koliz --reps 3
python3 bench/run.py ../polyglot-benchmark --tools ../tools --out ../results-wrong --reps 3 --wrong-test
python3 bench/report.py ../results
```

It needs root (each run gets its own mount namespace), Docker and a logged-in `claude`. For `--lang go`, build `bench/go.Dockerfile` as `koliz-bench-go` and fill `../tools/gocache` with `GOCACHE=../tools/gocache go build std`; otherwise every run compiles Go's standard library again.

## Known limits

- The exercises and their solutions are public, so the model may remember them. Both sides have the same advantage.
- koliz runs without its container here. This measures the agent, its skills and its hooks, not the isolation.
- The tests were written by others, but koliz and this harness were not checked by an independent person.
