"""Set up Rex members, or explicitly start a pair of independent Git reviews."""

import argparse
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import sys
import time
from uuid import uuid4


APP_NAMES = {"agy": "antigravity", "claude": "claude-code", "codex": "codex"}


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


def prepare_review(view, anchor, groups, base, language):
    """Attach fixed startup arguments only to new CLIs beside a lone AGY."""
    if set(block_ids(view)) != {anchor}:
        raise ValueError("Review requires a solo session. Inspect existing members before reuse.")
    proc = rex("block", "call", "-s", view["session_id"], "-b", anchor, "process")["foreground"]
    if not proc or proc.get("name") != "agy" or proc.get("cwd") != os.getcwd():
        raise ValueError("Expected AGY in the current project directory")
    commit = subprocess.check_output(
        ["git", "rev-parse", "--verify", "--end-of-options", base + "^{commit}"], text=True
    ).strip()
    if not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", commit):
        raise ValueError("Expected one Git commit")

    # Rex can retain argv. Never interpolate user text, ref names or session labels.
    tasks = {}
    for node in groups["@here"]:
        block = node["block"]
        task = "R" + uuid4().hex[:8]
        tasks[block["label"]] = task
        block["options"]["command"].append(
            f"[{task}] You are a reviewer. Preserve this session name and layout. "
            f"Independently review git diff {commit} -- in this repository, read-only. "
            "Do not write, run tests, approve prompts, delegate, contact others or use Rex. "
            "The coordinator runs tests. Report only in this pane in two lines, "
            f"in {language}, without names or local paths. Start with [{task} DONE] and verdict, "
            f"then evidence. If blocked start with [{task} BLOCKED] and reason."
        )
    return {"base": commit, "tasks": tasks}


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


def blocks_in(view):
    for window in view["windows"]:
        for layer in window["layers"]:
            for block in layer["blocks"]:
                yield window, block


def block_ids(view):
    return {block["block_id"]: (window, block["label"]) for window, block in blocks_in(view)}


def matches_agent(sid, bid, proc, candidates):
    for exe in candidates:
        if proc.get("path") == os.path.realpath(exe) or proc.get("name") == Path(exe).name:
            return True
    apps = {APP_NAMES[Path(exe).name] for exe in candidates}
    status = rex("block", "call", "-s", sid, "-b", bid, "program_status")
    return any(r.get("app") in apps and r.get("owner", {}).get("pid") == proc["pid"]
               for r in status.get("records") or [])


def check_existing(sid, bid, spec):
    proc = rex("block", "call", "-s", sid, "-b", bid, "process")["foreground"]
    options = spec["options"]
    exe = options["command"][0]
    if not proc or proc.get("cwd") != options["cwd"]:
        raise ValueError(f"Inactive role or wrong directory: {bid}")
    if not matches_agent(sid, bid, proc, [exe]):
        raise ValueError(f"Expected {APP_NAMES[Path(exe).name]} in {bid}, found {proc.get('name')}")


def check_unmatched(view, excluded, missing):
    """Catch peers that would otherwise be missed without a manual pane inventory."""
    sid = view["session_id"]
    for _, block in blocks_in(view):
        bid = block["block_id"]
        if bid in excluded or block.get("flavor") not in (None, "com.superlogical.terminal.shell"):
            continue
        proc = rex("block", "call", "-s", sid, "-b", bid, "process")["foreground"]
        candidates = [options["command"][0] for options in missing
                      if proc and proc.get("cwd") == options["cwd"]]
        if candidates and matches_agent(sid, bid, proc, candidates):
            raise ValueError(f"Possible existing member in {bid}. Inspect before reuse.")


def extend(view, anchor, groups, *, preflight=False):
    sid = view["session_id"]
    current = block_ids(view)
    reused = {}
    changes = []
    missing_specs = []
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
                missing_specs.append(node["block"]["options"])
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

    # Validate all existing roles and unmatched panes before the first mutation.
    if preflight and missing_specs:
        check_unmatched(view, {anchor, *reused.values()}, missing_specs)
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
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--member", nargs=4, action="append",
                      metavar=("WINDOW", "ROLE", "AGENT", "DIR"))
    mode.add_argument("--review-base", metavar="REF",
                      help="start new Claude Code and Codex reviewers from a solo AGY pane")
    parser.add_argument("--review-language", choices=["en", "zh"])
    parser.add_argument("--preview", action="store_true", help="preview a new team offline")
    parser.add_argument("--wait-ready", type=int, metavar="SECONDS",
                        help="wait up to SECONDS for members to be ready for input")
    args = parser.parse_args()
    if args.review_base is not None:
        if not args.review_base.strip() or args.session != "current" or args.preview or args.wait_ready is not None:
            parser.error("--review-base requires a ref and --session current without --preview or --wait-ready")
        args.member = [("@here", agent + "-reviewer", agent, ".") for agent in ("claude", "codex")]
    elif args.review_language:
        parser.error("--review-language requires --review-base")
    if args.wait_ready is not None and args.wait_ready <= 0:
        parser.error("--wait-ready requires a positive number of seconds")
    start = time.monotonic()
    groups = member_groups(args.member)
    if args.preview:
        if args.session or args.wait_ready is not None:
            parser.error("--preview is offline and requires a new session name without --wait-ready")
        return team_spec(args.name, groups)
    if args.wait_ready:
        wait = runpy.run_path(str(Path(__file__).with_name("wait-team.py")))["wait"]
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
        if args.review_base:
            language = "Chinese" if args.review_language == "zh" else "English"
            review = prepare_review(before, target, groups, args.review_base, language)
        reused, added = extend(before, target, groups, preflight=bool(args.wait_ready))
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
        raise ValueError(f"Team changed in {sid}. Inspect before taking further action.")
    result = {
        "session_id": sid,
        "session_label": view["label"],
        "blocks": chosen,
        "added": added,
        "reused": reused,
        "setup_ms": round((time.monotonic() - start) * 1000),
    }
    if args.review_base:
        result["review"] = review
    if args.wait_ready is not None:
        wait_start = time.monotonic()
        expected = {}
        for nodes in groups.values():
            for node in nodes:
                spec = node["block"]
                options = spec["options"]
                app = APP_NAMES[Path(options["command"][0]).name]
                expected[chosen[spec["label"]]] = (app, options["cwd"])
        status, ready_blocks = wait(sid, dict.fromkeys(expected), args.wait_ready, expected=expected)
        result["ready"] = {
            "status": status,
            "wait_ms": round((time.monotonic() - wait_start) * 1000),
            "blocks": ready_blocks,
        }
    return result


if __name__ == "__main__":
    try:
        output = main()
        print(json.dumps(output, ensure_ascii=False, indent=2))
        if "ready" in output:
            sys.exit({"observed": 0, "attention": 1, "timeout": 124}[output["ready"]["status"]])
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as error:
        sys.exit(f"Team setup failed: {error}. Inspect affected panes before retrying.")
