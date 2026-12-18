from contextlib import redirect_stderr
from importlib.util import module_from_spec, spec_from_file_location
from io import StringIO
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch
from uuid import uuid4


spec = spec_from_file_location("wait_team", Path(__file__).parents[1] / "scripts/wait-team.py")
team = module_from_spec(spec)
spec.loader.exec_module(team)
sid = "session:" + str(uuid4())
a, b = ("block:" + str(uuid4()) for _ in range(2))


class WaitTests(unittest.TestCase):
    def setUp(self):
        self.read = self.enterContext(patch.object(team, "read_rex"))

    def sample(self, text, state="done", pid=1, app="codex"):
        status = {"state": state, "app": app, "owner": {"pid": pid}}
        self.read.side_effect = [json.dumps({"records": [status]}), text,
                                 '{"foreground":{"pid":1}}']
        return team.observe(sid, a, "R42", 99)

    def test_echo_and_earlier_task_are_not_reports(self):
        self.assertEqual(self.sample("› [R42 DONE] echo\n• [R41 DONE] old"), "pending")
        self.assertEqual(self.sample("• [R42 DONE] result", "working"), "pending")
        self.assertEqual(self.sample("• [R42 DONE] result", pid=2), "inspect")
        self.assertEqual(self.sample("⏺ [R42 DONE]"), "pending")

    def test_real_markers_require_a_verdict_and_explicit_targets(self):
        for prefix in ("⏺", "•", "●"):
            self.assertEqual(self.sample(prefix + " [R42 DONE] two defects"), "report")
        self.assertEqual(self.sample("• [R42 BLOCKED] missing file"), "blocked")
        for call in self.read.call_args_list:
            self.assertIn(call.args[1], ("capture", "block"))
            self.assertIn(sid, call.args)
            self.assertIn(a, call.args)

    def test_claude_background_worker_cannot_finish_the_foreground_turn(self):
        primary = {"state": "done", "app": "claude-code", "owner": {"pid": 1}}
        child = dict(primary, id="background", state="working")
        for state, expected in (("working", "pending"), ("done", "report")):
            child["state"] = state
            self.read.side_effect = [json.dumps({"records": [primary, child]}),
                                     "⏺ [R42 DONE] verdict", '{"foreground":{"pid":1}}']
            self.assertEqual(team.observe(sid, a, "R42", 99), expected)

    def test_approval_during_work_takes_priority_over_waiting(self):
        self.assertEqual(self.sample("Do you want to proceed?", "working"), "blocked")

    def test_trust_before_hooks_returns_without_leaking_screen_text(self):
        self.read.side_effect = ['{"records":[]}', "Do you trust this folder? private"]
        status, results = team.wait(sid, {a: None}, 3)
        self.assertEqual(status, "attention")
        self.assertEqual(results[a]["state"], "blocked")
        self.assertNotIn("private", json.dumps(results))

    def test_ready_does_not_wait_for_all_or_reuse_a_ticket(self):
        with patch.object(team, "observe", side_effect=["check_input", "pending"] * 2):
            first, second = [team.wait(sid, {a: None, b: None}, 10)[1] for _ in range(2)]
        self.assertNotEqual(first[a]["task"], second[a]["task"])
        self.assertEqual(first[b], {"state": "pending"})

    def test_timeout_preserves_completed_reports(self):
        with patch.object(team, "observe", side_effect=["report", subprocess.TimeoutExpired("rex", 1)]):
            status, results = team.wait(sid, {a: "A", b: "B"}, 1)
        self.assertEqual(status, "timeout")
        self.assertEqual(results[a]["state"], "report")
        self.assertEqual(results[b]["state"], "pending")

    def test_only_pending_blocks_are_polled_again(self):
        with patch.object(team, "observe", side_effect=["pending", "report", "report"]) as observe, \
                patch.object(team.time, "sleep"):
            status, _ = team.wait(sid, {a: "A", b: "B"}, 10)
        self.assertEqual(status, "observed")
        self.assertEqual([c.args[1] for c in observe.call_args_list], [a, b, a])

    def test_short_ids_and_duplicate_assignments_fail_before_access(self):
        for args in (["--ready", "focused"], ["--ready", a, a],
                     ["--report", a, "R", "--report", b, "R"], ["--ready", b, "--timeout", "0"]):
            with patch("sys.argv", ["wait", "--session", sid, *args]), \
                    redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                team.main()
        self.read.assert_not_called()

    def test_agy_plain_report_after_tools_but_not_wrapped_prompt(self):
        echo = "> [R42] review and reply with\n  [R42 DONE] verdict"
        self.assertEqual(self.sample(echo, app="antigravity"), "pending")
        report = echo + "\n● Ran tests\n  [R42 DONE] passed" + "\n  detail" * 48
        self.assertEqual(self.sample(report, app="antigravity"), "report")
        self.assertEqual(self.sample(report), "pending")
        self.assertEqual(self.sample(report, "working", app="antigravity"), "pending")

    def test_claude_split_header_and_long_footer(self):
        def sample(text):
            return self.sample(text, app="claude-code")
        ui = "\n✻ Brewed for 52s\n────\n❯\n────\nstatus"
        self.assertEqual(sample("⏺ [R42 DONE]\n  Two findings" + ui), "report")
        self.assertEqual(sample("⏺ [R42 DONE]" + ui), "pending")
        for status, result in (("DONE", "report"), ("BLOCKED", "blocked")):
            text = f"⏺ [R42 {status}] verdict\n" + "evidence\n" * 135 + f"[R42 {status}]" + ui
            self.assertEqual(sample(text), result)
            self.assertEqual(self.sample(text, state="working"), "pending")
            self.assertEqual(self.sample(text, pid=2), "inspect")

    def test_footers_never_match_visible_echo_or_older_turn(self):
        for prompt in ("❯", "›", ">"):
            for text in ("[R42 DONE]", "evidence\n[R42 DONE]\nmore text",
                         f"{prompt} [R42] instructions\nend with\n[R42 DONE]",
                         f"⏺ [R42 DONE] old\n{prompt} other turn\n[R42 DONE]"):
                self.assertEqual(self.sample(text), "pending")
