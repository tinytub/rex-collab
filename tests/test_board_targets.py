import json
import subprocess
import unittest
from unittest.mock import patch

from scripts import board_data as board


class TargetStatesTests(unittest.TestCase):
    def setUp(self):
        self.bid1 = "block:00000000-0000-0000-0000-000000000001"
        self.bid2 = "block:00000000-0000-0000-0000-000000000002"
        self.bid3 = "block:00000000-0000-0000-0000-000000000003"
        self.endpoint = "unix:///rex"
        self.rows = [
            dict(task="R1", member=self.bid1, session="session:a", state="running", endpoint=self.endpoint),
            dict(task="R2", member=self.bid2, session="session:b", state="accepted", endpoint=self.endpoint),
            dict(task="R3", member=self.bid3, session="session:c", state="resolved", endpoint=self.endpoint),
        ]
        self.listed = [self.bid1, self.bid2]
        self.calls = []
        self.run = self.enterContext(patch("subprocess.run", side_effect=self.rex))

    def rex(self, cmd, **kwargs):
        self.assertEqual(cmd[:2], ["rex", "--autostart=false"])
        self.assertTrue(0 < kwargs["timeout"] <= board.TIMEOUT)
        args = tuple(cmd[2:])
        self.calls.append(args)
        if args == ("whoami", "--json"):
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"endpoint": self.endpoint}))
        if args == ("block", "ls", "-A", "-q", "--short=false"):
            return subprocess.CompletedProcess(cmd, 0, stdout="\n".join(self.listed) + "\n")
        raise AssertionError(args)

    def test_global_batch_includes_closed_tickets_and_moved_sessions(self):
        self.assertEqual(board.target_states(self.rows),
                         {"R1": "present", "R2": "present", "R3": "closed"})
        self.assertEqual(self.calls, [("whoami", "--json"), ("block", "ls", "-A", "-q", "--short=false")])
        self.assertTrue(all(args[0] != "block" or args[1] == "ls" for args in self.calls))

    def test_empty_tasks_needs_no_rex_call(self):
        self.assertEqual(board.target_states([]), {})
        self.run.assert_not_called()

    def test_endpoint_mismatch_and_invalid_member_stay_unknown(self):
        rows = [*self.rows,
                dict(task="R4", member=self.bid1, session="session:d", endpoint="unix:///other"),
                dict(task="R5", member=self.bid1, session="session:e", endpoint=self.endpoint),
                dict(task="R6", member="block:short", session="session:f", endpoint=self.endpoint),
                dict(task="R7", member=self.bid1, session="session:g")]
        rows[4]["member"] = None
        self.assertEqual(board.target_states(rows), {
            "R1": "present", "R2": "present", "R3": "closed",
            "R4": "unknown", "R5": "unknown", "R6": "unknown", "R7": "unknown",
        })

    def test_errors_keep_all_unknown(self):
        for error in (subprocess.TimeoutExpired("rex", 4), FileNotFoundError(),
                      subprocess.CalledProcessError(1, "rex"), TimeoutError()):
            self.calls.clear()
            self.run.side_effect = error
            self.assertEqual(board.target_states(self.rows),
                             {"R1": "unknown", "R2": "unknown", "R3": "unknown"})

    def test_empty_or_invalid_list_keeps_all_unknown(self):
        variants = ["", "\n \n", self.bid1 + "\nblock:truncated", self.bid1 + "\nnot-a-block",
                    self.bid1 + "\nblock:00000000-0000-0000-0000-00000000000A",
                    self.bid1 + "\n" + self.bid2 + "\ngarbage line"]
        for output in variants:
            with patch("subprocess.run", side_effect=lambda cmd, output=output, **kw: subprocess.CompletedProcess(
                    cmd, 0, stdout=json.dumps({"endpoint": self.endpoint})
                    if cmd[2:] == ["whoami", "--json"] else output)):
                self.assertEqual(board.target_states(self.rows),
                                 {"R1": "unknown", "R2": "unknown", "R3": "unknown"}, output)

    def test_invalid_whoami_keeps_all_unknown(self):
        with patch("subprocess.run", side_effect=lambda cmd, **kw: subprocess.CompletedProcess(
                cmd, 0, stdout="{bad")):
            self.assertEqual(board.target_states(self.rows),
                             {"R1": "unknown", "R2": "unknown", "R3": "unknown"})


if __name__ == "__main__":
    unittest.main()
