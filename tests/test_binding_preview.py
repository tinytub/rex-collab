import hashlib
import sqlite3
import unittest

from scripts.binding_preview import candidate


class PreviewTests(unittest.TestCase):
    def test_unique_exact_candidate_only(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE threads(id, originator, cwd, first_user_message, archived)")
        row = dict(task="R1", cli="codex", cwd="/test", digest=hashlib.sha256(b"[R1] hello").hexdigest())
        db.execute("INSERT INTO threads VALUES('a','codex-tui','/test','[R1] other',0)")
        self.assertEqual(candidate(row, db)[1], "")
        db.execute("INSERT INTO threads VALUES('b','codex-tui','/test','[R1] hello',0)")
        self.assertEqual(candidate(row, db), ("唯一候选", "b"))
        db.execute("INSERT INTO threads VALUES('c','codex-tui','/test','[R1] hello',0)")
        self.assertEqual(candidate(row, db), ("匹配冲突", ""))
        self.assertNotIn("conversation_id", row)
