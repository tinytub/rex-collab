"""Inspect registered Rex tickets. Enter focuses a ticket and sidebar Esc returns to its anchor."""

from collections import Counter
from contextlib import ExitStack
import json
import os
import subprocess
import sys
import time

import board_data as data
import board_events as events
import board_feed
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
    _navigate(row["session"], row["member"], lambda: data.verify_target(row))


def _navigate(session, member, verify):
    window = verify()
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
        if verify() != window:
            raise ValueError("Target moved to another window")
    _focus_block(session, member)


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
SAMPLE_REFRESH = 10
COMPENSATE_REFRESH = events.COMPENSATE_REFRESH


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
            if task.get("manual_settlement"):
                continue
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


def confirm_unarchive(screen, ticket, cid):
    import curses
    height, width = screen.getmaxyx()
    lines = [line for text in (ticket, cid, "该 Codex 会话已归档，取消归档并恢复？", "Y 确认 · N 取消")
             for line in ui.wrap(text, max(1, width - 1))]
    data.require(width >= 12 and len(lines) <= height, "请扩大窗口后再确认")
    screen.erase()
    for i, line in enumerate(lines):
        ui.put(screen, i, 0, line)
    screen.refresh()
    # Ignore keys queued before the prompt was displayed.
    curses.flushinp()
    screen.timeout(30000)
    try:
        return screen.getch() in (ord("y"), ord("Y"))
    finally:
        screen.timeout(150)


def restore_progress(screen, message):
    import curses
    try:
        screen.erase()
        ui.put(screen, 0, 0, message)
        screen.refresh()
    except curses.error:
        # A resize must not interrupt a confirmed restore.
        pass


def manual_settle(screen, row):
    import sqlite3
    import board_settle
    import board_settle_ui

    def confirm(ticket, reply):
        if not board_settle_ui.confirm(screen, ticket, reply):
            return False
        restore_progress(screen, "正在重新核验原票和回报…")
        return True

    restore_progress(screen, "正在核验原票和终态回报…")
    try:
        if board_settle.settle(row, confirm):
            return f"{row['task']} 已人工结清 · H 查看历史"
        return "已取消结清"
    except ValueError as error:
        return f"未结清 · {error}"
    except (OSError, KeyError, TypeError, AttributeError, subprocess.SubprocessError, sqlite3.Error):
        return "结清未确认 · 请刷新并核实原会话"


def restore_history(row, screen=None):
    # Keep recovery dependencies out of the idle sidebar.
    from restore import restore

    def confirm(ticket, cid):
        data.require(row.get("conversation_id") == cid, "会话已切换，请刷新")
        if not confirm_unarchive(screen, ticket, cid):
            return False
        restore_progress(screen, "正在取消归档…")
        return True

    if screen is None:
        result = restore(row["task"])
    else:
        result = restore(row["task"], confirm_unarchive=confirm,
                         on_unarchived=lambda: restore_progress(screen, "正在恢复会话…"))
    if result["status"] == "cancelled":
        raise ValueError("已取消恢复")
    if result["status"] in ("locked", "confirmation_required"):
        raise ValueError(result["reason"])
    if result["status"] not in ("existing", "restored"):
        if result.get("unarchived"):
            raise ValueError("已取消归档，打开会话待核实 · 请检查 Rex")
        raise ValueError("恢复待核实 · 请检查 Rex，勿重复创建")
    sid, bid = result["session_id"], result["block_id"]

    def verify(window_id, proc, records):
        data.require(proc and proc["pid"] == result["pid"], "恢复目标已变化")
        import identity
        cid = identity.capture_records(dict(cli=result["cli"], session=sid, member=bid,
                                            pid=proc["pid"], path=proc["path"]), records)
        data.require(cid == result["conversation_id"], "会话已切换")
        return data.life["full_id"](window_id, "window")

    def verify_target():
        import rex_snapshot
        return verify(*rex_snapshot.target(time.monotonic() + 5, sid, bid))

    try:
        origin, board = os.getenv("REX_BOARD_SESSION"), os.getenv("REX_BLOCK")
        if origin and board:
            import rex_snapshot
            rex_snapshot.navigate(origin, board, sid, bid, verify)
        else:
            _navigate(sid, bid, verify_target)
    except (ValueError, OSError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError) as error:
        state = "会话已恢复" if result["status"] == "restored" else "会话已打开"
        reason = str(error) if isinstance(error, ValueError) else type(error).__name__
        raise ValueError(f"{state}，跳转未确认 · {reason}") from error
    return result


def _query_pool():
    from concurrent.futures import ThreadPoolExecutor
    return ThreadPoolExecutor(max_workers=2)


def watch(screen, history, sidebar=False):
    import curses
    screen.timeout(150)
    try:
        curses.curs_set(0)
    except curses.error:
        pass
    member = member_session = member_window = member_sidebar = member_anchor = None
    member_single = False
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
    next_read = notice_until = offset = 0
    last_targets = last_sample = last_member = None
    refresh_targets = refresh_sample = refresh_member = True
    priority_blocks = set()
    scope_dirty = True
    targets_unknown = False
    pending = lookup = stamp = None
    targets = {}
    frame = None
    feed = board_feed.connect() if sidebar else None
    receipts = board_feed.ReceiptChecks()
    # A healthy follower consumes the snapshot without starting a query pool.
    with ExitStack() as stack, (feed or events.EventStream()) as stream:
        pool = None
        while True:
            now = time.monotonic()
            online, due, dirty = stream.poll()
            if "targets" in due:
                refresh_targets = True
            if "sample" in due:
                refresh_sample = True
                priority_blocks.update(dirty)
            if "member" in due:
                member_single = False
                refresh_member = True
            target_interval = COMPENSATE_REFRESH if online and not targets_unknown else TARGET_REFRESH
            sample_interval = COMPENSATE_REFRESH if online else SAMPLE_REFRESH
            member_interval = COMPENSATE_REFRESH if online else MEMBER_REFRESH
            if now >= next_read:
                next_read = now + (1 if sidebar else 0.5)
                try:
                    current = data.registry_stamp()
                    if current != stamp:
                        tasks, runs = data.load_tasks(), data.load_runs()
                        if any(row["task"] not in targets for row in tasks):
                            refresh_targets = True
                        stamp = current
                        scope_dirty = True
                    stale = ""
                except (OSError, ValueError) as error:
                    stale = f"Stale registry: {error}"
            # Pane closures don't touch the registry. Refresh independently of ticket updates.
            following = feed and feed.following
            fresh = feed.consume(tasks, stamp) if feed else None
            if tasks and not following and lookup is None and (
                refresh_targets or last_targets is None or now - last_targets >= target_interval
            ):
                if pool is None:
                    pool = stack.enter_context(_query_pool())
                lookup = pool.submit(data.target_states, tasks)
                last_targets = now
                refresh_targets = False
            if lookup and lookup.done():
                if not following:
                    fresh = lookup.result()
                    if feed:
                        feed.publish_targets(tasks, fresh)
                lookup = None
            if fresh is not None:
                # Retry failed global reads at the fallback cadence even with a healthy stream.
                targets_unknown = not fresh or all(state == "unknown" for state in fresh.values())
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
                targets = fresh
                scope_dirty = True
            if scope_dirty:
                stream.update_scope(events.build_scope(
                    tasks,
                    targets,
                    sidebar=sidebar,
                    closed=data.CLOSED,
                    member_session=member_session,
                    member_window=member_window,
                    member_sidebar=member_sidebar,
                ))
                scope_dirty = False
            if not stale and not following:
                candidate = receipts.poll(tasks, targets, dirty, online, now)
                if candidate:
                    if pool is None:
                        pool = stack.enter_context(_query_pool())
                    receipts.job = pool.submit(board_feed.check_receipt, candidate)
            if pending and pending.done():
                live = pending.result()
                pending = None
            if not sidebar and targets and pending is None and (
                refresh_sample or last_sample is None or now - last_sample >= sample_interval
            ):
                active = [r for r in tasks if r["state"] not in data.CLOSED and targets.get(r["task"]) != "closed"]
                if active:
                    offset %= len(active)
                    rotated = active[offset:] + active[:offset]
                    if priority_blocks:
                        ordered = (
                            [r for r in rotated if r["member"] in priority_blocks]
                            + [r for r in rotated if r["member"] not in priority_blocks]
                        )
                    else:
                        ordered = rotated
                        offset += data.WORKERS
                    if pool is None:
                        pool = stack.enter_context(_query_pool())
                    pending = pool.submit(data.sample, ordered)
                    priority_blocks.clear()
                else:
                    live = {}
                    priority_blocks.clear()
                last_sample = now
                refresh_sample = False
            wall = time.time()
            if sidebar:
                if member_session and not member_single and (
                    refresh_member or last_member is None or now - last_member >= member_interval
                ):
                    last_member = now
                    refresh_member = False
                    try:
                        view = _board_metadata(now + 0.75, "session", "inspect", member_session)
                        members, member = sidebar_member(view, member_session, member_window, member_sidebar,
                                                         member_anchor, member)
                        member_single = len(members) <= 1
                    except (OSError, ValueError, subprocess.TimeoutExpired):
                        pass
                tree.current_member = member
            status = notice if now < notice_until else ""
            if tasks and not targets:
                status = "正在核对窗格…"
            # Sidebar rows only change on a new input snapshot or timed group expiry.
            inputs = (stamp, targets, history, local, int(wall))
            if not sidebar or inputs != frame:
                rows = tree_rows(tasks, live, runs, history, os.getcwd() if local else None, wall, targets) if targets else []
                frame = inputs
            banner = stale or message or status
            if not sidebar or tree.needs_draw(rows, runs, history, local, banner, wall, screen.getmaxyx()):
                screen.erase()
                tree.draw(screen, rows, runs, history, local, banner, wall)
                screen.refresh()
            key = screen.getch()
            if key == -1:
                continue
            message = ""
            notice_until = 0
            if sidebar and key in (ord("r"), ord("R"), curses.KEY_RESIZE):
                # Splitting a single work pane changes the sidebar's height or width.
                member_single = False
                refresh_member = True
            if key in (ord("q"), ord("Q")) or (key == 27 and not sidebar):
                return
            if key == 27 and tree.details:
                tree.key(ord(" "))
            elif key in (ord("h"), ord("H")):
                history = not history
            elif key == 9:
                local = not local
            elif key in (ord("r"), ord("R")):
                next_read = 0
                refresh_targets = refresh_sample = refresh_member = True
                stamp = None
            elif key in (ord("m"), ord("M")):
                target = next((r for r in rows if r["task"] == tree.selected), None)
                if stale or not target or not ui.can_settle(target):
                    message = "请选择原窗格仍在、已绑定会话的未结票"
                    continue
                if sidebar:
                    tree.invalidate()
                original = next(r for r in tasks if r["task"] == target["task"])
                message = manual_settle(screen, original)
                next_read = 0
                stamp = frame = None
                tree.details = False
            elif history and key in (ord("o"), ord("O")):
                target = next((r for r in rows if r["task"] == tree.selected), None)
                if not target or stale:
                    continue
                if not ui.can_restore(target):
                    message = ui.restore_hint(target)
                    continue
                if sidebar:
                    # The prompt overwrites the cached frame even when the next banner is unchanged.
                    tree.invalidate()
                restore_progress(screen, "正在核验会话…")
                try:
                    result = restore_history(target, screen)
                    if result.get("retried"):
                        message = "已在原窗格恢复会话"
                    else:
                        message = "已定位会话" if result.get("deduplicated") else "已恢复会话"
                    refresh_targets = True
                except ValueError as error:
                    message = str(error)
                except (OSError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError):
                    message = "恢复未确认，请检查 Rex"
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
    # Rex starts every persistent pane with exactly this command.
    if sys.argv[1:] == ["--sidebar"]:
        import curses
        return curses.wrapper(watch, False, True)

    import argparse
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
