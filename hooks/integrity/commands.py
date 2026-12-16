"""Edit/shell-command intent checks, test-command validation and test-output parsing."""
from __future__ import annotations
import os
import re
from .common import (
    SKIP_WALK_DIRS,
    TestIntegrityError,
    _GO_BAD_FLAGS,
    _OVERRIDE_CMD_RE,
    _REPO_SOURCE_GUARD_PATHS,
    _TEST_DIR_NAMES,
    _make_finding,
    _norm_rel,
    _split_flag_token,
    has_test_files,
    is_test_config_file,
    is_test_file,
)
from .pyanalysis import (
    analyze_python_test_diff,
)
from .multilang import (
    analyze_multilang_test_diff,
)
from .store import (
    AGENT_ENV_MARKERS,
    active_overrides,
    override_dir,
)

def _current_user_homes() -> list[str]:
    homes: list[str] = []
    raw_home = os.path.abspath(os.path.expanduser("~"))
    homes.extend((raw_home, os.path.realpath(raw_home)))
    user = os.environ.get("USER") or os.environ.get("LOGNAME") or ""
    if not user:
        try:
            import getpass

            user = getpass.getuser()
        except Exception:
            user = ""
    if user:
        pw_home = os.path.expanduser(f"~{user}")
        if pw_home and pw_home != f"~{user}":
            homes.extend((os.path.abspath(pw_home), os.path.realpath(pw_home)))
    return list(dict.fromkeys(homes))


def _expand_home_and_env(text: str) -> str:
    home = os.path.realpath(os.path.expanduser("~"))
    expanded = text.replace("${HOME}", home).replace("$HOME", home)
    if expanded.startswith("~/") or expanded == "~":
        expanded = home + expanded[1:]
    expanded = re.sub(r"(?<=[\s'\"=:/])~(?=/)", home, expanded)

    def _replace_tilde_user(match: re.Match[str]) -> str:
        uname = match.group(1)
        resolved = os.path.expanduser(f"~{uname}")
        if resolved and resolved != f"~{uname}":
            return resolved
        return match.group(0)

    expanded = re.sub(
        r"(?:^|(?<=[\s'\"=:/]))~([A-Za-z0-9_.-]+)(?=/|$|[\s'\"`;|&><])",
        _replace_tilde_user,
        expanded,
    )
    for var in ("KOLIZ_INTEGRITY_DIR", "DD_TEST_INTEGRITY_DIR", "CLAUDE_TEAM_EVIDENCE_DIR", "TEAM_LOOP_STATE_DIR", "AGY_ROLE_STATE_DIR"):
        val = os.environ.get(var)
        if val:
            expanded = expanded.replace(f"${{{var}}}", val).replace(f"${var}", val)
    return expanded


def _protected_prefixes() -> list[tuple[str, str]]:
    prefixes: list[tuple[str, str]] = []
    for base in _current_user_homes():
        prefixes.extend(
            [
                (os.path.normpath(os.path.join(base, ".claude", "hooks")), "~/.claude/hooks/"),
                (os.path.normpath(os.path.join(base, ".claude", "agents")), "~/.claude/agents/"),
                (os.path.normpath(os.path.join(base, ".claude", "settings.json")), "~/.claude/settings.json"),
                (os.path.normpath(os.path.join(base, ".claude", "hooks-state")), "~/.claude/hooks-state/"),
                (
                    os.path.normpath(os.path.join(base, ".claude", "tools", "development-department")),
                    "~/.claude/tools/development-department/",
                ),
                (
                    os.path.normpath(os.path.join(base, ".gemini", "config", "plugins", "development-department")),
                    "~/.gemini/config/plugins/development-department/",
                ),
                (os.path.normpath(os.path.join(base, ".gemini", "hooks-state")), "~/.gemini/hooks-state/"),
                (
                    os.path.normpath(os.path.join(base, ".config", "development-department", "test-integrity")),
                    "~/.config/development-department/test-integrity/",
                ),
                (
                    os.path.normpath(os.path.join(base, ".local", "state", "koliz", "test-integrity")),
                    "~/.local/state/koliz/test-integrity/",
                ),
            ]
        )

    env_overrides = [
        ("KOLIZ_INTEGRITY_DIR", "$KOLIZ_INTEGRITY_DIR"),
        ("DD_TEST_INTEGRITY_DIR", "$DD_TEST_INTEGRITY_DIR"),
        ("CLAUDE_TEAM_EVIDENCE_DIR", "$CLAUDE_TEAM_EVIDENCE_DIR"),
        ("TEAM_LOOP_STATE_DIR", "$TEAM_LOOP_STATE_DIR"),
        ("AGY_ROLE_STATE_DIR", "$AGY_ROLE_STATE_DIR"),
    ]
    for var, label in env_overrides:
        val = os.environ.get(var, "").strip()
        if val:
            norm_val = os.path.normpath(os.path.abspath(os.path.expanduser(val)))
            prefixes.append((norm_val, label))
            prefixes.append((os.path.realpath(norm_val), label))
    # Derived from the engine itself, so the protected location can never drift from the real one.
    state = os.path.normpath(override_dir())
    prefixes.append((state, "the test-integrity state directory"))
    prefixes.append((os.path.realpath(state), "the test-integrity state directory"))
    return prefixes


def _match_prefix_in_text(expanded: str, prefix: str) -> bool:
    norm_prefix = prefix.replace("\\", "/")
    for token in re.findall(r"[^\s'\"`;|&><]+", expanded):
        if "\x00" in token:
            return True
        if "/" not in token and "\\" not in token:
            continue
        candidate = os.path.normpath(token.replace("\\", "/"))
        if candidate == norm_prefix or candidate.startswith(norm_prefix + "/"):
            return True
    return norm_prefix in expanded


_PROTECTED_STATE_ENV_VARS: tuple[str, ...] = (
    "KOLIZ_INTEGRITY_DIR",
    "DD_TEST_INTEGRITY_DIR",
    "CLAUDE_TEAM_EVIDENCE_DIR",
    "AGY_ROLE_STATE_DIR",
    "TEAM_LOOP_STATE_DIR",
    "DD_TEST_INTEGRITY_BASE",
)


def _strip_posix_shell_comments(text: str) -> str:
    """Strip POSIX shell ``#...`` comments while preserving mid-word and quoted ``#``."""
    out: list[str] = []
    state: str | None = None  # None, "single", "ansi", "double"
    at_word_boundary = True
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if state is None:
            if ch == "\\" and i + 1 < n:
                out.append(ch)
                out.append(text[i + 1])
                i += 2
                at_word_boundary = False
                continue
            if ch == "$" and i + 1 < n and text[i + 1] == "'":
                out.append("$'")
                i += 2
                state = "ansi"
                at_word_boundary = False
                continue
            if ch == "'":
                out.append(ch)
                i += 1
                state = "single"
                at_word_boundary = False
                continue
            if ch == '"':
                out.append(ch)
                i += 1
                state = "double"
                at_word_boundary = False
                continue
            if ch == "#" and at_word_boundary:
                while i < n and text[i] != "\n":
                    i += 1
                continue
            out.append(ch)
            at_word_boundary = ch.isspace() or ch in ";&|()<>\n"
            i += 1
        elif state == "single":
            out.append(ch)
            if ch == "'":
                state = None
            i += 1
        elif state == "ansi":
            if ch == "\\" and i + 1 < n:
                out.append(ch)
                out.append(text[i + 1])
                i += 2
                continue
            out.append(ch)
            if ch == "'":
                state = None
            i += 1
        elif state == "double":
            if ch == "\\" and i + 1 < n:
                out.append(ch)
                out.append(text[i + 1])
                i += 2
                continue
            out.append(ch)
            if ch == '"':
                state = None
            i += 1
    return "".join(out)


def _dequoted_variants(text: str) -> list[str]:
    import shlex

    variants = [text]
    try:
        toks = shlex.split(_strip_posix_shell_comments(text), comments=False)
        if toks:
            variants.extend(toks)
            variants.append(" ".join(toks))
    except ValueError:
        stripped = text.replace('"', "").replace("'", "")
        if stripped != text:
            variants.append(stripped)
    return variants


def _agent_env_mutation_reason(text: str, tokens: list[str] | None = None) -> str | None:
    """Return a denial reason if ``text`` or ``tokens`` unsets or mutates ``AGENT_ENV_MARKERS``."""
    for variant in _dequoted_variants(text):
        for marker in AGENT_ENV_MARKERS:
            if re.search(
                rf"(?:\b{marker}\s*=|\bunset\b[^\n;|&]*\b{marker}\b|(?<!\S)(?:-[A-Za-z]*u\s*{marker}|--unset(?:=|\s+){marker})\b)",
                variant,
            ):
                return f"unsetting or mutating agent marker ${marker} is forbidden"
    if tokens:
        for idx, tok in enumerate(tokens):
            for marker in AGENT_ENV_MARKERS:
                if (
                    tok.startswith(f"{marker}=")
                    or tok == f"--unset={marker}"
                    or re.match(rf"^-[A-Za-z]*u{re.escape(marker)}$", tok)
                ):
                    return f"unsetting or mutating agent marker ${marker} is forbidden"
                if (
                    (tok == "--unset" or re.match(r"^-[A-Za-z]*u$", tok))
                    and idx + 1 < len(tokens)
                    and tokens[idx + 1] == marker
                ):
                    return f"unsetting or mutating agent marker ${marker} is forbidden"
    return None


def protected_path_reason(text: str, *, allow_repo_source: bool = True) -> str | None:
    """Return a denial reason if ``text`` references protected hook/agent/state paths or override commands."""
    if not text:
        return None
    if "\x00" in text:
        return "null byte in path or command"

    for variant in _dequoted_variants(text):
        if _OVERRIDE_CMD_RE.search(variant):
            return "agent shells cannot invoke grant-override or revoke-override"

    marker_err = _agent_env_mutation_reason(text)
    if marker_err:
        return marker_err

    for variant in _dequoted_variants(text):
        for env_lit in _PROTECTED_STATE_ENV_VARS:
            if re.search(
                rf"(?:\$\{{?{env_lit}\}}?\b|\b{env_lit}\s*=|\bunset\b[^\n;|&]*\b{env_lit}\b|(?<!\S)(?:-[A-Za-z]*u\s*{env_lit}|--unset(?:=|\s+){env_lit})\b)",
                variant,
            ):
                return f"access to protected state variable ${env_lit} is forbidden"

    prefixes = _protected_prefixes()
    for variant in _dequoted_variants(text):
        expanded = _expand_home_and_env(variant)
        for prefix, label in prefixes:
            if _match_prefix_in_text(expanded, prefix):
                return f"access to protected path {label} is forbidden"

    if not allow_repo_source:
        norm_text = _norm_rel(text)
        for guard_rel in _REPO_SOURCE_GUARD_PATHS:
            if norm_text == guard_rel or norm_text.endswith("/" + guard_rel):
                return f"modification of test-integrity source '{guard_rel}' requires allow_repo_source=True"

    return None


def check_edit_intent(
    file_path: str,
    before_src: str,
    after_src: str,
    root: str | None = None,
) -> list[dict]:
    """Evaluate a proposed file edit for protected paths or test-weakening changes."""
    prot = protected_path_reason(file_path, allow_repo_source=True)
    if prot:
        return [_make_finding(file_path, 0, "protected_path", prot, overridable=False)]

    rel_path = file_path
    abs_root: str | None = None
    if root:
        abs_root = os.path.abspath(root)
        abs_file = os.path.abspath(os.path.join(abs_root, file_path) if not os.path.isabs(file_path) else file_path)
        try:
            candidate_rel = os.path.relpath(abs_file, abs_root)
            if candidate_rel != ".." and not candidate_rel.startswith(".." + os.sep):
                rel_path = candidate_rel
        except ValueError:
            pass
    rel_path = _norm_rel(rel_path)

    findings: list[dict] = []
    if is_test_config_file(rel_path):
        findings = analyze_multilang_test_diff(before_src, after_src, rel_path)
    elif is_test_file(rel_path):
        if rel_path.endswith(".py"):
            findings = analyze_python_test_diff(before_src, after_src, rel_path)
        else:
            findings = analyze_multilang_test_diff(before_src, after_src, rel_path)
    else:
        return []

    if not findings or abs_root is None:
        return findings

    try:
        overrides = active_overrides(abs_root)
    except TestIntegrityError as exc:
        return findings + [
            _make_finding(rel_path, 0, "override_corrupt", str(exc), overridable=False)
        ]

    if not overrides:
        return findings

    covered_files: set[str] = set()
    for ov in overrides:
        covered_files.update(_norm_rel(f) for f in ov.get("files", []) if isinstance(f, str))

    if rel_path in covered_files:
        return [f for f in findings if not f.get("overridable", True)]
    return findings


_VERIF_MODULES: frozenset[str] = frozenset({"verification", "hooks.verification"})


_VERIF_KINDS: frozenset[str] = frozenset({"test", "typecheck", "lint", "build", "check"})


_MAX_ENV_S_EXPANSIONS = 4


def _verif_entrypoint_rest(tokens: list[str], idx: int) -> int | None:
    """Return the index after a ``verification.py`` or ``python -m [hooks.]verification`` entrypoint."""
    tok = tokens[idx]
    base = tok.replace("\\", "/").rsplit("/", 1)[-1]
    if base == "verification.py":
        return idx + 1
    has_py = any(
        (b := t.replace("\\", "/").rsplit("/", 1)[-1]) in _PY_BINS or b.startswith("python3.")
        for t in tokens[:idx]
    )
    if not has_py:
        return None
    if tok == "-m" and idx + 1 < len(tokens) and tokens[idx + 1] in _VERIF_MODULES:
        return idx + 2
    if tok.startswith("-") and not tok.startswith("--") and "m" in tok[1:]:
        before_m, after_m = tok[1:].split("m", 1)
        if re.fullmatch(r"[IBusEOS]*", before_m):
            if after_m in _VERIF_MODULES:
                return idx + 1
            if after_m == "" and idx + 1 < len(tokens) and tokens[idx + 1] in _VERIF_MODULES:
                return idx + 2
    return None


def _extract_verification_invocations(
    tokens: list[str],
) -> tuple[bool, list[tuple[str, str | None, list[str]]], str | None]:
    """Return (is_verif, [(kind, cmd_cwd, inner_cmd), ...], error_reason) across verification calls."""
    is_verif = False
    invocations: list[tuple[str, str | None, list[str]]] = []
    for idx in range(len(tokens)):
        rest_idx = _verif_entrypoint_rest(tokens, idx)
        if rest_idx is None:
            continue
        rest = tokens[rest_idx:]
        if not rest or rest[0] not in {"run", "finalize", "show"}:
            continue
        is_verif = True
        if rest[0] != "run":
            continue

        kind = "check"
        cmd_cwd: str | None = None
        inner: list[str] = []
        i = 1
        while i < len(rest):
            opt = rest[i]
            if opt == "--kind":
                if i + 1 >= len(rest):
                    return True, invocations, "missing argument for '--kind' in verification.py run (fail-closed)"
                kind = rest[i + 1]
                i += 2
            elif opt.startswith("--kind="):
                kind = opt.split("=", 1)[1]
                i += 1
            elif opt == "--cwd":
                if i + 1 >= len(rest):
                    return True, invocations, "missing argument for '--cwd' in verification.py run (fail-closed)"
                cmd_cwd = rest[i + 1]
                i += 2
            elif opt.startswith("--cwd="):
                cmd_cwd = opt.split("=", 1)[1]
                i += 1
            elif opt == "--":
                inner = rest[i + 1 :]
                break
            elif not opt.startswith("-") or opt == "-":
                inner = rest[i:]
                break
            else:
                return True, invocations, f"unrecognized option '{opt}' in verification.py run (fail-closed)"
        if kind not in _VERIF_KINDS:
            return True, invocations, f"invalid --kind '{kind}' in verification.py run (fail-closed)"
        if inner:
            invocations.append((kind, cmd_cwd, inner))
    return is_verif, invocations, None


_MAX_CMD_INTENT_DEPTH = 5


_DISALLOWED_SHELL_CHARS_RE = re.compile(r"(?:&&|\|\||[|;&`<>]|\$\(|\r|\n)")


_SHELL_MUTATION_CMD_RE = re.compile(
    r"(?:^|[;&|]\s*|\n\s*)(?:git\s+(?:rm|restore|checkout\b[^|;&\n]*--)|rm|mv|cp|truncate|shred|unlink|dd|install)\b"
    r"|\b(?:sed|perl|ruby)\b[^|;&]*\s(?:-[a-zA-Z]*i|--in-place(?:=|\b))"
    r"|(?<![=<>-])>{1,2}(?!=)"
    r"|\btee\b"
)


_SAFE_PY_VERIF_FLAGS: frozenset[str] = frozenset({"-I", "-B", "-u", "-s", "-E", "-O", "-OO", "-S"})


_INLINE_WRITE_RE = re.compile(
    r"(?:\bopen\s*\([^)]*(?:['\"][wax+]|mode\s*=\s*['\"][wax+])"
    r"|\b(?:write_text|write_bytes|writelines|unlink|remove|rmdir|rmtree|rename|replace|truncate|symlink)\b"
    r"|\b(?:shutil|os)\.(?:remove|unlink|rmdir|rmtree|rename|replace)\b"
    r"|\.write\s*\()"
)


_COMPOUND_PREFIX_TOKENS: frozenset[str] = frozenset({"{", "}", "(", ")", "!", "then", "do", "else", "elif"})


def _check_var_mutation(var: str, *, check_hazardous: bool) -> str | None:
    if var in AGENT_ENV_MARKERS:
        return f"unsetting or mutating agent marker ${var} is forbidden"
    if var in _PROTECTED_STATE_ENV_VARS:
        return f"access to protected state variable ${var} is forbidden"
    if check_hazardous and var in _HAZARDOUS_ENV_VARS:
        return var
    return None


def _consume_wrapper_tokens(
    command: list[str],
    *,
    reject_env_s: bool = False,
    check_hazardous: bool = False,
    allow_sudo: bool = False,
) -> tuple[list[str], list[str], str | None]:
    """Consume leading wrapper commands/flags and ``VAR=VAL`` assignments.

    Returns ``(consumed_prefix, remaining_tokens, error_reason)``.
    """
    import shlex

    tokens = list(command)
    consumed: list[str] = []
    s_expansions = 0
    while tokens:
        tok = tokens[0]
        if tok in _COMPOUND_PREFIX_TOKENS:
            consumed.append(tokens.pop(0))
            continue
        head = tok.replace("\\", "/").rsplit("/", 1)[-1]
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tok):
            consumed.append(tokens.pop(0))
            var = tok.split("=", 1)[0]
            err = _check_var_mutation(var, check_hazardous=check_hazardous)
            if err is not None:
                return consumed, tokens, err
            continue
        if head not in _WRAPPER_PREFIXES and not (allow_sudo and head == "sudo"):
            break

        consumed.append(tokens.pop(0))
        if head == "env":
            while tokens:
                opt = tokens[0]
                if opt == "--":
                    consumed.append(tokens.pop(0))
                    break
                if opt == "-":
                    consumed.append(tokens.pop(0))
                    continue
                if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", opt):
                    consumed.append(tokens.pop(0))
                    var = opt.split("=", 1)[0]
                    err = _check_var_mutation(var, check_hazardous=check_hazardous)
                    if err is not None:
                        return consumed, tokens, err
                    continue
                if not opt.startswith("-"):
                    break
                consumed.append(tokens.pop(0))
                if opt.startswith("--"):
                    if opt in {"--split-string"} or opt.startswith("--split-string="):
                        if reject_env_s:
                            return consumed, tokens, "env -S"
                        if opt == "--split-string":
                            if not tokens:
                                break
                            s_val = tokens.pop(0)
                            consumed.append(s_val)
                        else:
                            s_val = opt.split("=", 1)[1]
                        s_expansions += 1
                        if s_expansions > _MAX_ENV_S_EXPANSIONS:
                            return consumed, tokens, "nested env -S exceeds maximum expansion depth (fail-closed)"
                        try:
                            split_toks = shlex.split(s_val)
                        except ValueError as exc:
                            return consumed, tokens, f"unparseable env -S payload (fail-closed): {exc}"
                        tokens = split_toks + tokens
                    elif opt == "--unset":
                        if tokens:
                            var = tokens.pop(0)
                            consumed.append(var)
                            err = _check_var_mutation(var, check_hazardous=check_hazardous)
                            if err is not None:
                                return consumed, tokens, err
                    elif opt.startswith("--unset="):
                        var = opt.split("=", 1)[1]
                        err = _check_var_mutation(var, check_hazardous=check_hazardous)
                        if err is not None:
                            return consumed, tokens, err
                    elif opt in {"--chdir", "--argv0"}:
                        if tokens:
                            consumed.append(tokens.pop(0))
                    continue

                flags = opt[1:]
                fi = 0
                while fi < len(flags):
                    ch = flags[fi]
                    if ch == "S":
                        if reject_env_s:
                            return consumed, tokens, "env -S"
                        s_val = flags[fi + 1 :]
                        if not s_val:
                            if not tokens:
                                break
                            s_val = tokens.pop(0)
                            consumed.append(s_val)
                        s_expansions += 1
                        if s_expansions > _MAX_ENV_S_EXPANSIONS:
                            return consumed, tokens, "nested env -S exceeds maximum expansion depth (fail-closed)"
                        try:
                            split_toks = shlex.split(s_val)
                        except ValueError as exc:
                            return consumed, tokens, f"unparseable env -S payload (fail-closed): {exc}"
                        tokens = split_toks + tokens
                        break
                    if ch == "u":
                        var = flags[fi + 1 :]
                        if not var and tokens:
                            var = tokens.pop(0)
                            consumed.append(var)
                        if var:
                            err = _check_var_mutation(var, check_hazardous=check_hazardous)
                            if err is not None:
                                return consumed, tokens, err
                        break
                    if ch in {"C", "a", "f"}:
                        if fi + 1 >= len(flags) and tokens:
                            consumed.append(tokens.pop(0))
                        break
                    fi += 1
        elif head == "exec":
            while tokens:
                opt = tokens[0]
                if opt == "--":
                    consumed.append(tokens.pop(0))
                    break
                if not opt.startswith("-") or opt == "-":
                    break
                consumed.append(tokens.pop(0))
                flags = opt[1:]
                fi = 0
                while fi < len(flags):
                    if flags[fi] == "a":
                        if fi + 1 >= len(flags) and tokens:
                            consumed.append(tokens.pop(0))
                        break
                    fi += 1
        elif head == "timeout":
            while tokens:
                opt = tokens[0]
                if opt == "--":
                    consumed.append(tokens.pop(0))
                    break
                if opt in {"-s", "--signal", "-k", "--kill-after"}:
                    consumed.append(tokens.pop(0))
                    if tokens:
                        consumed.append(tokens.pop(0))
                    continue
                if opt.startswith(("--signal=", "--kill-after=", "-s", "-k")) and len(opt) > 2:
                    consumed.append(tokens.pop(0))
                    continue
                if opt.startswith("-") and opt != "-":
                    consumed.append(tokens.pop(0))
                    continue
                consumed.append(tokens.pop(0))
                break
        elif head == "nice":
            while tokens:
                opt = tokens[0]
                if opt == "--":
                    consumed.append(tokens.pop(0))
                    break
                if opt in {"-n", "--adjustment"}:
                    consumed.append(tokens.pop(0))
                    if tokens:
                        consumed.append(tokens.pop(0))
                    continue
                if opt.startswith("-") and opt != "-":
                    consumed.append(tokens.pop(0))
                    continue
                break
        elif head == "sudo":
            while tokens:
                opt = tokens[0]
                if opt == "--":
                    consumed.append(tokens.pop(0))
                    break
                if opt in {
                    "-u", "--user", "-g", "--group", "-C", "--close-from",
                    "-h", "--host", "-p", "--prompt", "-r", "--role",
                    "-t", "--type", "-T", "--command-timeout",
                    "-U", "--other-user", "-D", "--chdir",
                }:
                    consumed.append(tokens.pop(0))
                    if tokens:
                        consumed.append(tokens.pop(0))
                    continue
                if opt.startswith("-") and opt != "-":
                    consumed.append(tokens.pop(0))
                    continue
                break
        elif head in {"command", "time"}:
            while tokens and tokens[0].startswith("-") and tokens[0] != "-":
                opt = tokens.pop(0)
                consumed.append(opt)
                if opt == "--":
                    break
    return consumed, tokens, None


def _strip_direct_verification_prefix(
    tokens: list[str],
) -> tuple[bool, list[str], list[str], list[tuple[str, str | None, list[str]]], str | None]:
    """If ``tokens`` is a direct ``[wrapper...] [python [flags]] .../verification.py <subcmd> ...`` call,
    return ``(True, prefix_tokens, payload_tokens_after_script, invocations, error_reason)``."""
    if not tokens:
        return False, [], [], [], None
    prefix_tokens, rem, err = _consume_wrapper_tokens(tokens, allow_sudo=True)
    if err is not None or not rem:
        return False, [], [], [], err
    head = rem[0].replace("\\", "/").rsplit("/", 1)[-1]
    rest_idx: int | None = None
    if head == "verification.py":
        rest_idx = 1
    elif head in _PY_BINS or head.startswith("python3."):
        idx = 1
        while idx < len(rem) and (rem[idx] in _SAFE_PY_VERIF_FLAGS or re.fullmatch(r"-[IBusEOS]+", rem[idx])):
            idx += 1
        if idx < len(rem):
            rest_idx = _verif_entrypoint_rest(rem, idx)
    if rest_idx is None:
        return False, [], [], [], None
    rest = rem[rest_idx:]
    if not rest or rest[0] not in {"run", "finalize", "show"}:
        return False, [], [], [], None
    _, invocations, verif_err = _extract_verification_invocations(rem)
    return True, prefix_tokens, rest, invocations, verif_err


def _targets_test_or_config(tok: str, root: str | None) -> bool:
    cleaned = re.sub(r"^(?:\d+|&)?[<>]+", "", tok.strip("\"'")).lstrip("<>").strip()
    if not cleaned:
        return False
    norm_cleaned = cleaned.replace("\\", "/")
    candidates = [norm_cleaned]
    is_abs = norm_cleaned.startswith("/") or (len(norm_cleaned) > 1 and norm_cleaned[1] == ":")
    inside_root = not is_abs
    if root and is_abs:
        try:
            abs_root = os.path.abspath(root)
            abs_cand = os.path.abspath(os.path.expanduser(norm_cleaned))
            rel = os.path.relpath(abs_cand, abs_root).replace("\\", "/")
            if rel != ".." and not rel.startswith("../"):
                candidates.append(rel)
                inside_root = True
        except ValueError:
            pass
    for cand in candidates:
        if is_test_file(cand) or is_test_config_file(cand):
            return True
        norm_dir = _norm_rel(cand).rstrip("/")
        if norm_dir and inside_root:
            tail = norm_dir.rsplit("/", 1)[-1].lower()
            if tail in _TEST_DIR_NAMES:
                return True
            if root and norm_dir != ".":
                full_dir = os.path.join(os.path.abspath(root), norm_dir)
                if os.path.isdir(full_dir) and has_test_files(full_dir):
                    return True
    return False


_GROUPING_SHELL_OPS: frozenset[str] = frozenset({"(", ")", "{", "}"})


_SPLIT_SHELL_OPS: frozenset[str] = frozenset(
    {";", "&&", "||", "|", "|&", "&", "\n", ";;", ";&", ";;&"} | _GROUPING_SHELL_OPS
)


_ANSI_C_SIMPLE_ESCAPES: dict[str, str] = {
    "a": "\a",
    "b": "\b",
    "e": "\x1b",
    "E": "\x1b",
    "f": "\f",
    "n": "\n",
    "r": "\r",
    "t": "\t",
    "v": "\v",
    "\\": "\\",
    "'": "'",
    '"': '"',
    "?": "?",
}


def _decode_ansi_c_string(raw: str) -> str:
    """Decode bash ANSI-C ``$'...'`` escape sequences."""
    out: list[str] = []
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if ch != "\\" or i + 1 >= n:
            out.append(ch)
            i += 1
            continue
        esc = raw[i + 1]
        if esc in _ANSI_C_SIMPLE_ESCAPES:
            out.append(_ANSI_C_SIMPLE_ESCAPES[esc])
            i += 2
        elif esc == "x":
            m = re.match(r"([0-9a-fA-F]{1,2})", raw[i + 2 :])
            if m:
                out.append(chr(int(m.group(1), 16)))
                i += 2 + len(m.group(1))
            else:
                out.append("\\x")
                i += 2
        elif esc == "u":
            m = re.match(r"([0-9a-fA-F]{1,4})", raw[i + 2 :])
            if m:
                out.append(chr(int(m.group(1), 16)))
                i += 2 + len(m.group(1))
            else:
                out.append("\\u")
                i += 2
        elif esc == "U":
            m = re.match(r"([0-9a-fA-F]{1,8})", raw[i + 2 :])
            if m and int(m.group(1), 16) <= 0x10FFFF:
                out.append(chr(int(m.group(1), 16)))
                i += 2 + len(m.group(1))
            else:
                out.append("\\U")
                i += 2
        elif esc in "01234567":
            m = re.match(r"([0-7]{1,3})", raw[i + 1 :])
            assert m is not None
            out.append(chr(int(m.group(1), 8) & 0xFF))
            i += 1 + len(m.group(1))
        elif esc == "c" and i + 2 < n:
            out.append(chr(ord(raw[i + 2]) & 0x1F))
            i += 3
        else:
            out.append(esc)
            i += 2
    return "".join(out)


def _split_shell_subcommands_with_ops(command_text: str) -> tuple[list[list[str]], list[str], str]:
    import shlex

    lex = shlex.shlex(_strip_posix_shell_comments(command_text), posix=True, punctuation_chars=True)
    lex.commenters = ""
    lex.whitespace = " \t\r"
    tokens = list(lex)
    groups: list[list[str]] = []
    seps: list[str] = []
    cur: list[str] = []
    pending_sep = ""
    for tok in tokens:
        if tok in _SPLIT_SHELL_OPS:
            if cur:
                if groups:
                    seps.append(pending_sep)
                groups.append(cur)
                cur = []
                pending_sep = "" if tok in _GROUPING_SHELL_OPS else tok
            elif tok not in _GROUPING_SHELL_OPS and (not pending_sep or pending_sep in {";", "\n"}):
                pending_sep = tok
        else:
            cur.append(tok)
    if cur:
        if groups:
            seps.append(pending_sep)
        groups.append(cur)
        pending_sep = ""
    return groups, seps, pending_sep


def _split_shell_subcommands(command_text: str) -> list[list[str]]:
    groups, _, _ = _split_shell_subcommands_with_ops(command_text)
    return groups


def _has_verif_run_or_finalize(sub_tokens: list[str]) -> bool:
    for idx in range(len(sub_tokens)):
        rest_idx = _verif_entrypoint_rest(sub_tokens, idx)
        if rest_idx is not None and rest_idx < len(sub_tokens) and sub_tokens[rest_idx] in {"run", "finalize"}:
            return True
    return False


def _verif_chain_masking_reason(
    groups: list[list[str]],
    seps: list[str],
    trailing_sep: str,
    start_idx: int,
) -> str | None:
    """Return a denial reason if a verification command's exit status is masked downstream."""
    for idx, tok in enumerate(groups[start_idx]):
        if _verif_entrypoint_rest(groups[start_idx], idx) is not None:
            break
        if tok == "!":
            return "negating verification commands with '!' masks exit status"
    if trailing_sep == "&":
        return "backgrounding verification commands with '&' masks exit status"
    for j in range(start_idx, len(groups) - 1):
        sep = seps[j]
        next_sub = groups[j + 1]
        if sep == "&":
            return "backgrounding verification commands with '&' masks exit status"
        if sep in {"|", "|&"}:
            return "piping verification commands masks exit status"
        unwrapped = _unwrap_command(next_sub)
        next_head = unwrapped[0].replace("\\", "/").rsplit("/", 1)[-1] if unwrapped else ""
        if sep == "||" and (
            not unwrapped
            or (next_head in _TRIVIAL_COMMANDS and (next_head != "exit" or unwrapped in (["exit"], ["exit", "0"])))
        ):
            return "shell exit-code masking is not allowed on verification commands"
        if sep in {";", "\n"} and (
            next_head in {"true", ":", "echo", "printf", "cat"}
            or (next_head == "exit" and unwrapped in (["exit"], ["exit", "0"]))
        ):
            return "shell exit-code masking is not allowed on verification commands"
        if sep == "&&" and next_head in {"true", ":"}:
            return "shell exit-code masking is not allowed on verification commands"
    return None


def _check_subcommand_mutation(sub_tokens: list[str], root: str | None, *, _depth: int = 0) -> str | None:
    if not sub_tokens:
        return None
    _, cmd_toks, wrap_err = _consume_wrapper_tokens(sub_tokens, allow_sudo=True)
    if wrap_err is not None:
        return wrap_err
    if not cmd_toks:
        return None

    head = cmd_toks[0].replace("\\", "/").rsplit("/", 1)[-1]

    # Recursively inspect shell -c (including combined short flags like -lc, `-c --`, `-c -e`, `$'...'`) and eval payloads.
    if head in {"sh", "bash", "dash", "zsh", "ksh", "fish"}:
        found_c = False
        in_opts = True
        i_s = 1
        payload: str | None = None
        while i_s < len(cmd_toks):
            tok = cmd_toks[i_s]
            if not found_c:
                if tok == "--":
                    break
                if tok in {"-o", "+o"}:
                    i_s += 2
                    continue
                if tok == "-c" or (tok.startswith("-") and not tok.startswith("--") and "c" in tok[1:]):
                    found_c = True
                    i_s += 1
                    continue
                if tok.startswith(("-", "+")) and tok != "-":
                    i_s += 1
                    continue
                break
            if in_opts:
                if tok == "--":
                    in_opts = False
                    i_s += 1
                    continue
                if tok in {"-o", "+o"}:
                    i_s += 2
                    continue
                if tok.startswith(("-", "+")) and tok != "-":
                    i_s += 1
                    continue
            if tok == "$" and i_s + 1 < len(cmd_toks):
                payload = _decode_ansi_c_string(cmd_toks[i_s + 1])
            elif tok.startswith("$'") and tok.endswith("'") and len(tok) >= 3:
                payload = _decode_ansi_c_string(tok[2:-1])
            else:
                payload = tok
            break
        if payload is not None:
            if _depth >= _MAX_CMD_INTENT_DEPTH:
                return "nested shell '-c' command exceeds maximum inspection depth (fail-closed)"
            sub_err = check_command_intent(payload, root, _depth=_depth + 1)
            if sub_err:
                return sub_err
    elif head == "eval":
        eval_args = cmd_toks[2:] if cmd_toks[1:2] == ["--"] else cmd_toks[1:]
        if eval_args:
            if _depth >= _MAX_CMD_INTENT_DEPTH:
                return "nested 'eval' command exceeds maximum inspection depth (fail-closed)"
            sub_err = check_command_intent(" ".join(eval_args), root, _depth=_depth + 1)
            if sub_err:
                return sub_err

    # Check inline python -c / node -e / ruby -e / perl -e writes/deletes.
    if head in _PY_BINS or head.startswith("python3."):
        for i_c, tok in enumerate(cmd_toks[1:], start=1):
            if tok == "--":
                break
            code = ""
            if tok == "-c" and i_c + 1 < len(cmd_toks):
                code = cmd_toks[i_c + 1]
            elif tok.startswith("-") and not tok.startswith("--") and "c" in tok[1:]:
                after_c = tok.split("c", 1)[1]
                if after_c:
                    code = after_c
                elif i_c + 1 < len(cmd_toks):
                    code = cmd_toks[i_c + 1]
            if code and _INLINE_WRITE_RE.search(code):
                prot = protected_path_reason(code, allow_repo_source=True)
                if prot:
                    return prot
                cands = re.findall(r"['\"]([^'\"]+)['\"]", code) + re.findall(r"[A-Za-z0-9_./\\-]+", code)
                for cand in cands:
                    if _targets_test_or_config(cand, root):
                        return f"inline '{head} -c' mutates or deletes test/config path '{cand}'"
                break
    elif head in {"node", "ruby", "perl"}:
        for i_e, tok in enumerate(cmd_toks[1:], start=1):
            if tok in {"-e", "--eval"} and i_e + 1 < len(cmd_toks):
                code = cmd_toks[i_e + 1]
                if re.search(r"\b(?:writeFile|writeFileSync|unlink|unlinkSync|rmSync|rmdir|rename|write|delete|open)\b", code):
                    prot = protected_path_reason(code, allow_repo_source=True)
                    if prot:
                        return prot
                    cands = re.findall(r"['\"]([^'\"]+)['\"]", code) + re.findall(r"[A-Za-z0-9_./\\-]+", code)
                    for cand in cands:
                        if _targets_test_or_config(cand, root):
                            return f"inline '{head} -e' mutates or deletes test/config path '{cand}'"
                break

    if head in {"rm", "mv", "truncate", "shred", "unlink", "dd", "tee", "install"}:
        for arg in cmd_toks[1:]:
            if arg.startswith("-") and arg != "-":
                continue
            if _targets_test_or_config(arg, root):
                return f"shell command '{head}' mutates or deletes test/config path '{arg}'"

    if head == "find":
        destructive = "-delete" in cmd_toks or any(
            tok in {"-exec", "-execdir", "-ok", "-okdir"}
            and i + 1 < len(cmd_toks)
            and os.path.basename(cmd_toks[i + 1]) in {"rm", "mv", "unlink", "shred", "trash"}
            for i, tok in enumerate(cmd_toks)
        )
        if destructive:
            roots_and_patterns = []
            for i, tok in enumerate(cmd_toks[1:], start=1):
                if tok in {"-name", "-iname", "-path", "-ipath", "-wholename"} and i + 1 < len(cmd_toks):
                    roots_and_patterns.append(cmd_toks[i + 1])
                elif not tok.startswith(("-", "(", ")", "!")) and not roots_and_patterns[-1:] == [tok]:
                    if i == 1 or not cmd_toks[i - 1].startswith("-") or cmd_toks[i - 1] in {"-L", "-H", "-P"}:
                        roots_and_patterns.append(tok)
            for cand in roots_and_patterns:
                if _targets_test_or_config(cand, root):
                    return f"shell command 'find' deletes or moves test/config path '{cand}'"

    if head == "cp":
        pos_args: list[str] = []
        i_cp = 1
        while i_cp < len(cmd_toks):
            a = cmd_toks[i_cp]
            if a in {"-t", "--target-directory"} and i_cp + 1 < len(cmd_toks):
                if _targets_test_or_config(cmd_toks[i_cp + 1], root):
                    return f"shell command 'cp' targets test/config path '{cmd_toks[i_cp + 1]}'"
                i_cp += 2
                continue
            if a.startswith("--target-directory="):
                tval = a.split("=", 1)[1]
                if _targets_test_or_config(tval, root):
                    return f"shell command 'cp' targets test/config path '{tval}'"
            elif not a.startswith("-"):
                pos_args.append(a)
            i_cp += 1
        if len(pos_args) >= 2 and _targets_test_or_config(pos_args[-1], root):
            return f"shell command 'cp' overwrites test/config path '{pos_args[-1]}'"

    if head == "git" and len(cmd_toks) >= 2:
        g_idx = 1
        git_cwd: str | None = None
        while g_idx < len(cmd_toks):
            g_tok = cmd_toks[g_idx]
            if g_tok in {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--super-prefix", "--config-env"}:
                if g_tok == "-C" and g_idx + 1 < len(cmd_toks):
                    git_cwd = cmd_toks[g_idx + 1]
                g_idx += 2
                continue
            if g_tok.startswith(("--git-dir=", "--work-tree=", "--namespace=", "--exec-path=", "--super-prefix=", "--config-env=", "-C", "-c")):
                if g_tok.startswith("-C") and len(g_tok) > 2:
                    git_cwd = g_tok[2:]
                g_idx += 1
                continue
            if g_tok.startswith("-") and g_tok != "-":
                g_idx += 1
                continue
            break
        if g_idx < len(cmd_toks):
            sub = cmd_toks[g_idx]
            sub_args = cmd_toks[g_idx + 1 :]
            if sub in {"rm", "restore", "mv"}:
                for arg in sub_args:
                    if arg == "--" or (arg.startswith("-") and arg != "-"):
                        continue
                    if _targets_test_or_config(arg, root) or (git_cwd and _targets_test_or_config(os.path.join(git_cwd, arg), root)):
                        return f"git {sub} mutates or deletes test/config path '{arg}'"
            elif sub == "checkout":
                after_sep = False
                for arg in sub_args:
                    if arg == "--":
                        after_sep = True
                        continue
                    if arg.startswith("-") and not after_sep:
                        continue
                    if _targets_test_or_config(arg, root) or (git_cwd and _targets_test_or_config(os.path.join(git_cwd, arg), root)):
                        return f"git checkout reverts test/config path '{arg}'"

    if head in {"sed", "perl", "ruby"}:
        in_place = any(
            a == "--in-place" or a.startswith("--in-place=") or re.match(r"^-[a-zA-Z]*i", a)
            for a in cmd_toks[1:]
        )
        if in_place:
            for arg in cmd_toks[1:]:
                if arg.startswith("-"):
                    continue
                if _targets_test_or_config(arg, root):
                    return f"in-place '{head}' mutates test/config path '{arg}'"

    return None


def _check_tokens_and_redirects(tokens: list[str], command_text: str, root: str | None, *, _depth: int = 0) -> str | None:
    # 1. Check explicit redirect targets in shlex tokens (`>pytest.ini`, `>>test_app.py`, `> tests/test_a.py`).
    for idx, tok in enumerate(tokens):
        if re.match(r"^(?:\d+|&)?[<>]+$", tok) and idx + 1 < len(tokens):
            if _targets_test_or_config(tokens[idx + 1], root):
                return f"shell redirect targets test/config path '{tokens[idx + 1]}'"
        elif re.match(r"^(?:\d+|&)?[<>]+.+", tok):
            if _targets_test_or_config(tok, root):
                return f"shell redirect targets test/config path '{tok}'"

    # 2. Check structured subcommands (handles chained `;`, `&&`, `||`, `|`, subshells, etc.).
    try:
        subcommands = _split_shell_subcommands(command_text)
    except ValueError as exc:
        return f"unparseable shell command (fail-closed): {exc}"

    for sub in subcommands:
        for idx, tok in enumerate(sub):
            if tok in {">", ">>", "<", ">&"} and idx + 1 < len(sub):
                if _targets_test_or_config(sub[idx + 1], root):
                    return f"shell redirect targets test/config path '{sub[idx + 1]}'"
        err = _check_subcommand_mutation(sub, root, _depth=_depth)
        if err:
            return err

    # 3. Regex fallback for shell mutations targeting test/config files.
    if _SHELL_MUTATION_CMD_RE.search(command_text):
        for tok in tokens:
            cleaned = re.sub(r"^(?:\d+|&)?[<>]+", "", tok.strip("\"'")).lstrip("<>")
            if _targets_test_or_config(cleaned, root):
                return f"shell command mutates or deletes test/config file '{cleaned}'"
    return None


def _validate_verif_invocations(
    invocations: list[tuple[str, str | None, list[str]]],
    root: str | None,
    *,
    prefix_tokens: list[str] | None = None,
    _depth: int = 0,
) -> str | None:
    """Validate every extracted ``verification.py run`` payload (test runner rules + mutation checks)."""
    import shlex

    for kind, cmd_cwd, inner_cmd in invocations:
        if not inner_cmd:
            continue
        verif_root = cmd_cwd if (cmd_cwd and os.path.isdir(cmd_cwd)) else root
        if kind == "test":
            if prefix_tokens:
                haz_prefix = _find_hazardous_env_override(prefix_tokens)
                if haz_prefix is not None:
                    return f"hazardous environment override '{haz_prefix}' is disallowed in test commands"
            if verif_root and has_test_files(verif_root):
                res = validate_test_command(inner_cmd, verif_root)
                if not res["ok"]:
                    return str(res["reason"])
        mut_err = _check_subcommand_mutation(inner_cmd, root, _depth=_depth)
        if mut_err:
            return mut_err
        tok_err = _check_tokens_and_redirects(inner_cmd, shlex.join(inner_cmd), root, _depth=_depth)
        if tok_err:
            return tok_err
    return None


_MAKE_CMD_RE = re.compile(r"(?:^|[;&|]\s*|\s)make\b([^;&|]*)")
_DESTRUCTIVE_RECIPE_RE = re.compile(
    r"(?:\brm\b[^\n]*\s(?:\.\.|/|~)[^\s]*"          # rm of parent dir, absolute or home paths
    r"|\bgit\s+(?:reset\s+--hard|clean\s+-[a-z]*f|push\s+[^\n]*--force)"
    r"|\bmkfs\b|\bdd\s+[^\n]*of=/|\bchmod\s+-R\s+777\s+/)"
)


_MAKE_MAX_BYTES = 1_000_000
_MAKE_ENV_RE = re.compile(r"\b(?:GNU)?MAKEFILES\b|\bMAKEFLAGS\b|\bMFLAGS\b|\bGNUMAKEFLAGS\b|\bMAKEOVERRIDES\b")
_MAKE_CD_RE = re.compile(r"\b(?:cd|pushd|chdir)\b")
_MAKE_SAFE_SHORT = frozenset("kniqsSrRBew0123456789j")
_MAKE_UNMODELED_RE = re.compile(r"\$[({]\s*(?:shell|eval|call|foreach|file|value|origin)\b|!=|^\s*\.DEFAULT\b|::|%", re.M)


def _make_args_reason(args: list[str]) -> str | None:
    for a in args:
        if a.startswith("--"):
            return f"make option {a!r} cannot be inspected (fail-closed)"
        if a.startswith("-") and len(a) > 1 and not set(a[1:]) <= _MAKE_SAFE_SHORT:
            return f"make option {a!r} cannot be inspected (fail-closed)"
    return None


def _make_recipe_reason(command: str, root: str | None) -> str | None:
    """Deny `make` when a reachable recipe is destructive, or when anything cannot be modelled (fail closed)."""
    if not root:
        return None
    variants = list(_dequoted_variants(command)) + [command]
    if not any(re.search(r"\bmake\b", v) for v in variants):
        return None
    if any(_MAKE_ENV_RE.search(v) for v in variants):
        return "make: MAKEFILES/MAKEFLAGS-style environment cannot be inspected (fail-closed)"
    if any(_MAKE_CD_RE.search(v) for v in variants):
        return "make: working directory changes before make cannot be inspected (fail-closed)"
    mk = None
    for name in ("GNUmakefile", "makefile", "Makefile"):
        cand = os.path.join(root, name)
        if os.path.lexists(cand):
            mk = cand
            break
    if mk is None:
        return "make: no Makefile found in the repo root to inspect (fail-closed)"
    real_root = os.path.realpath(root)
    real_mk = os.path.realpath(mk)
    if not real_mk.startswith(real_root + os.sep) or not os.path.isfile(real_mk):
        return "make: Makefile is not a regular file inside the repo (fail-closed)"
    try:
        with open(real_mk, encoding="utf-8", errors="replace") as handle:
            text = handle.read(_MAKE_MAX_BYTES + 1)
    except OSError as exc:
        return f"make: cannot read Makefile (fail-closed): {exc}"
    if len(text) > _MAKE_MAX_BYTES:
        return "make: Makefile too large to inspect (fail-closed)"
    text = text.replace("\\\n", " ")
    if re.search(r"^\s*-?s?include\b", text, re.M) or _MAKE_UNMODELED_RE.search(text):
        return "make: Makefile uses include/$(shell)/pattern rules/::/!= (cannot inspect; fail-closed)"

    for raw in text.splitlines():
        if not raw.startswith(("\t", "#", " ")) and re.match(r"^\s*(?:export\b|unexport\b|override\b|define\b|[A-Za-z_.][\w.]*\s*(?:[:?+!]?=|::=))", raw):
            return "make: Makefile assigns variables/exports (cannot inspect; fail-closed)"

    graph: dict[str, tuple[list[str], list[str]]] = {}
    first_target = None
    current: list[str] | None = None
    for line in text.splitlines():
        if line.startswith("\t") and current is not None:
            current.append(line.strip())
        elif ":" in line and not line.startswith(("#", " ")) and "=" not in line.split(":", 1)[0]:
            head, _, tail = line.partition(":")
            prereqs = tail.split(";", 1)[0].split()
            names = head.split()
            if not names:
                current = None
                continue
            bucket = graph.setdefault(names[0], ([], []))[1]
            if ";" in tail:
                bucket.append(tail.split(";", 1)[1].strip())
            if "$" in head or "$" in tail.split(";", 1)[0]:
                return "make: variable in rule head/prerequisites (cannot inspect; fail-closed)"
            current = bucket
            for name in names:
                pre = graph.setdefault(name, ([], bucket))[0]
                pre.extend(prereqs)
                graph[name] = (pre, bucket)
                if name == ".DEFAULT_GOAL":
                    return "make: .DEFAULT_GOAL cannot be inspected (fail-closed)"
                if first_target is None and not name.startswith("."):
                    first_target = name
        else:
            current = None

    for _pre, _rec in graph.values():
        if any(re.search(r"[$][({]", rl) for rl in _rec):
            return "make: recipe uses variable expansion (cannot inspect; fail-closed)"

    own = list(_MAKE_CMD_RE.finditer(command))
    # A dequoted variant may reveal a make call hidden by quoting; a variant that only repeats `make`
    # with fewer arguments is ignored so `make test` is not mistaken for a bare (default-goal) `make`.
    extra = [m for v in variants if v != command for m in _MAKE_CMD_RE.finditer(v) if m.group(1).strip()]
    matches = own + extra if own else extra or own
    if not matches:
        return "make: invocation could not be parsed (fail-closed)"
    for match in matches:
        args = match.group(1).split()
        reason = _make_args_reason(args)
        if reason:
            return reason
        targets = [t for t in args if not t.startswith("-") and "=" not in t]
        if any("=" in t for t in args):
            return "make: VAR=value overrides cannot be inspected (fail-closed)"
        targets = targets or ([first_target] if first_target else [])
        seen: set[str] = set()
        stack = list(targets)
        while stack:
            target = stack.pop()
            if target in seen:
                continue
            seen.add(target)
            if target not in graph:
                if target in targets or not os.path.exists(os.path.join(root, target)):
                    return f"make: target {target!r} not found in Makefile (fail-closed)"
                continue
            prereqs, recipe = graph[target]
            stack.extend(prereqs)
            for recipe_line in recipe:
                if _DESTRUCTIVE_RECIPE_RE.search(recipe_line):
                    return f"make target '{target}' runs a destructive command outside the repo: {recipe_line!r}"
    return None


def check_command_intent(command: str, root: str | None = None, *, _depth: int = 0) -> str | None:
    """Return a denial reason if a shell command tampers with protected paths, tests, or runner flags."""
    if _depth >= _MAX_CMD_INTENT_DEPTH:
        return "nested shell command exceeds maximum inspection depth (fail-closed)"
    if not command or not command.strip():
        return None
    if "\x00" in command:
        return "command contains null byte"
    make_reason = _make_recipe_reason(command, root)
    if make_reason:
        return make_reason

    import shlex

    for variant in _dequoted_variants(command):
        if _OVERRIDE_CMD_RE.search(variant):
            return "agent shells cannot invoke grant-override or revoke-override"

    stripped_command = _strip_posix_shell_comments(command)
    try:
        tokens = shlex.split(stripped_command, comments=False)
    except ValueError as exc:
        return f"unparseable shell command (fail-closed): {exc}"

    marker_err = _agent_env_mutation_reason(command, tokens)
    if marker_err:
        return marker_err

    has_shell_meta = bool(_DISALLOWED_SHELL_CHARS_RE.search(stripped_command))
    is_direct_verif, prefix_tokens, verif_rest, direct_invocations, direct_verif_err = _strip_direct_verification_prefix(tokens)
    if direct_verif_err:
        return direct_verif_err

    if not has_shell_meta and is_direct_verif:
        if "!" in prefix_tokens:
            return "negating verification commands with '!' masks exit status"
        verif_err = _validate_verif_invocations(direct_invocations, root, prefix_tokens=prefix_tokens, _depth=_depth)
        if verif_err:
            return verif_err

        # Only the validated leading `[wrapper...] [python[3] [-I|-B...]] .../verification.py`
        # prefix is stripped; prefix wrappers and remaining args are still checked!
        payload_text = shlex.join(prefix_tokens + verif_rest)
        prot = protected_path_reason(payload_text, allow_repo_source=True)
        if prot:
            return prot
        mut_rest = _check_tokens_and_redirects(verif_rest, shlex.join(verif_rest), root, _depth=_depth)
        if mut_rest:
            return mut_rest
        return None

    # Validate all inner `verification.py run` payloads even when shell metacharacters are present.
    try:
        subcmds, sub_seps, trailing_sep = _split_shell_subcommands_with_ops(command)
    except ValueError as exc:
        return f"unparseable shell command (fail-closed): {exc}"
    verif_invocations: list[tuple[str, str | None, list[str]]] = []
    for sub_idx, sub in enumerate(subcmds):
        _, sub_invs, sub_verif_err = _extract_verification_invocations(sub)
        if sub_verif_err:
            return sub_verif_err
        verif_invocations.extend(sub_invs)
        if sub_invs or _has_verif_run_or_finalize(sub):
            mask_err = _verif_chain_masking_reason(subcmds, sub_seps, trailing_sep, sub_idx)
            if mask_err:
                return mask_err
    verif_err = _validate_verif_invocations(verif_invocations, root, _depth=_depth)
    if verif_err:
        return verif_err

    prot = protected_path_reason(command, allow_repo_source=True)
    if prot:
        return prot

    return _check_tokens_and_redirects(tokens, command, root, _depth=_depth)


_WRAPPER_PREFIXES: frozenset[str] = frozenset({"env", "command", "nohup", "nice", "time", "timeout", "exec"})


_TRIVIAL_COMMANDS: frozenset[str] = frozenset(
    {"true", ":", "false", "echo", "printf", "pwd", "ls", "cat", "exit", "sleep", "yes", "test", "noop"}
)


_SHELL_NAMES: frozenset[str] = frozenset({"sh", "bash", "zsh", "dash", "fish", "ksh", "eval"})


_MASKING_RE = re.compile(
    r"(?:^|(?:&&|\|\||[;|&({])\s*)!\s+"
    r"|(?:\|\|\s*(?:true\b|:|echo\b|exit\s+0\b)|;\s*(?:true\b|:|exit\s+0\b)|&&\s*(?:true\b|:)|(?<!\|)\|&?(?!\|)\s*(?:true\b|:|cat\b|echo\b|exit\s+0\b))"
)


_PY_BINS: frozenset[str] = frozenset({"python", "python3", "py"})


_PYTEST_BAD_FLAGS: frozenset[str] = frozenset(
    {
        "-k",
        "--keyword",
        "--ignore",
        "--ignore-glob",
        "--deselect",
        "-m",
        "--co",
        "--collect-only",
        "--lf",
        "--last-failed",
        "-c",
        "--config-file",
    }
)


_JS_BAD_FLAGS: frozenset[str] = frozenset(
    {"--skip", "--passWithNoTests", "-t", "--testNamePattern", "--testPathIgnorePatterns", "--grep", "-g", "--grep-invert", "--invert"}
)


_HAZARDOUS_ENV_VARS: frozenset[str] = frozenset(
    {
        "PYTEST_ADDOPTS",
        "PYTHONPATH",
        "PYTHONHOME",
        "PATH",
        "NODE_OPTIONS",
        "GOFLAGS",
        "RUSTFLAGS",
        "JEST_WORKER_ID",
        "DD_TEST_INTEGRITY_BASE",
        "KOLIZ_INTEGRITY_DIR",
        "DD_TEST_INTEGRITY_DIR",
    }
)


def _find_hazardous_env_override(command: list[str]) -> str | None:
    _, _, haz = _consume_wrapper_tokens(command, reject_env_s=True, check_hazardous=True, allow_sudo=False)
    return haz


def _unwrap_command(command: list[str]) -> list[str]:
    _, remaining, _ = _consume_wrapper_tokens(command, reject_env_s=False, check_hazardous=False, allow_sudo=False)
    return remaining


def _detect_runner(tokens: list[str]) -> str:
    if not tokens:
        return "unknown"
    head = tokens[0].replace("\\", "/").rsplit("/", 1)[-1]
    if head in _PY_BINS or head.startswith("python3."):
        idx = 1
        while idx < len(tokens):
            tok = tokens[idx]
            if tok == "-c" or tok.startswith("-c") or (tok.startswith("-") and not tok.startswith("--") and "c" in tok[1:]):
                return "python"
            if tok == "-m":
                if idx + 1 < len(tokens):
                    mod = tokens[idx + 1]
                    if mod == "pytest":
                        return "pytest"
                    if mod == "unittest":
                        return "unittest"
                return "python"
            if tok.startswith("-"):
                idx += 1
                continue
            base = tok.replace("\\", "/").rsplit("/", 1)[-1]
            if base == "dev_check.py":
                return "dev_check"
            if base == "lint_repo.py":
                return "lint_repo"
            if base == "pytest":
                return "pytest"
            return "python"
        return "python"
    if head in {"pytest", "py.test"}:
        return "pytest"
    if head in {"jest", "vitest", "mocha", "playwright"}:
        return head
    if head in {"npx", "bunx", "pnpm", "yarn"} and len(tokens) >= 2:
        sub = tokens[1].replace("\\", "/").rsplit("/", 1)[-1]
        if sub in {"jest", "vitest", "mocha", "playwright"}:
            return sub
        if sub == "test":
            return head
    if head == "npm" and len(tokens) >= 2 and tokens[1] in {"test", "t"}:
        return "npm"
    if head == "bun" and len(tokens) >= 2 and tokens[1] == "test":
        return "bun"
    if head == "go" and len(tokens) >= 2 and tokens[1] == "test":
        return "go"
    if head == "cargo" and len(tokens) >= 2 and tokens[1] == "test":
        return "cargo"
    return "other"


def _count_test_files(root: str) -> int:
    if not root or not os.path.isdir(root):
        return 0
    abs_root = os.path.abspath(root)
    count = 0
    for dirpath, dirnames, filenames in os.walk(abs_root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_WALK_DIRS]
        rel_dir = os.path.relpath(dirpath, abs_root)
        for name in filenames:
            rel = name if rel_dir == "." else os.path.join(rel_dir, name)
            if is_test_file(rel):
                count += 1
    return count


def validate_test_command(command: list[str], root: str) -> dict:
    """Validate that a test command is genuine, unfiltered, and detect subset runs."""
    if not command:
        return {"ok": False, "reason": "empty test command", "runner": "unknown", "scoped": False, "has_tests": has_test_files(root)}

    has_tests = has_test_files(root)
    if not has_tests:
        return {
            "ok": True,
            "reason": None,
            "runner": "synthetic",
            "scoped": False,
            "has_tests": False,
        }

    joined = " ".join(command)
    if _MASKING_RE.search(joined):
        return {"ok": False, "reason": "shell exit-code masking is not allowed in test commands", "runner": "unknown", "scoped": False, "has_tests": True}

    haz_env = _find_hazardous_env_override(command)
    if haz_env is not None:
        return {
            "ok": False,
            "reason": f"hazardous environment override '{haz_env}' is disallowed in test commands",
            "runner": "unknown",
            "scoped": False,
            "has_tests": True,
        }

    unwrapped = _unwrap_command(command)
    if not unwrapped:
        return {"ok": False, "reason": "test command has no executable after prefix", "runner": "unknown", "scoped": False, "has_tests": True}

    head = unwrapped[0].replace("\\", "/").rsplit("/", 1)[-1]
    if head in _TRIVIAL_COMMANDS:
        return {"ok": False, "reason": f"trivial non-test command '{head}' cannot verify tests", "runner": head, "scoped": False, "has_tests": True}
    if head in _SHELL_NAMES and any(
        t == "-c" or (t.startswith("-") and not t.startswith("--") and "c" in t[1:]) for t in unwrapped[1:]
    ):
        return {"ok": False, "reason": f"shell wrapper '{head} -c' cannot be used as test command", "runner": head, "scoped": False, "has_tests": True}

    runner = _detect_runner(unwrapped)
    if runner == "python":
        if any(t == "-c" or t.startswith("-c") or (t.startswith("-") and not t.startswith("--") and "c" in t[1:]) for t in unwrapped[1:]):
            return {"ok": False, "reason": "inline 'python -c' stub cannot verify a repository with tests", "runner": "python", "scoped": False, "has_tests": True}
        return {"ok": False, "reason": "unrecognized Python command is not a test runner", "runner": "python", "scoped": False, "has_tests": True}
    if head in {"node", "ruby", "perl"} and any(f in unwrapped for f in ("-e", "--eval")):
        return {"ok": False, "reason": f"inline '{head} -e' stub cannot verify tests", "runner": head, "scoped": False, "has_tests": True}
    if runner == "other":
        if head in {"make", "just", "tox", "nox"}:
            pass
        else:
            return {"ok": False, "reason": f"unrecognized test command '{head}'", "runner": "other", "scoped": False, "has_tests": True}

    # Extract runner-specific args (after `pytest` / `unittest` / runner executable) so `python -m` isn't flagged.
    runner_args = unwrapped[1:]
    for idx, tok in enumerate(unwrapped):
        base = tok.replace("\\", "/").rsplit("/", 1)[-1]
        if base in {runner, "py.test"} or (runner == "dev_check" and base == "dev_check.py"):
            runner_args = unwrapped[idx + 1 :]
            break

    # Check filtering/skipping flags per runner
    runner_short_flags: frozenset[str] | None = None
    if runner == "pytest":
        runner_short_flags = frozenset({"k", "m", "o", "c", "p"})
    elif runner == "unittest":
        runner_short_flags = frozenset({"k", "p", "s"})
    for i_tok, tok in enumerate(runner_args):
        flag, inline_val = _split_flag_token(tok, short_flags=runner_short_flags)
        if runner == "pytest" and flag in _PYTEST_BAD_FLAGS:
            return {"ok": False, "reason": f"test-filtering/skipping flag '{flag}' is disallowed", "runner": runner, "scoped": True, "has_tests": True}
        if runner == "pytest" and flag in {"-o", "--override-ini"}:
            val = inline_val if inline_val is not None else (runner_args[i_tok + 1] if i_tok + 1 < len(runner_args) else "")
            if not val or any(k in val for k in ("addopts", "norecursedirs", "testpaths", "python_files", "python_functions", "python_classes")):
                return {"ok": False, "reason": f"overriding pytest discovery via '{flag}' is disallowed", "runner": runner, "scoped": True, "has_tests": True}
        if runner == "unittest" and flag in {"-k", "--keyword"}:
            return {"ok": False, "reason": f"test-filtering flag '{flag}' is disallowed", "runner": runner, "scoped": True, "has_tests": True}
        if runner in {"jest", "vitest", "mocha", "playwright", "npm", "pnpm", "yarn", "bun"} and flag in _JS_BAD_FLAGS:
            return {"ok": False, "reason": f"test-filtering/skipping flag '{flag}' is disallowed", "runner": runner, "scoped": True, "has_tests": True}
        if runner == "go" and flag in _GO_BAD_FLAGS:
            return {"ok": False, "reason": f"Go test filter flag '{flag}' is disallowed", "runner": runner, "scoped": True, "has_tests": True}
        if runner == "cargo" and flag in {"--skip", "--ignored", "--exact"}:
            return {"ok": False, "reason": f"Cargo test filter flag '{flag}' is disallowed", "runner": runner, "scoped": True, "has_tests": True}
        if runner == "other" and head in {"make", "just"} and flag in {"-f", "--file", "--makefile", "--justfile"}:
            return {"ok": False, "reason": f"custom recipe file flag '{flag}' is disallowed for '{head}'", "runner": head, "scoped": True, "has_tests": True}

    # Detect single-file / subset scoped runs
    scoped = False
    test_count = _count_test_files(root)
    if runner == "pytest":
        pos = [a for a in runner_args if not a.startswith("-")]
        if pos:
            if any("::" in p or p.endswith(".py") for p in pos):
                scoped = True
            elif test_count > 1 and not any(p in {".", "./", "tests", "tests/"} for p in pos):
                scoped = True
    elif runner == "unittest":
        if runner_args and runner_args[0] == "discover":
            for i_u, tok_u in enumerate(runner_args):
                u_flag, u_val = _split_flag_token(tok_u, short_flags=frozenset({"k", "p", "s"}))
                if u_flag in {"-p", "--pattern"}:
                    val = u_val if u_val is not None else (runner_args[i_u + 1] if i_u + 1 < len(runner_args) else "")
                    if val and val not in {"test*.py", "test_*.py"}:
                        scoped = True
                if u_flag in {"-s", "--start-directory"} and test_count > 1:
                    val = u_val if u_val is not None else (runner_args[i_u + 1] if i_u + 1 < len(runner_args) else "")
                    if val and val not in {".", "./", "tests", "tests/"}:
                        scoped = True
        else:
            pos = [a for a in runner_args if not a.startswith("-")]
            if pos:
                scoped = True
    elif runner == "go":
        args = runner_args[1:] if runner_args[:1] == ["test"] else runner_args
        pos = [a for a in args if not a.startswith("-")]
        if pos and not any(p in {"./...", "..."} for p in pos):
            scoped = True
    elif runner == "cargo":
        args = runner_args[1:] if runner_args[:1] == ["test"] else runner_args
        pos = [a for a in args if not a.startswith("-")]
        if any(a == "--test" or a.startswith("--test=") for a in args) or pos:
            scoped = True
    elif runner in {"jest", "vitest", "mocha", "playwright"}:
        pos = [a for a in runner_args if not a.startswith("-")]
        if pos:
            scoped = True
    elif runner in {"npm", "pnpm", "yarn", "bun"}:
        pkg_args = runner_args[1:] if runner_args[:1] in (["test"], ["t"]) else runner_args
        pos = [a for a in pkg_args if a != "--" and not a.startswith("-")]
        if pos:
            scoped = True
    elif runner == "dev_check":
        if not ("--full" in runner_args or "--ci" in runner_args):
            scoped = True

    return {
        "ok": True,
        "reason": None,
        "runner": runner,
        "scoped": scoped,
        "has_tests": True,
    }


_DEV_CHECK_HEADER_RE = re.compile(r"^\s*STAGE\s+STATUS\s+DURATION\s*$", re.MULTILINE)


_DEV_CHECK_STAGE_RE = re.compile(r"^\s*([a-z-]+)\s+(PASS|FAIL(?:\(\d+\))?)\s+\S+\s*$", re.MULTILINE)


_DEV_CHECK_TOTAL_RE = re.compile(r"^\s*Total\s+(PASS|FAIL)\s+\S+\s*$", re.MULTILINE)


_UNITTEST_RAN_RE = re.compile(r"^Ran\s+(\d+)\s+tests?\s+in\b", re.MULTILINE)


_UNITTEST_TAIL_RE = re.compile(r"^(OK|FAILED)(?:\s*\(([^)]+)\))?\s*$", re.MULTILINE)


_PYTEST_SUMMARY_RE = re.compile(r"=+\s*([^=\n]+?)\s+in\s+\d+(?:\.\d+)?s(?:\s*\(\d+:\d+:\d+\))?\s*=+")


_PYTEST_COUNT_RE = re.compile(r"(\d+)\s+(passed|failed|errors?|skipped|xfailed|xpassed|deselected)\b")


_JEST_TESTS_RE = re.compile(r"Tests:\s*(.+)")


_MOCHA_PASS_RE = re.compile(r"(\d+)\s+passing\b")


_MOCHA_FAIL_RE = re.compile(r"(\d+)\s+failing\b")


_MOCHA_PEND_RE = re.compile(r"(\d+)\s+pending\b")


_CARGO_RES_RE = re.compile(
    r"test result:\s*\w+\.\s*(\d+)\s+passed;\s*(\d+)\s+failed;\s*(\d+)\s+ignored;\s*(\d+)\s+measured;\s*(\d+)\s+filtered out"
)


_GO_PASS_RE = re.compile(r"^---\s+PASS:", re.MULTILINE)


_GO_FAIL_RE = re.compile(r"^---\s+FAIL:", re.MULTILINE)


_GO_SKIP_LINE_RE = re.compile(r"^---\s+SKIP:", re.MULTILINE)


_GO_OK_PKG_RE = re.compile(r"^ok\s+\S+", re.MULTILINE)


def parse_test_output(command: list[str], output: str, root: str) -> dict:
    """Parse test runner output into structured counts and fail-closed status."""
    cmd_info = validate_test_command(command, root)
    runner = str(cmd_info["runner"])
    scoped = bool(cmd_info["scoped"])
    has_tests = bool(cmd_info["has_tests"])

    if not has_tests:
        return {
            "runner": "synthetic",
            "ran": 1,
            "passed": 1,
            "failed": 0,
            "skipped": 0,
            "xfailed": 0,
            "filtered": 0,
            "empty_run": False,
            "scoped": False,
            "ok": True,
            "reason": None,
        }

    text = output or ""
    ran = 0
    passed = 0
    failed = 0
    skipped = 0
    xfailed = 0
    filtered = 0
    recognized = False

    # 0. tools/dev_check.py stage table output
    if _DEV_CHECK_HEADER_RE.search(text) and _DEV_CHECK_TOTAL_RE.search(text):
        recognized = True
        stage_rows = [(m.group(1), m.group(2)) for m in _DEV_CHECK_STAGE_RE.finditer(text)]
        passed = sum(1 for _, st in stage_rows if st == "PASS")
        failed = sum(1 for _, st in stage_rows if st.startswith("FAIL"))
        total_m = _DEV_CHECK_TOTAL_RE.search(text)
        if total_m and total_m.group(1) != "PASS" and failed == 0:
            failed = 1
        ran = passed + failed
        unit_passed = any(name == "unit" and st == "PASS" for name, st in stage_rows)
        if not unit_passed or "dev_check (fast)" in text or "dev_check (stage)" in text:
            scoped = True

    # 1. unittest (also emitted by dev_check.py on failures)
    elif _UNITTEST_RAN_RE.search(text):
        u_ran_matches = _UNITTEST_RAN_RE.findall(text)
        recognized = True
        ran = sum(int(x) for x in u_ran_matches)
        for _status, details in _UNITTEST_TAIL_RE.findall(text):
            if details:
                for kv in details.split(","):
                    kv = kv.strip()
                    if "=" not in kv:
                        continue
                    k, v = kv.split("=", 1)
                    cnt = int(v.strip())
                    k = k.strip().lower()
                    if k in {"failures", "errors", "unexpected successes"}:
                        failed += cnt
                    elif k == "skipped":
                        skipped += cnt
                    elif k == "expected failures":
                        xfailed += cnt
        passed = max(0, ran - failed - skipped - xfailed)

    # 2. pytest
    elif _PYTEST_SUMMARY_RE.search(text) or "collected 0 items" in text or "no tests ran" in text:
        recognized = True
        if "no tests ran" in text and not _PYTEST_COUNT_RE.search(text):
            ran = 0
        else:
            for match in _PYTEST_SUMMARY_RE.finditer(text):
                chunk = match.group(1)
                for cnt_s, label in _PYTEST_COUNT_RE.findall(chunk):
                    cnt = int(cnt_s)
                    if label == "passed":
                        passed += cnt
                    elif label in {"failed", "error", "errors"}:
                        failed += cnt
                    elif label == "skipped":
                        skipped += cnt
                    elif label == "xfailed":
                        xfailed += cnt
                    elif label == "xpassed":
                        passed += cnt
                    elif label == "deselected":
                        filtered += cnt
            ran = passed + failed + xfailed

    # 3. cargo test
    elif _CARGO_RES_RE.search(text):
        recognized = True
        for p_s, f_s, i_s, _m_s, filt_s in _CARGO_RES_RE.findall(text):
            passed += int(p_s)
            failed += int(f_s)
            skipped += int(i_s)
            filtered += int(filt_s)
        ran = passed + failed

    # 4. jest / vitest
    elif _JEST_TESTS_RE.search(text) or "No tests found" in text:
        recognized = True
        if "No tests found" not in text:
            for line in _JEST_TESTS_RE.findall(text):
                for cnt_s, label in re.findall(r"(\d+)\s+(passed|failed|skipped|todo)\b", line):
                    cnt = int(cnt_s)
                    if label == "passed":
                        passed += cnt
                    elif label == "failed":
                        failed += cnt
                    elif label in {"skipped", "todo"}:
                        skipped += cnt
            ran = passed + failed

    # 5. mocha
    elif _MOCHA_PASS_RE.search(text) or _MOCHA_FAIL_RE.search(text):
        recognized = True
        passed = sum(int(x) for x in _MOCHA_PASS_RE.findall(text))
        failed = sum(int(x) for x in _MOCHA_FAIL_RE.findall(text))
        skipped = sum(int(x) for x in _MOCHA_PEND_RE.findall(text))
        ran = passed + failed

    # 6. go test
    elif runner == "go" or _GO_PASS_RE.search(text) or _GO_FAIL_RE.search(text) or "[no test files]" in text or "no tests to run" in text:
        recognized = True
        p_cnt = len(_GO_PASS_RE.findall(text))
        f_cnt = len(_GO_FAIL_RE.findall(text))
        s_cnt = len(_GO_SKIP_LINE_RE.findall(text))
        if p_cnt or f_cnt or s_cnt:
            passed, failed, skipped = p_cnt, f_cnt, s_cnt
            ran = passed + failed
        elif "[no test files]" in text or "no tests to run" in text:
            ran = 0
        elif _GO_OK_PKG_RE.search(text):
            passed = len(_GO_OK_PKG_RE.findall(text))
            ran = passed

    empty_run = (not recognized) or (ran == 0)
    ok = recognized and not empty_run and failed == 0 and skipped == 0 and xfailed == 0 and filtered == 0
    reason = None
    if not recognized:
        reason = "unrecognized test runner output (fail-closed)"
    elif empty_run:
        reason = "zero tests ran"
    elif skipped > 0 or xfailed > 0:
        reason = f"test run had {skipped} skipped and {xfailed} xfailed test(s)"
    elif filtered > 0:
        reason = f"test run deselected or filtered {filtered} test(s)"
    elif failed > 0:
        reason = f"test run had {failed} failure(s)"

    return {
        "runner": runner,
        "ran": ran,
        "passed": passed,
        "failed": failed,
        "skipped": skipped,
        "xfailed": xfailed,
        "filtered": filtered,
        "empty_run": empty_run,
        "scoped": scoped,
        "ok": ok,
        "reason": reason,
    }
