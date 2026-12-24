import io
import json
import os
from pathlib import Path
import sys
from unittest import TestCase
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import board
sys.path.pop(0)


class BoardTests(TestCase):
    def setUp(self):
        self.row = dict(task="R1", state="submitted", project=os.getcwd(), team="a",
                        member="block:target", session="session:target", created=1)
        self.other = dict(self.row, task="R2", project="/other", state="reported")
        self.closed = dict(self.row, task="R3", state="resolved")

    def test_attention_first_and_history_no_live_state(self):
        tasks = [self.row, self.other, self.closed]
        live = {"R1": "working", "R2": "done", "R3": "idle"}
        rows = board.visible(tasks, live, False, None)
        self.assertEqual([(r["task"], r["state"], r["live"]) for r in rows],
                         [("R2", "reported", "done"), ("R1", "submitted", "working")])
        rows = board.visible(tasks, live, True, os.getcwd())
        self.assertEqual([(r["task"], r["live"]) for r in rows], [("R1", "working"), ("R3", "-")])
        self.assertNotIn("live", self.row)

    def test_json_omits_internal_metadata(self):
        row = dict(self.row, digest="private", note="internal", path="/bin/cli")
        with patch.object(board.data, "load_tasks", return_value=[row]), \
                patch.object(board.data, "sample", return_value={"R1": "inspect"}), \
                patch.object(sys, "argv", ["board", "--json"]), patch("sys.stdout", new_callable=io.StringIO) as out:
            board.main()
        item, = json.loads(out.getvalue())
        self.assertEqual(item["live"], "inspect")
        self.assertFalse({"digest", "note", "path", "member"} & item.keys())

    def test_focus_only_after_verification(self):
        with patch.object(board.data, "verify_target", side_effect=ValueError), patch("subprocess.run") as run:
            with self.assertRaises(ValueError):
                board.focus(self.row)
            run.assert_not_called()
        with patch.dict(os.environ, REX_BOARD_CLIENT="client:local", REX_BOARD_SESSION="session:other"), \
                patch.object(board.data, "verify_target", return_value="window:team"), patch("subprocess.run") as run:
            board.focus(self.row)
            self.assertEqual([c.args[0][2:] for c in run.call_args_list], [
                ["-C", "client:local", "do", "session.select", "session_id=session:target", "window_id=window:team"],
                ["focus", "-s", "session:target", "block:target"]])

    def test_replaced_process_during_session_selection_is_not_focused(self):
        with patch.dict(os.environ, REX_BOARD_SESSION="session:other"), \
                patch.object(board.data, "verify_target", side_effect=["window:team", ValueError("Process changed")]), \
                patch("subprocess.run") as run:
            with self.assertRaisesRegex(ValueError, "Process changed"):
                board.focus(self.row)
            self.assertEqual(run.call_count, 1)
            self.assertIn("session.select", run.call_args.args[0])

    def test_moved_block_is_not_focused_in_another_window(self):
        with patch.dict(os.environ, REX_BOARD_SESSION="session:other"), \
                patch.object(board.data, "verify_target", side_effect=["window:team", "window:other"]), \
                patch("subprocess.run") as run:
            with self.assertRaisesRegex(ValueError, "Target moved"):
                board.focus(self.row)
            self.assertEqual(run.call_count, 1)

    def test_keys_filter_then_focus_the_selected_ticket(self):
        screen = Mock()
        screen.getch.side_effect = [9, ord("h"), ord("j"), 32, ord("k"), 10]
        tree = board.Tree()
        screen.getmaxyx.return_value = (24, 100)
        with patch.object(board.data, "load_tasks", return_value=[self.other, self.row, self.closed]), \
                patch.object(board.data, "sample", return_value={}), patch.object(board, "Tree", return_value=tree), \
                patch.object(board.data, "load_runs", return_value={}), \
                patch.object(board.data, "registry_stamp", return_value=[1]), \
                patch.object(board, "focus") as focus:
            board.watch(screen, False)
        self.assertEqual(focus.call_args.args[0]["task"], "R1")
        self.assertTrue(tree.details)
        self.assertEqual(tree.order, ["R1", "R3"])

    def test_completed_siblings_survive_until_run_summary(self):
        done = dict(self.closed, run_id="A", state="accepted")
        rows = [done, dict(self.other, run_id="B")]
        runs = {"A": dict(phase="writing", started_at=1)}
        self.assertEqual(len(board.tree_rows(rows, {}, runs, False, None, 400)), 2)
        runs["A"].update(phase="done", finished_at=100)
        self.assertEqual(len(board.tree_rows(rows, {}, runs, False, None, 400)), 2)
        self.assertEqual(len(board.tree_rows(rows, {}, runs, False, None, 401)), 1)
        self.assertEqual(len(board.tree_rows(rows, {}, runs, True, None, 401)), 2)
