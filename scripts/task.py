"""Submit a Rex ticket once. Recover from local metadata and the original pane."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import sqlite3
import subprocess
import sys
import time

life = runpy.run_path(str(Path(__file__).with_name("release-team.py")))
roster = runpy.run_path(str(Path(__file__).with_name("roster.py")))
helpers = life["helpers"]
titles = runpy.run_path(str(Path(__file__).with_name("codex_titles.py")))
terminal = runpy.run_path(str(Path(__file__).with_name("terminal_report.py")))
identity = runpy.run_path(str(Path(__file__).with_name("identity.py")))
require = life["require"]
required = roster["required"]
registry = life["registry"]
load_records = life["load_records"]
read = life["read"]


def update_run(run_id, phase, title=None, summary=None, attach=()):
    """The coordinator owns the run. Ticket observations never close it."""
    require(re.fullmatch(life["fail"]["TASK"], run_id), "Invalid run ID")
    for value in (title, summary):
        if value is not None:
            require(value.isprintable() and value.strip(), "Expected a single display line")
    if phase in ("review", "done"):
        reconcile_project(run_id=run_id)
    with registry():
        runs, save = load_records("runs.json")
        tasks, save_tasks = load_records("tasks.json")
        now = int(time.time())
        if run_id not in runs:
            require(title and not attach, "Create the run with --title first")
            runs[run_id] = dict(title=title, project=os.getcwd(), started_at=now)
        run = runs[run_id]
        require(run["project"] == os.getcwd() and (title is None or title == run["title"]),
                "Run belongs to another assignment")
        if run.get("phase") == "done":
            require(not attach and phase == "done" and summary == run["summary"], "Run already closed")
            return run
        if phase == "done":
            require(summary and not attach, "Finish with --summary after registering all tickets")
            require(not any(r.get("run_id") == run_id for r in life["open_tasks"](tasks)),
                    "Run has open tickets")
            run.update(summary=summary, finished_at=now)
        else:
            require(summary is None, "Only done accepts a summary")
        for ticket in attach:
            row = tasks[ticket]
            require(row["project"] == os.getcwd() and row.get("delivery") == "startup"
                    and row.get("run_id", run_id) == run_id, "Expected a matching startup ticket")
            row["run_id"] = run_id
        if attach:
            save_tasks()
        run["phase"] = phase
        save()
        return run


def check_target(row, deadline):
    who = json.loads(read(deadline, "whoami", "--json"))
    bid = row["member"]
    require(row["endpoint"].startswith("unix://") and who["endpoint"] == row["endpoint"], "Wrong Rex server")
    require(bid not in (who.get("block_id"), os.getenv("REX_BLOCK")), "Cannot target self")
    require(life["present"](deadline, row, bid), "Original block missing")


def ready(row, deadline):
    check_target(row, deadline)
    return life["verify"](deadline, row, row["member"], None, dispatch=True)


def bind_thread(row, match, start):
    """Only the caller that consumes the original receipt may rename the thread."""
    bid = row["member"]
    with registry():
        starts, commit = load_records("codex-starts.json")
        if start.get("task") != row["task"] or starts.get(bid) != start:
            return False
        tasks, save = load_records("tasks.json")
        current = tasks.get(row["task"])
        require(current and current["state"] not in ("accepted", "resolved")
                and all(current.get(k) == row.get(k) for k in
                        ("member", "session", "project", "digest", "endpoint", "pid", "team", "role", "cwd")),
                "Ticket changed before thread binding")
        thread = match.get("thread")
        if match["status"] == "conflict" or life["conversation_busy"](
                tasks, "codex", thread, exclude=row["task"]):
            current["codex_binding_conflict"] = True
            if thread:
                # Keep the disputed UUID busy until resolution without authorizing a restore.
                current["contested_thread_id"] = thread
            save()
            row["codex_binding_conflict"] = True
        elif thread:
            require(current.get("thread_id", thread) == thread, "Ticket bound to another thread")
            require(current.get("conversation_id", thread) == thread, "Conversation changed before binding")
            if current.get("conversation_id"):
                require(current["generation"] == row["generation"], "Conversation generation changed")
            else:
                identity["bind"](current, thread, life["ROOT"])
            current["thread_id"] = thread
            current["codex_started_at"] = start["started"]
            save()
            row.update({k: current[k] for k in ("thread_id", "conversation_id", "generation", "codex_started_at")})
        del starts[bid]
        commit()
        return True


def reconcile_codex(row):
    """Retry a delayed index only for the first ticket, never the dispatch."""
    if row.get("cli") != "codex" or not row.get("digest") or "codex_started_at" in row:
        return None
    try:
        bid = row["member"]
        with registry():
            starts, commit = load_records("codex-starts.json")
            start = starts.get(bid)
            if not start or any(start[k] != row[k] for k in ("team", "session", "role")):
                return None
            first = "task" not in start
            if first:
                start["task"] = row["task"]
                commit()
            elif start["task"] != row["task"]:
                return None

        match = titles["find_thread"](row, start["started"], wait=first)
        if match["status"] in ("pending", "index_unavailable"):
            return match
        if match.get("thread"):
            deadline = time.monotonic() + 5
            check_target(row, deadline)
            life["pinned_process"](deadline, row, bid)
            live = identity["capture"](row, deadline)
            if any(cid and cid != match["thread"] for cid in
                   (live, row.get("conversation_id"), row.get("thread_id"))):
                match = {"status": "conflict"}
        if not bind_thread(row, match, start):
            return None
        if row.get("codex_binding_conflict"):
            return {"status": "conflict"}
        if not match.get("thread"):
            return match
        runs, _ = load_records("runs.json")
        return titles["name_thread"](row, runs.get(row.get("run_id"), {}), match)
    except life["ERRORS"] + (RuntimeError,) as error:
        return {"status": "skipped", "reason": type(error).__name__}


def message(row, context):
    ticket = row["task"]
    writes = json.dumps(row["writes"], ensure_ascii=False) if row["writes"] else "none (read-only)"
    display = ""
    if "run_id" in row:
        display = ('For each meaningful milestone, put [step] and a short caption after the progress number. '
                   'Use [retrying] or [recovered] instead of [step] only for actual retries or recovery. '
                   'After the DONE marker put [result] and a short conclusion. '
                   'End every display caption with [/] on the same line. These captions are stored locally. '
                   'Do not include secrets, paths or raw output. Put evidence on following lines.\n')
    return (f'[{ticket}] You are the {row["role"]} worker. Preserve session and layout. No delegation, '
            'approvals or external actions. Report only here. '
            f'Start with [{ticket} ACK] alone on its own line. '
            f'For long tasks report [{ticket} PROGRESS] 1 plus evidence, increasing the number. '
            f'Finish with [{ticket} DONE] plus verdict and evidence, or [{ticket} BLOCKED] plus reason. '
            'Repeat the final bracketed status alone on the last line.\n'
            f'Allowed writes: {writes}\nBaseline: {row.get("baseline", "unspecified")}\n'
            f'Scope: {row["scope"]}\nCheck: {row["check"]}\n{display}{context}').rstrip()


def continuation(tasks, row):
    previous = tasks.get(row["continues"])
    require(previous and previous["state"] == "accepted" and previous.get("run_id") == row["run_id"],
            "Expected an accepted ticket in this run")
    require(not any(t.get("continues") == row["continues"] for t in tasks.values()),
            "Ticket already continued")
    require(all(previous.get(k) == row[k] for k in
                ("team", "role", "project", "member", "endpoint", "cwd", "path", "name")),
            "Continuation requires the original worker")
    require(previous.get("conversation_id") and "generation" in previous,
            "Continuation requires a verified conversation and generation")
    return previous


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
    if "continues" in data:
        require("run_id" in data and "replaces" not in data, "Continuation requires a run and excludes replaces")
        row["continues"] = required(data, "continues")
    if "run_id" in data:
        row["run_id"] = required(data, "run_id")
        if "replaces" in data:
            row["replaces"] = required(data, "replaces")
    else:
        require("replaces" not in data, "Replacement requires a run")
    context = data.get("context", "")
    require(isinstance(context, str), "Expected text context")
    roster["ownership"]([row])
    prompt = message(row, context)
    require(all(c.isprintable() or c in "\n\t" for c in prompt), "Unsafe terminal input")
    digest = hashlib.sha256(prompt.encode()).hexdigest()
    expected = data.get("expected_conversation_id")
    with registry() as (members, save_members):
        tasks, save = load_records("tasks.json")
        if ticket in tasks:
            prior = tasks[ticket]
            require(prior.get("digest") == digest and all(prior.get(k) == row.get(k)
                    for k in (*row, "run_id", "replaces", "continues")),
                    "Ticket already used by another assignment")
            if expected is not None:
                require(expected == prior.get("conversation_id"), "Expected conversation changed")
            return dict(task=ticket, state=prior["state"], duplicate=True)
        if "run_id" in row:
            runs, _ = load_records("runs.json")
            run = runs.get(row["run_id"])
            require(run and run["project"] == os.getcwd() and run["phase"] != "done", "Expected open run")
        if "replaces" in row:
            previous = tasks.get(row["replaces"])
            require(previous and previous.get("run_id") == row["run_id"] and previous["state"] == "resolved"
                    and not any(r.get("replaces") == row["replaces"] for r in tasks.values()),
                    "Expected a resolved, unreplaced ticket in this run")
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
            if row["cli"] in identity["RESUME_FLAGS"]:
                require(expected is not None, "Borrowed worker requires expected_conversation_id")
        if "agent" in data:
            require(row["cli"] == roster["CLI"][data["agent"]], "Wrong CLI")
        first = ready(row, deadline)
        require(ready(row, deadline) == first, "Worker changed before dispatch")
        previous = None
        if "continues" in row:
            previous = continuation(tasks, row)
        elif row["cli"] in identity["RESUME_FLAGS"] and expected is None:
            previous = next((r for r in reversed(tasks.values())
                             if r.get("member") == bid and r.get("endpoint") == row["endpoint"]
                             and (r.get("conversation_id") or r.get("thread_id"))), None)
        if previous:
            require(all(previous.get(k) == row[k] for k in ("session", "pid", "cli")),
                    "Original agent changed")
            identity["verify"](previous, deadline)
            cid = previous.get("conversation_id") or previous.get("thread_id")
        elif row["cli"] in identity["RESUME_FLAGS"]:
            cid = identity["capture"](row, deadline)
        else:
            cid = None
        if expected is not None:
            require(cid and expected == cid, "Expected conversation changed")
        if cid:
            require(not life["conversation_busy"](tasks, row["cli"], cid),
                    "Conversation has an unresolved ticket")
            if previous:
                for key in ("thread_id", "conversation_id", "generation"):
                    if key in previous:
                        row[key] = previous[key]
            else:
                identity["bind"](row, cid, life["ROOT"])
                if row["cli"] == "codex":
                    row["thread_id"] = cid
        # Once the call is possible, even a crash before the reply forbids replay.
        # An Enter timeout must not turn a native ticket into a legacy screen ticket.
        if row["cli"] in ("codex", "claude"):
            row["auto_receipt"] = True
        row.update(state="uncertain", digest=digest, created=int(time.time()))
        tasks[ticket] = row
        save()
        if owner and owner["task"] != ticket:
            owner["task"] = ticket
            save_members()
        def recheck():
            life["pinned_process"](deadline, row, bid)
            if row.get("conversation_id") or row.get("thread_id"):
                identity["verify"](row, deadline)

        helpers["common"]["submit"](deadline, sid, bid, prompt, recheck)
        row["state"] = "submitted"
        save()
        result = dict(task=ticket, state=row["state"], duplicate=False)
    naming = reconcile_codex(row)
    if naming:
        result["naming"] = naming
    return result


def record(ticket, event, step=0, note=None, display=()):
    stamp = None
    if event == "accept" and note and note.strip():
        with registry():
            snapshot = load_records("tasks.json")[0][ticket]
        if snapshot["project"] == os.getcwd() and snapshot["state"] == "reported":
            reconcile_codex(snapshot)
            if snapshot.get("auto_receipt") is True:
                require(snapshot.get("native_receipt") and snapshot.get("conversation_id"), "Missing native receipt")
                deadline = time.monotonic() + 6
                check_target(snapshot, deadline)
                proof, stamp = native_snapshot(snapshot, deadline)
                require(proof[1] == "DONE" and terminal["receipt"](*proof) == snapshot["native_receipt"],
                        "Native receipt changed")
    with registry():
        tasks, save = load_records("tasks.json")
        row = tasks[ticket]
        require(row["project"] == os.getcwd(), "Wrong launch directory")
        if row["state"] in ("accepted", "resolved"):
            require(event not in ("accept", "resolve", "checkpoint") or
                    (event, row["state"]) in (("accept", "accepted"), ("resolve", "resolved")),
                    "Cannot change a closed ticket")
            return row
        if row.get("native_receipt") and event not in ("accept", "resolve", "checkpoint"):
            return row
        now = int(time.time())
        if event in ("accept", "resolve", "checkpoint"):
            require(note and note.strip(), "Provide a short verified note on stdin")
            if event == "accept":
                require(row["state"] == "reported", "Missing verified source report")
                require(not row.get("codex_binding_conflict"), "Conflicting Codex identity, inspect the original pane")
                if row.get("auto_receipt") is True:
                    require(stamp and row == snapshot, "Ticket changed before acceptance")
                    validate_snapshot(tasks, row, stamp)
                row["state"] = "accepted"
            elif event == "resolve":
                row["state"] = "resolved"
            if event != "checkpoint":
                row["closed_at"] = now
            row["note" if event == "checkpoint" else "evidence"] = note.strip()
        else:
            if event == "report":
                row.setdefault("reported_at", now)
            for number, kind, text in display:
                caption = " ".join(text.split())[:160]
                if not caption or not caption.isprintable():
                    continue
                if kind == "result" and event == "report":
                    row.setdefault("result", caption)
                elif kind in ("step", "retrying", "recovered"):
                    events = row.setdefault("events", [])
                    if not events or number > events[-1]["step"]:
                        events.append(dict(step=number, kind=kind, text=caption, at=now))
                        del events[:-32]
                        step = max(step, number)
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


NATIVE_STATES = {"DONE": "reported", "BLOCKED": "blocked", "FAILED": "failed"}


eligible = helpers["common"]["receipt_candidate"]


def native_snapshot(row, deadline, *, delayed=False):
    """Keep Rex calls and full transcript scans outside the shared registry lock."""
    args = ("block", "call", "-s", row["session"], "-b", row["member"], "program_status")

    def check_status():
        terminal["check_status"](row, json.loads(read(deadline, *args))["records"])

    check_status()
    if not delayed:
        identity["verify_occupant"](row)
    stamp = terminal["source_stamp"](row)
    proof = terminal["read_report"](row, path=stamp[0])
    life["pinned_process"](deadline, row, row["member"])
    if delayed:
        require(identity["capture"](row, deadline) == row["conversation_id"], "Claude conversation changed")
    else:
        identity["verify"](row, deadline)
    require(terminal["source_stamp"](row) == stamp, "Native transcript changed")
    check_status()
    return proof, stamp


def validate_snapshot(tasks, row, stamp, *, delayed=False):
    require(not life["conversation_busy"](tasks, row["cli"], row["conversation_id"], exclude=row["task"]),
            "Conversation busy")
    require(terminal["file_stamp"](stamp[0]) == stamp, "Native transcript changed")
    if delayed:
        identity["bind"](row, row["conversation_id"], life["ROOT"], delayed=True)
    else:
        identity["verify_occupant"](row)


def reconcile(row, *, recheck=False):
    """Reconcile one opt-in ticket. Never dispatch, accept, resolve or update a run."""
    if not eligible(row, recheck=recheck):
        return row
    try:
        deadline = time.monotonic() + 6
        check_target(row, deadline)
        if row["cli"] == "codex" and not row.get("conversation_id"):
            row = dict(row)
            reconcile_codex(row)
        if not eligible(row, recheck=recheck):
            return row
        ticket = row["task"]
        delayed = row["cli"] == "claude" and not row.get("conversation_id")
        candidate = row
        if delayed:
            require("generation" not in row and "thread_id" not in row, "Incomplete Claude binding")
            life["pinned_process"](deadline, row, row["member"])
            cid = identity["capture"](row, deadline)
            if not cid:
                return row
            candidate = dict(row, conversation_id=cid)
        elif not row.get("conversation_id") or not row.get("generation"):
            return row
        proof, stamp = native_snapshot(candidate, deadline, delayed=delayed)
        _, verdict, reply = proof
        caption = terminal["result_caption"](reply, ticket) if verdict == "DONE" else None
        receipt = terminal["receipt"](*proof)
        with registry():
            tasks, save = load_records("tasks.json")
            current = tasks.get(ticket)
            if current != row:
                return current if current and current.get("digest") == row["digest"] else row
            if delayed:
                current["conversation_id"] = candidate["conversation_id"]
            validate_snapshot(tasks, current, stamp, delayed=delayed)
            current.update(state=NATIVE_STATES[verdict], native_receipt=receipt)
            current.setdefault("ack", "implicit")
            if verdict == "DONE":
                current["reported_at"] = int(time.time())
                if caption and caption.isprintable():
                    current["result"] = caption[:160]
            save()
            return current
    except life["ERRORS"] + (AttributeError, sqlite3.Error):
        # No evidence, lagging logs and unavailable panes leave the ticket open.
        return row


def reconcile_project(run_id=None, team=None):
    tasks, _ = load_records("tasks.json")
    for row in tasks.values():
        if (eligible(row) and row["project"] == os.getcwd()
                and (run_id is None or row.get("run_id") == run_id)
                and (team is None or row.get("team") == team)):
            reconcile(row)


def recheck_failed(ticket):
    """Only an explicit, single-ticket request may revisit an unproven process error."""
    with registry():
        row = load_records("tasks.json")[0][ticket]
    require(row["project"] == os.getcwd(), "Wrong launch directory")
    require(row["state"] == "failed" and eligible(row, recheck=True), "Expected an unverified native failure")
    current = reconcile(row, recheck=True)
    require(current.get("native_receipt"), "Current native report unavailable")
    return current


def resume(ticket, timeout):
    with registry():
        tasks, _ = load_records("tasks.json")
        row = tasks[ticket]
    require(row["project"] == os.getcwd(), "Wrong launch directory")
    if row["state"] in ("accepted", "resolved"):
        return row
    if row["state"] == "uncertain" and row["cli"] in ("codex", "claude") and not row.get("auto_receipt"):
        return dict(row, live="inspect")
    if row.get("native_receipt"):
        return dict(row, live="report" if row["state"] == "reported" else row["state"])
    sid, bid = row["session"], row["member"]
    try:
        deadline = time.monotonic() + 5
        check_target(row, deadline)
        life["pinned_process"](deadline, row, bid)
    except life["ERRORS"]:
        return dict(row, live="inspect")
    naming = reconcile_codex(row)
    if naming:
        print(json.dumps({"task": ticket, "naming": naming}), file=sys.stderr)
    if row.get("codex_binding_conflict"):
        return dict(row, live="inspect")
    if row.get("thread_id") or row.get("conversation_id"):
        try:
            # Resume records can lag right after dispatch; tolerate a missing record while reading.
            identity["verify"](row, time.monotonic() + 5, allow_missing=True)
        except life["ERRORS"]:
            return dict(row, live="inspect")
    app = {"claude": "claude-code", "agy": "antigravity"}.get(row["cli"], row["cli"])
    expected = (app, row["cwd"], row["pid"])
    display = {}

    def caption(step, kind, text):
        display.setdefault(step, (step, kind, text))

    def ack():
        nonlocal row
        if row.get("ack") != "explicit":
            row = record(ticket, "explicit")
            if timeout:
                print(json.dumps(dict(task=ticket, block=bid, state="acknowledged")), flush=True)

    def terminal_state():
        nonlocal row
        row = reconcile(row)
        if row["state"] in ("accepted", "resolved"):
            return "inspect"
        if row.get("native_receipt"):
            return "report" if row["state"] == "reported" else row["state"]
        return "pending"

    check = terminal_state if row.get("auto_receipt") is True else None

    def emit(event):
        nonlocal row
        if row.get("native_receipt") or (check and event["state"] in ("failed", "blocked", "report")):
            if timeout:
                print(json.dumps(event), flush=True)
            return
        if event["state"] == "report":
            reconcile_codex(row)
            require(not row.get("codex_binding_conflict"), "Conflicting Codex identity, inspect the original pane")
        if row.get("conversation_id") and event["state"] in ("progress", "report", "blocked", "failed"):
            identity["verify"](row, time.monotonic() + 5)
        state = event["state"]
        if state in ("progress", "report", "blocked", "failed"):
            row = record(ticket, state, event.get("step", 0), display=display.values())
            display.clear()
        if timeout:
            print(json.dumps(event), flush=True)

    if timeout:
        status, result = helpers["wait"](sid, {bid: ticket}, timeout, expected={bid: expected},
                                         emit=emit, on_ack=lambda *_: ack(), on_display=caption,
                                         on_terminal=check)
        if status == "timeout" and check:
            state = check()
            if state != "pending":
                return dict(row, live=state, wait="observed")
        return dict(row, live=result[bid]["state"], wait=status)
    state = helpers["observe"](sid, bid, ticket, time.monotonic() + 5, expected,
                               follow=True, on_ack=ack, on_display=caption, on_terminal=check)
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
    run = commands.add_parser("run", help="create or update a collaboration on the task tree")
    run.add_argument("run_id")
    run.add_argument("phase", choices=("planning", "working", "review", "writing", "done"))
    run.add_argument("--title")
    run.add_argument("--summary")
    run.add_argument("--attach", action="append", default=[], help="link an existing startup review ticket")
    commands.add_parser("list").add_argument("--team", help="include closed tickets for this team")
    for action in ("resume", "recheck", "checkpoint", "accept", "resolve"):
        command = commands.add_parser(action)
        command.add_argument("task")
        if action == "resume":
            command.add_argument("--timeout", type=int, default=0)
    args = parser.parse_args()
    if args.action == "send":
        result = send(json.load(sys.stdin))
    elif args.action == "run":
        result = update_run(args.run_id, args.phase, args.title, args.summary, args.attach)
    elif args.action == "list":
        reconcile_project(team=args.team)
        with registry():
            tasks, _ = load_records("tasks.json")
            rows = tasks.values() if args.team else life["open_tasks"](tasks)
            result = [r for r in rows if r["project"] == os.getcwd() and (not args.team or r["team"] == args.team)]
    elif args.action == "resume":
        require(args.timeout >= 0, "Invalid timeout")
        result = resume(args.task, args.timeout)
    elif args.action == "recheck":
        result = recheck_failed(args.task)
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
    except life["ERRORS"] + (AttributeError, sqlite3.Error) as error:
        sys.exit(str(error) if type(error) is ValueError else
                 f"{type(error).__name__}: inspect task list and original pane before any new dispatch")
