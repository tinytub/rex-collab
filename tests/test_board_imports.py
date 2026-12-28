import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
FORBIDDEN = frozenset({"release-team.py", "failover.py", "wait-team.py"})

PROBE = """
import json
from pathlib import Path
import runpy
import sys
import time

ran = []
orig_run_path = runpy.run_path

def spy_run_path(path_name, *args, **kwargs):
    ran.append(Path(str(path_name)).name)
    return orig_run_path(path_name, *args, **kwargs)

runpy.run_path = spy_run_path
sys.path.insert(0, sys.argv[1])

import board
import board_data

tasks = board_data.load_tasks()
runs = board_data.load_runs()
endpoint = board_data._endpoint(time.monotonic() + 2)
modules = [
    Path(mod.__file__).name
    for mod in sys.modules.values()
    if getattr(mod, "__file__", None)
]
print(json.dumps({
    "tasks": tasks,
    "runs": runs,
    "endpoint": endpoint,
    "runpy": ran,
    "modules": modules,
}))
"""

FAKE_REX = """#!/bin/sh
args=" $* "
case "$args" in
  *" --autostart=false "*) ;;
  *) exit 1 ;;
esac
case "$args" in
  *" whoami "*) ;;
  *) exit 1 ;;
esac
case "$args" in
  *" --json "*) ;;
  *) exit 1 ;;
esac
printf '%s\\n' '{"endpoint":"unix:///tmp/fake-rex.sock"}'
"""


class BoardImportTests(unittest.TestCase):
    def test_import_empty_tasks_and_endpoint_skip_heavy_scripts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bindir = root / "bin"
            bindir.mkdir()
            rex = bindir / "rex"
            rex.write_text(FAKE_REX, encoding="utf-8")
            rex.chmod(0o755)

            env = {
                "PATH": f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}",
                "HOME": str(root / "home"),
                "XDG_STATE_HOME": str(root / "state"),
                "PYTHONDONTWRITEBYTECODE": "1",
            }
            proc = subprocess.run(
                [sys.executable, "-c", PROBE, str(SCRIPTS)],
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["tasks"], [])
        self.assertEqual(payload["runs"], {})
        self.assertEqual(payload["endpoint"], "unix:///tmp/fake-rex.sock")
        hit = sorted(FORBIDDEN & (set(payload["runpy"]) | set(payload["modules"])))
        self.assertEqual(hit, [], f"Unexpected heavy scripts executed: {hit}")
