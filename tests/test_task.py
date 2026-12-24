from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from importlib.util import module_from_spec, spec_from_file_location
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
from unittest.mock import patch

if __package__:
    from .test_release_team import RexFixture, life, SID, BID, OLD, TICKET, SCREEN
else:
    from test_release_team import RexFixture, life, SID, BID, OLD, TICKET, SCREEN

spec = spec_from_file_location("task", Path(life.__file__).with_name("task.py"))
task = module_from_spec(spec)
spec.loader.exec_module(task)


class TaskTests(RexFixture):
    def setUp(self):
        super().setUp()
        self.mode()
        self.create()
        for key in ("registry", "load_records", "read"):
            self.enterContext(patch.object(task, key, getattr(life, key)))
        self.enterContext(patch.object(task, "life", vars(life)))
        self.enterContext(patch.object(task, "helpers", life.helpers))
        self.enterContext(patch.dict(life.helpers["observe"].__globals__, read_rex=self.rex))
        self.submit = self.enterContext(patch("subprocess.run"))
        self.data = dict(task="R1", member=BID, session=SID, role="api", team=self.setup.team,
                         scope="Review limits", check="Give evidence", writes=[], context="private context")
        self.screen = "Welcome\n────\n❯\n────\nstatus"
        self.status["state"] = "idle"

    def test_concurrent_send_and_conflicting_replay(self):
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(task.send, [self.data, self.data]))
        self.assertEqual(sorted(x["duplicate"] for x in results), [False, True])
        self.assertEqual(self.submit.call_count, 1)
        args, kwargs = self.submit.call_args
        self.assertEqual(args[0][-4:], ["-s", SID, "-b", BID])
        self.assertIn("private context", kwargs["input"])
        self.assertNotIn("private context", (life.ROOT / "tasks.json").read_text())
        for change in (dict(scope="Changed"), dict(context="different"), dict(member=OLD), dict(task="R2")):
            with self.assertRaises(ValueError):
                task.send(dict(self.data, **change))
        self.assertEqual(self.submit.call_count, 1)

    def test_ambiguous_submission_never_replays_even_after_resolve(self):
        self.submit.side_effect = subprocess.TimeoutExpired("rex", 2)
        with self.assertRaises(subprocess.TimeoutExpired):
            task.send(self.data)
        self.assertEqual(task.send(self.data)["state"], "uncertain")
        self.assertNotIn("ack", task.resume("R1", 0))
        self.invoke("bind", "--task", BID, "R2", code=1)
        task.record("R1", "resolve", note="Owner verified no execution")
        self.assertTrue(task.send(self.data)["duplicate"])
        self.assertEqual(self.submit.call_count, 1)

    def test_resume_keeps_ack_progress_and_acceptance_after_cleanup(self):
        task.send(self.data)
        self.status["state"] = "working"
        for screen in ("❯ [R1 ACK]", "⏺ [R1 ACK]\n❯ new turn", "⏺ [R2 ACK]", "⏺ [R1 ACK] echo"):
            self.screen = screen
            self.assertNotIn("ack", task.resume("R1", 0))
        self.screen = "⏺ [R1 ACK]"
        self.assertEqual(task.resume("R1", 0)["ack"], "explicit")
        with self.assertRaises(ValueError):
            task.record("R1", "accept", note="Too soon")
        self.screen = "⏺ [R1 PROGRESS] 3 checking"
        self.assertEqual(task.resume("R1", 0)["step"], 3)
        task.record("R1", "checkpoint", note="Check consumer next")
        self.status["state"] = "done"
        self.screen = SCREEN.replace("⏺ ", "⏺ [R1 ACK]\n")
        with redirect_stdout(StringIO()):
            resumed = task.resume("R1", 2)
        self.assertEqual((resumed["state"], resumed["ack"], resumed["step"]), ("reported", "explicit", 3))
        self.assertEqual(resumed["note"], "Check consumer next")
        self.invoke("complete", *TICKET, code=1)
        self.assertFalse(self.sent)
        task.record("R1", "accept", note="Verified result")
        self.assertEqual(self.invoke("complete", *TICKET), {BID: "closed"})
        closed = task.resume("R1", 0)
        self.assertEqual((closed["state"], closed["note"], closed["evidence"]),
                         ("accepted", "Check consumer next", "Verified result"))
        with self.assertRaises(ValueError):
            task.record("R1", "resolve", note="Conflicting outcome")
        self.assertTrue(task.send(self.data)["duplicate"])
        self.assertEqual(self.submit.call_count, 1)

    def test_implicit_ack_no_acceptance_and_pid_change(self):
        task.send(self.data)
        self.screen = SCREEN
        self.status["state"] = "done"
        with patch.dict(self.proc, pid=13):
            self.assertEqual(task.resume("R1", 0)["live"], "inspect")
        row = task.resume("R1", 0)
        self.assertEqual((row["state"], row["ack"]), ("reported", "implicit"))
        self.assertEqual(self.submit.call_count, 1)

    def test_reject_wrong_team_reserved_draft_busy_and_write_conflict(self):
        for change in (dict(team="wrong"), dict(role="agy-standby-claude"), dict(agent="codex")):
            with self.assertRaises(ValueError):
                task.send(dict(self.data, **change))
        with patch.object(self, "screen", self.screen.replace("❯", "❯ draft")), self.assertRaises(ValueError):
            task.send(self.data)
        with patch.dict(self.status, state="working"), self.assertRaises(ValueError):
            task.send(self.data)
        self.submit.assert_not_called()
        task.send(dict(self.data, writes=["scripts"]))
        with self.assertRaisesRegex(ValueError, "Overlapping"):
            task.send(dict(self.data, task="R2", member=OLD, writes=["scripts/task.py"]))

    def test_borrowed_worker_does_not_acquire_release_rights(self):
        self.setup.reuse(BID)
        with self.assertRaises(ValueError):
            task.send(self.data)
        task.send(dict(self.data, borrowed=True, agent="claude", pid=11))
        self.assertEqual(self.invoke("list"), [])
        self.assertEqual(self.invoke("complete", *TICKET), {BID: "untracked"})

    def test_startup_review_is_recoverable_even_when_kept(self):
        self.setup.reuse(BID)
        setup = life.Setup(self.endpoint, True)
        result = dict(session_id=SID, blocks={"api": BID}, added=[BID],
                      review=dict(base="base", tasks={"api": "R1"}))
        setup.finish(result, {"dev": [{"block": dict(label="api", options=dict(command=["claude"], cwd=os.getcwd()))}]})
        self.screen = SCREEN
        self.status["state"] = "done"
        row = task.resume("R1", 0)
        self.assertEqual((row["delivery"], row["state"]), ("startup", "reported"))
        with self.assertRaises(ValueError):
            task.send(self.data)
        self.submit.assert_not_called()

    def test_unrelated_project_and_closed_ticket_listing(self):
        task.send(self.data)
        task.record("R1", "resolve", note="Confirmed no active work")
        for args, count in (([], 0), (["--team", self.setup.team], 1), (["--team", "other"], 0)):
            out = StringIO()
            with patch("sys.argv", ["task.py", "list", *args]), redirect_stdout(out):
                self.assertEqual(task.main(), 0)
            self.assertEqual(len(json.loads(out.getvalue())), count)
        with patch("os.getcwd", return_value="/different"), self.assertRaises(ValueError):
            task.resume("R1", 0)

    def test_early_ack_and_progress_survive_timeout(self):
        task.send(self.data)
        self.status["state"] = "working"
        self.screen = "⏺ [R1 ACK]\n⏺ [R1 PROGRESS] 1 inspected"
        out = StringIO()
        with redirect_stdout(out):
            row = task.resume("R1", 1)
        self.assertEqual((row["state"], row["step"], row["wait"]), ("acknowledged", 1, "timeout"))
        self.assertEqual([json.loads(line)["state"] for line in out.getvalue().splitlines()],
                         ["acknowledged", "progress"])
        self.assertNotIn("inspected", out.getvalue())
        self.assertTrue(task.send(self.data)["duplicate"])
