from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch

scripts = Path(__file__).resolve().parents[1] / "scripts"
roster = runpy.run_path(str(scripts / "roster.py"))
plan = roster["plan"]
team = runpy.run_path(str(scripts / "create-team.py"))


def wave(*duties, **fields):
    rows = [dict(role=f"task-{i}", duty=d, scope="Inspect API", check="Cite tests", writes=[])
            for i, d in enumerate(duties)]
    return dict(lead=dict(role="host", writes=[]), members=rows, **fields)


class PreferenceTests(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(Path, "home", return_value=home))
        self.which = self.enterContext(patch("shutil.which", side_effect=lambda name: "/bin/" + name))
        self.config = home / ".config/rex-collab/config.toml"
        self.config.parent.mkdir(parents=True)
        self.config.write_text('[preferences]\nplanner=["agy","codex","claude-code"]\n'
                               'implementer=["claude-code","codex"]\nreviewer=["codex","claude-code"]\n')

    def test_omp_preference_and_exclusion(self):
        self.config.write_text('[preferences]\nimplementer=["omp","claude-code"]\n')
        self.assertEqual(plan(wave("implementer"))["members"][0]["agent"], "omp")
        data = wave("implementer", exclude=["omp"])
        self.assertEqual(plan(data)["members"][0]["agent"], "claude")
        data = wave("reviewer", exclude=["omp"])
        data["members"][0]["agent"] = "omp"
        with self.assertRaisesRegex(ValueError, "permitted"):
            plan(data)

    def test_planner_is_selected_without_launch_or_failover(self):
        with patch("subprocess.run") as run:
            row = plan(wave("planner", planning={"complex": True}))["members"][0]
            self.assertEqual(row["agent"], "agy")
            self.assertIsNone(team["failover"]["preference"]("worker"))
            run.assert_not_called()

    def test_available_order_exclusion_and_cli_mapping(self):
        self.which.side_effect = lambda name: "/bin/claude" if name == "claude" else None
        row = plan(wave("planner", exclude=["agy"]))["members"][0]
        self.assertEqual(row["agent"], "claude")
        self.assertNotIn(("agy",), [c.args for c in self.which.call_args_list])
        group = team["member_groups"]([("plan", row["role"], row["agent"], ".")])
        self.assertEqual(group["plan"][0]["block"]["options"]["command"], ["/bin/claude"])
        with self.assertRaisesRegex(ValueError, "available"):
            plan(wave("reviewer", exclude=["claude-code"]))

    def test_implementation_and_review_order_is_configurable(self):
        for duty, agent in (("implementer", "claude"), ("reviewer", "codex")):
            self.assertEqual(plan(wave(duty))["members"][0]["agent"], agent)
        self.config.write_text('[preferences]\nreviewer=["claude-code","codex"]\n')
        self.assertEqual(plan(wave("reviewer"))["members"][0]["agent"], "claude")

    def test_explicit_cli_wins_without_changing_native_or_reusing_wrong_agent(self):
        data = wave("reviewer", "implementer", mode="hybrid")
        data["members"][1]["agent"] = "codex"
        native, rex = plan(data, True)["members"]
        self.assertEqual((native["via"], rex["via"], rex["agent"]), ("native", "rex", "codex"))
        self.assertNotIn("agent", native)
        for changes in (dict(via="native"), dict(agent="agy"), dict(agent="unknown")):
            data = wave("reviewer", exclude=["agy"])
            data["members"][0].update({"agent": "claude", **changes})
            with self.assertRaises(ValueError):
                plan(data, True)
        self.which.side_effect = lambda name: None
        with self.assertRaisesRegex(ValueError, "available"):
            data = wave("reviewer")
            data["members"][0]["agent"] = "codex"
            plan(data)

    def test_planning_gate_and_ready_plan(self):
        for flags in ({"complex": True}, {"ready": True, "requested": True}):
            with self.assertRaisesRegex(ValueError, "planner"):
                plan(wave("implementer", planning=flags))
            self.assertEqual(plan(wave("planner", planning=flags))["members"][0]["agent"], "agy")
        for flags in ({"complex": True, "ready": True}, {"complex": False}):
            self.assertEqual(plan(wave("implementer", planning=flags))["members"][0]["agent"], "claude")
            with self.assertRaisesRegex(ValueError, "planner"):
                plan(wave("planner", planning=flags))
        with self.assertRaises(ValueError):
            plan(wave("planner", "implementer"))
        data = wave("planner", "reviewer")
        data["members"][1]["writes"] = ["api.py"]
        with self.assertRaises(ValueError):
            plan(data)
        data = wave("reviewer", planning={"complex": True})
        data["lead"]["duty"] = "planner"
        self.assertEqual(len(plan(data)["members"]), 1)

    def test_bad_policy_and_planning_flags(self):
        for flags in ({"complex": "yes"}, {"plan_ready": True}, False):
            with self.assertRaises(ValueError):
                plan(wave("reviewer", planning=flags))
        for line in ('planner=[]', 'planner="agy"', 'planner=["/bin/tool"]', 'planer=["agy"]'):
            self.config.write_text("[preferences]\n" + line)
            with self.assertRaises(ValueError):
                plan(wave("planner"))

    def test_preferences_optional_and_receipts_do_not_reread_policy(self):
        self.config.write_text("[failover]\nenabled=false\n")
        self.assertNotIn("agent", plan(wave("reviewer"))["members"][0])
        self.config.write_text('[preferences]\nreviewer=["claude-code"]\n')
        data = plan(wave("reviewer"))
        self.config.write_text("invalid toml")
        row = data["members"][0]
        row.update(session="session:11111111-1111-1111-1111-111111111111",
                   member="block:22222222-2222-2222-2222-222222222222")
        self.assertFalse(roster["reconcile"](data)["accepted"])
        row["duty"] = "implementer"
        with self.assertRaisesRegex(ValueError, "contract"):
            roster["reconcile"](data)

    def test_reuse_needs_verified_cli_when_exclusions_apply(self):
        data = wave("reviewer", exclude=["agy"])
        row = data["members"][0]
        row.pop("duty")
        row.update(via="rex", session="session:11111111-1111-1111-1111-111111111111",
                   member="block:22222222-2222-2222-2222-222222222222")
        with self.assertRaisesRegex(ValueError, "verified"):
            plan(data)
        row["agent"] = "agy"
        with self.assertRaisesRegex(ValueError, "available"):
            plan(data)
        data = wave("reviewer", exclude=["agy"])
        data["members"][0].update(session=row["session"], member=row["member"], agent="claude-code")
        self.assertEqual(plan(data)["members"][0]["agent"], "claude")
