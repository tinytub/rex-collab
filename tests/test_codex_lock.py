import os
from pathlib import Path
import select
import shutil
from subprocess import CompletedProcess, TimeoutExpired, PIPE, Popen
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import codex_lock

CID = "00000000-0000-0000-0000-000000000012"
DESKTOP_CHATGPT = ("/Applications/ChatGPT.app/Contents/Resources/codex-cli/"
                   "CodexCLI.app/Contents/MacOS/codex")
DESKTOP_CODEX = "/Applications/Codex.app/Contents/MacOS/codex"
DESKTOP_ARGS = f"{DESKTOP_CHATGPT} -c features.code_mode_host=true app-server --analytics-default-enabled"


def ok(stdout=""):
    return CompletedProcess([], 0, stdout, "")


def failed(code=1, stdout="", stderr=""):
    return CompletedProcess([], code, stdout, stderr)


class OperationLockTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(TemporaryDirectory()))
        self.root = self.tmp / "state"
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.enterContext(patch.dict(os.environ, CODEX_HOME=str(self.home)))

    def test_resolved_home_and_uuid_scope(self):
        alias = self.tmp / "alias"
        alias.symlink_to(self.home, target_is_directory=True)
        key = codex_lock.operation_key(CID)
        with patch.dict(os.environ, CODEX_HOME=str(alias)):
            self.assertEqual(key, codex_lock.operation_key(CID))
        with patch.dict(os.environ, CODEX_HOME=str(self.tmp / "other")):
            self.assertNotEqual(key, codex_lock.operation_key(CID))
        self.assertNotEqual(key, codex_lock.operation_key(CID[:-1] + "3"))
        with self.assertRaises(ValueError), codex_lock.operation_lock(self.root, "../bad"):
            self.fail("Invalid UUID entered critical section")

    def test_cross_process_restore_waits_for_archive_and_unlocks_after_error(self):
        probe = """
import sys
from pathlib import Path
from scripts import codex_lock
original = codex_lock.fcntl.flock
def observe(fd, flags):
    if flags == codex_lock.fcntl.LOCK_EX:
        print("attempt", flush=True)
    return original(fd, flags)
codex_lock.fcntl.flock = observe
with codex_lock.operation_lock(Path(sys.argv[1]), sys.argv[2], restore_endpoint="unix:///b"):
    print("acquired", flush=True)
"""
        with self.assertRaisesRegex(RuntimeError, "abort"):
            with codex_lock.operation_lock(self.root, CID):
                proc = Popen([sys.executable, "-B", "-c", probe, str(self.root), CID],
                             cwd=Path(__file__).resolve().parents[1], stdout=PIPE, text=True)
                self.addCleanup(proc.stdout.close)
                self.addCleanup(proc.wait, timeout=5)
                self.assertTrue(select.select([proc.stdout], [], [], 5)[0])
                self.assertEqual(proc.stdout.readline().strip(), "attempt")
                self.assertRaises(TimeoutExpired, proc.wait, timeout=0.15)
                raise RuntimeError("abort")
        self.assertEqual(proc.wait(timeout=5), 0)
        self.assertEqual(proc.stdout.read().strip(), "acquired")
        lock, = self.root.glob("operation-*.lock")
        self.assertEqual(lock.stat().st_mode & 0o777, 0o600)
        self.assertFalse((self.home / "thread-writer-locks").exists())

    def test_unsafe_root_and_symlink_lock_rejected(self):
        self.root.mkdir()
        self.root.chmod(0o755)
        with self.assertRaises(ValueError), codex_lock.operation_lock(self.root, CID):
            self.fail("Public root accepted")
        self.root.chmod(0o700)
        lock = self.root / f"operation-{codex_lock.operation_key(CID)}.lock"
        lock.symlink_to(self.tmp / "target")
        with self.assertRaises(OSError), codex_lock.operation_lock(self.root, CID):
            self.fail("Symlink followed")


class WriterOwnerTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, CODEX_HOME=str(self.home)))
        self.enterContext(patch.object(codex_lock.platform, "system", return_value="Darwin"))
        self.lock = self.home / "thread-writer-locks" / f"{CID}.lock"
        self.lock.parent.mkdir()

    def run_owner(self, *responses):
        with patch.object(codex_lock.subprocess, "run", side_effect=responses) as run:
            return codex_lock.writer_owner(CID), run

    def test_invalid_ids_fail_closed_without_running_commands(self):
        for value in (None, "", "not-a-uuid", "00000000-0000-0000-0000-00000000000A",
                      f"{CID}.lock", f"../{CID}"):
            with patch.object(codex_lock.subprocess, "run") as run:
                self.assertEqual(codex_lock.writer_owner(value), "unknown")
            run.assert_not_called()

    def test_non_macos_fails_closed(self):
        with patch.object(codex_lock.platform, "system", return_value="Linux"):
            with patch.object(codex_lock.subprocess, "run") as run:
                self.assertEqual(codex_lock.writer_owner(CID), "unknown")
        run.assert_not_called()

    def test_missing_lock_file_is_free_without_lsof(self):
        with patch.object(codex_lock.subprocess, "run") as run:
            self.assertEqual(codex_lock.writer_owner(CID), "free")
        run.assert_not_called()

    def test_existing_lock_file_without_holder_is_free(self):
        self.lock.touch()
        owner, run = self.run_owner(failed(1))
        self.assertEqual(owner, "free")
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args.args[0][:4], ["lsof", "-nP", "-Fp", "--"])
        self.assertEqual(run.call_args.kwargs["timeout"], codex_lock.TIMEOUT)

    def test_desktop_app_server_is_desktop(self):
        self.lock.touch()
        owner, run = self.run_owner(ok("p4242\nf9\n"), ok(DESKTOP_CHATGPT + "\n"),
                                    ok(DESKTOP_ARGS + "\n"))
        self.assertEqual(owner, "desktop")
        self.assertEqual(run.call_count, 3)

    def test_codex_app_server_is_desktop(self):
        self.lock.touch()
        owner, run = self.run_owner(ok("p7\n"), ok(DESKTOP_CODEX + "\n"),
                                    ok(f"{DESKTOP_CODEX} app-server --stdio\n"))
        self.assertEqual(owner, "desktop")

    def test_desktop_without_app_server_arg_is_other(self):
        self.lock.touch()
        owner, _ = self.run_owner(ok("p7\n"), ok(DESKTOP_CHATGPT + "\n"),
                                  ok(f"{DESKTOP_CHATGPT} exec --json\n"))
        self.assertEqual(owner, "other")

    def test_non_desktop_app_server_process_is_other(self):
        self.lock.touch()
        owner, _ = self.run_owner(ok("p7\n"), ok("/opt/homebrew/bin/codex\n"),
                                  ok("/opt/homebrew/bin/codex app-server --stdio\n"))
        self.assertEqual(owner, "other")

    def test_managed_daemon_requires_package_and_flag(self):
        self.lock.touch()
        exe = self.home / "packages/app-server-daemon/releases/0.180.0-arm64/bin/codex"
        for path, flags, expected in [(exe, "app-server --listen unix:// --managed-daemon", "daemon"),
                                      (exe, "app-server --stdio", "other"),
                                      (exe, "resume --managed-daemon", "other"),
                                      ("/tmp/codex", "app-server --managed-daemon", "other")]:
            owner, _ = self.run_owner(ok("p42\n"), ok(str(path)), ok(f"{path} {flags}"))
            self.assertEqual(owner, expected)

    def test_other_process_is_other(self):
        self.lock.touch()
        owner, _ = self.run_owner(ok("p7\n"), ok("/opt/homebrew/bin/codex\n"),
                                  ok("/opt/homebrew/bin/codex resume " + CID + "\n"))
        self.assertEqual(owner, "other")

    def test_ambiguous_or_failed_queries_fail_closed(self):
        self.lock.touch()
        cases = [
            [failed(1, stderr="lsof: status error")],
            [failed(2)],
            [ok("p7\np8\n")],
            [ok("garbage\n")],
            [ok("p7\n"), failed(1)],
            [ok("p7\n"), ok(""), ok("")],
            [ok("p7\n"), ok(DESKTOP_CHATGPT + "\n"), failed(1)],
            [ok("p7\n"), failed(1)],
            [TimeoutExpired("lsof", codex_lock.TIMEOUT)],
            [ok("p7\n"), TimeoutExpired("ps", codex_lock.TIMEOUT)],
            [OSError("missing binary")],
            [ok("")],
            [ok("p0\n")],
        ]
        for responses in cases:
            with self.subTest(responses=responses):
                owner, _ = self.run_owner(*responses)
                self.assertEqual(owner, "unknown")

    def test_unheld_real_lock_file_is_free(self):
        if shutil.which("lsof") is None:
            self.skipTest("lsof unavailable")
        self.lock.touch()
        self.assertEqual(codex_lock.writer_owner(CID), "free")


if __name__ == "__main__":
    unittest.main()
