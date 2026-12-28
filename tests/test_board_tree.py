import curses
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

TESTS = Path(__file__).resolve().parent
sys.path[:0] = [str(TESTS), str(TESTS.parent / "scripts")]
if __package__:
    from .test_board_ui import FakeScreen, make_row
else:
    from test_board_ui import FakeScreen, make_row
from board_tree import SPINNER, Tree, group_status, report_caption
del sys.path[:2]


def event(step, text, kind="step"):
    return dict(step=step, kind=kind, text=text, at=100 + step)


class TreeTests(unittest.TestCase):
    def setUp(self):
        self.tree = Tree()
        self.run = dict(title="检查电池续航", phase="working", started_at=100)
        self.runs = {"one": self.run}
        self.rows = [make_row(task=f"R{i}", role=f"agent-{i}", scope=f"检查范围{i}",
                              run_id="one", created=100 + i, events=[event(1, f"reading-{i}")])
                     for i in range(3)]

    def frame(self, now=104, height=24, width=100, message="", history=False, local=False):
        self.screen = FakeScreen(height, width)
        self.tree.draw(self.screen, self.rows, self.runs, history, local, message, now)
        self.assertEqual(self.screen.violations, [])
        return "\n".join(self.screen.lines())

    def location(self, text):
        return next(i for i, line in enumerate(self.screen.lines()) if text in line)

    def test_working_card_animates_in_place(self):
        body = self.frame()
        for text in ("检查电池续航", "working", "3 running", "╰─", "agent-0 · omp",
                     "检查范围0", "reading-0", "4.0s", "0/3 accepted", "Space", "Enter", "Q"):
            self.assertIn(text, body)
        self.assertEqual(self.tree.selected, "R0")
        y = self.location("agent-0")
        icon = self.screen.line(y).split("╰─ ")[1][0]
        self.frame(now=104.15)
        self.assertEqual(self.location("agent-0"), y)
        self.assertNotEqual(self.screen.line(y).split("╰─ ")[1][0], icon)
        self.run.update(phase="writing")
        self.assertIn("writing", self.frame())

    def test_planning_has_no_focus_target(self):
        self.rows = []
        self.run.update(project="/work/demo", phase="planning")
        self.assertIn("Planning tasks", self.frame())
        self.assertIsNone(self.tree.selected)

    def test_retry_is_red_until_recovered(self):
        with patch("curses.has_colors", return_value=True), patch("curses.use_default_colors"), \
                patch("curses.init_pair") as init, patch("curses.color_pair", side_effect=lambda i: i << 8):
            self.tree = Tree()
        red = next(call.args[0] << 8 for call in init.call_args_list if call.args[1] == curses.COLOR_RED)
        events = self.rows[0]["events"]
        events.append(event(2, "rate limited", "retrying"))
        self.assertIn("rate limited", self.frame())
        y = self.location("retrying")
        self.assertEqual(self.screen.attr_at(y, self.screen.line(y).index("retrying")) & red, red)
        events.append(event(3, "back online", "recovered"))
        self.assertIn("rate limited", self.frame())
        y = self.location("rate limited")
        self.assertEqual(self.screen.attr_at(y, self.screen.line(y).index("rate limited")), curses.A_DIM)
        y = self.location("back online")
        self.assertEqual(self.screen.attr_at(y, self.screen.line(y).index("back online")), curses.A_DIM)

    def test_clock_growth_does_not_reflow_steps(self):
        for width in (40, 46, 80):
            self.frame(width=width)
            position = self.location("reading-1")
            for now in (111, 161, 701):
                self.frame(now=now, width=width)
                self.assertEqual(self.location("reading-1"), position)

    def test_report_is_not_acceptance_and_evidence_wins(self):
        row = self.rows[0]
        row.update(state="reported", reported_at=103, result="provisional", live="done")
        body = self.frame()
        for text in ("reported", "awaiting review", "provisional", "2 running", "0/3 accepted"):
            self.assertIn(text, body)
        self.assertNotIn("✓", body)
        row.update(state="accepted", closed_at=104, evidence="verified")
        self.assertIn("reading-0", self.frame(104.5))
        body = self.frame(110)
        self.assertIn("✓  verified", body)
        self.assertIn("1/3 accepted", body)
        self.assertNotIn("provisional", body)
        self.assertNotIn("reading-0", body)
        self.assertIn("4.0s", self.screen.line(self.location("agent-0")))
        self.tree.key(curses.KEY_RIGHT)
        self.assertIn("reading-0", self.frame(120))
        self.tree.key(curses.KEY_DOWN)
        self.assertIn("reading-0", self.frame(130))

    def test_closed_summary_only_shows_first_evidence_line(self):
        self.rows[0].update(state="accepted", closed_at=104, evidence="verified\r\nprivate details")
        body = self.frame(110)
        self.assertIn("✓  verified", body)
        self.assertNotIn("private details", body)
        self.tree.key(ord(" "))
        self.assertIn("private details", self.frame(110))

    def test_telemetry_does_not_imply_a_report_or_running_worker(self):
        self.rows[0].update(state="acknowledged", live="blocked")
        self.rows[1].update(state="submitted", live="done")
        body = self.frame()
        self.assertIn("waiting for input", body)
        self.assertIn("checking receipt", body)
        self.assertIn("1 running", body)
        self.assertNotIn("✓", body)

    def test_old_working_run_only_waiting_or_reported_implies_no_running_worker(self):
        self.rows = [
            make_row(task="R0", role="agent-0", scope="范围0", run_id="one", created=100,
                     state="acknowledged", live="done", events=[event(1, "progress-0")]),
            make_row(task="R1", role="agent-1", scope="范围1", run_id="one", created=100,
                     state="acknowledged", live="offline", events=[event(1, "progress-1")]),
        ]
        body = self.frame()
        for text in ("paused", "checking receipt", "offline", "progress-0", "progress-1"):
            self.assertIn(text, body)
        for text in ("running", "working", "✓"):
            self.assertNotIn(text, body)
        for row in self.rows:
            row.update(state="reported", reported_at=103, result="待核实")
        body = self.frame()
        self.assertIn("review", body)
        self.assertIn("progress-0", body)
        self.assertNotIn("running", body)
        self.assertNotIn("✓", body)
        for row in self.rows:
            row.update(state="submitted", live="done", result="")
        body = self.frame()
        self.assertIn("paused", body)
        self.assertNotIn("running", body)
        self.rows[0].update(state="acknowledged", live="working")
        body = self.frame()
        self.assertIn("1 running", body)
        self.assertIn("progress-0", body)

    def test_done_run_includes_summary_and_separates_resolved(self):
        self.run.update(phase="done", finished_at=112, summary="两组续航达标")
        for row in self.rows:
            row.update(state="accepted", closed_at=108, evidence="pass")
        self.rows[1].update(state="resolved", evidence="superseded")
        body = self.frame(now=125)
        for text in ("✓ done", "Answer", "两组续航达标", "12.0s", "resolved", "2/3 accepted"):
            self.assertIn(text, body)
        self.assertNotIn("reading", body)
        self.rows[1].update(state="reported")
        body = self.frame(now=126)
        self.assertNotIn("✓ done", body)
        self.assertNotIn("Answer", body)

    def test_selection_and_screen_row_survive_sibling_changes(self):
        self.rows[0].update(state="accepted", closed_at=104, evidence="first")
        self.frame()
        self.tree.key(ord("j"))
        self.frame()
        y = self.location("agent-1")
        self.rows[1].update(state="accepted", closed_at=105, evidence="second")
        self.rows.reverse()
        body = self.frame(now=110)
        self.assertNotIn("reading-0", body)
        self.assertIn("reading-1", body)
        self.assertEqual(self.tree.selected, "R1")
        self.assertEqual(self.location("agent-1"), y)
        self.rows[-1].update(state="running", events=[event(i, "more") for i in range(3)])
        self.tree.key(curses.KEY_LEFT)
        self.assertNotIn("reading-1", self.frame(now=111))
        self.assertEqual(self.location("agent-1"), y)
        self.tree.key(ord("k"))
        self.assertEqual(self.tree.selected, "R0")

    def test_groups_navigate_without_merging_legacy_projects_or_teams(self):
        self.rows[1].update(run_id="two")
        self.runs["two"] = dict(title="第二组", phase="planning", started_at=90)
        self.rows += [make_row(task=f"L{i}", project=project, team=team, created=100,
                               scope=f"legacy-{i}") for i, (project, team) in enumerate(
                                   [("/a/p", "one"), ("/b/p", "one"), ("/b/p", "two")])]
        body = self.frame()
        self.assertIn("Group 1/5", body)
        self.assertIn("agent-2", body)
        self.assertNotIn("agent-1", body)
        self.assertNotIn("legacy", body)
        for ticket, text in (("R2", "agent-2"), ("R1", "第二组"), ("L0", "legacy-0"),
                             ("L1", "legacy-1"), ("L2", "legacy-2")):
            self.tree.key(curses.KEY_DOWN)
            body = self.frame()
            self.assertEqual(self.tree.selected, ticket)
            self.assertIn(text, body)
            if ticket.startswith("L"):
                self.assertEqual(body.count("legacy-"), 1)
        self.rows = self.rows[:1]
        self.frame()
        self.assertEqual(self.tree.selected, "R0")
        self.rows.clear()
        self.assertIn("No tickets", self.frame())
        self.assertIsNone(self.tree.selected)

    def test_expanding_bottom_branch_scrolls_to_its_steps(self):
        self.tree.expanded["R2"] = False
        self.frame(height=11)
        self.tree.key(ord("j"))
        self.frame(height=11)
        self.tree.key(ord("j"))
        self.frame(height=11)
        self.tree.key(curses.KEY_RIGHT)
        self.assertIn("reading-2", self.frame(height=11))
        self.rows[2]["events"] = [event(i, f"update-{i}") for i in range(1, 4)]
        self.assertIn("update-3", self.frame(height=9, width=44))

    def test_detail_paging_and_selection_in_a_short_viewport(self):
        self.rows[2].update(scope="范围" * 160, events=[event(8, "last page")])
        self.frame(height=10)
        for _ in range(2):
            self.tree.key(ord("j"))
            body = self.frame(height=10)
        self.assertIn("agent-2", body)
        self.tree.key(ord(" "))
        first = self.frame(height=10)
        self.assertIn("Ticket: R2", first)
        for _ in range(20):
            self.tree.key(curses.KEY_NPAGE)
        self.assertIn("last page", self.frame(height=10))
        self.tree.key(curses.KEY_PPAGE)
        self.assertNotIn("last page", self.frame(height=10))
        self.tree.key(curses.KEY_UP)
        self.assertIn("Ticket: R1", self.frame(height=10))
        self.tree.key(ord(" "))
        self.assertIn("agent-1", self.frame(height=10))

    def test_group_status_and_report_caption(self):
        rows = self.rows
        self.assertEqual(group_status(rows), ("working", 3))
        rows[0]["state"] = "accepted"
        rows[1]["state"] = "reported"
        rows[2]["state"] = "resolved"
        self.assertEqual(group_status(rows), ("review", 1))
        rows[0].update(state="submitted")
        rows[1].update(state="accepted")
        rows[2].update(state="reported")
        self.assertEqual(group_status(rows), ("submitted", 1))
        rows[1].update(state="blocked")
        rows[2].update(state="accepted")
        self.assertEqual(group_status(rows), ("blocked", 1))
        rows[0].update(state="accepted")
        rows[1].update(state="failed")
        rows[2].update(state="accepted")
        self.assertEqual(group_status(rows), ("blocked", 1))
        rows[1].update(state="acknowledged", live="error")
        self.assertEqual(group_status(rows), ("blocked", 1))
        rows[1].update(state="acknowledged", live="ACK")
        self.assertEqual(group_status(rows), ("working", 1))
        for live in ("done", "offline", "inspect", "unknown", "idle"):
            rows[1].update(state="acknowledged", live=live)
            self.assertEqual(group_status(rows), ("paused", 1))
        rows[1].update(state="acknowledged", live="working")
        self.assertEqual(group_status(rows), ("working", 1))
        for row in rows:
            row["state"] = "accepted"
        self.assertEqual(group_status(rows), ("done", 3))
        self.assertEqual(report_caption({"result": "  ok\n\x1b[0m done  "}), "review  ok [0m done")
        self.assertEqual(report_caption({"result": " \n\x07 "}), "已回报，待验收")
        self.assertEqual(report_caption({}), "已回报，待验收")

    def test_closed_and_unknown_targets_keep_results_and_original_totals(self):
        for row in self.rows:
            row.update(target="closed", group_total=5, live="-")
        self.rows[0].update(state="reported", reported_at=103, result="原票结果")
        self.rows[1].update(state="submitted")
        self.rows[2].update(state="submitted")
        body = self.frame(now=110, history=True)
        for text in ("2/5 已中断", "5 tasks", "0/5 accepted", "已关闭  原票结果", "已中断"):
            self.assertIn(text, body)
        for text in ("review", "running", "paused", "◷"):
            self.assertNotIn(text, body)
        self.assertFalse(any(ch in body for ch in SPINNER))
        self.assertEqual(self.screen.line(self.location("agent-0")).split("╰─ ")[1][0], "–")
        self.assertEqual(self.screen.line(self.location("agent-1")).split("╰─ ")[1][0], "×")
        for row in self.rows:
            row.update(state="reported", reported_at=103, result="ok")
        body = self.frame(now=110, history=True)
        self.assertIn("3/5 已关闭", body)
        for row in self.rows:
            row.update(target="unknown", state="submitted", live="working", result="")
        body = self.frame()
        self.assertIn("3/5 状态未知", body)
        self.assertIn("状态未知", body)
        self.assertNotIn("review", body)
        self.assertFalse(any(ch in body for ch in SPINNER))
        self.tree.key(ord(" "))
        self.assertIn("Target: unknown · 状态未知", self.frame())

    def test_narrow_chinese_and_control_characters_without_colors(self):
        with patch("curses.has_colors", return_value=False):
            self.tree = Tree()
        self.rows[0].update(role="渲染", scope="中文\x1b\t范围" * 30)
        self.run.update(title="目标\n\x07检查")
        body = self.frame(width=36, message="异常\x1b\n消息")
        self.assertIn("中文", body)
        self.assertIn("异常 消息", body)
        self.assertNotIn("\x1b", body)
        self.assertNotIn("\x07", body)
        for width in (1, 2, 9, 16, 33, 44, 78):
            for height in (1, 2, 5, 9, 18):
                self.frame(height=height, width=width)
                self.tree.key(32)
                self.frame(height=height, width=width, history=True, local=True)
                self.tree.key(32)
