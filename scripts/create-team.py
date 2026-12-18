"""Create a Rex team or add missing roles without dispatching prompts."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from uuid import uuid4


def layout(blocks, direction="horizontal"):
    if len(blocks) == 1:
        return blocks[0]
    return {"split": {
        "direction": direction,
        "before": blocks[0],
        "after": layout(blocks[1:], "vertical"),
    }}


def member_groups(members):
    windows = {}
    roles = set()
    for window, role, agent, directory in members:
        for label in (window, role):
            validate_label(label)
        if role in roles:
            raise ValueError(f"Duplicate role: {role}")
        roles.add(role)
        if agent not in ("agy", "claude", "codex"):
            raise ValueError(f"Unsupported agent: {agent}")
        executable = shutil.which(agent)
        if not executable:
            raise ValueError(f"Missing executable: {agent}")
        if not directory:
            raise ValueError("Missing working directory")
        cwd = Path(directory).expanduser().resolve(strict=True)
        if not cwd.is_dir() or not os.access(cwd, os.X_OK):
            raise ValueError(f"Inaccessible working directory: {cwd}")
        windows.setdefault(window, []).append({"block": {
            "label": role,
            "flavor": "com.superlogical.terminal.shell",
            "options": {"command": [os.path.abspath(executable)], "cwd": str(cwd)},
        }})
    return windows


def validate_label(label):
    if not label.strip() or len(label.encode()) > 128 or not label.isprintable():
        raise ValueError(f"Invalid label: {label!r}")


def team_spec(name, groups):
    validate_label(name)
    if "@here" in groups:
        raise ValueError("@here requires an existing anchor block")
    return {
        "label": name,
        "idempotency_key": str(uuid4()),
        "initial_windows": [
            {"window_label": window, "layout": layout(blocks)}
            for window, blocks in groups.items()
        ],
    }


def rex(*args, payload=None):
    result = subprocess.run(
        ["rex", "--autostart=false", *args], check=True, text=True,
        input=json.dumps(payload) if payload else None, stdout=subprocess.PIPE,
    )
    return json.loads(result.stdout)


def inspect(target):
    view = rex("session", "inspect", target, "--json")
    if target != view["session_id"] and target not in block_ids(view):
        raise ValueError(f"Target must be a full session or block ID: {target}")
    return view


def block_ids(view):
    return {block["block_id"]: (window, block["label"])
            for window in view["windows"] for layer in window["layers"]
            for block in layer["blocks"]}


def check_existing(sid, bid, spec):
    proc = rex("block", "call", "-s", sid, "-b", bid, "process")["foreground"]
    options = spec["options"]
    exe = options["command"][0]
    if not proc or proc.get("cwd") != options["cwd"]:
        raise ValueError(f"Inactive role or wrong directory: {bid}")
    if proc.get("path") == os.path.realpath(exe) or proc.get("name") == Path(exe).name:
        return
    status = rex("block", "call", "-s", sid, "-b", bid, "program_status")
    app = {"agy": "antigravity", "claude": "claude-code", "codex": "codex"}[Path(exe).name]
    if not any(r.get("app") == app and r.get("owner", {}).get("pid") == proc["pid"]
               for r in status.get("records") or []):
        raise ValueError(f"Expected {app} in {bid}, found {proc.get('name')}")


def extend(view, anchor, groups):
    sid = view["session_id"]
    current = block_ids(view)
    reused = {}
    changes = []
    for label, nodes in groups.items():
        if label == "@here":
            if anchor not in current:
                raise ValueError("@here requires a verified caller block ID")
            window = current[anchor][0]
        else:
            matches = [w for w in view["windows"] if w["label"] == label]
            if len(matches) > 1:
                raise ValueError(f"Ambiguous window: {label}")
            window = matches[0] if matches else None

        missing = []
        for node in nodes:
            role = node["block"]["label"]
            found = [bid for bid, (_, name) in current.items() if name == role]
            if not found:
                missing.append(node)
                continue
            bid = found[0]
            if len(found) != 1 or bid == anchor or current[bid][0] != window:
                raise ValueError(f"Conflicting role: {role}. Inspect before reuse.")
            check_existing(sid, bid, node["block"])
            reused[role] = bid
        if not missing:
            continue
        if window is None:
            changes.append(("session.new_window", {"window_label": label, "layout": layout(missing)}))
            continue

        panes = [b["block_id"] for layer in window["layers"] if layer["kind"] == "tiled"
                 for b in layer["blocks"]]
        if not panes or (label == "@here" and anchor not in panes):
            raise ValueError(f"No tiled pane in {label}")
        # Keep the coordinator on the left when adding a second worker.
        split_at = anchor if label == "@here" else panes[0]
        direction = "horizontal"
        if len(panes) > 1:
            split_at = next(bid for bid in reversed(panes) if bid != anchor)
            direction = "vertical"
        changes.append(("session.new_split", {
            "anchor_id": split_at, "direction": direction, "side": "after",
            "layout": layout(missing, "vertical"),
        }))

    # Validate all existing roles before the first mutation.
    added = []
    for method, payload in changes:
        payload.update(focus=False, idempotency_key=str(uuid4()))
        result = rex("api", "call", "-s", sid, method, "-", payload=payload)
        added.extend(result["block_ids"])
    return reused, added


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("name", nargs="?", help="new session name")
    target.add_argument("--session", help="current, full block ID or full session ID")
    parser.add_argument("--member", nargs=4, action="append", required=True,
                        metavar=("WINDOW", "ROLE", "AGENT", "DIR"))
    parser.add_argument("--preview", action="store_true", help="preview a new team offline")
    args = parser.parse_args()
    start = time.monotonic()
    groups = member_groups(args.member)
    if args.preview:
        if args.session:
            parser.error("--preview is offline and requires a new session name")
        return team_spec(args.name, groups)
    identity = rex("whoami", "--json")
    if not identity["endpoint"].startswith("unix://"):
        raise ValueError("Use a local Rex server for local agent paths")
    if args.session:
        target = args.session
        if target == "current":
            target = identity.get("block_id")
            if not target or target != os.getenv("REX_BLOCK"):
                raise ValueError("Cannot verify current Rex pane. Supply a full ID.")
        before = inspect(target)
        sid = before["session_id"]
        name = before["label"]
        reused, added = extend(before, target, groups)
    else:
        name = args.name
        spec = team_spec(name, groups)
        for session in rex("ls", "--json")["sessions"] or []:
            if session["label"] == name:
                raise ValueError(f"Session exists: {session['session_id']}. Inspect before reuse.")
        result = rex("api", "call", "session.create", "-", payload=spec)
        sid = result["session_id"]
        reused = {}
        added = [bid for window in result["initial_windows"] for bid in window["block_ids"]]

    view = inspect(sid)
    blocks = block_ids(view)
    expected = {role for _, role, _, _ in args.member}
    actual = {bid: label for bid, (_, label) in blocks.items() if label in expected}
    chosen = {label: bid for bid, label in actual.items()}
    if (view["label"] != name or set(chosen) != expected or len(actual) != len(expected)
            or set(actual) != set(added) | set(reused.values())):
        raise ValueError(f"Team changed in {sid}. Inspect before dispatch.")
    return {"session_id": sid, "blocks": chosen, "added": added, "reused": reused,
            "setup_ms": round((time.monotonic() - start) * 1000)}


if __name__ == "__main__":
    try:
        print(json.dumps(main(), ensure_ascii=False, indent=2))
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as error:
        sys.exit(f"Team setup failed: {error}")
