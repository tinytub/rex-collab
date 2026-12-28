import io
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest import TestCase
from unittest.mock import ANY, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import board
import board_sidebar
import identity
import rex_snapshot
sys.path.pop(0)

TID = "00000000-0000-0000-0000-000000000012"
OTHER_TID = "00000000-0000-0000-0000-000000000013"
UPPER_TID = "00000000-0000-0000-0000-00000000001A"
RESTORE_SID = "session:00000000-0000-0000-0000-000000000001"
RESTORE_BID = "block:00000000-0000-0000-0000-000000000002"
RESTORE_WID = "window:00000000-0000-0000-0000-000000000003"
OTHER_WID = "window:00000000-0000-0000-0000-000000000004"


class BoardTests(TestCase):
    def setUp(self):
        stream = self.enterContext(patch.object(board.events, "EventStream"))
        stream.return_value.__enter__.return_value.poll.return_value = (False, set(), set())
        self.enterContext(patch.object(board.board_feed, "connect", return_value=None))
        self.row = dict(task="R1", state="submitted", project=os.getcwd(), team="a",
                        member="block:target", session="session:target", created=1, role="worker")
        self.other = dict(self.row, task="R2", project="/other", state="reported")
        self.closed = dict(self.row, task="R3", state="resolved")
        self.lookup = self.enterContext(patch.object(board.data, "target_states",
                                                    return_value={"R1": "present", "R2": "present", "R3": "present"}))
        # Complete the asynchronous reads within each simulated frame.
        pool = self.enterContext(patch.object(board, "_query_pool")).return_value.__enter__.return_value
        def submit(fn, *args):
            job = Mock()
            job.result.return_value = fn(*args)
            return job
        pool.submit.side_effect = submit

    def test_sidebar_defers_query_pool_until_takeover(self):
        screen = Mock()
        screen.getch.side_effect = [-1, ord("q")]
        feed = Mock()
        feed.__enter__ = Mock(return_value=feed)
        feed.__exit__ = Mock(return_value=False)
        feed.consume.side_effect = [{"R1": "present"}, None]

        def poll():
            feed.following = feed.poll.call_count == 1
            if not feed.following:
                board._query_pool.assert_not_called()
            return True, (), ()

        feed.poll.side_effect = poll
        with patch.object(board.board_feed, "connect", return_value=feed), \
                patch.object(board_sidebar, "Sidebar"), \
                patch.object(board.data, "load_tasks", return_value=[self.row]), \
                patch.object(board.data, "load_runs", return_value={}), \
                patch.object(board.data, "registry_stamp", return_value=1), \
                patch.dict(os.environ, {}, clear=True):
            board.watch(screen, False, sidebar=True)
        board._query_pool.assert_called_once()
        self.lookup.assert_called_once_with([self.row])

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

    def test_restore_only_bound_closed_history_with_explicit_key(self):
        for sidebar in (True, False):
            for state, bound in (("closed", True), ("closed", False), ("unknown", True), ("present", True)):
                screen = Mock()
                screen.getch.side_effect = list(map(ord, "oHROq"))
                screen.getmaxyx.return_value = (28, 100)
                self.lookup.return_value = {"R3": state}
                row = dict(self.closed, conversation_id="id" if bound else None)
                with patch.object(board.data, "load_tasks", return_value=[row]), \
                        patch.object(board.data, "sample", return_value={}), \
                        patch.object(board.data, "load_runs", return_value={}), \
                        patch.object(board.data, "registry_stamp", return_value=[1]), \
                        patch.object(board, "restore_history", return_value={}) as restore:
                    board.watch(screen, False, sidebar=sidebar)
                self.assertEqual(restore.call_count, int(state == "closed" and bound))

    def test_manual_settlement_targets_the_selection_and_hides_only_that_ticket(self):
        first = dict(self.row, conversation_id=TID, generation=1, cli="codex", run_id="run")
        second = dict(first, task="R2", conversation_id=OTHER_TID, member="block:second")
        runs = {"run": dict(phase="working", started_at=1, title="open")}
        for sidebar in (False, True):
            with self.subTest(sidebar=sidebar), patch.object(board.data, "sample", return_value={}), \
                    patch.object(board.data, "load_tasks", return_value=[first, second]), \
                    patch.object(board.data, "load_runs", return_value=runs), \
                    patch.object(board.data, "registry_stamp", return_value=[1]), \
                    patch.object(board, "manual_settle", return_value="cancelled") as settle:
                screen = Mock()
                screen.getmaxyx.return_value = (28, 60)
                screen.getch.side_effect = list(map(ord, "jMq"))
                board.watch(screen, False, sidebar=sidebar)
                settle.assert_called_once_with(screen, second)
        closed = dict(second, state="resolved", manual_settlement=dict(turn="T"))
        def rows(history):
            return board.tree_rows([first, closed], None, runs, history, None, 2, self.lookup.return_value)
        self.assertEqual([r["task"] for r in rows(False)], ["R1"])
        self.assertEqual([r["task"] for r in rows(True)], ["R1", "R2"])

    def test_repeated_cancel_redraws_static_history(self):
        screen = Mock()
        screen.getmaxyx.return_value = (24, 60)
        screen.getch.side_effect = list(map(ord, "oNoNq"))
        row = dict(self.closed, conversation_id="thread")
        self.lookup.return_value = {"R3": "closed"}
        view = board_sidebar.Sidebar()

        def restore(ticket, *, confirm_unarchive, **kwargs):
            self.assertFalse(confirm_unarchive(ticket, "thread"))
            return {"status": "cancelled"}

        with patch.dict(sys.modules, restore=Mock(restore=restore)), patch("curses.flushinp"), \
                patch.object(board.data, "load_tasks", return_value=[row]), \
                patch.object(board.data, "load_runs", return_value={}), \
                patch.object(board.data, "registry_stamp", return_value=[1]), \
                patch.object(board_sidebar, "Sidebar", return_value=view), \
                patch.object(view, "draw", wraps=view.draw) as draw:
            board.watch(screen, True, sidebar=True)
        self.assertEqual([c.args[5] for c in draw.call_args_list][-2:], ["已取消恢复"] * 2)

    def test_restore_progress_replaces_prompt_before_waiting(self):
        screen = Mock()
        screen.getmaxyx.return_value = (24, 60)
        screen.getch.return_value = ord("Y")
        frames = []
        screen.refresh.side_effect = lambda: frames.append(screen.addstr.call_args.args[2])

        def restore(ticket, *, confirm_unarchive, on_unarchived):
            self.assertTrue(confirm_unarchive(ticket, "thread"))
            self.assertEqual(frames[-1], "正在取消归档…")
            on_unarchived()
            self.assertEqual(frames[-1], "正在恢复会话…")
            return dict(status="restored", session_id="s", block_id="b")

        with patch.dict(sys.modules, restore=Mock(restore=restore)), patch("curses.flushinp"), \
                patch.object(board, "_navigate"):
            board.restore_history(dict(self.closed, conversation_id="thread"), screen)

    def test_unarchive_prompt_only_accepts_explicit_yes(self):
        screen = Mock()
        screen.getmaxyx.return_value = (18, 24)
        with patch("curses.flushinp"):
            for key in (ord("Y"), ord("y"), ord("n"), 10, 27, -1):
                screen.getch.return_value = key
                self.assertEqual(board.confirm_unarchive(screen, "R1", "thread"), key in (ord("Y"), ord("y")))
                screen.timeout.assert_called_with(150)

    def test_locked_restore_explains_retry_without_navigation(self):
        from types import SimpleNamespace
        result = dict(status="locked", reason="Codex 桌面端占用中 · 释放后按 O 重试")
        with patch.dict(sys.modules, restore=SimpleNamespace(restore=lambda _: result)), \
                patch.object(board, "_navigate") as navigate:
            with self.assertRaisesRegex(ValueError, "桌面端.*按 O"):
                board.restore_history(self.row)
            navigate.assert_not_called()

    def restored_result(self, cli="claude", status="existing", **changes):
        result = dict(status=status, session_id=RESTORE_SID, block_id=RESTORE_BID,
                      cli=cli, pid=21, conversation_id=TID)
        result.update(changes)
        return result

    def resume_records(self, cli="claude", cid=TID, **changes):
        record = dict(chosen=True, program=cli, owner=dict(pid=21),
                      command=[cli, "resume" if cli == "codex" else "--resume", cid])
        record.update(changes)
        return [record]

    def restore_verify(self, target, result=None):
        from types import SimpleNamespace
        result = result or self.restored_result()
        with patch.dict(sys.modules, restore=SimpleNamespace(restore=lambda _: result),
                        rex_snapshot=SimpleNamespace(target=target)), \
                patch.object(board, "_navigate", side_effect=lambda s, b, verify: verify()):
            return board.restore_history(self.row)

    def test_restore_verify_uses_snapshot_for_every_check(self):
        result = self.restored_result()
        proc = dict(pid=21, path="/bin/claude")
        target = Mock(return_value=(RESTORE_WID, proc, self.resume_records()))
        read = Mock()
        with patch.object(board, "_board_metadata") as metadata, \
                patch.dict(board.data.life, read=read), \
                patch("subprocess.run") as run:
            self.assertEqual(self.restore_verify(target, result), result)
            deadline, sid, bid = target.call_args.args
            self.assertEqual((sid, bid), (RESTORE_SID, RESTORE_BID))
            self.assertIsInstance(deadline, float)
            metadata.assert_not_called()
            read.assert_not_called()
            run.assert_not_called()
            self.assertEqual(self.restore_verify(target, result), result)
            self.assertEqual(target.call_count, 2)

    def test_board_navigation_waits_for_both_checks_and_focus_ack(self):
        result = self.restored_result(cli="codex", status="restored")
        first = dict(session_id=RESTORE_SID, block_id=RESTORE_BID, window_id=RESTORE_WID,
                     foreground=dict(pid=21, path="/bin/codex"), records=self.resume_records(cli="codex"),
                     client=RESTORE_BID.replace("block:", "client:"))
        origin = OTHER_WID.replace("window:", "session:")
        for second, code, reason in [
                (dict(first, window_id=OTHER_WID), 0, "moved"),
                (dict(first, records=[]), 0, "会话已切换"),
                (first, 1, "focus failed"), (first, 0, "")]:
            with self.subTest(reason=reason), patch.dict(os.environ, REX_BOARD_SESSION=origin,
                    REX_BLOCK=OTHER_WID.replace("window:", "block:")), \
                    patch.dict(sys.modules, restore=Mock(restore=Mock(return_value=result)),
                               rex_snapshot=rex_snapshot), \
                    patch.object(rex_snapshot, "_observation", side_effect=[first, second]), \
                    patch("subprocess.Popen") as popen:
                child = popen.return_value.__enter__.return_value
                child.stdin = io.BytesIO()
                child.wait.return_value = code
                if reason:
                    with self.assertRaisesRegex(ValueError, reason):
                        board.restore_history(self.row)
                else:
                    self.assertEqual(board.restore_history(self.row), result)
                self.assertEqual(child.stdin.getvalue(), b"select\nfocus\n" if code or not reason else b"select\n")

    def test_restore_reverifies_before_and_after_session_selection(self):
        from types import SimpleNamespace
        result = self.restored_result(cli="codex", status="restored")
        proc = dict(pid=21, path="/bin/codex")
        records = self.resume_records(cli="codex")
        target = Mock(return_value=(RESTORE_WID, proc, records))
        with patch.dict(sys.modules, restore=SimpleNamespace(restore=lambda _: result),
                        rex_snapshot=SimpleNamespace(target=target)), \
                patch.dict(os.environ, {"REX_BOARD_SESSION": "session:other",
                                        "REX_BOARD_CLIENT": "client:local"}, clear=True), \
                patch("subprocess.run") as run:
            self.assertEqual(board.restore_history(self.row), result)
        self.assertEqual(target.call_count, 2)
        self.assertEqual([c.args[0][2:] for c in run.call_args_list], [
            ["-C", "client:local", "do", "session.select",
             "session_id=" + RESTORE_SID, "window_id=" + RESTORE_WID],
            ["focus", "-s", RESTORE_SID, RESTORE_BID]])

    def test_restore_rejects_moved_window_and_switched_identity_after_selection(self):
        from types import SimpleNamespace
        result = self.restored_result(cli="claude", status="restored")
        proc = dict(pid=21, path="/bin/claude")
        good = self.resume_records()
        cases = [
            ("moved window", (RESTORE_WID, proc, good), (OTHER_WID, proc, good),
             "Target moved to another window"),
            ("switched conversation", (RESTORE_WID, proc, good),
             (RESTORE_WID, proc, self.resume_records(cid=OTHER_TID)), "会话已切换"),
            ("replaced process", (RESTORE_WID, proc, good),
             (RESTORE_WID, dict(proc, pid=22), good), "恢复目标已变化"),
        ]
        for reason, first, second, expected in cases:
            with self.subTest(reason=reason):
                target = Mock(side_effect=[first, second])
                with patch.dict(sys.modules, restore=SimpleNamespace(restore=lambda _: result),
                                rex_snapshot=SimpleNamespace(target=target)), \
                        patch.dict(os.environ, {"REX_BOARD_SESSION": "session:other",
                                                "REX_BOARD_CLIENT": "client:local"}, clear=True), \
                        patch("subprocess.run") as run:
                    with self.assertRaisesRegex(ValueError, "已恢复.*跳转未确认.*" + expected):
                        board.restore_history(self.row)
                self.assertEqual(target.call_count, 2)
                self.assertEqual(run.call_count, 1)

    def test_restore_verify_rejects_pid_window_and_record_mismatches(self):
        base = dict(pid=21, path="/bin/claude")
        good = self.resume_records()
        cases = [
            ("missing foreground", (RESTORE_WID, None, good), "恢复目标已变化"),
            ("pid changed", (RESTORE_WID, dict(base, pid=22), good), "恢复目标已变化"),
            ("wrong window prefix", ("block:" + RESTORE_BID.split(":")[1], base, good),
             "Expected a full window ID"),
            ("malformed window", ("window:short", base, good),
             "badly formed hexadecimal UUID string"),
            ("missing records", (RESTORE_WID, base, None), "Missing resume records"),
            ("no chosen record", (RESTORE_WID, base, [dict(good[0], chosen=False)]), "会话已切换"),
            ("ambiguous chosen", (RESTORE_WID, base, [good[0], good[0]]), "Ambiguous bound thread record"),
            ("owner changed", (RESTORE_WID, base, [dict(good[0], owner=dict(pid=12))]),
             "Bound thread owner changed"),
            ("owner missing", (RESTORE_WID, base, [dict(good[0], owner=None)]),
             "Bound thread owner changed"),
            ("program changed", (RESTORE_WID, base, [dict(good[0], program="codex")]),
             "Claude 会话已切换"),
            ("command flag changed", (RESTORE_WID, base,
                                      [dict(good[0], command=["claude", "resume", TID])]),
             "Claude 会话已切换"),
            ("command args added", (RESTORE_WID, base,
                                    [dict(good[0], command=["claude", "--resume", TID, "--x"])]),
             "Claude 会话已切换"),
            ("uppercase uuid", (RESTORE_WID, base,
                                [dict(good[0], command=["claude", "--resume", UPPER_TID])]),
             "Claude 会话已切换"),
            ("other conversation", (RESTORE_WID, base, self.resume_records(cid=OTHER_TID)),
             "会话已切换"),
            ("wrong executable", (RESTORE_WID, base,
                                  [dict(good[0], command=["/other/claude", "--resume", TID])]),
             "Claude 会话已切换"),
        ]
        for reason, snapshot, expected in cases:
            with self.subTest(reason=reason):
                with self.assertRaisesRegex(ValueError, "已打开，跳转未确认 · " + expected):
                    self.restore_verify(Mock(return_value=snapshot))
        with self.assertRaisesRegex(ValueError, "Invalid agent CLI"):
            self.restore_verify(Mock(return_value=(RESTORE_WID, base, good)),
                                self.restored_result(cli="omp"))

    def test_restore_verify_accepts_matching_absolute_executable(self):
        for cli in ("codex", "claude", "agy"):
            with self.subTest(cli=cli):
                binary = "/bin/" + cli
                proc = dict(pid=21, path=binary)
                records = self.resume_records(cli=cli)
                records[0]["command"][0] = binary
                result = self.restored_result(cli=cli)
                target = Mock(return_value=(RESTORE_WID, proc, records))
                self.assertEqual(self.restore_verify(target, result), result)

    def test_restore_verify_preserves_snapshot_errors(self):
        cases = [
            (ValueError("Restored block changed"),
             "会话已打开，跳转未确认 · Restored block changed"),
            (subprocess.CalledProcessError(1, ["rex"]),
             "会话已打开，跳转未确认 · CalledProcessError"),
            (TimeoutError("slow"), "会话已打开，跳转未确认 · TimeoutError"),
        ]
        for error, message in cases:
            with self.subTest(error=type(error).__name__):
                with self.assertRaises(ValueError) as caught:
                    self.restore_verify(Mock(side_effect=error))
                self.assertEqual(str(caught.exception), message)

    def test_successful_restore_with_failed_focus_is_explicit(self):
        from types import SimpleNamespace
        result = dict(status="restored", session_id="s", block_id="b")
        with patch.dict(sys.modules, restore=SimpleNamespace(restore=lambda _: result)), \
                patch.object(board, "_navigate", side_effect=ValueError("Missing Rex board owner")):
            with self.assertRaisesRegex(ValueError, "已恢复.*跳转未确认.*owner"):
                board.restore_history(self.row)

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
        screen.timeout.assert_called_once_with(150)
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
        self.enterContext(patch.object(board.board_feed, "connect", return_value=None))
        stream = self.enterContext(patch.object(board.events, "EventStream"))
        stream.return_value.__enter__.return_value.poll.return_value = (False, set(), set())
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
