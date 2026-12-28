"""Preview and confirmation screen for settling a ticket as resolved."""

import curses

if __package__:
    from . import board_ui as ui
else:
    import board_ui as ui

WARNING = "只结清为 resolved · 不验收"
KEYS = "Y 确认 · N/Esc 取消"
FIELDS = (
    ("role", "Role"),
    ("cli", "CLI"),
    ("session", "Session"),
    ("member", "Member"),
    ("pid", "PID"),
    ("conversation_id", "Conversation ID"),
    ("generation", "Generation"),
)
CONFIRM_TIMEOUT = 30000
RESTORE_TIMEOUT = 150


def body_lines(row, evidence, width):
    lines = []
    for key, label in FIELDS:
        lines.extend(ui.wrap(f"{label}: {ui.field(row, key)}", width))
    lines.append("原文:")
    raw = "" if evidence is None else str(evidence)
    for part in raw.splitlines() or [""]:
        lines.extend(ui.wrap(ui.clean(part), width))
    return lines


def _clamp(offset, total, room):
    if total <= room:
        return 0
    return max(0, min(offset, total - room))


def confirm(screen, row, evidence):
    """Show the settle preview and return True only on an explicit Y."""
    row = row if isinstance(row, dict) else {}
    offset = 0
    try:
        first = True
        while True:
            height, width = screen.getmaxyx()
            if height < 6 or width <= ui.width(KEYS):
                return False
            limit = width - 1
            ticket = ui.field(row, "task")
            footer = evidence.strip().splitlines()[-1] if evidence.strip() else ""
            heading = footer if footer.startswith(f"[{ticket} ") else ticket
            warning = ui.wrap(WARNING, limit) + ui.wrap(ui.clean(heading), limit)
            body = body_lines(row, evidence, limit)
            room = max(0, height - 1 - len(warning))
            if room < 2:
                return False
            offset = _clamp(offset, len(body), room)
            visible = body[offset:offset + room]
            footer = KEYS
            if len(body) > room > 0:
                footer += f" ↑↓ {offset + 1}/{len(body)}"

            screen.erase()
            y = 0
            for line in warning:
                ui.put(screen, y, 0, line)
                y += 1
            for line in visible:
                ui.put(screen, y, 0, line)
                y += 1
            ui.put(screen, height - 1, 0, footer)
            screen.refresh()

            if first:
                # Ignore keys typed before the prompt was on screen.
                curses.flushinp()
                screen.timeout(CONFIRM_TIMEOUT)
                first = False
            key = screen.getch()
            if key in (ord("y"), ord("Y")):
                return True
            if key == curses.KEY_DOWN or key == ord("j"):
                offset = _clamp(offset + 1, len(body), room)
            elif key == curses.KEY_UP or key == ord("k"):
                offset = _clamp(offset - 1, len(body), room)
            elif key == curses.KEY_NPAGE:
                offset = _clamp(offset + max(1, room), len(body), room)
            elif key == curses.KEY_PPAGE:
                offset = _clamp(offset - max(1, room), len(body), room)
            elif key == curses.KEY_RESIZE:
                continue
            else:
                return False
    finally:
        screen.timeout(RESTORE_TIMEOUT)
