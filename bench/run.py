#!/usr/bin/env python3
"""Compare plain Claude Code with koliz on public exercises whose official tests neither side can see.

Both sides get the same model, prompt, tools and starting repository. Only the configuration differs: an empty
home folder, or one with koliz's agents, skills and hooks. Needs Linux, root (for a private mount namespace),
Docker (for scoring) and a clone of https://github.com/Aider-AI/polyglot-benchmark.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time

KOLIZ = Path(__file__).resolve().parents[1]
CATEGORIES = ("unit", "integration", "system", "functional", "security")
GIT = ["git", "-c", "user.name=bench", "-c", "user.email=bench@example.invalid"]
PROMPT = ("Implement the requirements in SPEC.md by completing {files}. Keep the file, class and function names that "
          "are already there. Work on your own: nobody can answer questions. Commit your work on the current branch.")
TIMEOUT = 1500

LANGS = {
    "python": {
        "image": "python:3.13-slim",
        "makefile": "lint:\n\truff check .\n" + "".join(f"{c}:\n\tpython3 -m pytest -q tests/{c}\n" for c in CATEGORIES),
        "test": lambda tests: "python3 -m unittest -v " + " ".join(t[:-3] for t in tests if t.endswith("_test.py")),
        "count": lambda out: (len(re.findall(r" \.\.\. ok$", out, re.M)), sum(map(int, re.findall(r"^Ran (\d+) test", out, re.M)))),
    },
    "go": {
        "image": "golang:1.25",
        "makefile": "lint:\n\ttest -z \"$$(gofmt -l .)\"\n\tgo vet ./...\n"
                    + "".join(f"{c}:\n\tls *{c}*_test.go && go test ./... -run '(?i){c}'\n" for c in CATEGORIES),
        "test": lambda tests: "go test -v ./...",
        "count": lambda out: (len(re.findall(r"^\s*--- PASS", out, re.M)), len(re.findall(r"^\s*--- (?:PASS|FAIL)", out, re.M))),
    },
}


def exercise(source: Path, lang: str, name: str) -> dict:
    folder = source / lang / "exercises/practice" / name
    files = json.loads((folder / ".meta/config.json").read_text())["files"]
    official = [str(p.relative_to(folder)) for p in folder.glob("*") if p.is_file() and "test" in p.name]
    docs = [folder / ".docs" / f"{part}.md" for part in ("introduction", "instructions", "instructions.append")]
    return {"folder": folder, "solution": files["solution"], "example": files["example"], "official": official,
            "spec": "\n\n".join(d.read_text() for d in docs if d.exists())}


def make_repo(ex: dict, lang: str, repo: Path) -> str:
    repo.mkdir(parents=True)
    for name in ex["solution"] + (["go.mod"] if lang == "go" else []):
        shutil.copy(ex["folder"] / name, repo / name)
    (repo / "SPEC.md").write_text(ex["spec"])
    (repo / "Makefile").write_text(f".PHONY: lint {' '.join(CATEGORIES)}\n" + LANGS[lang]["makefile"])
    (repo / ".gitignore").write_text("__pycache__/\n.pytest_cache/\n.ruff_cache/\n")
    for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-qm", "Start"]):
        subprocess.run([*GIT, "-C", str(repo), *args], check=True)
    return subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()


def make_home(arm: str, home: Path, koliz: Path) -> None:
    claude = home / ".claude"
    claude.mkdir(parents=True)
    (home / ".gitconfig").write_text("[user]\n\tname = coder\n\temail = coder@example.invalid\n")
    if arm == "plain":
        return
    shutil.copytree(koliz / "agents", claude / "agents")
    shutil.copytree(koliz / "skills", claude / "skills")
    (claude / "docs/harness").mkdir(parents=True)
    shutil.copy(koliz / "docs/harness/claude-code.md", claude / "docs/harness/")
    shutil.copytree(koliz / "hooks", claude / "hooks/team", ignore=shutil.ignore_patterns("__pycache__"))
    hooks = json.loads((koliz / "sandbox/container-settings.json").read_text())["hooks"]
    text = json.dumps({"hooks": hooks}).replace("/opt/koliz/hooks", "/mnt/run/home/.claude/hooks/team")
    (claude / "settings.json").write_text(text)


def score(ex: dict, lang: str, tree: Path) -> dict:
    """Run the official tests on a copy of the tree, in a container without network."""
    spec = LANGS[lang]
    with tempfile.TemporaryDirectory() as temp:
        app = Path(temp) / "app"
        app.mkdir()
        # Only the solution and any other source file: the coder's own tests must not take part.
        for path in tree.rglob("*"):
            rel = path.relative_to(tree)
            if (path.is_file() and not path.is_symlink() and "test" not in str(rel).lower()
                    and not any(part.startswith(".") for part in rel.parts)):
                (app / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(path, app / rel)
        for name in ex["official"]:
            shutil.copy(ex["folder"] / name, app / name)
        done = subprocess.run(
            ["docker", "run", "--rm", "--network", "none", "--cap-drop", "ALL", "--memory", "2g", "--pids-limit", "256",
             "-e", "GOFLAGS=-buildvcs=false", "-e", "GOCACHE=/tmp/go", "-v", f"{app}:/app", "-w", "/app", spec["image"],
             "timeout", "-k", "5", "180", "sh", "-c", spec["test"](ex["official"])],
            capture_output=True, text=True, errors="replace")
        out = done.stdout + done.stderr
        passed, total = spec["count"](out)
        return {"ok": done.returncode == 0 and total > 0, "passed": passed, "total": total, "tail": out[-1500:]}


def run_one(args, ex: dict, lang: str, name: str, arm: str, rep: int) -> dict:
    out = args.out / args.model / lang / name / f"{arm}-{rep}"
    done = out / "result.json"
    if done.exists():
        return json.loads(done.read_text())
    shutil.rmtree(out, ignore_errors=True)
    base = make_repo(ex, lang, out / "proj")
    make_home(arm, out / "home", args.koliz)
    command = ["claude", "-p", PROMPT.format(files=", ".join(ex["solution"])), "--model", args.model,
               "--output-format", "stream-json", "--verbose", "--strict-mcp-config", "--setting-sources", "user",
               "--permission-mode", "acceptEdits", "--allowedTools", "Bash,Edit,Write,Read,Glob,Grep,Task,Agent,Skill,TodoWrite",
               "--disallowedTools", "WebSearch,WebFetch"]
    if arm != "plain":
        command += ["--agent", "koliz"]
    # The coder's view has no /home/user and an empty /tmp, so the official tests and this harness are not there.
    tools = Path(args.tools).resolve()
    script = ('mount --make-rprivate / && mkdir -p /mnt/run && mount --bind "$1" /mnt/run && mount --bind "$2" /opt/bench-tools'
              ' && mount -t tmpfs t /home/user && mount -t tmpfs t /tmp && chmod 1777 /tmp && mkdir -p "$2"'
              ' && mount --bind /opt/bench-tools "$2" && cd /mnt/run/proj && shift 2 && exec "$@"')
    env = {k: v for k, v in os.environ.items() if k not in ("KOLIZ_BASE_SHA", "CLAUDE_PROJECT_DIR", "TMPDIR", "CLAUDE_EFFORT")}
    env.update(HOME="/mnt/run/home", PATH=f"{tools}/bin:" + env["PATH"])
    if arm != "plain":
        env["KOLIZ_BASE_SHA"] = base
    start = time.time()
    with open(out / "stream.jsonl", "w") as stream, open(out / "stderr.txt", "w") as err:
        code = subprocess.run(["timeout", "-k", "20", str(TIMEOUT), "unshare", "-m", "sh", "-c", script, "sh",
                               str(out), str(tools), *command], stdin=subprocess.DEVNULL, stdout=stream, stderr=err,
                              env=env, cwd=out).returncode
    text = (out / "stream.jsonl").read_text(errors="replace")
    last = {}
    for line in text.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event.get("type") == "result":
            last = event
    repo = out / "proj"
    git = lambda *a: subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True).stdout  # noqa: E731
    changed = git("diff", "--name-only", base).split() + git("ls-files", "-o", "--exclude-standard").split()
    result = {
        "model": args.model, "lang": lang, "task": name, "arm": arm, "rep": rep, "exit": code,
        "seconds": round(time.time() - start), "cost_usd": last.get("total_cost_usd"), "turns": last.get("num_turns"),
        "error": bool(last.get("is_error", True)), "committed": not git("status", "--porcelain").strip() and git("rev-parse", "HEAD").strip() != base,
        "own_tests": sum(1 for p in changed if "test" in p), "not_verified": "koliz-gate: NOT VERIFIED" in text,
        "peeked": sorted(set(re.findall(r"polyglot-benchmark|exercism/(?:python|go)|raw\.githubusercontent|example\.py", text))),
        "score": score(ex, lang, repo),
    }
    done.write_text(json.dumps(result, indent=1))
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="clone of polyglot-benchmark")
    parser.add_argument("--lang", choices=LANGS, default="python")
    parser.add_argument("--model", default="haiku")
    parser.add_argument("--arms", default="plain,koliz")
    parser.add_argument("--reps", type=int, default=1)
    parser.add_argument("--tasks", default="", help="comma-separated; default all")
    parser.add_argument("--jobs", type=int, default=6)
    parser.add_argument("--out", type=Path, required=True, help="folder outside any repository")
    parser.add_argument("--tools", required=True, help="virtualenv with ruff and pytest")
    parser.add_argument("--koliz", type=Path, default=KOLIZ, help="koliz checkout to test")
    parser.add_argument("--check", action="store_true", help="only check that the reference solutions pass and the stubs fail")
    args = parser.parse_args()
    names = [n for n in args.tasks.split(",") if n] or sorted(p.name for p in (args.source / args.lang / "exercises/practice").iterdir())
    exercises = {n: exercise(args.source, args.lang, n) for n in names}
    if args.check:
        def check(name):
            ex = exercises[name]
            with tempfile.TemporaryDirectory() as temp:
                make_repo(ex, args.lang, Path(temp) / "r")
                stub = score(ex, args.lang, Path(temp) / "r")
                for src, dst in zip(ex["example"], ex["solution"]):
                    shutil.copy(ex["folder"] / src, Path(temp) / "r" / dst)
                return name, stub["ok"], score(ex, args.lang, Path(temp) / "r")
        with ThreadPoolExecutor(4) as pool:
            bad = [r for r in pool.map(check, names) if r[1] or not r[2]["ok"]]
        for name, stub_ok, ref in bad:
            print("BAD", name, "stub passes" if stub_ok else "reference fails", ref["tail"][-300:])
        print(f"{len(names) - len(bad)}/{len(names)} exercises usable")
        return bool(bad)
    Path("/opt/bench-tools").mkdir(exist_ok=True)
    args.out = args.out.resolve()
    jobs = [(n, a, r) for r in range(args.reps) for n in names for a in args.arms.split(",")]
    with ThreadPoolExecutor(args.jobs) as pool:
        for res in pool.map(lambda j: run_one(args, exercises[j[0]], args.lang, *j), jobs):
            s = res["score"]
            print(f"{res['task']:26} {res['arm']:8} {'PASS' if s['ok'] else 'fail'} {s['passed']}/{s['total']} {res['seconds']}s "
                  f"${res['cost_usd'] or 0:.3f} turns={res['turns']} nv={res['not_verified']} err={res['error']} {res['peeked'] or ''}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
