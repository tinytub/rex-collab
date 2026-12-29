from contextlib import redirect_stderr
from io import StringIO
import json
from subprocess import CompletedProcess
import os
from importlib.util import module_from_spec, spec_from_file_location
import unittest
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/create-team.py"
spec = spec_from_file_location("create_team", SCRIPT)
team = module_from_spec(spec)
spec.loader.exec_module(team)
member = ["--member", "dev", "api", "claude", "."]
identity = {"endpoint": "unix:///test", "block_id": "block:lead"}


def snapshot(*roles):
    blocks = [{"label": role, "block_id": "block:" + role} for role in roles]
    return {
        "session_id": "session:test", "label": "backup",
        "windows": [{"label": "dev", "layers": [{"kind": "tiled", "blocks": blocks}]}],
    }


class RexTeamTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(team.failover, preference=lambda role: None))
        self.enterContext(patch.dict(team.lifecycle, Setup=MagicMock()))
        self.rex = self.enterContext(patch.object(team, "rex"))
        self.enterContext(patch("shutil.which", side_effect=lambda name: "/bin/" + name))

    def invoke(self, *args):
        with patch("sys.argv", ["create-team.py", *args]):
            return team.main()

    def test_preview_is_offline_and_each_creation_has_its_own_key(self):
        args = ["backup", "--preview", *member, "--member", "dev", "task", "agy", "..",
                "--member", "verify", "review", "codex", "."]
        spec = self.invoke(*args)
        self.assertNotEqual(spec["idempotency_key"], self.invoke(*args)["idempotency_key"])
        self.rex.assert_not_called()
        dev, verify = spec["initial_windows"]
        split = dev["layout"]["split"]
        self.assertEqual(split["before"]["block"]["label"], "api")
        self.assertEqual(split["after"]["block"]["options"]["cwd"], str(Path.cwd().parent))
        self.assertEqual(verify["layout"]["block"]["options"]["command"], ["/bin/codex"])

    def test_omp_keeps_default_command_and_supports_reuse_and_exclusion(self):
        args = ["--member", "dev", "worker", "omp", "."]
        preview = self.invoke("backup", "--preview", *args)
        options = preview["initial_windows"][0]["layout"]["block"]["options"]
        self.assertEqual(options["command"], ["/bin/omp"])
        with self.assertRaisesRegex(ValueError, "excluded"):
            self.invoke("backup", "--exclude", "omp", *args)
        self.rex.assert_not_called()
        self.rex.side_effect = [identity, snapshot("worker"),
                                {"foreground": {"name": "omp", "cwd": os.getcwd()}},
                                snapshot("worker")]
        result = self.invoke("--session", "session:test", *args)
        self.assertEqual(result["added"], [])
        self.assertEqual(result["blocks"]["worker"], "block:worker")

    def test_duplicate_session_never_creates_or_sends(self):
        self.rex.side_effect = [identity, {"sessions": [snapshot()]}]
        with self.assertRaisesRegex(ValueError, "Session exists"):
            self.invoke("backup", *member)
        self.assertEqual(self.rex.call_count, 2)

    def test_empty_list_and_stale_creation_response(self):
        self.rex.side_effect = [
            identity, {"sessions": None},
            {"session_id": "session:test", "initial_windows": [{"block_ids": ["block:old"]}]},
            snapshot("api"),
        ]
        with self.assertRaisesRegex(ValueError, "Team changed"):
            self.invoke("backup", *member)

    def test_remote_endpoint_and_stale_caller_are_rejected(self):
        self.rex.return_value = {"endpoint": "https://remote"}
        with self.assertRaisesRegex(ValueError, "local Rex"):
            self.invoke("backup", *member)
        self.rex.return_value = identity
        with patch.dict(os.environ, REX_BLOCK="block:other"), self.assertRaisesRegex(ValueError, "verify"):
            self.invoke("--session", "current", *member)

    def test_current_pane_and_new_window_preserve_focus_then_reuse(self):
        initial = snapshot("lead")
        final = snapshot("lead", "api")
        extra = snapshot("review")["windows"][0]
        extra["label"] = "verify"
        final["windows"].append(extra)
        self.rex.side_effect = [
            identity, initial, {"block_ids": ["block:api"]}, {"block_ids": ["block:review"]}, final,
            identity, final,
            {"foreground": {"name": "claude", "cwd": str(Path.cwd())}},
            {"foreground": {"name": "codex", "cwd": str(Path.cwd())}}, final,
        ]
        args = ["--session", "current", "--member", "@here", "api", "claude", ".",
                "--member", "verify", "review", "codex", "."]
        with patch.dict(os.environ, REX_BLOCK="block:lead"):
            first = self.invoke(*args)
            second = self.invoke(*args)
        writes = [c for c in self.rex.call_args_list if c.args[0] == "api"]
        self.assertEqual([c.args[4] for c in writes], ["session.new_split", "session.new_window"])
        self.assertFalse(any(c.kwargs["payload"]["focus"] for c in writes))
        self.assertEqual(writes[0].kwargs["payload"]["anchor_id"], "block:lead")
        self.assertEqual(writes[1].kwargs["payload"]["window_label"], "verify")
        self.assertEqual(first["session_label"], "backup")
        self.assertEqual(first["blocks"], second["reused"])
        self.assertEqual(second["added"], [])

    def test_role_conflict_stops_before_mutations(self):
        self.rex.side_effect = [
            identity, snapshot("api"), {"foreground": {"cwd": "/wrong"}},
        ]
        with self.assertRaisesRegex(ValueError, "wrong directory"):
            self.invoke("--session", "session:test", "--member", "first", "other", "agy", ".", *member)

    def test_wrong_cli_with_matching_role_and_directory_is_rejected(self):
        self.rex.side_effect = [
            identity, snapshot("api"),
            {"foreground": {"cwd": str(Path.cwd()), "pid": 5, "name": "zsh"}},
            {"records": [{"app": "claude-code", "owner": {"pid": 3}}]},
        ]
        with self.assertRaisesRegex(ValueError, "Expected claude-code"):
            self.invoke("--session", "session:test", *member)

    def test_two_partners_stack_beside_the_caller(self):
        groups = team.member_groups([("@here", "api", "claude", "."), ("@here", "task", "agy", ".")])
        self.rex.return_value = {"block_ids": ["block:api", "block:task"]}
        team.extend(snapshot("lead"), "block:lead", groups)
        self.rex.assert_called_once()
        split = self.rex.call_args.kwargs["payload"]
        self.assertEqual(split["direction"], "horizontal")
        self.assertEqual(split["layout"]["split"]["direction"], "vertical")

    def test_duplicate_roles_across_windows_fail_offline(self):
        with self.assertRaisesRegex(ValueError, "Duplicate role"):
            self.invoke("demo", *member, "--member", "verify", "api", "codex", ".")
        self.rex.assert_not_called()

    def test_session_id_alone_cannot_select_here(self):
        self.rex.side_effect = [identity, snapshot("lead")]
        with self.assertRaisesRegex(ValueError, "verified caller"):
            self.invoke("--session", "session:test", "--member", "@here", "api", "agy", ".")
        self.assertEqual(self.rex.call_count, 2)

    def test_explicit_block_extends_its_own_session(self):
        self.rex.side_effect = [
            identity, snapshot("other"), {"block_ids": ["block:api"]}, snapshot("other", "api")
        ]
        result = self.invoke("--session", "block:other", "--member", "@here", "api", "agy", ".")
        self.assertEqual(result["blocks"], {"api": "block:api"})
        write = self.rex.call_args_list[2]
        self.assertEqual(write.args[2:5], ("-s", "session:test", "session.new_split"))
        self.assertEqual(write.kwargs["payload"]["anchor_id"], "block:other")

    def test_sidebar_is_never_the_split_target_and_is_not_a_worker(self):
        initial = snapshot("lead", team.SIDEBAR)
        final = snapshot("lead", "api", team.SIDEBAR)
        final["windows"][0]["window_id"] = "window:dev"
        self.rex.side_effect = [identity, initial, {"block_ids": ["block:api"]}, final, "present"]
        result = self.invoke("--session", "block:lead", "--sidebar", *member)
        split = self.rex.call_args_list[2].kwargs["payload"]
        self.assertEqual((split["anchor_id"], split["direction"]), ("block:lead", "horizontal"))
        self.assertEqual(result["added"], ["block:api"])
        self.assertEqual(result["sidebars"], {"window:dev": "present"})

    def test_team_sidebar_targets_each_member_window_once(self):
        view = snapshot("api", "test")
        view["windows"][0]["window_id"] = "window:dev"
        result = dict(session_id="session:test", blocks={"api": "block:api", "test": "block:test"})
        self.rex.return_value = "opened"
        self.assertEqual(team.show_sidebars(result, view, result["blocks"].values()), {"window:dev": "opened"})
        self.rex.assert_called_once_with("do", "-s", "session:test", "-b", "block:api",
                                         "rex_collab_sidebar_show", "--json")

    def test_only_new_windows_inherit_a_verified_sidebar(self):
        before = snapshot("lead", team.SIDEBAR)
        before["windows"][0].update(label="main", window_id="window:main")
        final = snapshot("api")
        final["windows"][0]["window_id"] = "window:dev"
        final["windows"].extend(before["windows"])
        for verified in (True, False):
            self.rex.side_effect = [identity, before, {"block_ids": ["block:api"]}, final, "opened"]
            with patch.object(team, "verified_sidebar", return_value=verified):
                result = self.invoke("--session", "session:test", *member)
            self.assertEqual(result.get("sidebars", {}), {"window:dev": "opened"} if verified else {})

    def test_combined_preflight_stops_at_an_unnamed_peer_before_mutation(self):
        for name in ("claude", "node"):
            self.rex.side_effect = [
                identity, snapshot("lead", "shell"),
                {"foreground": {"cwd": str(Path.cwd()), "pid": 9, "name": name}},
                {"records": [{"app": "claude-code", "owner": {"pid": 9}}]},
            ]
            with self.assertRaisesRegex(ValueError, "existing member"):
                self.invoke("--session", "block:lead", "--wait-ready", "5", *member)
            self.assertFalse(any(c.args[0] == "api" for c in self.rex.call_args_list))

    def test_combined_setup_keeps_block_ids_and_checks_app_and_directory(self):
        for app, cwd, state in (("claude-code", str(Path.cwd()), "check_input"),
                                ("codex", str(Path.cwd()), "inspect"),
                                ("claude-code", "/wrong", "inspect")):
            self.rex.side_effect = [identity, snapshot("lead"), {"block_ids": ["block:api"]},
                                    snapshot("lead", "api")]
            with patch("subprocess.run") as read:
                read.side_effect = [
                    CompletedProcess([], 0, stdout=text) for text in [
                        json.dumps({"records": [{"app": app, "state": "idle", "owner": {"pid": 9}}]}),
                        "private screen",
                        json.dumps({"foreground": {"cwd": cwd, "pid": 9}}),
                    ]
                ]
                result = self.invoke("--session", "block:lead", "--wait-ready", "5", *member)
            self.assertEqual(result["added"], ["block:api"])
            self.assertEqual(result["ready"]["blocks"]["block:api"]["state"], state)
            self.assertIn("wait_ms", result["ready"])
            self.assertNotIn("private screen", str(result))
            self.assertNotIn(cwd, str(result))

    def test_invalid_wait_never_mutates(self):
        for args in (("--preview", "--wait-ready", "2"), ("--wait-ready", "0")):
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                self.invoke("backup", *args, *member)
        self.rex.assert_not_called()

    @patch.dict(os.environ, REX_BLOCK="block:lead")
    @patch("subprocess.check_output", return_value="a" * 40 + "\n")
    def test_review_starts_both_with_pinned_prompts_in_one_split(self, resolve):
        roles = ("claude-reviewer", "codex-reviewer")
        self.rex.side_effect = [
            identity, snapshot("lead"), {"foreground": {"name": "agy", "cwd": os.getcwd()}},
            {"block_ids": ["block:" + role for role in roles]}, snapshot("lead", *roles),
        ]
        result = self.invoke("--session", "current", "--review-base", "topic", "--review-language", "zh")
        resolve.assert_called_once_with(
            ["git", "rev-parse", "--verify", "--end-of-options", "topic^{commit}"], text=True)
        self.assertEqual([c.args[0] for c in self.rex.call_args_list],
                         ["whoami", "session", "block", "api", "session"])
        split = self.rex.call_args_list[3].kwargs["payload"]["layout"]["split"]
        tasks = result["review"]["tasks"]
        self.assertEqual(len(set(tasks.values())), 2)
        for side, role in zip(("before", "after"), roles):
            block = split[side]["block"]
            self.assertEqual(block["label"], role)
            exe, prompt = block["options"]["command"]
            self.assertEqual(exe, "/bin/" + role.split("-")[0])
            self.assertTrue(prompt.startswith(f"[{tasks[role]}]"))
            self.assertIn("git diff " + "a" * 40 + " --", prompt)
            self.assertIn(f"[{tasks[role]} PROGRESS] 1", prompt)
            self.assertIn("continue the full review", prompt)
            self.assertNotIn("two short lines", prompt)
            self.assertIn("all findings", prompt)
            self.assertIn("Chinese", prompt)
            self.assertNotIn("topic", prompt)
            self.assertNotIn(os.getcwd(), prompt)

    @patch.dict(os.environ, REX_BLOCK="block:lead")
    def test_review_fails_closed_before_split(self):
        for checks in [
            [snapshot("lead", "other")],
            [snapshot("lead"), {"foreground": {"name": "sh", "cwd": os.getcwd()}}],
            [snapshot("lead"), {"foreground": {"name": "agy", "cwd": "/elsewhere"}}],
            [snapshot("lead"), {"foreground": {"name": "agy", "cwd": os.getcwd()}}],
        ]:
            self.rex.side_effect = [identity, *checks]
            with patch("subprocess.check_output", return_value="invalid"), self.assertRaises(ValueError):
                self.invoke("--session", "current", "--review-base", "main")
        self.assertFalse(any(c.args[0] == "api" for c in self.rex.call_args_list))

    def test_review_cannot_be_combined_with_setup_or_external_targets(self):
        for args in (("new",), ("--session", "session:test"), ("--session", "current", *member),
                     ("--session", "current", "--wait-ready", "10"), ("--session", "current", "--preview")):
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                self.invoke(*args, "--review-base", "main")
        self.rex.assert_not_called()

    def test_worker_and_standby_wait_separately_and_share_dispatch_ticket(self):
        created = {"session_id": "session:test", "initial_windows": [{"block_ids": ["block:api"]}]}
        initial = snapshot("api")
        full = snapshot("api")
        label = "agy-standby-codex"
        extra = snapshot(label)["windows"][0]
        extra["label"] = label
        full["windows"].append(extra)
        self.rex.side_effect = [identity, {"sessions": []}, created, initial, initial,
                                {"block_ids": ["block:" + label]}, full]
        def launch(sid, source, spare, role, task, brief, digest, origin, dest):
            self.assertEqual((source, spare, role), ("block:api", "block:" + label, "worker"))
            self.assertEqual(brief, "approved")
            self.assertIsNone(digest)
            return dict(state="armed", task=task)
        calls = []
        def ready(sid, targets, timeout, expected):
            calls.append(list(targets))
            return "observed", {bid: {"state": "check_input", "task": "other"} for bid in targets}
        with patch.dict(team.failover, preference=lambda role: ["codex"], launch=launch,
                        status=lambda *args: (("antigravity", 9, "agy", "/bin/agy"), {"state":"idle"}),
                        standby=lambda *args: (("codex", 3, "codex", "/bin/codex"), "t", b"x"), helpers={"wait": ready}), \
                patch("sys.stdin", StringIO("approved")), patch.object(team.time, "sleep"), \
                patch.object(team.runpy, "run_path", return_value={"wait": ready}):
            result = self.invoke("backup", "--member", "dev", "api", "agy", ".",
                                 "--read-only", "worker", "--wait-ready", "10")
        self.assertEqual(calls, [["block:api"], ["block:" + label], ["block:api"]])
        self.assertNotIn(label, result["blocks"])
        self.assertEqual(result["ready"]["blocks"]["block:api"]["task"], result["failover"]["task"])
        self.assertNotIn("approved", str(result) + str(self.rex.call_args_list))

    def test_setup_and_opt_out_do_not_enroll(self):
        with patch.dict(team.failover, preference=lambda role: self.fail("unexpected policy lookup")):
            for extra in ([], ["--read-only", "worker", "--no-failover"]):
                self.rex.side_effect = [identity, {"sessions": []},
                                        {"session_id": "session:test",
                                         "initial_windows": [{"block_ids": ["block:api"]}]}, snapshot("api")]
                result = self.invoke("backup", "--member", "dev", "api", "agy", ".", *extra)
                self.assertEqual(result.get("failover", {}).get("state", "disabled"), "disabled")

    def test_empty_brief_stops_before_mutation(self):
        with patch.dict(team.failover, preference=lambda role: ["codex"]), patch("sys.stdin", StringIO("")):
            with self.assertRaisesRegex(ValueError, "handoff"):
                self.invoke("backup", "--member", "dev", "api", "agy", ".", "--read-only", "worker")
            self.rex.assert_not_called()

    @patch.dict(os.environ, REX_BLOCK="block:lead")
    def test_default_review_auto_binds_the_live_lead(self):
        roles = ("claude-reviewer", "codex-reviewer")
        self.rex.side_effect = [
            identity, snapshot("lead"), {"foreground": {"name": "agy", "cwd": os.getcwd()}},
            {"block_ids": ["block:" + role for role in roles]}, snapshot("lead", *roles),
        ]
        with patch("subprocess.check_output", return_value="a" * 40), \
                patch.dict(team.failover, preference=lambda role: ["codex"], live_turn=lambda *a: ("source", "digest")), \
                patch.object(team, "bind_watch", return_value={"state": "active"}) as bind:
            result = self.invoke("--session", "current", "--review-base", "main")
        self.assertEqual(result["failover"]["state"], "active")
        self.assertEqual(bind.call_args.args[2:4], ("block:lead", "lead"))
        self.assertEqual(bind.call_args.args[-1], ("source", "digest"))
        for task in result["review"]["tasks"].values():
            self.assertIn(task, bind.call_args.args[-2])

    def test_skip_modal_only_before_arming(self):
        def spare(app):
            label = "agy-standby-" + app
            view = snapshot(label)
            view["windows"][0]["label"] = label
            return view
        result = dict(session_id="session:test", added=[], reused={})
        self.rex.side_effect = [snapshot(), {"block_ids": ["block:agy-standby-codex"]}, spare("codex"),
                                snapshot(), {"block_ids": ["block:agy-standby-claude"]}, spare("claude")]
        with patch.dict(team.failover, helpers={"wait": lambda *a, **kw: ("observed", {})}), \
                patch.object(team.time, "sleep"):
            launch = Mock(return_value=dict(state="active"))
            with patch.dict(team.failover, standby=Mock(side_effect=[ValueError("menu"), (("claude-code",), "t", b"x")]), launch=launch):
                watch = team.bind_watch(result, ["codex", "claude"], "block:lead", "lead", "brief", ("source", "digest"))
        self.assertEqual(watch["skipped"], ["block:agy-standby-codex"])
        launch.assert_called_once()
        self.assertEqual(launch.call_args.args[2], "block:agy-standby-claude")

    def test_cold_rolling_start_rechecks_only_new_agy_and_stops_at_prompt(self):
        source = "block:api"
        inspect = ("attention", {source: {"state": "inspect"}})
        blocked = ("attention", {source: {"state": "blocked"}})
        for added, calls in (([source], 3), ([], 1)):
            wait = Mock(side_effect=[inspect, inspect, blocked])
            result = dict(session_id="session:test", added=added)
            with patch.dict(team.failover, helpers={"wait": wait}), patch.object(team.time, "sleep"):
                watch = team.bind_watch(result, ["codex"], source, "worker", "brief", None)
            self.assertEqual(watch["state"], "inspect")
            self.assertEqual(wait.call_count, calls)
            self.rex.assert_not_called()

    @patch.dict(os.environ, REX_BLOCK="block:lead")
    def test_failed_watch_preserves_dispatched_tasks(self):
        roles = ("claude-reviewer", "codex-reviewer")
        self.rex.side_effect = [
            identity, snapshot("lead"), {"foreground": {"name": "agy", "cwd": os.getcwd()}},
            {"block_ids": ["block:" + role for role in roles]}, snapshot("lead", *roles),
        ]
        with patch("subprocess.check_output", return_value="a" * 40), \
                patch.dict(team.failover, preference=lambda role: ["codex"], live_turn=lambda *a: ("source", "digest")), \
                patch.object(team, "bind_watch", side_effect=TimeoutError):
            result = self.invoke("--session", "current", "--review-base", "main")
        self.assertEqual(result["failover"]["state"], "inspect")
        self.assertEqual(set(result["review"]["tasks"]), set(roles))
        self.assertEqual(set(result["blocks"]), set(roles))

    def test_incremental_preflight_excludes_only_verified_standby(self):
        label = "agy-standby-claude"
        view = snapshot(label)
        view["windows"][0]["label"] = label
        missing = [{"command": ["claude"], "cwd": "."}]
        for pid in (1, 2):
            self.rex.side_effect = [{"foreground": dict(name="claude", pid=1, cwd=".")},
                                    {"records": [dict(app="claude-code", owner=dict(name="claude", pid=pid))]}]
            if pid == 1:
                team.check_unmatched(view, set(), missing)
            else:
                with self.assertRaisesRegex(ValueError, "Possible existing"):
                    team.check_unmatched(view, set(), missing)

    def test_standby_app_switch_before_launch_is_rejected(self):
        label = "agy-standby-codex"
        view = snapshot(label)
        view["windows"][0]["label"] = label
        self.rex.side_effect = [snapshot(), {"block_ids": ["block:" + label]}, view]
        launch = Mock()
        with patch.dict(team.failover, helpers={"wait": lambda *a, **kw: ("observed", {})},
                        standby=lambda *a: (("claude-code",), "t", b"x"), launch=launch), \
                patch.object(team.time, "sleep"), self.assertRaisesRegex(ValueError, "app changed"):
            team.bind_watch(dict(session_id="session:test", added=[], reused={}), ["codex"],
                            "block:lead", "lead", "brief", ("source", "digest"))
        launch.assert_not_called()

    def test_exclusion_reaches_members_and_standbys_before_setup(self):
        with self.assertRaisesRegex(ValueError, "excluded"):
            self.invoke("backup", *member, "--exclude", "claude-code")
        args = ["backup", "--member", "dev", "api", "agy", ".", "--read-only", "worker"]
        with patch.dict(team.failover, preference=lambda role: ["codex", "claude"]):
            with self.assertRaisesRegex(ValueError, "standby"):
                self.invoke(*args, "--exclude", "codex", "--exclude", "claude")
            self.rex.assert_not_called()
            self.rex.side_effect = [identity, {"sessions": []}, {"session_id": "session:test",
                                    "initial_windows": [{"block_ids": ["block:api"]}]}, snapshot("api")]
            with patch("sys.stdin", StringIO("approved")), patch.object(team, "bind_watch") as bind:
                self.invoke(*args, "--exclude", "codex")
            self.assertEqual(bind.call_args.args[1], ["claude"])
