"""Git helpers, base-commit resolution and human-granted overrides."""
from __future__ import annotations
import os
import re
from .common import (
    TestIntegrityError,
    _HEX_ID_RE,
    _norm_rel,
)

def _git(cwd: str, *args: str, check: bool = True):
    import subprocess

    return subprocess.run(
        ["git", "-C", cwd, *args],
        check=check,
        capture_output=True,
        text=True,
    )


def _git_root(cwd: str) -> str:
    import subprocess

    try:
        out = _git(cwd, "rev-parse", "--show-toplevel").stdout.strip()
        if not out:
            raise TestIntegrityError(f"cannot determine git root for {cwd!r}")
        return os.path.realpath(out)
    except (OSError, subprocess.CalledProcessError) as exc:
        detail = getattr(exc, "stderr", "") or str(exc)
        raise TestIntegrityError(f"git root lookup failed for {cwd!r}: {detail.strip()}") from exc


def _project_id(git_root: str) -> str:
    import hashlib
    import subprocess

    try:
        common = _git(git_root, "rev-parse", "--git-common-dir").stdout.strip()
        anchor = os.path.realpath(os.path.join(git_root, common) if not os.path.isabs(common) else common)
    except (OSError, subprocess.CalledProcessError):
        anchor = os.path.realpath(git_root)
    return hashlib.sha256(anchor.encode("utf-8", "surrogateescape")).hexdigest()[:24]


AGENT_ENV_MARKERS: tuple[str, ...] = (
    "CLAUDECODE",
    "CLAUDE_CODE_ENTRYPOINT",
    "ANTIGRAVITY_AGENT",
    "AGY_AGENT",
    "AGY_CONVERSATION_ID",
)


def resolve_base_sha(root: str, explicit_base: str | None = None) -> str:
    """Resolve and verify the commit SHA used as the diff baseline."""
    import subprocess

    git_root = _git_root(root)
    ref = (explicit_base or "").strip() or os.environ.get("DD_TEST_INTEGRITY_BASE", "").strip()
    if "\x00" in ref:
        raise TestIntegrityError("null byte in base commit reference")
    if not ref:
        branch = _git(git_root, "rev-parse", "--abbrev-ref", "HEAD", check=False).stdout.strip()
        try:
            head_sha = _git(git_root, "rev-parse", "--verify", "HEAD^{commit}").stdout.strip()
        except (OSError, subprocess.CalledProcessError) as exc:
            detail = getattr(exc, "stderr", "") or str(exc)
            raise TestIntegrityError(f"cannot resolve base commit 'HEAD': {detail.strip()}") from exc
        if not head_sha:
            raise TestIntegrityError("empty commit SHA resolved for 'HEAD'")
        if branch and branch not in {"main", "master"}:
            for cand in ("origin/main", "main", "origin/master", "master"):
                cand_proc = _git(git_root, "rev-parse", "--verify", f"{cand}^{{commit}}", check=False)
                if cand_proc.returncode != 0:
                    continue
                mb_proc = _git(git_root, "merge-base", "HEAD", cand, check=False)
                if mb_proc.returncode == 0:
                    mb = mb_proc.stdout.strip()
                    if mb and mb != head_sha:
                        is_anc = _git(git_root, "merge-base", "--is-ancestor", mb, "HEAD", check=False)
                        if is_anc.returncode == 0:
                            return mb
        return head_sha

    try:
        sha = _git(git_root, "rev-parse", "--verify", f"{ref}^{{commit}}").stdout.strip()
    except (OSError, subprocess.CalledProcessError) as exc:
        detail = getattr(exc, "stderr", "") or str(exc)
        raise TestIntegrityError(f"cannot resolve base commit {ref!r}: {detail.strip()}") from exc
    if not sha:
        raise TestIntegrityError(f"empty commit SHA resolved for {ref!r}")
    return sha


def override_dir() -> str:
    """Return the host-local state directory for test-integrity overrides and subagent bases."""
    configured = os.environ.get("KOLIZ_INTEGRITY_DIR") or os.environ.get("DD_TEST_INTEGRITY_DIR")
    return os.path.abspath(os.path.expanduser(configured or "~/.local/state/koliz/test-integrity"))


def _utc_now():
    import datetime

    return datetime.datetime.now(datetime.timezone.utc)


def _atomic_write_json(target_path: str, payload: dict) -> None:
    import json
    import tempfile

    directory = os.path.dirname(target_path)
    os.makedirs(directory, mode=0o700, exist_ok=True)
    os.chmod(directory, 0o700)
    fd, tmp_path = tempfile.mkstemp(prefix=".tmp-", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            os.chmod(tmp_path, 0o600)
            json.dump(payload, f, indent=2, sort_keys=True)
            f.write("\n")
        os.replace(tmp_path, target_path)
    finally:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)


def _subagent_base_path(agent_id: str) -> str:
    import hashlib

    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", agent_id)
    digest = hashlib.sha256(agent_id.encode("utf-8", "surrogateescape")).hexdigest()[:12]
    base_dir = os.path.join(override_dir(), "subagent-bases")
    return os.path.join(base_dir, f"{safe[:48]}-{digest}.json")


def record_subagent_base(agent_id: str, cwd: str, base_sha: str | None = None) -> str | None:
    """Persist the starting commit SHA for a subagent invocation."""
    if not agent_id or not cwd or not os.path.isdir(cwd):
        return None
    try:
        git_root = _git_root(cwd)
        sha = resolve_base_sha(git_root, base_sha)
        pid = _project_id(git_root)
    except TestIntegrityError:
        return None

    record = {
        "version": 1,
        "agent_id": agent_id,
        "project_id": pid,
        "root": git_root,
        "base_sha": sha,
        "recorded_at": _utc_now().isoformat(),
    }
    _atomic_write_json(_subagent_base_path(agent_id), record)
    return sha


def resolve_subagent_base(agent_id: str, cwd: str) -> str | None:
    """Look up the persisted base SHA for ``agent_id`` bound to ``cwd``'s repo."""
    import json

    if not agent_id or not cwd or not os.path.isdir(cwd):
        return None
    path = _subagent_base_path(agent_id)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            record = json.load(f)
        git_root = _git_root(cwd)
        if record.get("project_id") != _project_id(git_root):
            return None
        sha = record.get("base_sha")
        return sha if isinstance(sha, str) and sha else None
    except (OSError, ValueError, TestIntegrityError):
        return None


def _overrides_subdir() -> str:
    return os.path.join(override_dir(), "overrides")


def _iter_override_files() -> list[str]:
    found: list[str] = []
    for folder in (override_dir(), _overrides_subdir()):
        if not os.path.isdir(folder):
            continue
        for name in sorted(os.listdir(folder)):
            if name.startswith(".tmp-") or not name.endswith(".json"):
                continue
            full = os.path.join(folder, name)
            if os.path.islink(full) or os.path.isfile(full):
                found.append(full)
    return found


def _load_override_file(path: str) -> dict:
    import datetime
    import json

    try:
        with open(path, encoding="utf-8") as f:
            record = json.load(f)
    except (OSError, ValueError) as exc:
        raise TestIntegrityError(f"corrupt override file {path}: {exc}") from exc
    if not isinstance(record, dict) or type(record.get("version")) is not int or record["version"] != 1:
        raise TestIntegrityError(f"corrupt override file {path}: invalid envelope")
    for req in ("id", "project_id", "base_sha", "files", "expires_at"):
        if req not in record:
            raise TestIntegrityError(f"corrupt override file {path}: missing '{req}'")
    if not isinstance(record["id"], str) or not _HEX_ID_RE.fullmatch(record["id"]):
        raise TestIntegrityError(f"corrupt override file {path}: invalid 'id'")
    if "revoked" in record and not isinstance(record["revoked"], bool):
        raise TestIntegrityError(f"corrupt override file {path}: invalid 'revoked' flag")
    if not isinstance(record["files"], list) or not all(isinstance(x, str) for x in record["files"]):
        raise TestIntegrityError(f"corrupt override file {path}: invalid 'files' list")
    try:
        datetime.datetime.fromisoformat(str(record["expires_at"]))
    except ValueError as exc:
        raise TestIntegrityError(f"corrupt override file {path}: invalid 'expires_at'") from exc
    return record


def grant_override(
    root: str,
    files: list[str],
    reason: str,
    *,
    base_sha: str | None = None,
    plan_path: str = "",
    ttl_hours: int = 24,
) -> dict:
    """Create a scoped, time-bound, base-SHA-bound override for explicit test files."""
    import datetime
    import uuid

    active_markers = [marker for marker in AGENT_ENV_MARKERS if os.environ.get(marker, "").strip()]
    if active_markers:
        raise TestIntegrityError(
            f"grant_override cannot run inside an agent session (detected {', '.join(active_markers)})"
        )
    if not files:
        raise TestIntegrityError("grant_override requires at least one file path")
    if not reason or not reason.strip():
        raise TestIntegrityError("grant_override requires a non-empty reason")
    if type(ttl_hours) is not int or ttl_hours < 1 or ttl_hours > 168:
        raise TestIntegrityError("ttl_hours must be an integer between 1 and 168")

    git_root = _git_root(root)
    real_root = os.path.realpath(git_root)
    pid = _project_id(git_root)
    sha = resolve_base_sha(git_root, base_sha)

    norm_files: list[str] = []
    for raw in files:
        if "\x00" in raw:
            raise TestIntegrityError("null byte in override file path")
        abs_f = os.path.abspath(os.path.join(real_root, raw) if not os.path.isabs(raw) else raw)
        real_f = os.path.realpath(abs_f)
        rel = os.path.relpath(real_f, real_root).replace("\\", "/")
        if rel == ".." or rel.startswith("../"):
            raise TestIntegrityError(f"override file {raw!r} escapes repository root")
        norm_files.append(_norm_rel(rel))

    now = _utc_now()
    expires = now + datetime.timedelta(hours=ttl_hours)
    oid = uuid.uuid4().hex
    record = {
        "version": 1,
        "id": oid,
        "project_id": pid,
        "root": git_root,
        "base_sha": sha,
        "files": sorted(set(norm_files)),
        "reason": reason.strip(),
        "plan_path": plan_path,
        "created_at": now.isoformat(),
        "expires_at": expires.isoformat(),
        "revoked": False,
    }
    _atomic_write_json(os.path.join(_overrides_subdir(), f"{oid}.json"), record)
    return record


def active_overrides(root: str, base_sha: str | None = None) -> list[dict]:
    """Return active non-expired overrides matching ``root`` and ``base_sha`` (fail-closed on corrupt JSON)."""
    import datetime

    git_root = _git_root(root)
    pid = _project_id(git_root)
    sha = resolve_base_sha(git_root, base_sha)
    now = _utc_now()

    active: list[dict] = []
    for path in _iter_override_files():
        record = _load_override_file(path)
        if record.get("revoked"):
            continue
        expires = datetime.datetime.fromisoformat(str(record["expires_at"]))
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=datetime.timezone.utc)
        if expires <= now:
            continue
        if record.get("project_id") == pid and record.get("base_sha") == sha:
            active.append(record)
    return sorted(active, key=lambda r: str(r.get("created_at", "")))


def revoke_override(
    root: str,
    override_id: str | None = None,
    *,
    all_overrides: bool = False,
) -> int:
    """Revoke a specific override ID or all overrides for ``root``."""
    if not all_overrides and not override_id:
        raise TestIntegrityError("revoke_override requires override_id or all_overrides=True")
    if override_id is not None and not _HEX_ID_RE.fullmatch(override_id):
        raise TestIntegrityError(f"invalid override id: {override_id!r}")

    git_root = _git_root(root)
    pid = _project_id(git_root)
    revoked_count = 0

    for path in _iter_override_files():
        record = _load_override_file(path)
        if record.get("project_id") != pid or record.get("revoked"):
            continue
        if all_overrides or record.get("id") == override_id:
            record["revoked"] = True
            record["revoked_at"] = _utc_now().isoformat()
            _atomic_write_json(path, record)
            revoked_count += 1
    return revoked_count


def _git_show_optional(git_root: str, sha: str, rel_path: str) -> str:
    import subprocess

    proc = subprocess.run(
        ["git", "-C", git_root, "show", f"{sha}:{rel_path}"],
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        return ""
    return proc.stdout.decode("utf-8", errors="replace")
