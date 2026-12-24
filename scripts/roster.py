"""Plan one parallel wave and reconcile its receipts. No agent or Rex side effects."""

import argparse
import hashlib
import json
import os
import subprocess
from pathlib import Path
import re
import runpy
import secrets
import shutil
import sys

full_id = runpy.run_path(str(Path(__file__).with_name("wait-team.py")))["full_id"]
MODES = ("auto", "rex-only", "hybrid")
DUTIES = ("planner", "implementer", "reviewer")
CLI = {"omp": "omp", "agy": "agy", "claude-code": "claude", "claude": "claude", "codex": "codex"}


def snapshot():
    """Record dirty paths only. A different HEAD invalidates the entire review."""
    def git(*args):
        return subprocess.check_output(["git", "--no-optional-locks", *args])

    if git("rev-parse", "--show-prefix").strip():
        raise ValueError("Run from the repository root")
    head = git("rev-parse", "--verify", "HEAD").decode().strip()
    entries = git("status", "--porcelain=v2", "-z", "--untracked-files=all",
                  "--no-renames", "--ignore-submodules=none")
    paths = {}
    for entry in entries.split(b"\0"):
        if not entry:
            continue
        if entry.startswith(b"? "):
            name = entry[2:]
        elif entry.startswith(b"1 "):
            fields = entry.split(b" ", 8)
            if fields[2] != b"N...":
                raise ValueError("Review changed submodules separately")
            name = fields[8]
        else:
            raise ValueError("Resolve conflicts before review")
        path = Path(os.fsdecode(name))
        digest = hashlib.sha256(entry + b"\0")
        # Never read a deleted child through a replacement directory symlink.
        if any(parent.is_symlink() for parent in path.parents):
            digest.update(b"missing")
        elif path.is_symlink():
            digest.update(b"link" + os.readlink(name))
        elif path.is_file():
            digest.update(b"file")
            with path.open("rb") as src:
                for chunk in iter(lambda: src.read(131072), b""):
                    digest.update(chunk)
        elif not path.exists() or path.is_dir() and not name.endswith(b"/"):
            digest.update(b"missing")
        else:
            raise ValueError("Unsupported worktree entry")
        paths[os.fsdecode(name)] = digest.hexdigest()
    return {"head": head, "paths": paths}


def drift(before):
    after = snapshot()
    if before["head"] != after["head"]:
        return {"full_review": True}
    old, new = before["paths"], after["paths"]
    changed = sorted(k for k in old.keys() | new.keys() if old.get(k) != new.get(k))
    return {"recheck": changed} if changed else {}


def check_review(team):
    mode = team["review"]
    members = team["members"]
    if mode not in ("independent", "complementary", "incremental"):
        raise ValueError("Unknown review mode")
    if any(m["writes"] or m.get("duty", "reviewer") != "reviewer" for m in members):
        raise ValueError("Assign read-only reviewers in a review wave")
    scopes = {" ".join(required(m, "scope").split()).casefold() for m in members}
    if mode == "independent" and len(scopes) != 1:
        raise ValueError("Independent reviewers need the same full scope")
    if mode == "complementary" and len(scopes) != len(members):
        raise ValueError("Give each complementary reviewer a distinct scope")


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


def watch_row(team, watch):
    old = required(watch, "task")
    if watch["role"] == "lead":
        row = team["lead"]
    elif watch["role"] == "worker":
        row = next((m for m in team["members"] if m["task"] == old), None)
    else:
        raise ValueError("Unknown replacement role")
    if (not row or row["writes"] or row.get("via") != "rex" or row["task"] != old
            or row["member"] != full_id(watch["source"], "block")
            or row["session"] != full_id(watch["session"], "session")):
        raise ValueError("Expected a bound read-only Rex assignment")
    return row


def check_planning(team):
    rows = [team["lead"], *team["members"]]
    for row in rows:
        if "duty" in row and row["duty"] not in DUTIES:
            raise ValueError("Unknown duty")
    planners = [r for r in rows if r.get("duty") == "planner"]
    if "planning" in team:
        flags = team["planning"]
        if not isinstance(flags, dict) or any(k not in ("complex", "ready", "requested")
                                              or not isinstance(v, bool) for k, v in flags.items()):
            raise ValueError("Expected boolean planning flags: complex, ready, requested")
        needed = flags.get("requested", False) or (flags.get("complex", False) and not flags.get("ready"))
        if needed != bool(planners):
            raise ValueError("Missing planner" if needed else "No planner needed for this wave")
    if planners and any(r["writes"] or r.get("duty") == "implementer" for r in rows):
        raise ValueError("Complete the read-only planning wave before implementation")


def cli_names(names):
    if not isinstance(names, list) or any(not isinstance(n, str) or n not in CLI for n in names):
        raise ValueError("Expected a list of supported CLI names")
    return [CLI[n] for n in names]


def select_agents(team):
    excluded = set(cli_names(team.get("exclude", [])))
    preferences = None
    for row in team["members"]:
        if row["via"] != "rex":
            continue
        if "agent" in row:
            choices = cli_names([row["agent"]])
        elif "member" in row and (excluded or "duty" in row):
            raise ValueError("Supply the verified agent for an existing Rex member")
        elif "duty" in row:
            if preferences is None:
                settings = runpy.run_path(str(Path(__file__).with_name("settings.py")))["section"]
                preferences = {d: cli_names(order) for d, order in settings("preferences").items()}
                for duty, order in preferences.items():
                    if duty not in DUTIES or not order:
                        raise ValueError(f"Invalid preference for {duty}")
            if row["duty"] not in preferences:
                continue
            choices = preferences[row["duty"]]
        else:
            continue
        for name in choices:
            if name not in excluded and shutil.which(name):
                row["agent"] = name
                break
        else:
            raise ValueError(f"No available permitted CLI for {row['role']}")


def validate(team, *, bound=False):
    members = team["members"]
    if not isinstance(members, list) or not members:
        raise ValueError("Expected at least one assignment")
    ownership([team["lead"], *members])
    check_planning(team)
    if "review" in team:
        check_review(team)
    lead = team["lead"]
    watch = team.get("failover", {})
    reserved = {team.get("standby"), watch.get("standby"), *team.get("skipped", []),
                *watch.get("skipped", [])}
    tickets = set()
    active = set()
    if "member" in lead:
        endpoint = required(lead, "member")
        if endpoint in reserved:
            raise ValueError("Reserved coordinator")
        active.add(endpoint)
    if "task" in lead:
        tickets.add(required(lead, "task"))
    if "previous" in watch or watch.get("state") == "reported":
        previous = watch.get("previous")
        if (watch.get("state") != "reported" or not previous
                or previous["member"] not in reserved or previous["task"] in tickets):
            raise ValueError("Invalid replacement history")
        watch_row(team, watch)
        tickets.add(required(previous, "task"))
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

    for member in members:
        terms = {k: member[k] for k in ("role", "via", "scope", "check", "writes")}
        if "criteria" in member:
            criteria = member["criteria"]
            if not isinstance(criteria, dict) or not criteria:
                raise ValueError("Expected named delivery criteria")
            for key in criteria:
                if not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", key):
                    raise ValueError("Invalid delivery criterion name")
                required(criteria, key)
            terms["criteria"] = criteria
        if "duty" in member:
            terms["duty"] = member["duty"]
        if "review" in team:
            terms["review"] = team["review"]
        if "snapshot" in team:
            terms["snapshot"] = team["snapshot"]
        terms["baseline"] = member.get("baseline")
        data = json.dumps([team.get("baseline"), terms], sort_keys=True)
        digest = hashlib.sha256(data.encode()).hexdigest()
        if not bound:
            member.setdefault("contract", digest)
        if member.get("contract") != digest:
            raise ValueError("Missing or changed assignment contract")


def plan(team, native=False):
    """The host explicitly signals whether native delegation is available and authorized."""
    if "reports" in team or "checks" in team:
        raise ValueError("Start a new wave without previous results")
    mode = team.setdefault("mode", "auto")
    members = team["members"]
    for member in members:
        if "agent" in member:
            if member.get("via", "auto") not in ("auto", "rex"):
                raise ValueError("Explicit CLI requires Rex")
            member["via"] = "rex"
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
    select_agents(team)
    return team


def takeover(team):
    """Consume a confirmed watcher event once, keeping unrelated receipts intact."""
    reconcile(team)
    watch = team["failover"]
    event = team.pop("handoff")
    keys = ("session", "source", "standby", "role", "task")
    if (watch["state"] not in ("armed", "active") or event["state"] != "reported"
            or any(required(event, k) != watch[k] for k in keys)):
        raise ValueError("Expected the matching reported handoff")
    old = watch["task"]
    ticket = required(event, "ticket")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", ticket) or ticket == old:
        raise ValueError("Invalid replacement ticket")
    row = watch_row(team, watch)
    target = full_id(watch.pop("standby"), "block")
    if team.get("standby") == target:
        del team["standby"]
    watch.setdefault("skipped", []).append(watch["source"])
    watch["previous"] = {"member": watch.pop("source"), "task": old}
    watch.update(state="reported", task=ticket, source=target)
    row.update(member=target, task=ticket)
    row.pop("agent", None)  # The old CLI does not identify the replacement.
    team["reports"] = [r for r in team.get("reports", []) if r["task"] != old]
    team.get("checks", {}).pop(old, None)
    reconcile(team)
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
    gaps = {}
    rows = list(team["members"])
    watch = team.get("failover", {})
    if "previous" in watch and watch["role"] == "lead":
        rows.append(team["lead"])
    for member in rows:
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
            if status == "DONE" and "criteria" in member:
                criteria = member["criteria"]
                answers = report.get("answers", {})
                evidence = checks.get(task, {})
                for fields in (answers, evidence):
                    if not isinstance(fields, dict) or fields.keys() - criteria.keys():
                        raise ValueError("Expected only the assigned delivery criteria")
                missing = [k for k, value in criteria.items()
                           if answers.get(k) != value or not isinstance(evidence.get(k), str)
                           or not evidence[k].strip()]
                if missing:
                    gaps[task] = missing
                    state = "needs_review"
                else:
                    state = "accepted"
            elif status == "DONE" and task in checks:
                required(checks, task)
                state = "accepted"
        states[task] = state
    if reports:
        raise ValueError("Receipt for unknown task")
    if any(states.get(task) not in ("accepted", "needs_review") for task in checks):
        raise ValueError("Cannot verify an unknown, blocked or missing receipt")
    changes = drift(team["snapshot"]) if "snapshot" in team else {}
    if changes:
        states = {k: "stale" if v == "accepted" else v for k, v in states.items()}
    if gaps:
        changes["missing_or_mismatched"] = gaps
    return {"states": states, "accepted": all(s == "accepted" for s in states.values()), **changes}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("plan", "takeover", "check", "snapshot", "drift"))
    parser.add_argument("--native", action="store_true", help="host can delegate native tasks")
    parser.add_argument("--snapshot", action="store_true", help="bind a Git review at plan time")
    args = parser.parse_args()
    if args.snapshot and args.action != "plan":
        parser.error("--snapshot requires plan")
    if args.action == "snapshot":
        print(json.dumps(snapshot()))
        return 0
    if args.action == "drift":
        changes = drift(json.load(sys.stdin))
        print(json.dumps(changes))
        return int(bool(changes))
    team = json.load(sys.stdin)
    if args.snapshot:
        team["snapshot"] = snapshot()
    if args.action != "check":
        result = plan(team, args.native) if args.action == "plan" else takeover(team)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    result = reconcile(team)
    print(json.dumps(result))
    return 0 if result["accepted"] else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, KeyError, TypeError, AttributeError, OSError, RuntimeError, subprocess.CalledProcessError) as error:
        sys.exit(f"Invalid roster: {error}")
