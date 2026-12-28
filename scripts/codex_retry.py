"""Verify pane process identity and locked retry footer before retrying Codex."""

import posixpath
import re
import subprocess

PS_BIN = "/bin/ps"
PS_TIMEOUT = 2.0
MAX_PS_OUTPUT = 65536
MAX_HEADER_LINES = 7

LOCKED_TITLE = "This conversation is open in another app"
LOCKED_RETRY_HINT = "r to retry"
LOCKED_DETAIL = "Close it there and press R to continue here."
LOCKED_FOOTER_BAR = "r retry   f fork   ←/esc command center   ⌃c/q exit   ⌃t transcript"

_SGR_RE = re.compile(r"\x1b\[[0-9;]*m")
_RETRY_HINT_RE = re.compile(r"(?<![A-Za-z0-9])r to retry(?![A-Za-z0-9])")
_DECORATION_RE = re.compile(r"^[\s│┃┆┇┊┋─━═┄┅┈┉╭╮╰╯┌┐└┘├┤┬┴┼\-=_]*$")


def _valid_pid(pid):
    return type(pid) is int and pid > 0


def _valid_cid(cid):
    return (
        isinstance(cid, str)
        and bool(cid)
        and cid.isprintable()
        and not any(ch.isspace() for ch in cid)
        and not cid.startswith("-")
    )


def _unwrap_footer_line(line):
    return _SGR_RE.sub("", line).strip().strip("│┃").strip()


def _last_match_index(lines, predicate):
    for idx in range(len(lines) - 1, -1, -1):
        if predicate(lines[idx]):
            return idx
    return None


def _matches_locked_footer(screen):
    if not isinstance(screen, str) or not screen:
        return False
    lines = [line.rstrip("\r") for line in screen.split("\n")]
    while lines and _SGR_RE.sub("", lines[-1]).strip() == "":
        lines.pop()
    if not lines or _unwrap_footer_line(lines[-1]) != LOCKED_FOOTER_BAR:
        return False

    header = [_SGR_RE.sub("", line) for line in lines[max(0, len(lines) - 1 - MAX_HEADER_LINES):-1]]
    title_idx = _last_match_index(header, lambda line: LOCKED_TITLE in line)
    retry_idx = _last_match_index(header, lambda line: _RETRY_HINT_RE.search(line) is not None)
    detail_idx = _last_match_index(header, lambda line: LOCKED_DETAIL in line)
    if title_idx is None or retry_idx is None or detail_idx is None:
        return False

    start = min(title_idx, retry_idx, detail_idx)
    matched = {title_idx, retry_idx, detail_idx}
    for idx in range(start, len(header)):
        if idx not in matched and not _DECORATION_RE.match(header[idx]):
            return False
    return True


def _matches_ps_command(pid, cid):
    try:
        result = subprocess.run(
            [PS_BIN, "-ww", "-p", str(pid), "-o", "command="],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=PS_TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError, UnicodeError, ValueError):
        return False

    stdout = result.stdout
    if result.returncode != 0 or not isinstance(stdout, str) or len(stdout) > MAX_PS_OUTPUT:
        return False

    if stdout.endswith("\r\n"):
        raw = stdout[:-2]
    elif stdout.endswith("\n"):
        raw = stdout[:-1]
    else:
        raw = stdout
    if not raw or "\n" in raw or "\r" in raw:
        return False

    exe, _, args = raw.partition(" ")
    if not exe.isprintable() or any(ch.isspace() for ch in exe):
        return False
    # ps preserves the launch order, while Rex reports --no-daemon last.
    resume = f"resume {cid}"
    return posixpath.basename(exe) == "codex" and args in (
        resume, f"--no-daemon {resume}", f"{resume} --no-daemon",
    )


def retry_prompt(pid, cid, screen):
    """Return True only when the live ps command and terminal footer confirm locked Codex retry UI."""
    if not _valid_pid(pid) or not _valid_cid(cid):
        return False
    if not _matches_locked_footer(screen):
        return False
    return _matches_ps_command(pid, cid)
