"""Curses view for the Rex task board: draw one frame, keep no input or state."""

import curses
from datetime import datetime
import unicodedata

KEYS = (
    " Up/Down Select  Enter Focus  Space Details  Tab Project/All  H History  R Refresh  Q Quit",
    " Up/Down Select  Enter Focus  Space Details  Tab Scope  H History  R Refresh  Q Quit",
    " Up/Down  Enter  Space Details  Tab  H History  R Refresh  Q Quit",
)

# column -> (min width, preferred width, growth rank; lower grows first)
COLUMNS = {
    "TASK": (10, 16, 1), "STATE": (10, 14, 2), "LIVE": (7, 8, 3),
    "PROJECT": (8, 20, 5), "TEAM": (6, 8, 7), "AGENT": (6, 14, 8),
    "ROLE": (7, 14, 4), "STEP": (4, 6, 9), "SCOPE": (10, 32, 6),
}
DROP = ("STEP", "TEAM", "SCOPE", "ROLE", "PROJECT", "AGENT")


def clean(value):
    """Flatten a value to one printable line without control characters."""
    chars = []
    for ch in str(value if value is not None else ""):
        if unicodedata.category(ch) not in ("Cc", "Cf", "Cs", "Zl", "Zp"):
            chars.append(ch)
        elif ch.isspace():
            chars.append(" ")
    return " ".join("".join(chars).split())


def char_width(ch):
    if unicodedata.combining(ch):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in "WF" else 1


def width(text):
    return sum(char_width(ch) for ch in text)


def clip(text, limit):
    """Truncate to a display width, marking cuts with an ellipsis."""
    if limit <= 0:
        return ""
    if width(text) <= limit:
        return text
    out, used = [], 0
    for ch in text:
        cw = char_width(ch)
        if used + cw > limit - 1:
            break
        out.append(ch)
        used += cw
    return "".join(out) + "…"


def fit(text, limit):
    text = clip(text, limit)
    return text + " " * max(0, limit - width(text))


def wrap(text, limit):
    """Word-wrap by display width; overlong tokens split by character."""
    lines, line = [], ""
    for token in text.split(" "):
        chunks, cur, used = [], "", 0
        for ch in token:
            if cur and used + char_width(ch) > limit:
                chunks.append(cur)
                cur, used = "", 0
            cur += ch
            used += char_width(ch)
        chunks.append(cur)
        for chunk in chunks:
            candidate = chunk if not line else line + " " + chunk
            if width(candidate) <= limit:
                line = candidate
            else:
                if line:
                    lines.append(line)
                line = chunk
    if line or not lines:
        lines.append(line)
    return lines


def field(row, key, default="-"):
    value = clean(row.get(key))
    return value or default


def short_member(member):
    text = clean(member)
    head, sep, tail = text.partition(":")
    if sep and head in ("block", "session", "pane"):
        text = tail
    if text.startswith("/"):
        text = text.rstrip("/").rsplit("/", 1)[-1]
    return text[-8:] or "-"


def row_fields(row):
    row = row if isinstance(row, dict) else {}
    cli, member = field(row, "cli", ""), short_member(row.get("member"))
    agent = f"{cli}:{member}" if cli and member != "-" else (cli or member)
    project = field(row, "project", "")
    return {
        "TASK": field(row, "task"),
        "STATE": field(row, "state"),
        "LIVE": field(row, "live"),
        "PROJECT": project.rstrip("/").rsplit("/", 1)[-1] or project or "-",
        "TEAM": field(row, "team"),
        "AGENT": agent or "-",
        "ROLE": field(row, "role"),
        "STEP": field(row, "step"),
        "SCOPE": field(row, "scope"),
    }


def layout(fields, avail):
    """Choose visible columns and widths that fit the available text width."""
    cols = list(COLUMNS)
    while True:
        bounds = {}
        for key in cols:
            minimum, pref, _ = COLUMNS[key]
            content = max([width(key)] + [width(f[key]) for f in fields])
            lo = min(minimum, content)
            bounds[key] = [lo, max(lo, min(pref, content))]
        if sum(b[0] for b in bounds.values()) + len(cols) - 1 <= avail:
            break
        dropped = next((k for k in DROP if len(cols) > 2 and k in cols), None)
        if dropped is None:
            break
        cols.remove(dropped)
    spare = max(0, avail - sum(b[0] for b in bounds.values()) - len(cols) + 1)
    for key in sorted(cols, key=lambda k: COLUMNS[k][2]):
        grow = min(bounds[key][1] - bounds[key][0], spare)
        bounds[key][0] += grow
        spare -= grow
    if spare and "SCOPE" in bounds:
        bounds["SCOPE"][0] += spare
    return [(key, bounds[key][0]) for key in cols]


def write_label(row):
    writes = row.get("writes")
    if isinstance(writes, (list, tuple)):
        items = [clean(item) for item in writes if clean(item)]
        return ", ".join(items) if items else "none (read-only)"
    return clean(writes) or "none (read-only)"


def detail_lines(row, f, details, history, limit):
    check, writes = field(row, "check"), write_label(row)
    stamp = row.get("created")
    if isinstance(stamp, int):
        try:
            stamp = datetime.fromtimestamp(stamp).strftime("%Y-%m-%d %H:%M:%S")
        except (ValueError, OSError, OverflowError):
            stamp = "unknown"
    created = f"Created: {clean(stamp)} | Session: {field(row, 'session')}"
    if not details:
        return [f"{f['TASK']} | Check: {check}", f"Writes: {writes}"] + ([created] if history else [])
    raw = [
        f"Ticket: {f['TASK']} | State: {f['STATE']} | Live: {f['LIVE']} | Step: {f['STEP']}",
        f"Scope: {f['SCOPE']}",
        f"Check: {check}",
        f"Writes: {writes}",
        f"Project: {field(row, 'project')}",
        f"Team: {f['TEAM']} | Role: {f['ROLE']}",
        f"Agent: {field(row, 'cli')} | Member: {field(row, 'member')}",
    ]
    if row.get("conversation_id"):
        raw.insert(1, f"{field(row, 'cli')} · 第 {field(row, 'generation')} 代 · {field(row, 'conversation_id')}")
    elif row.get("thread_id"):
        raw.insert(1, f"Rex Collab · Codex · {field(row, 'thread_id')}")
    if history:
        if row.get("target") == "closed" and row.get("state") in ("accepted", "resolved"):
            raw.insert(1, restore_hint(row))
        raw += [created, f"Evidence: {field(row, 'evidence')}"]
    raw += [f"{label}: {field(row, key)}" for key, label in (("baseline", "Baseline"), ("note", "Note"))
            if field(row, key, "")]
    return [part for line in raw for part in wrap(line, limit)]


def can_settle(row):
    return bool(row and row.get("target") == "present" and row.get("state") not in ("accepted", "resolved")
                and row.get("cli") in ("codex", "claude") and row.get("conversation_id") and row.get("generation"))


def can_restore(row):
    return (row.get("target") == "closed" and row.get("state") in ("accepted", "resolved")
            and bool(row.get("conversation_id") or row.get("thread_id")))


def restore_hint(row):
    if row.get("state") not in ("accepted", "resolved"):
        return "任务尚未结清"
    if row.get("target") != "closed":
        return "原窗格在线" if row.get("target") == "present" else "窗格状态未知"
    if not (row.get("conversation_id") or row.get("thread_id")):
        return "缺少会话标识"
    return "O 核验并恢复"


def put(screen, y, x, text, attr=0):
    h, w = screen.getmaxyx()
    if y < 0 or y >= h or x < 0 or x >= w:
        return
    room = w - x - (1 if y == h - 1 else 0)
    if room <= 0:
        return
    try:
        screen.addstr(y, x, clip(text, room), attr)
    except curses.error:
        pass


def draw(screen, rows, index, details, history, local, message, page=0):
    """Render one board frame onto a curses window without blocking."""
    rows = list(rows or [])
    h, w = screen.getmaxyx()
    if h < 1 or w < 2:
        return
    n = len(rows)
    index = min(max(index, 0), n - 1) if n else 0
    fields = [row_fields(row) for row in rows]
    footer_y = h - 1
    status_y = h - 2 if h >= 3 else None
    content_end = footer_y if status_y is None else status_y

    title = (f" Rex Board  {n} task{'' if n == 1 else 's'}  |  {'Project' if local else 'All'}"
             + ("  |  History" if history else ""))
    if n and w >= 64:
        teams = len({(row["project"], row["team"]) for row in rows if isinstance(row, dict) and "project" in row and "team" in row})
        title += f"  |  {teams} team{'' if teams == 1 else 's'}"
        pending = sum(r["STATE"] == "reported" for r in fields)
        if pending:
            title += f"  |  {pending} awaiting review"
    pos = f" {index + 1}/{n} " if n and w >= 16 else ""
    put(screen, 0, 0, clip(title, w - width(pos) - 2) if pos else title, curses.A_BOLD)
    if pos:
        put(screen, 0, w - width(pos) - 1, pos, curses.A_BOLD)

    region = max(0, content_end - 2)
    detail = detail_lines(rows[index], fields[index], details, history, max(1, w - 2)) if n else []
    pane = []
    if detail and region >= 3:
        room = region - 2
        cap = room if details else 3 if history else 2
        pages = (len(detail) + cap - 1) // cap
        page = min(page, pages - 1)
        pane = detail[page * cap:page * cap + min(cap, room)]
        if details and pages > 1 and not message:
            message = f"Details {page + 1}/{pages}   PgUp/PgDn"
    visible = max(0, region - (len(pane) + 1 if pane else 0))
    start = min(max(0, index - visible // 2), max(0, n - visible)) if n > visible > 0 else 0
    shown = fields[start:start + visible]

    cols = layout(fields, max(0, w - 2))
    if content_end > 1:
        put(screen, 1, 0, "  " + " ".join(fit(key, wd) for key, wd in cols), curses.A_BOLD)
    y = 2
    for offset, f in enumerate(shown):
        idx = start + offset
        line = ("> " if idx == index else "  ") + " ".join(fit(f[key], wd) for key, wd in cols)
        put(screen, y, 0, fit(line, w), curses.A_REVERSE if idx == index else 0)
        y += 1
    if not n and region:
        put(screen, 2, 0, "  No tickets.", curses.A_DIM)
    if pane and y < content_end:
        put(screen, y, 0, "-" * max(0, w - 1), curses.A_DIM)
        y += 1
        for line in pane:
            if y >= content_end:
                break
            put(screen, y, 0, " " + line, 0 if details else curses.A_DIM)
            y += 1
    if status_y is not None:
        if message:
            put(screen, status_y, 0, " " + clean(message), curses.A_BOLD)
        elif shown:
            put(screen, status_y, 0, f" Showing {start + 1}-{start + len(shown)} of {n}", curses.A_DIM)
    legend = next((t for t in KEYS if width(t) <= w - 1), KEYS[-1])
    put(screen, footer_y, 0, fit(legend, max(0, w - 1)), curses.A_REVERSE)
    return page


def plain(rows):
    """Render all rows as plain text in one pass, without curses."""
    rows = list(rows or [])
    fields = [row_fields(row) for row in rows]
    cols = list(COLUMNS)
    widths = {key: min(pref, max([width(key)] + [width(f[key]) for f in fields]))
              for key, (_, pref, _) in COLUMNS.items()}
    lines = [f"Rex Board  {len(rows)} task{'' if len(rows) == 1 else 's'}",
             "  " + " ".join(fit(key, widths[key]) for key in cols)]
    lines += ["  " + " ".join(fit(f[key], widths[key]) for key in cols).rstrip() for f in fields]
    if not rows:
        lines.append("  No tickets.")
    return "\n".join(lines) + "\n"
