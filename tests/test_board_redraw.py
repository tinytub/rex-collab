import curses
from pathlib import Path
import sys
import unittest

TESTS = Path(__file__).resolve().parent
sys.path[:0] = [str(TESTS), str(TESTS.parent / "scripts")]
if __package__:
    from .test_board_ui import FakeScreen, make_row
else:
    from test_board_ui import FakeScreen, make_row
from board_sidebar import Sidebar
del sys.path[:2]


class SidebarRedrawTests(unittest.TestCase):
    def setUp(self):
        self.view = Sidebar()
        self.runs = {"a": dict(title="侧栏", phase="done", summary="已完成")}
        self.static_rows = [
            make_row(task="A", role="first", run_id="a", created=100, state="accepted",
                     closed_at=111, evidence="已核对"),
            make_row(task="B", role="second", run_id="a", created=110, state="reported",
                     reported_at=116, live="done", result="待确认"),
            make_row(task="C", role="third", run_id="a", created=115, state="submitted",
                     target="closed", live="-"),
        ]

    def _draw(self, rows, runs=None, history=False, local=False, message="", now=120.0, size=(16, 40)):
        runs = self.runs if runs is None else runs
        screen = FakeScreen(*size)
        self.assertTrue(self.view.needs_draw(rows, runs, history, local, message, now, size))
        self.view.draw(screen, rows, runs, history, local, message, now)
        self.assertEqual(screen.violations, [])
        return screen

    def test_static_idle_frames_skip_with_copied_rows_and_advancing_time(self):
        self._draw(self.static_rows, now=120.0)
        for delta in (0.0, 0.15, 5.0, 300.0):
            copied = [dict(r) for r in self.static_rows]
            self.assertFalse(
                self.view.needs_draw(copied, self.runs, False, False, "", 120.0 + delta, (16, 40))
            )

        # Empty and planning-only states also stay idle across time.
        self.view = Sidebar()
        planning_runs = {"p": dict(title="调研", phase="planning", project="/p")}
        self._draw([], runs={}, now=10.0)
        self.assertFalse(self.view.needs_draw([], {}, False, False, "", 99.0, (16, 40)))
        self._draw([], runs=planning_runs, now=10.0)
        self.assertFalse(self.view.needs_draw([], planning_runs, False, False, "", 99.0, (16, 40)))

    def test_spinner_animation_updates_every_150ms_even_when_narrow(self):
        rows = [make_row(task="A", role="worker", run_id="a", created=100,
                           state="acknowledged", live="working")]
        runs = {"a": dict(title="侧栏", phase="working")}
        self._draw(rows, runs=runs, now=150.02, size=(16, 15))
        # Same 0.15s spinner bucket and hidden duration (<16 cols) -> skip.
        self.assertFalse(self.view.needs_draw([dict(rows[0])], runs, False, False, "", 150.10, (16, 15)))
        # Next 0.15s spinner bucket -> redraw even though duration is hidden.
        self.assertTrue(self.view.needs_draw([dict(rows[0])], runs, False, False, "", 150.16, (16, 15)))

    def test_elapsed_timer_cadence_without_spinner(self):
        rows = [make_row(task="A", role="worker", run_id="a", created=100,
                           state="submitted", live="-")]
        runs = {"a": dict(title="侧栏", phase="working")}
        # < 60s updates at 0.1s resolution.
        self._draw(rows, runs=runs, now=110.02, size=(16, 40))
        self.assertFalse(self.view.needs_draw(rows, runs, False, False, "", 110.04, (16, 40)))
        self.assertTrue(self.view.needs_draw(rows, runs, False, False, "", 110.10, (16, 40)))

        # >= 60s skips sub-second ticks and updates on second boundary.
        self._draw(rows, runs=runs, now=180.10, size=(16, 40))
        self.assertFalse(self.view.needs_draw(rows, runs, False, False, "", 180.90, (16, 40)))
        self.assertTrue(self.view.needs_draw(rows, runs, False, False, "", 181.00, (16, 40)))

        # Narrow sidebar (<16 cols) hides duration, so non-spinning rows skip time-only redraws.
        self._draw(rows, runs=runs, now=110.0, size=(16, 15))
        self.assertFalse(self.view.needs_draw(rows, runs, False, False, "", 181.0, (16, 15)))

    def test_details_mode_skips_time_redraws_and_pages_immediately(self):
        rows = [make_row(task="A", role="worker", run_id="a", created=100,
                           state="acknowledged", live="working", evidence="line\n" * 30)]
        runs = {"a": dict(title="侧栏", phase="working")}
        self._draw(rows, runs=runs, now=120.0, size=(10, 40))
        self.assertTrue(self.view.key(ord(" ")))
        self._draw(rows, runs=runs, now=120.0, size=(10, 40))
        self.assertFalse(self.view.needs_draw(rows, runs, False, False, "", 125.0, (10, 40)))
        self.assertTrue(self.view.key(curses.KEY_NPAGE))
        self.assertTrue(self.view.needs_draw(rows, runs, False, False, "", 125.0, (10, 40)))
        self._draw(rows, runs=runs, now=125.0, size=(10, 40))
        self.assertFalse(self.view.needs_draw(rows, runs, False, False, "", 130.0, (10, 40)))

    def test_data_state_keys_and_size_mark_dirty_immediately(self):
        rows = [dict(r) for r in self.static_rows]
        runs = {"a": dict(self.runs["a"])}
        self._draw(rows, runs=runs, now=120.0, size=(16, 40))

        # Unhandled key does not mark dirty; handled key (even at list boundary) marks dirty.
        self.assertFalse(self.view.key(ord("z")))
        self.assertFalse(self.view.needs_draw(rows, runs, False, False, "", 120.0, (16, 40)))
        self.assertTrue(self.view.key(curses.KEY_DOWN))
        self.assertTrue(self.view.needs_draw(rows, runs, False, False, "", 120.0, (16, 40)))
        self._draw(rows, runs=runs, now=120.0, size=(16, 40))

        # In-place mutation of rows or runs triggers redraw.
        rows[0]["evidence"] = "updated"
        self.assertTrue(self.view.needs_draw(rows, runs, False, False, "", 120.0, (16, 40)))
        self._draw(rows, runs=runs, now=120.0, size=(16, 40))

        runs["a"]["title"] = "新标题"
        self.assertTrue(self.view.needs_draw(rows, runs, False, False, "", 120.0, (16, 40)))
        self._draw(rows, runs=runs, now=120.0, size=(16, 40))

        # Flags, message, current_member, size, and direct state edits trigger redraw.
        for args in [
            (rows, runs, True, False, "", 120.0, (16, 40)),
            (rows, runs, False, True, "", 120.0, (16, 40)),
            (rows, runs, False, False, "已中断", 120.0, (16, 40)),
            (rows, runs, False, False, "", 120.0, (16, 39)),
        ]:
            self.assertTrue(self.view.needs_draw(*args))

        self.view.current_member = "block:changed"
        self.assertTrue(self.view.needs_draw(rows, runs, False, False, "", 120.0, (16, 40)))
        self._draw(rows, runs=runs, now=120.0, size=(16, 40))

        self.view.selected = "A"
        self.assertTrue(self.view.needs_draw(rows, runs, False, False, "", 120.0, (16, 40)))
        self._draw(rows, runs=runs, now=120.0, size=(16, 40))

        # Tiny terminal early-return settles cleanly without looping redraws.
        self._draw(rows, runs=runs, now=120.0, size=(0, 0))
        self.assertFalse(self.view.needs_draw(rows, runs, False, False, "", 120.0, (0, 0)))

    def test_needs_draw_stays_true_until_draw_completes(self):
        rows = [dict(r) for r in self.static_rows]
        self.assertTrue(self.view.needs_draw(rows, self.runs, False, False, "", 120.0, (16, 40)))
        self.assertTrue(self.view.needs_draw(rows, self.runs, False, False, "", 120.0, (16, 40)))
        self._draw(rows, now=120.0)
        self.assertFalse(self.view.needs_draw(rows, self.runs, False, False, "", 120.0, (16, 40)))
