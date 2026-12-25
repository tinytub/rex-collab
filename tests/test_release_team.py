from contextlib import redirect_stdout
import fcntl
from importlib.util import module_from_spec, spec_from_file_location
from io import StringIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

if __package__:
    from .test_create_team import team, snapshot, member
else:
    from test_create_team import team, snapshot, member

spec = spec_from_file_location("release", Path(team.__file__).with_name("release-team.py"))
life = module_from_spec(spec)
spec.loader.exec_module(life)
SID = "session:00000000-0000-0000-0000-000000000001"
BID = "block:00000000-0000-0000-0000-000000000002"
OLD = "block:00000000-0000-0000-0000-000000000003"
SIDE = "block:00000000-0000-0000-0000-000000000004"
SECOND = "block:00000000-0000-0000-0000-000000000005"
BOARD_SCRIPT = str(Path(life.__file__).with_name("board.py"))
TICKET = ("--task", BID, "R1")
SCREEN = "❯ [R1] work\n⏺ [R1 DONE] validated\n────\n❯\n────\nstatus"


class RexFixture(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(Path, "home", return_value=home))
        self.enterContext(patch.object(life, "ROOT", home / "members"))
        self.enterContext(patch.dict(life.fail, DEFAULT_ROOT=home / "watch"))
        self.enterContext(patch.dict(os.environ, REX_BLOCK=OLD))
        self.enterContext(patch.object(life, "read", self.rex))
        self.enterContext(patch.dict(life.fail["screen"].__globals__, read_rex=self.rex))
        self.config = home / ".config/rex-collab/config.toml"
        self.config.parent.mkdir(parents=True)
        self.endpoint = "unix:///rex"
        self.before = snapshot("lead")
        self.before["session_id"] = SID
        self.before["windows"][0]["layers"][0]["blocks"][0]["block_id"] = OLD
        self.view = json.loads(json.dumps(self.before))
        self.blocks = self.view["windows"][0]["layers"][0]["blocks"]
        self.blocks.append(dict(block_id=BID, label="api"))
        self.proc = dict(pid=11, name="claude", path="/bin/claude", cwd=os.getcwd())
        self.status = dict(app="claude-code", owner=dict(pid=11, name="claude"), state="done", updated_at="t")
        self.records = [self.status]
        self.screen = SCREEN
        self.sent = []
        self.crash = False
        self.setup = None

    def mode(self, mode="on-completion"):
        self.config.write_text(f'[lifecycle]\ncleanup = "{mode}"\n')

    def audit_events(self):
        return [json.loads(line) for line in (life.ROOT / "releases.jsonl").read_text().splitlines()]

    def rex(self, deadline, *args):
        if args[0] == "whoami":
            return json.dumps(dict(endpoint=self.endpoint, block_id=OLD))
        if args[0] == "session":
            self.assertEqual(args[2], SID)
            return json.dumps(self.view)
        self.assertEqual(args[args.index("-s") + 1], SID)
        self.assertEqual(args[args.index("-b") + 1], BID)
        if args[0] == "capture":
            return self.screen
        if args[-1] == "process":
            return json.dumps(dict(foreground=self.proc))
        if args[-1] == "program_status":
            return json.dumps(dict(records=self.records))
        self.assertEqual(args, ("send", "--submit", "-s", SID, "-b", BID, "/exit"))
        self.sent.append(BID)
        if self.crash:
            raise TimeoutError
        self.blocks.pop()
        return ""

    def create(self, *, keep=False, watch=None):
        self.setup = life.Setup(self.endpoint, keep)
        with self.setup.creating() as record:
            record(SID, [BID])
        result = dict(session_id=SID, blocks={"api": BID, "other": OLD} if not watch else {},
                      added=[BID], reused={"other": OLD}, failover=watch or {},
                      ready={"blocks": {BID: {"task": "R1"}}})
        groups = {"dev": [{"block": dict(label="api", options=dict(command=["/bin/claude"], cwd=os.getcwd()))}]}
        self.setup.finish(result, groups)
        return result["lifecycle"]

    def invoke(self, action, *args, code=0):
        out = StringIO()
        cmd = ["release-team.py", action]
        if action != "list":
            cmd += [self.setup.team, *args]
        with redirect_stdout(out), patch("sys.argv", cmd):
            self.assertEqual(life.main(), code)
        return json.loads(out.getvalue())


class SessionTests(RexFixture):
    def setUp(self):
        super().setUp()
        self.mode()
        self.blocks.pop(0)
        self.view["revision"] = 1
        self.kills = 0
        self.detached = []
        self.after_exit = []
        self.boards = {}
        self.ps = self.enterContext(patch.object(life.subprocess, "run"))
        self.ps.return_value = life.subprocess.CompletedProcess([], 0, f"/bin/python3 -B {BOARD_SCRIPT} --sidebar\n")
        self.vanish = True
        self.setup = life.Setup(self.endpoint, False)
        with patch.dict(team.lifecycle, Setup=lambda *args: self.setup), \
                patch("shutil.which", return_value="/bin/claude"), \
                patch.object(team, "rex", side_effect=[dict(endpoint=self.endpoint), {"sessions": []},
                             dict(session_id=SID, initial_windows=[dict(block_ids=[BID])]), self.view]), \
                patch("sys.argv", ["create-team.py", "backup", *member, "--no-failover"]):
            self.assertTrue(team.main()["lifecycle"]["members"][0]["owns_session"])
        self.invoke("bind", *TICKET)

    def rex(self, deadline, *args):
        if args == ("session", "kill", SID):
            self.kills += 1
            return ""
        if args == ("session", "inspect", SID, "--json") and self.kills and self.vanish:
            raise life.subprocess.CalledProcessError(1, "rex")
        if args == ("ls", "--json"):
            return '{"sessions":[]}'
        if args == ("block", "ls", "-s", SID, "--json"):
            return json.dumps(dict(blocks=self.detached))
        if args[-1] == "process" and args[-2] in self.boards:
            self.assertEqual(args[:-2], ("block", "call", "-s", SID, "-b"))
            return json.dumps(dict(foreground=self.boards[args[-2]]))
        value = super().rex(deadline, *args)
        if args[0] == "send":
            self.view["windows"] = self.after_exit
        return value

    def test_release_dedicated_session_once_and_audit(self):
        self.assertEqual(self.invoke("complete", *TICKET), {BID: "closed", SID: "closed"})
        self.assertEqual(self.invoke("complete", *TICKET), {BID: "untracked"})
        self.assertEqual(self.kills, 1)
        self.assertEqual([(e["block"], e["result"]) for e in self.audit_events()],
                         [(BID, "exiting"), (BID, "closed"), (None, "exiting"), (None, "closed")])

    def test_another_registration_prevents_session_cleanup(self):
        with self.setup.creating() as record:
            record(SID, [OLD])
        self.assertEqual(self.invoke("complete", *TICKET), {BID: "closed"})
        self.assertEqual(self.kills, 0)
        self.assertEqual(self.invoke("list")[0]["block"], OLD)

    def test_keep_revokes_session(self):
        with self.setup.creating() as record:
            record(SID, [OLD])
        self.assertTrue(all(r["owns_session"] for r in self.invoke("list")))
        self.invoke("keep", "--block", OLD)
        self.assertFalse(self.invoke("list")[0]["owns_session"])
        self.assertEqual(self.invoke("complete", *TICKET), {BID: "closed"})
        self.assertEqual(self.kills, 0)

    def test_other_team_extending_session_revokes_authority(self):
        with life.Setup(self.endpoint, True).creating() as record:
            record(SID, [OLD])
        self.assertFalse(self.invoke("list")[0]["owns_session"])
        self.invoke("complete", *TICKET)
        self.assertEqual(self.kills, 0)

    def test_detached_block_prevents_close(self):
        self.detached.append(dict(block_id=OLD))
        self.assertEqual(self.invoke("complete", *TICKET)[SID], "retained")
        self.assertEqual(self.kills, 0)

    def test_renamed_session_is_retained(self):
        self.view["label"] = "renamed"
        self.assertEqual(self.invoke("complete", *TICKET)[SID], "retained")
        self.assertEqual(self.kills, 0)

    def add_board(self):
        board = dict(block_id=OLD, label="rex-collab-board")
        self.after_exit = [dict(layers=[dict(kind="tiled", blocks=[]), dict(kind="floating", blocks=[board])])]
        self.detached.append(board)
        self.boards[OLD] = dict(name="Python", script=BOARD_SCRIPT)
        return self.boards[OLD]

    def add_sidebar(self, bid=SIDE):
        sidebar = dict(block_id=bid, label="rex-collab-sidebar")
        self.after_exit.append(dict(layers=[dict(kind="tiled", blocks=[sidebar])]))
        self.detached.insert(0, sidebar)
        self.boards[bid] = dict(name="Python", script=BOARD_SCRIPT, path="/bin/python3", pid=len(self.boards) + 20)

    def test_sidebar_survives_complete_and_manual_until_it_exits(self):
        self.add_sidebar()
        self.assertEqual(self.invoke("complete", *TICKET), {BID: "closed", SID: "pending"})
        self.assertEqual(self.invoke("list")[0]["state"], "session_pending")
        self.assertEqual(self.invoke("manual", "--block", BID)[SID], "pending")
        self.assertEqual(self.kills, 0)
        self.view["windows"] = []
        self.detached.clear()
        self.assertEqual(self.invoke("manual", "--block", BID)[SID], "closed")
        self.assertEqual(self.sent, [BID])

    def test_sidebars_and_board_require_every_process_on_recovery(self):
        self.add_board()
        self.add_sidebar()
        self.add_sidebar(SECOND)
        self.assertEqual(self.invoke("complete", *TICKET)[SID], "pending")
        self.assertEqual([call.args[0] for call in self.ps.call_args_list],
                         [["/bin/ps", "-ww", "-p", pid, "-o", "command="] for pid in ("21", "22")])
        self.after_exit.pop(0)
        self.detached.pop()
        self.assertEqual(self.invoke("recover", "--block", BID)[SID], "pending")
        self.boards[SECOND]["script"] = "/other/scripts/board.py"
        self.assertEqual(self.invoke("manual", "--block", BID)[SID], "retained")
        self.assertEqual(self.invoke("list"), [])
        self.assertEqual(self.kills, 0)

    def test_sidebar_lookalikes_revoke_authority(self):
        self.add_sidebar()
        result = self.ps.return_value
        layer = self.after_exit[0]["layers"][0]
        self.view["windows"] = self.after_exit
        row = dict(session=SID, session_label=self.view["label"])
        for obj, change in [(layer, dict(kind="floating")), (self.detached[0], dict(label="other")),
                            (self.boards[SIDE], dict(name="shell")), (self.boards[SIDE], dict(script="board.py")),
                            (self.boards[SIDE], dict(path="/bin/python2")),
                            (self.boards[SIDE], dict(pid=None)), (vars(result), dict(returncode=1)),
                            (vars(result), dict(stdout=f"/bin/python3 -B {BOARD_SCRIPT} --watch")),
                            (vars(result), dict(stdout=result.stdout.rstrip() + " --extra"))]:
            with self.subTest(change=change), patch.dict(obj, change):
                self.assertEqual(life.empty_revision(float("inf"), row), "retained")
        self.detached.append(dict(block_id=SECOND))
        self.ps.side_effect = TimeoutError
        self.assertEqual(self.invoke("recover", "--block", BID)[SID], "retained")
        self.assertEqual(self.kills, 0)

    def test_sidebar_arriving_on_final_recheck_defers_cleanup(self):
        inspect = life.empty_revision

        def check(deadline, row):
            revision = inspect(deadline, row)
            if revision == 1:
                self.add_sidebar()
            return revision

        with patch.object(life, "empty_revision", check):
            self.assertEqual(self.invoke("complete", *TICKET)[SID], "pending")
        self.assertEqual(self.invoke("list")[0]["state"], "session_pending")
        self.assertEqual(self.kills, 0)

    def test_duplicate_sidebar_cannot_mask_detached_block(self):
        self.add_sidebar()
        self.add_sidebar(SECOND)
        self.after_exit[1]["layers"][0]["blocks"] = [self.detached[1]]
        self.assertEqual(self.invoke("complete", *TICKET)[SID], "retained")
        self.assertEqual(self.kills, 0)

    def test_only_board_defers_cleanup_through_recovery(self):
        self.add_board()
        self.assertEqual(self.invoke("complete", *TICKET), {BID: "closed", SID: "pending"})
        self.assertEqual(self.invoke("list")[0]["state"], "session_pending")
        self.assertEqual(self.invoke("recover", "--block", BID)[SID], "pending")
        self.assertEqual(self.invoke("manual", "--block", BID)[SID], "pending")
        self.assertEqual(self.kills, 0)
        self.view["windows"] = []
        self.detached.clear()
        self.assertEqual(self.invoke("recover", "--block", BID)[SID], "pending")
        self.assertEqual(self.invoke("manual", "--block", BID)[SID], "closed")
        self.assertEqual(self.sent, [BID])
        self.assertEqual(self.kills, 1)
        self.assertEqual(self.invoke("list"), [])

    def test_board_label_does_not_preserve_authority_over_other_scripts(self):
        self.add_board()["script"] = "/other/scripts/board.py"
        self.assertEqual(self.invoke("complete", *TICKET)[SID], "retained")
        self.assertEqual(self.invoke("list"), [])
        self.assertEqual(self.kills, 0)

    def test_board_with_detached_block_revokes_authority(self):
        self.add_board()
        self.detached.append(dict(block_id="other"))
        self.assertEqual(self.invoke("complete", *TICKET)[SID], "retained")
        self.assertEqual(self.invoke("list"), [])

    def test_board_arriving_on_final_recheck_defers_cleanup(self):
        with patch.object(life, "empty_revision", side_effect=[2, "pending"]):
            self.assertEqual(self.invoke("complete", *TICKET)[SID], "pending")
        self.assertEqual(self.kills, 0)
        self.assertEqual(self.invoke("list")[0]["state"], "session_pending")

    def test_changed_revision_aborts_destroy(self):
        with patch.object(life, "empty_revision", side_effect=[2, 4]):
            self.assertEqual(self.invoke("complete", *TICKET)[SID], "retained")
        self.assertEqual(self.kills, 0)

    def test_crash_after_exit_requires_explicit_empty_session_cleanup(self):
        with patch.object(life, "finish_session", side_effect=SystemExit), self.assertRaises(SystemExit):
            self.invoke("complete", *TICKET)
        self.assertEqual(self.invoke("recover", "--block", BID), {BID: "absent", SID: "pending"})
        self.assertEqual(self.kills, 0)
        self.assertEqual(self.invoke("list")[0]["state"], "session_pending")
        self.assertEqual(self.invoke("manual", "--block", BID), {BID: "absent", SID: "closed"})
        self.assertEqual(self.sent, [BID])
        self.assertEqual(self.invoke("list"), [])

    def test_missing_confirmation_is_not_replayed(self):
        self.vanish = False
        self.assertEqual(self.invoke("complete", *TICKET, code=1), {BID: "closed", SID: "inspect"})
        self.assertEqual(self.invoke("list")[0]["state"], "session_exiting")
        self.assertEqual(self.invoke("manual", "--block", BID, code=1)[SID], "inspect")
        self.assertEqual(self.kills, 1)
        self.vanish = True
        self.assertEqual(self.invoke("recover", "--block", BID)[SID], "absent")
        self.assertEqual(self.kills, 1)

    def test_open_ticket_blocks_cleanup(self):
        (life.ROOT / "tasks.json").write_text(json.dumps({"R2": dict(
            session=SID, member=OLD, state="submitted")}))
        self.assertEqual(self.invoke("complete", *TICKET)[SID], "pending")
        self.assertEqual(self.kills, 0)


class LifecycleTests(RexFixture):
    def test_create_integration_and_reuse_revokes_first_team(self):
        self.mode()
        who = dict(endpoint=self.endpoint, block_id=OLD)
        with patch.dict(team.lifecycle, Setup=life.Setup), patch("shutil.which", return_value="/bin/claude"), \
                patch.object(team, "rex", side_effect=[who, self.before, {"block_ids": [BID]}, self.view,
                                                       who, self.view, {"foreground": self.proc}, self.view]), \
                patch("sys.argv", ["create-team.py", "--session", "current", *member]):
            first = team.main()["lifecycle"]
            self.assertEqual(first["members"][0]["block"], BID)
            self.assertEqual(first["cleanup"], "on-completion")
            self.assertEqual(team.main()["lifecycle"]["members"], [])
            self.assertEqual(self.invoke("list"), [])
        self.assertFalse(self.sent)

    def test_existing_block_in_creation_response_cannot_be_owned(self):
        with patch.object(team, "rex", return_value={"block_ids": [OLD]}), \
                patch("shutil.which", return_value="/bin/claude"), self.assertRaisesRegex(ValueError, "existing"):
            team.extend(self.before, OLD, team.member_groups([member[1:]]), tracking=life.Setup(self.endpoint, False))
        self.assertEqual(self.invoke("list"), [])

    def test_manual_default_and_policy_downgrade(self):
        self.assertEqual(self.create()["cleanup"], "manual")
        self.mode()
        self.invoke("complete", *TICKET, code=1)
        self.assertFalse(self.sent)
        self.assertEqual(self.invoke("manual", *TICKET), {BID: "closed"})
        self.create()
        self.blocks.append(dict(block_id=BID, label="api"))
        self.mode("manual")
        self.invoke("complete", *TICKET, code=1)
        self.assertEqual(self.sent, [BID])

    def test_completion_only_once_and_never_reused(self):
        self.mode()
        self.create()
        self.invoke("stage", *TICKET, code=1)
        self.assertFalse(self.sent)
        self.assertEqual(self.invoke("complete", *TICKET, "--task", OLD, "R2"),
                         {BID: "closed", OLD: "untracked"})
        self.assertEqual(self.invoke("complete", *TICKET), {BID: "untracked"})
        self.assertEqual(self.sent, [BID])
        events = self.audit_events()
        self.assertEqual([event["result"] for event in events], ["exiting", "closed"])
        for event in events:
            self.assertIsInstance(event.pop("time"), int)
            self.assertEqual(event, dict(team=self.setup.team, session=SID, block=BID, role="api",
                                         task="R1", cleanup="on-completion", action="complete",
                                         result=event["result"]))
        self.assertEqual((life.ROOT / "releases.jsonl").stat().st_mode & 0o077, 0)

    def test_audit_failure_before_exit_does_not_send_or_revoke_ownership(self):
        self.mode()
        self.create()
        (life.ROOT / "releases.jsonl").mkdir()
        self.assertIn("releases.jsonl", self.invoke("complete", *TICKET, code=1)[BID])
        self.assertEqual(self.invoke("list")[0]["state"], "owned")
        self.assertFalse(self.sent)

    def test_final_audit_failure_keeps_exit_guard(self):
        self.mode()
        self.create()
        with patch.object(life, "audit", side_effect=[None, OSError()]):
            self.invoke("complete", *TICKET, code=1)
        self.assertEqual(self.invoke("list")[0]["state"], "exiting")
        self.assertEqual(self.invoke("recover", "--block", BID), {BID: "absent"})
        self.assertEqual(self.sent, [BID])

    def test_stage_rebind_and_keep(self):
        self.mode("on-stage")
        self.create()
        self.invoke("bind", "--task", BID, "R2")
        self.invoke("stage", *TICKET, code=1)
        self.assertFalse(self.sent)
        self.screen = SCREEN.replace("R1", "R2")
        self.assertEqual(self.invoke("stage", "--task", BID, "R2"), {BID: "closed"})
        self.assertEqual([(e["action"], e["task"]) for e in self.audit_events()], [("stage", "R2")] * 2)
        self.assertFalse(self.create(keep=True)["members"])

    def test_recovery_lists_only_metadata_and_never_replays_uncertain_exit(self):
        self.mode()
        self.create()
        self.assertEqual(life.Setup(self.endpoint, False).previous[0]["task"], "R1")
        self.assertFalse(self.sent)
        self.assertEqual(self.invoke("recover", "--block", BID), {BID: "present"})
        self.assertFalse(self.sent)
        self.crash = True
        self.invoke("complete", *TICKET, code=1)
        records = self.invoke("list")
        self.assertEqual(records[0]["state"], "exiting")
        self.assertNotIn("validated", (life.ROOT / "members.json").read_text())
        self.invoke("manual", *TICKET, code=1)
        self.blocks.pop()
        self.assertEqual(self.invoke("recover", "--block", BID), {BID: "absent"})
        self.assertEqual(self.sent, [BID])
        self.assertEqual(self.invoke("list"), [])
        self.assertEqual([(e["action"], e["result"], e["task"]) for e in self.audit_events()],
                         [("complete", "exiting", "R1"), ("recover", "absent", "R1")])

    def test_incomplete_setup_cannot_exit(self):
        self.setup = life.Setup(self.endpoint, False)
        with self.setup.creating() as record:
            record(SID, [BID])
        self.invoke("manual", "--block", BID, code=1)
        self.invoke("keep", "--block", BID)
        self.assertEqual(self.invoke("list"), [])
        self.assertFalse(self.sent)

    def test_unsafe_targets_are_retained(self):
        self.mode()
        self.create()
        for changes in (dict(pid=12), dict(name="shell"), dict(cwd="/other"), dict(path="/other")):
            with patch.dict(self.proc, changes):
                self.invoke("complete", *TICKET, code=1)
        for change in (dict(app="codex"), dict(state="working"), dict(state="blocked"), dict(state="idle"),
                       dict(owner=dict(pid=77, name="claude")), dict(id="job")):
            with patch.dict(self.status, change):
                self.invoke("complete", *TICKET, code=1)
        with patch.dict(os.environ, REX_BLOCK=BID):
            self.invoke("complete", *TICKET, code=1)
        with patch.dict(self.blocks[-1], label="other"):
            self.invoke("complete", *TICKET, code=1)
        with patch.object(self, "endpoint", "unix:///another"):
            self.invoke("complete", *TICKET, code=1)
        with patch.object(self, "records", self.records * 2):
            self.invoke("complete", *TICKET, code=1)
        for screen in (SCREEN.replace("R1", "R2"), SCREEN.replace("❯\n", "❯ draft\n"),
                       SCREEN + "\nAllow this", SCREEN.replace("DONE", "BLOCKED")):
            self.screen = screen
            self.invoke("complete", *TICKET, code=1)
        with patch.dict(life.fail, screen=unittest.mock.Mock(side_effect=[SCREEN.splitlines(), (SCREEN+"!").splitlines()])):
            self.invoke("complete", *TICKET, code=1)
        self.assertFalse(self.sent)

    def test_failover_lock_and_unchanged_unused_standby(self):
        self.mode()
        root = life.fail["DEFAULT_ROOT"]
        life.fail["private_root"](root)
        self.blocks[-1]["label"] = "agy-standby-claude"
        self.status["state"] = "idle"
        self.screen = "Welcome\n───\n❯\n───"
        events = root / "events"
        events.write_text('{"state":"armed"}\n')
        pin = life.fail["pin"](life.fail["standby"](float("inf"), SID, BID))
        self.create(watch=dict(standby=BID, standby_role=self.blocks[-1]["label"], standby_pin=pin, events=str(events)))
        self.invoke("complete", "--block", BID, code=1)
        events.write_text('{"state":"no_handoff"}\n')
        with (root / (BID + ".lock")).open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertEqual(self.invoke("complete", "--block", BID), {BID: "deferred"})
        self.assertIsNone(life.finish_watch(BID, root / "other"))
        with patch.dict(self.status, updated_at="later"):
            self.invoke("complete", "--block", BID, code=1)
        self.assertFalse(self.sent)
        self.assertEqual(life.finish_watch(BID, events), "closed")
        self.assertIsNone(life.finish_watch(BID, events))
        self.assertEqual(self.sent, [BID])
        self.assertEqual([(e["result"], e["task"]) for e in self.audit_events()],
                         [("exiting", None), ("closed", None)])

    def test_accepted_prompt_shapes_and_drafts(self):
        samples = [
            ("codex", "• [R1 DONE] verified", "›", "codex"),
            ("agy", "▸ [R1 DONE] verified", ">", "antigravity"),
            ("claude", "⏺ [R1 DONE] verified", "❯", "claude-code"),
            ("omp", "[R1 DONE] verified\n[R1 DONE]\n15.7s · 18K tok this turn", "❯", "omp"),
        ]
        for cli, body, token, app in samples:
            lines = [*body.splitlines(), "────", token, "────", "model"]
            self.assertEqual(life.check_screen(cli, lines, "R1"), app)
            lines[-3] += " draft"
            with self.assertRaises(ValueError):
                life.check_screen(cli, lines, "R1")

    def test_cli_hints_and_titled_composer_reject_drafts_and_approvals(self):
        samples = [
            ("agy", ["────", "> Accept-edits mode: file edits auto-approved (shift+tab to cycle)", "────"]),
            ("codex", ["Worked for 4s", "› Ask Codex to do anything", "GPT-6.3 Astra high · ~/repo",
                       "← for agents · ? for shortcuts"]),
            ("omp", ["────", "❯          \U000f0636 \U000f0312 to change thinking effort", "────"]),
            ("omp", ["──── \U000f00ec CALC: Compute sum ─", "❯", "────"]),
        ]
        for cli, lines in samples:
            life.check_screen(cli, lines, None)
            for change in (["Allow this command?"] + lines, [lines[0], lines[1] + " draft", *lines[2:]],
                           [*lines[:2], "draft", *lines[2:]], lines[:-1]):
                with self.assertRaises(ValueError):
                    life.check_screen(cli, change, None)

    def test_idle_omp_meter_only_ignores_download_progress(self):
        self.proc["name"] = self.status["owner"]["name"] = "omp"
        self.status.update(app="omp", state="idle")
        row = dict(self.proc, session=SID, cli="omp")

        def sample(version, meter):
            self.screen = f"██   v19.8.12 → {version} {meter}\n────\n❯\n────"
            return life.verify(99, row, BID, None, dispatch=True)

        first = sample("v19.8.14", "━━━─────── 34%")
        self.assertEqual(first, sample("v19.8.14", "━━━━────── 35%"))
        self.assertNotEqual(first, sample("v19.8.15", "━━━━────── 35%"))
        self.assertNotEqual(first, sample("v19.8.14", "━━━━────── 35% extra"))

    def test_omp_recap_filter_never_hides_prompt_or_screen_changes(self):
        self.proc["name"] = self.status["owner"]["name"] = "omp"
        self.status["app"] = "omp"
        row = dict(self.proc, session=SID, cli="omp")
        italic = "\x1b[0m\x1b[3m\x1b[38;2;150;156;181m"

        def sample(continuation):
            self.screen = ("[R1 DONE] verified\n[R1 DONE]\n3s · 1K tok this turn\n"
                           f"{italic}※ recap: checked\n{italic}{continuation}\n────\n❯\n────\nstatus")
            return life.verify(99, row, BID, "R1")

        with self.assertRaisesRegex(ValueError, "Prompt needs inspection"):
            sample("queued")
        self.assertNotEqual(sample("first"), sample("second"))

    def test_omp_prediction_requires_full_muted_text_at_cursor_and_real_receipt(self):
        self.proc["name"] = self.status["owner"]["name"] = "omp"
        self.status["app"] = "omp"
        row = dict(self.proc, session=SID, cli="omp")
        self.screen = ("[R1 DONE] verdict\n[R1 DONE]\n2.3s · 508 tok this turn\n"
                       "──── \U000f0a9a SUM: Calculate ─\n❯ Check again\n────\nstatus")
        muted = "\x1b[0m\x1b[38;2;150;156;181mCheck again\x1b[0m\r\n"

        def sample(vt):
            def read(deadline, *args):
                if args[-2] == "format":
                    self.assertEqual(json.loads(args[-1])["area"], {"from": "cursor"})
                    return json.dumps({"content": vt})
                return self.rex(deadline, *args)
            with patch.object(life, "read", read):
                life.verify(99, row, BID, "R1")

        sample(muted)
        for vt in ("", muted.replace("150;156;181", "205;214;244"), muted.replace("Check ", "")):
            with self.assertRaisesRegex(ValueError, "empty prompt"):
                sample(vt)
        with self.assertRaisesRegex(ValueError, "empty prompt"):
            life.verify(99, row, BID, None, dispatch=True)
        self.screen = self.screen.replace("R1 DONE", "R2 DONE")
        with self.assertRaisesRegex(ValueError, "receipt"):
            sample(muted)

    def test_invalid_policy_wrong_team_and_untracked_binding(self):
        self.mode("always")
        with self.assertRaisesRegex(ValueError, "lifecycle"):
            self.create()
        self.mode()
        self.create()
        with patch.object(self.setup, "team", "different"), self.assertRaisesRegex(ValueError, "Wrong team"):
            self.invoke("complete", *TICKET)
        self.invoke("bind", "--task", OLD, "R1", code=1)
        self.assertFalse(self.sent)

    def test_watcher_finalizes_only_normal_unused_standby(self):
        root = life.fail["DEFAULT_ROOT"]
        life.fail["private_root"](root)
        claim = life.fail["task_file"](root, OLD, "R1")
        args = ["failover.py", "--state-dir", str(root), "watch", "--session", SID, "--source", OLD,
                "--standby", BID, "--task", "R1", "--role", "lead", "--managed"]
        finish = unittest.mock.Mock()
        for state, rc in (("reported R2", 0), ("closed", 1), ("closed", 0)):
            claim.write_text(state)
            with patch("sys.argv", args), patch("sys.stdin", StringIO('"brief"\n')), \
                    patch.dict(life.fail["main"].__globals__, monitor=lambda *args: rc), \
                    patch("runpy.run_path", return_value={"finish_watch": finish}):
                self.assertEqual(life.fail["main"](), rc)
            if state == "closed" and rc == 0:
                finish.assert_called_once_with(BID, claim.with_suffix(".jsonl"))
            else:
                finish.assert_not_called()

    def test_last_pane_requires_confirmed_empty_session(self):
        row = dict(session=SID, role="api")
        for blocks in ([], [{"block_id": BID}], None):
            responses = [json.dumps(dict(session_id=SID)), json.dumps(dict(blocks=blocks))]
            with patch.object(life, "read", side_effect=responses) as read:
                if blocks == []:
                    self.assertFalse(life.present(99, row, BID))
                else:
                    with self.assertRaisesRegex(ValueError, "Missing session layout"):
                        life.present(99, row, BID)
                read.assert_called_with(99, "block", "ls", "-s", SID, "--json")
