import curses
import sys
import unicodedata
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import board_ui
sys.path.pop(0)


def disp_width(text):
    total = 0
    for ch in text:
        if unicodedata.combining(ch):
            continue
        total += 2 if unicodedata.east_asian_width(ch) in "WF" else 1
    return total


class FakeScreen:
    """Minimal curses window recording cells and flagging out-of-bounds writes."""

    def __init__(self, height=24, width=100):
        self.height, self.width = height, width
        self.cells = {}
        self.violations = []

    def getmaxyx(self):
        return self.height, self.width

    def addstr(self, y, x, text, attr=0):
        end = x + disp_width(text)
        if (y < 0 or y >= self.height or x < 0 or x >= self.width
                or end > self.width or (y == self.height - 1 and end >= self.width)):
            self.violations.append((y, x, text))
            raise curses.error("out of bounds")
        pos = x
        for ch in text:
            cw = 0 if unicodedata.combining(ch) else (2 if unicodedata.east_asian_width(ch) in "WF" else 1)
            if cw == 0:
                prev, pattr = self.cells.get((y, pos - 1), ("", attr))
                self.cells[(y, pos - 1)] = (prev + ch, pattr)
                continue
            self.cells[(y, pos)] = (ch, attr)
            if cw == 2:
                self.cells[(y, pos + 1)] = ("", attr)
            pos += cw

    def line(self, y):
        return "".join(self.cells.get((y, x), (" ", 0))[0] for x in range(self.width)).rstrip()

    def lines(self):
        return [self.line(y) for y in range(self.height)]

    def attr_at(self, y, x):
        cell = self.cells.get((y, x))
        return None if cell is None else cell[1]


def make_row(**overrides):
    data = {
        "task": "R12345678",
        "team": "board",
        "role": "board-ui",
        "project": "/work/rex-collab",
        "cli": "omp",
        "member": "block:22222222-2222-2222-2222-222222222222",
        "session": "session:11111111-1111-1111-1111-111111111111",
        "state": "running",
        "created": "2026-12-24T10:00:00",
        "scope": "Implement terminal ticket viewer",
        "check": "python3 -B -m unittest discover -s tests -p 'test_board_ui.py'",
        "writes": ["scripts/board_ui.py", "tests/test_board_ui.py"],
        "live": "ACK",
    }
    data.update(overrides)
    return data


def make_rows(count):
    return [make_row(task=f"R{i:08d}", live=f"step {i}", scope=f"Scope {i}") for i in range(count)]


class BoardUiTestCase(unittest.TestCase):
    def render(self, rows, index=0, details=False, history=False, local=False,
               message="", height=24, width=100):
        screen = FakeScreen(height, width)
        board_ui.draw(screen, rows, index, details, history, local, message)
        self.assertEqual(screen.violations, [])
        return screen

    def visible_text(self, screen):
        return "\n".join(screen.lines())


class PlainTests(BoardUiTestCase):
    def test_plain_lists_header_and_rows(self):
        rows = [
            make_row(scope="渲染中文界面", role="界面开发", task="R1"),
            make_row(task="R2", cli="claude", member="/root/model-7",
                     project="/work/other/", live="", state="queued", writes=[]),
        ]
        text = board_ui.plain(rows)
        lines = text.splitlines()
        self.assertEqual(lines[0], "Rex Board  2 tasks")
        for header in ("TASK", "STATE", "LIVE", "PROJECT", "TEAM", "AGENT", "ROLE", "STEP", "SCOPE"):
            self.assertIn(header, lines[1])
        self.assertIn("R1", lines[2])
        self.assertIn("渲染中文界面", lines[2])
        self.assertIn("界面开发", lines[2])
        self.assertIn("omp:22222222", lines[2])
        self.assertIn("ACK", lines[2])
        self.assertIn("claude:model-7", lines[3])
        self.assertIn("queued", lines[3])
        self.assertIn("other", lines[3])
        self.assertNotIn("ACK", lines[3])

    def test_plain_filters_control_characters(self):
        row = make_row(task="R1\x1b[2J", scope="line1\nline2\tend", team="t\u200bteam")
        text = board_ui.plain([row])
        self.assertNotIn("\x1b", text)
        self.assertNotIn("\t", text)
        self.assertNotIn("\u200b", text)
        self.assertIn("line1 line2 end", text)

    def test_plain_empty(self):
        self.assertEqual(board_ui.plain([]),
                         "Rex Board  0 tasks\n  TASK STATE LIVE PROJECT TEAM AGENT ROLE STEP SCOPE\n  No tickets.\n")


class DrawTests(BoardUiTestCase):
    def test_frame_layout_and_selection(self):
        rows = [make_row(task="R1"), make_row(task="R2", role="controller"), make_row(task="R3")]
        screen = self.render(rows, index=1, width=110)
        self.assertIn("3 tasks", screen.line(0))
        self.assertIn("2/3", screen.line(0))
        for header in ("TASK", "STATE", "LIVE", "PROJECT", "TEAM", "AGENT", "ROLE", "STEP", "SCOPE"):
            self.assertIn(header, screen.line(1))
        self.assertEqual(screen.line(2).split()[0], "R1")
        self.assertTrue(screen.line(3).startswith("> R2"))
        self.assertEqual(screen.line(4).split()[0], "R3")
        self.assertEqual(screen.attr_at(3, 0), curses.A_REVERSE)
        self.assertNotEqual(screen.attr_at(2, 0), curses.A_REVERSE)
        self.assertIn("rex-collab", screen.line(2))
        self.assertIn("omp:22222222", screen.line(2))
        self.assertIn("board-ui", screen.line(2))
        self.assertIn("ACK", screen.line(2))
        footer = screen.line(screen.height - 1)
        for label in ("Up/Down Select", "Enter Focus", "Space Details",
                      "Tab Project/All", "H History", "R Refresh", "Q Quit"):
            self.assertIn(label, footer)
        self.assertEqual(screen.attr_at(screen.height - 1, 0), curses.A_REVERSE)

    def test_ticket_and_live_status_are_independent(self):
        rows = [make_row(task="R1", state="reported", live="done"), make_row(task="R2", live="", state="queued")]
        screen = self.render(rows, width=100)
        self.assertIn("done", screen.line(2))
        self.assertIn("reported", screen.line(2))
        self.assertIn("queued", screen.line(3))

    def test_collapsed_details_show_check_and_writes(self):
        screen = self.render([make_row()], width=100)
        text = self.visible_text(screen)
        self.assertIn("R12345678 | Check: python3 -B -m unittest", text)
        self.assertIn("Writes: scripts/board_ui.py, tests/test_board_ui.py", text)
        self.assertNotIn("Project:", text)

    def test_expanded_details_include_optional_fields(self):
        row = make_row(baseline="dc0e5ed", note="Waiting on review", evidence="all green")
        screen = self.render([row], details=True, width=110, height=32)
        text = self.visible_text(screen)
        for expected in ("Ticket: R12345678", "State: running", "Live: ACK", "Step: -", "Scope: Implement terminal ticket viewer",
                         "Check: python3 -B -m unittest", "Writes: scripts/board_ui.py",
                         "Project: /work/rex-collab", "Team: board | Role: board-ui",
                         "Agent: omp | Member: block:22222222", "Baseline: dc0e5ed", "Note: Waiting on review"):
            self.assertIn(expected, text)
        self.assertNotIn("Created:", text)
        self.assertNotIn("Session:", text)
        self.assertNotIn("Evidence:", text)

    def test_history_toggle_adds_metadata_and_badge(self):
        row = make_row(evidence="verified by tests")
        collapsed = self.render([row], history=True, width=110, height=24)
        self.assertIn("History", collapsed.line(0))
        self.assertIn("Created: 2026-12-24T10:00:00", self.visible_text(collapsed))
        self.assertIn("Session: session:11111111", self.visible_text(collapsed))
        expanded = self.render([row], details=True, history=True, width=110, height=32)
        text = self.visible_text(expanded)
        self.assertIn("Created: 2026-12-24T10:00:00 | Session: session:11111111", text)
        self.assertIn("Evidence: verified by tests", text)

    def test_scope_badge_reflects_local_filter(self):
        all_rows = self.render([make_row()], local=False)
        local_rows = self.render([make_row()], local=True)
        self.assertIn("|  All", all_rows.line(0))
        self.assertIn("|  Project", local_rows.line(0))
        self.assertNotIn("History", local_rows.line(0))

    def test_empty_and_out_of_range_index(self):
        empty = self.render([], index=5)
        self.assertIn("0 tasks", empty.line(0))
        self.assertIn("No tickets.", self.visible_text(empty))
        rows = [make_row(task="R1"), make_row(task="R2")]
        low = self.render(rows, index=-4)
        self.assertTrue(low.line(2).startswith("> R1"))
        high = self.render(rows, index=99)
        self.assertTrue(high.line(3).startswith("> R2"))
        self.assertIn("2/2", high.line(0))

    def test_scrolling_keeps_selection_visible(self):
        rows = make_rows(30)
        top = self.render(rows, index=0, height=14, width=100)
        self.assertIn("R00000000", top.line(2))
        self.assertIn("R00000006", top.line(8))
        self.assertNotIn("R00000007", self.visible_text(top))
        middle = self.render(rows, index=15, height=14, width=100)
        self.assertIn("16/30", middle.line(0))
        self.assertIn("R00000015", middle.line(5))
        self.assertTrue(middle.line(5).startswith("> "))
        self.assertEqual(middle.attr_at(5, 0), curses.A_REVERSE)
        self.assertNotIn("R00000000", self.visible_text(middle))
        self.assertIn("Showing 13-19 of 30", self.visible_text(middle))
        bottom = self.render(rows, index=29, height=14, width=100)
        self.assertIn("30/30", bottom.line(0))
        self.assertTrue(bottom.line(8).startswith("> R00000029"))

    def test_navigation_moves_highlight_between_frames(self):
        rows = [make_row(task="R1"), make_row(task="R2"), make_row(task="R3")]
        first = self.render(rows, index=0)
        second = self.render(rows, index=1)
        self.assertTrue(first.line(2).startswith("> R1"))
        self.assertTrue(second.line(3).startswith("> R2"))
        self.assertFalse(second.line(2).startswith(">"))
        self.assertIn("1/3", first.line(0))
        self.assertIn("2/3", second.line(0))

    def test_message_line_replaces_status_and_filters_controls(self):
        screen = self.render(make_rows(3), message="\x1b[31mrefresh failed\x07", width=80)
        status = screen.line(screen.height - 2)
        self.assertIn("refresh failed", status)
        self.assertNotIn("\x1b", status)
        self.assertNotIn("\x07", status)
        no_message = self.render(make_rows(3), width=80)
        self.assertIn("Showing 1-3 of 3", no_message.line(no_message.height - 2))

    def test_narrow_widths_clip_without_overflow(self):
        row = make_row(scope="实现中文终端票查看器并适配窄屏显示", role="界面开发中文角色", team="团队名称")
        for width in (100, 70, 50, 40, 30, 24, 16):
            screen = self.render([row, make_row(task="R2")], details=True, history=True,
                                 height=16, width=width, message="错误 " * 30)
            for y in range(screen.height):
                self.assertLessEqual(disp_width(screen.line(y)), min(width, 100))
            self.assertNotIn("\x1b", self.visible_text(screen))
            self.assertTrue(any("R12345678" in screen.line(y) for y in range(screen.height)))

    def test_wide_and_control_characters_in_cells(self):
        self.assertEqual(board_ui.clean("a\nb\tc\u200bd\x1b[2J"), "a b cd[2J")
        self.assertEqual(board_ui.clean("角\u200b色"), "角色")
        row = make_row(task="票号\tR1", scope="测试" * 30, role="角\u200b色", team="a\nb")
        for width in (90, 36, 20):
            screen = self.render([row], width=width, details=True, height=20)
            text = self.visible_text(screen)
            self.assertNotIn("\x1b", text)
            self.assertNotIn("\u200b", text)
            self.assertNotIn("\t", text)
            self.assertIn("票号 R1", text)
            self.assertLessEqual(max(disp_width(line) for line in screen.lines()), width)

    def test_long_details_are_reachable(self):
        screen = FakeScreen(14, 70)
        row = make_row(scope="核对" * 400, note="Checkpoint")
        board_ui.draw(screen, [row], 0, True, False, False, "", 999)
        self.assertIn("Checkpoint", self.visible_text(screen))
        self.assertIn("PgUp/PgDn", self.visible_text(screen))

    def test_bad_timestamp_cannot_break_the_frame(self):
        screen = self.render([make_row(created=10**100)], history=True)
        self.assertIn("Created: unknown", self.visible_text(screen))

    def test_tiny_screen_does_not_raise(self):
        rows = [make_row(scope="中文 scope")]
        for height, width in ((1, 1), (1, 20), (2, 10), (3, 20), (4, 30), (5, 40), (6, 2)):
            self.render(rows, details=True, history=True, message="note", height=height, width=width)
            self.render([], height=height, width=width)

    def test_minimal_row_and_non_dict_rows(self):
        screen = self.render([{"task": "R1"}, {}, "bad"], index=1, width=90)
        self.assertIn("3 tasks", screen.line(0))
        self.assertTrue(screen.line(3).startswith("> -"))
        screen = self.render([{"task": "R1"}], details=True, width=90, height=24)
        self.assertIn("none (read-only)", self.visible_text(screen))


if __name__ == "__main__":
    unittest.main()
