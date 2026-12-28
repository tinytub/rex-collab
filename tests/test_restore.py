from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
import fcntl
import hashlib
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sqlite3
import sys
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import patch

from scripts import restore

REAL_SUBPROCESS_RUN = subprocess.run

SID_ORIG = "session:00000000-0000-0000-0000-000000000001"
SID_NEW = "session:00000000-0000-0000-0000-000000000002"
BID_ORIG = "block:00000000-0000-0000-0000-000000000011"
BID_NEW = "block:00000000-0000-0000-0000-000000000012"
BID_OTHER = "block:00000000-0000-0000-0000-000000000013"
WID_ORIG = "window:00000000-0000-0000-0000-000000000021"
WID_NEW = "window:00000000-0000-0000-0000-000000000022"
WID_OTHER = "window:00000000-0000-0000-0000-000000000023"

UUID_1 = "11111111-1111-1111-1111-1111111111ab"
UUID_2 = "22222222-2222-2222-2222-2222222222cd"


class FakeRexCluster:
    def __init__(self, endpoint="unix:///tmp/fake-rex.sock"):
        self.endpoint = endpoint
        self.lock = threading.Lock()
        self.sessions = {}
        self.blocks = {}
        self.procs = {}
        self.records = {}
        self.create_calls = []
        self.next_seq = 100
        self.on_create = None
        self.create_error = None
        self.delay_verify_polls = 0
        self.verify_poll_count = 0
        self.override_verify_record = None
        self.override_verify_proc = None
        self.drop_created_on_verify = False

    def add_session(self, sid, label="team-session", windows=None):
        with self.lock:
            self.sessions[sid] = {"session_id": sid, "label": label, "windows": windows or []}

    def add_block(
        self,
        sid,
        wid,
        bid,
        *,
        window_label="dev",
        block_label="api",
        flavor=restore.TERMINAL_FLAVOR,
        proc=None,
        records=None,
        detached=False,
    ):
        with self.lock:
            sess = self.sessions[sid]
            if not detached:
                win = next((w for w in sess["windows"] if w["window_id"] == wid), None)
                if win is None:
                    win = {
                        "window_id": wid,
                        "label": window_label,
                        "layers": [{"kind": "tiled", "blocks": []}],
                    }
                    sess["windows"].append(win)
                win["layers"][0]["blocks"].append(
                    {"block_id": bid, "label": block_label, "flavor": flavor}
                )
            self.blocks[bid] = {
                "session_id": sid,
                "window_id": wid if not detached else None,
                "label": block_label,
                "flavor": flavor,
            }
            if proc is not None:
                self.procs[bid] = proc
            if records is not None:
                self.records[bid] = records

    def _new_uuid(self):
        self.next_seq += 1
        return f"00000000-0000-0000-0000-{self.next_seq:012d}"

    def _handle_create(self, cmd, payload):
        self.create_calls.append((cmd, payload))
        if self.create_error is not None:
            raise self.create_error
        if self.on_create is not None:
            self.on_create(self, cmd, payload)
        if cmd == "session.new_window":
            sid = self._last_sid
            node = payload["layout"]["block"]
            new_wid = "window:" + self._new_uuid()
            new_bid = "block:" + self._new_uuid()
            self._register_created_block(sid, new_wid, new_bid, payload["window_label"], node)
            return {"window_id": new_wid, "block_ids": [new_bid]}
        if cmd == "session.create":
            new_sid = "session:" + self._new_uuid()
            self.sessions[new_sid] = {"session_id": new_sid, "label": payload["label"], "windows": []}
            win_spec = payload["initial_windows"][0]
            node = win_spec["layout"]["block"]
            new_wid = "window:" + self._new_uuid()
            new_bid = "block:" + self._new_uuid()
            self._register_created_block(new_sid, new_wid, new_bid, win_spec["window_label"], node)
            return {
                "session_id": new_sid,
                "initial_windows": [{"window_id": new_wid, "block_ids": [new_bid]}],
            }
        raise AssertionError(f"Unexpected api call: {cmd}")

    def _register_created_block(self, sid, wid, bid, win_label, node):
        sess = self.sessions[sid]
        sess["windows"].append(
            {
                "window_id": wid,
                "label": win_label,
                "layers": [
                    {
                        "kind": "tiled",
                        "blocks": [{"block_id": bid, "label": node["label"], "flavor": node["flavor"]}],
                    }
                ],
            }
        )
        self.blocks[bid] = {
            "session_id": sid,
            "window_id": wid,
            "label": node["label"],
            "flavor": node["flavor"],
        }
        cmd = node["options"]["command"]
        cwd = node["options"]["cwd"]
        cli_name = Path(cmd[0]).name
        pid = 5000 + self.next_seq
        self.procs[bid] = {"pid": pid, "name": cli_name, "path": cmd[0], "cwd": cwd}
        program = {"claude": "claude-code", "agy": "antigravity"}.get(cli_name, cli_name)
        self.records[bid] = [
            {
                "chosen": True,
                "program": program,
                "owner": {"pid": pid, "name": cli_name},
                "command": [cli_name, *cmd[1:]],
                "cwd": cwd,
            }
        ]
        self._last_created_bid = bid

    def run(self, argv, *, input=None, check=True, timeout=None, text=True, stdout=None, stderr=None):
        assert argv[:2] == ["rex", "--autostart=false"], argv
        assert timeout is None or timeout > 0
        args = argv[2:]
        with self.lock:
            if args == ["whoami", "--json"]:
                out = {"endpoint": self.endpoint}
            elif args == ["ls", "--json"]:
                out = {
                    "sessions": [
                        {"session_id": sid, "label": s["label"]} for sid, s in self.sessions.items()
                    ]
                }
            elif args[:2] == ["session", "inspect"]:
                sid = args[2]
                if sid not in self.sessions:
                    raise subprocess.CalledProcessError(1, argv, stderr="missing session")
                s = self.sessions[sid]
                out = {"session_id": sid, "label": s["label"]}
                if s["windows"]:
                    out["windows"] = s["windows"]
            elif args[:2] == ["block", "ls"]:
                sid = args[args.index("-s") + 1]
                if sid not in self.sessions:
                    raise subprocess.CalledProcessError(1, argv, stderr="missing session")
                out = {
                    "blocks": [
                        {"block_id": bid, "label": b["label"], "flavor": b["flavor"]}
                        for bid, b in self.blocks.items()
                        if b["session_id"] == sid
                    ]
                }
            elif args[:2] == ["block", "inspect"]:
                bid = args[2]
                sid = args[args.index("-s") + 1]
                if self.drop_created_on_verify and bid == getattr(self, "_last_created_bid", None):
                    self.blocks.pop(bid, None)
                    raise subprocess.CalledProcessError(1, argv, stderr="block exited")
                b = self.blocks.get(bid)
                if not b or b["session_id"] != sid:
                    raise subprocess.CalledProcessError(1, argv, stderr="missing block")
                out = {
                    "session_id": sid,
                    "block": {
                        "block_id": bid,
                        "window_id": b["window_id"],
                        "label": b["label"],
                    },
                }
            elif args[:2] == ["block", "call"]:
                sid = args[args.index("-s") + 1]
                bid = args[args.index("-b") + 1]
                method = args[-1]
                b = self.blocks.get(bid)
                if not b or b["session_id"] != sid:
                    raise subprocess.CalledProcessError(1, argv, stderr="missing block")
                is_created = bid == getattr(self, "_last_created_bid", None)
                if method == "process":
                    if is_created and self.override_verify_proc is not None:
                        out = {"foreground": self.override_verify_proc}
                    elif is_created and self.verify_poll_count < self.delay_verify_polls:
                        self.verify_poll_count += 1
                        out = {
                            "foreground": {
                                "pid": 9999,
                                "name": "zsh",
                                "path": "/bin/zsh",
                                "cwd": self.procs[bid]["cwd"],
                            }
                        }
                    else:
                        out = {"foreground": self.procs.get(bid)}
                elif method == "program_resume_records":
                    if is_created and self.override_verify_record is not None:
                        out = {"records": self.override_verify_record(self.records[bid][0])}
                    elif is_created and self.verify_poll_count < self.delay_verify_polls:
                        self.verify_poll_count += 1
                        out = {"records": []}
                    else:
                        out = {"records": self.records.get(bid, [])}
                else:
                    raise AssertionError(f"Unexpected block method: {method}")
            elif args[:2] == ["api", "call"]:
                payload = json.loads(input)
                if args[2] == "-s":
                    self._last_sid = args[3]
                    out = self._handle_create(args[4], payload)
                else:
                    out = self._handle_create(args[2], payload)
            else:
                raise AssertionError(f"Unexpected rex command: {args}")
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(out), stderr="")


class RestoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.home = self.tmp / "home"
        self.root = self.home / ".local/state/rex-collab"
        self.workdir = self.tmp / "repo"
        self.workdir.mkdir(parents=True)
        self.bindir = self.tmp / "bin"
        self.bindir.mkdir()
        for cli in ("codex", "claude", "agy"):
            exe = self.bindir / cli
            exe.write_text("#!/bin/sh\n", encoding="utf-8")
            exe.chmod(0o755)
        self.enterContext(patch.object(restore, "ROOT", self.root))
        self.enterContext(patch.object(Path, "home", return_value=self.home))
        self.enterContext(
            patch("shutil.which", side_effect=lambda cmd: str(self.bindir / cmd) if cmd in ("codex", "claude", "agy") else None)
        )
        index = self.home / ".codex"
        index.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(index / "state_5.sqlite")
        db.execute("CREATE TABLE threads(id, archived, cwd)")
        db.executemany("INSERT INTO threads VALUES (?,0,?)", [(cid, str(self.workdir)) for cid in (UUID_1, UUID_2)])
        db.commit()
        db.close()
        self.enterContext(patch.dict(os.environ, CODEX_HOME=str(index)))
        self.cluster = FakeRexCluster()
        self.enterContext(patch.object(restore.subprocess, "run", side_effect=self.cluster.run))

    def write_tasks(self, tasks):
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = self.root / "tasks.json"
        path.write_text(json.dumps(tasks, ensure_ascii=False), encoding="utf-8")
        return path

    def ticket_row(self, ticket="R1", **overrides):
        row = {
            "task": ticket,
            "team": "team-1",
            "role": "reviewer",
            "project": str(self.workdir),
            "cli": "codex",
            "member": BID_ORIG,
            "session": SID_ORIG,
            "state": "accepted",
            "created": 1000,
            "scope": "Review diff",
            "check": "Verdict",
            "writes": [],
            "endpoint": self.cluster.endpoint,
            "pid": 1234,
            "name": "codex",
            "path": str(self.bindir / "codex"),
            "cwd": str(self.workdir),
            "conversation_id": UUID_1,
            "generation": 1,
        }
        row.update(overrides)
        return row

    def test_restores_all_supported_clis_and_legacy_codex_without_mutating_tasks(self):
        cases = [
            ("R_CODEX", {"cli": "codex", "conversation_id": UUID_1, "generation": 2}, ["resume", UUID_1]),
            (
                "R_LEGACY",
                {"cli": "codex", "thread_id": UUID_1},
                ["resume", UUID_1],
            ),
            ("R_CLAUDE", {"cli": "claude", "conversation_id": UUID_2, "generation": 1}, ["--resume", UUID_2]),
            ("R_AGY", {"cli": "agy", "conversation_id": UUID_1, "generation": 3}, ["--conversation", UUID_1]),
        ]
        for ticket, fields, expected_args in cases:
            with self.subTest(ticket=ticket):
                self.cluster = FakeRexCluster()
                self.cluster.add_session(SID_ORIG, label="lead-session")
                self.cluster.add_block(
                    SID_ORIG,
                    WID_ORIG,
                    BID_OTHER,
                    window_label="lead",
                    block_label="lead",
                    proc={"pid": 10, "name": "agy", "path": str(self.bindir / "agy"), "cwd": str(self.workdir)},
                    records=[],
                )
                row = self.ticket_row(ticket, **fields)
                if "conversation_id" not in fields:
                    del row["conversation_id"]
                    del row["generation"]
                tasks_path = self.write_tasks({ticket: row})
                before_bytes = tasks_path.read_bytes()

                with patch.object(restore.subprocess, "run", side_effect=self.cluster.run):
                    result = restore.restore(ticket, poll_interval=0)

                json.dumps(result)
                self.assertEqual(result["status"], "restored")
                self.assertEqual(result["mode"], "new_window")
                self.assertEqual(result["session_id"], SID_ORIG)
                self.assertEqual(result["cli"], fields["cli"])
                self.assertEqual(result["generation"], fields.get("generation", 1))
                self.assertFalse(result["deduplicated"])
                self.assertEqual(len(self.cluster.create_calls), 1)
                cmd, payload = self.cluster.create_calls[0]
                self.assertEqual(cmd, "session.new_window")
                self.assertFalse(payload["focus"])
                self.assertEqual(
                    payload["layout"]["block"]["options"]["command"],
                    [str(self.bindir / fields["cli"]), *expected_args],
                )
                self.assertEqual(tasks_path.read_bytes(), before_bytes)

    def test_open_legacy_ticket_blocks_restore_across_endpoints(self):
        active = self.ticket_row("R2", state="blocked", member=BID_OTHER, endpoint="unix:///other",
                                 thread_id=UUID_1)
        del active["conversation_id"]
        self.write_tasks({"R1": self.ticket_row(), "R2": active})
        with self.assertRaisesRegex(ValueError, "Conversation"):
            restore.restore("R1")
        self.assertFalse(self.cluster.create_calls)

    def test_archived_codex_cannot_create_pane(self):
        db = sqlite3.connect(self.home / ".codex/state_5.sqlite")
        db.execute("UPDATE threads SET archived=1")
        db.commit()
        db.close()
        self.write_tasks({"R1": self.ticket_row()})
        with self.assertRaisesRegex(ValueError, "归档"):
            restore.restore("R1")
        self.assertFalse(self.cluster.create_calls)

    def archived(self, **changes):
        db = sqlite3.connect(self.home / ".codex/state_5.sqlite", isolation_level=None)
        self.addCleanup(db.close)
        db.execute("ALTER TABLE threads ADD archived_at INTEGER")
        db.execute("ALTER TABLE threads ADD attached_thread_parent_id TEXT")
        db.execute("CREATE TABLE thread_spawn_edges(parent_thread_id, child_thread_id)")
        db.execute("UPDATE threads SET archived=1, archived_at=1001 WHERE id=?", (UUID_1,))
        self.write_tasks({"R1": self.ticket_row(**changes)})
        self.owner = self.enterContext(patch.object(restore.codex_lock, "writer_owner", return_value="free"))
        return db

    def events(self):
        return [json.loads(line) for line in (self.root / "releases.jsonl").read_text().splitlines()]

    def fake_unarchive(self, code=0, mutate=True):
        def run(argv, **kwargs):
            if argv[0] == "rex":
                return self.cluster.run(argv, **kwargs)
            self.assertEqual(argv, [str(self.bindir / "codex"), "unarchive", UUID_1])
            self.assertEqual(self.events()[-1]["result"], "pending")
            with next(self.root.glob("operation-*.lock")).open() as lock, self.assertRaises(BlockingIOError):
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if mutate:
                db = sqlite3.connect(self.home / ".codex/state_5.sqlite", isolation_level=None)
                db.execute("UPDATE threads SET archived=0, archived_at=NULL WHERE id=?", (UUID_1,))
                db.close()
            if code is None:
                raise subprocess.TimeoutExpired(argv, 10)
            return subprocess.CompletedProcess(argv, code)
        return patch.object(restore.subprocess, "run", side_effect=run)

    def test_archived_requires_explicit_consent(self):
        self.archived()
        self.assertEqual(restore.restore("R1")["status"], "confirmation_required")
        self.assertEqual(restore.restore("R1", confirm_unarchive=lambda *_: False)["status"], "cancelled")
        self.assertEqual(self.events()[-1]["result"], "cancelled")
        self.assertFalse(self.cluster.create_calls)

    def test_noninteractive_cli_cannot_approve_archived_thread(self):
        self.archived()
        out = StringIO()
        with patch.object(sys, "stdin", StringIO("y\n")), redirect_stdout(out):
            self.assertEqual(restore.main(["R1"]), 1)
        self.assertEqual(json.loads(out.getvalue())["status"], "confirmation_required")
        self.assertFalse(self.cluster.create_calls)

    def test_closed_spawn_edge_blocks_unarchive(self):
        db = self.archived()
        db.execute("INSERT INTO thread_spawn_edges VALUES (?,?)", (UUID_1, UUID_2))
        with self.assertRaisesRegex(ValueError, "子线程"):
            restore.restore("R1", confirm_unarchive=lambda *_: True)
        self.assertFalse(self.cluster.create_calls)

    def test_confirmed_restore_releases_lock_during_prompt_and_audits(self):
        self.archived()
        before = (self.root / "tasks.json").read_bytes()

        def confirm(ticket, cid):
            self.assertEqual((ticket, cid), ("R1", UUID_1))
            with next(self.root.glob("operation-*.lock")).open() as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True

        with self.fake_unarchive():
            result = restore.restore("R1", confirm_unarchive=confirm)
            self.assertTrue(result["unarchived"])
            self.assertEqual(result["status"], "restored")
            self.assertEqual(restore.restore("R1")["status"], "existing")
        self.assertEqual(before, (self.root / "tasks.json").read_bytes())
        self.assertEqual([e["result"] for e in self.events()], ["pending", "unarchived", "resumed"])
        self.assertNotIn(str(self.workdir), json.dumps(self.events()))
        self.assertEqual(len(self.cluster.create_calls), 1)

    def test_concurrent_confirmations_only_unarchive_once(self):
        self.archived()
        barrier = threading.Barrier(2)

        def confirm(*args):
            barrier.wait(timeout=3)
            return True

        with self.fake_unarchive(), ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(restore.restore, "R1", confirm_unarchive=confirm) for _ in range(2)]
            self.assertEqual(sorted(j.result()["status"] for j in jobs), ["existing", "restored"])
        self.assertEqual(len(self.cluster.create_calls), 1)
        self.assertEqual(len(self.events()), 3)

    def test_archived_rejects_legacy_or_disputed_binding(self):
        self.archived(conversation_id=None, thread_id=UUID_1)
        for changes in [dict(conversation_id=None, thread_id=UUID_1), dict(codex_binding_conflict=True)]:
            self.write_tasks({"R1": self.ticket_row(**changes)})
            with self.assertRaisesRegex(ValueError, "绑定"):
                restore.restore("R1", confirm_unarchive=lambda *_: True)

    def test_rechecks_writer_children_and_stamp_after_consent(self):
        db = self.archived()
        for sql, reason in [("UPDATE threads SET archived_at=1002", "状态已变化"),
                            ("UPDATE threads SET attached_thread_parent_id=id", "子线程")]:
            with self.assertRaisesRegex(ValueError, reason):
                restore.restore("R1", confirm_unarchive=lambda *_: bool(db.execute(sql)))
        db.execute("UPDATE threads SET attached_thread_parent_id=NULL")
        self.owner.side_effect = ["free", "unknown"]
        with self.assertRaisesRegex(ValueError, "Writer"):
            restore.restore("R1", confirm_unarchive=lambda *_: True)
        self.assertFalse(self.cluster.create_calls)

    def test_rechecks_task_after_consent(self):
        self.archived()

        def confirm(*args):
            self.write_tasks({"R1": self.ticket_row(generation=2)})
            return True

        with self.assertRaisesRegex(ValueError, "changed"):
            restore.restore("R1", confirm_unarchive=confirm)
        self.assertFalse(self.cluster.create_calls)

    def test_pending_prevents_unarchive(self):
        self.archived()
        key = restore.codex_lock.operation_key(UUID_1)
        restore._write_pending(key, dict(cli="codex", conversation_id=UUID_1, endpoint=self.cluster.endpoint,
                                         idempotency_key=UUID_2))
        with self.assertRaisesRegex(ValueError, "待核实"):
            restore.restore("R1", confirm_unarchive=lambda *_: True)
        self.assertTrue(restore._pending_path(key).exists())

    def test_unarchive_requires_durable_intent(self):
        self.archived()
        with patch.object(os, "fsync", side_effect=OSError), self.assertRaisesRegex(ValueError, "releases"):
            restore.restore("R1", confirm_unarchive=lambda *_: True)
        self.assertFalse(self.cluster.create_calls)

    def test_unarchive_requires_success_and_readback(self):
        self.archived()
        for code, mutate, expected in [(1, False, "failed"), (0, False, "uncertain"), (None, True, "uncertain")]:
            with self.fake_unarchive(code, mutate), self.assertRaisesRegex(ValueError, "未确认"):
                restore.restore("R1", confirm_unarchive=lambda *_: True)
            self.assertEqual(self.events()[-1]["result"], expected)
        self.assertFalse(self.cluster.create_calls)

    def test_unarchive_then_create_timeout_keeps_pending(self):
        self.archived()
        self.cluster.create_error = subprocess.TimeoutExpired(["rex"], 8)
        with self.fake_unarchive():
            result = restore.restore("R1", confirm_unarchive=lambda *_: True)
            self.assertTrue(result["unarchived"])
            self.assertEqual(result["status"], "timeout")
            self.assertEqual(self.events()[-1]["result"], "resume_failed")
            self.assertEqual(restore.restore("R1")["status"], "pending")

    def test_rejects_unsettled_missing_unbound_agy_or_bad_metadata(self):
        self.cluster.add_session(SID_ORIG)
        bad_rows = [
            ("submitted", self.ticket_row(state="submitted")),
            ("acknowledged", self.ticket_row(state="acknowledged")),
            ("reported", self.ticket_row(state="reported")),
            ("blocked", self.ticket_row(state="blocked")),
            ("failed", self.ticket_row(state="failed")),
            ("uncertain", self.ticket_row(state="uncertain")),
            ("omp", self.ticket_row(cli="omp")),
            ("agy_no_conv", {k: v for k, v in self.ticket_row(cli="agy").items() if k != "conversation_id"}),
            ("agy_thread_only", {k: v for k, v in self.ticket_row(cli="agy", thread_id=UUID_1).items() if k != "conversation_id"}),
            ("claude_thread_only", {k: v for k, v in self.ticket_row(cli="claude", thread_id=UUID_1).items() if k != "conversation_id"}),
            ("upper_uuid", self.ticket_row(conversation_id=UUID_1.upper())),
            ("bad_uuid", self.ticket_row(conversation_id="not-a-uuid")),
            ("conflict_thread", self.ticket_row(cli="codex", conversation_id=UUID_1, thread_id=UUID_2)),
            ("gen_zero", self.ticket_row(generation=0)),
            ("gen_bool", self.ticket_row(generation=True)),
            ("remote_ep", self.ticket_row(endpoint="tcp://127.0.0.1:9000")),
            ("wrong_ep", self.ticket_row(endpoint="unix:///tmp/other.sock")),
            ("missing_cwd", self.ticket_row(cwd=str(self.tmp / "missing"))),
            ("rel_cwd", self.ticket_row(cwd="relative/path")),
        ]
        for label, row in bad_rows:
            with self.subTest(label=label):
                self.write_tasks({"R1": row})
                with self.assertRaises(ValueError):
                    restore.restore("R1", poll_interval=0)
                self.assertEqual(self.cluster.create_calls, [])

        self.write_tasks({"R1": self.ticket_row()})
        with self.assertRaises(ValueError):
            restore.restore("MISSING", poll_interval=0)
        with self.assertRaises(ValueError):
            restore.restore("bad/ticket", poll_interval=0)

    def test_rejects_when_original_block_still_exists_even_if_moved_or_detached(self):
        for location in ("same_session", "other_session", "detached"):
            with self.subTest(location=location):
                self.cluster = FakeRexCluster()
                self.cluster.add_session(SID_ORIG)
                self.cluster.add_session(SID_NEW)
                if location == "same_session":
                    self.cluster.add_block(SID_ORIG, WID_ORIG, BID_ORIG)
                elif location == "other_session":
                    self.cluster.add_block(SID_NEW, WID_NEW, BID_ORIG)
                else:
                    self.cluster.add_block(SID_ORIG, WID_ORIG, BID_ORIG, detached=True)
                self.write_tasks({"R1": self.ticket_row()})
                with patch.object(restore.subprocess, "run", side_effect=self.cluster.run):
                    with self.assertRaisesRegex(ValueError, "Original block still exists"):
                        restore.restore("R1", poll_interval=0)
                self.assertEqual(self.cluster.create_calls, [])

    def test_falls_back_to_new_session_and_avoids_label_collisions(self):
        self.cluster.add_session(SID_NEW, label="restore-R1")
        self.write_tasks({"R1": self.ticket_row(state="resolved")})
        result = restore.restore("R1", poll_interval=0)
        self.assertEqual(result["status"], "restored")
        self.assertEqual(result["mode"], "new_session")
        self.assertNotEqual(result["session_id"], SID_ORIG)
        cmd, payload = self.cluster.create_calls[0]
        self.assertEqual(cmd, "session.create")
        self.assertEqual(payload["label"], "restore-R1-2")

    def test_empty_original_session_still_uses_new_window(self):
        self.cluster.add_session(SID_ORIG, label="empty-orig", windows=[])
        self.write_tasks({"R1": self.ticket_row()})
        result = restore.restore("R1", poll_interval=0)
        self.assertEqual(result["status"], "restored")
        self.assertEqual(result["mode"], "new_window")
        self.assertEqual(result["session_id"], SID_ORIG)

    def test_deduplicates_already_open_conversation_and_checks_cwd(self):
        self.cluster.add_session(SID_NEW, label="other")
        self.cluster.add_block(
            SID_NEW,
            WID_NEW,
            BID_OTHER,
            proc={"pid": 4242, "name": "claude", "path": str(self.bindir / "claude"), "cwd": str(self.workdir)},
            records=[
                {
                    "chosen": True,
                    "program": "claude-code",
                    "owner": {"pid": 4242, "name": "claude"},
                    "command": ["claude", "--resume", UUID_1],
                    "cwd": str(self.workdir),
                }
            ],
        )
        self.write_tasks({"R1": self.ticket_row(cli="claude")})
        result = restore.restore("R1", poll_interval=0)
        self.assertEqual(result["status"], "existing")
        self.assertTrue(result["deduplicated"])
        self.assertEqual(result["session_id"], SID_NEW)
        self.assertEqual(result["window_id"], WID_NEW)
        self.assertEqual(result["block_id"], BID_OTHER)
        self.assertEqual(result["pid"], 4242)
        self.assertEqual(self.cluster.create_calls, [])

        # Different cwd for same conversation fails closed instead of opening a duplicate.
        other_dir = self.tmp / "other-repo"
        other_dir.mkdir()
        self.cluster.procs[BID_OTHER]["cwd"] = str(other_dir)
        with self.assertRaisesRegex(ValueError, "different cwd"):
            restore.restore("R1", poll_interval=0)
        self.assertEqual(self.cluster.create_calls, [])

        # Also deduplicates agy when program_resume_records reports canonical ["agy", "--resume", uuid].
        self.cluster = FakeRexCluster()
        self.cluster.add_session(SID_NEW, label="other")
        self.cluster.add_block(
            SID_NEW,
            WID_NEW,
            BID_OTHER,
            proc={"pid": 5252, "name": "agy", "path": str(self.bindir / "agy"), "cwd": str(self.workdir)},
            records=[
                {
                    "chosen": True,
                    "program": "agy",
                    "owner": {"pid": 5252, "name": "agy"},
                    "command": ["agy", "--resume", UUID_1],
                    "cwd": str(self.workdir),
                }
            ],
        )
        self.write_tasks({"R1": self.ticket_row(cli="agy")})
        with patch.object(restore.subprocess, "run", side_effect=self.cluster.run):
            agy_existing = restore.restore("R1", poll_interval=0)
        self.assertEqual(agy_existing["status"], "existing")
        self.assertTrue(agy_existing["deduplicated"])
        self.assertEqual(agy_existing["block_id"], BID_OTHER)
        self.assertEqual(self.cluster.create_calls, [])

    def test_verify_waits_for_transient_shell_and_fails_closed_on_mismatch(self):
        self.cluster.add_session(SID_ORIG)
        self.cluster.delay_verify_polls = 2
        self.write_tasks({"R1": self.ticket_row()})
        result = restore.restore("R1", poll_interval=0)
        self.assertEqual(result["status"], "restored")

        # Mismatched UUID in verified record -> inspect + pending preserved, no retry.
        self.cluster = FakeRexCluster()
        self.cluster.add_session(SID_ORIG)
        self.cluster.override_verify_record = lambda rec: [dict(rec, command=["codex", "resume", UUID_2])]
        with patch.object(restore.subprocess, "run", side_effect=self.cluster.run):
            result = restore.restore("R1", poll_interval=0)
        self.assertEqual(result["status"], "inspect")
        self.assertTrue(result["pending"])
        self.assertEqual(len(self.cluster.create_calls), 1)

        # Block exits before verification -> inspect + pending preserved.
        self.cluster = FakeRexCluster()
        self.cluster.add_session(SID_ORIG)
        self.cluster.drop_created_on_verify = True
        self.write_tasks({"R2": self.ticket_row("R2", conversation_id=UUID_2)})
        with patch.object(restore.subprocess, "run", side_effect=self.cluster.run):
            result = restore.restore("R2", poll_interval=0)
        self.assertEqual(result["status"], "inspect")
        self.assertTrue(result["pending"])

    def test_timeout_records_pending_without_blind_retry_then_reconciles_on_next_call(self):
        self.cluster.add_session(SID_ORIG)
        self.cluster.create_error = subprocess.TimeoutExpired(["rex"], 8)
        self.write_tasks({"R1": self.ticket_row(cli="agy")})

        first = restore.restore("R1", poll_interval=0)
        self.assertEqual(first["status"], "timeout")
        self.assertTrue(first["pending"])
        self.assertEqual(len(self.cluster.create_calls), 1)
        pending_files = list(self.root.glob("restore-pending-*.json"))
        self.assertEqual(len(pending_files), 1)
        self.assertEqual(pending_files[0].stat().st_mode & 0o777, 0o600)

        # Second call while still not live: refuses blind retry and keeps same idempotency key.
        self.cluster.create_error = None
        second = restore.restore("R1", poll_interval=0)
        self.assertEqual(second["status"], "pending")
        self.assertEqual(second["idempotency_key"], first["idempotency_key"])
        self.assertEqual(len(self.cluster.create_calls), 1)

        # Once the timed-out creation actually appears live, next call deduplicates and clears pending.
        self.cluster.add_block(
            SID_ORIG,
            WID_NEW,
            BID_NEW,
            proc={"pid": 777, "name": "agy", "path": str(self.bindir / "agy"), "cwd": str(self.workdir)},
            records=[
                {
                    "chosen": True,
                    "program": "antigravity",
                    "owner": {"pid": 777, "name": "agy"},
                    "command": ["agy", "--conversation", UUID_1],
                    "cwd": str(self.workdir),
                }
            ],
        )
        third = restore.restore("R1", poll_interval=0)
        self.assertEqual(third["status"], "existing")
        self.assertTrue(third["deduplicated"])
        self.assertEqual(third["block_id"], BID_NEW)
        self.assertEqual(len(self.cluster.create_calls), 1)
        self.assertEqual(list(self.root.glob("restore-pending-*.json")), [])

    def test_daemon_blocks_open_and_standalone_record_deduplicates(self):
        self.write_tasks({"R1": self.ticket_row()})
        with patch.object(restore.codex_lock, "writer_owner", return_value="daemon"):
            result = restore.restore("R1")
            self.assertEqual(result["status"], "locked")
            self.assertEqual(result["owner"], "daemon")
            self.assertFalse(self.cluster.create_calls)
        self.cluster.override_verify_record = lambda rec: [dict(rec, command=["codex", "resume", UUID_1, "--no-daemon"])]
        self.assertEqual(restore.restore("R1")["status"], "restored")
        self.assertEqual(restore.restore("R1")["status"], "existing")
        self.assertEqual(len(self.cluster.create_calls), 1)

    def test_desktop_lock_and_release_retry_same_block(self):
        self.write_tasks({"R1": self.ticket_row()})
        self.cluster.override_verify_record = lambda _: []
        with patch.object(restore.codex_lock, "writer_owner", return_value="desktop") as owner:
            self.assertEqual(restore.restore("R1")["status"], "locked")
            self.assertFalse(self.cluster.create_calls)
            owner.return_value = "free"
            first = restore.restore("R1", verify_timeout=0.03, poll_interval=0.01)
            self.assertEqual(first["status"], "timeout")
            owner.return_value = "desktop"
            self.assertEqual(restore.restore("R1")["owner"], "desktop")
            owner.return_value = "free"
            keys = []

            def run(argv, **kwargs):
                if argv[2] == "capture":
                    return subprocess.CompletedProcess(argv, 0, stdout="locked")
                if argv[2] == "send-key":
                    keys.append(argv[3:])
                    self.cluster.override_verify_record = None
                    return subprocess.CompletedProcess(argv, 0)
                return self.cluster.run(argv, **kwargs)

            with patch.object(restore.subprocess, "run", side_effect=run), \
                    patch("scripts.codex_retry.retry_prompt", return_value=False) as prompt:
                self.assertEqual(restore.restore("R1")["status"], "pending")
                self.assertFalse(keys)
                prompt.return_value = True
                proc = self.cluster.procs[first["block_id"]]
                with patch.dict(proc, pid=proc["pid"] + 1):
                    self.assertEqual(restore.restore("R1")["status"], "pending")
                self.assertFalse(keys)
                result = restore.restore("R1")
                self.assertTrue(result["retried"])
                self.assertEqual(restore.restore("R1")["status"], "existing")
            self.assertEqual(keys, [["-s", first["session_id"], "-b", first["block_id"], "r"]])
            self.assertEqual(len(self.cluster.create_calls), 1)
            self.assertFalse(list(self.root.glob("restore-pending-*.json")))

    def pending_record(self, **overrides):
        record = {
            "ticket": "R1",
            "cli": "codex",
            "conversation_id": UUID_1,
            "generation": 1,
            "endpoint": self.cluster.endpoint,
            "cwd": str(self.workdir),
            "mode": "new_window",
            "idempotency_key": UUID_2,
            "state": "timeout",
            "session_id": SID_ORIG,
            "window_id": WID_ORIG,
            "block_id": BID_NEW,
            "created_at": 1000,
        }
        record.update(overrides)
        return record

    def seed_retry_block(self):
        self.cluster.add_session(SID_ORIG)
        self.cluster.add_block(
            SID_ORIG,
            WID_ORIG,
            BID_NEW,
            proc={"pid": 777, "name": "codex", "path": str(self.bindir / "codex"),
                  "cwd": str(self.workdir)},
            records=[],
        )
        self.write_tasks({"R1": self.ticket_row()})

    def test_unknown_writer_blocks_new_pane_but_still_locates_existing(self):
        self.cluster.add_session(SID_ORIG)
        self.write_tasks({"R1": self.ticket_row()})
        with patch.object(restore.codex_lock, "writer_owner", return_value="unknown"):
            result = restore.restore("R1", poll_interval=0)
        self.assertEqual((result["status"], result["owner"]), ("locked", "unknown"))
        self.assertFalse(self.cluster.create_calls)

        self.cluster.add_session(SID_NEW)
        self.cluster.add_block(
            SID_NEW,
            WID_NEW,
            BID_NEW,
            proc={"pid": 777, "name": "codex", "path": str(self.bindir / "codex"),
                  "cwd": str(self.workdir)},
            records=[{"chosen": True, "program": "codex", "owner": {"pid": 777},
                      "command": ["codex", "resume", UUID_1], "cwd": str(self.workdir)}],
        )
        with patch.object(restore.codex_lock, "writer_owner", return_value="unknown"):
            result = restore.restore("R1", poll_interval=0)
        self.assertEqual((result["status"], result["block_id"]), ("existing", BID_NEW))
        self.assertFalse(self.cluster.create_calls)

    def test_on_unarchived_callback_runs_between_unarchive_and_rescan(self):
        self.archived()
        log = []
        real_scan = restore._scan_live

        def scan(deadline, spec):
            last = self.events()[-1]["result"] if (self.root / "releases.jsonl").exists() else None
            log.append(("scan", last))
            return real_scan(deadline, spec)

        def on_unarchived():
            log.append(("callback", self.events()[-1]["result"]))

        with self.fake_unarchive(), patch.object(restore, "_scan_live", side_effect=scan):
            result = restore.restore("R1", confirm_unarchive=lambda *_: True,
                                     on_unarchived=on_unarchived)
        self.assertEqual(result["status"], "restored")
        self.assertTrue(result["unarchived"])
        self.assertEqual(log, [("scan", None), ("scan", None),
                               ("callback", "unarchived"), ("scan", "unarchived")])

    def test_pending_retry_missing_fields_do_not_send_keys(self):
        self.seed_retry_block()
        key = restore.codex_lock.operation_key(UUID_1)
        for missing in ("window_id", "session_id", "inspect.window_id"):
            with self.subTest(missing=missing):
                pending = self.pending_record()
                if missing != "inspect.window_id":
                    del pending[missing]
                restore._write_pending(key, pending)
                calls = []

                def run(argv, **kwargs):
                    calls.append(argv)
                    response = self.cluster.run(argv, **kwargs)
                    if missing == "inspect.window_id" and argv[2:4] == ["block", "inspect"]:
                        view = json.loads(response.stdout)
                        del view["block"]["window_id"]
                        response.stdout = json.dumps(view)
                    return response

                with patch.object(restore.subprocess, "run", side_effect=run), \
                        patch.object(restore.codex_lock, "writer_owner", return_value="free"):
                    result = restore.restore("R1", rpc_timeout=0.5)
                self.assertEqual(result["status"], "pending")
                self.assertFalse([a for a in calls if "capture" in a or "send-key" in a])
                self.assertFalse(self.cluster.create_calls)

    def test_retry_rpc_timeout_respects_budget_without_sending_keys(self):
        self.seed_retry_block()
        key = restore.codex_lock.operation_key(UUID_1)
        restore._write_pending(key, self.pending_record())
        calls = []

        def run(argv, **kwargs):
            calls.append((argv, kwargs.get("timeout")))
            if argv[2:4] == ["block", "inspect"]:
                raise subprocess.TimeoutExpired(argv, kwargs.get("timeout"))
            return self.cluster.run(argv, **kwargs)

        with patch.object(restore.subprocess, "run", side_effect=run), \
                patch.object(restore.codex_lock, "writer_owner", return_value="free"):
            result = restore.restore("R1", rpc_timeout=0.2)
        self.assertEqual(result["status"], "pending")
        self.assertFalse(any("capture" in argv or "send-key" in argv for argv, _ in calls))
        inspect_timeouts = [timeout for argv, timeout in calls
                            if argv[2:4] == ["block", "inspect"]]
        self.assertTrue(inspect_timeouts)
        self.assertTrue(all(0 < timeout <= 0.25 for timeout in inspect_timeouts))

    def test_retry_capture_timeout_respects_budget_without_sending_keys(self):
        self.seed_retry_block()
        key = restore.codex_lock.operation_key(UUID_1)
        restore._write_pending(key, self.pending_record())
        calls = []

        def run(argv, **kwargs):
            calls.append((argv, kwargs.get("timeout")))
            if argv[2] == "capture":
                raise subprocess.TimeoutExpired(argv, kwargs.get("timeout"))
            if argv[2] == "send-key":
                self.fail("send-key must not run after capture timeout")
            return self.cluster.run(argv, **kwargs)

        with patch.object(restore.subprocess, "run", side_effect=run), \
                patch.object(restore.codex_lock, "writer_owner", return_value="free"):
            result = restore.restore("R1", rpc_timeout=0.2)
        self.assertEqual(result["status"], "pending")
        captures = [timeout for argv, timeout in calls if argv[2] == "capture"]
        self.assertEqual(len(captures), 1)
        self.assertTrue(0 < captures[0] <= 0.25)
        self.assertFalse(any("send-key" in argv for argv, _ in calls))

    def legacy_pending(self, endpoint):
        raw = f"{endpoint}\0codex\0{UUID_1}".encode()
        key = hashlib.sha256(raw).hexdigest()[:32]
        path = self.root / f"restore-pending-{key}.json"
        path.write_text(json.dumps(dict(ticket="R1", cli="codex", endpoint=endpoint,
                                        conversation_id=UUID_1, generation=1, cwd=str(self.workdir),
                                        idempotency_key=UUID_2, mode="new_session", state="timeout")))
        return path

    def test_legacy_pending_survives_archive_and_foreign_restore_then_reconciles(self):
        other = FakeRexCluster("unix:///other")
        self.write_tasks({"R1": self.ticket_row(), "R2": self.ticket_row("R2", endpoint=other.endpoint)})
        path = self.legacy_pending(self.cluster.endpoint)
        original = path.read_bytes()
        with self.assertRaisesRegex(ValueError, "Unresolved"), restore.codex_lock.operation_lock(self.root, UUID_1):
            self.fail("Archive ignored an unresolved restore")
        with patch.object(restore.subprocess, "run", side_effect=other.run), self.assertRaisesRegex(ValueError, "Unresolved"):
            restore.restore("R2")
        self.assertFalse(other.create_calls)
        result = restore.restore("R1")
        self.assertEqual((result["status"], result["idempotency_key"]), ("pending", UUID_2))
        self.assertEqual(path.read_bytes(), original)
        self.cluster.add_session(SID_NEW)
        self.cluster.add_block(SID_NEW, WID_NEW, BID_NEW,
            proc=dict(pid=777, name="codex", path=str(self.bindir / "codex"), cwd=str(self.workdir)),
            records=[dict(chosen=True, program="codex", owner=dict(pid=777), command=["codex", "resume", UUID_1])])
        self.assertEqual(restore.restore("R1")["status"], "existing")
        self.assertFalse(path.exists())
        self.assertFalse(self.cluster.create_calls)

    def test_invalid_legacy_pending_cannot_be_silently_ignored(self):
        self.write_tasks({"R1": self.ticket_row()})
        path = self.legacy_pending(self.cluster.endpoint)
        record = json.loads(path.read_text())
        for change in (dict(conversation_id=UUID_2), dict(idempotency_key="bad"), dict(endpoint="unix:///other")):
            path.write_text(json.dumps(dict(record, **change)))
            original = path.read_bytes()
            with self.subTest(change=change), self.assertRaises(ValueError):
                restore.restore("R1")
            self.assertEqual(path.read_bytes(), original)
        self.assertFalse(self.cluster.create_calls)

    def test_legacy_receipt_still_guards_unverified_pane(self):
        self.write_tasks({"R1": self.ticket_row()})
        key = restore.codex_lock.restore_key(self.cluster.endpoint, "codex", UUID_1)
        receipt = self.root / f"restored-{key}.json"
        receipt.write_text(json.dumps(dict(cli="codex", conversation_id=UUID_1, endpoint=self.cluster.endpoint,
                                           block_id=BID_NEW, pid=777)))
        self.cluster.add_session(SID_NEW)
        self.cluster.add_block(SID_NEW, WID_NEW, BID_NEW,
            proc=dict(pid=777, name="codex", path=str(self.bindir / "codex"), cwd=str(self.workdir)), records=[])
        with self.assertRaisesRegex(ValueError, "原恢复窗格"):
            restore.restore("R1")
        self.assertFalse(self.cluster.create_calls)

    def test_new_pending_is_isolated_by_home_and_blocks_other_endpoints(self):
        self.write_tasks({"R1": self.ticket_row(), "R2": self.ticket_row("R2", endpoint="unix:///other")})
        self.cluster.create_error = subprocess.TimeoutExpired(["rex"], 8)
        first = restore.restore("R1")
        with self.assertRaisesRegex(ValueError, "Unresolved"):
            restore.restore("R2")
        with self.assertRaisesRegex(ValueError, "Unresolved"), restore.codex_lock.operation_lock(self.root, UUID_1):
            self.fail("Archive entered pending restore")
        with patch.dict(os.environ, CODEX_HOME=str(self.tmp / "different")):
            with restore.codex_lock.operation_lock(self.root, UUID_1):
                pass
        self.assertEqual(restore.restore("R1")["idempotency_key"], first["idempotency_key"])
        self.assertEqual(len(self.cluster.create_calls), 1)

    def test_conflicting_pending_records_are_preserved(self):
        self.write_tasks({"R1": self.ticket_row()})
        self.cluster.create_error = subprocess.TimeoutExpired(["rex"], 8)
        restore.restore("R1")
        self.legacy_pending(self.cluster.endpoint)
        with self.assertRaisesRegex(ValueError, "Unresolved"):
            restore.restore("R1")
        self.assertEqual(len(list(self.root.glob("restore-pending-*.json"))), 2)
        self.assertEqual(len(self.cluster.create_calls), 1)

    def test_waiting_archive_rechecks_pending_after_restore_timeout(self):
        self.write_tasks({"R1": self.ticket_row()})
        entered, release = threading.Event(), threading.Event()

        def timeout(*args):
            entered.set()
            assert release.wait(timeout=5)
            raise subprocess.TimeoutExpired(["rex"], 8)

        def archive():
            with restore.codex_lock.operation_lock(self.root, UUID_1):
                self.fail("Unresolved creation was bypassed")

        self.cluster.on_create = timeout
        with ThreadPoolExecutor(2) as pool:
            first = pool.submit(restore.restore, "R1")
            self.assertTrue(entered.wait(timeout=3))
            second = pool.submit(archive)
            try:
                with self.assertRaises(TimeoutError):
                    second.result(timeout=0.15)
            finally:
                release.set()
            self.assertEqual(first.result(timeout=5)["status"], "timeout")
            with self.assertRaisesRegex(ValueError, "Unresolved"):
                second.result(timeout=5)

    def test_cross_endpoint_restore_cannot_open_a_second_live_pane(self):
        other = FakeRexCluster("unix:///other")
        self.write_tasks({"R1": self.ticket_row(), "R2": self.ticket_row("R2", endpoint=other.endpoint)})
        entered, release = threading.Event(), threading.Event()

        def slow_create(*args):
            entered.set()
            assert release.wait(timeout=5)

        target = threading.local()

        def run(server, ticket):
            target.server = server
            return restore.restore(ticket)

        def route(*args, **kwargs):
            return target.server.run(*args, **kwargs)

        self.cluster.on_create = slow_create
        with patch.object(restore.subprocess, "run", side_effect=route), \
                patch.object(restore.os, "kill") as probe, \
                ThreadPoolExecutor(2) as pool:
            first = pool.submit(run, self.cluster, "R1")
            self.assertTrue(entered.wait(3))
            second = pool.submit(run, other, "R2")
            try:
                with self.assertRaises(TimeoutError):
                    second.result(timeout=0.15)
            finally:
                release.set()
            result = first.result(timeout=5)
            with self.assertRaisesRegex(ValueError, "其他 Rex"):
                second.result(timeout=5)
            probe.assert_called_once_with(result["pid"], 0)
            self.assertFalse(other.create_calls)
            probe.side_effect = ProcessLookupError()
            self.assertEqual(pool.submit(run, other, "R2").result(timeout=5)["status"], "restored")

    def test_concurrent_restores_for_same_conversation_serialize_and_deduplicate(self):
        self.cluster.add_session(SID_ORIG)
        entered = threading.Event()
        release = threading.Event()

        def slow_create(cluster, cmd, payload):
            entered.set()
            assert release.wait(timeout=5)

        self.cluster.on_create = slow_create
        self.write_tasks(
            {
                "R1": self.ticket_row("R1", cli="codex", conversation_id=UUID_1, generation=1),
                "R2": self.ticket_row("R2", cli="codex", conversation_id=UUID_1, generation=2),
            }
        )

        # Holding the main registry lock must not block restore's independent lock.
        with (self.root / "lock").open("a") as main_lock:
            fcntl.flock(main_lock, fcntl.LOCK_EX)
            try:
                with ThreadPoolExecutor(max_workers=2) as pool:
                    fut1 = pool.submit(restore.restore, "R1", poll_interval=0)
                    self.assertTrue(entered.wait(timeout=2))
                    fut2 = pool.submit(restore.restore, "R2", poll_interval=0)
                    release.set()
                    res1 = fut1.result(timeout=5)
                    res2 = fut2.result(timeout=5)
            finally:
                fcntl.flock(main_lock, fcntl.LOCK_UN)

        self.assertEqual(len(self.cluster.create_calls), 1)
        statuses = sorted([res1["status"], res2["status"]])
        self.assertEqual(statuses, ["existing", "restored"])
        self.assertEqual(res1["block_id"], res2["block_id"])

    def test_cli_main_returns_expected_json_and_exit_codes(self):
        self.cluster.add_session(SID_ORIG)
        self.write_tasks({"R1": self.ticket_row()})

        out = StringIO()
        with redirect_stdout(out):
            code = restore.main(["R1"])
        self.assertEqual(code, 0)
        payload = json.loads(out.getvalue())
        self.assertEqual(payload["status"], "restored")

        # Standalone script execution with timeout returns 124.
        self.cluster = FakeRexCluster()
        self.cluster.add_session(SID_ORIG)
        self.cluster.create_error = subprocess.TimeoutExpired(["rex"], 8)
        self.write_tasks({"R2": self.ticket_row("R2", conversation_id=UUID_2)})
        out = StringIO()
        with patch.object(restore.subprocess, "run", side_effect=self.cluster.run), redirect_stdout(out):
            code = restore.main(["R2"])
        self.assertEqual(code, 124)
        self.assertEqual(json.loads(out.getvalue())["status"], "timeout")

        # Subsequent pending call exits 1.
        out = StringIO()
        with patch.object(restore.subprocess, "run", side_effect=self.cluster.run), redirect_stdout(out):
            code = restore.main(["R2"])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out.getvalue())["status"], "pending")

    def test_verify_timeout_preserves_created_ids_and_symlink_cwd_matches(self):
        self.cluster.add_session(SID_ORIG)
        self.cluster.delay_verify_polls = 100
        symlink_cwd = self.tmp / "repo-link"
        symlink_cwd.symlink_to(self.workdir)
        self.write_tasks({"R1": self.ticket_row(cwd=str(symlink_cwd))})

        first = restore.restore("R1", verify_timeout=0.05, poll_interval=0.01)
        self.assertEqual(first["status"], "timeout")
        self.assertTrue(first["pending"])
        self.assertEqual(first["session_id"], SID_ORIG)
        self.assertTrue(first["block_id"].startswith("block:"))
        self.assertEqual(len(self.cluster.create_calls), 1)

        # Pending blocks duplicate creation until verified.
        second = restore.restore("R1", poll_interval=0)
        self.assertEqual(second["status"], "pending")
        self.assertEqual(second["idempotency_key"], first["idempotency_key"])
        self.assertEqual(second["block_id"], first["block_id"])
        self.assertEqual(len(self.cluster.create_calls), 1)

        # Once verified (with symlinked cwd), next call deduplicates and clears pending.
        self.cluster.delay_verify_polls = 0
        self.cluster.procs[first["block_id"]]["cwd"] = str(symlink_cwd)
        third = restore.restore("R1", poll_interval=0)
        self.assertEqual(third["status"], "existing")
        self.assertTrue(third["deduplicated"])
        self.assertEqual(third["block_id"], first["block_id"])
        self.assertEqual(list(self.root.glob("restore-pending-*.json")), [])

    def test_standalone_script_invocation_via_cli(self):
        script = Path(restore.__file__).resolve()
        fake_rex = self.bindir / "rex"
        fake_rex.write_text(
            f"""#!/usr/bin/env python3
import json, sys
args = sys.argv[1:]
assert args[0] == "--autostart=false"
cmd = args[1:]
if cmd == ["whoami", "--json"]:
    print(json.dumps({{"endpoint": "unix:///tmp/cli-rex.sock"}}))
elif cmd == ["ls", "--json"]:
    print(json.dumps({{"sessions": []}}))
elif cmd[:2] == ["api", "call"] and cmd[2] == "session.create":
    payload = json.loads(sys.stdin.read())
    assert payload["initial_windows"][0]["layout"]["block"]["options"]["command"][1:] == ["resume", "{UUID_1}"]
    print(json.dumps({{"session_id": "{SID_NEW}", "initial_windows": [{{"window_id": "{WID_NEW}", "block_ids": ["{BID_NEW}"]}}]}}))
elif cmd[:2] == ["block", "inspect"]:
    print(json.dumps({{"session_id": "{SID_NEW}", "block": {{"block_id": "{BID_NEW}", "window_id": "{WID_NEW}", "label": "restore-reviewer-R1"}}}}))
elif cmd[:2] == ["block", "call"] and cmd[-1] == "process":
    print(json.dumps({{"foreground": {{"pid": 888, "name": "codex", "path": "{self.bindir / 'codex'}", "cwd": "{self.workdir}"}}}}))
elif cmd[:2] == ["block", "call"] and cmd[-1] == "program_resume_records":
    print(json.dumps({{"records": [{{"chosen": True, "program": "codex", "owner": {{"pid": 888}}, "command": ["codex", "resume", "{UUID_1}"], "cwd": "{self.workdir}"}}]}}))
else:
    sys.exit(1)
""",
            encoding="utf-8",
        )
        fake_rex.chmod(0o755)
        self.write_tasks({"R1": self.ticket_row(endpoint="unix:///tmp/cli-rex.sock")})
        env = {
            "PATH": f"{self.bindir}{os.pathsep}{os.environ.get('PATH', '')}",
            "HOME": str(self.home),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        proc = REAL_SUBPROCESS_RUN(
            [sys.executable, "-B", str(script), "R1"],
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["status"], "restored")
        self.assertEqual(payload["mode"], "new_session")
        self.assertEqual(payload["block_id"], BID_NEW)


    def snapshot(self, *bids):
        sessions, probes = [], {}
        for sid, wid, bid in zip((SID_ORIG, SID_NEW), (WID_ORIG, WID_NEW), bids):
            block = dict(block_id=bid, flavor=restore.TERMINAL_FLAVOR)
            window = dict(window_id=wid, layers=[dict(blocks=[block])])
            view = dict(session_id=sid, windows=[window])
            sessions.append(dict(session_id=sid, label="dev", view=view, blocks=[block]))
            proc = dict(pid=700, path=str(self.bindir / "codex"), name="codex", cwd=str(self.workdir))
            record = dict(chosen=True, program="codex", owner=dict(pid=700),
                          command=["codex", "resume", UUID_1])
            probes[bid] = dict(session_id=sid, block_id=bid, foreground=proc, records=[record])
        return dict(instance="live", count=len(sessions), sessions=sessions, probes=probes)

    def batch_reads(self, *responses):
        who = dict(endpoint=self.cluster.endpoint, instance_id="live")
        lookup = self.enterContext(patch.object(restore, "_rex_json", return_value=who))
        read = self.enterContext(patch.object(restore.rex_snapshot, "read_rex", side_effect=responses))
        return lookup, read

    def test_startup_batch_waits_for_owner_and_rejects_window_change(self):
        spec = dict(cli="codex", conversation_id=UUID_1, cwd=self.workdir)
        item = self.snapshot(BID_NEW)["probes"][BID_NEW]
        item["window_id"] = WID_ORIG
        stale = dict(item, foreground=dict(item["foreground"], pid=701))
        args = (spec, SID_ORIG, BID_NEW, WID_ORIG, 0)
        with patch.object(restore.rex_snapshot, "read_rex", side_effect=[
                json.dumps(stale), json.dumps(item), json.dumps(dict(item, window_id=WID_NEW)),
                subprocess.TimeoutExpired("rex", 1)]) as read:
            check = restore._verify_restored
            self.assertEqual(check(time.monotonic()+2, *args, instance="live")[:3],
                             ("restored", WID_ORIG, 700))
            self.assertEqual(read.call_count, 2)
            self.assertEqual(json.loads(read.call_args.args[-2])["instance"], "live")
            self.assertEqual(check(time.monotonic()+2, *args, instance="live")[0], "inspect")
            self.assertEqual(check(time.monotonic()+2, *args, instance="live")[0], "timeout")

    def test_batch_rechecks_receipt_and_detects_second_match(self):
        self.write_tasks({"R1": self.ticket_row()})
        first = self.snapshot(BID_OTHER)
        both = self.snapshot(BID_OTHER, BID_NEW)
        # The other session's matching terminal is detached, visible only in list_blocks.
        both["sessions"][1]["view"]["windows"] = {}
        lookup, read = self.batch_reads(json.dumps(first), json.dumps(both))
        self.assertEqual(restore.restore("R1")["block_id"], BID_OTHER)
        with self.assertRaisesRegex(ValueError, "multiple blocks"):
            restore.restore("R1")
        self.assertEqual((lookup.call_count, read.call_count), (2, 2))
        for who, batch in zip(lookup.call_args_list, read.call_args_list):
            self.assertEqual(who.args[1:], ("whoami", "--json"))
            self.assertEqual(batch.args[:2], (who.args[0], "do"))
        self.assertFalse(self.cluster.create_calls)

    def test_batch_failure_never_authorizes_creation(self):
        self.write_tasks({"R1": self.ticket_row()})
        valid = self.snapshot(BID_OTHER)
        missing = self.snapshot(BID_OTHER)
        del missing["probes"][BID_OTHER]["records"]
        stale = self.snapshot(BID_OTHER)
        stale["probes"][BID_OTHER]["records"][0]["owner"]["pid"] += 1
        cases = [dict(valid, instance="changed"), dict(valid, probes={}), dict(valid, count=2),
                 missing, stale, self.snapshot(BID_ORIG)]
        self.batch_reads(*(json.dumps(case) for case in cases), subprocess.TimeoutExpired("rex", 1))
        for _ in cases:
            with self.assertRaises(ValueError):
                restore.restore("R1")
        with self.assertRaises(subprocess.TimeoutExpired):
            restore.restore("R1")
        self.assertFalse(list(self.root.glob("restore*.json")))
        self.assertFalse(self.cluster.create_calls)

    def test_batch_confirm_rechecks_original_before_unarchive(self):
        db = self.archived()
        empty = self.snapshot()
        empty["sessions"] = {}
        _, read = self.batch_reads(json.dumps(empty), json.dumps(self.snapshot(BID_ORIG)))
        with self.assertRaisesRegex(ValueError, "Original block"):
            restore.restore("R1", confirm_unarchive=lambda *_: True)
        self.assertEqual(read.call_count, 2)
        self.assertEqual(db.execute("SELECT archived FROM threads WHERE id=?", (UUID_1,)).fetchone(), (1,))
        self.assertFalse(self.cluster.create_calls)

    def add_scan_target(self, sid, wid, bid):
        self.cluster.add_session(sid)
        self.cluster.add_block(
            sid, wid, bid,
            proc=dict(name="codex", pid=700, path=str(self.bindir / "codex"), cwd=str(self.workdir)),
            records=[dict(chosen=True, program="codex", owner=dict(pid=700),
                          command=["codex", "resume", UUID_1])],
        )

    def test_parallel_scan_shares_deadline_and_rejects_duplicate_matches(self):
        self.add_scan_target(SID_ORIG, WID_ORIG, BID_OTHER)
        self.add_scan_target(SID_NEW, WID_NEW, BID_NEW)
        self.write_tasks({"R1": self.ticket_row()})
        rpc = restore._rex_json
        deadlines = set()
        sessions = threading.Barrier(2, timeout=5)
        blocks = threading.Barrier(2, timeout=5)

        def read(deadline, *args, **kwargs):
            deadlines.add(deadline)
            if args[:2] == ("session", "inspect"):
                sessions.wait()
            if args[-1] == "process":
                blocks.wait()
            return rpc(deadline, *args, **kwargs)

        with patch.object(restore, "_rex_json", read):
            with self.assertRaisesRegex(ValueError, "multiple blocks"):
                restore.restore("R1")
        self.assertEqual(len(deadlines), 1)
        self.assertFalse(self.cluster.create_calls)

    def test_parallel_scan_never_uses_partial_results(self):
        self.add_scan_target(SID_ORIG, WID_ORIG, BID_OTHER)
        self.add_scan_target(SID_NEW, WID_NEW, BID_NEW)
        self.write_tasks({"R1": self.ticket_row()})
        rpc = restore._rex_json
        for failure in ("inspect", "process", "program_resume_records"):
            with self.subTest(failure=failure):
                def read(deadline, *args, **kwargs):
                    if SID_NEW in args and failure in args:
                        raise subprocess.CalledProcessError(1, ["rex", *args])
                    return rpc(deadline, *args, **kwargs)

                with patch.object(restore, "_rex_json", read):
                    with self.assertRaises(subprocess.CalledProcessError):
                        restore.restore("R1")
                self.assertFalse(self.cluster.create_calls)
                self.assertFalse(list(self.root.glob("restored-*.json")))

    def test_parallel_scan_limits_probes_in_one_session(self):
        self.cluster.add_session(SID_ORIG)
        bids = [f"block:00000000-0000-0000-0000-{i:012d}" for i in range(50, 56)]
        for bid in bids:
            self.cluster.add_block(SID_ORIG, WID_ORIG, bid, proc=dict(pid=100, name="zsh"))
        spec = restore._parse_ticket("R1", {"R1": self.ticket_row()})
        rpc = restore._rex_json
        pair = threading.Barrier(2, timeout=5)
        threads = set()

        def read(deadline, *args, **kwargs):
            if args[-1] == "process":
                threads.add(threading.get_ident())
                pair.wait()
            return rpc(deadline, *args, **kwargs)

        with patch.object(restore, "SCAN_WORKERS", 2), patch.object(restore, "_rex_json", read):
            scan = restore._scan_live(time.monotonic() + 10, spec)
        self.assertEqual(len(threads), 2)
        self.assertEqual(scan["known_block_ids"], set(bids))


if __name__ == "__main__":
    unittest.main()
