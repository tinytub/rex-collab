import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from scripts import board_data as board


class BoardDataTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory())) / "registry"
        self.enterContext(patch.dict(board.life, ROOT=root))
        self.path = root / "tasks.json"
        self.sid = "session:00000000-0000-0000-0000-000000000001"
        self.bid = "block:00000000-0000-0000-0000-000000000002"
        self.proc = dict(pid=12, name="claude", path="/bin/claude", cwd="/project")
        self.row = dict(task="R1", team="team", role="api", project="/project", cli="claude",
                        member=self.bid, session=self.sid, state="submitted", created=1, scope="work",
                        check="test", writes=[], endpoint="unix:///rex", **self.proc)
        self.wid = "window:00000000-0000-0000-0000-000000000003"
        self.block = dict(block_id=self.bid, label="api", window_id=self.wid)
        self.view = dict(session_id=self.sid, block=self.block)
        self.status = dict(owner=dict(pid=12, name="claude"), app="claude-code", state="working")
        self.responses = {
            ("whoami", "--json"): dict(endpoint="unix:///rex"),
            ("block", "inspect", self.bid, "-s", self.sid, "--json"): self.view,
            ("block", "call", "-s", self.sid, "-b", self.bid, "process"): dict(foreground=self.proc),
            ("block", "call", "-s", self.sid, "-b", self.bid, "program_status"): dict(records=[self.status]),
        }
        self.run = self.enterContext(patch("subprocess.run", side_effect=self.rex))

    def rex(self, cmd, **kwargs):
        self.assertEqual(cmd[:2], ["rex", "--autostart=false"])
        self.assertTrue(0 < kwargs["timeout"] <= board.TIMEOUT)
        self.assertIn(tuple(cmd[2:]), self.responses)
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(self.responses[tuple(cmd[2:])]))

    def save(self, data):
        self.path.parent.mkdir(exist_ok=True)
        tmp = self.path.with_suffix(".new")
        tmp.write_text(json.dumps(data))
        tmp.replace(self.path)

    def test_atomic_registry_includes_closed_and_other_projects(self):
        self.assertEqual(board.load_tasks(), [])
        self.assertFalse(self.path.parent.exists())
        self.save({"R1": self.row})
        tmp = self.path.with_suffix(".new")
        tmp.write_text("{")
        self.assertEqual(board.load_tasks(), [self.row])
        other = dict(self.row, task="R2", state="resolved", project="/other")
        self.save({"R1": self.row, "R2": other})
        self.assertEqual(board.load_tasks(), [self.row, other])
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        self.run.assert_not_called()

    def test_corruption_and_io_errors_are_visible(self):
        for data in ([], {"R1": None}, {"R2": self.row}, {"R1": dict(self.row, writes="path")},
                     {"R1": dict(self.row, created=True)}, {"R1": dict(self.row, note=[])}):
            self.save(data)
            with self.assertRaises(ValueError):
                board.load_tasks()
        self.path.write_text("{")
        with self.assertRaises(ValueError):
            board.load_tasks()
        with patch.object(Path, "read_text", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                board.load_tasks()

    def test_offline_and_closed(self):
        closed = [dict(self.row, task=state, state=state) for state in ("accepted", "resolved")]
        self.assertEqual(board.sample(closed), {})
        self.run.assert_not_called()
        self.save({"R1": self.row})
        for error, expected in ((FileNotFoundError(), "offline"), (subprocess.TimeoutExpired("rex", 4), "unknown")):
            self.run.side_effect = error
            self.assertEqual(board.sample([self.row, *closed]), {"R1": expected})
            with self.assertRaises((OSError, ValueError)):
                board.verify_target(self.row)

    def test_program_status_requires_current_owner(self):
        for state in ("working", "blocked", "error", "done", "idle", "other"):
            self.status["state"] = state
            self.assertEqual(board.sample([self.row]), {"R1": "unknown" if state == "other" else state})
        for change in (dict(owner=dict(pid=13, name="claude")), dict(app="codex"), dict(id="job")):
            with patch.dict(self.status, **change):
                self.assertEqual(board.sample([self.row]), {"R1": "inspect"})

    def test_same_pid_changed_thread_cannot_focus(self):
        row = dict(self.row, cli="codex", thread_id=self.sid.split(":")[1])
        self.save({"R1": row})
        record = dict(chosen=True, program="codex", owner={"pid": row["pid"]},
                      command=["codex", "resume", self.bid.split(":")[1]])
        self.responses["block", "call", "-s", self.sid, "-b", self.bid,
                       "program_resume_records"] = dict(records=[record])
        with self.assertRaises(ValueError):
            board.verify_target(row)
        record["command"][-1] = row["thread_id"]
        self.assertEqual(board.verify_target(row), self.wid)
        with self.assertRaises(ValueError):
            board.verify_target(self.row)

    def test_identity_checked_for_sampling_and_jump(self):
        self.save({"R1": dict(self.row, state="acknowledged", step=1)})
        self.assertEqual(board.verify_target(dict(self.row, live="working")), self.wid)
        for target, change in ((self.view, dict(session_id="other")), (self.block, dict(label="new")),
                               (self.block, dict(window_id="window:short")),
                               (self.block, dict(block_id="other")), (self.proc, dict(pid=13)),
                               (self.proc, dict(path="/new")), (self.proc, dict(cwd="/other")),
                               (self.responses[("whoami", "--json")], dict(endpoint="unix:///other"))):
            with patch.dict(target, **change):
                self.assertEqual(board.sample([self.row]), {"R1": "inspect"})
                with self.assertRaises(ValueError):
                    board.verify_target(self.row)
        for change in (dict(member="block:123"), dict(session="session:123"), dict(endpoint="tcp://rex")):
            row = dict(self.row, **change)
            self.save({"R1": row})
            with patch.dict(self.responses[("whoami", "--json")], endpoint=row["endpoint"]), \
                    self.assertRaises(ValueError):
                board.verify_target(row)

    def test_verify_rechecks_registry_after_rex(self):
        for change in (dict(state="accepted"), dict(created=2), dict(team="other"), dict(continues="R0")):
            self.save({"R1": dict(self.row, **change)})
            with self.assertRaises(ValueError):
                board.verify_target(self.row)
        self.run.assert_not_called()
        self.save({"R1": self.row})

        def close(*args, **kwargs):
            self.save({"R1": dict(self.row, state="resolved")})
            return self.rex(*args, **kwargs)

        self.run.side_effect = close
        with self.assertRaises(ValueError):
            board.verify_target(self.row)

    def test_new_observations_do_not_replace_the_assignment(self):
        event = dict(kind="step", step=1, text="Checked", at=5)
        row = dict(self.row, run_id="A")
        current = dict(row, events=[event], reported_at=8, state="reported", result="Ready")
        self.save({"R1": current})
        self.assertEqual(board.verify_target(row), self.wid)
        with self.assertRaises(ValueError):
            board.verify_target(dict(row, run_id="B"))
        self.save({"R1": dict(current, events=[dict(event, text=[])])})
        with self.assertRaisesRegex(ValueError, "events"):
            board.load_tasks()
        (self.path.parent / "runs.json").write_text('{"A": {}}')
        with self.assertRaisesRegex(ValueError, "run"):
            board.load_runs()

    def test_round_limits_running_and_queued_reads(self):
        release = Event()
        rows = [dict(self.row, task=str(i)) for i in range(12)]
        with patch.object(board, "TIMEOUT", 0.2), \
                patch.object(board, "_status", side_effect=lambda *_: release.wait(2)) as status:
            try:
                self.assertEqual(board.sample(rows), {row["task"]: "unknown" for row in rows})
                self.assertEqual(status.call_count, 4)
            finally:
                release.set()
