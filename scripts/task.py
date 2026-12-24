"""Submit a Rex ticket once. Recover from local metadata and the original pane."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import time

life = runpy.run_path(str(Path(__file__).with_name("release-team.py")))
roster = runpy.run_path(str(Path(__file__).with_name("roster.py")))
helpers = life["helpers"]
require = life["require"]
required = roster["required"]
registry = life["registry"]
load_records = life["load_records"]
read = life["read"]


def check_target(row, deadline):
    who = json.loads(read(deadline, "whoami", "--json"))
    bid = row["member"]
    require(row["endpoint"].startswith("unix://") and who["endpoint"] == row["endpoint"], "Wrong Rex server")
    require(bid not in (who.get("block_id"), os.getenv("REX_BLOCK")), "Cannot target self")
    require(life["present"](deadline, row, bid), "Original block missing")


def ready(row, deadline):
    check_target(row, deadline)
    return life["verify"](deadline, row, row["member"], None, dispatch=True)


def message(row, context):
    ticket = row["task"]
    writes = json.dumps(row["writes"], ensure_ascii=False) if row["writes"] else "none (read-only)"
    return (f'[{ticket}] You are the {row["role"]} worker. Preserve session and layout. No delegation, '
            'approvals or external actions. Report only here. '
            f'Start with [{ticket} ACK] alone on its own line. '
            f'For long tasks report [{ticket} PROGRESS] 1 plus evidence, increasing the number. '
            f'Finish with [{ticket} DONE] plus verdict and evidence, or [{ticket} BLOCKED] plus reason. '
            'Repeat the final bracketed status alone on the last line.\n'
            f'Allowed writes: {writes}\nBaseline: {row.get("baseline", "unspecified")}\n'
            f'Scope: {row["scope"]}\nCheck: {row["check"]}\n{context}').rstrip()


def send(data):
    require(isinstance(data, dict) and data.get("via", "rex") == "rex", "Expected a Rex assignment")
    ticket = required(data, "task")
    require(re.fullmatch(life["fail"]["TASK"], ticket), "Invalid ticket")
    bid = life["full_id"](required(data, "member"), "block")
    sid = life["full_id"](required(data, "session"), "session")
    row = {k: required(data, k) for k in ("team", "role", "scope", "check")}
    require(not row["role"].startswith("agy-standby-"), "Reserved standby")
    row.update(task=ticket, member=bid, session=sid, project=os.getcwd(), writes=data["writes"])
    if "baseline" in data:
        row["baseline"] = required(data, "baseline")
    context = data.get("context", "")
    require(isinstance(context, str), "Expected text context")
    roster["ownership"]([row])
    prompt = message(row, context)
    require(all(c.isprintable() or c in "\n\t" for c in prompt), "Unsafe terminal input")
    digest = hashlib.sha256(prompt.encode()).hexdigest()
    with registry() as (members, save_members):
        tasks, save = load_records("tasks.json")
        if ticket in tasks:
            prior = tasks[ticket]
            require(prior.get("digest") == digest and all(prior[k] == row[k] for k in row),
                    "Ticket already used by another assignment")
            return dict(task=ticket, state=prior["state"], duplicate=True)
        active = list(life["open_tasks"](tasks))
        require(all(r["member"] != bid for r in active), "Worker has an unresolved ticket")
        roster["ownership"]([dict(role=r["task"], writes=r["writes"]) for r in [*active, row]])
        deadline = time.monotonic() + 10
        owner = members.get(bid)
        if owner:
            require(not data.get("borrowed"), "Worker has a release registration")
            require(owner["state"] == "owned" and "standby_pin" not in owner and
                    all(owner[k] == row[k] for k in ("team", "session", "role", "project")),
                    "Wrong team or unavailable worker")
            require(owner["task"] in (None, ticket) or owner["task"] in tasks, "Use the bound ticket")
            row.update({k: owner[k] for k in ("cli", "endpoint", "cwd", "pid", "name", "path")})
        else:
            # A borrowed pane never acquires a release registration.
            require(data.get("borrowed") is True, "Missing registration, verify any borrowed pane explicitly")
            who = json.loads(read(deadline, "whoami", "--json"))
            proc = life["process"](deadline, sid, bid)
            require(proc and proc["pid"] == data["pid"] and proc["cwd"] == os.getcwd(), "Borrowed worker changed")
            row.update(endpoint=who["endpoint"], cli=roster["CLI"][data["agent"]],
                       **{k: proc[k] for k in ("cwd", "pid", "name", "path")})
        if "agent" in data:
            require(row["cli"] == roster["CLI"][data["agent"]], "Wrong CLI")
        first = ready(row, deadline)
        require(ready(row, deadline) == first, "Worker changed before dispatch")
        # Once the call is possible, even a crash before the reply forbids replay.
        row.update(state="uncertain", digest=digest, created=int(time.time()))
        tasks[ticket] = row
        save()
        if owner and owner["task"] != ticket:
            owner["task"] = ticket
            save_members()
        subprocess.run(["rex", "--autostart=false", "send", "--submit", "-s", sid, "-b", bid],
                       input=prompt, text=True, check=True, timeout=10, capture_output=True)
        row["state"] = "submitted"
        save()
        return dict(task=ticket, state=row["state"], duplicate=False)


def record(ticket, event, step=0, note=None):
    with registry():
        tasks, save = load_records("tasks.json")
        row = tasks[ticket]
        require(row["project"] == os.getcwd(), "Wrong launch directory")
        if row["state"] in ("accepted", "resolved"):
            require(event not in ("accept", "resolve", "checkpoint") or
                    (event, row["state"]) in (("accept", "accepted"), ("resolve", "resolved")),
                    "Cannot change a closed ticket")
            return row
        if event in ("accept", "resolve", "checkpoint"):
            require(note and note.strip(), "Provide a short verified note on stdin")
            if event == "accept":
                require(row["state"] == "reported", "Missing verified source report")
                row["state"] = "accepted"
            elif event == "resolve":
                row["state"] = "resolved"
            row["note" if event == "checkpoint" else "evidence"] = note.strip()
        else:
            if event in ("explicit", "progress", "report", "blocked", "failed"):
                if event == "explicit" or "ack" not in row:
                    row["ack"] = "explicit" if event == "explicit" else "implicit"
                if row["state"] in ("uncertain", "submitted"):
                    row["state"] = "acknowledged"
            if step:
                row["step"] = max(row.get("step", 0), step)
            if event in ("report", "blocked", "failed"):
                row["state"] = "reported" if event == "report" else event
        save()
        return row


def resume(ticket, timeout):
    with registry():
        tasks, _ = load_records("tasks.json")
        row = tasks[ticket]
    require(row["project"] == os.getcwd(), "Wrong launch directory")
    if row["state"] in ("accepted", "resolved"):
        return row
    sid, bid = row["session"], row["member"]
    try:
        deadline = time.monotonic() + 5
        check_target(row, deadline)
        life["pinned_process"](deadline, row, bid)
    except life["ERRORS"]:
        return dict(row, live="inspect")
    app = {"claude": "claude-code", "agy": "antigravity"}.get(row["cli"], row["cli"])
    expected = (app, row["cwd"], row["pid"])

    def ack():
        nonlocal row
        if row.get("ack") != "explicit":
            row = record(ticket, "explicit")
            if timeout:
                print(json.dumps(dict(task=ticket, block=bid, state="acknowledged")), flush=True)

    def emit(event):
        nonlocal row
        state = event["state"]
        if state in ("progress", "report", "blocked", "failed"):
            row = record(ticket, state, event.get("step", 0))
        if timeout:
            print(json.dumps(event), flush=True)

    if timeout:
        status, result = helpers["wait"](sid, {bid: ticket}, timeout, expected={bid: expected},
                                         emit=emit, on_ack=lambda *_: ack())
        return dict(row, live=result[bid]["state"], wait=status)
    state = helpers["observe"](sid, bid, ticket, time.monotonic() + 5, expected, follow=True, on_ack=ack)
    if isinstance(state, int):
        emit(dict(state="progress", step=state))
        state = "progress"
    else:
        emit(dict(state=state))
    return dict(row, live=state)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("send")
    commands.add_parser("list").add_argument("--team", help="include closed tickets for this team")
    for action in ("resume", "checkpoint", "accept", "resolve"):
        command = commands.add_parser(action)
        command.add_argument("task")
        if action == "resume":
            command.add_argument("--timeout", type=int, default=0)
    args = parser.parse_args()
    if args.action == "send":
        result = send(json.load(sys.stdin))
    elif args.action == "list":
        with registry():
            tasks, _ = load_records("tasks.json")
            rows = tasks.values() if args.team else life["open_tasks"](tasks)
            result = [r for r in rows if r["project"] == os.getcwd() and (not args.team or r["team"] == args.team)]
    elif args.action == "resume":
        require(args.timeout >= 0, "Invalid timeout")
        result = resume(args.task, args.timeout)
    else:
        result = record(args.task, args.action, note=sys.stdin.read())
    print(json.dumps(result, ensure_ascii=False))
    if args.action == "resume":
        if result.get("wait") == "timeout":
            return 124
        if result.get("live") in ("blocked", "failed", "inspect", "waiting_input"):
            return 1
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except life["ERRORS"] as error:
        sys.exit(str(error) if type(error) is ValueError else
                 f"{type(error).__name__}: inspect task list and original pane before any new dispatch")
