from concurrent.futures import Future
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import board_feed as feed
sys.path.pop(0)


class FeedTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.endpoint = "unix:///local"
        self.clock = self.enterContext(patch.object(feed.time, "monotonic", return_value=10.0))
        self.reader = self.enterContext(patch.object(feed.events, "EventStream"))
        self.reader.return_value.poll.return_value = True, (), ()
        self.row = dict(endpoint=self.endpoint, member="block:test", task="R1", scope="private")
        self.leader = self.open()
        self.leader.poll()
        self.leader.publish_targets([self.row], {"R1": "present"})
        self.other = self.open()
        self.other.poll()

    def open(self):
        store = feed.Shared(self.root, self.endpoint)
        return self.enterContext(feed.SidebarFeed(store, self.endpoint))

    def test_legacy_leader_does_not_suppress_receipt_events(self):
        with patch.dict(feed.data.life, ROOT=self.root), patch.object(feed.data, "_endpoint", return_value=self.endpoint):
            leader = self.enterContext(feed.connect())
            leader.poll()
            follower = self.enterContext(feed.connect())
            follower.poll()
            self.assertIsNotNone(leader.stream)
            self.assertIsNone(follower.stream)
            self.assertEqual(self.reader.call_count, 2)

    def test_one_reader_snapshot_and_takeover(self):
        self.assertEqual(self.reader.call_count, 1)
        self.assertTrue(self.other.following)
        self.assertEqual(self.other.consume([self.row], 1), {"R1": "present"})
        self.assertIsNone(self.other.consume([self.row], 1))
        self.assertNotIn("private", self.other.store.data_path.read_text())
        self.leader.publish_targets([self.row], {"R1": "closed"})
        self.clock.return_value = 11
        self.leader.publish_targets([self.row], {"R1": "closed"})
        self.other.poll()
        self.assertEqual(self.other.consume([self.row], 1), {"R1": "closed"})
        self.assertEqual(self.other.consume([dict(self.row, endpoint="unix:///other")], 2), {"R1": "unknown"})
        self.leader.__exit__(None, None, None)
        self.clock.return_value = 12
        self.assertIn("targets", self.other.poll()[1])
        self.assertFalse(self.other.following)
        self.assertEqual(self.reader.call_count, 2)

    def test_stalled_leader_or_bad_snapshot_allows_direct_queries(self):
        self.clock.return_value = 15
        self.assertFalse(self.other.poll()[0])
        self.assertFalse(self.other.following)
        self.leader.store.publish({"states": []})
        self.other.poll()
        self.assertFalse(self.other.following)
        self.leader.publish_targets([self.row], {"R1": "closed"})
        self.other.poll()
        self.assertTrue(self.other.following)
        self.assertEqual(self.reader.call_count, 1)

    def test_follower_session_focus_event_survives_coalescing(self):
        self.other.update_scope(feed.events.WatchScope(member_session="session:other"))
        self.clock.return_value = 11
        self.reader.return_value.poll.return_value = True, {"session:other"}, ()
        self.leader.poll()
        self.assertIn("member", self.other.poll()[1])
        self.assertNotIn("member", self.other.poll()[1])


    def test_receipt_events_and_bounded_catchup_for_new_tasks_only(self):
        row = dict(self.row, cli="codex", state="acknowledged", auto_receipt=True)
        rows = [row, dict(row, task="old", member="block:old", auto_receipt=False),
                dict(row, task="finished", member="block:finished", state="reported")]
        targets = {r["task"]: "present" for r in rows}
        scope = feed.events.build_scope(rows, targets, sidebar=True)
        self.assertEqual(scope.sample_blocks, {row["member"]})
        checks = feed.ReceiptChecks()
        self.assertIs(checks.poll(rows, targets, (), True, 1), row)
        checks.job = Future()
        checks.job.set_exception(ImportError("Installation in progress"))
        self.assertIsNone(checks.poll(rows, targets, (), True, 2))
        self.assertIs(checks.poll(rows, targets, [row["member"]], True, 3), row)
        self.assertIs(checks.poll(rows, targets, (), False, 4), row)
        self.assertIs(checks.poll(rows, targets, (), True, 5), row)
        self.assertIs(checks.poll(rows, targets, (), True, 36), row)
        targets["R1"] = "closed"
        self.assertIsNone(checks.poll(rows, targets, [row["member"]], True, 37))
