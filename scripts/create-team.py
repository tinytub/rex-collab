"""Set up Rex members, or explicitly start a pair of independent Git reviews."""

import argparse
from contextlib import nullcontext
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


lifecycle = runpy.run_path(str(Path(__file__).with_name("release-team.py")))
failover = lifecycle["fail"]
APP_NAMES = {"omp": "omp", "agy": "antigravity", "claude": "claude-code", "codex": "codex"}
SIDEBAR = "rex-collab-sidebar"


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
        if role == SIDEBAR:
            raise ValueError("Reserved task sidebar role")
        if role in roles:
            raise ValueError(f"Duplicate role: {role}")
        roles.add(role)
        if agent not in APP_NAMES:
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


def verified_sidebar(view, bid):
    return lifecycle["board_process"](time.monotonic() + 3, view["session_id"], bid, sidebar=True)


def prepare_review(view, anchor, groups, base, language):
    """Attach fixed startup arguments only to new CLIs beside a lone AGY."""
    others = block_ids(view)
    lead = others.pop(anchor, None)
    if (not lead or len(others) > 1 or
            any(label != SIDEBAR or not verified_sidebar(view, bid) for bid, (_, label) in others.items())):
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
            "The coordinator runs tests. Report only in this pane. At the first confirmed finding "
            f"or about every 3 minutes, emit [{task} PROGRESS] 1 plus evidence and remaining scope. "
            "Increase the number each time and continue the full review. Finish in two short lines plus a receipt, "
            f"in {language}, without names or local paths. Start with [{task} DONE] and verdict, "
            f"then evidence. If blocked start with [{task} BLOCKED] and reason. "
            "Repeat the bracketed status by itself on the final line."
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


def show_sidebars(result, view, targets):
    """Attach once per member window. A display error must not lose a created team."""
    status = {}
    blocks = block_ids(view)
    for bid in targets:
        wid = blocks[bid][0]["window_id"]
        if wid in status:
            continue
        try:
            status[wid] = rex("do", "-s", result["session_id"], "-b", bid, "rex_collab_sidebar_show", "--json")
        except (subprocess.CalledProcessError, OSError, ValueError) as error:
            status[wid] = f"error: {error}"
    return status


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
    for window, block in blocks_in(view):
        bid = block["block_id"]
        if bid in excluded or block.get("flavor") not in (None, "com.superlogical.terminal.shell"):
            continue
        proc = rex("block", "call", "-s", sid, "-b", bid, "process")["foreground"]
        candidates = [options["command"][0] for options in missing
                      if proc and proc.get("cwd") == options["cwd"]]
        if candidates and matches_agent(sid, bid, proc, candidates):
            # The label alone is not evidence of a reserved pane.
            label = block.get("label")
            if label == window["label"] and label in ("agy-standby-codex", "agy-standby-claude"):
                agent = label.removeprefix("agy-standby-")
                records = rex("block", "call", "-s", sid, "-b", bid, "program_status").get("records") or []
                if (len(records) == 1 and not records[0].get("id")
                        and records[0].get("app") == APP_NAMES[agent]
                        and records[0].get("owner", {}).get("pid") == proc["pid"]
                        and records[0]["owner"].get("name") == proc["name"]):
                    continue
            raise ValueError(f"Possible existing member in {bid}. Inspect before reuse.")


def extend(view, anchor, groups, *, preflight=False, tracking=None):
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
            if tracking:
                tracking.reuse(bid)
            check_existing(sid, bid, node["block"])
            reused[role] = bid
        if not missing:
            continue
        if window is None:
            changes.append(("session.new_window", {"window_label": label, "layout": layout(missing)}))
            continue

        panes = [b["block_id"] for layer in window["layers"] if layer["kind"] == "tiled"
                 for b in layer["blocks"] if b["label"] != SIDEBAR]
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
        with tracking.creating() if tracking else nullcontext() as record:
            result = rex("api", "call", "-s", sid, method, "-", payload=payload)
            if set(result["block_ids"]) & (current.keys() | set(added)):
                raise ValueError("Creation returned an existing block")
            if tracking:
                record(sid, result["block_ids"])
        added.extend(result["block_ids"])
    return reused, added


def bind_watch(result, apps, source, role, brief, live, *, tracking=None):
    """Only reserve dedicated panes. Never dispatch to an ordinary team member."""
    sid = result["session_id"]
    wait = failover["helpers"]["wait"]
    if live:
        origin, digest = live
    else:
        digest = None
        expected = {source: ("antigravity", os.getcwd())}
        state, blocks = wait(sid, {source: None}, 20, expected=expected)
        # A new AGY can report several transient states before replacing its shell.
        # Reobserve this block only. Never repeat creation or submission.
        settle_until = time.monotonic() + 5
        while source in result["added"] and blocks[source]["state"] == "inspect":
            remaining = settle_until - time.monotonic()
            if remaining <= 1:
                break
            time.sleep(1)
            state, blocks = wait(sid, {source: None}, remaining - 1, expected=expected)
        if state != "observed":
            return dict(state="inspect", reason="Check AGY readiness")
        origin, record = failover["status"](time.monotonic() + 5, sid, source)
        if origin[0] != "antigravity" or origin[2] != "agy" or record["state"] not in ("idle", "done"):
            raise ValueError("Source changed before standby selection")
    skipped = []
    result["failover"] = dict(state="inspect", role=role, source=source, skipped=skipped)
    for app in apps:
        label = "agy-standby-" + app
        groups = member_groups([(label, label, app, ".")])
        reused, added = extend(inspect(sid), source, groups, tracking=tracking)
        result["added"].extend(added)
        result["reused"].update(reused)
        candidates = [bid for bid, (window, name) in block_ids(inspect(sid)).items()
                      if name == label and window["label"] == label]
        if len(candidates) != 1 or candidates != [*reused.values(), *added]:
            raise ValueError("Standby changed during creation")
        spare = candidates[0]
        result["failover"]["standby"] = spare
        state, _ = wait(sid, {spare: None}, 20, expected={spare: (APP_NAMES[app], os.getcwd())})
        if state != "observed":
            return dict(result["failover"], reason="Check standby readiness")
        # A startup menu can appear shortly after the first idle status.
        if added:
            time.sleep(2)
        try:
            dest = failover["standby"](time.monotonic() + 5, sid, spare)
        except ValueError:
            skipped.append(spare)
            continue
        if dest[0][0] != APP_NAMES[app]:
            raise ValueError("Standby app changed during setup")
        task = "R" + uuid4().hex[:12]
        watch = failover["launch"](sid, source, spare, role, task, brief, digest, origin, dest)
        return dict(watch, skipped=skipped, standby_pin=failover["pin"](dest), standby_role=label)
    return dict(state="inspect", reason="No empty standby", skipped=skipped)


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
    parser.add_argument("--read-only", choices=["lead", "worker"],
                        help="AGY role for a read-only assignment. Supply its safe brief on stdin.")
    parser.add_argument("--exclude", action="append", default=[], choices=[*APP_NAMES, "claude-code"],
                        help="exclude a Rex CLI from this team and standby selection (repeatable)")
    parser.add_argument("--no-failover", action="store_true", help="skip the user policy for this team")
    parser.add_argument("--keep", action="store_true", help="never enroll these new members for release")
    parser.add_argument("--sidebar", action="store_true", help="show a task sidebar in each member window")
    args = parser.parse_args()
    if args.read_only and (args.preview or args.review_base is not None):
        parser.error("--read-only requires live --member setup")
    if args.review_base is not None:
        if not args.review_base.strip() or args.session != "current" or args.preview or args.wait_ready is not None:
            parser.error("--review-base requires a ref and --session current without --preview or --wait-ready")
        args.member = [("@here", agent + "-reviewer", agent, ".") for agent in ("claude", "codex")]
    elif args.review_language:
        parser.error("--review-language requires --review-base")
    if args.wait_ready is not None and args.wait_ready <= 0:
        parser.error("--wait-ready requires a positive number of seconds")
    start = time.monotonic()
    role = "lead" if args.review_base else args.read_only
    excluded = {"claude" if cli == "claude-code" else cli for cli in args.exclude}
    if any(agent in excluded for _, _, agent, _ in args.member) or (role and "agy" in excluded):
        raise ValueError("Requested Rex CLI is excluded for this team")
    apps = failover["preference"](role) if role and not args.no_failover else None
    live = None
    if apps:
        apps = [app for app in apps if app not in excluded]
        if not apps:
            raise ValueError("No permitted standby. Inspect exclusions or explicitly use --no-failover.")
        sources = [name for _, name, agent, _ in args.member if agent == "agy"]
        if len(sources) > 1 or (not sources and (role != "lead" or args.session != "current")):
            parser.error("Specify one AGY member or use a current AGY lead")
        if any(Path(cwd).expanduser().resolve() != Path.cwd() for _, _, _, cwd in args.member):
            parser.error("Automatic handoff requires a single project in the current directory")
        if args.read_only:
            if sys.stdin.isatty():
                parser.error("Supply the read-only brief on stdin")
            brief = sys.stdin.read(4097)
            failover["validate_brief"](brief)
        if any(name.startswith("agy-standby-") for _, name, _, _ in args.member):
            parser.error("Reserved standby role")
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
    tracking = lifecycle["Setup"](identity["endpoint"], args.keep)
    if identity.get("block_id"):
        tracking.reuse(identity["block_id"])
    if args.session:
        target = args.session
        if target == "current":
            target = identity.get("block_id")
            if not target or target != os.getenv("REX_BLOCK"):
                raise ValueError("Cannot verify current Rex pane. Supply a full ID.")
        before = inspect(target)
        sid = before["session_id"]
        inherit_sidebar = not args.sidebar and any(
            b["label"] == SIDEBAR and verified_sidebar(before, b["block_id"]) for _, b in blocks_in(before)
        )
        name = before["label"]
        if args.review_base:
            language = "Chinese" if args.review_language == "zh" else "English"
            review = prepare_review(before, target, groups, args.review_base, language)
        if apps and not sources:
            live = failover["live_turn"](sid, target)
        reused, added = extend(before, target, groups, preflight=bool(args.wait_ready), tracking=tracking)
    else:
        name = args.name
        spec = team_spec(name, groups)
        sessions = rex("ls", "--json")["sessions"] or []
        for session in sessions:
            if session["label"] == name:
                raise ValueError(f"Session exists: {session['session_id']}. Inspect before reuse.")
        with tracking.creating(new_session=name) as record:
            result = rex("api", "call", "session.create", "-", payload=spec)
            sid = result["session_id"]
            if any(sid == session["session_id"] for session in sessions):
                raise ValueError("Creation returned an existing session")
            reused = {}
            added = [bid for window in result["initial_windows"] for bid in window["block_ids"]]
            record(sid, added)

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
    }
    if args.review_base:
        result["review"] = review
    if apps:
        source = chosen[sources[0]] if sources else target
        if args.review_base:
            reviewers = ", ".join(f"{chosen[label]} [{task}]" for label, task in review["tasks"].items())
            brief = (f"Review git diff {review['base']} -- against the project contract. "
                     f"Reconcile existing reports from {reviewers} in session {sid}. "
                     f"Do not rerun pending checks. Give the merge decision in {language}.")
        try:
            result["failover"] = bind_watch(result, apps, source, role, brief, live, tracking=tracking)
        except (OSError, ValueError, KeyError, TypeError, TimeoutError, subprocess.SubprocessError) as error:
            # Review startup may already have submitted both tasks. Keep their IDs.
            result.setdefault("failover", {}).update(state="inspect", source=source, role=role,
                                                     reason=type(error).__name__)
    elif role:
        result["failover"] = {"state": "disabled"}
    result["setup_ms"] = round((time.monotonic() - start) * 1000)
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
        if result.get("failover", {}).get("state") == "armed":
            ready_blocks[source]["task"] = result["failover"]["task"]
        result["ready"] = {
            "status": status,
            "wait_ms": round((time.monotonic() - wait_start) * 1000),
            "blocks": ready_blocks,
        }
    tracking.finish(result, groups)
    if args.sidebar:
        result["sidebars"] = show_sidebars(result, view, chosen.values())
    elif args.session and added and inherit_sidebar:
        # Extend an enabled team only to new windows. Do not reopen a user-closed sidebar.
        existing = {w["window_id"] for w in before["windows"]}
        targets = [bid for bid in added if blocks[bid][0]["window_id"] not in existing]
        if targets:
            result["sidebars"] = show_sidebars(result, view, targets)
    return result


if __name__ == "__main__":
    try:
        output = main()
        print(json.dumps(output, ensure_ascii=False, indent=2))
        if output.get("failover", {}).get("state") not in (None, "armed", "active", "disabled"):
            sys.exit(1)
        if "ready" in output:
            sys.exit({"observed": 0, "attention": 1, "timeout": 124}[output["ready"]["status"]])
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as error:
        sys.exit(f"Team setup failed: {error}. Inspect affected panes before retrying.")
