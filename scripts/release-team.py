"""Track newly created Rex blocks and retire their dedicated empty sessions."""

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import secrets
import subprocess
import sys
import time

fail = runpy.run_path(str(Path(__file__).with_name("failover.py")))
helpers = fail["helpers"]
require = fail["require"]
full_id = helpers["full_id"]
read = helpers["read_rex"]
settings = runpy.run_path(str(Path(__file__).with_name("settings.py")))
ROOT = Path.home() / ".local/state/rex-collab"
ERRORS = (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError)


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


def audit(row, bid, action, result):
    # The registry lock serializes appends, including deferred watcher releases.
    event = {key: row[key] for key in ("team", "session", "role", "task", "cleanup")}
    event.update(time=int(time.time()), block=bid, action=action, result=result)
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW
    try:
        with os.fdopen(os.open(ROOT / "releases.jsonl", flags, 0o600), "a") as stream:
            print(json.dumps(event), file=stream)
    except OSError as error:
        raise ValueError("Cannot write releases.jsonl. Inspect registration before retrying") from error


def open_tasks(tasks):
    return (r for r in tasks.values() if r["state"] not in ("accepted", "resolved"))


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


def verify(deadline, row, bid, task, *, dispatch=False):
    sid = row["session"]
    proc = pinned_process(deadline, row, bid)
    records = json.loads(read(deadline, "block", "call", "-s", sid, "-b", bid, "program_status"))["records"]
    require(len(records) == 1 and not records[0].get("id"), "Missing status or background activity")
    record = records[0]
    owner = record["owner"]
    require(owner["pid"] == proc["pid"] and owner["name"] == proc["name"], "Stale status")
    if dispatch:
        require(record["state"] in ("idle", "done"), "Worker not ready")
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
        app = check_screen(row["cli"], lines, task, prediction=prediction, omp_screen=omp_screen)
        require(record["app"] == app, "Wrong application")
    if row["cli"] == "omp" and record["state"] == "idle":
        # OMP refreshes the startup download meter while the composer is empty.
        meter = r"^(██ +v\d+\.\d+\.\d+ → v\d+\.\d+\.\d+) [━─]+ \d{1,3}%$"
        lines = [re.sub(meter, r"\1", line) for line in lines]
    return record, omp_screen if omp_screen is not None else lines


def check_policy(row, action):
    if action in ("stage", "complete"):
        for mode in (row["cleanup"], policy()):
            require(mode == "on-stage" or (mode == "on-completion" and action == "complete"),
                    "Retained by cleanup policy")


def release(row, bid, task, action, save):
    sid = full_id(row["session"], "session")
    deadline = time.monotonic() + 8
    who = json.loads(read(deadline, "whoami", "--json"))
    require(who["endpoint"] == row["endpoint"] and row["endpoint"].startswith("unix://"), "Wrong Rex server")
    require(bid not in (who.get("block_id"), os.getenv("REX_BLOCK")), "Cannot release self")
    if not present(deadline, row, bid):
        return "absent"
    require(row["state"] == "owned", "Inspect incomplete or uncertain release")
    if action == "recover":
        pinned_process(deadline, row, bid)
        return "present"
    tasks, _ = load_records("tasks.json")
    active = [r for r in open_tasks(tasks) if r["member"] == bid]
    if action == "bind":
        require(not active and task not in tasks, "Inspect existing task before binding")
        require("standby_pin" not in row, "Cannot bind standby")
        pinned_process(deadline, row, bid)
        row["task"] = task
        save()
        return "bound"
    require(not active, "Review outstanding task before release")
    if task in tasks:
        require(tasks[task]["member"] == bid and tasks[task]["state"] == "accepted",
                "Task has not been accepted")
    check_policy(row, action)
    require((task and task == row["task"]) or (not task and ("standby_pin" in row or action == "manual")),
            "Expected the accepted task or an unused standby")
    first = verify(deadline, row, bid, task)
    require(present(deadline, row, bid) and verify(deadline, row, bid, task) == first, "Target changed")
    # Journal before submission. A crash or an ambiguous response must never replay /exit.
    audit(row, bid, action, "exiting")
    row["state"] = "exiting"
    save()
    read(deadline, "send", "--submit", "-s", sid, "-b", bid, "/exit")
    while present(deadline, row, bid):
        time.sleep(0.2)
    return "closed"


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


def apply(rows, save, bid, task, action):
    row = rows[bid]
    sid = row["session"]
    if action == "keep":
        retain_session(rows, sid)
        state = "retained"
    else:
        root = fail["DEFAULT_ROOT"]
        fail["private_root"](root)
        with (root / (bid + ".lock")).open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                # A lead's own watcher cannot finish until after the lead replies.
                if action != "complete" or task or "standby_pin" not in row or row["state"] != "owned":
                    raise
                check_policy(row, action)
                row["deferred"] = True
                save()
                return {bid: "deferred"}
            state = release(row, bid, task, action, save)
    result = {bid: state}
    if state in ("bound", "present"):
        return result
    audit(row, bid, action, state)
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
    del rows[bid]
    save()
    return result


def finish_watch(bid, events):
    with registry() as (rows, save):
        row = rows.get(bid, {})
        if row.get("deferred") and row["events"] == str(events):
            return apply(rows, save, bid, None, "complete")[bid]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["list", "recover", "bind", "stage", "complete", "manual", "keep"])
    parser.add_argument("team", nargs="?")
    parser.add_argument("--task", action="append", nargs=2, default=[], metavar=("BLOCK", "TICKET"))
    parser.add_argument("--block", action="append", default=[], help="unused standby, idle member or keep")
    args = parser.parse_args()
    pairs = args.task + [(bid, None) for bid in args.block]
    with registry() as (rows, save):
        if args.action == "list":
            print(json.dumps(summary(rows)))
            return 0
        require(args.team and pairs and len(dict(pairs)) == len(pairs), "Select a team and distinct members")
        require(not (args.action == "bind" and args.block or args.action == "keep" and args.task),
                "Use --task for bind and --block for keep")
        for bid, task in pairs:
            full_id(bid, "block")
            require(task is None or re.fullmatch(fail["TASK"], task), "Invalid ticket")
            require(bid not in rows or rows[bid]["team"] == args.team, "Wrong team")
        result = {}
        for bid, task in pairs:
            if bid not in rows:
                result[bid] = "untracked"
                continue
            try:
                result.update(apply(rows, save, bid, task, args.action))
            except ERRORS as error:
                result[bid] = str(error) if type(error) is ValueError else "inspect"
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
