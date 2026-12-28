import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import board_shared


class SharedTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        self.root = self.home / "shared"
        self.a = board_shared.Shared(self.root, "unix:///a")
        self.b = board_shared.Shared(self.root, "unix:///a")
        self.other = board_shared.Shared(self.root, "unix:///b")
        for item in (self.a, self.b, self.other):
            self.addCleanup(item.close)

    def test_lock_election_handoff_and_single_publisher(self):
        self.assertTrue(self.a.try_lead())
        self.assertTrue(self.a.try_lead())
        self.assertFalse(self.b.try_lead())
        with self.assertRaisesRegex(ValueError, "leader"):
            self.b.publish(dict(seq=1))
        self.a.publish(dict(seq=1))
        self.assertEqual(self.b.read(), dict(seq=1))
        self.a.close()
        self.a.close()
        with self.assertRaisesRegex(ValueError, "leader"):
            self.a.publish(dict(seq=2))
        self.assertTrue(self.b.try_lead())
        self.assertFalse(self.a.try_lead())
        self.b.publish(dict(seq=2))
        self.assertEqual(self.a.read(), dict(seq=2))

    def test_endpoint_isolation_and_permissions(self):
        self.assertTrue(self.a.try_lead())
        self.assertTrue(self.other.try_lead())
        self.assertNotEqual(self.a.lock_path, self.other.lock_path)
        self.assertNotEqual(self.a.data_path, self.other.data_path)
        pending = self.a.data_path.with_name(self.a.data_path.name + ".new")
        pending.write_text("{}")
        os.chmod(pending, 0o644)
        self.a.publish(dict(owner="a"))
        self.assertFalse(pending.exists())
        self.assertIsNone(self.other.read())
        self.assertEqual(self.root.stat().st_mode & 0o777, 0o700)
        for path in (self.a.lock_path, self.a.data_path, self.other.lock_path):
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_read_reuses_unchanged_file_and_reloads_replacements(self):
        self.assertTrue(self.a.try_lead())
        self.a.publish(dict(seq=1))
        first = self.a.read()
        with patch.object(board_shared.json, "loads", wraps=json.loads) as loads:
            second = self.a.read()
            self.assertIs(second, first)
            self.assertEqual(loads.call_count, 0)
            self.a.publish(dict(seq=2))
            third = self.a.read()
            self.assertEqual(third, dict(seq=2))
            self.assertEqual(loads.call_count, 1)
        self.assertIsNot(third, first)

    def test_missing_or_corrupt_snapshot_reads_none(self):
        self.assertIsNone(self.a.read())
        self.assertTrue(self.a.try_lead())
        self.a.data_path.write_text("{")
        os.chmod(self.a.data_path, 0o600)
        self.assertIsNone(self.a.read())
        self.assertIsNone(self.a.read())
        self.a.publish(dict(seq=1))
        self.assertEqual(self.a.read(), dict(seq=1))

    def test_insecure_directory_or_symlink_is_rejected(self):
        loose = self.home / "loose"
        loose.mkdir(mode=0o755)
        with self.assertRaisesRegex(ValueError, "private"):
            board_shared.Shared(loose, "unix:///a").try_lead()
        target = self.home / "target"
        target.mkdir(mode=0o700)
        link = self.home / "link"
        link.symlink_to(target)
        with self.assertRaisesRegex(ValueError, "private"):
            board_shared.Shared(link, "unix:///a").try_lead()
        with self.assertRaisesRegex(ValueError, "private"):
            board_shared.Shared(link, "unix:///a").read()

    def test_oserror_propagates_and_payload_is_object(self):
        self.assertTrue(self.a.try_lead())
        with self.assertRaisesRegex(ValueError, "JSON object"):
            self.a.publish([1])
        with patch.object(board_shared.os, "open", side_effect=PermissionError("denied")):
            with self.assertRaises(PermissionError):
                self.a.read()
        self.a.close()


if __name__ == "__main__":
    unittest.main()
