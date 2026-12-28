import hashlib
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Barrier
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from importlib.util import module_from_spec, spec_from_file_location
from io import StringIO
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import Mock, patch

from scripts import codex_titles as titles
from scripts import identity

if __package__:
    from .test_release_team import RexFixture, life, SID, BID
else:
    from test_release_team import RexFixture, life, SID, BID

spec = spec_from_file_location("identity_task", Path(life.__file__).with_name("task.py"))
task = module_from_spec(spec)
spec.loader.exec_module(task)

PROMPT = "[R1] You are the titles worker. Preserve session and layout. Report only here."
DIGEST = hashlib.sha256(PROMPT.encode("utf-8")).hexdigest()
TID = "00000000-0000-0000-0000-000000000012"
TID2 = "00000000-0000-0000-0000-000000000013"
UPPER_TID = "00000000-0000-0000-0000-00000000000A"
ENDPOINT = "unix:///rex"


def threads_db(message, created, *, cwd="/repo", tid=TID, copies=1, archived=0):
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE threads(id,originator,cwd,first_user_message,created_at,name,archived)")
    db.executemany("INSERT INTO threads VALUES(?,?,?,?,?,?,?)",
                   [(tid, "codex-tui", cwd, message, created, None, archived)] * copies)
    return db


class VerifyTests(unittest.TestCase):
    def setUp(self):
        self.row = dict(task="R1", cli="codex", session=SID, member=BID, pid=11, thread_id=TID)
        self.record = dict(chosen=True, program="codex", owner=dict(pid=11),
                           command=["codex", "resume", TID])
        self.read = self.enterContext(patch.object(identity, "read"))
        self.read.return_value = json.dumps(dict(records=[self.record]))

    def test_bound_codex_requires_the_one_chosen_matching_record(self):
        self.assertEqual(identity.verify(self.row, 99), self.record)
        self.read.assert_called_once_with(99, "block", "call", "-s", SID, "-b", BID,
                                          "program_resume_records")
        bad = [
            dict(records=[]),
            dict(records=[dict(self.record, chosen=False)]),
            dict(records=[self.record, dict(self.record, owner=dict(pid=12))]),
            dict(records=[dict(self.record, chosen="yes")]),
            dict(records=[dict(self.record, owner=dict(pid=12))]),
            dict(records=[dict(self.record, owner=None)]),
            dict(records=[dict(self.record, command=["codex", "resume", "other"])]),
            dict(records=[dict(self.record, command=["codex", "--resume", TID])]),
            dict(records=[dict(self.record, command=["claude", "resume", TID])]),
            dict(records=[dict(self.record, command=["codex", "resume", TID, "--model", "x"])]),
            dict(records="missing"),
            dict(records=[None]),
        ]
        for payload in bad:
            with self.subTest(payload=payload):
                self.read.return_value = json.dumps(payload)
                with self.assertRaises(ValueError):
                    identity.verify(self.row, 99)

    def test_no_daemon_is_an_exact_codex_suffix_only(self):
        for cli, action, suffix, allowed in [
            ("codex", "resume", ["--no-daemon"], True),
            ("codex", "resume", ["--no-daemon", "--no-daemon"], False),
            ("codex", "resume", ["--no-daemon", "--remote", "unix://"], False),
            ("codex", "resume", ["--no-daemon=true"], False),
            ("claude", "--resume", ["--no-daemon"], False),
        ]:
            record = dict(self.record, program=cli, command=[cli, action, TID, *suffix])
            self.read.return_value = json.dumps(dict(records=[record]))
            row = dict(self.row, cli=cli)
            if allowed:
                self.assertEqual(identity.capture(row, 99), TID)
                self.assertEqual(identity.verify(row, 99), record)
            else:
                with self.assertRaises(ValueError):
                    identity.capture(row, 99)

    def test_unbound_rows_skip_the_check(self):
        row = dict(self.row)
        del row["thread_id"]
        self.assertIsNone(identity.verify(row, 99))
        self.assertIsNone(identity.verify(dict(self.row, thread_id=None), 99))
        self.read.assert_not_called()
        for change in (dict(thread_id=""), dict(thread_id=12), dict(cli="claude")):
            with self.assertRaises(ValueError):
                identity.verify(dict(self.row, **change), 99)

    def test_read_only_resume_may_tolerate_missing_records_but_not_conflicts(self):
        for records in ([], [dict(self.record, chosen=False)]):
            self.read.return_value = json.dumps(dict(records=records))
            self.assertIsNone(identity.verify(self.row, 99, allow_missing=True))
            with self.assertRaises(ValueError):
                identity.verify(self.row, 99)
        self.read.return_value = json.dumps(dict(records=[self.record, dict(self.record)]))
        with self.assertRaises(ValueError):
            identity.verify(self.row, 99, allow_missing=True)


def identity_row(**changes):
    row = dict(task="R1", cli="codex", session=SID, member=BID, endpoint=ENDPOINT,
               pid=11, name="codex", path="/bin/codex", cwd="/repo")
    row.update(changes)
    return row


def resume_record(cli, conversation_id, pid=11, **changes):
    command = [cli, "resume" if cli == "codex" else "--resume", conversation_id]
    record = dict(chosen=True, program=cli, owner=dict(pid=pid), command=command)
    record.update(changes)
    return record


class CaptureTests(unittest.TestCase):
    def setUp(self):
        self.row = identity_row()
        self.read = self.enterContext(patch.object(identity, "read"))

    def payload(self, records):
        self.read.return_value = json.dumps({"records": records})

    def test_capture_returns_canonical_uuid_for_each_supported_cli(self):
        for cli in ("codex", "claude", "agy"):
            with self.subTest(cli=cli):
                row = identity_row(cli=cli)
                self.payload([resume_record(cli, TID, pid=row["pid"])])
                self.assertEqual(identity.capture(row, 99), TID)
                self.read.assert_called_with(99, "block", "call", "-s", SID, "-b", BID,
                                             "program_resume_records")

    def test_exact_foreground_executable_path_only(self):
        self.payload([resume_record("codex", TID, command=["/bin/codex", "resume", TID])])
        self.assertEqual(identity.capture(self.row, 99), TID)
        with self.assertRaises(ValueError):
            identity.capture(dict(self.row, path="/other/codex"), 99)

    def test_capture_returns_none_when_no_chosen_record_exists(self):
        for records in ([], [resume_record("codex", TID, chosen=False)], [{"chosen": "yes"}]):
            with self.subTest(records=records):
                self.payload(records)
                self.assertIsNone(identity.capture(self.row, 99))

    def test_capture_rejects_ambiguous_or_untrusted_chosen_records(self):
        good = resume_record("codex", TID)
        bad_payloads = [
            dict(records=[good, dict(good)]),
            dict(records="missing"),
            dict(records=[dict(good, owner=dict(pid=12))]),
            dict(records=[dict(good, owner=None)]),
            dict(records=[dict(good, program="claude")]),
            dict(records=[dict(good, command=["codex", "--resume", TID])]),
            dict(records=[dict(good, command=["codex", "resume", TID, "--model", "x"])]),
            dict(records=[dict(good, command=["codex", "resume", UPPER_TID])]),
            dict(records=[dict(good, command=["codex", "resume", "other"])]),
            dict(records=[dict(good, command="codex resume " + TID)]),
        ]
        for payload in bad_payloads:
            with self.subTest(payload=payload):
                self.read.return_value = json.dumps(payload)
                with self.assertRaises(ValueError):
                    identity.capture(self.row, 99)
        for cli in ("claude", "agy"):
            with self.subTest(cli=cli):
                row = identity_row(cli=cli)
                self.payload([resume_record(cli, TID, command=[cli, "resume", TID])])
                with self.assertRaises(ValueError):
                    identity.capture(row, 99)
        with self.assertRaises(ValueError):
            identity.capture(identity_row(cli="omp"), 99)


class BindTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())) / "state"
        self.enterContext(patch.object(identity, "ROOT", self.root))

    def occupants(self):
        return json.loads((self.root / "occupants.json").read_text())

    def test_bind_is_atomic_idempotent_and_writes_the_row_in_place(self):
        row = identity_row()
        self.assertIs(identity.bind(row, TID, self.root), row)
        self.assertEqual((row["conversation_id"], row["generation"]), (TID, 1))
        path = self.root / "occupants.json"
        self.assertEqual(path.stat().st_mode & 0o077, 0)
        self.assertEqual(len(self.occupants()), 1)
        self.assertEqual(list(self.root.glob(".*.tmp")), [])

        snapshot = self.occupants()
        self.assertEqual(identity.bind(row, TID, self.root)["generation"], 1)
        self.assertEqual(self.occupants(), snapshot)

        failed = identity_row()
        with patch.object(identity.os, "replace", side_effect=OSError("disk")):
            with self.assertRaises(OSError):
                identity.bind(failed, TID2, self.root)
        self.assertEqual(self.occupants(), snapshot)
        self.assertEqual(list(self.root.glob(".*.tmp")), [])
        self.assertNotIn("conversation_id", failed)
        self.assertNotIn("generation", failed)

    def test_bind_bumps_generation_on_process_or_conversation_change(self):
        row = identity_row()
        identity.bind(row, TID, self.root)
        switched = identity_row()
        identity.bind(switched, TID2, self.root)
        self.assertEqual((row["generation"], switched["generation"]), (1, 2))

        restarted = identity_row(pid=12)
        identity.bind(restarted, TID2, self.root)
        self.assertEqual(restarted["generation"], 3)
        for change in (dict(pid=13), dict(name="other"), dict(path="/other/codex"), dict(cwd="/other"),
                       dict(cli="claude")):
            with self.subTest(change=change):
                nxt = identity_row(**change)
                identity.bind(nxt, TID2, self.root)
                previous = self.occupants()[identity._occupant_key(ENDPOINT, SID, BID)]["generation"]
                self.assertGreater(previous, restarted["generation"])

    def test_bind_generations_are_scoped_by_endpoint_session_and_member(self):
        identity.bind(identity_row(), TID, self.root)
        for change in (dict(endpoint="unix:///other"), dict(session="session:other"),
                       dict(member="block:other")):
            row = identity_row(**change)
            identity.bind(row, TID, self.root)
            self.assertEqual(row["generation"], 1, change)
        self.assertEqual(len(self.occupants()), 4)

    def test_bind_rejects_invalid_identity_and_keeps_the_row_unchanged(self):
        bad = [
            ("not-a-uuid", {}), (UPPER_TID, {}), (TID.replace("-", ""), {}), (12, {}),
            (TID, dict(cli="omp")), (TID, dict(cli=None)),
            (TID, dict(endpoint="")), (TID, dict(session=None)), (TID, dict(member=12)),
            (TID, dict(pid=0)), (TID, dict(pid=True)), (TID, dict(pid="11")),
        ]
        for cid, change in bad:
            with self.subTest(cid=cid, change=change):
                row = identity_row(**change)
                before = dict(row)
                with self.assertRaises(ValueError):
                    identity.bind(row, cid, self.root)
                self.assertEqual(row, before)
        self.root.mkdir(parents=True)
        (self.root / "occupants.json").write_text("[]")
        with self.assertRaises(ValueError):
            identity.bind(identity_row(), TID, self.root)


class BoundVerifyTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())) / "state"
        self.enterContext(patch.object(identity, "ROOT", self.root))
        self.read = self.enterContext(patch.object(identity, "read"))
        self.row = identity_row()
        identity.bind(self.row, TID, self.root)
        self.record = resume_record("codex", TID, pid=self.row["pid"])
        self.read.return_value = json.dumps(dict(records=[self.record]))

    def test_bound_row_checks_current_generation_and_resume_record(self):
        self.assertEqual(identity.verify(self.row, 99), self.record)
        self.read.assert_called_once_with(99, "block", "call", "-s", SID, "-b", BID,
                                          "program_resume_records")
        changed = dict(self.record, command=["codex", "resume", TID2])
        self.read.return_value = json.dumps(dict(records=[changed]))
        with self.assertRaisesRegex(ValueError, "会话已切换"):
            identity.verify(self.row, 99)

    def test_same_pid_switch_blocks_the_previous_generation(self):
        old = dict(self.row)
        switched = identity_row()
        identity.bind(switched, TID2, self.root)
        self.read.return_value = json.dumps(dict(records=[resume_record("codex", TID)]))
        for row in (old,):
            with self.assertRaises(ValueError):
                identity.verify(row, 99)
            with self.assertRaises(ValueError):
                identity.verify(row, 99, allow_missing=True)
        self.read.return_value = json.dumps(dict(records=[resume_record("codex", TID2)]))
        self.assertEqual(identity.verify(switched, 99)["command"][-1], TID2)

    def test_bound_claude_and_agy_rows_verify_their_exact_command(self):
        for cli in ("claude", "agy"):
            with self.subTest(cli=cli):
                row = identity_row(cli=cli)
                identity.bind(row, TID, self.root)
                record = resume_record(cli, TID, pid=row["pid"])
                self.read.return_value = json.dumps(dict(records=[record]))
                self.assertEqual(identity.verify(row, 99), record)
                self.read.return_value = json.dumps(dict(records=[dict(
                    record, command=[cli, "--resume", TID, "--model", "x"])]))
                with self.assertRaises(ValueError):
                    identity.verify(row, 99)

    def test_bound_row_waits_for_missing_records_only_when_allowed(self):
        for records in ([], [dict(self.record, chosen=False)]):
            self.read.return_value = json.dumps(dict(records=records))
            self.assertIsNone(identity.verify(self.row, 99, allow_missing=True))
            with self.assertRaises(ValueError):
                identity.verify(self.row, 99)
        self.read.return_value = json.dumps(dict(records=[self.record, dict(self.record)]))
        with self.assertRaises(ValueError):
            identity.verify(self.row, 99, allow_missing=True)

    def test_bound_row_accepts_matching_thread_id_and_rejects_mismatch(self):
        row = dict(self.row, thread_id=TID)
        self.assertEqual(identity.verify(row, 99), self.record)
        for change in (dict(thread_id=TID2), dict(cli="claude", thread_id=TID)):
            with self.subTest(change=change):
                with self.assertRaises(ValueError):
                    identity.verify(dict(row, **change), 99)
        legacy = dict(self.row)
        del legacy["conversation_id"], legacy["generation"]
        legacy["thread_id"] = TID
        self.assertEqual(identity.verify(legacy, 99), self.record)

    def test_bound_row_rejects_stale_missing_or_invalid_binding(self):
        for change in (dict(generation=0), dict(generation=True), dict(generation="1"),
                       dict(generation=None), dict(conversation_id="not-a-uuid"),
                       dict(conversation_id=TID2), dict(conversation_id=UPPER_TID),
                       dict(cli="omp"), dict(pid=0),
                       dict(member="block:other"), dict(endpoint="unix:///other")):
            with self.subTest(change=change):
                with self.assertRaises(ValueError):
                    identity.verify(dict(self.row, **change), 99)
        (self.root / "occupants.json").unlink()
        with self.assertRaises(ValueError):
            identity.verify(self.row, 99)


class NameThreadTests(unittest.TestCase):
    def setUp(self):
        self.row = dict(cli="codex", task="R1", cwd="/repo", project="/repo", scope="Focus",
                        created=20, digest=DIGEST)

    def test_rename_failure_still_returns_and_binds_matched_thread(self):
        for error in (RuntimeError("rejected"), TimeoutError("slow"), OSError("gone")):
            with self.subTest(error=error):
                db = threads_db(PROMPT, 10)
                with patch.object(titles, "codex_db", return_value=db), \
                        patch.object(titles, "set_name", side_effect=error):
                    match = titles.find_thread(self.row, 10, wait=False)
                    result = titles.name_thread(self.row, {}, match)
                self.assertEqual(result["status"], "rename_failed")
                self.assertEqual(result["thread"], TID)
                self.assertEqual(result["name"], "[Rex] repo · Focus")
                self.assertEqual(result["reason"], type(error).__name__)

    def test_unverified_matches_do_not_return_a_thread(self):
        for db in (threads_db(PROMPT, 10, copies=2), threads_db(PROMPT, 10, archived=1)):
            with patch.object(titles, "codex_db", return_value=db), \
                    patch.object(titles, "set_name") as set_name:
                result = titles.find_thread(self.row, 10, wait=False)
            self.assertEqual(result, {"status": "unverified"})
            self.assertNotIn("thread", result)
            set_name.assert_not_called()


class TaskFixture(RexFixture):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(task, "life", vars(life)))
        self.enterContext(patch.dict(task.identity["verify"].__globals__, ROOT=life.ROOT, read=self.rex))
        self.enterContext(patch.object(task, "helpers", life.helpers))
        self.enterContext(patch.object(task, "registry", life.registry))
        self.enterContext(patch.object(task, "load_records", life.load_records))
        self.enterContext(patch.object(task, "read", life.read))

    def write(self, name, data):
        life.ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
        (life.ROOT / name).write_text(json.dumps(data))

    def read_tasks(self):
        return json.loads((life.ROOT / "tasks.json").read_text())

    def row(self, **fields):
        row = dict(task="R1", member=BID, session=SID, project=os.getcwd(), state="submitted",
                   digest="d", cli="codex", team="team", role="api", scope="Work", check="Check",
                   writes=[], created=1, endpoint=self.endpoint, pid=self.proc["pid"],
                   name=self.proc["name"], path=self.proc["path"], cwd=self.proc["cwd"])
        row.update(fields)
        return row


class BindingTests(TaskFixture):
    def receipt(self, row):
        start = dict(team=row["team"], session=row["session"], role=row["role"],
                     started=row["created"], task=row["task"])
        self.write("codex-starts.json", {BID: start})
        return start

    def test_bind_saves_thread_and_never_overwrites_existing_value(self):
        row = self.row()
        self.write("tasks.json", {"R1": row})
        naming = {"status": "named", "thread": TID, "name": "title"}
        snapshot = dict(row)
        self.assertTrue(task.bind_thread(snapshot, naming, self.receipt(row)))
        self.assertEqual(self.read_tasks()["R1"]["thread_id"], TID)
        self.assertEqual(snapshot["thread_id"], TID)

        for existing, allowed in (("other", False), (None, True)):
            stored = dict(row, note="latest")
            if existing is not None:
                stored["thread_id"] = existing
            self.write("tasks.json", {"R1": stored})
            stale = dict(row)
            if allowed:
                self.assertTrue(task.bind_thread(stale, naming, self.receipt(row)))
                saved = self.read_tasks()["R1"]
                self.assertEqual((saved["thread_id"], saved["note"]), (TID, "latest"))
            else:
                with self.assertRaisesRegex(ValueError, "another thread"):
                    task.bind_thread(stale, naming, self.receipt(row))
                self.assertEqual(self.read_tasks()["R1"]["thread_id"], existing)
                self.assertNotIn("thread_id", stale)

    def test_bind_skips_unmatched_and_closed_tickets(self):
        row = self.row()
        self.write("tasks.json", {"R1": row})
        self.assertTrue(task.bind_thread(row, {"status": "unverified"}, self.receipt(row)))
        self.assertNotIn("thread_id", self.read_tasks()["R1"])
        for state in ("accepted", "resolved"):
            self.write("tasks.json", {"R1": dict(row, state=state)})
            with self.assertRaises(ValueError):
                task.bind_thread(dict(row), {"status": "named", "thread": TID}, self.receipt(row))
            self.assertNotIn("thread_id", self.read_tasks()["R1"])

    def test_receipt_revoked_during_lookup_cannot_bind_or_rename(self):
        row = self.row(digest=DIGEST)
        self.write("tasks.json", {"R1": row})
        self.receipt(row)

        def revoke(*args, **kwargs):
            self.write("codex-starts.json", {})
            return dict(status="matched", thread=TID, name=None)

        with patch.dict(task.titles, find_thread=revoke, name_thread=Mock()):
            self.assertIsNone(task.reconcile_codex(row))
            task.titles["name_thread"].assert_not_called()
        self.assertNotIn("thread_id", self.read_tasks()["R1"])

    def test_delayed_binding_precedes_single_rename_and_is_reserved_for_first_ticket(self):
        row = self.row(digest=DIGEST)
        self.write("tasks.json", {"R1": row})
        start = dict(team=row["team"], session=SID, role="api", started=1)
        self.write("codex-starts.json", {BID: start})
        lookup = Mock(side_effect=[{"status": "pending"}, dict(status="matched", thread=TID, name=None)])

        def rename(*args):
            saved = self.read_tasks()["R1"]
            self.assertEqual((saved["conversation_id"], saved["thread_id"], saved["generation"]), (TID, TID, 1))
            self.assertEqual(saved["codex_started_at"], 1)
            self.assertEqual(task.load_records("codex-starts.json")[0], {})
            return {"status": "named"}

        with patch.dict(task.titles, find_thread=lookup, name_thread=Mock(side_effect=rename)):
            self.assertEqual(task.reconcile_codex(row)["status"], "pending")
            self.assertIsNone(task.reconcile_codex(dict(row, task="R2")))
            self.assertEqual(task.reconcile_codex(dict(row))["status"], "named")
            self.assertIsNone(task.reconcile_codex(row))
            task.titles["name_thread"].assert_called_once()
        self.assertEqual([call.kwargs["wait"] for call in lookup.call_args_list], [True, False])

    def test_concurrent_reconciliation_consumes_one_naming_permit(self):
        row = self.row(digest=DIGEST)
        self.write("tasks.json", {"R1": row})
        self.receipt(row)
        both_read = Barrier(2, timeout=5)

        def lookup(*args, **kwargs):
            both_read.wait()
            return dict(status="matched", thread=TID, name=None)

        rename = Mock(return_value={"status": "named"})
        with patch.dict(task.titles, find_thread=lookup, name_thread=rename), ThreadPoolExecutor(2) as pool:
            results = list(pool.map(task.reconcile_codex, [dict(row), dict(row)]))
        self.assertCountEqual(results, [None, {"status": "named"}])
        rename.assert_called_once()
        saved = self.read_tasks()["R1"]
        self.assertEqual((saved["conversation_id"], saved["generation"]), (TID, 1))

    def test_late_match_cannot_claim_another_open_legacy_thread(self):
        row = self.row(digest=DIGEST)
        other = self.row(task="R2", member="another-block", thread_id=TID, state="uncertain")
        self.write("tasks.json", {"R1": row, "R2": other})
        self.receipt(row)
        with patch.dict(task.titles, find_thread=Mock(return_value=dict(status="matched", thread=TID, name=None)),
                        name_thread=Mock()):
            self.assertEqual(task.reconcile_codex(row)["status"], "conflict")
            task.titles["name_thread"].assert_not_called()
        saved = self.read_tasks()
        self.assertNotIn("conversation_id", saved["R1"])
        self.assertTrue(saved["R1"]["codex_binding_conflict"])
        self.assertEqual(saved["R2"], other)
        saved["R2"]["state"] = "accepted"
        self.assertTrue(life.conversation_busy(saved, "codex", TID))
        saved["R1"]["state"] = "resolved"
        self.assertFalse(life.conversation_busy(saved, "codex", TID))

    def test_conflicting_live_uuid_consumes_receipt_without_binding(self):
        row = self.row(digest=DIGEST, state="reported")
        self.write("tasks.json", {"R1": row})
        self.receipt(row)
        rename = Mock()
        with patch.dict(task.titles["find_thread"].__globals__,
                        codex_db=lambda: threads_db(PROMPT, 1, cwd=row["cwd"]), set_name=rename), \
                patch.dict(task.identity, capture=Mock(return_value=TID2)):
            self.assertEqual(task.reconcile_codex(row)["status"], "conflict")
            self.assertIsNone(task.reconcile_codex(row))
            rename.assert_not_called()
        self.assertNotIn("conversation_id", self.read_tasks()["R1"])
        self.assertEqual(task.resume("R1", 0)["live"], "inspect")
        with self.assertRaisesRegex(ValueError, "Conflicting Codex identity"):
            task.record("R1", "accept", note="Confirmed")

    def test_accept_reconciles_unavailable_index_without_overwriting_custom_title(self):
        row = self.row(digest=DIGEST, state="reported")
        self.write("tasks.json", {"R1": row})
        self.receipt(row)
        db = threads_db(PROMPT, 1, cwd=row["cwd"])
        db.execute("UPDATE threads SET name='User title'")
        rename = Mock()
        with patch.dict(task.titles["find_thread"].__globals__,
                        codex_db=Mock(side_effect=[sqlite3.OperationalError(), db]), set_name=rename):
            self.assertEqual(task.reconcile_codex(row)["status"], "index_unavailable")
            accepted = task.record("R1", "accept", note="Verified")
            self.assertEqual((accepted["state"], accepted["conversation_id"]), ("accepted", TID))
            rename.assert_not_called()

    def test_name_new_codex_saves_thread_when_rename_fails(self):
        now = int(time.time())
        row = self.row(created=now)
        prompt = task.message(row, "startup context")
        row["digest"] = hashlib.sha256(prompt.encode()).hexdigest()
        self.write("tasks.json", {"R1": row})
        self.write("codex-starts.json", {BID: dict(team=row["team"], session=row["session"],
                                                   role=row["role"], started=now - 1)})
        db = threads_db(prompt, now, cwd=row["cwd"])
        self.addCleanup(db.close)
        with patch.dict(task.titles["name_thread"].__globals__, codex_db=lambda: db,
                        set_name=Mock(side_effect=RuntimeError("x"))):
            naming = task.reconcile_codex(row)
        self.assertEqual((naming["status"], naming["thread"]), ("rename_failed", TID))
        self.assertEqual(self.read_tasks()["R1"]["thread_id"], TID)
        self.assertEqual(task.load_records("codex-starts.json")[0], {})


class ResumeThreadTests(TaskFixture):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(life.helpers["observe"].__globals__, read_rex=self.rex))
        self.resume_calls = 0
        self.resume_records = []
        self.status["app"] = "codex"
        self.status["state"] = "done"
        self.screen = "› [R1] work\n⏺ [R1 DONE] [result] Ready [/]\n────\n›\n────\nstatus"
        self.row = self.row(thread_id=TID)
        self.record = dict(chosen=True, program="codex", owner=dict(pid=self.row["pid"]),
                           command=["codex", "resume", TID])

    def rex(self, deadline, *args):
        if args and args[-1] == "program_resume_records":
            self.resume_calls += 1
            return json.dumps(dict(records=self.resume_records))
        return super().rex(deadline, *args)

    def test_lagging_resume_record_does_not_block_report_wait(self):
        self.write("tasks.json", {"R1": self.row})
        self.resume_records = []
        with redirect_stdout(StringIO()):
            row = task.resume("R1", 2)
        self.assertEqual((row["live"], row["state"], row["result"]), ("report", "reported", "Ready"))
        self.assertEqual(self.resume_calls, 1)

    def test_matching_record_allows_resume_and_conflict_returns_inspect(self):
        self.write("tasks.json", {"R1": self.row})
        self.resume_records = [self.record]
        row = task.resume("R1", 0)
        self.assertEqual((row["state"], row["live"]), ("reported", "report"))
        for change in (dict(command=["codex", "resume", "other"]),
                       dict(owner=dict(pid=12))):
            self.write("tasks.json", {"R1": self.row})
            self.resume_records = [dict(self.record, **change)]
            row = task.resume("R1", 0)
            self.assertEqual((row["live"], row["state"]), ("inspect", "submitted"))

    def test_unbound_ticket_keeps_original_resume_without_resume_records(self):
        row = dict(self.row)
        del row["thread_id"]
        self.write("tasks.json", {"R1": row})
        result = task.resume("R1", 0)
        self.assertEqual((result["live"], result["state"]), ("report", "reported"))
        self.assertEqual(self.resume_calls, 0)
        self.assertNotIn("thread_id", self.read_tasks()["R1"])

    def test_ordinary_ticket_retries_at_resume_and_report_without_repolling(self):
        for late_report in (False, True):
            with self.subTest(late_report=late_report):
                row = dict(self.row, digest=DIGEST)
                del row["thread_id"]
                self.write("tasks.json", {"R1": row})
                self.write("codex-starts.json", {BID: dict(team=row["team"], session=SID,
                                                           role="api", started=1, task="R1")})
                self.resume_records = [self.record]
                dbs = [threads_db(PROMPT, 1, cwd=row["cwd"])]
                if late_report:
                    dbs.insert(0, threads_db(PROMPT, 1, copies=0))
                rename = Mock()
                with patch.dict(task.titles["find_thread"].__globals__,
                                codex_db=Mock(side_effect=dbs), set_name=rename), \
                        patch.object(task.titles["find_thread"].__globals__["time"], "sleep") as sleep, \
                        redirect_stderr(StringIO()):
                    result = task.resume("R1", 0)
                self.assertEqual((result["state"], result["conversation_id"]), ("reported", TID))
                rename.assert_called_once()
                sleep.assert_not_called()

    def test_startup_resume_binds_thread_even_when_rename_fails(self):
        now = int(time.time())
        row = dict(self.row, delivery="startup", created=now)
        del row["thread_id"]
        prompt = task.message(row, "startup context")
        row["digest"] = hashlib.sha256(prompt.encode()).hexdigest()
        self.write("tasks.json", {"R1": row})
        self.write("codex-starts.json", {BID: dict(team=row["team"], session=row["session"],
                                                   role=row["role"], started=now - 1)})
        db = threads_db(prompt, now, cwd=row["cwd"])
        self.addCleanup(db.close)
        self.resume_records = [self.record]
        with patch.dict(task.titles["name_thread"].__globals__, codex_db=lambda: db,
                        set_name=Mock(side_effect=RuntimeError("x"))), \
                redirect_stderr(StringIO()):
            result = task.resume("R1", 0)
        self.assertEqual((result["thread_id"], result["live"], result["state"]),
                         (TID, "report", "reported"))
        self.assertEqual(self.read_tasks()["R1"]["thread_id"], TID)


if __name__ == "__main__":
    unittest.main()
