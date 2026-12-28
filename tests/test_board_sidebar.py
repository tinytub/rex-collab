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


class SidebarTests(unittest.TestCase):
    def setUp(self):
        self.view = Sidebar()
        self.runs = {"a": dict(title="侧栏", phase="working"),
                     "b": dict(title="交付", phase="review")}
        self.rows = [
            make_row(task="A", role="first", run_id="a", created=100, state="accepted",
                     closed_at=111, result="draft", evidence="已核对\r\nextra evidence"),
            make_row(task="B", role="second", run_id="b", created=110, state="reported",
                     reported_at=116, live="done", result="等待确认"),
            make_row(task="C", role="third", run_id="a", created=120, scope="任务树",
                     state="acknowledged", live="working",
                     events=[dict(step=1, kind="step", text="previous"),
                             dict(step=2, kind="step", text="最新进展")]),
        ]

    def frame(self, width=40, height=16, now=124, message="", history=False, local=False):
        self.screen = FakeScreen(height, width)
        self.view.draw(self.screen, self.rows, self.runs, history, local, message, now)
        self.assertEqual(self.screen.violations, [])
        return "\n".join(self.screen.lines())

    def test_groups_show_latest_step_and_separate_review_from_acceptance(self):
        self.view.green, self.view.yellow, self.view.active = 256, 512, 768
        for width in (32, 40, 48):
            body = self.frame(width)
            self.assertEqual(self.view.selected, "C")
            self.assertEqual(self.view.order, ["A", "C", "B"])
            for text in ("侧栏", "交付", "任务树", "最新进展", "accepted  已核对",
                         "review  等待确认", "11.0s", "6.0s", "4.0s", "Space", "Enter", "Esc", "Q"):
                self.assertIn(text, body)
            for text in ("previous", "draft", "extra evidence"):
                self.assertNotIn(text, body)
            for role, color in (("first", 256), ("second", 512), ("third", 768)):
                y = next(i for i, line in enumerate(self.screen.lines()) if role in line)
                self.assertEqual(self.screen.attr_at(y, 2) & curses.A_COLOR, color)
        self.assertIn("1m10s", self.frame(now=190))
        self.view.key(curses.KEY_LEFT)
        self.assertNotIn("最新进展", self.frame())
        self.view.key(curses.KEY_RIGHT)
        self.assertIn("最新进展", self.frame())

    def test_scroll_details_and_filter_keep_the_correct_ticket(self):
        self.frame(height=5)
        self.view.key(curses.KEY_DOWN)
        self.rows.reverse()
        body = self.frame(height=5)
        self.assertEqual(self.view.selected, "B")
        for text in ("交付", "second", "等待确认"):
            self.assertIn(text, body)
        self.view.key(curses.KEY_UP)
        self.assertIn("侧栏", self.frame(height=5))
        self.view.key(curses.KEY_UP)
        self.view.key(ord(" "))
        self.assertIn("Ticket: A", self.frame(height=5))
        for _ in range(30):
            self.view.key(curses.KEY_NPAGE)
        self.assertIn("extra evidence", self.frame(height=5))
        self.rows.pop()
        self.frame()
        self.assertEqual(self.view.selected, "C")
        self.assertFalse(self.view.details)
        self.rows.clear()
        self.assertIn("No tickets", self.frame())
        self.assertIsNone(self.view.selected)
        self.assertFalse(self.view.key(ord(" ")))

    def test_new_group_cannot_steal_selection_after_details_or_fold(self):
        for key in (ord(" "), curses.KEY_LEFT, curses.KEY_RIGHT):
            with self.subTest(key=key):
                self.view = Sidebar()
                self.rows = [make_row(task="A", run_id="a")]
                self.frame()
                self.view.key(key)
                self.rows.insert(0, make_row(task="B", run_id="b"))
                self.frame()
                if self.view.details:
                    self.view.key(ord(" "))  # Esc delegates to the same action.
                self.frame()
                self.assertEqual(self.view.selected, "A")
                self.rows.pop()
                self.frame()
                self.assertEqual(self.view.selected, "B")

    def test_review_overrides_stale_phase_and_shows_missing_summary(self):
        self.rows = self.rows[::2]
        self.rows[1].update(state="reported", reported_at=124)
        text = self.frame()
        self.assertIn("1/2 待验收", text)
        self.assertIn("已回报，待验收", text)
        self.assertNotIn("working", text)
        self.assertNotIn("1/2 accepted", text)

    def test_current_pane_is_independent_of_cursor_and_old_groups_unfold(self):
        self.runs["a"]["started_at"] = 100
        self.runs["b"]["started_at"] = 90
        self.rows[1]["member"] = "other"
        self.view.current_member = self.rows[2]["member"]
        text = self.frame()
        self.assertIn("◉ third", text)
        self.assertNotIn("◉ first", text)
        self.assertIn("▸ 交付", text)
        self.assertNotIn("second", text)
        self.view.key(curses.KEY_DOWN)
        text = self.frame()
        self.assertEqual(self.view.selected, "B")
        self.assertIn("second", text)
        self.assertIn("◉ third", text)
        self.view.key(curses.KEY_UP)
        self.assertNotIn("second", self.frame())
        for state in ("blocked", "acknowledged"):
            self.rows[1].update(state=state, live="-")
            self.assertIn("second", self.frame())
        self.rows[1].update(state="accepted")
        self.assertNotIn("second", self.frame(history=True))
        self.view.current_member = "other"
        self.assertIn("◉ second", self.frame(history=True))
        self.assertEqual(self.view.selected, "C")

    def test_legacy_groups_and_live_hints(self):
        self.rows = [make_row(task=str(i), project=project, team=team, live=live, step=8, note="saved")
                     for i, (project, team, live) in enumerate([
                         ("/a/app", "one", "done"), ("/b/app", "one", "blocked"),
                         ("/b/app", "two", "offline")])]
        body = self.frame()
        for text in ("/a/app · one", "/b/app · one", "/b/app · two",
                     "checking receipt", "waiting for input", "offline", "saved"):
            self.assertIn(text, body)
        self.assertNotIn("✓", body)

    def test_unsampled_ack_is_not_execution_or_completion_evidence(self):
        self.rows = [dict(self.rows[2], live="-", events=[], note="已核对 DONE，自动回执未通过"),
                     dict(self.rows[2], task="D", live="-", events=[])]
        body = self.frame(now=161000)
        self.assertIn("2/2 待核实", body)
        self.assertIn("已核对 DONE", body)
        self.assertIn("已接收", body)
        for text in ("运行中", "已结清", "2681m"):
            self.assertNotIn(text, body)

    def test_old_working_run_with_only_waiting_or_reported_tickets_is_not_running(self):
        self.runs = {"old": dict(title="旧运行", phase="working", started_at=90)}
        self.rows = [
            make_row(task="O1", role="one", run_id="old", created=100, state="acknowledged",
                     live="done", events=[dict(step=1, kind="step", text="旧进展")]),
            make_row(task="O2", role="two", run_id="old", created=101, state="acknowledged",
                     live="offline"),
        ]
        body = self.frame()
        for text in ("旧运行", "待核实", "checking receipt", "offline", "旧进展"):
            self.assertIn(text, body)
        for text in ("运行中", "已结清"):
            self.assertNotIn(text, body)
        self.rows[1].update(state="reported", reported_at=112, result="等待确认")
        body = self.frame()
        self.assertIn("待验收", body)
        self.assertNotIn("运行中", body)
        self.assertNotIn("已结清", body)
        for row in self.rows:
            row.update(state="submitted", live="done", result="")
        body = self.frame()
        self.assertIn("已派发", body)
        self.assertIn("旧进展", body)
        self.assertNotIn("运行中", body)
        self.assertNotIn("已结清", body)
        self.rows[0].update(state="acknowledged", live="working")
        body = self.frame()
        self.assertIn("运行中", body)
        self.assertNotIn("待核实", body)
        self.assertIn("旧进展", body)

    def test_planning_and_submission_do_not_imply_running(self):
        self.runs["c"] = dict(title="调研", phase="planning", project="/other")
        self.assertIn("调研 · planning", self.frame())
        self.rows = []
        self.runs["a"].update(phase="planning", project="/other")
        self.assertIn("侧栏 · planning", self.frame())
        self.assertIsNone(self.view.selected)
        self.assertIn("No tickets", self.frame(local=True))
        self.rows.append(make_row(state="submitted", run_id="a", live="-", created=122))
        body = self.frame()
        self.assertIn("submitted", body)
        self.assertNotIn("running", body)

    def test_retry_recovery_and_completed_summary(self):
        self.rows = self.rows[2:]
        row = self.rows[0]
        self.runs["a"].update(phase="done", summary="已完成")
        row["events"].append(dict(step=3, kind="retrying", text="timeout"))
        body = self.frame()
        self.assertIn("retrying  timeout", body)
        self.assertNotIn("已完成", body)
        row["events"].append(dict(step=4, kind="recovered", text="online"))
        self.assertIn("recovered  online", self.frame())
        row.update(state="resolved", evidence="superseded", closed_at=125)
        body = self.frame(now=145)
        self.assertIn("resolved  superseded", body)
        self.assertIn("Answer  已完成", body)
        self.assertNotIn("accepted", body)
        self.assertNotIn("online", body)
        self.view.key(curses.KEY_RIGHT)
        self.assertIn("online", self.frame())

    def test_closed_targets_fold_in_history_with_original_totals(self):
        self.runs["a"]["started_at"] = 100
        self.runs["b"]["started_at"] = 90
        self.rows[0].update(state="reported", reported_at=116, result="旧结果", target="closed",
                            group_total=3, live="-")
        self.rows[2].update(state="submitted", target="closed", group_total=3, live="-")
        self.rows[1].update(state="acknowledged", live="working")
        body = self.frame(history=True)
        for text in ("▸ 侧栏", "1/3 已中断", "运行中"):
            self.assertIn(text, body)
        for text in ("first", "third", "待验收", "review  旧结果"):
            self.assertNotIn(text, body)
        self.view.key(curses.KEY_UP)
        body = self.frame(history=True)
        for text in ("▾ 侧栏", "1/3 已中断", "已关闭  旧结果", "已中断", "second"):
            self.assertIn(text, body)
        self.assertNotIn("待验收", body)
        self.assertNotIn("review  旧结果", body)
        header = next(line for line in self.screen.lines() if "侧栏" in line)
        self.assertNotIn("运行中", header)
        for caption in ("已关闭  旧结果", "已中断"):
            line = next(line for line in self.screen.lines() if caption in line)
            self.assertFalse(any(ch in line for ch in "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"))
        self.view.key(ord(" "))
        self.assertIn("Target: closed · 已中断", self.frame(history=True))

    def test_unknown_sibling_does_not_imply_group_completion(self):
        self.rows = [self.rows[0], dict(self.rows[2], target="unknown")]
        body = self.frame()
        self.assertIn("1/2 状态未知", body)
        self.assertNotIn("已结清", body)

    def test_unknown_target_is_marked_and_keeps_hidden_denominator(self):
        self.rows = [make_row(task="U", role="solo", run_id="a", state="submitted",
                              live="working", target="unknown", group_total=2)]
        body = self.frame(history=True)
        for text in ("1/2 状态未知", "solo", "状态未知", "H"):
            self.assertIn(text, body)
        self.assertNotIn("运行中", body)
        self.assertNotIn("待验收", body)
        self.assertFalse(any(ch in body for ch in "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"))
        self.view.key(ord(" "))
        self.assertIn("Target: unknown · 状态未知", self.frame(history=True))

    def test_unicode_control_characters_and_tiny_windows(self):
        self.runs["a"]["title"] = "协作\x07\n标题"
        self.rows[2].update(role="中文\x1b成员", scope="范围" * 30)
        body = self.frame(message="异常\x1b\n提示")
        for text in ("协作 标题", "中文成员", "异常 提示"):
            self.assertIn(text, body)
        for width in (1, 2, 3, 8, 15, 24, 32, 40, 48):
            for height in (1, 2, 3, 4, 5, 12):
                self.frame(width, height)
                self.view.key(ord(" "))
                self.frame(width, height, history=True, local=True)
                self.view.key(ord(" "))
