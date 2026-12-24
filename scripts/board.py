"""Inspect registered Rex tickets. Only an explicit Enter changes focus."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
import subprocess
import sys
import time

import board_data as data
import board_ui as ui
from board_tree import Tree


def visible(tasks, live, history, project):
    def priority(row):
        if row["state"] in data.CLOSED:
            return 2
        if (row["state"] in ("uncertain", "blocked", "failed", "reported")
                or row["live"] in ("blocked", "error", "inspect", "done")):
            return 0
        return 1

    rows = []
    for task in tasks:
        if project and task["project"] != project:
            continue
        closed = task["state"] in data.CLOSED
        if closed and not history:
            continue
        rows.append(dict(task, live="-" if closed else live.get(task["task"], "unknown")))
    return sorted(rows, key=lambda r: (priority(r), r["project"], r["team"], -r["created"]))


def focus(row):
    window = data.verify_target(row)
    session = row["session"]
    cmd = ["rex", "--autostart=false"]
    origin = os.getenv("REX_BOARD_SESSION")
    if not origin and os.getenv("REX_BLOCK"):
        origin = json.loads(data.life["read"](time.monotonic() + 3, "whoami", "--json")).get("session_id")
    if origin != session:
        client = os.getenv("REX_BOARD_CLIENT") or os.getenv("REX_CLIENT")
        target = ["-C", client] if client else []
        # The desktop keeps the last selected tab even when the server focuses another block.
        subprocess.run(cmd + target + ["do", "session.select", "session_id=" + session, "window_id=" + window],
                       capture_output=True, check=True, timeout=4)
        if data.verify_target(row) != window:
            raise ValueError("Target moved to another window")
    subprocess.run(cmd + ["focus", "-s", session, row["member"]],
                   capture_output=True, check=True, timeout=4)


def tree_rows(tasks, live, runs, history, project, now):
    # Keep a finished branch next to its active siblings, even outside history.
    active = {(t["project"], t["team"]) for t in tasks
              if not t.get("run_id") and t["state"] not in data.CLOSED}
    rows = []
    for task in tasks:
        if project and task["project"] != project:
            continue
        closed = task["state"] in data.CLOSED
        if closed and not history:
            run = runs.get(task.get("run_id"))
            if run:
                if run["phase"] == "done" and now - run["finished_at"] > 300:
                    continue
            elif (task["project"], task["team"]) not in active:
                continue
        rows.append(dict(task, live="-" if closed else live.get(task["task"], "unknown")))
    def group_priority(row):
        run = runs.get(row.get("run_id"))
        if run:
            return run["phase"] == "done", -run["started_at"]
        return (row["project"], row["team"]) not in active, 0

    return sorted(rows, key=group_priority)


def watch(screen, history):
    import curses
    screen.timeout(150)
    try:
        curses.curs_set(0)
    except curses.error:
        pass
    tree = Tree()
    tasks, live, runs = [], {}, {}
    local = False
    message = stale = ""
    next_read = next_sample = offset = 0
    pending = stamp = None
    with ThreadPoolExecutor(max_workers=1) as pool:
        while True:
            now = time.monotonic()
            if now >= next_read:
                next_read = now + 0.5
                try:
                    current = data.registry_stamp()
                    if current != stamp:
                        tasks, runs = data.load_tasks(), data.load_runs()
                        stamp = current
                    stale = ""
                except (OSError, ValueError) as error:
                    stale = f"Stale registry: {error}"
            if pending and pending.done():
                live = pending.result()
                pending = None
            if pending is None and now >= next_sample:
                active = [r for r in tasks if r["state"] not in data.CLOSED]
                if active:
                    offset %= len(active)
                    pending = pool.submit(data.sample, active[offset:] + active[:offset])
                    offset += data.WORKERS
                else:
                    live = {}
                next_sample = now + 10
            wall = time.time()
            rows = tree_rows(tasks, live, runs, history, os.getcwd() if local else None, wall)
            screen.erase()
            tree.draw(screen, rows, runs, history, local, stale or message, wall)
            screen.refresh()
            key = screen.getch()
            if key == -1:
                continue
            message = ""
            if key in (ord("q"), ord("Q"), 27):
                return
            if key in (ord("h"), ord("H")):
                history = not history
            elif key == 9:
                local = not local
            elif key in (ord("r"), ord("R")):
                next_read = next_sample = 0
                stamp = None
            elif key in (10, 13, curses.KEY_ENTER):
                target = next((r for r in rows if r["task"] == tree.selected), None)
                if not target or stale:
                    continue
                try:
                    focus(target)
                except subprocess.CalledProcessError as error:
                    message = (error.stderr or b"Cannot focus the original pane.").decode(errors="replace")
                except subprocess.TimeoutExpired:
                    message = "Rex timed out. Check the selected session."
                except (OSError, ValueError) as error:
                    message = str(error)
                else:
                    return
            else:
                tree.key(key)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--watch", action="store_true", help="interactive terminal board")
    mode.add_argument("--json", action="store_true", help="print the ticket list as JSON")
    parser.add_argument("--history", action="store_true", help="include accepted and resolved tickets")
    args = parser.parse_args()
    if args.watch:
        import curses
        curses.wrapper(watch, args.history)
        return
    tasks = data.load_tasks()
    rows = visible(tasks, data.sample(tasks), args.history, None)
    if args.json:
        fields = ("task", "team", "project", "role", "cli", "scope", "state", "live", "step", "created")
        print(json.dumps([{k: r[k] for k in fields if k in r} for r in rows], ensure_ascii=False))
    else:
        print(ui.plain(rows), end="")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError) as error:
        sys.exit(str(error))
    except KeyboardInterrupt:
        sys.exit(130)
