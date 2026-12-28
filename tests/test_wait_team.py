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

    def sample(self, text, state="done", pid=1, app="codex", follow=False, on_display=None):
        status = {"state": state, "app": app, "owner": {"pid": pid}}
        self.read.side_effect = [json.dumps({"records": [status]}), text,
                                 '{"foreground":{"pid":1}}']
        return team.observe(sid, a, "R42", 99, follow=follow, on_display=on_display)

    def test_codex_quota_footer_after_scrolled_report(self):
        body = "• Match checked\n[R42 DONE]\n"
        warning = "⚠ weekly limit: 18% left · /status"
        self.assertEqual(self.sample(body + warning), "report")
        reset = "⚠ weekly limit: 14% left · resets at 8:52 PM on 27 Dec · /status"
        self.assertEqual(self.sample(body + reset), "report")
        pair = "[R42 DONE] [result] checked [/]\n[R42 DONE]\n"
        self.assertEqual(self.sample("• Evidence\n" + pair + warning), "report")
        self.assertEqual(self.sample("› Task\n" + pair + warning), "pending")
        self.assertEqual(self.sample(body + "unrelated"), "pending")
        self.assertEqual(self.sample(body + warning + "\n› new task"), "pending")
        self.assertEqual(self.sample(body + warning, app="claude-code"), "pending")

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

    def test_agy_ack_after_thought_is_scoped_to_current_turn(self):
        echo = ["> [R42] start with", "[R42 ACK]"]
        reply = echo + ["▸ Thought for 8s, 1.0k tokens", "[R42 ACK]", "[R42 DONE] verified"]
        self.assertTrue(team.acknowledged(reply, "R42", "antigravity"))
        self.assertFalse(team.acknowledged(reply, "R42", "codex"))
        for lines in (echo, reply + ["> another request"], reply[:-2] + ["[R4 ACK]"]):
            self.assertFalse(team.acknowledged(lines, "R42", "antigravity"))

    def test_evidence_between_ack_and_done_stays_in_the_same_response(self):
        reply = "⏺ [R42 ACK]\n283 + 491 = 774\n[R42 DONE] verified\n[R42 DONE]\n✻ Worked for 2s"
        self.assertEqual(self.sample(reply, app="claude-code"), "report")
        for change in ("⏺ [R41 ACK]", "⏺ [R42 ACK]\n⏺ Run tests", "⏺ [R42 ACK]\n❯ other turn"):
            self.assertEqual(self.sample(reply.replace("⏺ [R42 ACK]", change), app="claude-code"), "pending")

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

    def test_live_progress_needs_a_current_foreground_header_and_evidence(self):
        text = "⏺ [R42 PROGRESS] 1 found issue"
        self.assertEqual(self.sample(text, "working", follow=True), 1)
        self.assertEqual(self.sample(text, "working"), "pending")
        self.assertEqual(self.sample(text, "done", follow=True), "pending")
        self.assertEqual(self.sample(text, "working", pid=2, follow=True), "inspect")
        for line in ("❯ " + text, text + "\n❯ new task", "• [R42 PROGRESS] 1",
                     "• [R42 DONE] premature", "• [R41 PROGRESS] 1 stale"):
            self.assertEqual(self.sample(line, "working", follow=True), "running")

    def test_simulated_agy_and_input_precedence(self):
        line = "▸ [R42 PROGRESS] 2 validated"
        self.assertEqual(self.sample(line, "working", app="antigravity", follow=True), 2)
        self.assertEqual(self.sample(line + "\nDo you want to proceed?", "working",
                                     app="antigravity", follow=True), "waiting_input")
        self.assertEqual(self.sample("▸ [R42 DONE] verified", app="antigravity", follow=True), "report")
        self.assertEqual(self.sample("⏺ [R42 FAILED] build", follow=True), "failed")

    def test_follow_stalls_once_recovers_and_never_repolls_a_report(self):
        now = [0]
        delays = []
        events = []
        def advance(delay):
            now[0] += delay
            delays.append(delay)
        with patch.object(team, "observe", side_effect=[
                "running", "report", 1, 1, 1, 1, 1, 2, "report"]) as observe, \
                patch.object(team.time, "monotonic", side_effect=lambda: now[0]), \
                patch.object(team.time, "sleep", side_effect=advance):
            status, results = team.wait(sid, {a:"A", b:"B"}, 60, emit=events.append, stall=3)
        self.assertEqual([x["state"] for x in events],
                         ["running", "report", "progress", "stalled", "progress", "report"])
        self.assertEqual([x["step"] for x in events if x["state"] == "progress"], [1, 2])
        self.assertEqual(status, "observed")
        self.assertEqual(results[a]["observed_ms"], sum(delays) * 1000)
        self.assertGreater(max(delays), 1)
        self.assertEqual(sum(c.args[1] == b for c in observe.call_args_list), 1)

    def test_follow_timeout_and_attention_do_not_disclose_text_or_accept_progress(self):
        events = []
        self.read.side_effect = ['{"records":[{"app":"codex","owner":{"pid":1},"state":"working"}]}',
                                 '• [A PROGRESS] 1 private', '{"foreground":{"pid":1}}', TimeoutError()]
        status, results = team.wait(sid, {a:"A", b:"B"}, 10, emit=events.append)
        self.assertEqual((status, results[a]["state"]), ("timeout", "progress"))
        self.assertNotIn("private", json.dumps([events, results]))
        for state in ("failed", "waiting_input", "inspect", "blocked"):
            with patch.object(team, "observe", return_value=state):
                self.assertEqual(team.wait(sid, {a:"A"}, 10, emit=events.append)[0], "attention")

    def test_follow_waits_for_background_child_even_with_a_visible_verdict(self):
        primary = {"state": "done", "app": "claude-code", "owner": {"pid": 1}}
        for child_state, expected in (("working", "running"), ("done", "report")):
            child = dict(primary, id="child", state=child_state)
            self.read.side_effect = [json.dumps({"records": [primary, child]}),
                                     "⏺ [R42 DONE] verified", '{"foreground":{"pid":1}}']
            self.assertEqual(team.observe(sid, a, "R42", 99, follow=True), expected)

    def test_omp_uses_completed_turn_not_composer_or_prompt_echo(self):
        reply = "[R42] review\n[R42 PROGRESS] 1 read file\n[R42 DONE] verdict\n[R42 DONE]"
        footer = "\n\uf017 15.7s · 18K tok this turn\n─────\n❯ suggested next task\n─────\nmodel"
        def sample(text, state="done", name="omp"):
            record = {"state": state, "app": "omp", "owner": {"pid": 11}}
            self.read.side_effect = [json.dumps({"records": [record]}), text,
                                     json.dumps({"foreground": {"pid": 11, "name": name}})]
            return team.observe(sid, a, "R42", 99, follow=True)
        self.assertEqual(sample(reply + footer), "report")
        recap = footer.replace("this turn", "this turn\n※ recap: Verified the answer.")
        self.assertEqual(sample(reply + recap), "report")
        self.assertEqual(sample(recap.replace("Verified the answer.", "[R42 DONE] verdict")), "pending")
        self.assertEqual(sample(reply + recap.replace("※ recap:", "new input:")), "pending")
        speed = footer.replace("\n─────", "\n\uf0e4 47.3 tok/s\n─────", 1)
        self.assertEqual(sample(reply + speed), "report")
        for cost in ("$0.01", "<$0.01"):
            self.assertEqual(sample(reply + speed.replace("tok this", f"tok · {cost} this")), "report")
        self.assertEqual(sample(reply + speed.replace("tok/s", "tok/")), "report")
        self.assertEqual(sample(reply.replace("verdict", "verdict\n" + "line\n" * 140) + footer), "report")
        self.assertEqual(sample(reply + footer, "working"), 1)
        self.assertEqual(sample(reply + footer, name="sh"), "inspect")
        self.assertEqual(sample(reply + footer, "blocked"), "waiting_input")
        self.assertEqual(sample(reply + footer, "error"), "failed")
        for text in (reply, reply + footer + "\n[R43] new request" + footer,
                     "[R42] reply with [R42 DONE] and repeat\n[R42 DONE]" + footer,
                     "[R42 DONE] text" + footer, reply.replace("R42", "R41") + footer):
            self.assertEqual(sample(text), "pending")
        for tag in ("BLOCKED", "FAILED"):
            self.assertEqual(sample(reply.replace("DONE", tag) + footer), tag.lower())

    def test_repeat_is_per_turn_and_cleared_by_edits_and_progress(self):
        read = "\uf00c Read private.py"
        self.assertEqual(team.repeated_work([read, read, read], "A", "omp"), "read")
        for split in ("[A PROGRESS] 1 result", "\uf00c Edit a.py", "[A] another task"):
            self.assertIsNone(team.repeated_work([read, read, split, read], "A", "omp"))
        self.assertIsNone(team.repeated_work(["⏺ Read 3 files"] * 3, "A", "claude-code"))
        self.assertEqual(team.repeated_work(["⏺ Bash(go test ./...)"] * 3, "A", "claude-code"), "test")
        self.assertEqual(team.repeated_work(["✓ SnapCompact"] * 3, "A", "omp"), "compact")

    def test_repeat_hint_does_not_recount_polls_leak_or_end_the_wait(self):
        events = []
        def frame(state, text):
            return [json.dumps({"records": [{"app": "omp", "owner": {"pid": 1}, "state": state}]}),
                    text, '{"foreground":{"pid":1,"name":"omp"}}']
        read = "\uf00c Read private.py\n"
        for count in (1, 3):
            events.clear()
            self.read.side_effect = frame("working", read * count) * 4 + frame(
                "done", "[A DONE] verified\n[A DONE]\n1s · 2K tok this turn")
            with patch.object(team.time, "sleep"):
                status, results = team.wait(sid, {a:"A"}, 10, emit=events.append)
            self.assertEqual((status, results[a]["state"]), ("observed", "report"))
            self.assertEqual(sum(x["state"] == "repeated_work" for x in events), int(count == 3))
            self.assertNotIn("private", json.dumps(events))

    def test_omp_mistyped_reply_is_never_accepted_or_confused_with_an_older_turn(self):
        tail = ["[R42] review", "[R4 DONE] verdict", "[R4 DONE]", "3s · 1K tok this turn"]
        self.assertEqual(team.omp_receipt(tail, "R42"), "inspect")
        self.assertEqual(team.omp_receipt(tail, "R4"), "pending")
        self.assertEqual(team.omp_receipt(tail, "R43"), "pending")

    def test_omp_quoted_examples_do_not_become_prompts_or_receipts(self):
        prompt = "\x1b[0m\x1b[48;2;24;24;37m "
        quote = " \x1b[0m\x1b[38;2;166;227;161m"
        screen = "\n".join([prompt + "[R42] review", " [R42 ACK]", quote + "[step] example",
                            quote + "[R4] sample", quote + "[R42 PROGRESS] 1 [step] example [/]",
                            " [R42 PROGRESS] 1 [step] real [/]", " [R42 DONE] verified",
                            " [R42 DONE]", "3s · 1K tok this turn"])
        lines = list(team.omp_lines(screen))
        self.assertEqual(team.omp_receipt(lines, "R42"), "report")
        self.assertEqual(team.display_progress(lines, "R42", "omp"), [(1, "step", "real")])
        for bad in (screen.replace(quote + "[R4]", prompt + "[R4]"),
                    screen.replace(" [R42 DONE]", quote + "[R42 DONE]")):
            self.assertEqual(team.omp_receipt(list(team.omp_lines(bad)), "R42"), "pending")
        italic = "\x1b[0m\x1b[3m\x1b[38;2;150;156;181m"
        wrapped = screen + "\n" + italic + "※ recap: checked\n" + italic + "continuation"
        self.assertEqual(team.omp_receipt(list(team.omp_lines(wrapped)), "R42"), "report")
        for extra in ("new input", italic + "[R43] next", prompt + "[R44] next"):
            self.assertEqual(team.omp_receipt(list(team.omp_lines(wrapped + "\n" + extra)), "R42"), "pending")

    def test_omp_result_on_next_line_does_not_start_a_new_turn(self):
        screen = ("[R42] sum\n[R42 ACK]\n[R42 DONE] sum is 85\n[result] 85 [/]\n"
                  "[R42 DONE]\n3s · 1K tok this turn")
        lines = list(team.omp_lines(screen))
        self.assertEqual(team.omp_receipt(lines, "R42"), "report")
        self.assertTrue(team.acknowledged(lines, "R42", "omp"))
        for prompt in ("\x1b[48;2;24;24;37m[result] 85 [/]", "[other] 85 [/]"):
            changed = screen.replace("[result] 85 [/]", prompt)
            self.assertEqual(team.omp_receipt(list(team.omp_lines(changed)), "R42"), "pending")

    def test_omp_prompt_guard_includes_wrapped_recap(self):
        italic = "\x1b[0m\x1b[3m\x1b[38;2;150;156;181m"
        text = f"{italic}※ recap: checked\n{italic}Allow this command?"
        self.assertEqual(self.sample(text, "working", app="omp"), "blocked")

    def test_display_stops_at_first_terminator(self):
        for app, bullet in (("claude-code", "⏺"), ("codex", "•"), ("antigravity", "▸"), ("omp", "")):
            with self.subTest(app=app):
                prefix = bullet + " " if bullet else ""
                body = [prefix + "[R42 PROGRESS] 1 [step] ready [/] private [/]",
                        prefix + "[R42 DONE] [result] ok [/] private [/]"]
                items = []
                if app == "omp":
                    team.omp_receipt(body + ["[R42 DONE]", "3s · 1K tok this turn"], "R42", on_result=items.append)
                else:
                    team.receipt(body, "R42", app, on_result=items.append)
                self.assertEqual(items, ["ok"])
                self.assertEqual(team.display_progress(body, "R42", app), [(1, "step", "ready")])

    def test_display_progress_reports_explicit_markers_in_order(self):
        items = []
        collect = lambda *args: items.append(args)
        text = "\n".join([
            "⏺ [R42 PROGRESS] 1 [step] read API",
            "  hidden continuation",
            "⏺ [R42 PROGRESS] 2 [retrying] rerun tests",
            "⏺ [R42 PROGRESS] 2 [recovered] tests pass",
            "⏺ [R42 PROGRESS] 2 [step] read API",
            "⏺ plain body private",
        ])
        state = self.sample(text, "working", follow=True, on_display=collect)
        self.assertEqual(state, 2)
        self.assertEqual(items, [(1, "step", "read API"), (2, "retrying", "rerun tests"),
                                 (2, "recovered", "tests pass"), (2, "step", "read API")])
        self.assertNotIn("hidden", json.dumps(items))
        self.assertNotIn("private", json.dumps(items))
        items.clear()
        self.assertEqual(self.sample("⏺ [R42 PROGRESS] 1 legacy", "working", follow=True,
                                     on_display=collect), 1)
        self.assertEqual(items, [])
        self.assertEqual(self.sample("▸ [R42 PROGRESS] 1 [step] agy", "working", app="antigravity",
                                     follow=True, on_display=collect), 1)
        self.assertEqual(items, [(1, "step", "agy")])

    def test_display_ignores_echo_other_turn_task_and_unverified_lines(self):
        items = []
        collect = lambda *args: items.append(args)
        for text in (
            "❯ [R42 PROGRESS] 1 [step] echo",
            "> [R42 PROGRESS] 1 [step] echo",
            "❯ [R42] task\n  [R42 PROGRESS] 1 [step] wrapped",
            "⏺ [R41 PROGRESS] 1 [step] stale task",
            "[R42 PROGRESS] 1 [step] no bullet",
            "▸ [R42 PROGRESS] 1 [step] wrong bullet",
            "⏺ [R42 PROGRESS] 1 [unknown] bad kind",
            "⏺ [R42 PROGRESS] 1 [step]",
            "⏺ [R42 PROGRESS] 0 [step] zero",
            "⏺ [R42 PROGRESS] 1 [step] old turn\n❯ next task",
            "⏺ [R42 PROGRESS] 1 [step] body\n─\n❯ next turn",
        ):
            items.clear()
            self.sample(text, "working", follow=True, on_display=collect)
            self.assertEqual(items, [], text)
        self.assertEqual(self.sample("⏺ [R42 PROGRESS] 1 [step] wrong pid", "working", pid=2,
                                     follow=True, on_display=collect), "inspect")
        self.assertEqual(items, [])

    def test_display_recovers_progress_and_verified_result_on_terminal_states(self):
        items = []
        collect = lambda *args: items.append(args)
        text = "⏺ [R42 PROGRESS] 1 [step] inspected\n⏺ [R42 DONE] [result] summary"
        self.assertEqual(self.sample(text, on_display=collect), "report")
        self.assertEqual(items, [(1, "step", "inspected"), (0, "result", "summary")])
        items.clear()
        footer = ("⏺ [R42 PROGRESS] 1 [step] inspected\n⏺ [R42 DONE] [result] summary\n"
                  "evidence line\n[R42 DONE]")
        self.assertEqual(self.sample(footer, on_display=collect), "report")
        self.assertEqual(items, [(1, "step", "inspected"), (0, "result", "summary")])
        for state, expected in (("blocked", "waiting_input"), ("error", "failed")):
            items.clear()
            self.assertEqual(self.sample(
                "⏺ [R42 PROGRESS] 1 [step] visible\n⏺ [R42 DONE] [result] no",
                state, follow=True, on_display=collect), expected)
            self.assertEqual(items, [(1, "step", "visible")])
        for text in ("⏺ [R42 BLOCKED] [result] nope", "❯ [R42 DONE] [result] echo",
                     "[R42 DONE] [result] plain", "⏺ [R42 DONE] [result] old\n❯ next",
                     "⏺ [R41 DONE] [result] old", "⏺ [R42 DONE] verdict",
                     "⏺ [R42 DONE] [result]"):
            items.clear()
            state = self.sample(text, on_display=collect)
            self.assertIn(state, ("blocked", "pending", "report"))
            self.assertNotIn("result", [kind for _, kind, _ in items])
        items.clear()
        self.assertEqual(self.sample(
            "⏺ [R42 DONE] [result] old\n❯ next turn\n⏺ [R42 DONE] [result] new",
            on_display=collect), "report")
        self.assertEqual(items, [(0, "result", "new")])

    def test_omp_display_uses_completed_turn_body_and_verified_result(self):
        def sample(text, state="done", on_display=None, name="omp"):
            record = {"state": state, "app": "omp", "owner": {"pid": 11}}
            self.read.side_effect = [json.dumps({"records": [record]}), text,
                                     json.dumps({"foreground": {"pid": 11, "name": name}})]
            return team.observe(sid, a, "R42", 99, follow=True, on_display=on_display)
        items = []
        collect = lambda *args: items.append(args)
        footer = "\n\uf017 15.7s · 18K tok this turn\n─────\n❯ [R42 PROGRESS] 9 [step] draft [/]\n─────\nmodel"
        reply = ("[R42] task\n[R42 PROGRESS] 1 [step] read file [/]\n"
                 "[R42 PROGRESS] 2 [retrying] rerun [/]\n[R42 DONE] [result] final [/]\n[R42 DONE]")
        self.assertEqual(sample(reply + footer, on_display=collect), "report")
        self.assertEqual(items, [(1, "step", "read file"), (2, "retrying", "rerun"),
                                 (0, "result", "final")])
        items.clear()
        example = reply.replace("read file [/]", "read file on its own line").replace("final [/]", "example")
        self.assertEqual(sample(example + footer, on_display=collect), "report")
        self.assertEqual(items, [(2, "retrying", "rerun")])
        items.clear()
        unverified = ("[R42] task\n[R42 DONE] [result] private [/]\n" +
                      footer.replace("[R42 PROGRESS] 9 [step] draft", "suggestion"))
        self.assertEqual(sample(unverified, on_display=collect), "pending")
        self.assertEqual(items, [])
        items.clear()
        wrong = ("[R41] other task\n[R42 PROGRESS] 1 [step] stale [/]\n"
                 "[R42 DONE] [result] stale [/]\n[R42 DONE]\n" + footer)
        self.assertEqual(sample(wrong, on_display=collect), "pending")
        self.assertEqual(items, [])
        items.clear()
        blocked = ("[R42] task\n[R42 PROGRESS] 1 [step] seen [/]\n[R42 BLOCKED] [result] no\n"
                   "[R42 BLOCKED]\n" + footer)
        self.assertEqual(sample(blocked, on_display=collect), "blocked")
        self.assertEqual(items, [(1, "step", "seen")])
        items.clear()
        legacy = "[R42] task\n[R42 PROGRESS] 1 read file\n[R42 DONE] verdict\n[R42 DONE]\n" + footer
        self.assertEqual(sample(legacy, on_display=collect), "report")
        self.assertEqual(items, [])
        items.clear()
        self.assertEqual(sample(reply + footer, name="sh", on_display=collect), "inspect")
        self.assertEqual(items, [])

    def test_wait_forwards_display_without_leaking_text_or_deduplicating(self):
        events, items = [], []
        def frame(state, text):
            return [json.dumps({"records": [{"app": "codex", "owner": {"pid": 1}, "state": state}]}),
                    text, '{"foreground":{"pid":1}}']
        progress = ("⏺ [R42 PROGRESS] 1 [step] secret progress\n"
                    "⏺ [R42 PROGRESS] 2 [retrying] secret retry")
        self.read.side_effect = (frame("working", progress) +
                                 frame("done", progress + "\n⏺ [R42 DONE] [result] secret result"))
        with patch.object(team.time, "sleep"):
            status, results = team.wait(sid, {a: "R42"}, 10, emit=events.append,
                                        on_display=lambda *args: items.append(args))
        self.assertEqual(status, "observed")
        self.assertEqual(results[a]["state"], "report")
        self.assertEqual(items, [(1, "step", "secret progress"), (2, "retrying", "secret retry"),
                                 (1, "step", "secret progress"), (2, "retrying", "secret retry"),
                                 (0, "result", "secret result")])
        self.assertNotIn("secret", json.dumps([events, results]))

    def test_wait_display_callback_without_emit_still_observes_progress(self):
        items = []
        def frame(state, text):
            return [json.dumps({"records": [{"app": "codex", "owner": {"pid": 1}, "state": state}]}),
                    text, '{"foreground":{"pid":1}}']
        self.read.side_effect = (frame("working", "⏺ [A PROGRESS] 1 [step] one") +
                                 frame("done", "⏺ [A PROGRESS] 1 [step] one\n⏺ [A DONE] [result] done"))
        with patch.object(team.time, "sleep"):
            status, results = team.wait(sid, {a: "A"}, 10,
                                        on_display=lambda *args: items.append(args))
        self.assertEqual((status, results[a]["state"]), ("observed", "report"))
        self.assertEqual(items, [(1, "step", "one"), (1, "step", "one"), (0, "result", "done")])
