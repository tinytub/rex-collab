import io
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
from unittest import TestCase
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import board
import board_events as events
import board_sidebar
sys.path.pop(0)


class FakeClock:
    def __init__(self, initial=0.0):
        self.value = float(initial)
        self.lock = threading.Lock()

    def __call__(self):
        with self.lock:
            return self.value

    def advance(self, delta):
        with self.lock:
            self.value += delta
            return self.value


class FakeStdout:
    def __init__(self):
        self._queue = queue.Queue()
        self.closed = False

    def push(self, line):
        self._queue.put(line)

    def push_eof(self):
        self._queue.put(None)

    def readline(self):
        if self.closed and self._queue.empty():
            return ""
        item = self._queue.get()
        if item is None:
            return ""
        return item

    def close(self):
        self.closed = True
        self._queue.put(None)


class FakeProc:
    def __init__(self, lines=(), ignore_term=False):
        self.stdout = FakeStdout()
        self.ignore_term = ignore_term
        self.returncode = None
        self.terminated = False
        self.killed = False
        self.waited = False
        for line in lines:
            self.stdout.push(line)

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        if not self.ignore_term and self.returncode is None:
            self.returncode = -15
            self.stdout.close()

    def kill(self):
        self.killed = True
        if self.returncode is None:
            self.returncode = -9
        self.stdout.close()

    def wait(self, timeout=None):
        self.waited = True
        if self.returncode is None:
            raise subprocess.TimeoutExpired("rex", timeout)
        return self.returncode


class EventClassificationTests(TestCase):
    def setUp(self):
        self.tasks = [
            dict(task="R1", state="submitted", member="block:b1", session="session:s1", role="w1", project="/p", team="t", created=1),
            dict(task="R2", state="reported", member="block:b2", session="session:s2", role="w2", project="/p", team="t", created=2),
            dict(task="R3", state="resolved", member="block:b3", session="session:s1", role="w3", project="/p", team="t", created=3),
            dict(task="R4", state="submitted", member="block:b4", session="session:s1", role="w4", project="/p", team="t", created=4),
        ]
        self.targets = {"R1": "present", "R2": "present", "R3": "present", "R4": "closed"}

    def test_program_status_changed_matches_only_active_watch_blocks(self):
        watch_scope = events.build_scope(self.tasks, self.targets, sidebar=False)
        sidebar_scope = events.build_scope(
            self.tasks,
            self.targets,
            sidebar=True,
            member_session="session:s1",
            member_window="window:w1",
            member_sidebar="block:side",
        )
        ev = {
            "type": "session_event",
            "payload": {
                "session_id": "session:s2",
                "event": {
                    "type": "block_event",
                    "payload": {
                        "block_id": "block:b2",
                        "creator_name": "codex",
                        "name": "program_status_changed",
                    },
                },
            },
        }
        self.assertEqual(events.classify_event(ev, watch_scope), ({"sample"}, {"block:b2"}))
        self.assertEqual(events.classify_event(ev, sidebar_scope), (set(), set()))

        # Closed state (R3), closed target (R4), unrelated block, and noisy block_event names are filtered.
        for bid, name in [
            ("block:b3", "program_status_changed"),
            ("block:b4", "program_status_changed"),
            ("block:other", "program_status_changed"),
            ("block:b1", "title_changed"),
            ("block:b1", "bell"),
            ("block:b1", "cwd_changed"),
        ]:
            noisy = {
                "type": "session_event",
                "payload": {
                    "session_id": "session:s1",
                    "event": {
                        "type": "block_event",
                        "payload": {"block_id": bid, "creator_name": "codex", "name": name},
                    },
                },
            }
            self.assertEqual(events.classify_event(noisy, watch_scope), (set(), set()))

    def test_top_level_session_destroyed(self):
        watch_scope = events.build_scope(self.tasks, self.targets, sidebar=False)
        sidebar_scope = events.build_scope(
            self.tasks,
            self.targets,
            sidebar=True,
            member_session="session:s1",
            member_window="window:w1",
            member_sidebar="block:side",
        )
        empty_scope = events.build_scope([], {}, sidebar=False)

        # Even if session_id differs from original task["session"], moved blocks still exist globally.
        destroyed_other = {"type": "session_destroyed", "payload": {"session_id": "session:moved"}}
        self.assertEqual(events.classify_event(destroyed_other, watch_scope), ({"targets"}, set()))
        self.assertEqual(events.classify_event(destroyed_other, sidebar_scope), ({"targets"}, set()))
        self.assertEqual(events.classify_event(destroyed_other, empty_scope), (set(), set()))

        destroyed_member = {"type": "session_destroyed", "payload": {"session_id": "session:s1"}}
        self.assertEqual(events.classify_event(destroyed_member, sidebar_scope), ({"targets", "member"}, set()))

    def test_cross_session_block_close_triggers_targets(self):
        scope = events.build_scope(self.tasks, self.targets, sidebar=False)
        for inner_type in ("block_closed", "block_destroyed", "block_removed", "block_exited"):
            ev = {
                "type": "session_event",
                "payload": {
                    "session_id": "session:moved",
                    "event": {"type": inner_type, "payload": {"block_id": "block:b3"}},
                },
            }
            self.assertEqual(events.classify_event(ev, scope), ({"targets"}, set()))

            unrelated = {
                "type": "session_event",
                "payload": {
                    "session_id": "session:s1",
                    "event": {"type": inner_type, "payload": {"block_id": "block:unrelated"}},
                },
            }
            self.assertEqual(events.classify_event(unrelated, scope), (set(), set()))

    def test_sidebar_window_layout_and_focus_events(self):
        sidebar_scope = events.build_scope(
            self.tasks,
            self.targets,
            sidebar=True,
            member_session="session:s1",
            member_window="window:w1",
            member_sidebar="block:side",
        )
        watch_scope = events.build_scope(self.tasks, self.targets, sidebar=False)

        for inner_type, payload in [
            ("block_created", {"window_id": "window:w1", "block_id": "block:new"}),
            ("layout_changed", {"window_id": "window:w1"}),
            ("block_focused", {"window_id": "window:w1", "block_id": "block:work"}),
            ("focus_changed", {"block_id": "block:work"}),
            ("window_closed", {"window_id": "window:w1", "block_ids": ["block:work"]}),
        ]:
            ev = {
                "type": "session_event",
                "payload": {"session_id": "session:s1", "event": {"type": inner_type, "payload": payload}},
            }
            self.assertEqual(events.classify_event(ev, sidebar_scope), ({"member"}, set()))
            self.assertEqual(events.classify_event(ev, watch_scope), (set(), set()))

        # Window close without block_ids conservatively refreshes targets if the session has tracked tasks.
        ambiguous_close = {
            "type": "session_event",
            "payload": {
                "session_id": "session:s1",
                "event": {"type": "window_closed", "payload": {"window_id": "window:w1"}},
            },
        }
        self.assertEqual(events.classify_event(ambiguous_close, sidebar_scope), ({"targets", "member"}, set()))
        self.assertEqual(events.classify_event(ambiguous_close, watch_scope), ({"targets"}, set()))

        # Focusing the sidebar itself or events in other windows/sessions do not refresh member.
        for sid, inner_type, payload in [
            ("session:s1", "block_focused", {"window_id": "window:w1", "block_id": "block:side"}),
            ("session:s1", "block_focused", {"window_id": "window:other", "block_id": "block:work"}),
            ("session:other", "layout_changed", {"window_id": "window:w1"}),
        ]:
            ev = {
                "type": "session_event",
                "payload": {"session_id": sid, "event": {"type": inner_type, "payload": payload}},
            }
            self.assertEqual(events.classify_event(ev, sidebar_scope), (set(), set()))

    def test_parse_event_ignores_malformed_lines(self):
        for raw in ("", "   \n", "{bad json", "[]", '"hello"', json.dumps({"payload": {}})):
            self.assertIsNone(events.parse_event(raw))
        parsed = events.parse_event('{"type":"session_destroyed","payload":{"session_id":"s1"}}\n')
        self.assertEqual(parsed["type"], "session_destroyed")


class EventStreamTests(TestCase):
    def _status_line(self, bid):
        return json.dumps({
            "type": "session_event",
            "payload": {
                "session_id": "session:s1",
                "event": {
                    "type": "block_event",
                    "payload": {
                        "block_id": bid,
                        "creator_name": "codex",
                        "name": "program_status_changed",
                    },
                },
            },
        }) + "\n"

    def _close_line(self, bid):
        return json.dumps({
            "type": "session_event",
            "payload": {
                "session_id": "session:other",
                "event": {"type": "block_removed", "payload": {"block_id": bid}},
            },
        }) + "\n"

    def test_spawns_ephemeral_rex_events_command_and_closes_on_exit(self):
        calls = []
        proc = FakeProc()

        def fake_popen(cmd, **kwargs):
            calls.append((cmd, kwargs))
            return proc

        stream = events.EventStream(popen=fake_popen, stop_timeout=0.5)
        with stream:
            deadline = threading.Event()
            while not calls and not deadline.is_set():
                deadline.wait(0.005)
        self.assertEqual(calls[0][0], ["rex", "--autostart=false", "events", "--all", "--json"])
        self.assertEqual(calls[0][1]["stdin"], subprocess.DEVNULL)
        self.assertEqual(calls[0][1]["stdout"], subprocess.PIPE)
        self.assertEqual(calls[0][1]["stderr"], subprocess.DEVNULL)
        self.assertTrue(proc.terminated)
        self.assertTrue(proc.stdout.closed)

    def test_coalesces_250ms_burst_with_leading_edge_window(self):
        clock = FakeClock(10.0)
        scope = events.WatchScope(
            target_blocks=frozenset({"block:b1", "block:b2"}),
            target_sessions=frozenset({"session:s1"}),
            sample_blocks=frozenset({"block:b1", "block:b2"}),
        )
        proc = FakeProc()
        stream = events.EventStream(scope=scope, popen=lambda *a, **kw: proc, clock=clock, coalesce=0.25)
        handled = threading.Event()
        orig_handle = stream._handle_event

        def tracked_handle(ev):
            orig_handle(ev)
            handled.set()

        stream._handle_event = tracked_handle
        with stream:
            for line, delta in [
                (self._status_line("block:b1"), 0.10),
                (self._status_line("block:b2"), 0.10),
                (self._close_line("block:b1"), 0.0),
            ]:
                handled.clear()
                proc.stdout.push(line)
                self.assertTrue(handled.wait(1.0))
                if delta:
                    clock.advance(delta)

            # At +0.20s (< 0.25s), still coalescing; stream is online because events arrived.
            online, due, dirty = stream.poll()
            self.assertTrue(online)
            self.assertEqual((due, dirty), (frozenset(), frozenset()))

            # At +0.25s from the first event, all queued events flush in one batch.
            clock.advance(0.05)
            online, due, dirty = stream.poll()
            self.assertTrue(online)
            self.assertEqual(due, frozenset({"sample", "targets"}))
            self.assertEqual(dirty, frozenset({"block:b1", "block:b2"}))

            # Subsequent poll has nothing pending.
            online, due, dirty = stream.poll()
            self.assertTrue(online)
            self.assertEqual((due, dirty), (frozenset(), frozenset()))

    def test_silent_stream_becomes_online_after_ready_grace(self):
        clock = FakeClock(0.0)
        proc = FakeProc()
        spawned = threading.Event()

        def fake_popen(*args, **kwargs):
            spawned.set()
            return proc

        with events.EventStream(popen=fake_popen, clock=clock, ready_grace=0.5) as stream:
            self.assertTrue(spawned.wait(1.0))
            while stream._proc is None:
                threading.Event().wait(0.005)
            self.assertEqual(stream.poll()[0], False)
            clock.advance(0.5)
            self.assertEqual(stream.poll()[0], True)

    def test_exponential_backoff_and_reconcile_on_reconnect(self):
        clock = FakeClock(0.0)
        delays = []
        attempt = [0]
        live_proc = FakeProc()
        live_ready = threading.Event()

        def fake_popen(*args, **kwargs):
            attempt[0] += 1
            if attempt[0] <= 2:
                raise OSError("daemon down")
            if attempt[0] <= 8:
                eof_proc = FakeProc()
                eof_proc.returncode = 1
                eof_proc.stdout.push_eof()
                return eof_proc
            live_ready.set()
            return live_proc

        def fake_wait(delay):
            delays.append(delay)
            clock.advance(delay)
            return False

        scope = events.WatchScope(
            target_blocks=frozenset({"block:b1"}),
            target_sessions=frozenset({"session:s1"}),
            sample_blocks=frozenset({"block:b1"}),
            member_session="session:s1",
        )
        stream = events.EventStream(
            scope=scope,
            popen=fake_popen,
            clock=clock,
            coalesce=0.25,
            ready_grace=0.5,
            backoff_initial=1.0,
            backoff_max=30.0,
            wait_fn=fake_wait,
        )
        with stream:
            self.assertTrue(live_ready.wait(1.0))
            while stream._proc is not live_proc:
                threading.Event().wait(0.005)
            self.assertEqual(delays, [1.0, 2.0, 4.0, 8.0, 16.0, 30.0, 30.0, 30.0])
            self.assertFalse(stream.poll()[0])

            # Reaching ready_grace brings the stream online and queues one reconciliation batch.
            clock.advance(0.5)
            online, due, dirty = stream.poll()
            self.assertTrue(online)
            self.assertEqual(due, frozenset())

            clock.advance(0.25)
            online, due, dirty = stream.poll()
            self.assertTrue(online)
            self.assertEqual(due, frozenset({"targets", "sample", "member"}))
            self.assertEqual(dirty, frozenset())

            # No duplicate reconciliation while remaining online.
            clock.advance(0.5)
            self.assertEqual(stream.poll(), (True, frozenset(), frozenset()))

    def test_healthy_stream_resets_backoff_on_eof(self):
        clock = FakeClock(0.0)
        delays = []
        attempt = [0]
        second_started = threading.Event()
        proc2 = FakeProc()

        def fake_popen(*args, **kwargs):
            attempt[0] += 1
            if attempt[0] == 1:
                raise OSError("initial failure")
            if attempt[0] == 2:
                proc1 = FakeProc([self._status_line("block:b1")])
                proc1.stdout.push_eof()
                return proc1
            second_started.set()
            return proc2

        def fake_wait(delay):
            delays.append(delay)
            return False

        with events.EventStream(
            popen=fake_popen,
            clock=clock,
            backoff_initial=1.0,
            backoff_max=30.0,
            wait_fn=fake_wait,
        ):
            self.assertTrue(second_started.wait(1.0))
        self.assertEqual(delays, [1.0, 1.0])

    def test_close_kills_unresponsive_child_and_handles_spawn_race(self):
        proc = FakeProc(ignore_term=True)
        spawned = threading.Event()

        def popen_hang(*args, **kwargs):
            spawned.set()
            return proc

        stream = events.EventStream(popen=popen_hang, stop_timeout=0.05)
        stream.start()
        self.assertTrue(spawned.wait(1.0))
        while stream._proc is None:
            threading.Event().wait(0.005)
        stream.close()
        self.assertTrue(proc.terminated)
        self.assertTrue(proc.killed)
        self.assertTrue(proc.waited)
        self.assertTrue(proc.stdout.closed)

        # Concurrent close while _popen is in flight still reaps the returned child.
        in_popen = threading.Event()
        allow_popen = threading.Event()
        raced_proc = FakeProc()

        def slow_popen(*args, **kwargs):
            in_popen.set()
            allow_popen.wait(1.0)
            return raced_proc

        raced_stream = events.EventStream(popen=slow_popen, stop_timeout=0.05)
        raced_stream.start()
        self.assertTrue(in_popen.wait(1.0))
        closer = threading.Thread(target=raced_stream.close)
        closer.start()
        allow_popen.set()
        closer.join(timeout=1.0)
        self.assertFalse(closer.is_alive())
        self.assertTrue(raced_proc.terminated)
        self.assertTrue(raced_proc.stdout.closed)


class BoardEventWatchTests(TestCase):
    def setUp(self):
        self.enterContext(patch.object(board.board_feed, "connect", return_value=None))
        self.r1 = dict(task="R1", state="submitted", project=os.getcwd(), team="a",
                       member="block:b1", session="session:s1", created=1, role="w1")
        self.r2 = dict(task="R2", state="submitted", project=os.getcwd(), team="a",
                       member="block:b2", session="session:s2", created=2, role="w2")
        pool = self.enterContext(patch.object(board, "_query_pool")).return_value.__enter__.return_value

        def submit(fn, *args):
            job = Mock()
            job.result.return_value = fn(*args)
            return job

        pool.submit.side_effect = submit

    def _fake_stream_cls(self, poll_side_effect):
        instance = Mock()
        instance.__enter__ = Mock(return_value=instance)
        instance.__exit__ = Mock(return_value=False)
        instance.poll.side_effect = poll_side_effect
        return Mock(return_value=instance), instance

    def test_failed_lookup_retries_while_stream_stays_online(self):
        screen = Mock()
        screen.getch.side_effect = [-1, -1, ord("q")]
        stream, _ = self._fake_stream_cls([(True, set(), set())] * 3)
        with patch.object(board.events, "EventStream", stream), \
                patch.object(board, "Tree"), \
                patch.object(board.data, "load_tasks", return_value=[self.r1]), \
                patch.object(board.data, "load_runs", return_value={}), \
                patch.object(board.data, "registry_stamp", return_value=[1]), \
                patch.object(board.data, "target_states", side_effect=[{"R1": "unknown"}, {"R1": "closed"}]) as targets, \
                patch.object(board.data, "sample", return_value={}), \
                patch.object(board.time, "monotonic", side_effect=[0, 4, 5]):
            board.watch(screen, False)
        self.assertEqual(targets.call_count, 2)

    def test_online_uses_30s_compensation_and_offline_falls_back_to_5s_10s(self):
        screen = Mock()
        screen.getch.side_effect = [-1, -1, -1, -1, -1, ord("q")]
        tree = Mock(selected=None, details=False)
        stream_cls, _ = self._fake_stream_cls([
            (True, frozenset(), frozenset()),
            (True, frozenset(), frozenset()),
            (True, frozenset(), frozenset()),
            (True, frozenset(), frozenset()),
            (False, frozenset(), frozenset()),
            (False, frozenset(), frozenset()),
        ])
        with patch.object(board.events, "EventStream", stream_cls), \
                patch.object(board, "Tree", return_value=tree), \
                patch.object(board.data, "load_tasks", return_value=[self.r1]), \
                patch.object(board.data, "load_runs", return_value={}), \
                patch.object(board.data, "registry_stamp", return_value=[1]), \
                patch.object(board.data, "target_states", return_value={"R1": "present"}) as targets, \
                patch.object(board.data, "sample", return_value={"R1": "working"}) as sample, \
                patch.object(board.time, "monotonic", side_effect=[0, 10, 29, 30, 31, 41]):
            board.watch(screen, False)
        # Initial (0), online 30s compensation (30), and offline fallback at 31/41 since last was 30 -> no, 31-30=1 (<5/<10), 41-30=11 (>=5,>=10).
        self.assertEqual(targets.call_count, 3)
        self.assertEqual(sample.call_count, 3)

    def test_program_status_event_prioritizes_dirty_block_with_all_active_tasks(self):
        screen = Mock()
        screen.getch.side_effect = [-1, -1, ord("q")]
        tree = Mock(selected=None, details=False)
        stream_cls, _ = self._fake_stream_cls([
            (True, frozenset(), frozenset()),
            (True, frozenset({"sample"}), frozenset({"block:b2"})),
            (True, frozenset(), frozenset()),
        ])
        with patch.object(board.events, "EventStream", stream_cls), \
                patch.object(board, "Tree", return_value=tree), \
                patch.object(board.data, "load_tasks", return_value=[self.r1, self.r2]), \
                patch.object(board.data, "load_runs", return_value={}), \
                patch.object(board.data, "registry_stamp", return_value=[1]), \
                patch.object(board.data, "target_states", return_value={"R1": "present", "R2": "present"}), \
                patch.object(board.data, "sample", return_value={"R1": "working", "R2": "done"}) as sample, \
                patch.object(board.time, "monotonic", side_effect=[0, 1, 2]):
            board.watch(screen, False)
        self.assertEqual(sample.call_count, 2)
        second_batch = [row["task"] for row in sample.call_args_list[1].args[0]]
        self.assertEqual(second_batch, ["R2", "R1"])

    def test_target_event_triggers_global_lookup_and_interrupt_notice(self):
        screen = Mock()
        screen.getch.side_effect = [-1, -1, ord("q")]
        tree = Mock(selected="R1", details=False)
        stream_cls, stream = self._fake_stream_cls([
            (True, frozenset(), frozenset()),
            (True, frozenset({"targets"}), frozenset()),
            (True, frozenset(), frozenset()),
        ])
        with patch.object(board.events, "EventStream", stream_cls), \
                patch.object(board, "Tree", return_value=tree), \
                patch.object(board.data, "load_tasks", return_value=[self.r1]), \
                patch.object(board.data, "load_runs", return_value={}), \
                patch.object(board.data, "registry_stamp", return_value=[1]), \
                patch.object(board.data, "target_states", side_effect=[{"R1": "present"}, {"R1": "closed"}]) as targets, \
                patch.object(board.data, "sample", return_value={"R1": "working"}), \
                patch.object(board.time, "monotonic", side_effect=[0, 1, 2]):
            board.watch(screen, False)
        self.assertEqual(targets.call_count, 2)
        frames = [c.args for c in tree.draw.call_args_list]
        self.assertEqual([len(f[1]) for f in frames], [1, 0, 0])
        self.assertIn("已中断", frames[1][5])
        self.assertGreaterEqual(stream.update_scope.call_count, 2)

    def test_sidebar_member_event_clears_single_lock_and_refreshes(self):
        session = "session:00000000-0000-0000-0000-000000000001"
        window = "window:00000000-0000-0000-0000-000000000002"
        sidebar = "block:00000000-0000-0000-0000-000000000003"
        anchor = "block:00000000-0000-0000-0000-000000000004"
        other = "block:00000000-0000-0000-0000-000000000005"
        env = dict(
            REX_BOARD_SESSION=session,
            REX_BOARD_WINDOW=window,
            REX_BLOCK=sidebar,
            REX_SIDEBAR_ANCHOR=anchor,
        )

        def make_view(blocks, focused):
            return json.dumps(dict(session_id=session, windows=[
                dict(window_id=window, focused_block_id=focused, layers=[
                    dict(kind="tiled", blocks=blocks),
                ]),
            ]))

        single = make_view([dict(block_id=sidebar, flavor=board.TERMINAL_FLAVOR),
                            dict(block_id=anchor, flavor=board.TERMINAL_FLAVOR)], anchor)
        split = make_view([dict(block_id=sidebar, flavor=board.TERMINAL_FLAVOR),
                           dict(block_id=anchor, flavor=board.TERMINAL_FLAVOR),
                           dict(block_id=other, flavor=board.TERMINAL_FLAVOR)], other)
        screen = Mock()
        screen.getch.side_effect = [-1, -1, ord("q")]
        tree = Mock(selected=None, details=False)
        seen = []
        tree.draw.side_effect = lambda *args: seen.append(tree.current_member)
        stream_cls, _ = self._fake_stream_cls([
            (True, frozenset(), frozenset()),
            (True, frozenset({"member"}), frozenset()),
            (True, frozenset(), frozenset()),
        ])
        read = Mock(side_effect=[single, split])
        with patch.dict(os.environ, env, clear=True), \
                patch.dict(board.data.life, read=read), \
                patch.object(board.events, "EventStream", stream_cls), \
                patch.object(board_sidebar, "Sidebar", return_value=tree), \
                patch.object(board.data, "load_tasks", return_value=[]), \
                patch.object(board.data, "load_runs", return_value={}), \
                patch.object(board.data, "registry_stamp", return_value=[1]), \
                patch.object(board.time, "monotonic", side_effect=[0, 1, 2]):
            board.watch(screen, False, sidebar=True)
        self.assertEqual(read.call_count, 2)
        self.assertEqual(seen, [anchor, other, other])

    def test_one_shot_main_never_starts_event_stream_and_watch_always_closes(self):
        with patch.object(board.events, "EventStream") as stream_cls, \
                patch.object(board.data, "load_tasks", return_value=[]), \
                patch.object(board.data, "sample", return_value={}), \
                patch.object(sys, "argv", ["board", "--json"]), \
                patch("sys.stdout", new_callable=io.StringIO):
            board.main()
        stream_cls.assert_not_called()

        with patch.object(board.events, "EventStream") as stream_cls, \
                patch.object(board.data, "load_tasks", return_value=[]), \
                patch.object(board.data, "sample", return_value={}), \
                patch.object(sys, "argv", ["board"]), \
                patch("sys.stdout", new_callable=io.StringIO):
            board.main()
        stream_cls.assert_not_called()

        screen = Mock()
        screen.getch.side_effect = RuntimeError("ui crash")
        tree = Mock(selected=None, details=False)
        stream_cls, instance = self._fake_stream_cls([(True, frozenset(), frozenset())])
        with patch.object(board.events, "EventStream", stream_cls), \
                patch.object(board, "Tree", return_value=tree), \
                patch.object(board.data, "load_tasks", return_value=[]), \
                patch.object(board.data, "load_runs", return_value={}), \
                patch.object(board.data, "registry_stamp", return_value=[1]), \
                patch.object(board.time, "monotonic", return_value=0):
            with self.assertRaisesRegex(RuntimeError, "ui crash"):
                board.watch(screen, False)
        instance.__exit__.assert_called_once()
