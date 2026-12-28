"""Restore a settled historical Rex ticket cleanly and prevent duplicate opens."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import partial
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from uuid import UUID, uuid4

if __package__:
    from . import board_common, codex_titles, codex_lock, rex_snapshot
else:
    import board_common, codex_titles, codex_lock, rex_snapshot

TASK = board_common.TASK
require = board_common.require
full_id = board_common.full_id

ROOT = Path.home() / ".local/state/rex-collab"
CLOSED = board_common.CLOSED
TERMINAL_FLAVOR = "com.superlogical.terminal.shell"
SIDEBAR = "rex-collab-sidebar"
SHELLS = frozenset({"sh", "zsh", "bash", "fish"})
RESUME_ARGS = {
    "codex": ("resume",),
    "claude": ("--resume",),
    "agy": ("--conversation",),
}
ALLOWED_PROGRAMS = {
    "codex": frozenset({"codex"}),
    "claude": frozenset({"claude", "claude-code"}),
    "agy": frozenset({"agy", "antigravity"}),
}
RPC_TIMEOUT = 30.0
VERIFY_TIMEOUT = 15.0
POLL_INTERVAL = 0.2
SCAN_WORKERS = 8
ERRORS = (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError)


def _canonical_uuid(value, label):
    require(isinstance(value, str) and value, f"Missing {label}")
    try:
        parsed = UUID(value)
    except (ValueError, AttributeError) as error:
        raise ValueError(f"Invalid {label}") from error
    require(str(parsed) == value, f"Expected canonical UUID for {label}")
    return value


def _validate_label(label):
    require(
        isinstance(label, str)
        and label.strip()
        and len(label.encode("utf-8")) <= 128
        and label.isprintable(),
        f"Invalid label: {label!r}",
    )
    return label


def _truncate_utf8(text, max_bytes):
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    return raw[:max_bytes].decode("utf-8", errors="ignore")


def _unique_label(base, used):
    clean = " ".join(str(base).split())
    clean = "".join(ch for ch in clean if ch.isprintable())
    if not clean:
        clean = "restore"
    candidate = _truncate_utf8(clean, 128).strip() or "restore"
    if candidate not in used:
        return _validate_label(candidate)
    index = 2
    while True:
        suffix = f"-{index}"
        prefix = _truncate_utf8(clean, 128 - len(suffix.encode("utf-8"))).rstrip() or "restore"
        candidate = f"{prefix}{suffix}"
        if candidate not in used:
            return _validate_label(candidate)
        index += 1


def _read_tasks():
    # Read-only atomic snapshot read; never modify tasks.json or take ROOT / "lock".
    try:
        data = (ROOT / "tasks.json").read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    records = json.loads(data)
    require(isinstance(records, dict), "Invalid tasks.json registry")
    return records


def _parse_ticket(ticket, tasks):
    require(isinstance(ticket, str) and re.fullmatch(TASK, ticket), "Invalid ticket")
    require(ticket in tasks, f"Unknown ticket: {ticket}")
    row = tasks[ticket]
    require(isinstance(row, dict) and row.get("task") == ticket, "Invalid ticket record")
    require(row.get("state") in CLOSED, "Ticket is not settled")

    cli = row.get("cli")
    require(cli in RESUME_ARGS, f"Unsupported CLI for restore: {cli!r}")

    has_conv = "conversation_id" in row and row["conversation_id"] is not None
    has_thread = "thread_id" in row and row["thread_id"] is not None
    if has_conv:
        conversation_id = _canonical_uuid(row["conversation_id"], "conversation_id")
        if has_thread:
            require(cli == "codex", "Legacy thread_id is only valid for codex")
            require(
                _canonical_uuid(row["thread_id"], "thread_id") == conversation_id,
                "Conflicting conversation_id and thread_id",
            )
    else:
        require(cli == "codex" and has_thread, "Missing bound conversation_id")
        conversation_id = _canonical_uuid(row["thread_id"], "thread_id")

    require(not board_common.conversation_busy(tasks, cli, conversation_id),
            "Conversation has an unresolved ticket")
    if cli == "agy":
        require("generation" in row, "Missing AGY binding evidence")
    if "generation" in row:
        generation = row["generation"]
        require(type(generation) is int and generation >= 1, "Expected positive integer generation")
    else:
        generation = 1

    orig_session = full_id(row.get("session"), "session")
    orig_block = full_id(row.get("member"), "block")
    endpoint = row.get("endpoint")
    require(isinstance(endpoint, str) and endpoint.startswith("unix://"), "Expected local Rex server")
    role = _validate_label(row.get("role"))
    require(role != SIDEBAR, "Reserved task sidebar role")

    raw_cwd = row.get("cwd")
    require(isinstance(raw_cwd, str) and raw_cwd.strip() and Path(raw_cwd).is_absolute(),
            "Missing working directory")
    try:
        cwd = Path(raw_cwd).resolve(strict=True)
    except OSError as error:
        raise ValueError(f"Inaccessible working directory: {raw_cwd}") from error
    require(cwd.is_dir() and os.access(cwd, os.X_OK), f"Inaccessible working directory: {cwd}")

    executable = shutil.which(cli)
    require(bool(executable), f"Missing executable: {cli}")
    command = [os.path.abspath(executable), *RESUME_ARGS[cli], conversation_id]

    return {
        "ticket": ticket,
        "cli": cli,
        "conversation_id": conversation_id,
        "generation": generation,
        "team": row.get("team"),
        "bound": has_conv and "generation" in row and not row.get("codex_binding_conflict")
                 and not row.get("contested_thread_id"),
        "orig_session": orig_session,
        "orig_block": orig_block,
        "endpoint": endpoint,
        "role": role,
        "cwd": cwd,
        "command": command,
    }


def _cwd_matches(actual, expected_path):
    if not isinstance(actual, str) or not actual.strip() or not Path(actual).is_absolute():
        return False
    return Path(actual).resolve(strict=False) == expected_path


def _archive_stamp(spec):
    cid = spec["conversation_id"]
    try:
        db = codex_titles.codex_db()
        try:
            row = db.execute("SELECT archived, cwd FROM threads WHERE id=?", (cid,)).fetchone()
            require(row and row["archived"] in (0, 1) and _cwd_matches(row["cwd"], spec["cwd"]),
                    "Codex 会话目录变更或不存在")
            if not row["archived"]:
                return None
            require(not codex_lock.has_children(db, cid), "已归档会话有子线程，请在 Codex 中手动处理")
            stamp = db.execute("SELECT archived_at FROM threads WHERE id=? AND archived=1", (cid,)).fetchone()
            require(stamp and type(stamp[0]) is int and stamp[0] > 0, "无法核实归档时间")
            return codex_lock.operation_key(cid), stamp[0]
        finally:
            db.close()
    except sqlite3.Error as error:
        raise ValueError("无法核实 Codex 本地索引或归档关联") from error


def _audit(spec, result, reason):
    event = dict(time=int(time.time()), action="codex_unarchive", task=spec["ticket"], team=spec["team"],
                 session=spec["orig_session"], block=spec["orig_block"], role=spec["role"],
                 conversation_id=spec["conversation_id"], generation=spec["generation"],
                 result=result, reason=reason)
    codex_lock.append_event(ROOT, event)


def _unarchive(spec, stamp):
    cid = spec["conversation_id"]
    _audit(spec, "pending", "user_confirmed")
    try:
        require(spec == _parse_ticket(spec["ticket"], _read_tasks()), "恢复票据已变化")
        require(_archive_stamp(spec) == stamp, "归档状态已变化，请重新核验")
        require(codex_lock.writer_owner(cid) == "free", "无法确认 Writer 空闲")
    except ERRORS:
        _audit(spec, "skipped", "recheck_failed")
        raise
    try:
        proc = subprocess.run([spec["command"][0], "unarchive", cid], stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
        reason = "cli_error" if proc.returncode else None
    except subprocess.TimeoutExpired:
        reason = "timeout"
    except OSError as error:
        _audit(spec, "failed", "launch_failed")
        raise ValueError("无法启动 Codex 取消归档") from error
    try:
        active = _archive_stamp(spec) is None
    except ERRORS as error:
        _audit(spec, "uncertain", "readback_failed")
        raise ValueError("取消归档结果待核实，未打开窗格") from error
    if reason or not active:
        result = "failed" if not active and reason == "cli_error" else "uncertain"
        _audit(spec, result, reason or "unconfirmed")
        raise ValueError("取消归档未确认，未打开窗格，请检查 Codex")
    _audit(spec, "unarchived", "confirmed")


def _matches(record, spec, proc):
    expected = [spec["cli"], *RESUME_ARGS[spec["cli"]], spec["conversation_id"]]
    return board_common.matches_command(record.get("command"), expected, proc.get("path"))


def _rex_json(deadline, *args, payload=None):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("Rex command timed out")
    stdout = subprocess.run(
        ["rex", "--autostart=false", *args],
        input=json.dumps(payload) if payload is not None else None,
        check=True,
        timeout=remaining,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    ).stdout
    data = json.loads(stdout)
    require(isinstance(data, dict), "Expected JSON object from Rex")
    return data


def _pending_path(key):
    return ROOT / f"restore-pending-{key}.json"


@contextmanager
def _restore_lock(spec):
    endpoint, cli, cid = spec["endpoint"], spec["cli"], spec["conversation_id"]
    legacy = codex_lock.restore_key(endpoint, cli, cid)
    with codex_lock.file_lock(ROOT, f"restore-{legacy}.lock"):
        if cli != "codex":
            yield legacy, legacy
            return
        with codex_lock.operation_lock(ROOT, cid, restore_endpoint=endpoint) as keys:
            yield keys


def _read_pending(key):
    data = codex_lock.read_record(_pending_path(key))
    if data is None:
        return None
    _canonical_uuid(data.get("idempotency_key"), "idempotency_key")
    return data


def _write_pending(key, record):
    path = _pending_path(key)
    tmp = path.with_name(path.name + ".new")
    encoded = json.dumps(record, ensure_ascii=False).encode("utf-8")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        os.fchmod(stream.fileno(), 0o600)
        stream.write(encoded)
    tmp.replace(path)


def _clear_pending(key):
    try:
        _pending_path(key).unlink()
    except FileNotFoundError:
        pass


def _session_exists(deadline, sid):
    sessions = _rex_json(deadline, "ls", "--json").get("sessions") or []
    require(isinstance(sessions, list), "Invalid session listing")
    return any(isinstance(s, dict) and s.get("session_id") == sid for s in sessions)


def _block_exists(deadline, sid, bid):
    try:
        listing = _rex_json(deadline, "block", "ls", "-s", sid, "--json")
    except subprocess.CalledProcessError:
        if not _session_exists(deadline, sid):
            return False
        raise
    blocks = listing.get("blocks") or []
    require(isinstance(blocks, list), "Invalid block listing")
    return any(isinstance(b, dict) and b.get("block_id") == bid for b in blocks)


def _inspect_session(deadline, sid):
    try:
        view = _rex_json(deadline, "session", "inspect", sid, "--json")
        listing = _rex_json(deadline, "block", "ls", "-s", sid, "--json")
    except subprocess.CalledProcessError:
        if not _session_exists(deadline, sid):
            return None
        raise
    return view, listing


def _probe_block(deadline, sid, bid):
    try:
        proc_resp = _rex_json(deadline, "block", "call", "-s", sid, "-b", bid, "process")
    except subprocess.CalledProcessError:
        if not _block_exists(deadline, sid, bid):
            return None
        raise
    proc = proc_resp.get("foreground")
    if (
        not isinstance(proc, dict)
        or type(proc.get("pid")) is not int
        or proc["pid"] <= 0
        or proc.get("name") in SHELLS
    ):
        return None

    try:
        rec_resp = _rex_json(
            deadline, "block", "call", "-s", sid, "-b", bid, "program_resume_records"
        )
    except subprocess.CalledProcessError:
        if not _block_exists(deadline, sid, bid):
            return None
        raise
    return proc, rec_resp.get("records")


def _match_block(spec, sid, wid, bid, proc, records):
    allowed_programs = ALLOWED_PROGRAMS[spec["cli"]]
    require(isinstance(records, list), "Missing resume records")
    chosen = [r for r in records if isinstance(r, dict) and r.get("chosen") is True]
    matched = [
        r for r in chosen
        if r.get("program") in allowed_programs and _matches(r, spec, proc)
    ]
    if not matched:
        return None
    require(len(chosen) == 1, "Ambiguous resume records for conversation")
    rec = chosen[0]
    owner = rec.get("owner")
    require(
        isinstance(owner, dict) and owner.get("pid") == proc["pid"],
        "Stale resume record for conversation",
    )
    require(
        _cwd_matches(proc.get("cwd"), spec["cwd"]),
        f"Conversation already open in {bid} with different cwd",
    )
    if rec.get("cwd") is not None:
        require(
            _cwd_matches(rec.get("cwd"), spec["cwd"]),
            f"Conversation already open in {bid} with different cwd",
        )
    return {
        "session_id": sid,
        "window_id": wid,
        "block_id": bid,
        "pid": proc["pid"],
    }


def _run_scan_tasks(tasks):
    if not tasks:
        return []
    with ThreadPoolExecutor(max_workers=min(SCAN_WORKERS, len(tasks))) as pool:
        futures = [pool.submit(task) for task in tasks]
        return [future.result() for future in futures]


def _scan_live(deadline, spec):
    who = _rex_json(deadline, "whoami", "--json")
    endpoint = who.get("endpoint")
    require(
        isinstance(endpoint, str) and endpoint.startswith("unix://") and endpoint == spec["endpoint"],
        "Wrong Rex server",
    )

    # Without an instance ID, keep the original CLI scan instead of trusting a separate Lua connection.
    # Never fall back after a partial or failed batch.
    instance = who.get("instance_id")
    if instance:
        sessions, probes = rex_snapshot.scan(deadline, instance, TERMINAL_FLAVOR)
    else:
        sessions = _rex_json(deadline, "ls", "--json").get("sessions")
        require(isinstance(sessions, list), "Invalid session listing")

    entry_ids = []
    session_labels = set()
    for session in sessions:
        require(isinstance(session, dict), "Invalid session entry")
        sid = full_id(session.get("session_id"), "session")
        entry_ids.append(sid)
        if isinstance(session.get("label"), str):
            session_labels.add(session["label"])

    session_ids = set(entry_ids)
    require(len(session_ids) == len(entry_ids), "Duplicate Rex session")
    if instance:
        inspected = [(s["view"], s) for s in sessions]
    else:
        inspected = _run_scan_tasks([partial(_inspect_session, deadline, sid) for sid in entry_ids])

    orig_view = None
    known_block_ids = set()
    candidates = []

    for sid, outcome in zip(entry_ids, inspected):
        if outcome is None:
            continue
        view, listing = outcome

        require(view.get("session_id") == sid, "Session changed during scan")
        if sid == spec["orig_session"]:
            orig_view = view

        blocks_map = {}
        for window in view.get("windows") or []:
            wid = full_id(window.get("window_id"), "window") if window.get("window_id") else None
            for layer in window.get("layers") or []:
                for block in layer.get("blocks") or []:
                    bid = full_id(block.get("block_id"), "block")
                    blocks_map[bid] = (wid, block.get("flavor"), block.get("label"))

        raw_blocks = listing.get("blocks")
        require(isinstance(raw_blocks, list), "Invalid block listing")
        for block in raw_blocks:
            require(isinstance(block, dict), "Invalid block entry")
            bid = full_id(block.get("block_id"), "block")
            if bid not in blocks_map:
                blocks_map[bid] = (None, block.get("flavor"), block.get("label"))

        require(known_block_ids.isdisjoint(blocks_map), "Block moved during scan")
        known_block_ids.update(blocks_map)
        require(spec["orig_block"] not in blocks_map, "Original block still exists")

        for bid, (wid, flavor, _label) in blocks_map.items():
            if flavor not in (None, TERMINAL_FLAVOR):
                continue
            candidates.append((sid, wid, bid))

    if instance:
        probed = [rex_snapshot.evidence(probes.get(bid), sid, bid) for sid, _, bid in candidates]
    else:
        probed = _run_scan_tasks([partial(_probe_block, deadline, sid, bid) for sid, _, bid in candidates])
    matches = []
    for (sid, wid, bid), evidence in zip(candidates, probed):
        if evidence is None:
            continue
        proc, records = evidence
        if proc is None or proc.get("name") in SHELLS:
            continue
        require(type(proc.get("pid")) is int and proc["pid"] > 0, "Invalid foreground PID")
        match = _match_block(spec, sid, wid, bid, proc, records)
        if match:
            matches.append(match)

    require(len(matches) <= 1, "Conversation already open in multiple blocks")
    return {
        "instance": instance,
        "session_ids": session_ids,
        "session_labels": session_labels,
        "orig_view": orig_view,
        "known_block_ids": known_block_ids,
        "existing": matches[0] if matches else None,
    }


def _startup_target(deadline, sid, bid, wid, instance):
    if instance:
        return rex_snapshot.target(deadline, sid, bid, instance=instance)
    view = _rex_json(deadline, "block", "inspect", bid, "-s", sid, "--json")
    block = view.get("block")
    require(view.get("session_id") == sid and isinstance(block, dict) and block.get("block_id") == bid,
            "Restored block changed during verification")
    if block.get("window_id"):
        wid = full_id(block["window_id"], "window")
    proc, records = _probe_block(deadline, sid, bid) or (None, [])
    return wid, proc, records


def _verify_restored(deadline, spec, sid, bid, wid, poll_interval, instance=None):
    allowed_programs = ALLOWED_PROGRAMS[spec["cli"]]
    observed_pid = None
    while time.monotonic() < deadline:
        try:
            window, proc, records = _startup_target(deadline, sid, bid, wid, instance)
        except (TimeoutError, subprocess.TimeoutExpired):
            break
        except ERRORS + (AttributeError,):
            return "inspect", wid, observed_pid, "Cannot verify restored block"
        if wid and window != wid:
            return "inspect", wid, observed_pid, "Restored block moved"
        wid = window
        if (not isinstance(proc, dict) or type(proc.get("pid")) is not int
                or proc["pid"] <= 0 or proc.get("name") in SHELLS):
            if poll_interval > 0:
                time.sleep(max(0, min(poll_interval, deadline - time.monotonic())))
            continue

        if not isinstance(records, list):
            return "inspect", wid, proc["pid"], "Invalid resume records payload"
        chosen = [r for r in records if isinstance(r, dict) and r.get("chosen") is True]
        if not chosen:
            observed_pid = proc["pid"]
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            if poll_interval > 0:
                time.sleep(min(poll_interval, remaining))
            continue
        if len(chosen) != 1:
            return "inspect", wid, proc["pid"], "Ambiguous resume records"

        rec = chosen[0]
        owner = rec.get("owner")
        if not isinstance(owner, dict) or owner.get("pid") != proc["pid"]:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            if poll_interval > 0:
                time.sleep(min(poll_interval, remaining))
            continue

        if (
            rec.get("program") not in allowed_programs
            or not _matches(rec, spec, proc)
            or not _cwd_matches(proc.get("cwd"), spec["cwd"])
            or (rec.get("cwd") is not None and not _cwd_matches(rec.get("cwd"), spec["cwd"]))
        ):
            return "inspect", wid, proc["pid"], "Verified resume record mismatch"

        return "restored", wid, proc["pid"], None

    return "timeout", wid, observed_pid, "Timed out waiting for verified resume record"


def _save_receipt(path, spec, target):
    tmp = path.with_suffix(".new")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as stream:
        json.dump({**_base_result(spec), **target}, stream)
    tmp.replace(path)


def _base_result(spec):
    return {
        "ticket": spec["ticket"],
        "cli": spec["cli"],
        "conversation_id": spec["conversation_id"],
        "generation": spec["generation"],
        "endpoint": spec["endpoint"],
        "cwd": str(spec["cwd"]),
    }


def _retry_codex(spec, pending, rpc_timeout, verify_timeout, poll_interval):
    if __package__:
        from . import codex_retry
    else:
        import codex_retry

    # Older pending files have no pid. Require both the exact launch command
    # and the live retry footer, even for a previously observed process.
    if any(pending.get(k) != v for k, v in _base_result(spec).items()):
        return None
    try:
        sid = full_id(pending.get("session_id"), "session")
        bid = full_id(pending.get("block_id"), "block")
        wid = full_id(pending.get("window_id"), "window")
    except (ValueError, TypeError, AttributeError):
        return None
    target = ("-s", sid, "-b", bid)
    deadline = time.monotonic() + rpc_timeout

    def read(*args):
        try:
            return _rex_json(deadline, *args)
        except (TimeoutError, subprocess.TimeoutExpired, subprocess.CalledProcessError):
            return None

    view = read("block", "inspect", bid, "-s", sid, "--json")
    if view is None:
        return None
    block = view.get("block")
    if (view.get("session_id") != sid or not isinstance(block, dict)
            or block.get("block_id") != bid or block.get("window_id") != wid):
        return None
    proc = (read("block", "call", *target, "process") or {}).get("foreground")
    if (
        not isinstance(proc, dict)
        or type(proc.get("pid")) is not int
        or proc["pid"] <= 0
        or proc.get("name") != "codex"
        or not _cwd_matches(proc.get("cwd"), spec["cwd"])
    ):
        return None
    pid = proc["pid"]
    if pending.get("pid", pid) != pid:
        return None
    records_resp = read("block", "call", *target, "program_resume_records")
    if records_resp is None or records_resp.get("records") != []:
        return None
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return None
    try:
        screen = subprocess.run(["rex", "--autostart=false", "capture", *target, "--trim"],
                                capture_output=True, text=True, check=True,
                                timeout=min(2, remaining)).stdout
    except (subprocess.TimeoutExpired, subprocess.CalledProcessError, OSError):
        return None
    if not codex_retry.retry_prompt(pid, spec["conversation_id"], screen):
        return None
    require(spec == _parse_ticket(spec["ticket"], _read_tasks()), "Ticket changed before retry")
    current = read("block", "call", *target, "process")
    if current is None:
        return None
    require(current.get("foreground") == proc, "重试目标已变化")
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return None
    try:
        subprocess.run(["rex", "--autostart=false", "send-key", *target, "r"],
                       capture_output=True, check=True, timeout=min(2, remaining))
    except (subprocess.TimeoutExpired, subprocess.CalledProcessError, OSError):
        return None
    outcome, window, owner, _ = _verify_restored(
        time.monotonic() + verify_timeout, spec, sid, bid, wid, poll_interval)
    if outcome == "restored" and window == wid and owner == pid:
        return dict(session_id=sid, window_id=wid, block_id=bid, pid=pid)
    return None


def restore(
    ticket,
    *,
    confirm_unarchive=None,
    on_unarchived=None,
    rpc_timeout=RPC_TIMEOUT,
    verify_timeout=VERIFY_TIMEOUT,
    poll_interval=POLL_INTERVAL,
):
    """Restore a settled historical ticket in a new window or session without duplicate opens."""
    require(
        isinstance(rpc_timeout, (int, float)) and not isinstance(rpc_timeout, bool) and rpc_timeout > 0,
        "Invalid rpc_timeout",
    )
    require(
        isinstance(verify_timeout, (int, float)) and not isinstance(verify_timeout, bool) and verify_timeout > 0,
        "Invalid verify_timeout",
    )
    require(
        isinstance(poll_interval, (int, float)) and not isinstance(poll_interval, bool) and poll_interval >= 0,
        "Invalid poll_interval",
    )

    spec = _parse_ticket(ticket, _read_tasks())
    result = _attempt(spec, rpc_timeout, verify_timeout, poll_interval)
    if result["status"] != "confirmation_required" or confirm_unarchive is None:
        return result
    # Never hold an operation lock while the user decides.
    if confirm_unarchive(ticket, spec["conversation_id"]) is not True:
        _audit(spec, "cancelled", "user_declined")
        return {**_base_result(spec), "status": "cancelled"}
    return _attempt(spec, rpc_timeout, verify_timeout, poll_interval, result["archive_stamp"],
                    on_unarchived)


def _attempt(spec, rpc_timeout, verify_timeout, poll_interval, approval=None, on_unarchived=None):
    ticket = spec["ticket"]
    with _restore_lock(spec) as (key, receipt_key):
        require(spec == _parse_ticket(ticket, _read_tasks()), "Ticket changed before restore")
        pending = _read_pending(key)
        scan = _scan_live(time.monotonic() + rpc_timeout, spec)

        receipt = ROOT / f"restored-{receipt_key}.json"
        if scan["existing"]:
            match = scan["existing"]
            _save_receipt(receipt, spec, match)
            _clear_pending(key)
            return {
                "status": "existing",
                **_base_result(spec),
                "session_id": match["session_id"],
                "window_id": match["window_id"],
                "block_id": match["block_id"],
                "pid": match["pid"],
                "deduplicated": True,
            }

        previous = codex_lock.read_record(receipt)
        if previous is None and spec["cli"] == "codex":
            legacy = codex_lock.restore_key(spec["endpoint"], spec["cli"], spec["conversation_id"])
            previous = codex_lock.read_record(ROOT / f"restored-{legacy}.json")
        if previous is not None:
            require(previous.get("conversation_id") == spec["conversation_id"] and previous.get("cli") == spec["cli"],
                    "Mismatched restore receipt")
            if previous.get("endpoint") == spec["endpoint"]:
                require(previous["block_id"] not in scan["known_block_ids"], "原恢复窗格仍在，当前身份待核实")
            else:
                # A scan on this endpoint cannot establish that a foreign pane has exited.
                pid = previous.get("pid")
                require(type(pid) is int and pid > 0, "Invalid restored process")
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    pass
                else:
                    raise ValueError("原恢复进程仍在其他 Rex 服务中，请先核实")
        if spec["cli"] == "codex":
            stamp = _archive_stamp(spec)
            if approval is not None and stamp != approval:
                _audit(spec, "skipped", "archive_changed")
                raise ValueError("归档状态已变化，请重新核验")
            if stamp is not None:
                if pending is not None:
                    _audit(spec, "skipped", "restore_pending")
                    raise ValueError("已有待核实的恢复操作，不能取消归档")
                if not spec["bound"]:
                    _audit(spec, "skipped", "unverified_binding")
                    raise ValueError("缺少可信的归档会话绑定")
                owner = codex_lock.writer_owner(spec["conversation_id"])
                if owner != "free":
                    _audit(spec, "skipped", "writer_" + owner)
                    raise ValueError("无法确认 Writer 空闲，请先核实占用")
                if approval is None:
                    return {**_base_result(spec), "status": "confirmation_required", "archive_stamp": stamp,
                            "reason": "已归档，需用户确认取消归档并恢复"}
                _unarchive(spec, stamp)
                if on_unarchived is not None:
                    on_unarchived()
                try:
                    scan = _scan_live(time.monotonic() + rpc_timeout, spec)
                    require(not scan["existing"] and _archive_stamp(spec) is None
                            and codex_lock.writer_owner(spec["conversation_id"]) == "free",
                            "恢复目标已被占用")
                    result = _create(spec, scan, key, receipt, rpc_timeout, verify_timeout, poll_interval)
                except ERRORS as error:
                    _audit(spec, "resume_failed", "inspect")
                    raise ValueError("已取消归档，打开会话未确认，请检查 Rex") from error
                _audit(spec, "resumed" if result["status"] == "restored" else "resume_failed", result["status"])
                return dict(result, unarchived=True)
            owner = codex_lock.writer_owner(spec["conversation_id"])
            if owner != "free":
                if owner in ("desktop", "daemon", "other"):
                    source = {"desktop": "桌面端", "daemon": "共享 daemon", "other": "其他进程"}[owner]
                    reason = f"Codex {source}占用中 · 释放后按 O 重试"
                else:
                    reason = "无法确认 Writer 空闲 · 请先核实占用"
                return {**_base_result(spec), "status": "locked", "owner": owner,
                        "reason": reason, "pending": pending is not None}
            if (pending and pending.get("block_id") in scan["known_block_ids"]
                    and pending.get("window_id")):
                target = _retry_codex(spec, pending, rpc_timeout, verify_timeout, poll_interval)
                if target:
                    _save_receipt(receipt, spec, target)
                    _clear_pending(key)
                    return {**_base_result(spec), **target, "status": "restored",
                            "retried": True, "deduplicated": True}

        if pending is not None:
            return {
                "status": "pending",
                **_base_result(spec),
                "mode": pending.get("mode"),
                "session_id": pending.get("session_id"),
                "window_id": pending.get("window_id"),
                "block_id": pending.get("block_id"),
                "idempotency_key": pending["idempotency_key"],
                "pending": True,
                "deduplicated": False,
                "reason": pending.get("reason") or "Previous restore is pending; inspect Rex before retrying",
            }

        return _create(spec, scan, key, receipt, rpc_timeout, verify_timeout, poll_interval)


def _create(spec, scan, key, receipt, rpc_timeout, verify_timeout, poll_interval):
    ticket = spec["ticket"]
    require(spec == _parse_ticket(ticket, _read_tasks()), "Ticket changed during restore")
    idempotency_key = str(uuid4())
    role_base = f"restore-{spec['role']}-{spec['ticket']}"
    base_label = role_base if len(role_base.encode("utf-8")) <= 128 else f"restore-{spec['ticket']}"

    if scan["orig_view"] is not None:
        mode = "new_window"
        orig_windows = scan["orig_view"].get("windows") or []
        used_win_labels = {
            w.get("label") for w in orig_windows if isinstance(w, dict) and w.get("label")
        }
        used_block_labels = {
            b.get("label")
            for w in orig_windows
            if isinstance(w, dict)
            for layer in w.get("layers") or []
            for b in layer.get("blocks") or []
            if isinstance(b, dict) and b.get("label")
        }
        window_label = _unique_label(base_label, used_win_labels)
        block_label = _unique_label(base_label, used_block_labels)
        block_node = {
            "block": {
                "label": block_label,
                "flavor": TERMINAL_FLAVOR,
                "options": {"command": spec["command"], "cwd": str(spec["cwd"])},
            }
        }
        payload = {
            "window_label": window_label,
            "layout": block_node,
            "focus": False,
            "idempotency_key": idempotency_key,
        }
        target_session = spec["orig_session"]
        api_args = ("api", "call", "-s", target_session, "session.new_window", "-")
    else:
        mode = "new_session"
        session_label = _unique_label(f"restore-{spec['ticket']}", scan["session_labels"])
        window_label = _unique_label(base_label, set())
        block_label = window_label
        block_node = {
            "block": {
                "label": block_label,
                "flavor": TERMINAL_FLAVOR,
                "options": {"command": spec["command"], "cwd": str(spec["cwd"])},
            }
        }
        payload = {
            "label": session_label,
            "idempotency_key": idempotency_key,
            "initial_windows": [{"window_label": window_label, "layout": block_node}],
        }
        target_session = None
        api_args = ("api", "call", "session.create", "-")

    pending_record = {
        **_base_result(spec),
        "mode": mode,
        "idempotency_key": idempotency_key,
        "state": "creating",
        "session_id": target_session,
        "window_id": None,
        "block_id": None,
        "created_at": int(time.time()),
    }
    _write_pending(key, pending_record)

    def failed(status, reason):
        pending_record.update(state=status, reason=reason)
        _write_pending(key, pending_record)
        return dict(_base_result(spec), status=status, mode=mode, session_id=target_session,
                    window_id=None, block_id=None, idempotency_key=idempotency_key,
                    pending=True, deduplicated=False, reason=reason)

    try:
        created = _rex_json(time.monotonic() + rpc_timeout, *api_args, payload=payload)
    except (TimeoutError, subprocess.TimeoutExpired):
        return failed("timeout", "Rex creation timed out; inspect before retrying")
    except ERRORS as error:
        return failed("inspect", f"Rex creation failed: {type(error).__name__}")

    try:
        if mode == "new_window":
            new_sid = spec["orig_session"]
            window = created
        else:
            new_sid = full_id(created.get("session_id"), "session")
            require(new_sid not in scan["session_ids"], "Creation returned an existing session")
            windows = created.get("initial_windows")
            require(isinstance(windows, list) and len(windows) == 1, "Invalid initial_windows")
            window = windows[0]
            require(isinstance(window, dict), "Invalid initial window entry")
        block_ids = window.get("block_ids")
        require(isinstance(block_ids, list) and len(block_ids) == 1, "Invalid creation block_ids")
        new_bid = full_id(block_ids[0], "block")
        require(new_bid not in scan["known_block_ids"], "Creation returned an existing block")
        new_wid = full_id(window["window_id"], "window") if window.get("window_id") else None
    except (ValueError, TypeError, AttributeError) as error:
        return failed("inspect", f"Invalid creation response: {error}")

    pending_record.update(
        state="verifying",
        session_id=new_sid,
        window_id=new_wid,
        block_id=new_bid,
    )
    _write_pending(key, pending_record)

    outcome, verified_wid, pid, reason = _verify_restored(
        time.monotonic() + verify_timeout,
        spec,
        new_sid,
        new_bid,
        new_wid,
        poll_interval,
        instance=scan["instance"],
    )
    if outcome == "restored":
        _save_receipt(receipt, spec, dict(session_id=new_sid, window_id=verified_wid,
                                         block_id=new_bid, pid=pid))
        _clear_pending(key)
        return {
            "status": "restored",
            **_base_result(spec),
            "mode": mode,
            "session_id": new_sid,
            "window_id": verified_wid,
            "block_id": new_bid,
            "pid": pid,
            "idempotency_key": idempotency_key,
            "deduplicated": False,
        }

    if pid and spec["cli"] == "codex":
        pending_record["pid"] = pid
    pending_record.update(state=outcome, window_id=verified_wid, reason=reason)
    _write_pending(key, pending_record)
    return {
        "status": outcome,
        **_base_result(spec),
        "mode": mode,
        "session_id": new_sid,
        "window_id": verified_wid,
        "block_id": new_bid,
        "pid": pid,
        "idempotency_key": idempotency_key,
        "pending": True,
        "deduplicated": False,
        "reason": reason,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ticket", help="settled historical Rex ticket ID")
    args = parser.parse_args(argv)

    def confirm(ticket, cid):
        print(f"{ticket} · {cid} 已归档，取消归档并恢复？[y/N] ", file=sys.stderr, end="", flush=True)
        return sys.stdin.readline().strip().lower() == "y"

    result = restore(args.ticket, confirm_unarchive=confirm if sys.stdin.isatty() and sys.stderr.isatty() else None)
    print(json.dumps(result, ensure_ascii=False))
    status = result.get("status")
    if status in ("restored", "existing"):
        return 0
    if status == "timeout":
        return 124
    return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ERRORS as error:
        sys.exit(
            str(error)
            if type(error) is ValueError
            else f"{type(error).__name__}: inspect Rex before retrying"
        )
