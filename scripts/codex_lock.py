"""Serialize Rex operations separately from Codex's own writer locks."""

from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import stat
import subprocess
from uuid import UUID

TIMEOUT = 3.0
DESKTOP_BUNDLES = frozenset({"ChatGPT.app", "Codex.app"})


def has_children(db, cid):
    # Both archive and unarchive can cascade through closed descendants.
    return bool(db.execute("SELECT 1 FROM thread_spawn_edges WHERE parent_thread_id = ? LIMIT 1", (cid,)).fetchone()
                or db.execute("SELECT 1 FROM threads WHERE attached_thread_parent_id = ? LIMIT 1", (cid,)).fetchone())


def append_event(root, event):
    # Restore runs independently of the registry lock. Serialize on the journal itself.
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW
    try:
        with os.fdopen(os.open(root / "releases.jsonl", flags, 0o600), "a") as stream:
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
            stream.write(json.dumps(event) + "\n")
            if event["action"] in ("codex_archive", "codex_unarchive"):
                stream.flush()
                os.fsync(stream.fileno())
    except OSError as error:
        raise ValueError("Cannot write releases.jsonl. Inspect registration before retrying") from error


def _canonical(cid):
    if not isinstance(cid, str):
        return None
    try:
        canonical = str(UUID(cid))
    except (ValueError, AttributeError, TypeError):
        return None
    return canonical if canonical == cid else None


def _home():
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").resolve()


def operation_key(cid):
    if not _canonical(cid):
        raise ValueError("Expected canonical Codex conversation UUID")
    raw = f"{_home()}\0{cid}".encode("utf-8")
    return "codex-" + hashlib.sha256(raw).hexdigest()[:32]


@contextmanager
def file_lock(root, filename):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = root.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("Use a private state directory")
    fd = os.open(root / filename, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+") as lock:
        os.fchmod(lock.fileno(), 0o600)
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        yield


def read_record(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, encoding="utf-8") as stream:
        record = json.load(stream)
    if not isinstance(record, dict):
        raise ValueError("Corrupt restore record")
    return record


def restore_key(endpoint, cli, cid):
    raw = f"{endpoint}\0{cli}\0{cid}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:32]


def _pending_key(root, key, cid, endpoint):
    # Legacy pending files have no CODEX_HOME. Only the original endpoint may reconcile one.
    legacy = restore_key(endpoint, "codex", cid) if endpoint else None
    found = None
    for path in root.iterdir():
        if not path.name.startswith("restore-pending-") or path.suffix != ".json":
            continue
        candidate = path.stem.removeprefix("restore-pending-")
        if candidate != key and len(candidate) != 32:
            continue
        record = read_record(path)
        if record is None:
            continue
        if record.get("cli") != "codex" or record.get("conversation_id") != cid:
            if candidate in (key, legacy) or not record.get("cli") or not record.get("conversation_id"):
                raise ValueError("Mismatched Codex pending record")
            continue
        if not endpoint or record.get("endpoint") != endpoint or found:
            raise ValueError("Unresolved Codex restore, inspect the original Rex service")
        if candidate not in (key, legacy):
            raise ValueError("Mismatched legacy pending record")
        found = candidate
    return found or key


@contextmanager
def operation_lock(root, cid, *, restore_endpoint=None):
    """Yield pending and receipt keys under one home-scoped lock.

    Archive callers omit restore_endpoint and must recheck the native writer after entry.
    """
    key = operation_key(cid)
    with file_lock(root, f"operation-{key}.lock"):
        yield _pending_key(root, key, cid, restore_endpoint), key


def _pids(path):
    try:
        result = subprocess.run(["lsof", "-nP", "-Fp", "--", str(path)],
                                capture_output=True, text=True, timeout=TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode == 1 and not result.stdout.strip():
        return [] if not result.stderr.strip() else None
    if result.returncode != 0:
        return None
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    if not lines:
        return None
    pids = set()
    for line in lines:
        if line.startswith("f"):
            continue
        if not line.startswith("p"):
            return None
        try:
            pid = int(line[1:])
        except ValueError:
            return None
        if pid > 0:
            pids.add(pid)
    return pids or None


def _field(pid, name):
    try:
        result = subprocess.run(["ps", "-p", str(pid), "-ww", "-o", f"{name}="],
                                capture_output=True, text=True, timeout=TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


def _writer_process(pid):
    executable = _field(pid, "comm")
    if executable is None:
        return "unknown"
    path = Path(executable).resolve()
    if path.name != "codex":
        return "other"
    desktop = DESKTOP_BUNDLES.intersection(path.parts)
    releases = _home() / "packages/app-server-daemon/releases"
    if not desktop:
        if not path.is_relative_to(releases) or path.relative_to(releases).parts[1:] != ("bin", "codex"):
            return "other"
    args = _field(pid, "args")
    if args is None:
        return "unknown"
    flags = args.split()
    if "app-server" not in flags:
        return "other"
    if desktop:
        return "desktop"
    return "daemon" if "--managed-daemon" in flags else "other"


def writer_owner(cid):
    """Return daemon, desktop, other, free or unknown for a Codex thread ID."""
    canonical = _canonical(cid)
    if canonical is None or platform.system() != "Darwin":
        return "unknown"
    path = _home() / "thread-writer-locks" / f"{canonical}.lock"
    try:
        os.stat(path)
    except FileNotFoundError:
        return "free"
    except OSError:
        return "unknown"
    pids = _pids(path)
    if pids is None:
        return "unknown"
    if not pids:
        return "free"
    if len(pids) != 1:
        return "unknown"
    return _writer_process(next(iter(pids)))
