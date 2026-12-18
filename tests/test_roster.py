from pathlib import Path
import runpy
import tempfile
import unittest

roster = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/roster.py"))
plan = roster["plan"]
reconcile = roster["reconcile"]


def wave(mode="auto"):
    return {"mode": mode, "lead": {"role": "coordinator", "writes": []},
            "members": [{"role": name, "scope": "Check " + name, "check": "Cite tests", "writes": []}
                        for name in ("api", "model")]}


def bound():
    team = plan(wave(), native=True)
    api, model = team["members"]
    api.update(session="session:11111111-1111-1111-1111-111111111111",
               member="block:22222222-2222-2222-2222-222222222222")
    model.update(member="/root/model")
    team["reports"] = [dict({k: m[k] for k in ("task", "via", "session", "member") if k in m},
                            status="DONE", evidence="Contract checked") for m in (api, model)]
    return team


class RosterTests(unittest.TestCase):
    def test_auto_and_host_capabilities(self):
        team = wave()
        del team["mode"]
        team["members"][1]["via"] = "rex"
        self.assertEqual([m["via"] for m in plan(team, True)["members"]], ["native", "rex"])
        self.assertEqual(team["mode"], "auto")
        for mode, native in (("auto", False), ("rex-only", True)):
            self.assertEqual({m["via"] for m in plan(wave(mode), native)["members"]}, {"rex"})
        self.assertEqual({m["via"] for m in plan(wave("hybrid"), True)["members"]}, {"native", "rex"})

    def test_explicit_routes_never_silently_degrade(self):
        for mode, native, route in (("hybrid", False, "auto"), ("hybrid", True, "rex"),
                                    ("rex-only", True, "native"), ("auto", False, "native")):
            team = wave(mode)
            for m in team["members"]:
                m["via"] = route
            with self.assertRaises(ValueError):
                plan(team, native)

    def test_overlap_including_coordinator_and_symlink(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "alias").symlink_to(root)
            for owner in ("lead", "worker"):
                team = wave()
                first, second = team["members"]
                (team["lead"] if owner == "lead" else first)["writes"] = [str(root / "src")]
                second["writes"] = [str(root / "alias/src/file")]
                with self.assertRaisesRegex(ValueError, "Overlapping"):
                    plan(team, True)

    def test_duplicate_task_and_missing_write_scope(self):
        team = wave()
        for m in team["members"]:
            m["task"] = "same"
        with self.assertRaisesRegex(ValueError, "duplicate task"):
            plan(team, True)
        del team["members"][0]["writes"]
        with self.assertRaises(KeyError):
            plan(team, True)

    def test_only_verified_matching_receipts_close_a_wave(self):
        team = bound()
        first, last = team["reports"]
        team["reports"].pop()
        first["verified"] = "self-assertion"
        self.assertEqual(list(reconcile(team)["states"].values()), ["reported", "pending"])
        team["reports"].append(dict(last, status="BLOCKED"))
        self.assertFalse(reconcile(team)["accepted"])
        team["checks"] = {r["task"]: "Coordinator verified test output" for r in (first, last)}
        with self.assertRaises(ValueError):
            reconcile(team)
        team["reports"] = [last, first]
        self.assertTrue(reconcile(team)["accepted"])

    def test_wrong_owner_stale_or_duplicate_receipt_and_unverified_dispatch(self):
        for key in ("via", "member", "session", "task", "status", "evidence"):
            team = bound()
            team["reports"][0][key] = "unexpected" if key != "evidence" else " "
            with self.assertRaises(ValueError):
                reconcile(team)
        team = bound()
        team["reports"].append(team["reports"][0])
        with self.assertRaisesRegex(ValueError, "Duplicate receipt"):
            reconcile(team)

    def test_bound_workers_cannot_be_reused_or_misidentified(self):
        team = bound()
        del team["reports"]
        api, model = team["members"]
        team["standby"] = api["member"]
        with self.assertRaisesRegex(ValueError, "Reserved"):
            plan(team, True)
        del team["standby"]
        model["member"] = api["member"]
        with self.assertRaisesRegex(ValueError, "native assignment"):
            plan(team, True)
        model.update(via="rex", session=api["session"])
        with self.assertRaisesRegex(ValueError, "twice"):
            plan(team, True)
