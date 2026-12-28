"""Compact multi-run view for the board watch loop."""

from copy import deepcopy
import curses
import os

import board_ui as ui
from board_tree import (ATTENTION, BOLD, CLOSED, DIM, SPINNER, Tree, elapsed,
                        group_state, group_total, live_hint, report_caption, steps,
                        target_label)


class Sidebar(Tree):
    current_member = None
    _drawn = None
    _dirty = True

    def invalidate(self):
        self._dirty = True

    def key(self, key):
        handled = super().key(key)
        # Opening details or folding a branch also expresses a choice of ticket.
        if handled:
            self.moved = True
            self._dirty = True
        return handled

    def _clock_key(self, rows, size, now):
        h, w = size
        if self.details or h < 1 or w < 2:
            return ()
        width = w - 1
        spin = None
        timers = []
        for row in rows:
            mark = target_label(row)
            state = row["state"]
            if ((mark and (mark != "状态未知" or state in CLOSED + ("reported",)))
                    or state in CLOSED or state == "reported"):
                continue
            if width >= 16 and isinstance(row.get("created"), (int, float)):
                timers.append(elapsed(row["created"], now))
            if (spin is None and not mark and state not in ATTENTION
                    and row.get("live") not in ("blocked", "error")
                    and not live_hint(row) and state != "submitted"):
                spin = int(now / 0.15) % len(SPINNER)
        return spin, tuple(timers)

    def _frame_key(self, rows, runs, history, local, message, now, size):
        return (
            self.current_member, self.selected, self.details, self.page,
            self.top, self.moved, tuple(sorted(self.expanded.items())),
            bool(history), bool(local), message, tuple(size),
            rows, runs, self._clock_key(rows, size, now),
        )

    def _remember(self, rows, runs, history, local, message, now, size):
        frame = self._frame_key(rows, runs, history, local, message, now, size)
        # A change in the spinner or timer alone needs no new copy of the registry.
        if self._drawn and self._drawn[:-1] == frame[:-1]:
            self._drawn = self._drawn[:-1] + frame[-1:]
        else:
            self._drawn = deepcopy(frame)
        self._dirty = False

    def needs_draw(self, rows, runs, history, local, message, now, size):
        """Return True only when the next draw would change visible output."""
        return self._dirty or self._frame_key(rows, runs, history, local, message, now, size) != self._drawn

    def _groups(self, rows):
        by_id = {row["task"]: row for row in rows}
        # Preserve order within runs, but put new work above completed runs.
        groups = {row.get("run_id") or (row["project"], row["team"]): [] for row in rows}
        for ticket in dict.fromkeys(self.order + list(by_id)):
            if ticket in by_id:
                row = by_id[ticket]
                key = row.get("run_id") or (row["project"], row["team"])
                groups[key].append(row)
        self.order = [r["task"] for group in groups.values() for r in group]
        # A reused pane can have multiple historical tickets. Mark only its latest one.
        current = max((r for r in rows if self.current_member and r["member"] == self.current_member),
                      key=lambda r: r["created"], default=None)
        self.current = current["task"] if current else None
        if self.selected not in by_id:
            self.selected = self.order[0] if self.order else None
            self.details = self.moved = False
            self.page = self.top = 0
        if not self.moved and not self.details:
            self.selected = self.current or next(
                (t for t in self.order if by_id[t]["state"] not in CLOSED
                 and not target_label(by_id[t])), self.selected)
        return groups

    def _ticket(self, row, width, now):
        task, state = row["task"], row["state"]
        mark = target_label(row)
        hint = live_hint(row)
        end, caption = now, ""
        if mark:
            if mark != "状态未知" or state in CLOSED + ("reported",):
                end = row.get("closed_at") or row.get("reported_at")
            icon = {"已关闭": "–", "已中断": "×"}.get(mark, "?")
            color = DIM if mark == "已关闭" else self.red if mark == "已中断" else self.yellow
            if state in CLOSED:
                evidence = row.get("evidence", "").splitlines()
                result = ui.clean(evidence[0]) if evidence else ui.field(row, "result", "")
            else:
                result = ui.field(row, "result", "")
            caption = "  ".join(part for part in (mark, result) if part)
        elif state in CLOSED:
            end = row.get("closed_at")
            icon, color = ("✓", self.green) if state == "accepted" else ("–", DIM)
            evidence = row.get("evidence", "").splitlines()
            caption = state + "  " + (ui.clean(evidence[0]) if evidence else "")
        elif state == "reported":
            end = row.get("reported_at")
            icon, color = "◷", self.yellow
            caption = report_caption(row)
        elif state in ATTENTION or row.get("live") in ("blocked", "error"):
            icon, color, caption = "!", self.red, hint or state
        elif hint or state == "submitted":
            icon, color, caption = "◷", self.yellow, hint or state
        else:
            icon, color = SPINNER[int(now / 0.15) % len(SPINNER)], self.active

        opened = self.expanded.get(task, state not in CLOSED + ("reported",) and not mark)
        prefix = ("▾ " if opened else "▸ ") + icon + " "
        duration = "" if hint and row.get("live") == "-" else elapsed(row.get("created"), end)
        if width < 16:
            duration = ""
        marker = "◉ " if task == self.current else ""
        room = width - ui.width(prefix + marker) - len(duration)
        role = ui.clip(ui.field(row, "role"), max(6, room // 2))
        label = ui.fit(role + "  " + ui.field(row, "scope"), room - 1)
        selected = curses.A_REVERSE if task == self.selected else 0
        yield [(prefix, color | BOLD | selected), (marker, self.active | BOLD | selected),
               (label + " ", selected), (duration, DIM)]
        if opened:
            events = row.get("events")
            latest = {"events": events[-1:]} if events else row
            for text, attr in steps(latest, self.red):
                yield [("  ╰ ", color), (text, attr)]
        if caption:
            yield [("    " + caption.rstrip(), color)]

    def _lines(self, groups, runs, width, height, now):
        lines = []
        roomy = height >= 24
        newest = max(runs.get(key, {}).get("started_at", 0) for key in groups)
        for key, group in groups.items():
            run = runs.get(key, {})
            first = group[0]
            title = ui.field(run, "title", "") or ui.field(first, "run_id", "")
            if not title:
                project = ui.field(first, "project")
                if ui.width(project) > width // 2:
                    project = os.path.basename(project.rstrip("/"))
                title = project + " · " + ui.field(first, "team")
            phase, count = group_state(group)
            name, color = {
                "working": ("运行中", self.active), "submitted": ("已派发", self.yellow),
                "review": ("待验收", self.yellow), "blocked": ("需处理", self.red),
                "done": ("已结清", self.green), "closed": ("已关闭", DIM),
                "interrupted": ("已中断", self.red), "unknown": ("状态未知", self.yellow),
                "paused": ("待核实", self.yellow),
            }[phase]
            total = group_total(group)
            badge = f" {count}/{total} {name}" if width >= 18 else ""
            # Keep every ticket in keyboard order. Entering an older group unfolds it.
            historical = (phase in ("done", "closed", "interrupted")
                          or (phase == "review" and run.get("started_at", 0) < newest))
            folded = historical and not any(r["task"] in (self.selected, self.current) for r in group)
            if lines and height >= 12:
                lines.append([])
            header = len(lines)
            prefix = "▸ " if folded else "▾ "
            lines.append([(ui.fit(prefix + title, width - ui.width(badge)), DIM if folded else BOLD),
                          (badge, color | BOLD)])
            if folded:
                continue
            for row in group:
                if roomy:
                    lines.append([])
                branch = list(self._ticket(row, width, now))
                if row["task"] == self.selected:
                    group_start, focus = header, len(lines)
                    last = focus + len(branch)
                lines.extend(branch)
            if phase == "done" and run.get("phase") == "done" and run.get("summary"):
                lines.append([("  Answer  " + ui.field(run, "summary"), self.green)])
                if self.selected == group[-1]["task"]:
                    last = len(lines)

        # Reserve the group heading when the selected branch leaves room for it.
        self.top = max(0, min(self.top, len(lines) - height, focus - 1))
        self.top = max(self.top, min(focus, last - height))
        visible = lines[self.top:self.top + height]
        if group_start < self.top < focus:
            visible[0] = lines[group_start]
        return visible

    def draw(self, screen, rows, runs, history, local, message, now):
        groups = self._groups(rows)
        h, w = screen.getmaxyx()
        if h < 1 or w < 2:
            self._remember(rows, runs, history, local, message, now, (h, w))
            return
        width = w - 1
        height = max(1, h - int(h >= 3) - int(h >= 5))
        status = "Project" if local else "All"
        if history:
            status += " · History"
        keys = "↑↓ ←→ Space Info Enter Focus Esc Back H Q"
        planning = [[("● " + ui.field(run, "title") + " · planning", self.active)]
                    for key, run in runs.items() if key not in groups and run.get("phase") == "planning"
                    and (not local or run.get("project") == os.getcwd())]
        if self.details:
            row = next(r for r in rows if r["task"] == self.selected)
            lines, status = self._details(row, runs.get(row.get("run_id"), {}), history, width, height)
            keys = "↑↓ PgUp/PgDn Space/Esc Back H Q"
        elif groups:
            lines = []
            if height >= 16 and width >= 22:
                legend = "◉ 当前窗格" if self.current else ""
                lines = [[(ui.fit("Rex Tasks", width - ui.width(legend)), self.active | BOLD), (legend, DIM)], []]
            lines.extend(planning[:max(0, height - len(lines) - 4)])
            lines.extend(self._lines(groups, runs, width, height - len(lines), now))
            status += f"  {self.selected}  {self.order.index(self.selected) + 1}/{len(self.order)}"
            if ui.width(status) + 9 <= width:
                status += "  Tab H R"
            if ui.width(keys) > width:
                keys = "↑↓ ←→ Space Enter Esc H Q"
        else:
            lines = planning[:height] or [[("No tickets.", DIM)]]
            keys = "Tab Scope  H History Esc Back Q"

        selected = next((r for r in rows if r["task"] == self.selected), None)
        if ui.can_settle(selected):
            keys = "M 核验结清  ↑↓ Space Enter Esc H Q"
        elif history and selected:
            keys = ui.restore_hint(selected) + "  ↑↓ Space H Q"

        for y, line in enumerate(lines):
            x = 0
            for text, attr in line:
                text = ui.clip(text, width - x)
                ui.put(screen, y, x, text, attr)
                x += ui.width(text)
        if h >= 5:
            ui.put(screen, h - 2, 0, ui.clean(message) or status, BOLD if message else DIM)
        if h >= 3:
            ui.put(screen, h - 1, 0, ui.clean(message) if message and h < 5 else keys, DIM)
        self._remember(rows, runs, history, local, message, now, (h, w))
