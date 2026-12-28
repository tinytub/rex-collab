"""Read the task registry and sample Rex metadata without touching panes."""

from functools import cache
import json
from pathlib import Path
import re
import runpy
import subprocess
import time

if __package__:
    from . import board_common
else:
    import board_common

require = board_common.require
TASK = board_common.TASK
ROOT = Path.home() / ".local/state/rex-collab"
ERRORS = (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError)


@cache
def _release_life():
    return runpy.run_path(str(Path(__file__).with_name("release-team.py")))


life = {
    "ROOT": ROOT,
    "ERRORS": ERRORS,
    "full_id": board_common.full_id,
    "read": board_common.read_rex,
}
TIMEOUT = 4
WORKERS = 4
CLOSED = board_common.CLOSED
TEXT = ("team", "role", "project", "cli", "member", "session", "state", "scope", "check")


def registry_stamp():
    stamp = []
    for name in ("tasks.json", "runs.json"):
        try:
            info = (life["ROOT"] / name).stat()
            stamp.append((info.st_ino, info.st_mtime_ns, info.st_size))
        except FileNotFoundError:
            stamp.append(None)
    return stamp


def _read(name):
    # Writers replace the file atomically. Read one generation without taking the writer lock.
    try:
        data = (life["ROOT"] / name).read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    records = json.loads(data)
    require(isinstance(records, dict), f"Invalid {name} registry")
    return records


def load_runs():
    runs = _read("runs.json")
    for key, run in runs.items():
        require(isinstance(run, dict) and re.fullmatch(TASK, key)
                and all(isinstance(run.get(k), str) and run[k] for k in ("title", "project"))
                and run.get("phase") in ("planning", "working", "review", "writing", "done")
                and isinstance(run.get("summary", ""), str)
                and type(run.get("started_at")) is int
                and (run["phase"] != "done" or type(run.get("finished_at")) is int),
                "Invalid run metadata")
    return runs


def load_tasks():
    tasks = _read("tasks.json")
    for ticket, row in tasks.items():
        require(isinstance(row, dict) and re.fullmatch(TASK, ticket)
                and row.get("task") == ticket, "Invalid tasks.json ticket")
        for key in TEXT:
            require(isinstance(row.get(key), str) and row[key].strip(), f"{ticket}: invalid {key}")
        for key in ("note", "evidence", "baseline", "result"):
            require(isinstance(row.get(key, ""), str), f"{ticket}: invalid {key}")
        for key in ("run_id", "replaces", "continues"):
            if key in row:
                require(isinstance(row[key], str) and re.fullmatch(TASK, row[key]),
                        f"{ticket}: invalid {key}")
        for key in ("reported_at", "closed_at"):
            require(type(row.get(key, 0)) is int, f"{ticket}: invalid {key}")
        events = row.get("events", [])
        require(isinstance(events, list) and all(
            isinstance(e, dict) and type(e.get("step")) is int and type(e.get("at")) is int
            and e.get("kind") in ("step", "retrying", "recovered") and isinstance(e.get("text"), str)
            for e in events), f"{ticket}: invalid events")
        require(type(row.get("created")) is int and type(row.get("step", 0)) is int,
                f"{ticket}: invalid created or step")
        require(isinstance(row.get("writes"), list)
                and all(isinstance(path, str) and path.strip() for path in row["writes"]),
                f"{ticket}: invalid writes")
    return list(tasks.values())


def _check_target(row, deadline, endpoint):
    require(isinstance(endpoint, str) and endpoint.startswith("unix://") and endpoint == row["endpoint"],
            "Wrong Rex server")
    life["full_id"](row["session"], "session")
    bid = life["full_id"](row["member"], "block")
    require(type(row.get("pid")) is int and row["pid"] > 0
            and all(isinstance(row.get(k), str) and row[k] for k in ("name", "path", "cwd")),
            "Missing process identity")
    view = json.loads(life["read"](deadline, "block", "inspect", bid, "-s", row["session"], "--json"))
    block = view["block"]
    require(view["session_id"] == row["session"] and block["block_id"] == bid
            and block["label"] == row["role"], "Original block changed")
    release = _release_life()
    release["pinned_process"](deadline, row, bid)
    release["verify_thread"](row, deadline)
    return life["full_id"](block["window_id"], "window")


def _endpoint(deadline):
    return json.loads(life["read"](deadline, "whoami", "--json"))["endpoint"]


def verify_target(row):
    def assignment(item):
        keys = ("task", "team", "role", "project", "cli", "member", "session", "scope", "check", "writes",
                "baseline", "created", "endpoint", "pid", "name", "path", "cwd", "digest", "delivery",
                "run_id", "replaces", "continues", "thread_id", "conversation_id", "generation")
        return tuple(item.get(key) for key in keys)

    def check_ticket():
        require(any(item["task"] == row["task"] and item["state"] not in CLOSED
                    and assignment(item) == assignment(row) for item in load_tasks()),
                "Ticket closed, missing or replaced")

    try:
        require(row["state"] not in CLOSED, "Ticket already closed")
        check_ticket()
        deadline = time.monotonic() + TIMEOUT
        window = _check_target(row, deadline, _endpoint(deadline))
        check_ticket()
        return window
    except (KeyError, TypeError, AttributeError, subprocess.SubprocessError) as error:
        raise ValueError("Cannot verify Rex target") from error


def _status(row, deadline, endpoint):
    try:
        _check_target(row, deadline, endpoint)
        raw = life["read"](deadline, "block", "call", "-s", row["session"], "-b", row["member"],
                           "program_status")
        records = json.loads(raw).get("records") or []
        if not records:
            return "unknown"
        record, = records
        app = {"claude": "claude-code", "agy": "antigravity"}.get(row["cli"], row["cli"])
        require(not record.get("id") and record["app"] == app
                and all(record["owner"][k] == row[k] for k in ("pid", "name")), "Stale program status")
        state = record["state"]
        return state if state in ("working", "blocked", "error", "done", "idle") else "unknown"
    except (TimeoutError, subprocess.TimeoutExpired):
        return "unknown"
    except (OSError, subprocess.SubprocessError):
        return "offline"
    except (ValueError, KeyError, TypeError, AttributeError):
        return "inspect"


def target_states(tasks):
    # Blocks are globally unique, so one list covers every session and moved panes.
    rows = list(tasks)
    result = {row["task"]: "unknown" for row in rows}
    if not result:
        return result
    deadline = time.monotonic() + TIMEOUT
    try:
        endpoint = _endpoint(deadline)
        require(isinstance(endpoint, str) and endpoint.startswith("unix://"), "Expected local Rex server")
        raw = life["read"](deadline, "block", "ls", "-A", "-q", "--short=false")
        lines = [line.strip() for line in raw.splitlines() if line.strip()]
        require(lines, "Empty block list")
        blocks = {life["full_id"](line, "block") for line in lines}
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError):
        return result
    for row in rows:
        try:
            require(row.get("endpoint") == endpoint, "Wrong Rex server")
            bid = life["full_id"](row.get("member"), "block")
        except (ValueError, TypeError, AttributeError):
            continue
        result[row["task"]] = "present" if bid in blocks else "closed"
    return result


def sample(rows):
    from concurrent.futures import ThreadPoolExecutor, wait

    active = {row["task"]: row for row in rows if row["state"] not in CLOSED}
    result = dict.fromkeys(active, "unknown")
    if not active:
        return result
    deadline = time.monotonic() + TIMEOUT
    try:
        endpoint = _endpoint(deadline)
    except (TimeoutError, subprocess.TimeoutExpired):
        return result
    except (OSError, subprocess.SubprocessError):
        return dict.fromkeys(active, "offline")
    except (ValueError, KeyError, TypeError):
        return dict.fromkeys(active, "inspect")
    pool = ThreadPoolExecutor(max_workers=WORKERS)
    try:
        jobs = {pool.submit(_status, row, deadline, endpoint): ticket for ticket, row in active.items()}
        done, _ = wait(jobs, timeout=max(0, deadline - time.monotonic()))
        result.update((jobs[job], job.result()) for job in done)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return result
