"""Read-only Rex hints for a coordinator. Never send input or approve prompts."""

import argparse
import json
import re
import secrets
import subprocess
import sys
import time
from uuid import UUID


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


def observe(session, block, task, deadline, expected=None):
    target = ("-s", session, "-b", block)
    records = json.loads(read_rex(deadline, "block", "call", *target, "program_status"))
    records = records.get("records") or []
    screen = read_rex(deadline, "capture", *target, "--trim", "--unwrap")
    tail = [line.strip() for line in screen.splitlines() if line.strip()][-100:]
    if any(re.search(r"trust (this|the) (folder|directory|project)|sign in to continue|"
                     r"allow this (command|action)|do you want to proceed|是否信任|需要登录",
                     line, re.I) for line in tail[-10:]):
        return "blocked"
    if not records or all(r["state"] == "working" for r in records):
        return "pending"
    proc = json.loads(read_rex(deadline, "block", "call", *target, "process"))["foreground"]
    current = [r for r in records if proc and r.get("owner", {}).get("pid") == proc["pid"]]
    apps = {r["app"] for r in current}
    if len(apps) != 1 or not apps <= {"antigravity", "claude-code", "codex"}:
        return "inspect"
    # Claude Code can publish a second record for a background job under the same PID.
    states = {r["state"] for r in current}
    if not states <= {"working", "idle", "done"}:
        return "inspect"
    if "working" in states:
        return "pending"
    if expected is not None and (current[0]["app"], proc.get("cwd")) != expected:
        return "inspect"
    if task is None:
        return "check_input"
    # A turn ending is insufficient. Match an assistant line, never a quoted prompt.
    prefix = r"[⏺•●]\s+"
    if current[0]["app"] == "antigravity":
        # AGY can print an unbulleted answer after its tool or turn summary.
        for i in range(len(tail) - 1, -1, -1):
            if tail[i].startswith("> "):
                tail = tail[i + 1:]
                break
            if tail[i].startswith(("● ", "▸ ")):
                tail = tail[i:]
                prefix = r"(?:[⏺•●]\s+)?"
                break
    marker = re.compile(prefix + r"\[" + re.escape(task) + r" (DONE|BLOCKED)\]\s+\S")
    for line in reversed(tail):
        match = marker.match(line)
        if match and states == {"done"}:
            return "report" if match[1] == "DONE" else "blocked"
    return "pending"


def wait(session, targets, timeout, *, expected=None):
    start = time.monotonic()
    deadline = start + timeout
    results = {block: {"state": "pending"} for block in targets}
    while time.monotonic() < deadline:
        for block, task in targets.items():
            if results[block]["state"] != "pending":
                continue
            try:
                state = observe(session, block, task, deadline, expected[block] if expected else None)
            except (TimeoutError, subprocess.TimeoutExpired):
                return "timeout", results
            except (subprocess.CalledProcessError, OSError, ValueError, TypeError, KeyError):
                state = "inspect"
            if state != "pending":
                elapsed = round((time.monotonic() - start) * 1000)
                results[block] = {"state": state, "observed_ms": elapsed}
                if state == "check_input":
                    results[block]["task"] = "R" + secrets.token_hex(4)
        states = {item["state"] for item in results.values()}
        if states & {"blocked", "inspect"}:
            return "attention", results
        if "check_input" in states or "pending" not in states:
            return "observed", results
        time.sleep(max(0, min(1, deadline - time.monotonic())))
    return "timeout", results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session", required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--ready", nargs="+", metavar="BLOCK")
    mode.add_argument("--report", action="append", nargs=2, metavar=("BLOCK", "TASK"))
    parser.add_argument("--timeout", type=int, default=60)
    args = parser.parse_args()
    pairs = args.report or [(block, None) for block in args.ready]
    try:
        full_id(args.session, "session")
        targets = {full_id(block, "block"): task for block, task in pairs}
    except ValueError:
        parser.error("Use full session and block IDs")
    if len(targets) != len(pairs) or args.timeout <= 0:
        parser.error("Use distinct blocks and a positive timeout in seconds")
    if args.report and (len(set(targets.values())) != len(targets) or any(
            not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", task) for task in targets.values())):
        parser.error("Use distinct alphanumeric task IDs with optional '-' or '_'")
    start = time.monotonic()
    status, results = wait(args.session, targets, args.timeout)
    print(json.dumps({"status": status, "blocks": results,
                      "wait_ms": round((time.monotonic() - start) * 1000)}))
    return {"observed": 0, "attention": 1, "timeout": 124}[status]


if __name__ == "__main__":
    sys.exit(main())
