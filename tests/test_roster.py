from pathlib import Path
import runpy
from contextlib import chdir
import json
import subprocess
import tempfile
import unittest

roster = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/roster.py"))
plan = roster["plan"]
reconcile = roster["reconcile"]


def wave(mode="auto"):
    return {"mode": mode, "lead": {"role": "coordinator", "writes": []},
            "members": [{"role": name, "scope": "Check " + name, "check": "Cite tests", "writes": []}
                        for name in ("api", "model")]}


def bound(criteria=None):
    data = wave()
    if criteria is not None:
        data["members"][0]["criteria"] = criteria
    team = plan(data, native=True)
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

    def test_lead_and_reserved_panes_never_count_as_workers(self):
        for index in (0, 1):
            team = bound()
            team["lead"]["member"] = team["members"][index]["member"]
            with self.assertRaisesRegex(ValueError, "twice"):
                reconcile(team)
        for key in ("skipped", "standby"):
            team = bound()
            endpoint = team["members"][0]["member"]
            team["failover"] = {key: [endpoint] if key == "skipped" else endpoint}
            with self.assertRaisesRegex(ValueError, "Reserved"):
                reconcile(team)

    def test_check_rejects_changed_assignment_or_missing_contract(self):
        for key in ("role", "scope", "check", "writes", "baseline", "contract"):
            team = bound()
            team["members"][0][key] = ["other"] if key == "writes" else "changed"
            with self.assertRaisesRegex(ValueError, "contract"):
                reconcile(team)
        team = bound()
        team["baseline"] = "new branch"
        with self.assertRaisesRegex(ValueError, "contract"):
            reconcile(team)

    def handoff(self, role):
        team = bound()
        worker = team["members"][0]
        team["lead"].update(via="rex", session=worker["session"], task="coord",
                            member="block:33333333-3333-3333-3333-333333333333")
        row = worker if role == "worker" else team["lead"]
        team["standby"] = "block:44444444-4444-4444-4444-444444444444"
        team["failover"] = dict(state="active", role=role, standby=team["standby"], skipped=[],
                                session=row["session"], task=row["task"], source=row["member"])
        team["handoff"] = dict(team["failover"], state="reported", ticket="replacement")
        team["checks"] = {r["task"]: "checked" for r in team["reports"]}
        return team

    def test_takeover_preserves_peers_but_requires_new_verified_receipt(self):
        for role in ("worker", "lead"):
            team = self.handoff(role)
            event = team["handoff"]
            roster["takeover"](team)
            result = reconcile(team)
            self.assertEqual(result["states"]["replacement"], "pending")
            self.assertNotIn(event["task"], result["states"])
            self.assertEqual(team["failover"]["previous"]["task"], event["task"])
            self.assertFalse(result["accepted"])
            report = dict(task="replacement", via="rex", session=event["session"],
                          member=event["standby"], status="DONE", evidence="new report")
            team["reports"].append(report)
            self.assertFalse(reconcile(team)["accepted"])
            team["checks"]["replacement"] = "rechecked"
            self.assertTrue(reconcile(team)["accepted"])
            team["handoff"] = event
            with self.assertRaises(ValueError):
                roster["takeover"](team)
            report["task"] = event["task"]
            with self.assertRaises(ValueError):
                reconcile(team)

    def test_takeover_rejects_mismatched_or_incomplete_event(self):
        for key in ("source", "task", "session", "standby", "role", "state", "ticket"):
            team = self.handoff("worker")
            team["handoff"][key] = team["failover"]["task"] if key == "ticket" else "submitted"
            with self.assertRaises(ValueError):
                roster["takeover"](team)

    def test_reconcile_revalidates_replacement_binding(self):
        for role in ("lead", "worker"):
            for key in ("role", "task", "source", "session", "previous"):
                with self.subTest(role=role, key=key):
                    team = roster["takeover"](self.handoff(role))
                    watch = team["failover"]
                    if key == "role":
                        watch[key] = "worker" if role == "lead" else "lead"
                    elif key == "task":
                        row = team["lead"] if role == "lead" else team["members"][0]
                        row["task"] = watch["previous"]["task"]
                    elif key == "previous":
                        del watch[key]
                    else:
                        watch[key] = "unrelated"
                    with self.assertRaises(ValueError):
                        reconcile(team)


class ReviewTests(unittest.TestCase):
    def test_review_scope_and_ownership(self):
        data = wave()
        data["review"] = "independent"
        with self.assertRaisesRegex(ValueError, "same full scope"):
            plan(data, True)
        data["members"][1]["scope"] = "Check api"
        plan(data, True)
        data["review"] = "incremental"
        with self.assertRaisesRegex(ValueError, "contract"):
            roster["validate"](data)
        data["review"] = "complementary"
        with self.assertRaisesRegex(ValueError, "distinct"):
            plan(data, True)
        data = wave()
        data["review"] = "complementary"
        plan(data, True)
        data["members"][0]["writes"] = ["src"]
        with self.assertRaisesRegex(ValueError, "read-only"):
            plan(data, True)

    def test_semantic_answers_and_independent_evidence_are_both_required(self):
        criteria = {"rollout": "ui_first", "rollback": "api_first"}
        data = bound(criteria)
        report, other = data["reports"]
        ticket = report["task"]
        checks = data["checks"] = {other["task"]: "tests verified"}
        self.assertEqual(reconcile(data)["states"][ticket], "needs_review")
        report["answers"] = dict(criteria, rollout="api_first")
        checks[ticket] = {"rollout": "Old UI subtracts null", "rollback": "API restores old shape"}
        result = reconcile(data)
        self.assertFalse(result["accepted"])
        self.assertEqual(result["missing_or_mismatched"], {ticket: ["rollout"]})
        self.assertNotIn("ui_first", json.dumps(result))
        report["answers"]["rollout"] = "ui_first"
        checks[ticket]["rollback"] = "  "
        self.assertFalse(reconcile(data)["accepted"])
        checks[ticket]["rollback"] = "API restores old shape"
        self.assertTrue(reconcile(data)["accepted"])
        data["members"][0]["criteria"]["rollout"] = "api_first"
        with self.assertRaisesRegex(ValueError, "contract"):
            reconcile(data)

    def test_semantic_contract_rejects_malformed_or_unknown_checks(self):
        for criteria in ({}, [], {"release": " "}, {"": "first"}):
            with self.assertRaises(ValueError):
                bound(criteria)
        data = bound({"rollout": "ui_first"})
        task = data["members"][0]["task"]
        for check in ("verified", {"wrong": "ok"}):
            data["checks"] = {task: check}
            with self.assertRaisesRegex(ValueError, "criteria"):
                reconcile(data)
        data["checks"] = {}
        data["reports"][0]["status"] = "BLOCKED"
        self.assertEqual(reconcile(data)["states"][task], "blocked")

    def test_progress_cannot_pass_as_a_final_receipt(self):
        data = bound()
        data["reports"][0]["status"] = "PROGRESS"
        with self.assertRaisesRegex(ValueError, "DONE or BLOCKED"):
            reconcile(data)

    def git(self, *args):
        subprocess.run(["git", "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
                        "-c", "commit.gpgsign=false", *args], check=True, capture_output=True)

    def repo(self):
        self.enterContext(chdir(self.enterContext(tempfile.TemporaryDirectory())))
        self.git("init")
        Path("src").write_text("first")
        self.git("add", "src")
        self.git("commit", "-m", "test: fixture")

    def test_incremental_recheck_index_dirty_untracked_deleted_links_and_head(self):
        self.repo()
        snap = roster["snapshot"]
        drift = roster["drift"]
        Path("src").write_text("local")
        Path("new name").write_text("private content")
        Path("link").symlink_to("src")
        before = snap()
        self.assertNotIn("private content", json.dumps(before))
        self.assertEqual(drift(before), {})
        self.git("add", "src")
        self.assertEqual(drift(before), {"recheck": ["src"]})
        staged = snap()
        Path("src").write_text("dirty")
        Path("new name").write_text("changed")
        self.assertEqual(drift(staged), {"recheck": ["new name", "src"]})
        Path("link").unlink()
        Path("src").unlink()
        self.assertEqual(drift(staged), {"recheck": ["link", "new name", "src"]})
        self.git("commit", "-m", "test: advance")
        self.assertEqual(drift(before), {"full_review": True})

    def test_changed_content_invalidates_checked_receipts_until_new_wave(self):
        self.repo()
        data = bound()
        for row in data["members"]:
            row.pop("contract")
        data["snapshot"] = roster["snapshot"]()
        data["review"] = "incremental"
        roster["validate"](data)
        data["checks"] = {r["task"]: "verified" for r in data["reports"]}
        self.assertTrue(reconcile(data)["accepted"])
        Path("src").write_text("different")
        result = reconcile(data)
        self.assertFalse(result["accepted"])
        self.assertEqual(set(result["states"].values()), {"stale"})
        self.assertEqual(result["recheck"], ["src"])
        data["snapshot"] = roster["snapshot"]()
        with self.assertRaisesRegex(ValueError, "contract"):
            reconcile(data)
