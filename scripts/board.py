"""Inspect registered Rex tickets. Enter focuses a ticket and sidebar Esc returns to its anchor."""

import argparse
from collections import Counter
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


def _board_metadata(deadline, *args):
    try:
        view = json.loads(data.life["read"](deadline, *args, "--json"))
    except TimeoutError as error:
        raise ValueError("Rex board lookup timed out") from error
    except subprocess.CalledProcessError as error:
        raise ValueError(error.stderr or "Cannot inspect the Rex board") from error
    data.require(isinstance(view, dict), "Invalid Rex board metadata")
    return view


def focus(row):
    window = data.verify_target(row)
    session = row["session"]
    cmd = ["rex", "--autostart=false"]
    origin = os.getenv("REX_BOARD_SESSION")
    bid = os.getenv("REX_BLOCK")
    deadline = time.monotonic() + 3
    if not origin and bid:
        origin = _board_metadata(deadline, "whoami").get("session_id")
        data.require(isinstance(origin, str) and origin, "Missing Rex board session")
    source_window = os.getenv("REX_BOARD_WINDOW")
    if origin != session or (source_window and source_window != window):
        if bid:
            # The action's client can be a short-lived CLI instead of the desktop hosting the board.
            view = _board_metadata(deadline, "block", "inspect", bid, "-s", origin)
            block = view.get("block")
            data.require(view.get("session_id") == origin and isinstance(block, dict)
                         and block.get("block_id") == bid, "Rex board block changed")
            owner = block.get("owner")
            data.require(isinstance(owner, str), "Missing Rex board owner")
            client = data.life["full_id"](owner, "client")
        else:
            client = os.getenv("REX_BOARD_CLIENT") or os.getenv("REX_CLIENT")
        target = ["-C", client] if client else []
        # The desktop keeps the last selected tab even when the server focuses another block.
        subprocess.run(cmd + target + ["do", "session.select", "session_id=" + session, "window_id=" + window],
                       capture_output=True, check=True, timeout=4)
        if data.verify_target(row) != window:
            raise ValueError("Target moved to another window")
    _focus_block(session, row["member"])


def _focus_block(session, bid):
    subprocess.run(["rex", "--autostart=false", "focus", "-s", session, bid],
                   capture_output=True, check=True, timeout=4)


def focus_anchor():
    session = data.life["full_id"](os.getenv("REX_BOARD_SESSION", ""), "session")
    sidebar = data.life["full_id"](os.getenv("REX_BLOCK", ""), "block")
    anchor = data.life["full_id"](os.getenv("REX_SIDEBAR_ANCHOR", ""), "block")
    data.require(anchor != sidebar, "Invalid sidebar anchor")
    # Check both panes in one layout snapshot, independent of the active window.
    view = _board_metadata(time.monotonic() + 3, "session", "inspect", session)
    data.require(view.get("session_id") == session, "Sidebar session changed")
    locations = {}
    try:
        for window in view["windows"]:
            for layer in window["layers"]:
                for block in layer["blocks"]:
                    bid = block["block_id"]
                    if bid in (sidebar, anchor):
                        data.require(bid not in locations, "Duplicate sidebar or anchor")
                        locations[bid] = window
    except (KeyError, TypeError) as error:
        raise ValueError("Invalid sidebar layout") from error
    data.require(anchor in locations and locations[anchor] is locations.get(sidebar),
                 "Anchor unavailable in this window")
    _focus_block(session, anchor)


TERMINAL_FLAVOR = "com.superlogical.terminal.shell"
MEMBER_REFRESH = 5
TARGET_REFRESH = 5


def sidebar_member(view, session, window, sidebar, anchor, previous):
    """Pick the current tiled terminal in the sidebar window, ignoring overlays and other sessions."""
    data.require(isinstance(view, dict) and view.get("session_id") == session, "Sidebar session changed")
    try:
        matches = [w for w in view["windows"] if w["window_id"] == window]
        data.require(len(matches) == 1, "Sidebar window unavailable")
        blocks = [b for layer in matches[0]["layers"] if layer["kind"] == "tiled" for b in layer["blocks"]]
        ids = [b["block_id"] for b in blocks]
        data.require(len(set(ids)) == len(ids) and sidebar in ids, "Invalid sidebar layout")
        members = [b["block_id"] for b in blocks
                   if b.get("flavor") == TERMINAL_FLAVOR and b["block_id"] != sidebar]
    except (KeyError, TypeError, AttributeError) as error:
        raise ValueError("Invalid sidebar layout") from error
    focused = matches[0].get("focused_block_id")
    if focused in members:
        return members, focused
    if previous in members:
        return members, previous
    return members, anchor if anchor in members else (members[0] if members else None)


def tree_rows(tasks, live, runs, history, project, now, targets=None):
    targets = targets or {}

    def group(task):
        return task.get("run_id") or (task["project"], task["team"])

    totals = Counter(group(t) for t in tasks)
    # Keep a finished branch next to its active siblings, even outside history.
    active = {group(t) for t in tasks if t["state"] not in data.CLOSED
              and targets.get(t["task"]) != "closed"}
    rows = []
    for task in tasks:
        if project and task["project"] != project:
            continue
        target = targets.get(task["task"], "unknown")
        if target == "closed" and not history:
            continue
        closed = task["state"] in data.CLOSED
        if closed and not history:
            run = runs.get(task.get("run_id"))
            if run:
                if run["phase"] == "done" and now - run["finished_at"] > 300:
                    continue
            elif group(task) not in active:
                continue
        status = "-" if closed or live is None else live.get(task["task"], "unknown")
        rows.append(dict(task, live=status, target=target, group_total=totals[group(task)]))

    def group_priority(row):
        run = runs.get(row.get("run_id"))
        if run:
            return run["phase"] == "done", -run["started_at"]
        return group(row) not in active, 0

    return sorted(rows, key=group_priority)


def watch(screen, history, sidebar=False):
    import curses
    screen.timeout(1000 if sidebar else 150)
    try:
        curses.curs_set(0)
    except curses.error:
        pass
    member = member_session = member_window = member_sidebar = member_anchor = None
    member_single = False
    next_member = 0
    if sidebar:
        from board_sidebar import Sidebar
        tree = Sidebar()
        try:
            member_anchor = data.life["full_id"](os.getenv("REX_SIDEBAR_ANCHOR", ""), "block")
            member_sidebar = data.life["full_id"](os.getenv("REX_BLOCK", ""), "block")
            data.require(member_anchor != member_sidebar, "Invalid sidebar anchor")
            member = member_anchor
            member_session = data.life["full_id"](os.getenv("REX_BOARD_SESSION", ""), "session")
            member_window = data.life["full_id"](os.getenv("REX_BOARD_WINDOW", ""), "window")
        except ValueError:
            member_session = None
    else:
        tree = Tree()
    tasks, runs = [], {}
    live = None if sidebar else {}
    local = False
    message = stale = notice = ""
    next_read = next_sample = next_targets = notice_until = offset = 0
    pending = lookup = stamp = None
    targets = {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        while True:
            now = time.monotonic()
            if now >= next_read:
                next_read = now + (1 if sidebar else 0.5)
                try:
                    current = data.registry_stamp()
                    if current != stamp:
                        tasks, runs = data.load_tasks(), data.load_runs()
                        stamp = current
                    stale = ""
                except (OSError, ValueError) as error:
                    stale = f"Stale registry: {error}"
            # Pane closures don't touch the registry. Refresh independently of ticket updates.
            if tasks and lookup is None and now >= next_targets:
                lookup = pool.submit(data.target_states, tasks)
                next_targets = now + TARGET_REFRESH
            if lookup and lookup.done():
                fresh = lookup.result()
                for row in tasks:
                    ticket = row["task"]
                    # A failed lookup must not bring back known closed panes.
                    if fresh.get(ticket) == "unknown" and targets.get(ticket) == "closed":
                        fresh[ticket] = "closed"
                    if (targets.get(ticket) == "present" and fresh.get(ticket) == "closed"
                            and row["state"] in ("submitted", "acknowledged", "uncertain")
                            and (not local or row["project"] == os.getcwd())):
                        notice = f"{row['role']} 已中断 · H 查看历史"
                        notice_until = now + TARGET_REFRESH
                targets, lookup = fresh, None
            if pending and pending.done():
                live = pending.result()
                pending = None
            if not sidebar and targets and pending is None and now >= next_sample:
                active = [r for r in tasks if r["state"] not in data.CLOSED and targets.get(r["task"]) != "closed"]
                if active:
                    offset %= len(active)
                    pending = pool.submit(data.sample, active[offset:] + active[:offset])
                    offset += data.WORKERS
                else:
                    live = {}
                next_sample = now + 10
            wall = time.time()
            if sidebar:
                if member_session and not member_single and now >= next_member:
                    next_member = now + MEMBER_REFRESH
                    try:
                        view = _board_metadata(now + 0.75, "session", "inspect", member_session)
                        members, member = sidebar_member(view, member_session, member_window, member_sidebar,
                                                         member_anchor, member)
                        member_single = len(members) <= 1
                    except (OSError, ValueError, subprocess.TimeoutExpired):
                        pass
                tree.current_member = member
            rows = []
            status = notice if now < notice_until else ""
            if tasks and not targets:
                status = "正在核对窗格…"
            else:
                rows = tree_rows(tasks, live, runs, history, os.getcwd() if local else None, wall, targets)
            screen.erase()
            tree.draw(screen, rows, runs, history, local, stale or message or status, wall)
            screen.refresh()
            key = screen.getch()
            if key == -1:
                continue
            message = ""
            notice_until = 0
            if sidebar and key in (ord("r"), ord("R"), curses.KEY_RESIZE):
                # Splitting a single work pane changes the sidebar's height or width.
                member_single = False
                next_member = 0
            if key in (ord("q"), ord("Q")) or (key == 27 and not sidebar):
                return
            if key == 27 and tree.details:
                tree.key(ord(" "))
            elif key in (ord("h"), ord("H")):
                history = not history
            elif key == 9:
                local = not local
            elif key in (ord("r"), ord("R")):
                next_read = next_sample = next_targets = 0
                stamp = None
            elif key in (10, 13, curses.KEY_ENTER, 27):
                try:
                    if key == 27:
                        focus_anchor()
                    else:
                        target = next((r for r in rows if r["task"] == tree.selected), None)
                        if not target or stale:
                            continue
                        if target["target"] == "closed":
                            message = "窗格已关闭 · Space 查看详情"
                            continue
                        focus(target)
                except subprocess.CalledProcessError as error:
                    message = (error.stderr or b"Cannot focus the original pane.").decode(errors="replace")
                except subprocess.TimeoutExpired:
                    message = "Rex timed out. Check the selected session."
                except (OSError, ValueError) as error:
                    message = str(error)
                else:
                    if not sidebar:
                        return
            else:
                tree.key(key)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--watch", action="store_true", help="interactive terminal board")
    mode.add_argument("--sidebar", action="store_true", help="persistent task sidebar with a current pane marker")
    mode.add_argument("--json", action="store_true", help="print the ticket list as JSON")
    parser.add_argument("--history", action="store_true", help="include accepted and resolved tickets")
    args = parser.parse_args()
    if args.watch or args.sidebar:
        import curses
        curses.wrapper(watch, args.history, args.sidebar)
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
