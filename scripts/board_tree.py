"""Interactive task tree. The watch loop owns input, erase and refresh."""

import curses
import os

import board_ui as ui


SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
HOLD = 2
CLOSED = ("accepted", "resolved")
ATTENTION = ("blocked", "failed", "uncertain")
REPORTED = CLOSED + ("reported", "blocked", "failed")
DIM, BOLD = curses.A_DIM, curses.A_BOLD


def palette():
    try:
        if curses.has_colors():
            try:
                curses.use_default_colors()
                background = -1
            except curses.error:
                background = curses.COLOR_BLACK
            colors = (curses.COLOR_CYAN, curses.COLOR_GREEN, curses.COLOR_YELLOW, curses.COLOR_RED)
            for pair, color in enumerate(colors, 1):
                curses.init_pair(pair, color, background)
            return tuple(curses.color_pair(i) for i in range(1, 5))
    except (curses.error, ValueError):
        pass
    return 0, BOLD, BOLD, BOLD


def elapsed(start, end):
    if not isinstance(start, (int, float)) or not isinstance(end, (int, float)):
        return "—"
    seconds = max(0, end - start)
    if seconds < 60:
        return f"{seconds:.1f}s"
    minutes, seconds = divmod(int(seconds), 60)
    return f"{minutes}m{seconds:02}s"


def phase_label(phase, running, pending, closed):
    if not phase or (phase == "done" and not closed):
        if running:
            phase = "working"
        elif pending:
            phase = "review"
        else:
            phase = "done" if closed else "paused"
    if closed:
        return "✓ done"
    if phase in ("working", "writing") and not running:
        phase = "review" if pending else "paused"
    if phase == "done":
        return "✓ done"
    if not running:
        return phase
    return f"{phase} · {running} running"


def group_status(group):
    if group and all(row["state"] in CLOSED for row in group):
        return "done", len(group)
    buckets = {"blocked": 0, "working": 0, "submitted": 0, "review": 0, "paused": 0}
    for row in group:
        state = row["state"]
        if state in CLOSED:
            continue
        if state in ATTENTION or row.get("live") in ("blocked", "error"):
            buckets["blocked"] += 1
        elif state == "reported":
            buckets["review"] += 1
        elif state == "submitted":
            buckets["submitted"] += 1
        elif live_hint(row):
            buckets["paused"] += 1
        else:
            buckets["working"] += 1
    for phase in ("blocked", "working", "submitted", "review", "paused"):
        if buckets[phase]:
            return phase, buckets[phase]
    return "working", 0


def report_caption(row):
    summary = ui.clean(row.get("result", ""))
    return "review  " + summary if summary else "已回报，待验收"


def target_label(row):
    """Mark a row whose original Rex target is gone or cannot be verified."""
    target = row.get("target", "present")
    if target == "closed":
        return "已关闭" if row["state"] in REPORTED else "已中断"
    if target == "unknown":
        return "状态未知"
    return ""


def group_total(group):
    return group[0].get("group_total", len(group))


def target_group(group):
    """Keep unresolved targets visible when the remaining panes are settled."""
    present = [row for row in group if row.get("target", "present") == "present"]
    if not group or any(row["state"] not in CLOSED for row in present):
        return None
    unknown = sum(row.get("target") == "unknown" for row in group)
    if unknown:
        return "unknown", unknown
    interrupted = sum(row["state"] not in REPORTED for row in group)
    if interrupted:
        return "interrupted", interrupted
    if len(present) < len(group):
        return "closed", len(group) - len(present)
    return None


def group_state(group):
    summary = target_group(group)
    if summary:
        return summary
    return group_status([row for row in group if not target_label(row)])


def live_hint(row):
    if target_label(row) or row["state"] in CLOSED + ATTENTION + ("reported",):
        return ""
    if row["state"] == "acknowledged" and row.get("live") == "-":
        return "已接收 · 进度待核实"
    return {"blocked": "waiting for input", "error": "error", "offline": "offline",
            "inspect": "inspect", "done": "checking receipt", "idle": "idle",
            "unknown": "checking status"}.get(row.get("live"), "")


def is_running(row):
    if row["state"] in CLOSED + ATTENTION + ("reported",) or live_hint(row):
        return False
    return row["state"] != "submitted" or row.get("live") == "working"


def steps(row, red):
    events = row.get("events") or []
    if not events:
        if row.get("step") or row.get("note"):
            yield f"Step {ui.field(row, 'step')}  {ui.field(row, 'note', '')}", DIM
        return
    recovered = max((i for i, e in enumerate(events) if e["kind"] == "recovered"), default=-1)
    for index, event in enumerate(events):
        kind = event["kind"]
        if kind == "retrying" and index < recovered:
            yield f"↻  {ui.field(event, 'text')}", DIM
            continue
        marker = {"retrying": "! retrying", "recovered": "↻ recovered"}.get(kind, str(event["step"]))
        yield f"{marker}  {ui.field(event, 'text')}", red | BOLD if kind == "retrying" else DIM


class Tree:
    def __init__(self):
        self.active, self.green, self.yellow, self.red = palette()
        self.selected = None
        self.order = []
        self.expanded = {}
        self.moved = False
        self.details = False
        self.page = 0
        self.top = 0
        self.anchor = None

    def key(self, key):
        if self.selected is None:
            return False
        if key in (curses.KEY_UP, curses.KEY_DOWN, ord("k"), ord("j")):
            delta = 1 if key in (curses.KEY_DOWN, ord("j")) else -1
            index = self.order.index(self.selected) + delta
            if 0 <= index < len(self.order):
                self.selected = self.order[index]
            self.moved = True
            self.page = 0
        elif key in (curses.KEY_LEFT, curses.KEY_RIGHT):
            self.expanded[self.selected] = key == curses.KEY_RIGHT
        elif key == ord(" "):
            self.details = not self.details
            self.page = 0
        elif self.details and key in (curses.KEY_PPAGE, curses.KEY_NPAGE):
            self.page = max(0, self.page + (1 if key == curses.KEY_NPAGE else -1))
        else:
            return False
        return True

    def _group(self, rows):
        # Status changes can reorder the input. Keep siblings and groups in first-seen order.
        by_id = {row["task"]: row for row in rows}
        groups = {}
        for ticket in dict.fromkeys(self.order + list(by_id)):
            if ticket in by_id:
                row = by_id[ticket]
                group = row.get("run_id") or (row.get("project"), row.get("team"))
                groups.setdefault(group, []).append(row)
        self.order = [r["task"] for group in groups.values() for r in group]
        if self.selected not in by_id:
            self.selected = self.order[0] if self.order else None
            self.moved = self.details = False
            self.page = self.top = 0
            self.anchor = None
        for i, group in enumerate(groups.values(), 1):
            if by_id[self.selected] in group:
                return group, f"Group {i}/{len(groups)}" if len(groups) > 1 else ""
        return [], ""

    def _branch(self, row, width, now):
        task, state = row["task"], row["state"]
        selected = task == self.selected
        hint = live_hint(row)
        closed = state in CLOSED
        mark = target_label(row)
        end = now
        if mark == "已关闭":
            end = row.get("closed_at") or row.get("reported_at")
            icon, color = "–", DIM
        elif mark == "已中断":
            end = row.get("closed_at") or row.get("reported_at")
            icon, color = "×", self.red
        elif mark == "状态未知":
            if closed or state == "reported":
                end = row.get("closed_at") or row.get("reported_at")
            icon, color = "?", self.yellow
        elif closed:
            end = row.get("closed_at")
            icon, color = ("✓", self.green) if state == "accepted" else ("–", DIM)
        elif state == "reported":
            end = row.get("reported_at")
            icon, color = "◷", self.yellow
        elif state in ATTENTION:
            icon, color = "!", self.red
        elif hint:
            icon, color = ("!", self.red) if row["live"] in ("blocked", "error") else ("◷", self.yellow)
        else:
            icon, color = SPINNER[int(now / 0.15) % len(SPINNER)], self.active
        recent = closed and end is not None and now - end < HOLD
        settled = closed or mark in ("已关闭", "已中断")
        opened = self.expanded.get(task, not settled or recent or (selected and self.moved))
        prefix = f" ╰─ {icon}  "
        duration = elapsed(row.get("created"), end).rjust(7) + ("  " if opened else " ›")
        agent = ui.field(row, "role") + " · " + ui.field(row, "cli")
        scope = ui.field(row, "scope")
        room = width - ui.width(prefix) - ui.width(duration)
        agent = ui.clip(agent, room // 2 if room >= 26 else max(6, room))
        title = [(prefix, color | BOLD), (agent, BOLD | (curses.A_REVERSE if selected else 0))]
        space = room - ui.width(agent)
        if room >= 26:
            title.append(("  " + ui.fit(scope, space - 2), 0))
        else:
            title.append((" " * max(0, space), 0))
        title.append((duration, DIM))
        yield title
        if room < 26:
            yield [(" │     ", DIM), (scope, 0)]
        if opened:
            events = list(steps(row, self.red))[-3:]
            for i, (text, attr) in enumerate(events):
                connector = "╰─ " if i == len(events) - 1 else "├─ "
                yield [(" │  ", DIM), (connector, color), (text, attr)]
        if closed:
            evidence = row.get("evidence", "").splitlines()
            result = ui.clean(evidence[0]) if evidence else ""
        else:
            result = ui.field(row, "result", "")
        if mark or closed or state == "reported" or state in ATTENTION or result or hint:
            label = mark or ("" if state == "accepted" else hint or state)
            text = "  ".join(part for part in (label, result) if part) or label or state
            yield [(" │  ", DIM), (f"{icon}  {text}", color)]

    def _details(self, row, run, history, width, height):
        lines = ui.detail_lines(row, ui.row_fields(row), True, history, width)
        mark = target_label(row)
        if mark:
            lines[:0] = ui.wrap(f"Target: {row.get('target')} · {mark}", width)
        if row.get("result"):
            lines.extend(ui.wrap("Result: " + ui.field(row, "result"), width))
        if row.get("evidence") and not history:
            lines.extend(ui.wrap("Evidence: " + ui.field(row, "evidence"), width))
        if run.get("summary"):
            lines.extend(ui.wrap("Answer: " + ui.field(run, "summary"), width))
        for event in row.get("events") or []:
            lines.extend(ui.wrap(f"{event['step']} {event['kind']}  {ui.field(event, 'text')}", width))
        pages = (len(lines) + height - 1) // height
        self.page = min(self.page, pages - 1)
        offset = self.page * height
        return [[(line, 0)] for line in lines[offset:offset + height]], f"Details {self.page + 1}/{pages}"

    def _body(self, group, run, width, height, now):
        lines = []
        for row in group:
            if lines:
                lines.append([(" │", DIM)])
            if row["task"] == self.selected:
                focus = len(lines)
            branch = list(self._branch(row, width, now))
            if row["task"] == self.selected and 1 < height < len(branch):
                # Keep the heading and newest steps when the entire branch cannot fit.
                branch = [branch[0], *branch[-(height - 1):]]
            lines.extend(branch)
            if row["task"] == self.selected:
                last = len(lines)
        summary = ui.field(run, "summary", "")
        if summary and run.get("phase") == "done" and all(r["state"] in CLOSED for r in group):
            lines.append([(" │", DIM)])
            lines.append([(" ✓  Answer", self.green | BOLD)])
            lines.extend([("    " + part, 0)] for part in ui.wrap(summary, max(1, width - 4)))
            if self.selected == group[-1]["task"]:
                last = len(lines)

        # Pin the ticket to its screen row even if a sibling above it folds.
        if self.anchor and self.anchor[0] == self.selected:
            self.top = focus - min(self.anchor[1], height - 1)
            self.top = max(self.top, min(focus, last - height))
        else:
            self.top = max(0, min(focus, len(lines) - height, max(self.top, last - height)))
        self.anchor = self.selected, focus - self.top
        return [lines[i] if i >= 0 else [(" │", DIM)]
                for i in range(self.top, min(len(lines), self.top + height))]

    def draw(self, screen, rows, runs, history, local, message, now):
        group, position = self._group(rows)
        h, w = screen.getmaxyx()
        if h < 1 or w < 2:
            return
        if not group:
            planning = [r for r in runs.values() if r.get("phase") == "planning" and
                        r.get("project") and (not local or r["project"] == os.getcwd())]
            if planning:
                run = max(planning, key=lambda r: r["started_at"])
                x = max(0, (w - 96) // 2)
                ui.put(screen, 1, x, " ●  " + ui.field(run, "title"), BOLD)
                ui.put(screen, 2, x, " ╰─ " + SPINNER[int(now / 0.15) % len(SPINNER)] + "  Planning tasks",
                       self.active)
                ui.put(screen, 4, x, ui.clean(message) or ui.KEYS[-1], DIM)
                return
            ui.put(screen, 0, 0, " No tickets.", DIM)
            ui.put(screen, 1, 0, ui.clean(message) or ui.KEYS[-1], BOLD)
            return
        first = group[0]
        run = runs.get(first.get("run_id"), {})
        title = ui.field(run, "title", "")
        if not title:
            title = ui.field(first, "run_id", "") or f"{ui.field(first, 'project')} · {ui.field(first, 'team')}"
        accepted = sum(r["state"] == "accepted" for r in group)
        live = [r for r in group if not target_label(r)]
        pending = sum(r["state"] == "reported" for r in live)
        running = sum(is_running(r) for r in live)
        closed = all(r["state"] in CLOSED for r in live)
        total = group_total(group)
        summary = target_group(group)
        if summary:
            phase, count = summary
            name, color = {"closed": ("已关闭", DIM), "interrupted": ("已中断", self.red),
                           "unknown": ("状态未知", self.yellow)}[phase]
            badge = f"{count}/{total} {name}"
        else:
            badge = phase_label(run.get("phase"), running, pending, closed)
            color = self.green if badge == "✓ done" else self.active if running else self.yellow
        framed = w >= 44 and h >= 9
        width = min(96, w - 6) if framed else w - 1
        x = (w - width) // 2 if framed else 0
        start = int(h >= 22) + int(framed)
        body_y = start + 1 + int(h >= 7)
        height = max(1, h - body_y - int(framed) - 2)
        if self.details:
            row = next(r for r in group if r["task"] == self.selected)
            body, badge = self._details(row, run, history, width, height)
        else:
            body = self._body(group, run, width, height, now)
        # Reserve a stable top margin for short cards in a tall terminal.
        margin = min(max(0, (h - 32) // 3), max(0, height - len(body)))
        start += margin
        body_y += margin
        bottom = body_y + len(body)
        if framed:
            # Rex can drop long runs of repeated box-drawing characters (terminal REP).
            edge = ("─" * 4 + "┄") * ((width + 2) // 5) + "─" * ((width + 2) % 5)
            ui.put(screen, start - 1, x - 2, "╭" + edge + "╮", DIM)
            for y in range(start, bottom):
                ui.put(screen, y, x - 2, "│", DIM)
                ui.put(screen, y, x + width + 1, "│", DIM)
            ui.put(screen, bottom, x - 2, "╰" + edge + "╯", DIM)
        badge = ui.clip(badge, max(0, width - 8))
        ui.put(screen, start, x, ui.clip(" ●  " + title, width - ui.width(badge) - 1), BOLD)
        ui.put(screen, start, x + width - ui.width(badge), badge, BOLD | color)
        if body_y > start + 1:
            subtitle = f" │  {total} task" + ("s" if total != 1 else "")
            if pending:
                subtitle += f" · {pending} awaiting review"
            ui.put(screen, start + 1, x, ui.clip(subtitle, width - len(position)), DIM)
            ui.put(screen, start + 1, x + width - len(position), position, DIM)
        for y, line in enumerate(body, body_y):
            offset = 0
            for text, attr in line:
                text = ui.clip(text, width - offset)
                ui.put(screen, y, x + offset, text, attr)
                offset += ui.width(text)
        started = run.get("started_at")
        if started is None:
            started = min((r["created"] for r in group if isinstance(r.get("created"), int)), default=None)
        end = run.get("finished_at", now)
        if not run and closed:
            end = max((r["closed_at"] for r in group if "closed_at" in r), default=None)
        scope = "Project" if local else "All"
        if history:
            scope += " · History"
        totals = f" {elapsed(started, end)}   {accepted}/{total} accepted   {scope}   {self.selected}"
        footer = bottom + int(framed)
        ui.put(screen, footer, x, ui.clip(ui.clean(message) or totals, width), BOLD)
        keys = "PgUp/PgDn Page" if self.details else "←→ Fold/Open"
        legend = f" ↑↓ Select  {keys}  Space Details  Enter Focus  Tab Scope  H History  R Refresh  Q Quit"
        if ui.width(legend) > width:
            legend = f" ↑↓  {keys}  Space Details  Enter Focus  Tab  H  R  Q"
        if ui.width(legend) > width:
            legend = " ↑↓ PgUp/PgDn Space H Q" if self.details else " ↑↓ ←→ Space Enter Tab H R Q"
        selected = next((r for r in rows if r["task"] == self.selected), None)
        if ui.can_settle(selected):
            legend = " M 核验结清  ↑↓ Space Enter Tab H R Q"
        elif history and selected:
            legend = f" {ui.restore_hint(selected)}   ↑↓  Space  Enter  H  R  Q"
        ui.put(screen, footer + 1, x, ui.clip(legend, width), DIM)
