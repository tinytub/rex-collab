"""Plan one parallel wave and reconcile its receipts. No agent or Rex side effects."""

import argparse
import json
from pathlib import Path
import re
import runpy
import secrets
import sys

full_id = runpy.run_path(str(Path(__file__).with_name("wait-team.py")))["full_id"]
MODES = ("auto", "rex-only", "hybrid")


def required(row, key):
    value = row[key]
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Expected a nonempty {key}")
    return value


def ownership(rows):
    """Include the coordinator. Compare actual paths, including symlinked parents."""
    owners = {}
    for row in rows:
        role = required(row, "role")
        if role in owners:
            raise ValueError(f"Duplicate role: {role}")
        paths = row["writes"]
        if not isinstance(paths, list):
            raise ValueError("Specify a list of write paths, or [] for read-only")
        resolved = []
        for path in paths:
            if not isinstance(path, str) or not path.strip() or re.search(r"[*?\[]", path):
                raise ValueError("Use literal file or directory names")
            target = Path(path).expanduser().resolve()
            for owner, roots in owners.items():
                if any(root == target or target in root.parents or root in target.parents for root in roots):
                    raise ValueError(f"Overlapping writes: {owner} and {role}")
            resolved.append(target)
        row["writes"] = list(map(str, resolved))
        owners[role] = resolved


def validate(team, *, bound=False):
    members = team["members"]
    if not isinstance(members, list) or not members:
        raise ValueError("Expected at least one assignment")
    ownership([team["lead"], *members])
    tickets = set()
    active = set()
    reserved = {team.get("standby"), *team.get("skipped", [])}
    for member in members:
        required(member, "scope")
        required(member, "check")
        ticket = required(member, "task")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", ticket) or ticket in tickets:
            raise ValueError("Invalid or duplicate task ID")
        tickets.add(ticket)
        if not bound and "member" not in member:
            continue
        endpoint = required(member, "member")
        if member["via"] == "rex":
            full_id(required(member, "session"), "session")
            full_id(endpoint, "block")
        elif "session" in member or endpoint.startswith("block:"):
            raise ValueError("A native assignment cannot use a Rex address")
        if endpoint in reserved:
            raise ValueError("Reserved standby or skipped pane")
        if endpoint in active:
            raise ValueError("Worker assigned twice in one wave")
        active.add(endpoint)
    routes = {m["via"] for m in members}
    mode = team["mode"]
    if mode not in MODES or not routes <= {"native", "rex"}:
        raise ValueError("Unknown mode or route")
    if mode == "rex-only" and "native" in routes:
        raise ValueError("Native assignment conflicts with rex-only")
    if mode == "hybrid" and routes != {"native", "rex"}:
        raise ValueError("Hybrid requires both native and Rex workers")


def plan(team, native=False):
    """The host explicitly signals whether native delegation is available and authorized."""
    if "reports" in team or "checks" in team:
        raise ValueError("Start a new wave without previous results")
    mode = team.setdefault("mode", "auto")
    members = team["members"]
    has_rex = any(m.get("via") == "rex" for m in members)
    for member in members:
        if member.get("via", "auto") == "auto":
            if has_rex and native and mode != "rex-only":
                member["via"] = "native"
            else:
                member["via"] = "rex"
                has_rex = True
        if member["via"] == "native" and not native:
            raise ValueError("Native delegation unavailable or unauthorized")
        member.setdefault("task", "R" + secrets.token_hex(6))
    validate(team)
    return team


def reconcile(team):
    validate(team, bound=True)
    checks = team.get("checks", {})
    if not isinstance(checks, dict):
        raise ValueError("Expected coordinator checks keyed by task")
    reports = {}
    for report in team.get("reports", []):
        task = required(report, "task")
        if task in reports:
            raise ValueError("Duplicate receipt")
        reports[task] = report
    states = {}
    for member in team["members"]:
        task = member["task"]
        report = reports.pop(task, None)
        state = "pending"
        if report is not None:
            if any(report.get(k) != member.get(k) for k in ("via", "member", "session")):
                raise ValueError(f"Wrong receipt source for {task}")
            required(report, "evidence")
            status = required(report, "status")
            if status not in ("DONE", "BLOCKED"):
                raise ValueError("Expected DONE or BLOCKED")
            state = "blocked" if status == "BLOCKED" else "reported"
            if status == "DONE" and task in checks:
                required(checks, task)
                state = "accepted"
        states[task] = state
    if reports:
        raise ValueError("Receipt for unknown task")
    if any(states.get(task) != "accepted" for task in checks):
        raise ValueError("Cannot verify an unknown, blocked or missing receipt")
    return {"states": states, "accepted": all(s == "accepted" for s in states.values())}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("plan", "check"))
    parser.add_argument("--native", action="store_true", help="host can delegate native tasks")
    args = parser.parse_args()
    team = json.load(sys.stdin)
    if args.action == "plan":
        print(json.dumps(plan(team, args.native), ensure_ascii=False, indent=2))
        return 0
    result = reconcile(team)
    print(json.dumps(result))
    return 0 if result["accepted"] else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, KeyError, TypeError, AttributeError, OSError, RuntimeError) as error:
        sys.exit(f"Invalid roster: {error}")
