import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import failover as fail
sys.path.pop(0)


class FailoverTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.args = SimpleNamespace(session="session:" + "1" * 8 + "-1111-1111-1111-" + "1" * 12,
                                    source="block:11111111-1111-1111-1111-111111111111",
                                    standby="block:22222222-2222-2222-2222-222222222222",
                                    role="lead", task="job1", timeout=60)
        self.enterContext(patch.dict(os.environ, REX_BLOCK=self.args.source))

    def test_hook_records_only_current_idle_quota_error(self):
        event = dict(hookEventName="Stop", lastUserInput="[job1] private", terminationReason="ERROR",
                     fullyIdle=True, error="Model quota exhausted")
        claim = fail.task_file(self.root, self.args.source, "job1")
        signal = claim.with_suffix(".quota")
        fail.stop_event(self.root, event)
        self.assertFalse(signal.exists())
        claim.write_text("active")
        for change in (dict(fullyIdle=False), dict(lastUserInput="[other] private"),
                       dict(error="HTTP 429"), dict(terminationReason="USER_CANCELED"),
                       dict(error="account suspended"), dict(hookEventName="PostToolUse")):
            fail.stop_event(self.root, {**event, **change})
            self.assertFalse(signal.exists())
        fail.stop_event(self.root, event)
        self.assertEqual(signal.read_bytes(), b"")

    def test_quota_requires_terminal_error_and_current_prompt(self):
        lines = ["> [job1] inspect", "Error: Model quota exhausted", ">", "───"]
        self.assertTrue(fail.native_quota({"state": "error"}, lines, "job1"))
        for state in ("working", "done", "blocked", "idle"):
            self.assertFalse(fail.native_quota({"state": state}, lines, "job1"))
        for msg in ("HTTP 429", "Temporary error", "Permission denied", "quota exceeded?", "billing disabled"):
            self.assertFalse(fail.native_quota({"state": "error", "msg": msg}, lines, "job1"))
        self.assertFalse(fail.native_quota({"state": "error"}, lines+["other output"], "job1"))
        with self.assertRaises(ValueError):
            fail.native_quota({"state": "error"}, lines+["> [other] prompt"], "job1")

    def test_draft_menu_and_approval_never_accept_input(self):
        empty = ["───", "› Ask Codex to do anything", "───"]
        fail.check_prompt("codex", empty)
        fail.check_prompt("claude-code", ["───", "❯", "───"])
        for lines in (["───", "› draft", "───"], ["› Watch now"] + empty,
                      ["Press esc dismiss"] + empty, empty + ["Allow this command?"]):
            with self.assertRaises(ValueError):
                fail.check_prompt("codex", lines)

    def test_wrong_owner_and_background_job_are_unsafe(self):
        proc = dict(pid=7, name="agy", cwd=os.getcwd(), path="/bin/agy")
        record = dict(app="antigravity", owner=dict(pid=7, name="agy"))
        for records in ([], [record, record], [dict(record, owner=dict(pid=5, name="agy"))]):
            with patch.object(fail, "read_rex", side_effect=[json.dumps({"foreground": proc}),
                                                           json.dumps({"records": records})]):
                with self.assertRaises(ValueError):
                    fail.status(100, "s", "b")

    def simulate(self, *, change=False, send_error=False, refresh=False):
        src = ("antigravity", 1, "agy", "/bin/agy")
        dest = ("codex", 2, "codex", "/bin/codex")
        error = (src, dict(state="error", msg="Quota exceeded"))
        statuses = [(src, dict(state="idle")), error, error, error, (dest, dict(state="idle")), (dest, dict(state="done"))]
        standby = (dest, "time", b"fingerprint")
        screens = [["> [job1] private pane text"]] * 2
        if refresh:
            statuses.insert(1, (src, dict(state="idle", updated_at="now")))
            screens.insert(0, ["> earlier"])
        with patch.object(fail, "emit") as emitted, patch.object(fail.time, "sleep"), \
                patch.object(fail, "status", side_effect=statuses), \
                patch.object(fail, "standby", side_effect=[standby, None if change else standby]), \
                patch.object(fail, "read_rex", return_value='{"endpoint":"unix:///test"}'), \
                patch.object(fail, "screen", side_effect=screens), \
                patch.dict(fail.helpers, observe=lambda *args: "report"), \
                patch.object(fail.subprocess, "run") as send:
            self.emitted = emitted
            self.send = send
            if send_error:
                send.side_effect = TimeoutError
            return fail.monitor(self.args, self.root, "approved scope")

    def test_single_dispatch_uses_brief_only_and_never_replays(self):
        self.assertEqual(self.simulate(), 0)
        self.assertEqual(self.send.call_count, 2)
        args, kwargs = self.send.call_args_list[0]
        self.assertEqual(args[0][-4:], ["-s", self.args.session, "-b", self.args.standby])
        self.assertIn("approved scope", kwargs["input"])
        self.assertNotIn("two short lines", kwargs["input"])
        self.assertNotIn("on the second line", kwargs["input"])
        self.assertIn("all findings", kwargs["input"])
        self.assertNotIn("private pane text", kwargs["input"])
        with self.assertRaises(FileExistsError):
            self.simulate()
        self.send.assert_not_called()

    def test_ambiguous_delivery_is_never_retried(self):
        with self.assertRaises(TimeoutError):
            self.simulate(send_error=True)
        with self.assertRaises(FileExistsError):
            self.simulate()
        self.send.assert_not_called()

    def test_standby_change_cancels_delivery(self):
        with self.assertRaisesRegex(ValueError, "Standby changed"):
            self.simulate(change=True)
        self.send.assert_not_called()

    def test_only_user_policy_can_authorize_roles(self):
        config = self.root / ".config/rex-collab/config.toml"
        config.parent.mkdir(parents=True)
        policy = ('[failover]\nenabled = true\nmode = "passive"\nscope = "read-only"\n'
                  'roles = ["lead"]\nstandby_priority = ["codex", "claude-code"]\n')
        with patch.object(Path, "home", return_value=self.root), patch.object(fail.shutil, "which") as which:
            self.assertIsNone(fail.preference("lead"))
            config.write_text(policy)
            self.assertEqual(fail.preference("lead"), ["codex", "claude"])
            which.side_effect = lambda name: name == "claude"
            self.assertEqual(fail.preference("lead"), ["claude"])
            self.assertIsNone(fail.preference("worker"))
            for old, new in (("passive", "active"), ("read-only", "write"), ("true", "1"),
                             ("codex", "arbitrary")):
                config.write_text(policy.replace(old, new))
                with self.assertRaises(ValueError):
                    fail.preference("lead")
            config.write_text(policy.replace("true", "false"))
            self.assertIsNone(fail.preference("lead"))

    def test_untagged_lead_binds_exact_prompt(self):
        record = dict(state="error", msg="Quota exceeded")
        digest = fail.prompt_digest("> review main")
        self.assertTrue(fail.native_quota(record, ["> review main"], "generated", digest))
        for lines in ([], ["> review main", "> new task"]):
            with self.assertRaises(ValueError):
                fail.native_quota(record, lines, "generated", digest)

    def test_only_transient_claude_hints_can_disappear(self):
        base = ["Welcome", "───", "❯", "───", "auto mode"]
        startup = ["Welcome", "● high · /effort", "───", "❯", "───", "auto mode · ← for agents"]
        state = (("claude-code", 1, "claude", "/bin/claude"), dict(state="idle", updated_at="now"))
        with patch.object(fail, "status", return_value=state), patch.object(
                fail, "screen", side_effect=[startup, base, base + ["unexpected"], base + ["Allow this?"]]):
            before = fail.standby(100, "s", "b")
            self.assertEqual(before, fail.standby(100, "s", "b"))
            self.assertNotEqual(before, fail.standby(100, "s", "b"))
            with self.assertRaises(ValueError):
                fail.standby(100, "s", "b")

    def test_lead_turn_includes_wrapped_prompt(self):
        digest = fail.source_prompt(["> review", "first branch", "● Working"], 0)
        record = {"state": "error", "msg": "Quota exceeded"}
        self.assertTrue(fail.native_quota(record, ["> review", "first branch", "Error: x"], "job1", digest))
        with self.assertRaisesRegex(ValueError, "turn changed"):
            fail.native_quota(record, ["> review", "second branch"], "job1", digest)

    def test_managed_binding_requires_both_pins_and_launcher_commit(self):
        from io import StringIO
        self.args.managed = True
        for source, standby, reason in ((9, 2, "Source changed"), (1, 9, "Standby changed")):
            self.args.source_pin = fail.pin(("antigravity", source, "agy", "/bin/agy"))
            self.args.standby_pin = fail.pin((("codex", standby, "codex", "/bin/codex"), "time", b"fingerprint"))
            with self.assertRaisesRegex(ValueError, reason):
                self.simulate()
            self.send.assert_not_called()
        self.args.standby_pin = fail.pin((("codex", 2, "codex", "/bin/codex"), "time", b"fingerprint"))
        with patch.object(sys, "stdin", StringIO("")):
            self.assertEqual(self.simulate(), 1)
        self.send.assert_not_called()

    def test_launcher_timeout_cannot_leave_authorized_child(self):
        with patch.object(fail, "DEFAULT_ROOT", self.root), patch.object(fail.subprocess, "Popen") as popen, \
                patch.object(fail.time, "monotonic", side_effect=[0, 16]):
            proc = popen.return_value
            proc.poll.return_value = None
            a = self.args
            result = fail.launch(a.session, a.source, a.standby, a.role, a.task, "brief", None, "origin", "dest")
        self.assertEqual(result["state"], "inspect")
        proc.stdin.write.assert_called_once_with('"brief"\n')
        proc.terminate.assert_called_once()
        proc.wait.assert_called_once()
        self.assertEqual(json.loads(Path(result["events"]).read_text())["state"], "cancelled")

    def test_worker_ignores_idle_refresh_before_short_turn(self):
        self.args.role = "worker"
        self.args.before_dispatch = True
        self.assertEqual(self.simulate(refresh=True), 0)
        self.assertEqual(self.send.call_count, 2)
        self.assertIn("replacement worker", self.send.call_args_list[0].kwargs["input"])
        self.assertEqual(self.emitted.call_args.args, ("reported",))
        for field in ("session", "role", "source", "standby", "task"):
            self.assertEqual(self.emitted.call_args.kwargs[field], getattr(self.args, field))
