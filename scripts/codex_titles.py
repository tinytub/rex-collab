"""Name newly dispatched Rex Codex threads and preview historical matches read-only."""

import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import sqlite3
import subprocess
import time
from uuid import UUID

TASK = r"[A-Za-z0-9_-]{1,64}"
MAX_PART = 40
FALLBACK_HEAD = "project"
FALLBACK_SUMMARY = "task"

_PATH = re.compile(r"[/\\~]|\.\.|^[A-Za-z]:|://")
_SECRET_PREFIX = re.compile(
    r"(?<![A-Za-z0-9])(?:sk-[A-Za-z0-9_-]{8,}|gh[pousr]_[A-Za-z0-9]{8,}"
    r"|github_pat_[A-Za-z0-9_]{8,}|AKIA[0-9A-Z]{12,}|xox[baprs]-[A-Za-z0-9-]{8,}"
    r"|-----BEGIN)")
_SECRET_WORD = re.compile(
    r"(?:password|passwd|secret|token|api[_-]?key|authorization|credential)\s*[:=]"
    r"|bearer\s+\S", re.IGNORECASE)


def _clean(value):
    """Return a bounded single display line, or None when a fallback is safer."""
    if not isinstance(value, str) or not value.isprintable():
        return None
    text = " ".join(value.split())
    if not text or len(text) > MAX_PART:
        return None
    if _PATH.search(text) or _SECRET_PREFIX.search(text) or _SECRET_WORD.search(text):
        return None
    return text


def _project_name(project):
    if not isinstance(project, str):
        return None
    return _clean(re.split(r"[\\/]", project.rstrip("/\\"))[-1])


def title_for(row, run):
    """Return '[Rex] project-or-run · summary' without leaking paths or credentials."""
    row = row if isinstance(row, dict) else {}
    run = run if isinstance(run, dict) else {}
    head = _clean(run.get("title")) or _project_name(row.get("project")) or FALLBACK_HEAD
    summary = _clean(row.get("scope")) or _clean(row.get("role"))
    if summary is None:
        ticket = row.get("task")
        summary = ticket if isinstance(ticket, str) and re.fullmatch(TASK, ticket) else FALLBACK_SUMMARY
    return f"[Rex] {head} · {summary}"


def matches(thread, row):
    """Check one recorded Codex thread against one registered ticket's dispatch digest."""
    if not isinstance(thread, dict) or not isinstance(row, dict):
        return False
    if row.get("cli") != "codex" or thread.get("originator") != "codex-tui":
        return False
    ticket, digest, cwd = row.get("task"), row.get("digest"), row.get("cwd")
    if not all(isinstance(value, str) and value for value in (ticket, digest, cwd)):
        return False
    if not re.fullmatch(TASK, ticket) or thread.get("cwd") != cwd:
        return False
    message = thread.get("first_user_message")
    prefix = f"[{ticket}]"
    if not isinstance(message, str) or not message.startswith(prefix):
        return False
    if len(message) > len(prefix) and not message[len(prefix)].isspace():
        return False
    try:
        actual = hashlib.sha256(message.encode("utf-8")).hexdigest()
    except UnicodeEncodeError:
        return False
    return actual == digest


def codex_db():
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    # The local index is evidence only. Title changes go through the Codex protocol.
    db = sqlite3.connect((home.resolve() / "state_5.sqlite").as_uri() + "?mode=ro", uri=True, timeout=1)
    db.row_factory = sqlite3.Row
    return db


def set_name(thread, name):
    deadline = time.monotonic() + 10
    with subprocess.Popen(["codex", "app-server", "--stdio"], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0) as server:
        def request(method, params, number):
            message = dict(method=method, params=params)
            if number:
                message["id"] = number
            server.stdin.write((json.dumps(message) + "\n").encode())
            if not number:
                return
            with selectors.DefaultSelector() as selector:
                selector.register(server.stdout, selectors.EVENT_READ)
                while selector.select(deadline - time.monotonic()):
                    line = server.stdout.readline()
                    if not line:
                        break
                    reply = json.loads(line)
                    if reply.get("id") == number:
                        if "error" in reply or "result" not in reply:
                            raise RuntimeError("Codex rejected " + method)
                        return
            raise TimeoutError("Codex title request timed out")

        try:
            request("initialize", dict(clientInfo=dict(name="rex_collab", version="1")), 1)
            request("initialized", {}, None)
            request("thread/name/set", dict(threadId=thread, name=name), 2)
        finally:
            server.stdin.close()
            try:
                server.wait(timeout=1)
            except subprocess.TimeoutExpired:
                server.terminate()


def find_thread(row, started, *, wait):
    if not started <= row["created"] <= started + 86400:
        return {"status": "expired"}
    # Rex resume records can lag dispatch by a minute. Match the exact submitted
    # prompt in the new launch interval, never the newest thread in the directory.
    try:
        db = codex_db()
        try:
            for attempt in range(13):
                rows = db.execute("SELECT id, originator, cwd, first_user_message, name, archived "
                                  "FROM threads WHERE created_at BETWEEN ? AND ? AND cwd = ?",
                                  (started, row["created"] + 2, row["cwd"]))
                candidates = [item for item in rows if matches(dict(item), row)]
                if candidates or not wait or attempt == 12:
                    break
                time.sleep(0.25)
        finally:
            db.close()
    except sqlite3.Error:
        return {"status": "index_unavailable"}
    if not candidates:
        return {"status": "pending"}
    if len(candidates) != 1 or candidates[0]["archived"]:
        return {"status": "unverified"}
    item = candidates[0]
    return {"status": "matched", "thread": str(UUID(item["id"])), "name": item["name"]}


def name_thread(row, run, match):
    tid = match["thread"]
    name = title_for(row, run)
    if match["name"] and match["name"] != name:
        return {"status": "preserved", "thread": tid}
    if match["name"] == name:
        return {"status": "named", "thread": tid, "name": name}
    try:
        set_name(tid, name)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        return {"status": "rename_failed", "thread": tid, "name": name, "reason": type(error).__name__}
    return {"status": "named", "thread": tid, "name": name}
