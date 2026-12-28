"""Verify a bound CLI conversation still runs its recorded session."""

import json
import os
from pathlib import Path
import runpy
import secrets
from uuid import UUID

fail = runpy.run_path(str(Path(__file__).with_name("failover.py")))
require = fail["require"]
read = fail["read_rex"]

matches_command = fail["helpers"]["common"]["matches_command"]
ROOT = Path.home() / ".local/state/rex-collab"
RESUME_FLAGS = {"codex": "resume", "claude": "--resume", "agy": "--resume"}
LABELS = {"codex": "Codex", "claude": "Claude", "agy": "AGY"}


def _canonical(value):
    require(isinstance(value, str), "Invalid conversation ID")
    try:
        canonical = str(UUID(value))
    except ValueError as error:
        raise ValueError("Invalid conversation ID") from error
    require(canonical == value, "Invalid conversation ID")
    return canonical


def _command(cli, conversation_id):
    require(cli in RESUME_FLAGS, "Invalid agent CLI")
    return [cli, RESUME_FLAGS[cli], conversation_id]


def _chosen(records):
    require(isinstance(records, list), "Missing resume records")
    chosen = [item for item in records if isinstance(item, dict) and item.get("chosen") is True]
    require(len(chosen) <= 1, "Ambiguous bound thread record")
    return chosen[0] if chosen else None


def _records(row, deadline):
    payload = json.loads(read(deadline, "block", "call", "-s", row["session"], "-b", row["member"],
                              "program_resume_records"))
    records = payload.get("records") if isinstance(payload, dict) else None
    return _chosen(records)


def _checked_conversation(row, record):
    cli = row.get("cli")
    require(cli in RESUME_FLAGS, "Invalid agent CLI")
    owner = record.get("owner")
    require(isinstance(owner, dict) and owner.get("pid") == row.get("pid"), "Bound thread owner changed")
    command = record.get("command")
    cid = command[2] if isinstance(command, list) and len(command) >= 3 else None
    try:
        if cid is not None:
            cid = _canonical(cid)
    except ValueError:
        cid = None
    require(record.get("program") == cli and cid and matches_command(command, _command(cli, cid), row.get("path")),
            f"{LABELS[cli]} 会话已切换 · 已阻止操作")
    return cid


def capture(row, deadline):
    """Return the chosen resume conversation UUID, or None when the pane has no evidence."""
    require(row.get("cli") in RESUME_FLAGS, "Invalid agent CLI")
    record = _records(row, deadline)
    if record is None:
        return None
    return _checked_conversation(row, record)


def capture_records(row, records):
    """Return the chosen resume conversation UUID from already fetched records."""
    require(row.get("cli") in RESUME_FLAGS, "Invalid agent CLI")
    record = _chosen(records)
    if record is None:
        return None
    return _checked_conversation(row, record)


def _occupant_key(endpoint, session, member):
    return json.dumps([endpoint, session, member], ensure_ascii=False, separators=(",", ":"))


def _occupant(row, conversation_id):
    return {
        "endpoint": row.get("endpoint"),
        "session": row.get("session"),
        "member": row.get("member"),
        "cli": row.get("cli"),
        "pid": row.get("pid"),
        "name": row.get("name"),
        "path": row.get("path"),
        "cwd": row.get("cwd"),
        "conversation_id": conversation_id,
    }


def _load_occupants(root):
    path = Path(root) / "occupants.json"
    data = json.loads(path.read_text()) if path.exists() else {}
    require(isinstance(data, dict), "Invalid occupant registry")
    return data


def _save_occupants(root, occupants):
    root = Path(root)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = root / "occupants.json"
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    fd = os.open(tmp, flags, 0o600)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(occupants, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def bind(row, conversation_id, root, *, delayed=False):
    """Bind a conversation and bump its pane generation while the caller holds the registry lock."""
    cid = _canonical(conversation_id)
    cli = row.get("cli")
    require(cli in RESUME_FLAGS, "Invalid agent CLI")
    require(all(isinstance(row.get(k), str) and row[k] for k in ("endpoint", "session", "member")),
            "Missing pane identity")
    pid = row.get("pid")
    require(type(pid) is int and pid > 0, "Invalid process identity")
    occupants = _load_occupants(root)
    key = _occupant_key(row["endpoint"], row["session"], row["member"])
    previous = occupants.get(key)
    identity = _occupant(row, cid)
    if previous is None:
        generation = 1
    else:
        require(isinstance(previous, dict) and type(previous.get("generation")) is int
                and previous["generation"] > 0, "Invalid occupant registry")
        same = {k: v for k, v in previous.items() if k != "generation"} == identity
        require(not delayed or same, "Pane already bound to another occupant")
        generation = previous["generation"] if same else previous["generation"] + 1
    occupants[key] = dict(identity, generation=generation)
    _save_occupants(root, occupants)
    row["conversation_id"] = cid
    row["generation"] = generation
    return row


def _verify_legacy(row, deadline, allow_missing):
    thread = row.get("thread_id")
    if thread is None:
        return None
    require(isinstance(thread, str) and thread and row.get("cli") == "codex", "Invalid bound thread")
    record = _records(row, deadline)
    if record is None:
        require(allow_missing, "Codex 会话暂未核实")
        return None
    owner = record.get("owner")
    require(isinstance(owner, dict) and owner.get("pid") == row.get("pid"), "Bound thread owner changed")
    require(record.get("program") == "codex" and
            matches_command(record.get("command"), ["codex", "resume", thread], row.get("path")),
            "Codex 会话已切换 · 已阻止操作")
    return record


def verify_occupant(row):
    cid = _canonical(row.get("conversation_id"))
    cli = row.get("cli")
    require(cli in RESUME_FLAGS, "Invalid agent CLI")
    generation = row.get("generation")
    require(type(generation) is int and generation > 0, "Invalid bound generation")
    if row.get("thread_id") is not None:
        require(cli == "codex" and row["thread_id"] == cid, "Invalid bound thread")
    require(all(isinstance(row.get(k), str) and row[k] for k in ("endpoint", "session", "member")),
            "Missing pane identity")
    pid = row.get("pid")
    require(type(pid) is int and pid > 0, "Invalid process identity")
    occupants = _load_occupants(ROOT)
    current = occupants.get(_occupant_key(row["endpoint"], row["session"], row["member"]))
    require(isinstance(current, dict), "Missing current occupant")
    require(current == dict(_occupant(row, cid), generation=generation),
            "Stale conversation generation · 已阻止操作")
    return cid


def _verify_bound(row, deadline, allow_missing):
    cid = verify_occupant(row)
    cli = row["cli"]
    record = _records(row, deadline)
    if record is None:
        require(allow_missing, f"{LABELS[cli]} 会话暂未核实")
        return None
    captured = _checked_conversation(row, record)
    require(captured == cid, f"{LABELS[cli]} 会话已切换 · 已阻止操作")
    return record


def verify(row, deadline, *, allow_missing=False):
    """Check the chosen resume record before reading or controlling a bound pane."""
    if row.get("conversation_id") is not None:
        return _verify_bound(row, deadline, allow_missing)
    if row.get("generation") is not None:
        raise ValueError("Invalid bound generation")
    return _verify_legacy(row, deadline, allow_missing)
