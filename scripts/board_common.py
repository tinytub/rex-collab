"""Small stdlib helpers shared by board and lifecycle scripts."""

import subprocess
import time
from uuid import UUID

CLOSED = ("accepted", "resolved")
TASK = r"[A-Za-z0-9_-]{1,64}"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def receipt_candidate(row, *, recheck=False):
    state = row.get("state")
    pending = state in ("submitted", "acknowledged", "uncertain") or (recheck and state == "failed")
    return (row.get("auto_receipt") is True and pending
            and row.get("cli") in ("codex", "claude") and not row.get("codex_binding_conflict")
            and not row.get("contested_thread_id") and not row.get("native_receipt"))


def open_tasks(tasks):
    return (row for row in tasks.values() if row["state"] not in CLOSED)


def conversation_busy(tasks, cli, cid, *, exclude=None):
    # A conversation follows the CLI across blocks, runs and Rex endpoints.
    return bool(cid) and any(
        (exclude is None or row.get("task") != exclude) and row.get("cli", "codex") == cli
        and cid in (row.get("conversation_id"), row.get("thread_id"), row.get("contested_thread_id"))
        for row in open_tasks(tasks)
    )


def full_id(value, kind):
    prefix = kind + ":"
    if not value.startswith(prefix) or str(UUID(value[len(prefix):])) != value[len(prefix):]:
        raise ValueError(f"Expected a full {kind} ID")
    return value


def read_rex(deadline, *args):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError
    return subprocess.run(
        ["rex", "--autostart=false", *args], check=True, timeout=remaining,
        text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    ).stdout


def submit(deadline, session, block, text, recheck):
    """Stage input once. An ambiguous response must never trigger another paste."""
    target = ["-s", session, "-b", block]
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError
    subprocess.run(["rex", "--autostart=false", "send", *target], input=text,
                   text=True, check=True, timeout=remaining, capture_output=True)
    # Let the terminal consume bracketed paste before sending a separate key.
    time.sleep(0.3)
    recheck()
    read_rex(deadline, "send-key", *target, "enter")


def matches_command(command, expected, process_path):
    """Rex may report the foreground binary's exact path instead of its CLI name."""
    if not isinstance(command, list) or len(command) < 3:
        return False
    if command[3:] and not (expected[:2] == ["codex", "resume"] and command[3:] == ["--no-daemon"]):
        return False
    program, action, cid = command[:3]
    if program != expected[0] and not (
        isinstance(process_path, str) and process_path.startswith("/") and program == process_path
    ):
        return False
    return cid == expected[2] and (action == expected[1] or
                                  expected[0] == "agy" and action in ("--resume", "--conversation"))
