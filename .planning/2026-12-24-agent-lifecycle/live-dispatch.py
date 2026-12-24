"""One-shot live test fixture, restricted to the dedicated lead and session."""
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import time

sid = "session:01a2a706-0841-784d-a3c5-fcd1afdc73c1"
lead = "block:01a2a707-64bd-7ddb-9bc3-6fad8534b73a"
control = "block:01a2a706-0841-7e72-9d70-42cf5b6e06b6"
name = "lifecycle-test-e94d27"
root = Path(__file__).resolve().parents[2]
base = Path.home() / ".codex/skills/rex-collab/scripts"
bin_dir = Path.home() / "Library/Application Support/com.superlogical.rex/RexServer/Versions/Current/Rex Server.app/Contents/MacOS"
os.environ["PATH"] = f"{bin_dir}:{Path.home()}/.local/bin:" + os.environ["PATH"]


def rx(*args):
    return json.loads(subprocess.check_output(["rex", "--autostart=false", *args]))


def check(expected):
    who = rx("whoami", "--json")
    assert who["block_id"] == os.getenv("REX_BLOCK") == lead and who["endpoint"].startswith("unix://")
    view = rx("session", "inspect", sid, "--json")
    assert view["session_id"] == sid and view["label"] == name
    blocks = [b for w in view["windows"] for layer in w["layers"] for b in layer["blocks"]]
    assert len(blocks) == len(expected)
    assert {b["label"]: b["block_id"] for b in blocks} == expected


assert Path.cwd() == root
initial = {"existing": control, "test-lead": lead}
check(initial)
result = json.loads(subprocess.check_output([
    sys.executable, "-B", str(base / "create-team.py"), "--session", "current",
    "--member", "control", "existing", "claude", ".",
    "--member", "recovery", "survivor", "claude", ".", "--no-failover",
], timeout=25))
bid = result["blocks"]["survivor"]
assert result["session_id"] == sid and bid not in initial.values() and result["added"] == [bid]
assert result["reused"] == {"existing": control}
check(dict(initial, survivor=bid))
ready = json.loads(subprocess.check_output([
    sys.executable, "-B", str(base / "wait-team.py"), "--session", sid, "--ready", bid, "--timeout", "15"
]))["blocks"][bid]
assert ready["state"] == "check_input"
ticket = ready["task"]
bound = json.loads(subprocess.check_output([
    sys.executable, "-B", str(base / "release-team.py"), "bind", result["lifecycle"]["team"], "--task", bid, ticket
]))
assert bound == {bid: "bound"}
check(dict(initial, survivor=bid))
status = runpy.run_path(str(base / "failover.py"))
assert status["standby"](time.monotonic()+5, sid, bid)[0][0] == "claude-code"
prompt = (f"[{ticket}] You are the test worker in {name}. Do not run tools, read files, modify anything, "
          "delegate or contact others. Preserve layout. Compute 37+58. Reply only here using two lines. "
          f"Start with [{ticket} DONE] followed by a space and the result. Repeat the bracketed status alone on line two.")
subprocess.run(["rex", "--autostart=false", "send", "--submit", "-s", sid, "-b", bid, prompt], check=True)
print("Dispatched", ticket, bid, flush=True)

