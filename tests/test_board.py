import io
import json
import os
from pathlib import Path
import sys
from unittest import TestCase
from unittest.mock import ANY, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import board
import board_sidebar
sys.path.pop(0)


class BoardTests(TestCase):
    def setUp(self):
        self.row = dict(task="R1", state="submitted", project=os.getcwd(), team="a",
                        member="block:target", session="session:target", created=1, role="worker")
        self.other = dict(self.row, task="R2", project="/other", state="reported")
        self.closed = dict(self.row, task="R3", state="resolved")
        self.lookup = self.enterContext(patch.object(board.data, "target_states",
                                                    return_value={"R1": "present", "R2": "present", "R3": "present"}))
        # Complete the asynchronous reads within each simulated frame.
        pool = self.enterContext(patch.object(board, "ThreadPoolExecutor")).return_value.__enter__.return_value
        def submit(fn, *args):
            job = Mock()
            job.result.return_value = fn(*args)
            return job
        pool.submit.side_effect = submit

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
        with patch.dict(os.environ, clear=True, REX_BOARD_CLIENT="client:local", REX_BOARD_SESSION="session:other"), \
                patch.object(board.data, "verify_target", return_value="window:team"), patch("subprocess.run") as run:
            board.focus(self.row)
            self.assertEqual([c.args[0][2:] for c in run.call_args_list], [
                ["-C", "client:local", "do", "session.select", "session_id=session:target", "window_id=window:team"],
                ["focus", "-s", "session:target", "block:target"]])

    def test_replaced_process_during_session_selection_is_not_focused(self):
        with patch.dict(os.environ, clear=True, REX_BOARD_SESSION="session:other"), \
                patch.object(board.data, "verify_target", side_effect=["window:team", ValueError("Process changed")]), \
                patch("subprocess.run") as run:
            with self.assertRaisesRegex(ValueError, "Process changed"):
                board.focus(self.row)
            self.assertEqual(run.call_count, 1)
            self.assertIn("session.select", run.call_args.args[0])

    def test_moved_block_is_not_focused_in_another_window(self):
        with patch.dict(os.environ, clear=True, REX_BOARD_SESSION="session:other"), \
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

    def test_hidden_targets_keep_original_totals_and_history(self):
        tasks = [dict(self.row, run_id="A"), dict(self.other, run_id="A", project=os.getcwd()), self.closed]
        original = [dict(row) for row in tasks]
        targets = {"R1": "closed", "R2": "unknown", "R3": "closed"}
        row, = board.tree_rows(tasks, None, {}, False, None, 50, targets)
        self.assertEqual((row["task"], row["target"], row["group_total"]), ("R2", "unknown", 2))
        rows = board.tree_rows(tasks, None, {}, True, None, 50, targets)
        self.assertEqual({r["task"]: r["target"] for r in rows}, targets)
        self.assertEqual(tasks, original)

    def test_sidebar_tracks_closure_without_registry_change_and_blocks_history_jump(self):
        screen = Mock()
        screen.getch.side_effect = [-1, ord("H"), 10, ord("h"), ord("q")]
        tree = Mock(selected="R1", details=False)
        self.lookup.side_effect = [{"R1": "present"}, {"R1": "closed"}, {"R1": "unknown"}]
        with patch.object(board_sidebar, "Sidebar", return_value=tree), \
                patch.object(board.data, "load_tasks", return_value=[self.row]) as load, \
                patch.object(board.data, "load_runs", return_value={}), \
                patch.object(board.data, "registry_stamp", return_value=[1]), \
                patch.object(board.time, "monotonic", side_effect=[0, 5, 6, 7, 10]), \
                patch.object(board, "focus") as focus:
            board.watch(screen, False, sidebar=True)
        frames = [c.args for c in tree.draw.call_args_list]
        self.assertEqual([len(f[1]) for f in frames], [1, 0, 1, 1, 0])
        self.assertIn("已中断", frames[1][5])
        self.assertEqual(frames[2][1][0]["state"], "submitted")
        self.assertIn("已关闭", frames[3][5])
        load.assert_called_once()
        focus.assert_not_called()

    def test_sidebar_mode_is_exclusive(self):
        for other in ("--watch", "--json"):
            with self.subTest(other=other), patch.object(sys, "argv", ["board", "--sidebar", other]), \
                    patch("sys.stderr", new_callable=io.StringIO), self.assertRaises(SystemExit) as error:
                board.main()
            self.assertEqual(error.exception.code, 2)
        with patch.object(sys, "argv", ["board", "--sidebar", "--history"]), patch("curses.wrapper") as wrapper:
            board.main()
            wrapper.assert_called_once_with(board.watch, True, True)

    def test_sidebar_stays_after_focus_and_collapses_details_before_returning(self):
        screen = Mock()
        screen.getmaxyx.return_value = (24, 40)
        screen.getch.side_effect = [-1, 10, 32, 27, 27, ord("Q")]
        tree = board_sidebar.Sidebar()
        with patch.object(board_sidebar, "Sidebar", return_value=tree), \
                patch.object(board.data, "load_tasks", return_value=[self.row]) as load, \
                patch.object(board.data, "load_runs", return_value={}), \
                patch.object(board.data, "registry_stamp", return_value=[1]) as stamp, \
                patch.object(board.time, "monotonic", side_effect=[0, 1, 1.1, 1.2, 1.3, 1.4]), \
                patch.object(board.data, "sample") as sample, patch.object(board, "focus") as focus, \
                patch.object(board, "focus_anchor") as anchor:
            board.watch(screen, False, sidebar=True)
        screen.timeout.assert_called_once_with(1000)
        self.assertEqual(stamp.call_count, 2)
        load.assert_called_once()
        sample.assert_not_called()
        focus.assert_called_once_with(dict(self.row, live="-", target="present", group_total=1))
        self.assertFalse(tree.details)
        anchor.assert_called_once_with()
        self.assertEqual(screen.getch.call_count, 6)

    def test_stale_sidebar_blocks_enter_but_handles_anchor_failure(self):
        screen = Mock()
        screen.getch.side_effect = [ord("r"), 10, 27, ord("r"), 27, ord("q")]
        tree = Mock(selected="R1", details=False)
        with patch.object(board_sidebar, "Sidebar", return_value=tree), \
                patch.object(board.data, "registry_stamp", side_effect=[[1], ValueError("stale"), [2]]), \
                patch.object(board.time, "monotonic", return_value=1), \
                patch.object(board.data, "load_tasks", return_value=[self.row]), \
                patch.object(board.data, "load_runs", return_value={}), \
                patch.object(board, "focus") as focus, \
                patch.object(board, "focus_anchor", side_effect=ValueError("Anchor unavailable")) as anchor:
            board.watch(screen, False, sidebar=True)
        focus.assert_not_called()
        self.assertEqual(anchor.call_count, 2)
        self.assertEqual(tree.draw.call_args.args[5], "Anchor unavailable")


class SidebarMemberTests(TestCase):
    def setUp(self):
        self.session = "session:00000000-0000-0000-0000-000000000001"
        self.window = "window:00000000-0000-0000-0000-000000000002"
        self.sidebar = "block:00000000-0000-0000-0000-000000000003"
        self.anchor = "block:00000000-0000-0000-0000-000000000004"
        self.other = "block:00000000-0000-0000-0000-000000000005"
        self.overlay = "block:00000000-0000-0000-0000-000000000006"

    def pane(self, bid, flavor="com.superlogical.terminal.shell"):
        return dict(block_id=bid, flavor=flavor)

    def view(self, blocks, focused, layers=(), session=None, window=None):
        return dict(session_id=session or self.session, windows=[
            dict(window_id=window or self.window, focused_block_id=focused, layers=[
                dict(kind="tiled", blocks=blocks), *layers]),
            dict(window_id="window:00000000-0000-0000-0000-000000000009", focused_block_id=self.other,
                 layers=[dict(kind="tiled", blocks=[self.pane(self.other)])]),
        ])

    def member(self, view, previous, anchor=None):
        return board.sidebar_member(view, self.session, self.window, self.sidebar,
                                    anchor or self.anchor, previous)

    def test_same_window_focus_and_retention(self):
        blocks = [self.pane(self.sidebar), self.pane(self.anchor), self.pane(self.other)]
        self.assertEqual(self.member(self.view(blocks, self.other), self.anchor), ([self.anchor, self.other], self.other))
        # The sidebar itself and floating or non-terminal focus keep the last work pane.
        overlay = [dict(kind="floating", blocks=[self.pane(self.overlay)])]
        cases = [
            ("sidebar focused", self.view(blocks, self.sidebar), self.other, self.other),
            ("overlay focused", self.view(blocks, self.overlay, overlay), self.other, self.other),
            ("non-terminal focused", self.view(blocks + [self.pane(self.overlay, "com.superlogical.editor")],
                                               self.overlay), self.other, self.other),
            ("other window focused", self.view(blocks, "block:00000000-0000-0000-0000-000000000009"),
             self.other, self.other),
            ("closed previous", self.view(blocks, self.sidebar), self.overlay, self.anchor),
            ("single member", self.view([self.pane(self.sidebar), self.pane(self.anchor)], self.sidebar),
             self.anchor, self.anchor),
            ("no member", self.view([self.pane(self.sidebar)], self.sidebar), None, None),
        ]
        for reason, view, previous, expected in cases:
            with self.subTest(reason=reason):
                self.assertEqual(self.member(view, previous)[1], expected)

    def test_rejects_other_session_or_invalid_layout(self):
        blocks = [self.pane(self.sidebar), self.pane(self.anchor)]
        for reason, view in [
            ("wrong session", self.view(blocks, self.anchor, session="session:00000000-0000-0000-0000-00000000000a")),
            ("window missing", self.view(blocks, self.anchor, window="window:00000000-0000-0000-0000-00000000000b")),
            ("sidebar missing", self.view([self.pane(self.anchor)], self.anchor)),
            ("duplicate block", self.view(blocks + [self.pane(self.anchor)], self.anchor)),
            ("malformed", dict(session_id=self.session, windows=[dict(window_id=self.window, layers=None)])),
        ]:
            with self.subTest(reason=reason):
                with self.assertRaises(ValueError):
                    self.member(view, self.anchor)

    def watch_sidebar(self, views, monotonic, env, first_key=-1):
        screen = Mock()
        screen.getmaxyx.return_value = (24, 40)
        screen.getch.side_effect = [first_key, -1, ord("q")]
        seen = []
        tree = Mock(selected=None, details=False)
        tree.draw.side_effect = lambda *args: seen.append(tree.current_member)
        read = Mock(side_effect=[json.dumps(v) for v in views])
        with patch.dict(os.environ, env, clear=True), patch.dict(board.data.life, read=read), \
                patch.object(board_sidebar, "Sidebar", return_value=tree), \
                patch.object(board.data, "load_tasks", return_value=[]), \
                patch.object(board.data, "load_runs", return_value={}), \
                patch.object(board.data, "registry_stamp", return_value=[1]), \
                patch.object(board.time, "monotonic", side_effect=monotonic):
            board.watch(screen, False, sidebar=True)
        return read, seen

    def test_single_member_is_set_once_without_polling(self):
        env = dict(REX_BOARD_SESSION=self.session, REX_BOARD_WINDOW=self.window,
                   REX_BLOCK=self.sidebar, REX_SIDEBAR_ANCHOR=self.anchor)
        view = self.view([self.pane(self.sidebar), self.pane(self.anchor)], self.anchor)
        read, seen = self.watch_sidebar([view], [0, 1, 2], env)
        self.assertEqual(read.call_count, 1)
        self.assertEqual(read.call_args.args[1:], ("session", "inspect", self.session, "--json"))
        self.assertEqual(seen, [self.anchor, self.anchor, self.anchor])

    def test_multiple_members_are_polled_slowly(self):
        env = dict(REX_BOARD_SESSION=self.session, REX_BOARD_WINDOW=self.window,
                   REX_BLOCK=self.sidebar, REX_SIDEBAR_ANCHOR=self.anchor)
        blocks = [self.pane(self.sidebar), self.pane(self.anchor), self.pane(self.other)]
        views = [self.view(blocks, self.anchor), self.view(blocks, self.other)]
        read, seen = self.watch_sidebar(views, [0, 1, 5], env)
        self.assertEqual(read.call_count, 2)
        self.assertEqual(seen, [self.anchor, self.anchor, self.other])

        single = self.view(blocks[:2], self.anchor)
        read, seen = self.watch_sidebar([single, views[1]], [0, 1, 2], env, ord("r"))
        self.assertEqual(seen, [self.anchor, self.other, self.other])

    def test_missing_sidebar_env_clears_member(self):
        read, seen = self.watch_sidebar([], [0, 1, 2], {})
        read.assert_not_called()
        self.assertEqual(seen, [None, None, None])
        env = dict(REX_BLOCK=self.sidebar, REX_SIDEBAR_ANCHOR=self.anchor)
        read, seen = self.watch_sidebar([], [0, 1, 2], env)
        read.assert_not_called()
        self.assertEqual(seen, [self.anchor, self.anchor, self.anchor])


class BoardRoutingTests(TestCase):
    def setUp(self):
        self.origin = "session:00000000-0000-0000-0000-000000000001"
        self.bid = "block:00000000-0000-0000-0000-000000000002"
        self.owner = "client:00000000-0000-0000-0000-000000000003"
        self.row = dict(session="session:00000000-0000-0000-0000-000000000004",
                        member="block:00000000-0000-0000-0000-000000000005")
        self.window = "window:00000000-0000-0000-0000-000000000006"
        self.enterContext(patch.dict(os.environ, clear=True, REX_BOARD_SESSION=self.origin, REX_BLOCK=self.bid,
                                     REX_BOARD_CLIENT="client:00000000-0000-0000-0000-000000000007",
                                     REX_CLIENT="client:00000000-0000-0000-0000-000000000008"))
        self.read = Mock()
        self.enterContext(patch.dict(board.data.life, read=self.read))
        self.enterContext(patch.object(board.data, "verify_target", return_value=self.window))
        self.run = self.enterContext(patch("subprocess.run"))

    def test_cross_session_uses_block_owner_over_stale_clients(self):
        self.assert_selects_target()

    def assert_selects_target(self):
        self.read.return_value = json.dumps(dict(session_id=self.origin, block=dict(block_id=self.bid, owner=self.owner)))
        board.focus(self.row)
        self.read.assert_called_once_with(ANY, "block", "inspect", self.bid, "-s", self.origin, "--json")
        self.assertEqual([c.args[0][2:] for c in self.run.call_args_list], [
            ["-C", self.owner, "do", "session.select", "session_id=" + self.row["session"], "window_id=" + self.window],
            ["focus", "-s", self.row["session"], self.row["member"]]])

    def test_cross_session_rejects_unverified_owner(self):
        for reason, session, block in [
            ("missing owner", self.origin, dict(block_id=self.bid)),
            ("short owner", self.origin, dict(block_id=self.bid, owner="client:00000000")),
            ("wrong owner type", self.origin, dict(block_id=self.bid, owner=self.bid)),
            ("wrong session", self.row["session"], dict(block_id=self.bid, owner=self.owner)),
            ("wrong block", self.origin, dict(block_id=self.row["member"], owner=self.owner)),
        ]:
            with self.subTest(reason=reason):
                self.read.return_value = json.dumps(dict(session_id=session, block=block))
                with self.assertRaises(ValueError):
                    board.focus(self.row)
                self.run.assert_not_called()

    def test_same_session_skips_owner_lookup_and_selection(self):
        self.row["session"] = self.origin
        os.environ["REX_BOARD_WINDOW"] = self.window
        board.focus(self.row)
        self.read.assert_not_called()
        self.run.assert_called_once()
        self.assertEqual(self.run.call_args.args[0][2:], ["focus", "-s", self.origin, self.row["member"]])

    def test_same_session_different_window_selects_desktop_tab(self):
        self.row["session"] = self.origin
        os.environ["REX_BOARD_WINDOW"] = "window:00000000-0000-0000-0000-000000000009"
        self.assert_selects_target()

    def test_anchor_returns_only_to_the_same_window(self):
        anchor = self.row["member"]
        os.environ["REX_SIDEBAR_ANCHOR"] = anchor
        sidebar = dict(block_id=self.bid)
        main = dict(block_id=anchor)

        def window(*blocks):
            return dict(layers=[dict(kind="tiled", blocks=blocks)])

        for reason, session, windows in [
            ("wrong session", self.row["session"], [window(sidebar, main)]),
            ("moved", self.origin, [window(sidebar), window(main)]),
            ("gone", self.origin, [window(sidebar)]),
            ("missing sidebar", self.origin, [window(main)]),
            ("duplicate", self.origin, [window(sidebar, main), window(main)]),
            ("invalid layout", self.origin, [dict(layers=None)]),
        ]:
            with self.subTest(reason=reason):
                self.read.return_value = json.dumps(dict(session_id=session, windows=windows))
                with self.assertRaises(ValueError):
                    board.focus_anchor()
                self.run.assert_not_called()

        self.read.reset_mock()
        self.read.return_value = json.dumps(dict(session_id=self.origin, windows=[window(sidebar, main)]))
        board.focus_anchor()
        self.read.assert_called_once_with(ANY, "session", "inspect", self.origin, "--json")
        self.run.assert_called_once_with(["rex", "--autostart=false", "focus", "-s", self.origin, anchor],
                                         capture_output=True, check=True, timeout=4)

    def test_anchor_requires_distinct_full_ids_before_lookup(self):
        os.environ["REX_SIDEBAR_ANCHOR"] = self.row["member"]
        for name, value in [("REX_SIDEBAR_ANCHOR", ""), ("REX_SIDEBAR_ANCHOR", "block:short"),
                            ("REX_SIDEBAR_ANCHOR", self.bid), ("REX_BLOCK", "block:short"),
                            ("REX_BOARD_SESSION", "session:short")]:
            with self.subTest(name=name, value=value), patch.dict(os.environ, {name: value}):
                with self.assertRaises(ValueError):
                    board.focus_anchor()
        self.read.assert_not_called()
        self.run.assert_not_called()
