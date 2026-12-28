from contextlib import nullcontext
import json
import unittest
from unittest.mock import Mock, patch

from scripts import board_settle as settle, terminal_report as report


PROMPT = "[R1] Finish with [R1 DONE] plus verdict and evidence."
REPLY = "[R1 DONE] [result] checked [/]\nproof\n[R1 DONE]"
ROW = dict(task="R1", cli="codex", conversation_id="cid", digest=settle._digest(PROMPT),
           state="acknowledged", generation=2, session="sid", member="bid", pid=123, name="codex")


def event(kind, **fields):
    return dict(type="event_msg", payload=dict(type=kind, turn_id="T", **fields))


def codex(reply=REPLY):
    return [event("task_started"),
            dict(type="response_item", payload=dict(role="user", content=[dict(text=PROMPT)])),
            event("task_complete", last_agent_message=reply)]


class SettlementTests(unittest.TestCase):
    def test_original_dispatch_and_current_terminal_only(self):
        self.assertEqual(settle._report(ROW, codex()), ("T", "DONE", REPLY))
        for events in (codex(PROMPT), codex("[R1 DONE]"), codex(REPLY.replace("R1", "R2")),
                       codex() + [event("task_started")], codex() + [event("turn_aborted")],
                       codex() + [codex()[1]], codex()[:2], codex(REPLY + "\nmore")):
            with self.subTest(events=events), self.assertRaises(ValueError):
                settle._report(ROW, events)
        with self.assertRaises(ValueError):
            settle._report(dict(ROW, digest="replaced"), codex())

    def test_result_caption_must_immediately_precede_done(self):
        reply = "[result] checked [/]\n\n[R1 DONE]"
        self.assertEqual(settle._report(ROW, codex(reply))[1], "DONE")
        for bad in (reply.replace("DONE", "FAILED"), reply.replace("checked", ""),
                    reply.replace("[/]", "[/]\ncontinued"), reply.replace("[/]", "")):
            with self.assertRaises(ValueError):
                settle._report(ROW, codex(bad))

    def test_conflicting_terminal_verdicts_are_rejected(self):
        conflicts = (
            "[R1 BLOCKED] waiting\n[result] checked [/]\n[R1 DONE]",
            "[R1 BLOCKED]\n[result] checked [/]\n[R1 DONE]",
            "[R1 FAILED] build broke\n[result] checked [/]\n[R1 DONE]",
            "  [R1 BLOCKED] waiting\n[result] checked [/]\n[R1 DONE]",
            "[R1 BLOCKED] waiting\n[R1 DONE] fixed\n[R1 DONE]",
            "[R1 DONE] fixed\n[R1 FAILED] retry error\n[R1 DONE]",
            "[R1 DONE] ok\n[R1 BLOCKED] blocked\n[R1 BLOCKED]",
            "[R1 BLOCKED] blocked\n[R1 FAILED] failed\n[R1 FAILED]",
        )
        for bad in conflicts:
            with self.subTest(reply=bad), self.assertRaises(ValueError):
                settle._report(ROW, codex(bad))
        valid = (
            ("BLOCKED", "[R1 ACK]\n[R1 BLOCKED] need input\n[R1 BLOCKED]"),
            ("FAILED", "[R1 PROGRESS] 1 running\n[R1 FAILED] test failed\n[R1 FAILED]"),
            ("DONE", "[R1 ACK]\n[R1 PROGRESS] 1 inspected\n[result] checked [/]\n[R1 DONE]"),
            ("DONE", "[R1 DONE] [result] checked [/]\n[R2 BLOCKED] unrelated\nNo [R1 BLOCKED] issue.\n[R1 DONE]"),
        )
        for expected, reply in valid:
            with self.subTest(reply=reply):
                self.assertEqual(settle._report(ROW, codex(reply)), ("T", expected, reply))

    def test_claude_wrap_and_new_input(self):
        row = dict(ROW, cli="claude")
        def entry(role, content, stop=None):
            return dict(type=role, sessionId="cid", uuid="U",
                        message=dict(content=content, stop_reason=stop))
        wrapped = '\n\n<pasted_content id="affa">\n' + PROMPT[:21] + '\n</pasted_content id="affa">\n\n' + PROMPT[21:]
        entries = [entry("user", wrapped), entry("user", [dict(type="tool_result")]),
                   entry("assistant", [dict(type="text", text=REPLY)], "end_turn")]
        self.assertEqual(settle._report(row, entries), ("U", "DONE", REPLY))
        split = dict(row, digest=settle._digest(PROMPT[:21] + "\n" + PROMPT[21:]))
        self.assertEqual(settle._report(split, entries), ("U", "DONE", REPLY))
        whole = '\n\n<pasted_content id="affa">\n' + PROMPT + '\n</pasted_content id="affa">\n'
        self.assertEqual(settle._report(row, [entry("user", whole), *entries[1:]]), ("U", "DONE", REPLY))
        with self.assertRaises(ValueError):
            settle._report(row, [entry("user", whole + "edited"), *entries[1:]])
        for extra in (entry("user", REPLY), entry("assistant", [], "tool_use")):
            with self.assertRaises(ValueError):
                settle._report(row, entries + [extra])

    def test_claude_summary_requires_matching_boundary_and_latest_dispatch(self):
        row = dict(ROW, cli="claude")
        user = dict(type="user", sessionId="cid", uuid="request", message=dict(content=PROMPT))
        boundary = dict(type="system", subtype="compact_boundary", sessionId="cid", logicalParentUuid="request")
        summary = dict(user, uuid="summary", isCompactSummary=True, message=dict(content="continuation"))
        reply = dict(type="assistant", uuid="turn", sessionId="cid",
                     message=dict(stop_reason="end_turn", content=[dict(type="text", text=REPLY)]))
        chain = [user, boundary, dict(type="attachment"), summary]
        self.assertEqual(settle._report(row, chain + [reply]), ("turn", "DONE", REPLY))
        other = dict(user, uuid="later", message=dict(content="new request"))
        for entries in ([user, summary], [user, dict(boundary, logicalParentUuid="wrong"), summary],
                        [user, dict(boundary, sessionId="other"), summary], chain + [other],
                        [user, boundary, other, summary], [user, boundary, dict(summary, isCompactSummary=False)]):
            with self.assertRaises(ValueError):
                settle._report(row, entries + [reply])

    def setUp(self):
        self.tasks = {"R1": dict(ROW), "R2": dict(ROW, task="R2", conversation_id="other")}
        self.save = Mock()
        life = dict(registry=nullcontext, load_records=lambda name: (self.tasks, self.save))
        self.enterContext(patch.object(settle.data, "_release_life", return_value=life))
        self.verify = self.enterContext(patch.object(settle.data, "verify_target"))
        self.read = self.enterContext(patch.dict(settle.data.life, read=Mock()))
        self.status = dict(app="codex", state="idle", owner=dict(pid=123, name="codex"))
        self.read["read"].side_effect = lambda *a: json.dumps(dict(records=[self.status]))
        self.source = self.enterContext(patch.object(settle, "_source", return_value=("T", "DONE", REPLY)))

    def test_cancellation_and_explicit_single_ticket_settlement(self):
        other = self.tasks["R2"].copy()
        for answer in (False, None, "Y"):
            self.assertFalse(settle.settle(ROW, lambda *_: answer))
        self.save.assert_not_called()
        confirm = Mock(return_value=True)
        self.assertTrue(settle.settle(ROW, confirm))
        confirm.assert_called_once_with(ROW, REPLY)
        self.assertEqual(self.verify.call_count, 5)
        self.assertEqual(self.tasks["R2"], other)
        closed = self.tasks["R1"]
        self.assertEqual(closed["state"], "resolved")
        self.assertIn("R1 DONE", closed["evidence"])
        self.assertEqual(closed["manual_settlement"]["sha256"], settle._digest(REPLY))
        self.assertNotIn("proof", json.dumps(closed))
        with self.assertRaises(ValueError):
            settle.settle(ROW, confirm)
        self.save.assert_called_once()

    def test_recheck_after_prompt(self):
        def changed(row, reply):
            self.tasks["R1"]["generation"] += 1
            return True
        with self.assertRaises(ValueError):
            settle.settle(ROW, changed)
        self.tasks["R1"] = dict(ROW)
        self.source.side_effect = [("T", "DONE", REPLY), ("T", "DONE", REPLY+"!")]
        with self.assertRaises(ValueError):
            settle.settle(ROW, lambda *_: True)
        self.source.side_effect = None
        self.verify.side_effect = [None, ValueError("process changed")]
        with self.assertRaises(ValueError):
            settle.settle(ROW, lambda *_: True)
        self.save.assert_not_called()

    def test_live_busy_or_conflicting_binding_blocks_preview(self):
        confirm = Mock()
        for key, value in [("state", "working"), ("id", "background"), ("owner", dict(pid=9))]:
            with patch.dict(self.status, {key: value}), self.assertRaises(ValueError):
                settle.settle(ROW, confirm)
        self.tasks["R2"]["conversation_id"] = "cid"
        with self.assertRaises(ValueError):
            settle.settle(ROW, confirm)
        confirm.assert_not_called()
        self.save.assert_not_called()

    def test_markdown_list_and_numbered_conflicting_verdicts_are_rejected(self):
        conflicts = (
            "- [R1 BLOCKED] waiting\n[R1 DONE] checked\n[R1 DONE]",
            "* [R1 BLOCKED] waiting\n[R1 DONE] checked\n[R1 DONE]",
            "+ [R1 FAILED] broke\n[R1 DONE] checked\n[R1 DONE]",
            "1. [R1 BLOCKED] waiting\n[R1 DONE] checked\n[R1 DONE]",
            "2) [R1 FAILED] broke\n[R1 DONE] checked\n[R1 DONE]",
            "  - [R1 BLOCKED] waiting\n[R1 DONE] checked\n[R1 DONE]",
            "  10. [R1 FAILED]\n[R1 DONE] checked\n[R1 DONE]",
            "- [x] [R1 BLOCKED] waiting\n[R1 DONE] checked\n[R1 DONE]",
            "- [ ] [R1 FAILED] broke\n[R1 DONE] checked\n[R1 DONE]",
            "- [R1 DONE] checked\n[R1 BLOCKED] waiting\n[R1 BLOCKED]",
            "1. [R1 DONE] checked\n[R1 FAILED] broke\n[R1 FAILED]",
            "- [R1 DONE] checked\n[R1 DONE]",
            "1. [R1 DONE] checked\n[R1 DONE]",
        )
        for bad in conflicts:
            with self.subTest(reply=bad), self.assertRaises(ValueError):
                settle._report(ROW, codex(bad))

    def test_inline_references_and_fenced_examples_vs_sole_authorization(self):
        valid = (
            ("DONE", "[R1 DONE] [result] checked [/]\n- No [R1 BLOCKED] issue.\n1. Avoid [R1 FAILED] regression.\n[R1 DONE]"),
            ("DONE", "[R1 DONE] [result] checked [/]\n`[R1 BLOCKED]` is unused\n- `[R1 FAILED]` is only for errors\n[R1 DONE]"),
            ("DONE", "[R1 DONE] [result] checked [/]\n```md\n[R1 BLOCKED] example\n- [R1 FAILED] list example\n```\n[R1 DONE]"),
            ("DONE", "[R1 DONE] [result] checked [/]\n~~~\n1. [R1 FAILED] tilde example\n~~~\n[R1 DONE]"),
            ("DONE", "[R1 DONE] [result] checked [/]\n````md\n```\n[R1 BLOCKED] nested example\n```\n````\n[R1 DONE]"),
        )
        for expected, reply in valid:
            with self.subTest(reply=reply):
                self.assertEqual(settle._report(ROW, codex(reply)), ("T", expected, reply))

        rejected = (
            "```md\n[R1 DONE] example\n```\n[R1 DONE]",
            "```\n[result] example [/]\n```\n[R1 DONE]",
            "`[R1 DONE] example`\n[R1 DONE]",
            "See [R1 DONE] example\n[R1 DONE]",
            "```md\n[R1 DONE] example\n[R1 DONE]",
            "```[R1 BLOCKED]```\n[R1 BLOCKED] actual\n[R1 DONE] checked\n[R1 DONE]",
        )
        for bad in rejected:
            with self.subTest(reply=bad), self.assertRaises(ValueError):
                settle._report(ROW, codex(bad))

    def test_standalone_result_caption_edge_cases(self):
        flush = "[result] checked[/]\n\n[R1 DONE]"
        self.assertEqual(settle._report(ROW, codex(flush))[1], "DONE")
        for bad in (
            "[result] [/] fake [/]\n[R1 DONE]",
            "[result] checked [/] extra\n[R1 DONE]",
            "[result] checked [/] private [/]\n[R1 DONE]",
            "[result] checked [/]\n```\nexample\n```\n[R1 DONE]",
        ):
            with self.subTest(reply=bad), self.assertRaises(ValueError):
                settle._report(ROW, codex(bad))

    def test_result_caption_helper(self):
        cases = (
            ("[R1 DONE] [result] checked [/]\n[R1 DONE]", "checked"),
            ("[R1 DONE] [result] checked[/]\n[R1 DONE]", "checked"),
            ("[result] checked[/]\n[R1 DONE]", "checked"),
            ("[R1 DONE] [result] ok [/] private [/]\n[R1 DONE]", "ok"),
            ("[R1 DONE] [result] ok[/] private\n[R1 DONE]", "ok"),
            ("[result] ok [/] private [/]\n[R1 DONE]", "ok"),
            ("[R1 DONE] [result] first [/]\n[R1 DONE] [result] second[/]\n[R1 DONE]", "second"),
            ("[R1 DONE] [result] valid [/]\n```\n[R1 DONE] [result] fenced [/]\n```\n`[R1 DONE] [result] inline [/]`\n- [R1 DONE] [result] listed [/]\n[R2 DONE] [result] other [/]\n[R1 BLOCKED] [result] wrong [/]\n[R1 DONE] [result] unclosed\n[R1 DONE]", "valid"),
        )
        for reply, expected in cases:
            with self.subTest(reply=reply):
                self.assertEqual(report.result_caption(reply, "R1"), expected)

        empty_cases = (
            "",
            "   ",
            None,
            "[R1 DONE] [result] [/] private [/]\n[R1 DONE]",
            "[R1 DONE] [result] unclosed\n[R1 DONE]",
            "```\n[R1 DONE] [result] fenced [/]\n```\n[R1 DONE]",
            "~~~\n[result] fenced [/]\n~~~\n[R1 DONE]",
            "```md\n[result] unclosed fence [/]\n[R1 DONE]",
            "`[R1 DONE] [result] inline [/]`\n[R1 DONE]",
            "See [R1 DONE] [result] prose [/]\n[R1 DONE]",
            "- [R1 DONE] [result] list [/]\n[R1 DONE]",
            "[R2 DONE] [result] other [/]\n[R1 DONE]",
            "[R1 DONE] [result] checked [/]\n[R1 BLOCKED]",
            "[R1 DONE] [result] checked [/]\n[R1 FAILED]",
            "[R1 DONE] [result] bad\x00text [/]\n[R1 DONE]",
        )
        for reply in empty_cases:
            with self.subTest(reply=reply):
                self.assertIsNone(report.result_caption(reply, "R1"))
        self.assertIsNone(report.result_caption("[R1 DONE] [result] ok [/]\n[R1 DONE]", ""))
