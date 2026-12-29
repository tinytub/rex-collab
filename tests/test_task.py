from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from importlib.util import module_from_spec, spec_from_file_location
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
from unittest.mock import Mock, patch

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
        self.enterContext(patch.dict(task.identity["verify"].__globals__, read=self.rex))
        self.submit = self.enterContext(patch("subprocess.run"))
        self.data = dict(task="R1", member=BID, session=SID, role="api", team=self.setup.team,
                         scope="Review limits", check="Give evidence", writes=[], context="private context")
        self.screen = "Welcome\n────\n❯\n────\nstatus"
        self.status["state"] = "idle"

    def test_naming_requires_one_fresh_launch_even_for_borrowed_panes(self):
        row = dict(self.data, cli="codex", digest="verified", endpoint=self.endpoint,
                   state="submitted", pid=self.proc["pid"], name=self.proc["name"],
                   path=self.proc["path"], cwd=os.getcwd(), project=os.getcwd())
        match = dict(status="matched", thread="00000000-0000-0000-0000-000000000012", name=None)
        with patch.dict(task.titles, find_thread=Mock(return_value=match),
                        name_thread=Mock(return_value={"status": "named"})):
            self.assertIsNone(task.reconcile_codex(dict(row)))
            self.setup.reuse(BID)
            setup = life.Setup(self.endpoint, True)
            with setup.creating() as record:
                record(SID, [BID])
            result = dict(session_id=SID, blocks={"api": BID}, added=[BID])
            spec = dict(command=["/bin/codex"], cwd=os.getcwd())
            setup.finish(result, {"dev": [{"block": dict(label="api", options=spec)}]})
            self.assertFalse(result["lifecycle"]["members"])
            self.assertIsNone(task.reconcile_codex(dict(row)))
            row["team"] = setup.team
            (life.ROOT / "tasks.json").write_text(json.dumps({"R1": row}))
            self.assertEqual(task.reconcile_codex(dict(row)), {"status": "named"})
            self.assertIsNone(task.reconcile_codex(dict(row)))
            for reuse_before_finish in (True, False):
                with setup.creating() as record:
                    record(SID, [BID])
                if reuse_before_finish:
                    self.setup.reuse(BID)
                setup.finish(result, {"dev": [{"block": dict(label="api", options=spec)}]})
                if not reuse_before_finish:
                    self.setup.reuse(BID)
                self.assertIsNone(task.reconcile_codex(dict(row)))

    def test_reused_bound_pane_must_still_run_original_thread(self):
        prior = dict(self.data, state="accepted", cli="codex", pid=self.proc["pid"],
                     thread_id="original", endpoint=self.endpoint)
        (life.ROOT / "tasks.json").write_text(json.dumps({"R1": prior}))
        with life.registry() as (members, save):
            members[BID]["cli"] = "codex"
            save()
        new = dict(self.data, task="R2")
        with patch.object(task, "ready"), patch.dict(task.identity, verify=Mock(side_effect=ValueError("changed"))):
            with self.assertRaisesRegex(ValueError, "changed"):
                task.send(new)
            self.submit.assert_not_called()
        with patch.object(task, "ready"), patch.dict(task.identity, verify=Mock()):
            task.send(new)
        self.assertEqual(life.load_records("tasks.json")[0]["R2"]["thread_id"], "original")

    def test_concurrent_send_and_conflicting_replay(self):
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(task.send, [self.data, self.data]))
        self.assertEqual(sorted(x["duplicate"] for x in results), [False, True])
        self.assertEqual(self.submit.call_count, 2)
        args, kwargs = self.submit.call_args_list[0]
        self.assertEqual(self.submit.call_args.args[0][-6:], ["send-key", "-s", SID, "-b", BID, "enter"])
        self.assertEqual(args[0][-4:], ["-s", SID, "-b", BID])
        self.assertIn("private context", kwargs["input"])
        self.assertNotIn("private context", (life.ROOT / "tasks.json").read_text())
        for change in (dict(scope="Changed"), dict(context="different"), dict(member=OLD), dict(task="R2")):
            with self.assertRaises(ValueError):
                task.send(dict(self.data, **change))
        self.assertEqual(self.submit.call_count, 2)

    def legacy_send(self, data):
        task.send(data)
        rows, save = life.load_records("tasks.json")
        del rows[data["task"]]["auto_receipt"]
        save()

    def test_run_progress_replay_and_summary(self):
        data = dict(self.data, run_id="review")
        with self.assertRaisesRegex(ValueError, "open run"):
            task.send(data)
        task.update_run("review", "working", "Review retry handling")
        self.legacy_send(data)
        with self.assertRaises(ValueError):
            task.send(self.data)
        self.status["state"] = "working"
        self.screen = ("⏺ [R1 PROGRESS] 1 [step] Checking\n"
                       "⏺ [R1 PROGRESS] 2 [retrying] Busy\n"
                       "⏺ [R1 PROGRESS] 3 [recovered] Available")
        for _ in range(2):
            row = task.resume("R1", 0)
            self.assertEqual([e["kind"] for e in row["events"]], ["step", "retrying", "recovered"])
        self.screen = SCREEN.replace("validated", "[result] Ready\nprivate output")
        self.status["state"] = "done"
        with redirect_stdout(StringIO()):
            reported = task.resume("R1", 2)
        self.assertEqual(reported["result"], "Ready")
        self.assertNotIn("private output", (life.ROOT / "tasks.json").read_text())
        self.assertEqual(task.resume("R1", 0)["reported_at"], reported["reported_at"])
        with self.assertRaisesRegex(ValueError, "open tickets"):
            task.update_run("review", "done", summary="Too early")
        accepted = task.record("R1", "accept", note="Confirmed")
        self.assertGreaterEqual(accepted["closed_at"], reported["reported_at"])
        task.update_run("review", "writing")
        run = task.update_run("review", "done", summary="Complete")
        self.assertEqual(task.update_run("review", "done", summary="Complete"), run)
        self.assertTrue(task.send(data)["duplicate"])
        with self.assertRaisesRegex(ValueError, "closed"):
            task.update_run("review", "working")
        with self.assertRaisesRegex(ValueError, "open run"):
            task.send(dict(data, task="R2"))

    def start_bound_run(self):
        cid = "00000000-0000-0000-0000-000000000012"
        record = dict(chosen=True, program="claude", owner=dict(pid=11),
                      command=["claude", "--resume", cid])
        self.enterContext(patch.dict(task.identity["capture"].__globals__, ROOT=life.ROOT,
                                     read=Mock(return_value=json.dumps({"records": [record]}))))
        task.update_run("work", "working", "Check")
        task.send(dict(self.data, run_id="work"))
        self.stamp = Mock(return_value=("log", 1))
        self.enterContext(patch.dict(task.terminal, source_stamp=self.stamp, file_stamp=self.stamp, read_report=Mock(
            return_value=("turn", "DONE", "[R1 DONE] passed"))))
        task.resume("R1", 0)
        task.record("R1", "accept", note="Verified")
        self.submit.reset_mock()
        return dict(self.data, run_id="work", task="R2", continues="R1", scope="Verify fix")

    def pending_native(self):
        request = self.start_bound_run()
        task.send(request)
        row = life.load_records("tasks.json")[0]["R2"]
        self.assertIs(row["auto_receipt"], True)
        proof = ("turn", "DONE", "[R2 DONE] [result] Checked [/]\nprivate\n[R2 DONE]")
        self.native = self.enterContext(patch.dict(task.terminal, read_report=Mock(return_value=proof)))["read_report"]
        return row

    def test_idle_receipt_does_not_accept_or_close_run(self):
        self.pending_native()
        self.screen = "❯ [R2] Finish with [R2 DONE] plus verdict"
        row = task.resume("R2", 0)
        self.assertEqual((row["state"], row["live"], row["result"]), ("reported", "report", "Checked"))
        self.assertEqual(row["native_receipt"]["turn"], "turn")
        self.assertNotIn("private", json.dumps(row))
        self.assertEqual(life.load_records("runs.json")[0]["work"]["phase"], "working")
        self.assertEqual(task.record("R2", "failed"), {k:v for k,v in row.items() if k != "live"})
        with self.assertRaisesRegex(ValueError, "open tickets"):
            task.update_run("work", "done", summary="not yet")
        self.assertEqual(task.record("R2", "accept", note="verified")["state"], "accepted")

    def test_only_board_caption_is_truncated(self):
        self.pending_native()
        caption = "a" * 161
        reply = f"[R2 DONE] [result] {caption} [/]\n" + "evidence\n" * 100 + "[R2 DONE]"
        self.native.return_value = ("turn", "DONE", reply)
        row = task.resume("R2", 0)
        self.assertEqual(row["result"], caption[:160])
        self.assertEqual(row["native_receipt"], task.terminal["receipt"]("turn", "DONE", reply))

    def test_native_error_is_not_a_failed_reply_or_screen_fallback(self):
        self.pending_native()
        self.status["state"] = "error"
        row = task.resume("R2", 0)
        self.assertEqual((row["state"], row["live"]), ("submitted", "inspect"))
        self.status["state"] = "done"
        self.screen = SCREEN.replace("R1", "R2")
        self.native.side_effect = ValueError("Not the same turn")
        self.assertEqual(task.resume("R2", 0)["state"], "submitted")
        self.native.side_effect = None
        task.reconcile_project()
        self.assertEqual(life.load_records("tasks.json")[0]["R2"]["state"], "reported")

    def test_accept_rechecks_live_identity_turn_and_file(self):
        self.pending_native()
        task.resume("R2", 0)
        original = self.native.return_value
        for changed in (("later", *original[1:]), ("turn", "DONE", "different")):
            self.native.return_value = changed
            with self.assertRaisesRegex(ValueError, "receipt changed"):
                task.record("R2", "accept", note="verified")
        self.native.return_value = original
        with patch.dict(task.identity, verify=Mock(side_effect=ValueError("stale"))):
            with self.assertRaisesRegex(ValueError, "stale"):
                task.record("R2", "accept", note="verified")
        self.stamp.side_effect = [("log", 1), ("log", 2)]
        with self.assertRaisesRegex(ValueError, "transcript changed"):
            task.record("R2", "accept", note="verified")
        self.assertEqual(life.load_records("tasks.json")[0]["R2"]["state"], "reported")

    def test_scan_does_not_hold_registry_lock(self):
        import fcntl
        self.pending_native()
        def scan(*args, **kwargs):
            with (life.ROOT / "lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return self.native.return_value
        self.native.side_effect = scan
        def lookup(row):
            with (life.ROOT / "lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return ("log", 1)
        self.enterContext(patch.dict(task.terminal, source_stamp=lookup))
        self.assertEqual(task.resume("R2", 0)["state"], "reported")
        self.assertEqual(task.record("R2", "accept", note="verified")["state"], "accepted")

    def test_unbound_native_never_trusts_screen(self):
        task.send(self.data)
        self.status["state"] = "done"
        self.screen = SCREEN
        self.assertEqual(task.resume("R1", 0)["live"], "pending")

    def test_timeout_last_probe_and_late_run_recheck(self):
        self.pending_native()
        timeout = ("timeout", {BID: dict(state="running")})
        with patch.dict(task.helpers, wait=Mock(return_value=timeout)):
            self.status["state"] = "working"
            self.assertEqual(task.resume("R2", 1)["wait"], "timeout")
            self.native.assert_not_called()
            self.status["state"] = "done"
            self.assertEqual(task.resume("R2", 1)["wait"], "observed")
        self.assertEqual(life.load_records("tasks.json")[0]["R2"]["state"], "reported")

    def test_late_completion_before_review_and_no_cross_project_writes(self):
        row = self.pending_native()
        with patch("os.getcwd", return_value="/another"):
            task.reconcile_project()
        self.native.assert_not_called()
        task.reconcile_project(run_id="different")
        self.native.assert_not_called()
        self.native.return_value = ("turn", "BLOCKED", "[R2 BLOCKED] reason\n[R2 BLOCKED]")
        task.update_run(row["run_id"], "review")
        self.assertEqual(life.load_records("tasks.json")[0]["R2"]["state"], "blocked")

    def test_legacy_stale_background_and_ambiguous_evidence_never_promote(self):
        row = self.pending_native()
        self.assertIsNone(task.reconcile(dict(row, auto_receipt=False)).get("native_receipt"))
        for status in ("working", "blocked", "error"):
            with patch.dict(self.status, state=status):
                task.reconcile(row)
        with patch.object(self, "records", [self.status, dict(self.status, id="child")]):
            task.reconcile(row)
        self.native.assert_not_called()
        with patch.dict(task.identity, verify=Mock(side_effect=ValueError("wrong generation"))):
            task.reconcile(row)
        self.stamp.side_effect = [("log", 1), ("log", 2)]
        task.reconcile(row)
        self.stamp.side_effect = None
        self.status["state"] = "done"
        self.screen = SCREEN.replace("R1", "R2")
        self.native.side_effect = ValueError("wrong prompt")
        self.assertEqual(task.resume("R2", 0)["live"], "pending")
        self.assertEqual(life.load_records("tasks.json")[0]["R2"], row)

    def test_concurrent_reconciliation_preserves_manual_resolution(self):
        row = self.pending_native()
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(task.reconcile, [row, row]))
        self.assertEqual(results[0], results[1])
        self.assertEqual(results[0]["state"], "reported")
        self.assertEqual(self.native.call_count, 2)
        closed = task.record("R2", "resolve", note="manual")
        task.reconcile(row)
        self.assertEqual(life.load_records("tasks.json")[0]["R2"], closed)

    def test_continue_chain_preserves_identity_and_releases_latest_ticket(self):
        data = self.start_bound_run()
        original = life.load_records("tasks.json")[0]["R1"]
        for ticket, parent in (("R2", "R1"), ("R3", "R2")):
            request = dict(data, task=ticket, continues=parent)
            self.assertFalse(task.send(request)["duplicate"])
            self.assertTrue(task.send(request)["duplicate"])
            task.terminal["read_report"].return_value = (ticket, "DONE", f"[{ticket} DONE] passed")
            task.resume(ticket, 0)
            saved = task.record(ticket, "accept", note="Verified")
            self.assertEqual(saved["continues"], parent)
            for key in ("conversation_id", "generation", "pid", "team"):
                self.assertEqual(saved[key], original[key])
        self.assertEqual(life.load_records("tasks.json")[0]["R1"], original)
        with self.assertRaisesRegex(ValueError, "already continued"):
            task.send(dict(data, task="R4"))
        with self.assertRaisesRegex(ValueError, "another assignment"):
            task.send(dict(data, continues="R3"))
        with self.assertRaisesRegex(ValueError, "Expected conversation"):
            task.send(dict(data, expected_conversation_id="another"))
        self.assertEqual(self.submit.call_count, 4)
        self.assertEqual(self.invoke("list")[0]["task"], "R3")
        self.screen = SCREEN.replace("R1", "R3")
        self.status["state"] = "done"
        with (patch.object(life, "verify_thread"),
              patch.dict(life.terminal, source_stamp=self.stamp, file_stamp=self.stamp),
              patch.object(life, "read_native", task.terminal["read_report"])):
            self.assertEqual(self.invoke("complete", "--task", BID, "R3"), {BID: "closed"})

    def test_continue_rejects_changed_assignment_and_stale_identity(self):
        data = self.start_bound_run()
        task.update_run("other", "working", "Other")
        for change in (dict(run_id="other"), dict(continues="missing"), dict(replaces="R1"),
                       dict(expected_conversation_id="different")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                task.send(dict(data, **change))
        with self.assertRaisesRegex(ValueError, "requires a run"):
            task.send(dict(self.data, task="R2", continues="R1"))
        tasks, save = life.load_records("tasks.json")
        original = tasks["R1"]
        for change in (dict(state="resolved"), dict(state="reported"), dict(member=OLD),
                       dict(team="other"), dict(pid=31), dict(generation=2),
                       dict(conversation_id=None), dict(generation=None)):
            tasks["R1"] = dict(original, **change)
            save()
            with self.subTest(change=change), self.assertRaises(ValueError):
                task.send(dict(data, expected_conversation_id=original["conversation_id"]))
        self.submit.assert_not_called()
        self.assertEqual(self.invoke("list")[0]["task"], "R1")

    def test_concurrent_borrowed_blocks_cannot_dispatch_the_same_conversation(self):
        self.setup.reuse(BID)
        cid = "00000000-0000-0000-0000-000000000012"
        inputs = [dict(self.data, task=ticket, member=bid, borrowed=True, agent="claude",
                       pid=11, expected_conversation_id=cid) for ticket, bid in (("R1", BID), ("R2", OLD))]

        def send(request):
            try:
                return task.send(request)["state"]
            except ValueError as error:
                return str(error)

        with patch.object(task, "ready"), patch.object(life, "process", return_value=self.proc), \
                patch.dict(task.identity, capture=Mock(return_value=cid), verify=Mock()), \
                ThreadPoolExecutor(2) as pool:
            self.assertCountEqual(pool.map(send, inputs), ["submitted", "Conversation has an unresolved ticket"])
        self.assertEqual(len(life.load_records("tasks.json")[0]), 1)
        self.assertEqual(len(life.load_records("occupants.json")[0]), 1)
        self.assertEqual(self.submit.call_count, 2)
        self.assertEqual(self.invoke("list"), [])

    def test_same_uuid_in_another_cli_does_not_block_continuation(self):
        data = self.start_bound_run()
        tasks, save = life.load_records("tasks.json")
        tasks["other"] = dict(tasks["R1"], task="other", member=OLD, cli="codex", state="submitted")
        save()
        self.assertFalse(task.send(data)["duplicate"])

    def test_cross_endpoint_busy_conversation_blocks_continuation_until_settled(self):
        data = self.start_bound_run()
        tasks, save = life.load_records("tasks.json")
        for state in ("uncertain", "submitted", "acknowledged", "blocked", "failed", "reported"):
            tasks["other"] = dict(tasks["R1"], member=OLD, endpoint="unix:///other", task="other",
                                  state=state, project="/other", run_id="elsewhere")
            save()
            with self.subTest(state=state), self.assertRaisesRegex(ValueError, "Conversation"):
                task.send(data)
        self.submit.assert_not_called()
        tasks["other"]["state"] = "resolved"
        save()
        self.assertFalse(task.send(data)["duplicate"])

    def test_replacement_requires_explicit_resolution_in_same_run(self):
        task.update_run("work", "working", "Check")
        task.send(dict(self.data, run_id="work"))
        new = dict(self.data, run_id="work", task="R2", replaces="R1")
        with self.assertRaisesRegex(ValueError, "resolved"):
            task.send(new)
        task.record("R1", "resolve", note="Stopped")
        self.assertFalse(task.send(new)["duplicate"])
        with self.assertRaises(ValueError):
            task.send(dict(self.data, run_id="work", task="R2"))
        self.assertEqual(self.submit.call_count, 4)

    def test_codex_timeout_cannot_downgrade_without_live_identity(self):
        with life.registry() as (members, save):
            members[BID].update(cli="codex", path="/bin/codex", name="codex")
            save()
        self.proc.update(path="/bin/codex", name="codex")
        self.status.update(app="codex", owner=dict(pid=11, name="codex"))
        self.screen = "Welcome\n────\n›\n────"
        self.submit.side_effect = [Mock(), subprocess.TimeoutExpired("rex", 2)]
        with self.assertRaises(subprocess.TimeoutExpired):
            task.send(self.data)
        self.status["state"] = "done"
        self.screen = "• [R1 DONE] old\n[R1 DONE]\n────\n›\n────"
        row = task.resume("R1", 0)
        self.assertEqual((row["auto_receipt"], row["state"], row["live"]), (True, "uncertain", "pending"))
        self.assertEqual(self.submit.call_count, 2)

    def test_enter_timeout_keeps_native_protocol_even_with_screen_done(self):
        req = self.start_bound_run()
        self.submit.side_effect = [Mock(), subprocess.TimeoutExpired("rex", 2)]
        with self.assertRaises(subprocess.TimeoutExpired):
            task.send(req)
        row = life.load_records("tasks.json")[0]["R2"]
        self.assertTrue(row["auto_receipt"])
        self.assertEqual(row["state"], "uncertain")
        self.screen = SCREEN.replace("R1", "R2")
        self.status["state"] = "done"
        source = task.terminal["read_report"]
        source.side_effect = ValueError("stale")
        self.assertEqual(task.resume("R2", 0)["live"], "pending")
        with self.assertRaises(ValueError):
            task.record("R2", "accept", note="unverified")
        self.invoke("complete", "--task", BID, "R2", code=1)
        self.assertFalse(self.sent)
        self.assertTrue(task.send(req)["duplicate"])
        self.assertEqual(self.submit.call_count, 2)
        source.side_effect = None
        source.return_value = ("T", "DONE", "[R2 DONE] [result] ok [/] private [/]\n[R2 DONE]")
        result = task.resume("R2", 0)
        self.assertEqual((result["state"], result["result"]), ("reported", "ok"))

    def test_legacy_uncertain_cannot_fall_back_to_screen(self):
        self.legacy_send(self.data)
        tasks, save = life.load_records("tasks.json")
        tasks["R1"]["state"] = "uncertain"
        save()
        self.status["state"] = "done"
        self.screen = SCREEN
        self.assertEqual(task.resume("R1", 0)["live"], "inspect")
        self.assertEqual(life.load_records("tasks.json")[0], tasks)

    def delayed_claude(self):
        task.send(self.data)
        row = life.load_records("tasks.json")[0]["R1"]
        self.assertNotIn("conversation_id", row)
        cid = "00000000-0000-0000-0000-000000000012"
        self.enterContext(patch.dict(task.identity["capture"].__globals__, ROOT=life.ROOT))
        self.capture = self.enterContext(patch.dict(task.identity, capture=Mock(return_value=cid)))["capture"]
        self.stamp = Mock(return_value=("log", 1))
        self.native = self.enterContext(patch.dict(task.terminal, source_stamp=self.stamp,
            file_stamp=self.stamp, read_report=Mock(return_value=("T", "DONE", "[R1 DONE] passed"))))["read_report"]
        return row, cid

    def test_late_claude_requires_stable_uuid_digest_and_free_conversation(self):
        row, cid = self.delayed_claude()
        self.capture.side_effect = [cid, cid[:-1] + "3"]
        task.reconcile(row)
        self.capture.side_effect = None
        self.native.side_effect = ValueError("wrong digest")
        task.reconcile(row)
        self.native.side_effect = None
        self.stamp.side_effect = [("log", 1), ("log", 1), ("log", 2)]
        task.reconcile(row)
        self.stamp.side_effect = None
        tasks, save = life.load_records("tasks.json")
        self.assertEqual(tasks["R1"], row)
        tasks["R2"] = dict(row, task="R2", member=OLD, conversation_id=cid, endpoint="unix:///other")
        save()
        task.reconcile(row)
        self.assertEqual(life.load_records("tasks.json")[0]["R1"], row)
        self.assertFalse((life.ROOT / "occupants.json").exists())
        tasks["R2"]["state"] = "accepted"
        save()
        result = task.resume("R1", 0)
        self.assertEqual((result["conversation_id"], result["generation"], result["state"]), (cid, 1, "reported"))
        task.identity["verify_occupant"](result)

    def test_late_claude_cannot_replace_another_occupant(self):
        row, cid = self.delayed_claude()
        other = task.identity["bind"](dict(row), cid[:-1] + "3", life.ROOT)
        task.reconcile(row)
        self.assertEqual(life.load_records("tasks.json")[0]["R1"], row)
        task.identity["verify_occupant"](other)

    def test_historical_failure_only_explicit_per_ticket(self):
        self.pending_native()
        tasks, save = life.load_records("tasks.json")
        tasks["R2"]["state"] = "failed"
        save()
        task.reconcile_project()
        self.native.assert_not_called()
        self.native.side_effect = ValueError("no proof")
        with self.assertRaises(ValueError):
            task.recheck_failed("R2")
        self.assertEqual(life.load_records("tasks.json")[0], tasks)
        self.native.side_effect = None
        with patch("sys.argv", ["task.py", "recheck", "R2"]), redirect_stdout(StringIO()):
            self.assertEqual(task.main(), 0)
        updated = life.load_records("tasks.json")[0]
        self.assertEqual(updated["R1"], tasks["R1"])
        self.assertEqual(updated["R2"]["state"], "reported")
        for state in ("failed", "blocked", "accepted", "resolved"):
            updated["R2"]["state"] = state
            with patch.object(task, "load_records", return_value=(updated, Mock())):
                with self.assertRaises(ValueError):
                    task.recheck_failed("R2")

    def test_enter_failure_never_replays_staged_input(self):
        self.submit.side_effect = [Mock(), subprocess.TimeoutExpired("rex", 2)]
        with self.assertRaises(subprocess.TimeoutExpired):
            task.send(self.data)
        self.assertEqual(task.send(self.data)["state"], "uncertain")
        self.assertEqual(self.submit.call_count, 2)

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
        self.legacy_send(self.data)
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
        self.assertEqual(self.submit.call_count, 2)

    def test_repeat_hint_does_not_consume_the_progress_caption(self):
        task.send(self.data)
        def wait(*args, emit, on_display, **kwargs):
            on_display(1, "step", "Checked")
            emit(dict(state="repeated_work", step=1))
            emit(dict(state="progress", step=1))
            return "timeout", {BID: {"state": "progress"}}
        with patch.dict(task.helpers, wait=wait), redirect_stdout(StringIO()):
            row = task.resume("R1", 1)
        self.assertEqual(row["events"][0]["text"], "Checked")

    def test_implicit_ack_no_acceptance_and_pid_change(self):
        self.legacy_send(self.data)
        self.screen = SCREEN
        self.status["state"] = "done"
        with patch.dict(self.proc, pid=13):
            self.assertEqual(task.resume("R1", 0)["live"], "inspect")
        row = task.resume("R1", 0)
        self.assertEqual((row["state"], row["ack"]), ("reported", "implicit"))
        self.assertEqual(self.submit.call_count, 2)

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
        cid = "00000000-0000-0000-0000-000000000012"
        with self.assertRaises(ValueError):
            task.send(self.data)
        with patch.dict(task.identity, capture=Mock(return_value=cid), verify=Mock()):
            task.send(dict(self.data, borrowed=True, agent="claude", pid=11,
                           expected_conversation_id=cid))
        self.assertEqual(self.invoke("list"), [])
        self.assertEqual(self.invoke("complete", *TICKET), {BID: "untracked"})

    def test_borrowed_identity_cli_requires_explicit_matching_conversation(self):
        self.setup.reuse(BID)
        cid = "00000000-0000-0000-0000-000000000012"
        other = "00000000-0000-0000-0000-000000000013"
        cases = [
            (dict(borrowed=True, agent=agent, pid=11), cid) for agent in ("claude", "codex", "agy")
        ] + [
            (dict(borrowed=True, agent="codex", pid=11), None),
            (dict(borrowed=True, agent="claude", pid=11, expected_conversation_id=cid), None),
            (dict(borrowed=True, agent="claude", pid=11, expected_conversation_id=other), cid),
            (dict(agent="claude", pid=11, expected_conversation_id=cid), cid),
            (dict(borrowed="true", agent="claude", pid=11, expected_conversation_id=cid), cid),
        ]
        for change, captured in cases:
            with self.subTest(change=change), \
                    patch.object(task, "ready"), patch.object(life, "process", return_value=self.proc), \
                    patch.dict(task.identity, capture=Mock(return_value=captured), verify=Mock()):
                with self.assertRaises(ValueError):
                    task.send(dict(self.data, **change))
        self.submit.assert_not_called()
        self.assertEqual(life.load_records("tasks.json")[0], {})
        self.assertEqual(life.load_records("occupants.json")[0], {})

    def test_borrowed_session_binds_generation_and_blocks_busy_conversation(self):
        self.setup.reuse(BID)
        cid = "00000000-0000-0000-0000-000000000012"
        other = "00000000-0000-0000-0000-000000000013"
        request = dict(self.data, borrowed=True, agent="codex", pid=11,
                       expected_conversation_id=cid)
        with patch.object(task, "ready"), patch.object(life, "process", return_value=self.proc), \
                patch.dict(task.identity, capture=Mock(return_value=cid), verify=Mock()):
            self.assertEqual(task.send(request)["state"], "submitted")
            row = life.load_records("tasks.json")[0]["R1"]
            self.assertEqual((row["conversation_id"], row["thread_id"], row["generation"]),
                             (cid, cid, 1))
            with self.assertRaisesRegex(ValueError, "Conversation has an unresolved ticket"):
                task.send(dict(request, task="R2", member=OLD, scope="Busy"))
            self.assertEqual(sorted(life.load_records("tasks.json")[0]), ["R1"])
            self.assertEqual(self.submit.call_count, 2)
            task.record("R1", "resolve", note="Stopped")
            with patch.dict(task.identity, capture=Mock(return_value=other)):
                task.send(dict(request, task="R3", scope="Next", expected_conversation_id=other))
        row3 = life.load_records("tasks.json")[0]["R3"]
        self.assertEqual((row3["conversation_id"], row3["generation"]), (other, 2))
        self.assertNotIn(BID, life.load_records("members.json")[0])
        self.assertEqual(self.invoke("complete", *TICKET), {BID: "untracked"})

    def test_borrowed_omp_keeps_contract_without_conversation_id(self):
        self.setup.reuse(BID)
        with patch.object(task, "ready"), patch.object(life, "process", return_value=self.proc):
            self.assertEqual(task.send(dict(self.data, borrowed=True, agent="omp", pid=11))["state"],
                             "submitted")
        row = life.load_records("tasks.json")[0]["R1"]
        self.assertEqual((row["cli"], row.get("conversation_id"), row.get("generation")),
                         ("omp", None, None))

    def test_startup_review_is_recoverable_even_when_kept(self):
        self.setup.reuse(BID)
        setup = life.Setup(self.endpoint, True)
        result = dict(session_id=SID, blocks={"api": BID}, added=[BID],
                      review=dict(base="base", tasks={"api": "R1"}))
        setup.finish(result, {"dev": [{"block": dict(label="api", options=dict(command=["claude"], cwd=os.getcwd()))}]})
        task.update_run("startup", "planning", "Verify")
        task.update_run("startup", "review", attach=["R1"])
        self.screen = SCREEN
        self.status["state"] = "done"
        row = task.resume("R1", 0)
        self.assertEqual((row["delivery"], row["state"]), ("startup", "reported"))
        self.assertEqual(row["run_id"], "startup")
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
