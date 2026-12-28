"""Subscribe to Rex events and coalesce board refresh triggers."""

from collections import namedtuple
import json
import subprocess
import threading
import time

if __package__:
    from .board_common import receipt_candidate
else:
    from board_common import receipt_candidate

EVENTS_CMD = ("rex", "--autostart=false", "events", "--all", "--json")
COALESCE_WINDOW = 0.25
COMPENSATE_REFRESH = 30.0
READY_GRACE = 0.5
BACKOFF_INITIAL = 1.0
BACKOFF_MAX = 30.0
STOP_TIMEOUT = 0.5

BLOCK_CLOSE_EVENTS = frozenset({
    "block_closed",
    "block_destroyed",
    "block_removed",
    "block_exited",
})
WINDOW_CLOSE_EVENTS = frozenset({
    "window_closed",
    "window_destroyed",
    "window_removed",
})
LAYOUT_EVENTS = frozenset({
    "block_created",
    "block_added",
    "block_moved",
    "layout_changed",
})
FOCUS_EVENTS = frozenset({
    "block_focused",
    "focus_changed",
    "focused_block_changed",
    "active_block_changed",
    "window_focused",
})


WatchScope = namedtuple(
    "WatchScope",
    "target_blocks target_sessions sample_blocks member_session member_window member_sidebar",
    defaults=(frozenset(), frozenset(), frozenset(), None, None, None),
)


def build_scope(
    tasks,
    targets=None,
    sidebar=False,
    closed=("accepted", "resolved"),
    member_session=None,
    member_window=None,
    member_sidebar=None,
):
    """Build a WatchScope from current registry tasks, target states, and mode."""
    targets = targets or {}
    open_tasks = [r for r in tasks if targets.get(r["task"]) != "closed"]
    target_blocks = frozenset(
        r["member"] for r in open_tasks if isinstance(r.get("member"), str)
    )
    target_sessions = frozenset(
        r["session"] for r in open_tasks if isinstance(r.get("session"), str)
    )
    if sidebar:
        sample_blocks = frozenset(r["member"] for r in open_tasks if receipt_candidate(r))
    else:
        sample_blocks = frozenset(
            r["member"]
            for r in open_tasks
            if r.get("state") not in closed and isinstance(r.get("member"), str)
        )
    return WatchScope(
        target_blocks=target_blocks,
        target_sessions=target_sessions,
        sample_blocks=sample_blocks,
        member_session=member_session if sidebar else None,
        member_window=member_window if sidebar else None,
        member_sidebar=member_sidebar if sidebar else None,
    )


def parse_event(line):
    """Parse one JSON line from the Rex event stream, returning None when invalid."""
    if not isinstance(line, str):
        return None
    text = line.strip()
    if not text:
        return None
    try:
        obj = json.loads(text)
    except ValueError:
        return None
    if not isinstance(obj, dict) or not isinstance(obj.get("type"), str):
        return None
    return obj


def classify_event(event, scope):
    """Classify an event into refresh kinds ('targets', 'sample', 'member') and dirty block IDs."""
    outer_type = event.get("type")
    payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}

    if outer_type == "session_destroyed":
        kinds = set()
        session_id = payload.get("session_id") or event.get("session_id")
        if scope.target_blocks or (
            isinstance(session_id, str) and session_id in scope.target_sessions
        ):
            kinds.add("targets")
        if scope.member_session and session_id == scope.member_session:
            kinds.add("member")
        return kinds, set()

    if outer_type != "session_event":
        return set(), set()

    session_id = payload.get("session_id")
    inner = payload.get("event")
    if not isinstance(inner, dict):
        return set(), set()

    inner_type = inner.get("type")
    inner_payload = (
        inner.get("payload") if isinstance(inner.get("payload"), dict) else {}
    )
    block_id = inner_payload.get("block_id")
    window_id = inner_payload.get("window_id")
    same_sidebar_window = bool(
        scope.member_session
        and session_id == scope.member_session
        and (
            not window_id
            or not scope.member_window
            or window_id == scope.member_window
        )
    )

    if inner_type == "block_event":
        if (
            inner_payload.get("name") in ("program_status_changed", "program_resume_changed", "process_changed")
            and isinstance(block_id, str)
            and block_id in scope.sample_blocks
        ):
            return {"sample"}, {block_id}
        return set(), set()

    if not isinstance(inner_type, str):
        return set(), set()
    if inner_type == "session_view_changed" and same_sidebar_window:
        return {"member"}, set()
    if inner_type in BLOCK_CLOSE_EVENTS:
        kinds = set()
        if isinstance(block_id, str):
            if block_id in scope.target_blocks:
                kinds.add("targets")
        elif isinstance(session_id, str) and session_id in scope.target_sessions:
            kinds.add("targets")
        if same_sidebar_window and block_id != scope.member_sidebar:
            kinds.add("member")
        return kinds, set()

    if inner_type in WINDOW_CLOSE_EVENTS:
        kinds = set()
        block_ids = inner_payload.get("block_ids")
        if isinstance(block_ids, list):
            if any(isinstance(bid, str) and bid in scope.target_blocks for bid in block_ids):
                kinds.add("targets")
        elif isinstance(session_id, str) and session_id in scope.target_sessions:
            kinds.add("targets")
        if same_sidebar_window:
            kinds.add("member")
        return kinds, set()

    if inner_type in LAYOUT_EVENTS:
        if same_sidebar_window:
            return {"member"}, set()
        return set(), set()

    if inner_type in FOCUS_EVENTS:
        if same_sidebar_window and block_id != scope.member_sidebar:
            return {"member"}, set()
        return set(), set()

    return set(), set()


class EventStream:
    """Ephemeral Rex event subscriber bound to the board UI lifecycle."""

    def __init__(
        self,
        scope=None,
        popen=subprocess.Popen,
        clock=time.monotonic,
        coalesce=COALESCE_WINDOW,
        ready_grace=READY_GRACE,
        backoff_initial=BACKOFF_INITIAL,
        backoff_max=BACKOFF_MAX,
        stop_timeout=STOP_TIMEOUT,
        wait_fn=None,
    ):
        self._scope = scope or WatchScope()
        self._popen = popen
        self._clock = clock
        self._coalesce = coalesce
        self._ready_grace = ready_grace
        self._backoff_initial = backoff_initial
        self._backoff_max = backoff_max
        self._stop_timeout = stop_timeout
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._wait = wait_fn or self._stop.wait
        self._proc = None
        self._started_at = None
        self._seen_event = False
        self._ever_failed = False
        self._reconciled_conn = False
        self._pending_kinds = set()
        self._pending_blocks = set()
        self._pending_since = None
        self._thread = None
        self._closed = False

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()

    def start(self):
        """Start the background event reader thread once."""
        with self._lock:
            if self._closed or self._thread is not None:
                return
            thread = threading.Thread(
                target=self._run,
                name="rex-board-events",
                daemon=True,
            )
            self._thread = thread
            thread.start()

    def update_scope(self, scope):
        """Update the active WatchScope used for filtering incoming events."""
        with self._lock:
            self._scope = scope

    def _spawn(self):
        if self._stop.is_set():
            return None
        try:
            proc = self._popen(
                list(EVENTS_CMD),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
            )
        except OSError:
            return None
        with self._lock:
            if self._stop.is_set():
                cancelled = True
            else:
                self._proc = proc
                self._started_at = self._clock()
                self._seen_event = False
                self._reconciled_conn = False
                cancelled = False
        if cancelled:
            self._reap(proc)
            return None
        return proc

    def _run(self):
        backoff = self._backoff_initial
        while not self._stop.is_set():
            proc = self._spawn()
            if proc is None:
                if self._stop.is_set():
                    break
                with self._lock:
                    self._ever_failed = True
                if self._wait(backoff):
                    break
                backoff = min(backoff * 2, self._backoff_max)
                continue

            healthy = False
            try:
                stdout = proc.stdout
                while not self._stop.is_set() and stdout is not None:
                    line = stdout.readline()
                    if not line:
                        break
                    event = parse_event(line)
                    if event is None:
                        continue
                    self._handle_event(event)
                    healthy = True
            except (OSError, ValueError):
                pass
            finally:
                with self._lock:
                    if (
                        not healthy
                        and self._started_at is not None
                        and self._clock() - self._started_at >= self._ready_grace
                    ):
                        healthy = True
                    self._proc = None
                    self._started_at = None
                    self._seen_event = False
                    self._reconciled_conn = False
                    if not self._stop.is_set():
                        self._ever_failed = True
                self._reap(proc)

            if self._stop.is_set():
                break
            if healthy:
                backoff = self._backoff_initial
            if self._wait(backoff):
                break
            backoff = min(backoff * 2, self._backoff_max)

    share_views = False

    def _handle_event(self, event):
        with self._lock:
            self._seen_event = True
            kinds, blocks = classify_event(event, self._scope)
            # Publish per-session invalidations even when the leader watches another window.
            if self.share_views and event.get("type") == "session_event":
                payload = event.get("payload")
                sid = payload.get("session_id") if isinstance(payload, dict) else None
                if isinstance(sid, str) and sid.startswith("session:") and sid not in self._pending_kinds:
                    remote = self._scope._replace(member_session=sid, member_window=None, member_sidebar=None)
                    if "member" in classify_event(event, remote)[0]:
                        kinds.add(sid)
            if kinds:
                self._queue_locked(kinds, blocks, self._clock())

    def _queue_locked(self, kinds, blocks, now):
        if not self._pending_kinds:
            self._pending_since = now
        self._pending_kinds.update(kinds)
        self._pending_blocks.update(blocks)

    def _is_online_locked(self, now):
        if self._proc is None or self._started_at is None:
            return False
        if self._proc.poll() is not None:
            return False
        return self._seen_event or (now - self._started_at >= self._ready_grace)

    def poll(self):
        """Return (online, due_kinds, priority_blocks) after coalescing."""
        now = self._clock()
        with self._lock:
            online = self._is_online_locked(now)
            if online and self._ever_failed and not self._reconciled_conn:
                self._reconciled_conn = True
                reconnect_kinds = set()
                if self._scope.target_blocks or self._scope.target_sessions:
                    reconnect_kinds.add("targets")
                if self._scope.sample_blocks:
                    reconnect_kinds.add("sample")
                if self._scope.member_session:
                    reconnect_kinds.add("member")
                if reconnect_kinds:
                    self._queue_locked(reconnect_kinds, (), now)
            if (
                self._pending_kinds
                and self._pending_since is not None
                and now - self._pending_since >= self._coalesce
            ):
                kinds = frozenset(self._pending_kinds)
                blocks = frozenset(self._pending_blocks)
                self._pending_kinds.clear()
                self._pending_blocks.clear()
                self._pending_since = None
                return online, kinds, blocks
            return online, frozenset(), frozenset()

    def _reap(self, proc):
        try:
            if proc.poll() is None:
                try:
                    proc.terminate()
                except OSError:
                    pass
                try:
                    proc.wait(timeout=self._stop_timeout)
                except subprocess.TimeoutExpired:
                    try:
                        proc.kill()
                    except OSError:
                        pass
                    try:
                        proc.wait(timeout=self._stop_timeout)
                    except (OSError, subprocess.TimeoutExpired):
                        pass
            else:
                try:
                    proc.wait(timeout=0)
                except (OSError, subprocess.TimeoutExpired):
                    pass
        finally:
            stdout = getattr(proc, "stdout", None)
            if stdout is not None:
                try:
                    stdout.close()
                except (OSError, ValueError):
                    pass

    def close(self):
        """Stop the subscriber thread and terminate/reap any active subprocess."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._stop.set()
            proc = self._proc
            thread = self._thread

        if proc is not None:
            try:
                proc.terminate()
            except OSError:
                pass

        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=self._stop_timeout)
            if thread.is_alive():
                with self._lock:
                    cur_proc = self._proc or proc
                if cur_proc is not None:
                    try:
                        cur_proc.kill()
                    except OSError:
                        pass
                thread.join(timeout=self._stop_timeout)

        with self._lock:
            cur_proc = self._proc
            self._proc = None
        if cur_proc is not None:
            self._reap(cur_proc)
