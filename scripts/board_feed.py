"""Share one event reader and global pane lookup among local sidebars."""

import time

import board_data as data
import board_events as events
from board_shared import Shared


def connect():
    return SidebarFeed(None, None)


class SidebarFeed:
    def __init__(self, store, endpoint):
        self.store = store
        self.endpoint = endpoint
        self.scope = events.WatchScope()
        self.stream = None
        self.following = False
        self.snapshot = None
        self.received = None
        self.views = {}
        self.published = 0
        self.updated = 0
        self.states = {}
        self.online = False
        self.next_election = 0

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        try:
            if self.stream:
                self.stream.close()
        finally:
            if self.store:
                self.store.close()

    def update_scope(self, scope):
        self.scope = scope
        if self.stream:
            self.stream.update_scope(scope)

    def poll(self):
        now = time.monotonic()
        if not self.stream:
            try:
                if not self.store:
                    if now < self.next_election:
                        return False, (), ()
                    self.next_election = now + 5
                    endpoint = data._endpoint(now + data.TIMEOUT)
                    data.require(isinstance(endpoint, str) and endpoint.startswith("unix://"), "Local Rex required")
                    self.endpoint = endpoint
                    # Older leaders do not forward terminal events. Keep their open windows intact.
                    self.store = Shared(data.life["ROOT"], "receipts-v1:" + endpoint)
                    self.next_election = 0
                if now < self.next_election:
                    return self._follow(now)
                if not self.store.try_lead():
                    self.next_election = now + .3
                    return self._follow(now)
            except data.life["ERRORS"]:
                # Keep polling locally if the shared directory is unavailable.
                self.snapshot = None
                self.following = False
                return False, (), ()
            self.stream = events.EventStream()
            self.stream.share_views = True
            self.stream.update_scope(self.scope)
            self.stream.start()
            self.following = False
            self.snapshot = None
            self.published = 0
        online, due, dirty = self.stream.poll()
        changes = set(due)
        if not self.published:
            changes.update(("targets", "member"))
        for key in due:
            if key.startswith("session:"):
                self.views[key] = now
        if now - self.published >= 1 or due or online != self.online:
            self.online = online
            self._publish(now)
        return online, changes, dirty

    def _publish(self, now):
        self.views = {k: v for k, v in self.views.items() if now - v <= events.COMPENSATE_REFRESH}
        try:
            self.store.publish(dict(at=now, online=self.online, views=self.views,
                                    updated=self.updated, states=self.states))
        except OSError:
            # Followers fall back to querying Rex when the heartbeat expires.
            pass
        self.published = now

    def publish_targets(self, tasks, states):
        if self.stream:
            self.states = {r["member"]: states[r["task"]] for r in tasks
                           if r.get("endpoint") == self.endpoint and r["task"] in states}
            self.updated = time.monotonic()
            self._publish(self.updated)

    def _follow(self, now):
        snap = self.store.read()
        if self.following and snap is self.snapshot and 0 <= now - snap["at"] <= 3:
            return snap["online"], (), ()
        self.following = False
        if not isinstance(snap, dict):
            return False, (), ()
        if (not all(type(snap.get(k)) in (float, int) for k in ("at", "updated"))
                or not 0 <= now - snap["at"] <= 3 or type(snap.get("online")) is not bool
                or not isinstance(snap.get("views"), dict) or not isinstance(snap.get("states"), dict)
                or any(v not in ("present", "closed", "unknown") for v in snap["states"].values())):
            return False, (), ()
        session = self.scope.member_session
        changed = not self.snapshot or self.snapshot["views"].get(session) != snap["views"].get(session)
        self.snapshot = snap
        # An initial empty publication reserves time for the first lookup.
        self.following = not snap["updated"] or 0 <= now - snap["updated"] <= events.COMPENSATE_REFRESH + 5
        return snap["online"] and self.following, ("member",) if changed else (), ()

    def consume(self, tasks, stamp):
        if not self.following or not self.snapshot["updated"]:
            self.received = None
            return None
        key = (self.snapshot["updated"], stamp)
        if self.received == key:
            return None
        self.received = key
        states = self.snapshot["states"]
        return {r["task"]: states.get(r["member"], "unknown") if r.get("endpoint") == self.endpoint
                else "unknown" for r in tasks}


class ReceiptChecks:
    """Coalesce changed panes and process one ticket at a time off the UI thread."""

    def __init__(self):
        self.queue = {}
        self.job = None
        self.known = set()
        self.next_check = 0
        self.online = False

    def poll(self, tasks, targets, dirty, online, now):
        if self.job and self.job.done():
            try:
                self.job.result()
            except data.ERRORS + (ImportError, AttributeError, RuntimeError):
                # Retry on the next pane event or compensation tick.
                pass
            self.job = None
        active = {r["task"]: r for r in tasks if data.board_common.receipt_candidate(r)
                  and targets.get(r["task"]) == "present"}
        if now >= self.next_check or online != self.online:
            self.known.clear()
            self.next_check = now + events.COMPENSATE_REFRESH
        self.online = online
        for ticket, row in active.items():
            if ticket not in self.known or row["member"] in dirty:
                self.queue[ticket] = None
        self.known = set(active)
        while not self.job and self.queue:
            ticket = next(iter(self.queue))
            del self.queue[ticket]
            if ticket in active:
                return active[ticket]
        return None


def check_receipt(row):
    # Keep lifecycle and CLI dependencies out of the idle sidebar.
    from task import reconcile
    reconcile(row)
