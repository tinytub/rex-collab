from contextlib import redirect_stdout
import fcntl
import hashlib
from importlib.util import module_from_spec, spec_from_file_location
from io import StringIO
import json
import os
from pathlib import Path
import sqlite3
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
        if args[-1] == "program_resume_records":
            return json.dumps({"records": []})
        if args == ("send", "-s", SID, "-b", BID, "/exit"):
            return ""
        self.assertEqual(args, ("send-key", "-s", SID, "-b", BID, "enter"))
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
        groups = {"dev": [{"block": dict(label="api", options=dict(command=[self.proc["path"]], cwd=os.getcwd()))}]}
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


class ArchiveTests(RexFixture):
    cid = "11111111-1111-4111-8111-111111111111"

    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, CODEX_HOME=str(Path.home())))
        self.enterContext(patch.object(life.time, "sleep"))
        self.enterContext(patch.dict(life.identity["verify"].__globals__, ROOT=life.ROOT, read=self.rex))
        self.enterContext(patch.dict(life.codex_lock, writer_owner=lambda cid: "free"))
        self.cli = self.enterContext(patch.object(life.subprocess, "run", side_effect=self.archive))
        self.proc.update(path="/bin/codex", name="codex")
        self.status.update(app="codex", owner=dict(pid=11, name="codex"))
        self.screen = SCREEN.replace("❯", "›")
        self.config.write_text('[lifecycle]\ncleanup = "on-stage"\narchive_codex_threads = true\n')
        self.db = sqlite3.connect(Path.home() / "state_5.sqlite", isolation_level=None)
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE threads(id, originator, cwd, first_user_message, name, created_at, archived, is_pinned, attached_thread_parent_id)")
        self.db.execute("CREATE TABLE thread_spawn_edges(parent_thread_id, child_thread_id, status)")

    def rex(self, deadline, *args):
        if args[-1] == "program_resume_records":
            return json.dumps({"records": [dict(chosen=True, owner=self.status["owner"], program="codex",
                                                command=["codex", "resume", self.cid])]})
        return super().rex(deadline, *args)

    def worker(self):
        self.create()
        row = life.load_records("members.json")[0][BID]
        message = "[R1] work"
        self.db.execute("INSERT INTO threads VALUES (?, 'codex-tui', ?, ?, NULL, ?, 0, 0, NULL)",
                        (self.cid, os.getcwd(), message, self.setup.started))
        ticket = dict({k: row[k] for k in ("team", "session", "role", "project", "cli", "endpoint", "cwd",
                                            "pid", "name", "path", "created", "task")},
                      member=BID, state="accepted", thread_id=self.cid, codex_started_at=self.setup.started,
                      digest=hashlib.sha256(message.encode()).hexdigest())
        life.identity["bind"](ticket, self.cid, life.ROOT)
        tasks, save = life.load_records("tasks.json")
        tasks["R1"] = ticket
        save()
        return ticket

    def archive(self, cmd, **kwargs):
        self.assertEqual(cmd, ["codex", "archive", self.cid])
        self.assertEqual(self.sent, [BID])
        self.assertEqual(self.audit_events()[-1]["result"], "pending")
        with (life.ROOT / "lock").open() as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        key = life.codex_lock["operation_key"](self.cid)
        with (life.ROOT / f"operation-{key}.lock").open() as lock, self.assertRaises(BlockingIOError):
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.db.execute("UPDATE threads SET archived=1")
        return life.subprocess.CompletedProcess(cmd, 0)

    def test_continuation_archives_once_after_exit(self):
        self.worker()
        tasks, save = life.load_records("tasks.json")
        tasks["R2"] = dict(tasks["R1"], task="R2", continues="R1", digest="different")
        del tasks["R2"]["codex_started_at"]
        save()
        with life.registry() as (members, save):
            members[BID]["task"] = "R2"
            save()
        self.screen = self.screen.replace("R1", "R2")
        self.assertEqual(self.invoke("stage", "--task", BID, "R2"), {BID: "closed"})
        self.assertEqual(self.invoke("stage", "--task", BID, "R2"), {BID: "untracked"})
        self.cli.assert_called_once()
        events = self.audit_events()
        self.assertEqual([e["result"] for e in events], ["exiting", "closed", "pending", "archived"])
        self.assertEqual(events[-1]["conversation_id"], self.cid)
        self.assertNotIn("work", json.dumps(events))

    def skipped(self, reason):
        self.assertEqual(self.invoke("complete", *TICKET), {BID: "closed"})
        self.cli.assert_not_called()
        self.assertEqual(self.audit_events()[-1]["reason"], reason)

    def test_revoked_permission(self):
        self.worker()
        self.mode()
        self.skipped("not_authorized")

    def test_no_retroactive_grant(self):
        config = self.config.read_text()
        self.mode()
        self.worker()
        self.config.write_text(config)
        self.skipped("not_authorized")

    def test_writer(self):
        self.worker()
        life.codex_lock["writer_owner"] = lambda cid: "desktop"
        self.skipped("writer_desktop")

    def on_daemon_wait(self, callback):
        self.worker()
        life.codex_lock["writer_owner"] = lambda cid: "daemon"

        def sleep(delay):
            if delay != life.DAEMON_POLL:
                return
            for path in (life.ROOT / "lock", next(life.ROOT.glob("operation-*.lock"))):
                with path.open() as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            life.codex_lock["writer_owner"] = lambda cid: "free"
            callback()

        life.time.sleep.side_effect = sleep

    def test_wait_rechecks_without_holding_locks(self):
        self.on_daemon_wait(lambda: None)
        self.assertEqual(self.invoke("complete", *TICKET), {BID: "closed"})
        self.assertEqual([e["result"] for e in self.audit_events()],
                         ["exiting", "closed", "waiting", "pending", "archived"])
        self.cli.assert_called_once()

    def test_wait_rechecks_revocation(self):
        self.on_daemon_wait(self.mode)
        self.skipped("not_authorized")

    def test_wait_rechecks_restore(self):
        key = life.codex_lock["operation_key"](self.cid)
        self.on_daemon_wait(lambda: (life.ROOT / f"restored-{key}.json").write_text("{}"))
        self.skipped("restored")

    def test_daemon_timeout_does_not_replay_exit(self):
        self.worker()
        life.codex_lock["writer_owner"] = lambda cid: "daemon"
        with patch.object(life, "DAEMON_WAIT", 0):
            self.skipped("writer_daemon_timeout")
        self.assertEqual(self.sent, [BID])

    def test_archived_child(self):
        self.worker()
        self.db.execute("INSERT INTO thread_spawn_edges VALUES (?, 'child', 'closed')", (self.cid,))
        self.skipped("has_children")

    def test_missing_edges(self):
        self.worker()
        self.db.execute("DROP TABLE thread_spawn_edges")
        self.skipped("index_unavailable")

    def test_changed_first_message(self):
        self.worker()
        self.db.execute("UPDATE threads SET first_user_message='[R1] other'")
        self.skipped("unverified_origin")

    def test_pending_elsewhere(self):
        self.worker()
        key = life.codex_lock["restore_key"]("unix:///other", "codex", self.cid)
        path = life.ROOT / f"restore-pending-{key}.json"
        path.write_text(json.dumps(dict(endpoint="unix:///other", cli="codex", conversation_id=self.cid)))
        self.skipped("operation_lock_or_pending")
        self.assertTrue(path.exists())

    def test_attached_child(self):
        self.worker()
        self.db.execute("INSERT INTO threads(id, attached_thread_parent_id) VALUES ('child', ?)", (self.cid,))
        self.skipped("has_children")

    def test_pinned(self):
        self.worker()
        self.db.execute("UPDATE threads SET is_pinned=1")
        self.skipped("pinned")

    def test_already_archived(self):
        self.worker()
        self.db.execute("UPDATE threads SET archived=1")
        self.skipped("already_archived")

    def test_restored(self):
        self.worker()
        key = life.codex_lock["operation_key"](self.cid)
        (life.ROOT / f"restored-{key}.json").write_text("{}")
        self.skipped("restored")

    def test_new_task_on_another_service_after_exit(self):
        self.worker()
        lock = life.codex_lock["operation_lock"]

        def concurrent_task(root, cid):
            with life.registry():
                tasks, save = life.load_records("tasks.json")
                tasks["R3"] = dict(tasks["R1"], member=OLD, endpoint="unix:///other", task="R3", state="submitted")
                save()
            return lock(root, cid)

        life.codex_lock["operation_lock"] = concurrent_task
        self.skipped("ownership_changed")

    def test_keep_and_absent_do_not_archive(self):
        self.worker()
        self.blocks.pop()
        self.assertEqual(self.invoke("complete", *TICKET), {BID: "absent"})
        self.create()
        self.assertEqual(self.invoke("keep", "--block", BID), {BID: "retained"})
        self.assertEqual([event["result"] for event in self.audit_events()], ["absent", "retained"])
        self.cli.assert_not_called()

    def test_no_launch_receipt(self):
        self.worker()
        tasks, save = life.load_records("tasks.json")
        del tasks["R1"]["codex_started_at"]
        save()
        self.skipped("ownership_changed")

    def test_unknown_writer(self):
        self.worker()
        life.codex_lock["writer_owner"] = lambda cid: "unknown"
        self.skipped("writer_unknown")

    def test_cli_failure_and_missing_confirmation(self):
        self.worker()
        self.cli.side_effect = [life.subprocess.CompletedProcess([], code) for code in (0, 1)]
        self.assertEqual(life.archive_command(self.cid), ("uncertain", "unconfirmed"))
        self.assertEqual(self.invoke("complete", *TICKET), {BID: "closed"})
        self.assertEqual(self.audit_events()[-1]["result"], "failed")

    def test_timeout_after_mutation(self):
        self.worker()

        def timeout(cmd, **kwargs):
            self.archive(cmd)
            raise life.subprocess.TimeoutExpired(cmd, 10)

        self.cli.side_effect = timeout
        self.assertEqual(self.invoke("manual", *TICKET), {BID: "closed"})
        self.assertEqual(self.audit_events()[-1]["result"], "uncertain")
        self.cli.assert_called_once()

    def test_intent_write_failure(self):
        self.worker()
        with patch.object(os, "fsync", side_effect=OSError), patch("sys.stderr", new_callable=StringIO) as err:
            self.assertEqual(self.invoke("complete", *TICKET), {BID: "closed"})
            self.assertIn("audit unavailable", err.getvalue())
        self.cli.assert_not_called()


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
        if args[0] == "send-key":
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


class NativeReportTests(unittest.TestCase):
    def test_read_native_uses_terminal_report_contract(self):
        ticket = dict(task="R1")
        reader = unittest.mock.Mock(return_value=("T", "DONE", "reply"))
        with patch.dict(life.terminal, read_report=reader):
            self.assertEqual(life.read_native(ticket), ("T", "DONE", "reply"))
        reader.assert_called_once_with(ticket)


class NativeIdleTests(RexFixture):
    reply = "[R1 DONE] [result] checked [/]\nproof\n[R1 DONE]"

    def setUp(self):
        super().setUp()
        self.verify_thread = unittest.mock.Mock()
        self.enterContext(patch.dict(life.identity, verify=self.verify_thread))
        self.native = self.enterContext(patch.object(life, "read_native", return_value=("T", "DONE", self.reply)))
        self.stamp = (Path("/tmp/native.jsonl"), 1, 2, 3, 4, 5)
        self.enterContext(patch.dict(life.terminal, source_stamp=lambda row: self.stamp,
                                     file_stamp=lambda path: self.stamp))

    def save_ticket(self, ticket):
        (life.ROOT / "tasks.json").write_text(json.dumps({"R1": ticket}))

    def prepare(self, cli="claude", *, mode=None, state="idle", **changes):
        if cli == "codex":
            self.proc.update(path="/bin/codex", name="codex")
            self.status.update(app="codex", owner=dict(pid=11, name="codex"))
        self.status["state"] = state
        self.screen = "Welcome\n───\n" + ("›" if cli == "codex" else "❯") + "\n───"
        if mode:
            self.mode(mode)
        self.create()
        row = life.load_records("members.json")[0][BID]
        ticket = dict({k: row[k] for k in ("team", "session", "role", "project", "cli", "endpoint",
                                            "cwd", "pid", "name", "path", "created", "task")},
                      member=BID, state="accepted", cli=cli, task="R1", digest="d" * 64,
                      conversation_id="11111111-1111-4111-8111-111111111111", generation=2,
                      auto_receipt=True,
                      native_receipt=dict(turn="T", verdict="DONE",
                                          sha256=hashlib.sha256(self.reply.encode()).hexdigest()))
        ticket.update(changes)
        self.ticket = ticket
        self.save_ticket(ticket)
        return ticket

    def test_manual_releases_idle_claude_with_native_receipt(self):
        ticket = self.prepare("claude")
        self.assertEqual(self.invoke("manual", "--block", BID), {BID: "closed"})
        self.assertEqual(self.sent, [BID])
        self.assertEqual([call.args[0] for call in self.native.call_args_list], [ticket, ticket])
        self.assertEqual([call.args[0] for call in self.verify_thread.call_args_list], [ticket, ticket])
        self.assertEqual([event["result"] for event in self.audit_events()], ["exiting", "closed"])

    def test_complete_releases_idle_codex_with_native_receipt(self):
        self.prepare("codex", mode="on-completion")
        self.assertEqual(self.invoke("complete", *TICKET), {BID: "closed"})
        self.assertEqual(self.sent, [BID])
        self.assertEqual(self.native.call_count, 2)

    def test_second_verification_rereads_native_evidence(self):
        self.prepare("claude")
        for changed in (("T2", "DONE", self.reply), ("T", "BLOCKED", self.reply),
                        ("T", "DONE", self.reply + "!")):
            with self.subTest(changed=changed):
                self.native.reset_mock()
                self.native.side_effect = [("T", "DONE", self.reply), changed]
                self.assertEqual(self.invoke("manual", "--block", BID, code=1),
                                 {BID: "Missing current native receipt"})
                self.assertEqual(self.native.call_count, 2)
        self.assertFalse(self.sent)
        self.assertFalse((life.ROOT / "releases.jsonl").exists())

    def test_idle_requires_authorized_accepted_native_ticket(self):
        base = self.prepare("claude")
        cases = [
            {k: v for k, v in base.items() if k != "auto_receipt"},
            dict(base, auto_receipt=False),
            {k: v for k, v in base.items() if k != "native_receipt"},
            dict(base, native_receipt="receipt"),
            {k: v for k, v in base.items() if k != "conversation_id"},
            {k: v for k, v in base.items() if k != "generation"},
            dict(base, cli="agy"),
            dict(base, state="reported"),
            dict(base, codex_binding_conflict=True),
            dict(base, contested_thread_id="other"),
            dict(base, digest=""),
        ]
        for ticket in cases:
            with self.subTest(ticket=ticket):
                self.save_ticket(ticket)
                result = self.invoke("manual", "--block", BID, code=1)
                self.assertNotEqual(result.get(BID), "closed")
        self.assertFalse(self.sent)
        self.assertFalse((life.ROOT / "releases.jsonl").exists())

    def test_non_codex_claude_idle_is_refused(self):
        base = self.prepare("claude")
        with life.registry() as (members, save):
            members[BID]["cli"] = "omp"
            save()
        self.save_ticket(dict(base, cli="omp"))
        self.assertEqual(self.invoke("manual", "--block", BID, code=1), {BID: "Missing accepted native receipt"})
        self.assertEqual(self.native.call_count, 0)
        self.assertFalse(self.sent)

    def test_native_receipt_must_match_turn_verdict_and_digest(self):
        base = self.prepare("claude")
        cases = [
            (dict(base, native_receipt=dict(base["native_receipt"], turn="T2")), ("T", "DONE", self.reply),
             "Missing current native receipt"),
            (dict(base, native_receipt=dict(base["native_receipt"], sha256="0" * 64)), ("T", "DONE", self.reply),
             "Missing current native receipt"),
            (dict(base, native_receipt=dict(base["native_receipt"], verdict="BLOCKED")), ("T", "BLOCKED", self.reply),
             "Missing current native receipt"),
            (base, ("T", "BLOCKED", self.reply), "Missing current native receipt"),
            (base, ("T", "DONE", self.reply + " "), "Missing current native receipt"),
            (dict(base, native_receipt=dict(turn="T", verdict="DONE")), ("T", "DONE", self.reply),
             "Invalid native receipt"),
        ]
        for ticket, report, error in cases:
            with self.subTest(report=report, error=error):
                self.save_ticket(ticket)
                self.native.side_effect = [report, report]
                self.assertEqual(self.invoke("manual", "--block", BID, code=1), {BID: error})
        self.assertFalse(self.sent)
        self.assertFalse((life.ROOT / "releases.jsonl").exists())

    def test_native_reader_failure_blocks_release(self):
        self.prepare("claude")
        self.native.side_effect = ValueError("当前轮次与原派发不符")
        self.assertEqual(self.invoke("manual", "--block", BID, code=1), {BID: "当前轮次与原派发不符"})
        self.assertFalse(self.sent)

    def test_idle_native_release_keeps_screen_status_and_identity_guards(self):
        self.prepare("claude")
        for screen in ("Welcome\n───\n❯ draft\n───", "Welcome\n───\n❯\n───\nAllow this"):
            self.screen = screen
            self.assertNotEqual(self.invoke("manual", "--block", BID, code=1).get(BID), "closed")
        self.screen = "Welcome\n───\n❯\n───"
        for change in (dict(state="working"), dict(app="codex"),
                       dict(owner=dict(pid=77, name="claude")), dict(id="job")):
            with patch.dict(self.status, change):
                self.assertNotEqual(self.invoke("manual", "--block", BID, code=1).get(BID), "closed")
        with patch.object(self, "records", self.records * 2):
            self.assertNotEqual(self.invoke("manual", "--block", BID, code=1).get(BID), "closed")
        self.verify_thread.side_effect = ValueError("Stale conversation generation · 已阻止操作")
        self.assertEqual(self.invoke("manual", "--block", BID, code=1),
                         {BID: "Stale conversation generation · 已阻止操作"})
        self.assertFalse(self.sent)
        self.assertFalse((life.ROOT / "releases.jsonl").exists())

    def test_idle_native_release_keeps_task_and_policy_guards(self):
        self.prepare("claude")
        other = dict(self.ticket, task="R2", state="submitted")
        (life.ROOT / "tasks.json").write_text(json.dumps({"R1": self.ticket, "R2": other}))
        self.assertEqual(self.invoke("manual", "--block", BID, code=1), {BID: "Review outstanding task before release"})
        other = dict(self.ticket, task="R2", state="reported", member=OLD)
        (life.ROOT / "tasks.json").write_text(json.dumps({"R1": self.ticket, "R2": other}))
        self.assertEqual(self.invoke("manual", "--block", BID, code=1),
                         {BID: "Conversation has an unresolved ticket"})
        self.save_ticket(self.ticket)
        self.assertEqual(self.invoke("complete", *TICKET, code=1), {BID: "Retained by cleanup policy"})
        self.assertEqual(self.native.call_count, 0)
        self.assertFalse(self.sent)

    def test_done_native_release_ignores_old_screen_receipt(self):
        self.prepare("claude", state="done")
        self.screen = SCREEN
        self.assertEqual(self.invoke("manual", "--block", BID), {BID: "closed"})
        self.assertEqual(self.native.call_count, 2)
        self.assertEqual(self.sent, [BID])

    def test_done_native_release_rejects_screen_mismatch_with_new_report(self):
        self.prepare("claude", state="done")
        self.screen = SCREEN
        for changed in (("T2", "DONE", self.reply), ("T", "BLOCKED", self.reply),
                        ("T", "DONE", self.reply + "!")):
            with self.subTest(changed=changed):
                self.native.reset_mock()
                self.native.side_effect = [("T", "DONE", self.reply), changed]
                self.assertEqual(self.invoke("manual", "--block", BID, code=1),
                                 {BID: "Missing current native receipt"})
                self.assertEqual(self.native.call_count, 2)
        self.assertFalse(self.sent)
        self.assertFalse((life.ROOT / "releases.jsonl").exists())

    def test_done_native_ticket_missing_or_invalid_receipt_never_uses_screen(self):
        base = self.prepare("claude", state="done")
        self.screen = SCREEN
        cases = [
            {k: v for k, v in base.items() if k != "native_receipt"},
            dict(base, native_receipt="receipt"),
            dict(base, native_receipt=dict(turn="T", verdict="DONE")),
            {k: v for k, v in base.items() if k != "conversation_id"},
            {k: v for k, v in base.items() if k != "generation"},
            dict(base, state="reported"),
            dict(base, codex_binding_conflict=True),
            dict(base, contested_thread_id="other"),
            dict(base, digest=""),
        ]
        for ticket in cases:
            with self.subTest(ticket=ticket):
                self.save_ticket(ticket)
                result = self.invoke("manual", "--block", BID, code=1)
                self.assertNotEqual(result.get(BID), "closed")
        self.assertFalse(self.sent)
        self.assertFalse((life.ROOT / "releases.jsonl").exists())

    def test_done_old_ticket_keeps_screen_receipt_release(self):
        base = self.prepare("claude", state="done")
        old = {k: v for k, v in base.items() if k not in ("auto_receipt", "native_receipt")}
        self.save_ticket(old)
        self.assertEqual(self.invoke("manual", "--block", BID, code=1), {BID: "Missing current receipt"})
        self.screen = SCREEN
        self.assertEqual(self.invoke("manual", "--block", BID), {BID: "closed"})
        self.assertEqual(self.native.call_count, 0)
        self.assertEqual(self.sent, [BID])

    def lock_held(self):
        try:
            with (life.ROOT / "lock").open() as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        return False

    def test_native_scans_run_outside_registry_lock_and_stamp_inside(self):
        self.prepare("claude")
        scans, stamped = [], []

        def scan(ticket, *, path=None):
            scans.append((path, self.lock_held()))
            return ("T", "DONE", self.reply)

        def file_stamp(path):
            stamped.append(self.lock_held())
            return self.stamp

        self.native.side_effect = scan
        with patch.dict(life.terminal, file_stamp=file_stamp):
            self.assertEqual(self.invoke("manual", "--block", BID), {BID: "closed"})
        self.assertEqual(scans, [(self.stamp[0], False), (self.stamp[0], False)])
        self.assertEqual(stamped, [False, False, True])

    def test_locked_commit_rejects_state_changed_after_scans(self):
        ticket = self.prepare("claude", mode="on-completion")
        original_prepare = life.prepare_release

        def reject(label, change, restore, error):
            def wrapped(*args, **kwargs):
                plan = original_prepare(*args, **kwargs)
                change()
                return plan

            try:
                with patch.object(life, "prepare_release", wrapped):
                    result = self.invoke("complete", *TICKET, code=1)
            finally:
                restore()
            self.assertEqual(result.get(BID), error, label)
            self.assertFalse(self.sent, label)
            self.assertFalse((life.ROOT / "releases.jsonl").exists(), label)

        def set_ticket(ticket_value):
            (life.ROOT / "tasks.json").write_text(json.dumps({"R1": ticket_value}))

        config = self.config.read_text()
        tasks = (life.ROOT / "tasks.json").read_text()
        scenarios = [
            ("ticket changed", lambda: set_ticket(dict(ticket, digest="e" * 64)), lambda: set_ticket(ticket),
             "Target changed"),
            ("ticket no longer accepted", lambda: set_ticket(dict(ticket, state="reported")),
             lambda: set_ticket(ticket), "Review outstanding task before release"),
            ("registration changed", lambda: self.set_member(state="exiting"),
             lambda: self.set_member(state="owned"), "Target changed"),
            ("policy revoked", lambda: self.mode("manual"), lambda: self.config.write_text(config),
             "Retained by cleanup policy"),
            ("stamp changed", lambda: setattr(self, "stamp", (self.stamp[0], 9, 9, 9, 9, 9)),
             lambda: setattr(self, "stamp", (self.stamp[0], 1, 2, 3, 4, 5)), "Native transcript changed"),
            ("process changed", lambda: self.proc.update(pid=12),
             lambda: self.proc.update(pid=11), "Process changed"),
            ("status changed", lambda: self.status.update(state="working"),
             lambda: self.status.update(state="idle"), "Not ready for release"),
            ("draft arrived", lambda: setattr(self, "screen", "Welcome\n───\n❯ draft\n───"),
             lambda: setattr(self, "screen", "Welcome\n───\n❯\n───"), "No verified empty prompt"),
            ("occupant changed", lambda: setattr(self.verify_thread, "side_effect",
                                                 ValueError("Stale conversation generation · 已阻止操作")),
             lambda: setattr(self.verify_thread, "side_effect", None),
             "Stale conversation generation · 已阻止操作"),
        ]
        for label, change, restore, error in scenarios:
            with self.subTest(label=label):
                reject(label, change, restore, error)
                self.assertEqual((life.ROOT / "tasks.json").read_text(), tasks, label)
                self.assertEqual(self.invoke("list")[0]["state"], "owned", label)

    def set_member(self, **changes):
        with life.registry() as (members, save):
            members[BID].update(changes)
            save()

    def test_concurrent_release_holds_block_lock_and_sends_exit_once(self):
        self.prepare("claude")
        original_prepare = life.prepare_release
        other = []

        def wrapped(*args, **kwargs):
            plan = original_prepare(*args, **kwargs)
            other.append(self.invoke("manual", "--block", BID, code=1))
            return plan

        with patch.object(life, "prepare_release", wrapped):
            self.assertEqual(self.invoke("manual", "--block", BID), {BID: "closed"})
        self.assertEqual(other, [{BID: "inspect"}])
        self.assertEqual(self.sent, [BID])

    def test_file_stamp_failure_blocks_release_before_journal(self):
        self.prepare("claude")
        calls = []

        def file_stamp(path):
            calls.append(path)
            if len(calls) == 3:
                raise OSError("stamp unavailable")
            return self.stamp

        with patch.dict(life.terminal, file_stamp=file_stamp):
            self.assertEqual(self.invoke("manual", "--block", BID, code=1), {BID: "inspect"})
        self.assertEqual(len(calls), 3)
        self.assertFalse(self.sent)
        self.assertFalse((life.ROOT / "releases.jsonl").exists())
        self.assertEqual(life.load_records("members.json")[0][BID]["state"], "owned")

    def test_source_stamp_failure_blocks_release_before_journal(self):
        self.prepare("claude")
        with patch.dict(life.terminal, source_stamp=unittest.mock.Mock(
                side_effect=sqlite3.OperationalError("index unavailable"))):
            self.assertEqual(self.invoke("manual", "--block", BID, code=1), {BID: "Native receipt unavailable"})
        self.assertFalse(self.sent)
        self.assertFalse((life.ROOT / "releases.jsonl").exists())

    def test_old_ticket_release_never_reads_native_stamp(self):
        base = self.prepare("claude", state="done")
        old = {k: v for k, v in base.items() if k not in ("auto_receipt", "native_receipt")}
        self.save_ticket(old)
        self.screen = SCREEN
        stamp = unittest.mock.Mock(side_effect=AssertionError("stamp read"))
        with patch.dict(life.terminal, source_stamp=stamp, file_stamp=stamp):
            self.assertEqual(self.invoke("manual", "--block", BID), {BID: "closed"})
        stamp.assert_not_called()
        self.native.assert_not_called()
        self.assertEqual(self.sent, [BID])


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

    def test_open_conversation_in_another_block_prevents_exit(self):
        self.mode()
        self.create()
        tickets = dict(R1=dict(cli="claude", member=BID, state="accepted", conversation_id="same"),
                       R2=dict(cli="claude", member=OLD, state="reported", conversation_id="same"))
        (life.ROOT / "tasks.json").write_text(json.dumps(tickets))
        self.assertIn("Conversation", self.invoke("complete", *TICKET, code=1)[BID])
        self.assertFalse(self.sent)
        self.assertFalse((life.ROOT / "releases.jsonl").exists())

    def test_manual_block_dispatched_member_cannot_skip_conversation_mutex(self):
        self.create()
        tickets = dict(R1=dict(cli="claude", member=BID, state="accepted", conversation_id="same"),
                       R2=dict(cli="claude", member=OLD, state="reported", conversation_id="same"))
        (life.ROOT / "tasks.json").write_text(json.dumps(tickets))
        self.assertIn("Conversation", self.invoke("manual", "--block", BID, code=1)[BID])
        self.assertFalse(self.sent)
        self.assertFalse((life.ROOT / "releases.jsonl").exists())

    def test_manual_block_dispatched_member_verifies_bound_conversation(self):
        self.create()
        ticket = dict(member=BID, state="accepted", thread_id="original")
        (life.ROOT / "tasks.json").write_text(json.dumps({"R1": ticket}))
        calls = []

        def drift(row, deadline):
            calls.append(row)
            raise ValueError("Changed thread")

        with patch.dict(life.identity, verify=drift):
            self.assertEqual(self.invoke("manual", "--block", BID, code=1), {BID: "Changed thread"})
        self.assertEqual(calls, [ticket])
        self.assertFalse(self.sent)
        self.assertFalse((life.ROOT / "releases.jsonl").exists())

    def test_manual_block_releases_undispatched_idle_member(self):
        self.create()
        self.status["state"] = "idle"
        self.screen = "Welcome\n───\n❯\n───"
        self.assertEqual(self.invoke("manual", "--block", BID), {BID: "closed"})
        self.assertEqual(self.sent, [BID])

    def test_manual_block_rejects_stale_ticket_binding(self):
        self.create()
        (life.ROOT / "tasks.json").write_text(json.dumps({"R2": dict(member=BID, state="accepted")}))
        self.assertIn("Missing bound task", self.invoke("manual", "--block", BID, code=1)[BID])
        self.assertFalse(self.sent)

    def test_thread_mismatch_stops_exit_before_journaling(self):
        self.mode()
        self.create()
        ticket = dict(member=BID, state="accepted", thread_id="original")
        (life.ROOT / "tasks.json").write_text(json.dumps({"R1": ticket}))
        with patch.object(life, "verify_thread", side_effect=ValueError("Changed thread")) as verify:
            self.invoke("complete", *TICKET, code=1)
            self.assertEqual(verify.call_args.args[0], ticket)
        self.assertFalse(self.sent)
        self.assertFalse((life.ROOT / "releases.jsonl").exists())

    def test_completed_codex_removes_only_its_pending_start(self):
        self.mode()
        self.create()
        with life.registry() as (members, save):
            members[BID]["cli"] = "codex"
            save()
        self.status["app"] = "codex"
        self.screen = SCREEN.replace("❯", "›")
        path = life.ROOT / "codex-starts.json"
        path.write_text(json.dumps({BID: dict(team=self.setup.team, task="R1"), OLD: dict(team="other")}))
        self.assertEqual(self.invoke("complete", *TICKET), {BID: "closed"})
        self.assertEqual(json.loads(path.read_text()), {OLD: dict(team="other")})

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
