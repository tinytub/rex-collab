import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from scripts import codex_retry

CID = "0194f3e0-1234-7000-8000-000000000042"
PID = 4242


def _locked_screen(*, scrollback="previous output\n", trailing="\n\n"):
    return (
        f"{scrollback}"
        f"{codex_retry.LOCKED_TITLE} ({codex_retry.LOCKED_RETRY_HINT})\n"
        f"{codex_retry.LOCKED_DETAIL}\n"
        f"{codex_retry.LOCKED_FOOTER_BAR}"
        f"{trailing}"
    )


def _ps_result(stdout=f"codex resume {CID}\n", returncode=0):
    return SimpleNamespace(returncode=returncode, stdout=stdout)


class RetryPromptPositiveTests(unittest.TestCase):
    def test_bare_codex_resume_and_locked_footer(self):
        with patch.object(codex_retry.subprocess, "run", return_value=_ps_result()) as run_ps:
            ok = codex_retry.retry_prompt(PID, CID, _locked_screen())
        self.assertIs(ok, True)
        run_ps.assert_called_once_with(
            ["/bin/ps", "-ww", "-p", str(PID), "-o", "command="],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=codex_retry.PS_TIMEOUT,
        )

    def test_absolute_codex_path_and_boxed_ansi_footer(self):
        screen = (
            "scrollback line\r\n"
            "\x1b[33m╭──────────────────────────────────────────────────────────────────────╮\x1b[0m\r\n"
            f"\x1b[1m│ {codex_retry.LOCKED_TITLE} · {codex_retry.LOCKED_RETRY_HINT} │\x1b[0m\r\n"
            f"\x1b[2m│ {codex_retry.LOCKED_DETAIL} │\x1b[0m\r\n"
            "│                                                                      │\r\n"
            f"\x1b[90m│ {codex_retry.LOCKED_FOOTER_BAR} │\x1b[0m\r\n"
            "   \r\n"
        )
        with patch.object(codex_retry.subprocess, "run", return_value=_ps_result(f"/opt/homebrew/bin/codex resume {CID}\r\n")):
            self.assertIs(codex_retry.retry_prompt(PID, CID, screen), True)

    def test_single_no_daemon_flag_in_launch_or_report_order(self):
        for args in (f"--no-daemon resume {CID}", f"resume {CID} --no-daemon"):
            with patch.object(codex_retry.subprocess, "run", return_value=_ps_result(f"/bin/codex {args}")):
                self.assertTrue(codex_retry.retry_prompt(PID, CID, _locked_screen()))

    def test_stacked_four_line_footer(self):
        screen = "\n".join([
            "older log",
            codex_retry.LOCKED_TITLE,
            f"  {codex_retry.LOCKED_RETRY_HINT}",
            codex_retry.LOCKED_DETAIL,
            "────────────────────────────────────────",
            codex_retry.LOCKED_FOOTER_BAR,
        ])
        with patch.object(codex_retry.subprocess, "run", return_value=_ps_result()):
            self.assertIs(codex_retry.retry_prompt(PID, CID, screen), True)


class RetryPromptProcessTests(unittest.TestCase):
    def test_rejects_mismatched_or_malformed_ps_commands(self):
        bad_outputs = [
            f"codex-wrapper resume {CID}\n",
            f"mycodex resume {CID}\n",
            f"/opt/homebrew/bin/codex/ resume {CID}\n",
            f"(codex) resume {CID}\n",
            f"/usr/bin/env codex resume {CID}\n",
            f"node /opt/homebrew/bin/codex resume {CID}\n",
            f"codex --resume {CID}\n",
            f"codex exec {CID}\n",
            "codex resume 0194f3e0-1234-7000-8000-000000000099\n",
            f"codex resume {CID} --model o3\n",
            f"codex --no-daemon resume {CID} --no-daemon\n",
            f"codex --no-daemon resume {CID} --remote unix://\n",
            f"codex resume --no-daemon {CID}\n",
            f" codex resume {CID}\n",
            f"codex resume {CID} \n",
            f"codex  resume {CID}\n",
            f"codex\tresume\t{CID}\n",
            f"codex resume {CID}\nextra\n",
            "",
            "\n",
            f"codex resume {CID} " + ("x" * codex_retry.MAX_PS_OUTPUT),
        ]
        for stdout in bad_outputs:
            with self.subTest(stdout=stdout[:40]):
                with patch.object(codex_retry.subprocess, "run", return_value=_ps_result(stdout=stdout)):
                    self.assertIs(codex_retry.retry_prompt(PID, CID, _locked_screen()), False)

    def test_rejects_nonzero_ps_and_subprocess_errors(self):
        with patch.object(codex_retry.subprocess, "run", return_value=_ps_result(returncode=1)):
            self.assertIs(codex_retry.retry_prompt(PID, CID, _locked_screen()), False)

        errors = [
            subprocess.TimeoutExpired(cmd=[codex_retry.PS_BIN], timeout=codex_retry.PS_TIMEOUT),
            PermissionError("operation not permitted"),
            FileNotFoundError("no such file"),
            UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid"),
            ValueError("bad argument"),
        ]
        for exc in errors:
            with self.subTest(exc=type(exc).__name__):
                with patch.object(codex_retry.subprocess, "run", side_effect=exc):
                    self.assertIs(codex_retry.retry_prompt(PID, CID, _locked_screen()), False)


class RetryPromptScreenTests(unittest.TestCase):
    def test_rejects_scrollback_and_footer_mismatches(self):
        bad_screens = [
            _locked_screen() + "\n› continue here\n? for shortcuts\n",
            _locked_screen() + "\n$ \n",
            (
                f"{codex_retry.LOCKED_TITLE} ({codex_retry.LOCKED_RETRY_HINT})\n"
                f"{codex_retry.LOCKED_DETAIL}\n"
                + ("│ │\n" * codex_retry.MAX_HEADER_LINES)
                + codex_retry.LOCKED_FOOTER_BAR
            ),
            (
                f"{codex_retry.LOCKED_TITLE} ({codex_retry.LOCKED_RETRY_HINT})\n"
                f"{codex_retry.LOCKED_DETAIL}\n"
                "› unrelated prompt\n"
                f"{codex_retry.LOCKED_FOOTER_BAR}"
            ),
            (
                f"{codex_retry.LOCKED_TITLE} ({codex_retry.LOCKED_RETRY_HINT})\n"
                f"{codex_retry.LOCKED_DETAIL}\n"
                f"assistant: {codex_retry.LOCKED_FOOTER_BAR}"
            ),
            (
                f"{codex_retry.LOCKED_TITLE} ({codex_retry.LOCKED_RETRY_HINT})\n"
                f"{codex_retry.LOCKED_DETAIL}\n"
                f"{codex_retry.LOCKED_FOOTER_BAR} extra"
            ),
            f"{codex_retry.LOCKED_RETRY_HINT}\n{codex_retry.LOCKED_DETAIL}\n{codex_retry.LOCKED_FOOTER_BAR}",
            f"{codex_retry.LOCKED_TITLE}\n{codex_retry.LOCKED_DETAIL}\n{codex_retry.LOCKED_FOOTER_BAR}",
            f"{codex_retry.LOCKED_TITLE} ({codex_retry.LOCKED_RETRY_HINT})\n{codex_retry.LOCKED_FOOTER_BAR}",
            f"{codex_retry.LOCKED_TITLE} ({codex_retry.LOCKED_RETRY_HINT})\n{codex_retry.LOCKED_DETAIL}",
            (
                f"{codex_retry.LOCKED_TITLE} ({codex_retry.LOCKED_RETRY_HINT})\n"
                "Close it there and press r to continue here.\n"
                f"{codex_retry.LOCKED_FOOTER_BAR}"
            ),
            (
                f"{codex_retry.LOCKED_TITLE} ({codex_retry.LOCKED_RETRY_HINT})\n"
                f"{codex_retry.LOCKED_DETAIL}\n"
                "r retry f fork ←/esc command center ⌃c/q exit ⌃t transcript"
            ),
            (
                f"{codex_retry.LOCKED_TITLE} (error to retry)\n"
                f"{codex_retry.LOCKED_DETAIL}\n"
                f"{codex_retry.LOCKED_FOOTER_BAR}"
            ),
        ]
        for screen in bad_screens:
            with self.subTest(screen=screen.splitlines()[-1]):
                with patch.object(codex_retry.subprocess, "run", return_value=_ps_result()) as run_ps:
                    self.assertIs(codex_retry.retry_prompt(PID, CID, screen), False)
                    run_ps.assert_not_called()


class RetryPromptInputValidationTests(unittest.TestCase):
    def test_invalid_inputs_fail_closed_without_spawning_ps(self):
        for bad_pid in (0, -1, True, False, "4242", 4242.0, None):
            with self.subTest(pid=bad_pid):
                with patch.object(codex_retry.subprocess, "run") as run_ps:
                    self.assertIs(codex_retry.retry_prompt(bad_pid, CID, _locked_screen()), False)
                    run_ps.assert_not_called()

        for bad_cid in ("", None, 123, "bad cid", "cid\n", "-flag", "cid\x00"):
            with self.subTest(cid=bad_cid):
                with patch.object(codex_retry.subprocess, "run") as run_ps:
                    self.assertIs(codex_retry.retry_prompt(PID, bad_cid, _locked_screen()), False)
                    run_ps.assert_not_called()

        for bad_screen in ("", "   \n  ", None, b"bytes", 123):
            with self.subTest(screen=bad_screen):
                with patch.object(codex_retry.subprocess, "run") as run_ps:
                    self.assertIs(codex_retry.retry_prompt(PID, CID, bad_screen), False)
                    run_ps.assert_not_called()


if __name__ == "__main__":
    unittest.main()
