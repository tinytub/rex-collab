"""Track newly created Rex blocks and retire their dedicated empty sessions."""

import argparse
from contextlib import closing, contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import secrets
import sqlite3
import subprocess
import sys
import time

fail = runpy.run_path(str(Path(__file__).with_name("failover.py")))
helpers = fail["helpers"]
require = fail["require"]
full_id = helpers["full_id"]
open_tasks = helpers["common"]["open_tasks"]
conversation_busy = helpers["common"]["conversation_busy"]
read = helpers["read_rex"]
settings = runpy.run_path(str(Path(__file__).with_name("settings.py")))
codex_lock = runpy.run_path(str(Path(__file__).with_name("codex_lock.py")))
identity = runpy.run_path(str(Path(__file__).with_name("identity.py")))
titles = runpy.run_path(str(Path(__file__).with_name("codex_titles.py")))
terminal = runpy.run_path(str(Path(__file__).with_name("terminal_report.py")))
ROOT = Path.home() / ".local/state/rex-collab"
ERRORS = (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError)


def archive_enabled():
    return settings["section"]("lifecycle").get("archive_codex_threads") is True


def policy():
    value = settings["section"]("lifecycle").get("cleanup", "manual")
    require(value in ("manual", "on-completion", "on-stage"), "Invalid lifecycle.cleanup")
    return value


def load_records(name):
    path = ROOT / name
    rows = json.loads(path.read_text()) if path.exists() else {}
    require(isinstance(rows, dict), "Invalid local registry")

    def save():
        tmp = path.with_suffix(".new")
        tmp.write_text(json.dumps(rows))
        tmp.replace(path)

    return rows, save


@contextmanager
def registry():
    ROOT.parent.mkdir(parents=True, exist_ok=True)
    fail["private_root"](ROOT)
    with (ROOT / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield load_records("members.json")


def audit(row, bid, action, result, **details):
    event = {key: row[key] for key in ("team", "session", "role", "task", "cleanup")}
    event.update(time=int(time.time()), block=bid, action=action, result=result, **details)
    codex_lock["append_event"](ROOT, event)


def summary(rows):
    return [{**{key: row[key] for key in ("team", "session", "role", "state", "task", "created")},
             "block": bid, "deferred": row.get("deferred", False),
             "owns_session": bool(row.get("session_label"))} for bid, row in rows.items()]


def retain_session(rows, sid):
    for row in rows.values():
        if row["session"] == sid:
            row.pop("session_label", None)


def process(deadline, sid, bid):
    return json.loads(read(deadline, "block", "call", "-s", sid, "-b", bid, "process"))["foreground"]


class Setup:
    def __init__(self, endpoint, keep):
        self.endpoint = endpoint
        self.cleanup = policy()
        self.team = secrets.token_hex(12)
        self.started = int(time.time())
        self.keep = keep
        self.archive_home = str(codex_lock["_home"]()) if not keep and archive_enabled() else None
        with registry() as (rows, _):
            self.previous = summary({b: r for b, r in rows.items()
                                     if r["endpoint"] == endpoint and r["project"] == os.getcwd()})

    def reuse(self, bid):
        # A new setup supersedes every earlier release right, even if it later fails.
        with registry() as (rows, save):
            require(rows.get(bid, {}).get("state") != "exiting", "Inspect pending exit before reuse")
            starts, commit = load_records("codex-starts.json")
            if starts.pop(bid, None):
                commit()
            row = rows.pop(bid, None)
            if row:
                retain_session(rows, row["session"])
                save()

    @contextmanager
    def creating(self, *, new_session=None):
        # Serialize the Rex mutation and its receipt against another coordinator's reuse.
        with registry() as (rows, save):
            yield lambda sid, bids: self.created(rows, save, sid, bids, new_session)

    def created(self, rows, save, sid, bids, new_session):
        full_id(sid, "session")
        existing = [r for r in rows.values() if r["session"] == sid]
        if existing:
            require(new_session is None, "Session already registered")
            if any(r["team"] != self.team for r in existing):
                retain_session(rows, sid)
            else:
                # A standby added by the same setup can be the last member out.
                new_session = existing[0].get("session_label")
        # Record under the creation lock. A later reuse must win even if
        # finish() is delayed while waiting for the CLI to become ready.
        starts, commit = load_records("codex-starts.json")
        for bid in list(starts):
            if starts[bid]["started"] < self.started - 86400:
                del starts[bid]
        for bid in bids:
            full_id(bid, "block")
            require(bid not in rows, "Duplicate created block")
            starts[bid] = dict(team=self.team, session=sid, role=None, started=self.started)
        commit()
        if self.keep:
            if existing:
                save()
            return
        for bid in bids:
            rows[bid] = dict(team=self.team, session=sid, endpoint=self.endpoint,
                             cleanup=self.cleanup, state="incomplete", role=None, task=None,
                             project=os.getcwd(), created=int(time.time()))
            if new_session:
                rows[bid]["session_label"] = new_session
        save()

    def finish(self, result, groups):
        specs = {node["block"]["label"]: node["block"]["options"]
                 for nodes in groups.values() for node in nodes}
        watch = result.get("failover", {})
        sid = result["session_id"]
        owned = {}
        for role, bid in result["blocks"].items():
            if (self.keep and "review" not in result) or bid not in result["added"]:
                continue
            spec = specs[role]
            task = result.get("review", {}).get("tasks", {}).get(role)
            if bid == watch.get("source") and watch.get("state") == "armed":
                task = watch["task"]
            ready = result.get("ready", {}).get("blocks", {}).get(bid, {})
            owned[bid] = dict(role=role, cwd=spec["cwd"], cli=Path(spec["command"][0]).name,
                              task=task or ready.get("task"))
        spare = watch.get("standby")
        if not self.keep and spare in result["added"] and watch.get("standby_pin"):
            label = watch["standby_role"]
            owned[spare] = dict(role=label, cwd=os.getcwd(), cli=label.removeprefix("agy-standby-"),
                                task=None, standby_pin=watch["standby_pin"], events=watch["events"])
        for bid, item in owned.items():
            # A just-launched CLI may still show its login shell.
            deadline = time.monotonic() + 3
            try:
                while True:
                    proc = process(deadline, sid, bid)
                    if proc and proc["cwd"] == item["cwd"] and proc["name"] not in ("sh", "zsh", "bash", "fish"):
                        require(isinstance(proc["pid"], int) and proc["pid"] > 0 and proc["path"] and proc["name"],
                                "Missing process identity")
                        item.update(pid=proc["pid"], path=proc["path"], name=proc["name"], state="owned")
                        break
                    time.sleep(0.1)
            except ERRORS:
                item["state"] = "inspect"
        with registry() as (rows, save):
            for bid, item in owned.items():
                if rows.get(bid, {}).get("team") == self.team:
                    rows[bid].update(item)
                    if self.archive_home and item["cli"] == "codex" and "standby_pin" not in item:
                        rows[bid].update(archive_started_at=self.started, archive_home=self.archive_home)
            save()
            # A naming permit carries no release rights, including for --keep.
            fresh = {bid: role for role, bid in result["blocks"].items()
                     if bid in result["added"] and Path(specs[role]["command"][0]).name == "codex"}
            starts, commit_starts = load_records("codex-starts.json")
            for bid in result["added"]:
                if starts.get(bid, {}).get("team") != self.team:
                    continue
                if bid in fresh:
                    starts[bid]["role"] = fresh[bid]
                else:
                    del starts[bid]
            commit_starts()
            if "review" in result:
                # Review prompts were submitted as startup arguments. Never send them again.
                tasks, commit = load_records("tasks.json")
                for role, ticket in result["review"]["tasks"].items():
                    bid = result["blocks"][role]
                    require(ticket not in tasks, "Duplicate review ticket")
                    tasks[ticket] = dict(owned[bid], member=bid, team=self.team, session=sid,
                                         project=os.getcwd(), endpoint=self.endpoint, created=int(time.time()),
                                         baseline=result["review"]["base"], scope="Independent Git diff review",
                                         check="Verdict and evidence", writes=[], state="submitted", delivery="startup")
                    if bid in fresh:
                        tasks[ticket]["digest"] = hashlib.sha256(specs[role]["command"][-1].encode()).hexdigest()
                commit()
            current = {b: r for b, r in rows.items() if r["team"] == self.team}
            result["lifecycle"] = dict(team=self.team, cleanup=self.cleanup, members=summary(current),
                                       previous=[r for r in self.previous if r["block"] in rows])


def session_view(deadline, sid):
    try:
        view = json.loads(read(deadline, "session", "inspect", sid, "--json"))
    except subprocess.CalledProcessError:
        sessions = json.loads(read(deadline, "ls", "--json"))["sessions"]
        if isinstance(sessions, list) and all(s["session_id"] != sid for s in sessions):
            return None
        raise
    require(view["session_id"] == sid, "Session changed")
    return view


def present(deadline, row, bid):
    sid = row["session"]
    view = session_view(deadline, sid)
    if view is None:
        return False
    # Rex omits windows after the last pane exits. Confirm the session is empty.
    if "windows" not in view:
        listing = json.loads(read(deadline, "block", "ls", "-s", sid, "--json"))
        require(listing["blocks"] == [], "Missing session layout")
        return False
    blocks = [b for w in view["windows"] for layer in w["layers"] for b in layer["blocks"]]
    found = [b for b in blocks if b["block_id"] == bid]
    if not found:
        return False
    require(len(found) == 1 and found[0]["label"] == row["role"], "Role changed")
    return True


def check_screen(cli, lines, task, *, prediction=False, omp_screen=None):
    app = {"claude": "claude-code", "agy": "antigravity", "codex": "codex", "omp": "omp"}[cli]
    view = [*lines[:-3], "❯", *lines[-2:]] if prediction else lines
    require(fail["empty_prompt"](app, view), "No verified empty prompt")
    require(not re.search(r"esc (?:dismiss|cancel)|enter (?:select|confirm)|sign in|trust this|allow this|"
                          r"do you want to proceed|queued|background task|是否信任|需要登录",
                          " ".join(lines[-12:]), re.I), "Prompt needs inspection")
    if task:
        if omp_screen is not None:
            lines = list(helpers["omp_lines"](omp_screen))
        receipt = (helpers["omp_receipt"](lines, task) if cli == "omp"
                   else helpers["receipt"](lines[-100:], task, app))
        require(receipt == "report", "Missing current receipt")
    return app


def pinned_process(deadline, row, bid):
    proc = process(deadline, row["session"], bid)
    require(proc and all(proc[k] == row[k] for k in ("pid", "name", "path", "cwd")), "Process changed")
    return proc


def read_native(ticket, *, path=None):
    try:
        return (terminal["read_report"](ticket, path=path) if path is not None
                else terminal["read_report"](ticket))
    except (sqlite3.Error, AttributeError) as error:
        raise ValueError("Native receipt unavailable") from error


def native_eligible(row, ticket, task):
    return (isinstance(ticket, dict)
            and row.get("cli") in ("codex", "claude") and ticket.get("cli") == row.get("cli")
            and ticket.get("task") == task and ticket.get("state") == "accepted"
            and not ticket.get("codex_binding_conflict") and not ticket.get("contested_thread_id")
            and isinstance(ticket.get("conversation_id"), str)
            and type(ticket.get("generation")) is int and ticket["generation"] > 0
            and isinstance(ticket.get("digest"), str) and ticket["digest"]
            and ticket.get("auto_receipt") is True and isinstance(ticket.get("native_receipt"), dict))


def native_evidence(ticket, *, stamp=None):
    receipt = ticket["native_receipt"]
    require(all(key in receipt for key in ("turn", "verdict", "sha256")), "Invalid native receipt")
    if stamp is not None:
        try:
            require(terminal["file_stamp"](stamp[0]) == stamp, "Native transcript changed")
        except (sqlite3.Error, AttributeError) as error:
            raise ValueError("Native receipt unavailable") from error
        require(receipt["verdict"] == "DONE" and isinstance(receipt["turn"], str) and receipt["turn"],
                "Missing current native receipt")
        return (receipt["turn"], receipt["verdict"], receipt["sha256"]), stamp
    try:
        stamp = terminal["source_stamp"](ticket)
        turn, verdict, reply = read_native(ticket, path=stamp[0])
        require(terminal["file_stamp"](stamp[0]) == stamp, "Native transcript changed")
    except (sqlite3.Error, AttributeError) as error:
        raise ValueError("Native receipt unavailable") from error
    require(turn == receipt["turn"] and verdict == receipt["verdict"] == "DONE"
            and isinstance(reply, str)
            and hashlib.sha256(reply.encode()).hexdigest() == receipt["sha256"],
            "Missing current native receipt")
    return (turn, verdict, receipt["sha256"]), stamp


def verify(deadline, row, bid, task, *, dispatch=False, ticket=None, stamp=None):
    sid = row["session"]
    proc = pinned_process(deadline, row, bid)
    records = json.loads(read(deadline, "block", "call", "-s", sid, "-b", bid, "program_status"))["records"]
    require(len(records) == 1 and not records[0].get("id"), "Missing status or background activity")
    record = records[0]
    owner = record["owner"]
    require(owner["pid"] == proc["pid"] and owner["name"] == proc["name"], "Stale status")
    native = None
    if dispatch:
        require(record["state"] in ("idle", "done"), "Worker not ready")
    elif task and isinstance(ticket, dict) and ticket.get("auto_receipt") is True:
        require(record["state"] in ("idle", "done"), "Not ready for release")
        require(native_eligible(row, ticket, task), "Missing accepted native receipt")
        native, stamp = native_evidence(ticket, stamp=stamp)
    else:
        require(record["state"] == ("done" if task else "idle"), "Not ready for release")
    omp_screen = None
    if task and row["cli"] == "omp":
        omp_screen = read(deadline, "capture", "-s", sid, "-b", bid, "--trim", "--unwrap", "--format", "vt")
        lines = helpers["plain_lines"](omp_screen)
    else:
        lines = fail["screen"](deadline, sid, bid)
    if "standby_pin" in row:
        events = Path(row["events"]).read_text().splitlines()
        require(not task and events and json.loads(events[-1])["state"] == "no_handoff",
                "Standby not released by watcher")
        require(fail["pin"](fail["standby"](deadline, sid, bid)) == row["standby_pin"], "Standby changed")
    else:
        prediction = False
        if task and row["cli"] == "omp" and len(lines) >= 4 and lines[-3].startswith("❯ "):
            # shortcut: only OMP's verified muted style at the input start, until Rex exposes drafts.
            args = '{"area":{"from":"cursor"},"trim":true,"format":"vt"}'
            vt = json.loads(read(deadline, "block", "call", "-s", sid, "-b", bid, "format", args))["content"]
            expected = "\x1b[0m\x1b[38;2;150;156;181m" + lines[-3][2:] + "\x1b[0m"
            prediction = vt.partition("\n")[0].rstrip("\r") == expected
        app = check_screen(row["cli"], lines, None if native is not None else task,
                           prediction=prediction, omp_screen=omp_screen)
        require(record["app"] == app, "Wrong application")
    if row["cli"] == "omp" and record["state"] == "idle":
        # OMP refreshes the startup download meter while the composer is empty.
        meter = r"^(██ +v\d+\.\d+\.\d+ → v\d+\.\d+\.\d+) [━─]+ \d{1,3}%$"
        lines = [re.sub(meter, r"\1", line) for line in lines]
    return record, omp_screen if omp_screen is not None else lines, native, stamp


def check_policy(row, action):
    if action in ("stage", "complete"):
        for mode in (row["cleanup"], policy()):
            require(mode == "on-stage" or (mode == "on-completion" and action == "complete"),
                    "Retained by cleanup policy")


def verify_thread(row, deadline):
    if row.get("thread_id") or row.get("conversation_id"):
        identity["verify"](row, deadline)


def release_target(tasks, row, bid, task, action):
    if action == "manual" and task is None:
        # Readiness can reserve a ticket before a task has actually been sent.
        if row.get("task") in tasks:
            task = row["task"]
        else:
            require(not any(r["member"] == bid for r in tasks.values()), "Missing bound task")
    active = [r for r in open_tasks(tasks) if r["member"] == bid]
    require(not active, "Review outstanding task before release")
    if task in tasks:
        require(tasks[task]["member"] == bid and tasks[task]["state"] == "accepted",
                "Task has not been accepted")
        cid = tasks[task].get("conversation_id") or tasks[task].get("thread_id")
        require(not conversation_busy(tasks, row["cli"], cid), "Conversation has an unresolved ticket")
    check_policy(row, action)
    require((task and task == row["task"]) or (not task and ("standby_pin" in row or action == "manual")),
            "Expected the accepted task or an unused standby")
    return task, tasks.get(task) if task in tasks else None


def prepare_release(row, bid, task, action):
    """Run Rex checks and both full native verifications outside the registry lock."""
    requested = task
    sid = full_id(row["session"], "session")
    deadline = time.monotonic() + 8
    who = json.loads(read(deadline, "whoami", "--json"))
    require(who["endpoint"] == row["endpoint"] and row["endpoint"].startswith("unix://"), "Wrong Rex server")
    require(bid not in (who.get("block_id"), os.getenv("REX_BLOCK")), "Cannot release self")
    if not present(deadline, row, bid):
        return dict(kind="early", state="absent", sid=sid)
    require(row["state"] == "owned", "Inspect incomplete or uncertain release")
    if action == "recover":
        pinned_process(deadline, row, bid)
        return dict(kind="early", state="present", sid=sid)
    tasks, _ = load_records("tasks.json")
    if action == "bind":
        active = [r for r in open_tasks(tasks) if r["member"] == bid]
        require(not active and task not in tasks, "Inspect existing task before binding")
        require("standby_pin" not in row, "Cannot bind standby")
        pinned_process(deadline, row, bid)
        return dict(kind="bind", task=task, sid=sid)
    task, ticket = release_target(tasks, row, bid, task, action)
    first = verify(deadline, row, bid, task, ticket=ticket)
    require(present(deadline, row, bid) and verify(deadline, row, bid, task, ticket=ticket) == first, "Target changed")
    return dict(kind="release", requested=requested, task=task, ticket=ticket, first=first, sid=sid)


def commit_release(rows, save, bid, snapshot, action, plan, archives=None):
    current = rows.get(bid)
    require(current is not None and current == snapshot, "Target changed")
    sid = plan["sid"]
    deadline = time.monotonic() + 8
    if plan["kind"] == "early":
        return finalize(rows, save, bid, current, action, plan["state"])
    if plan["kind"] == "bind":
        tasks, _ = load_records("tasks.json")
        active = [r for r in open_tasks(tasks) if r["member"] == bid]
        require(not active and plan["task"] not in tasks, "Inspect existing task before binding")
        require("standby_pin" not in current, "Cannot bind standby")
        pinned_process(deadline, current, bid)
        current["task"] = plan["task"]
        save()
        return finalize(rows, save, bid, current, action, "bound")
    tasks, _ = load_records("tasks.json")
    task, ticket = release_target(tasks, current, bid, plan["requested"], action)
    require(task == plan["task"] and ticket == plan["ticket"], "Target changed")
    first = plan["first"]
    require(verify(deadline, current, bid, task, ticket=ticket, stamp=first[3]) == first, "Target changed")
    if task in tasks:
        verify_thread(ticket, deadline)
    # Journal before submission. A crash or an ambiguous response must never replay /exit.
    audit(current, bid, action, "exiting")
    current["state"] = "exiting"
    save()
    read(deadline, "send", "-s", sid, "-b", bid, "/exit")
    time.sleep(0.3)
    pinned_process(deadline, current, bid)
    if task in tasks:
        verify_thread(ticket, deadline)
    read(deadline, "send-key", "-s", sid, "-b", bid, "enter")
    while present(deadline, current, bid):
        time.sleep(0.2)
    if archives is not None and current["cli"] == "codex":
        archives.append((current.copy(), bid, tasks.get(task, {}), action))
    return finalize(rows, save, bid, current, action, "closed")

def board_process(deadline, sid, bid, sidebar):
    proc = process(deadline, sid, full_id(bid, "block"))
    if not proc or not re.fullmatch(r"python[0-9.]*", proc["name"], re.I) or not proc.get("script"):
        return False
    script = Path(proc["script"])
    if not script.is_absolute() or script.resolve() != Path(__file__).with_name("board.py").resolve():
        return False
    if not sidebar:
        return True
    # Both modes run board.py. Check the foreground command as in integrations/board.lua.
    pid = proc.get("pid")
    if type(pid) is not int or pid <= 0 or not proc.get("path"):
        return False
    if not re.fullmatch(r"python(?:3(?:\.\d+)*)?", Path(proc["path"]).name, re.I):
        return False
    result = subprocess.run(["/bin/ps", "-ww", "-p", str(pid), "-o", "command="],
                            capture_output=True, text=True, timeout=deadline - time.monotonic())
    return result.returncode == 0 and result.stdout.rstrip() == f"{proc['path']} -B {proc['script']} --sidebar"


def board_only(deadline, sid, windows, blocks):
    panes = {}
    has_board = False
    for window in windows:
        visible = [(layer["kind"], block) for layer in window["layers"] for block in layer["blocks"]]
        if not visible:
            return False
        for kind, block in visible:
            bid = block["block_id"]
            if bid in panes:
                return False
            if not has_board and kind == "floating" and block.get("label") == "rex-collab-board":
                has_board = True
            elif kind != "tiled" or block.get("label") != "rex-collab-sidebar":
                return False
            panes[bid] = kind
    if len(panes) != len(blocks) or panes.keys() != {block["block_id"] for block in blocks}:
        return False
    return all(board_process(deadline, sid, bid, sidebar=kind == "tiled") for bid, kind in panes.items())


def empty_revision(deadline, row):
    sid = row["session"]
    view = session_view(deadline, sid)
    if view is None:
        return "absent"
    if view.get("label") != row["session_label"]:
        return "retained"
    # Layout alone misses detached blocks. Never close or send input to a board.
    blocks = json.loads(read(deadline, "block", "ls", "-s", sid, "--json"))["blocks"]
    windows = view.get("windows", [])
    if windows and board_only(deadline, sid, windows, blocks):
        return "pending"
    if windows != [] or view.get("active_window_id") or blocks != []:
        return "retained"
    require(type(view.get("revision")) is int, "Missing session revision")
    return view["revision"]


def finish_session(row, action, state, save):
    sid = row["session"]
    deadline = time.monotonic() + 8
    revision = empty_revision(deadline, row)
    if revision in ("absent", "retained"):
        return revision
    # Recovery only observes. Reconcile an uncertain kill before any manual retry.
    require(row["state"] != "session_exiting" or action == "recover", "Recover the session first")
    if revision == "pending" or (action != "manual" and state != "closed"):
        return "pending"
    tasks, _ = load_records("tasks.json")
    if any(t["session"] == sid for t in open_tasks(tasks)):
        return "pending"
    check_policy(row, action)
    audit(row, None, action, "exiting")
    row["state"] = "session_exiting"
    save()
    # Rex has no conditional destroy. Recheck under the registry lock just before kill.
    current = empty_revision(deadline, row)
    if current != revision:
        return "pending" if current == "pending" else "retained"
    read(deadline, "session", "kill", sid)
    require(session_view(deadline, sid) is None, "Session exit unconfirmed")
    return "closed"


def finalize(rows, save, bid, row, action, state):
    result = {bid: state}
    if state in ("bound", "present"):
        return result
    audit(row, bid, action, state)
    sid = row["session"]
    # Keep the last registration across a crash until both outcomes are known.
    if row.get("session_label") and not any(b != bid and r["session"] == sid for b, r in rows.items()):
        try:
            result[sid] = finish_session(row, action, state, save)
            audit(row, None, action, result[sid])
        except ERRORS:
            result[sid] = "inspect"
            return result
        if result[sid] == "pending":
            row["state"] = "session_pending"
            save()
            return result
    if row.get("cli") == "codex":
        starts, commit = load_records("codex-starts.json")
        if starts.get(bid, {}).get("team") == row["team"]:
            del starts[bid]
            commit()
    del rows[bid]
    save()
    return result


def apply(bid, task, action, archives=None, *, team=None, watch_events=None):
    if action == "keep":
        with registry() as (rows, save):
            current = rows.get(bid)
            if current is None:
                return {bid: "untracked"}
            if team is not None:
                require(current["team"] == team, "Wrong team")
            retain_session(rows, current["session"])
            return finalize(rows, save, bid, current, action, "retained")
    with registry() as (rows, _):
        current = rows.get(bid)
        if watch_events is not None:
            if current is None or not (current.get("deferred") and current["events"] == str(watch_events)):
                return None
        elif current is None:
            return {bid: "untracked"}
        if team is not None:
            require(current["team"] == team, "Wrong team")
        snapshot = dict(current)
    root = fail["DEFAULT_ROOT"]
    fail["private_root"](root)
    with (root / (bid + ".lock")).open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            # A lead's own watcher cannot finish until after the lead replies.
            if action != "complete" or task or "standby_pin" not in snapshot or snapshot["state"] != "owned":
                raise
            with registry() as (rows, save):
                current = rows.get(bid)
                require(current == snapshot, "Target changed")
                check_policy(current, action)
                current["deferred"] = True
                save()
                return {bid: "deferred"}
        plan = prepare_release(snapshot, bid, task, action)
        with registry() as (rows, save):
            return commit_release(rows, save, bid, snapshot, action, plan, archives)


def finish_watch(bid, events):
    result = apply(bid, None, "complete", watch_events=events)
    return None if result is None else result[bid]

def archive_origin(row, bid, ticket, cid):
    # The creation receipt belongs to the first dispatch, even after continuations.
    with registry() as (members, _):
        tasks, _ = load_records("tasks.json")
        if bid in members or tasks.get(row["task"]) != ticket or conversation_busy(tasks, "codex", cid):
            return None
        occupants = identity["_load_occupants"](ROOT)
        key = identity["_occupant_key"](row["endpoint"], row["session"], bid)
        current = dict(identity["_occupant"](dict(row, member=bid), cid), generation=ticket["generation"])
        if occupants.get(key) != current or ticket.get("thread_id") != cid:
            return None
        origin = None
        for task, item in tasks.items():
            if cid not in (item.get("conversation_id"), item.get("thread_id"), item.get("contested_thread_id")):
                continue
            if (item.get("codex_binding_conflict") or item.get("contested_thread_id")
                    or item.get("task") != task or item.get("thread_id") != cid
                    or any(item.get(k) != value for k, value in current.items())
                    or any(item.get(k) != row[k] for k in ("team", "role", "project"))):
                return None
            if "codex_started_at" in item:
                if origin or item["codex_started_at"] != row["archive_started_at"] or item["state"] != "accepted":
                    return None
                origin = item
        return origin


def archive_guard(cid, origin):
    owner = codex_lock["writer_owner"](cid)
    if owner != "free":
        return "writer_" + owner
    with closing(titles["codex_db"]()) as db:
        thread = db.execute("SELECT archived, is_pinned FROM threads WHERE id = ?", (cid,)).fetchone()
        if not thread:
            return "missing_thread"
        if thread["archived"] != 0:
            return "already_archived"
        if thread["is_pinned"] != 0:
            return "pinned"
        if codex_lock["has_children"](db, cid):
            return "has_children"
    match = titles["find_thread"](origin, origin["codex_started_at"], wait=False)
    if match.get("thread") != cid:
        return "unverified_origin"


def archive_command(cid):
    try:
        proc = subprocess.run(["codex", "archive", cid], stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
        reason = "cli_error" if proc.returncode else None
    except subprocess.TimeoutExpired:
        reason = "timeout"
    except OSError:
        return "failed", "launch_failed"
    try:
        with closing(titles["codex_db"]()) as db:
            observed = db.execute("SELECT archived FROM threads WHERE id = ?", (cid,)).fetchone()
    except (sqlite3.Error, OSError):
        observed = None
    if observed and observed[0] == 1:
        return ("uncertain", reason) if reason else ("archived", "confirmed")
    if observed and observed[0] == 0 and reason == "cli_error":
        return "failed", reason
    return "uncertain", reason or "unconfirmed"


DAEMON_WAIT = 75
DAEMON_POLL = 3


def archive_closed(row, bid, ticket, action, *, deadline, waiting):
    cid = codex_lock["_canonical"](ticket.get("conversation_id"))

    def record(result, reason):
        try:
            with registry():
                audit(row, bid, "codex_archive", result, reason=reason, trigger=action,
                      conversation_id=cid, generation=ticket.get("generation"))
            return True
        except ERRORS:
            print(f"Codex archive audit unavailable for {bid} ({result}). Inspect before retrying.", file=sys.stderr)
            return False

    failure = "preflight_failed"
    try:
        enabled = archive_enabled()
        if not enabled and "archive_started_at" not in row:
            return
        if (not enabled or type(row.get("archive_started_at")) is not int
                or row.get("archive_home") != str(codex_lock["_home"]())):
            return record("skipped", "not_authorized")
        if not cid or ticket.get("member") != bid or ticket.get("task") != row["task"]:
            return record("skipped", "unbound")
        failure = "operation_lock_or_pending"
        with codex_lock["operation_lock"](ROOT, cid) as (_, key):
            legacy = codex_lock["restore_key"](row["endpoint"], "codex", cid)
            if any(codex_lock["read_record"](ROOT / f"restored-{k}.json") is not None for k in (key, legacy)):
                return record("skipped", "restored")
            failure = "preflight_failed"
            origin = archive_origin(row, bid, ticket, cid)
            if not origin:
                return record("skipped", "ownership_changed")
            if not archive_enabled():
                return record("skipped", "not_authorized")
            owner = codex_lock["writer_owner"](cid)
            if owner == "daemon":
                if time.monotonic() >= deadline:
                    return record("skipped", "writer_daemon_timeout")
                if waiting or record("waiting", "writer_daemon"):
                    return "waiting"
                return
            if owner != "free":
                return record("skipped", "writer_" + owner)
            if not record("pending", "authorized"):
                return
            # The registry or a concurrent restore may have delayed us. Check native state last.
            reason = archive_guard(cid, origin)
            if reason:
                return record("skipped", reason)
            record(*archive_command(cid))
    except sqlite3.Error:
        record("skipped", "index_unavailable")
    except ERRORS:
        record("skipped", failure)


def archive_batch(outstanding):
    # Share the grace period across members. Never sleep under either lock.
    deadline = time.monotonic() + DAEMON_WAIT
    waiting = False
    while outstanding:
        outstanding = [item for item in outstanding
                       if archive_closed(*item, deadline=deadline, waiting=waiting) == "waiting"]
        if outstanding:
            waiting = True
            time.sleep(min(DAEMON_POLL, max(0, deadline - time.monotonic())))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["list", "recover", "bind", "stage", "complete", "manual", "keep"])
    parser.add_argument("team", nargs="?")
    parser.add_argument("--task", action="append", nargs=2, default=[], metavar=("BLOCK", "TICKET"))
    parser.add_argument("--block", action="append", default=[], help="unused standby, idle member or keep")
    args = parser.parse_args()
    archives = []
    pairs = args.task + [(bid, None) for bid in args.block]
    if args.action == "list":
        with registry() as (rows, _):
            print(json.dumps(summary(rows)))
        return 0
    require(args.team and pairs and len(dict(pairs)) == len(pairs), "Select a team and distinct members")
    require(not (args.action == "bind" and args.block or args.action == "keep" and args.task),
            "Use --task for bind and --block for keep")
    with registry() as (rows, _):
        for bid, task in pairs:
            full_id(bid, "block")
            require(task is None or re.fullmatch(fail["TASK"], task), "Invalid ticket")
            require(bid not in rows or rows[bid]["team"] == args.team, "Wrong team")
    result = {}
    for bid, task in pairs:
        try:
            result.update(apply(bid, task, args.action, archives, team=args.team))
        except ERRORS as error:
            result[bid] = str(error) if type(error) is ValueError else "inspect"
    archive_batch([item for item in archives if result.get(item[1]) == "closed"])
    print(json.dumps(result))
    if args.action == "bind":
        return int(any(state != "bound" for state in result.values()))
    success = ("absent", "closed", "retained", "untracked", "present", "deferred", "pending")
    return int(any(state not in success for state in result.values()))

if __name__ == "__main__":
    try:
        sys.exit(main())
    except ERRORS as error:
        sys.exit(f"Lifecycle check failed: {error}")
