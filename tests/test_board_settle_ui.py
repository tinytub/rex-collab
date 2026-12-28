import curses
import unittest
from unittest.mock import patch

from scripts import board_settle_ui


if __package__:
    from .test_board_ui import FakeScreen as BoardScreen
else:
    from test_board_ui import FakeScreen as BoardScreen


class FakeScreen(BoardScreen):
    def __init__(self, height=24, width=100, keys=()):
        super().__init__(height, width)
        self.keys = list(keys)
        self.timeouts = []
        self.events = []

    def erase(self):
        self.cells = {}
        self.events.append("erase")

    def refresh(self):
        self.events.append("refresh")

    def timeout(self, ms):
        self.timeouts.append(ms)

    def getch(self):
        self.events.append("getch")
        return self.keys.pop(0) if self.keys else -1

    def text(self):
        return "\n".join(self.line(y) for y in range(self.height))


ROW = {
    "task": "R12345678",
    "role": "settle-worker",
    "cli": "codex",
    "session": "session:11111111-1111-1111-1111-111111111111",
    "member": "block:22222222-2222-2222-2222-222222222222",
    "pid": 4242,
    "conversation_id": "0194f3e0-1234-7000-8000-000000000042",
    "generation": 3,
    "state": "reported",
}
EVIDENCE = "第一行原文：测试通过\nsecond line raw evidence"


class ConfirmTests(unittest.TestCase):
    def confirm(self, screen, row=ROW, evidence=EVIDENCE):
        with patch("curses.flushinp"):
            return board_settle_ui.confirm(screen, row, evidence)

    def test_preview_shows_identity_evidence_and_resolved_only_warning(self):
        screen = FakeScreen(30, 100, [ord("y")])
        self.assertTrue(self.confirm(screen))
        text = screen.text()
        self.assertEqual(screen.violations, [])
        for expected in ("R12345678", "settle-worker", "codex", ROW["session"], ROW["member"],
                         "4242", ROW["conversation_id"], "3", "第一行原文：测试通过",
                         "second line raw evidence", "原文", "resolved", "不验收",
                         "Y 确认", "N/Esc 取消"):
            self.assertIn(expected, text)

    def test_only_explicit_y_confirms_and_restores_timeout(self):
        for key in (ord("y"), ord("Y")):
            screen = FakeScreen(30, 100, [key])
            self.assertIs(self.confirm(screen), True)
            self.assertEqual(screen.timeouts, [30000, 150])
        for key in (ord("n"), ord("N"), 27, 10, -1):
            screen = FakeScreen(30, 100, [key])
            self.assertIs(self.confirm(screen), False)
            self.assertEqual(screen.timeouts, [30000, 150])

    def test_flushinp_runs_after_render_and_before_reading_key(self):
        screen = FakeScreen(30, 100, [ord("y")])
        calls = []
        with patch("curses.flushinp", side_effect=lambda: calls.append("flush")):
            board_settle_ui.confirm(screen, ROW, EVIDENCE)
        order = screen.events[:screen.events.index("getch")]
        self.assertEqual(order[-1], "refresh")
        self.assertEqual(calls, ["flush"])
        self.assertEqual(screen.timeouts, [30000, 150])

    def test_narrow_sidebar_scrolls_to_full_evidence(self):
        screen = FakeScreen(10, 30, [curses.KEY_DOWN] * 20 + [ord("y")])
        self.assertTrue(self.confirm(screen, evidence=" ".join(f"word{i}" for i in range(40))))
        text = screen.text()
        self.assertEqual(screen.violations, [])
        self.assertIn("只结清为 resolved", text)
        self.assertIn("不验收", text)
        self.assertIn("Y 确认 · N/Esc 取消", text)
        self.assertIn("↑↓", text)
        self.assertIn("word39", text)
        self.assertIn("R12345678", text)

    def test_scroll_up_and_resize_are_supported(self):
        screen = FakeScreen(10, 30, [curses.KEY_NPAGE, curses.KEY_UP, curses.KEY_PPAGE, ord("n")])
        self.assertIs(self.confirm(screen, evidence=" ".join(f"line{i}" for i in range(40))), False)
        self.assertEqual(screen.violations, [])
        self.assertEqual(screen.timeouts, [30000, 150])
        resized = FakeScreen(10, 30, [curses.KEY_RESIZE, ord("n")])
        self.assertIs(self.confirm(resized, evidence="evidence"), False)
        self.assertEqual(resized.violations, [])

    def test_control_characters_in_fields_and_evidence_are_filtered(self):
        row = dict(ROW, task="R1\x1b[2J", role="r\trole")
        screen = FakeScreen(30, 80, [ord("n")])
        self.assertIs(self.confirm(screen, row=row, evidence="a\x1b[31m\nb\u200bc"), False)
        text = screen.text()
        self.assertNotIn("\x1b", text)
        self.assertNotIn("\t", text)
        self.assertNotIn("\u200b", text)
        self.assertIn("a[31m", text)

    def test_tiny_screen_and_missing_fields_do_not_raise(self):
        for height, width in ((1, 1), (1, 20), (2, 10), (3, 20), (4, 30)):
            screen = FakeScreen(height, width, [ord("y")])
            self.assertIs(self.confirm(screen, row={}, evidence=""), False)
            self.assertEqual(screen.violations, [])


if __name__ == "__main__":
    unittest.main()
