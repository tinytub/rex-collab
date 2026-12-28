"""Read-only Rex hints for a coordinator. Never send input or approve prompts."""

import argparse
import json
from pathlib import Path
import re
import runpy
import secrets
import subprocess
import sys
import time

common = runpy.run_path(str(Path(__file__).with_name("board_common.py")))
full_id = common["full_id"]
read_rex = common["read_rex"]


SGR = re.compile(r"\x1b\[[0-9;:]*m")


def plain_lines(screen):
    return [line.strip() for line in SGR.sub("", screen).splitlines() if line.strip()]


def omp_lines(screen):
    # OMP renders submitted prompts on a background, replies as plain text, and tool
    # output / quoted examples in a foreground colour. Keep the latter out of markers.
    recap = None
    for raw in screen.splitlines():
        line = SGR.sub("", raw).strip()
        prefix = re.match(r"(?:\s*\x1b\[[0-9;:]*m)+", raw.lstrip())
        style = prefix[0] if prefix else ""
        # Rex wraps long OMP recap metadata even with --unwrap. Only collapse
        # continuations with the same italic style, never a prompt or plain text.
        if recap and style == recap and not line.startswith(("[", "❯")):
            continue
        recap = style if line.startswith("※ recap: ") and "\x1b[3m" in style else None
        # An unstyled result caption on its own line is not a new [ticket] prompt.
        if not style and line.startswith("[result] ") and line.endswith("[/]"):
            line = "· " + line
        elif line.startswith("[") and style:
            if not ("\x1b[48;" in style and re.match(r"^\[[\w-]+\] ", line)):
                line = "· " + line
        if line:
            yield line


def observe(session, block, task, deadline, expected=None, *, follow=False, on_repeat=None, on_ack=None,
            on_display=None, on_terminal=None):
    target = ("-s", session, "-b", block)
    records = json.loads(read_rex(deadline, "block", "call", *target, "program_status"))
    records = records.get("records") or []
    omp = any(r.get("app") == "omp" for r in records)
    fmt = ("--format", "vt") if omp else ()
    screen = read_rex(deadline, "capture", *target, "--trim", "--unwrap", *fmt)
    plain = plain_lines(screen)
    if any(re.search(r"trust (this|the) (folder|directory|project)|sign in to continue|"
                     r"allow this (command|action)|do you want to proceed|是否信任|需要登录",
                     line, re.I) for line in plain[-10:]):
        return "waiting_input" if follow else "blocked"
    if not records or not follow and all(r["state"] == "working" for r in records):
        return "pending"
    proc = json.loads(read_rex(deadline, "block", "call", *target, "process"))["foreground"]
    current = [r for r in records if proc and r.get("owner", {}).get("pid") == proc["pid"]]
    apps = {r["app"] for r in current}
    if len(apps) != 1 or not apps <= {"antigravity", "claude-code", "codex", "omp"}:
        return "inspect"
    app = current[0]["app"]
    if app == "omp" and proc.get("name") != "omp":
        return "inspect"
    if expected is not None and (app, proc.get("cwd")) != expected[:2]:
        return "inspect"
    if expected and len(expected) == 3 and proc["pid"] != expected[2]:
        return "inspect"
    # Claude Code can publish a second record for a background job under the same PID.
    visible = list(omp_lines(screen)) if app == "omp" else plain
    tail = visible[-100:]
    states = {r["state"] for r in current}
    on_result = (lambda text: on_display(0, "result", text)) if on_display else None
    if on_display and task and any(not r.get("id") and r["state"] != "idle" for r in current):
        for step, kind, text in display_progress(tail, task, app):
            on_display(step, kind, text)
    if "blocked" in states:
        return "waiting_input" if follow else "blocked"
    if "error" in states:
        return "failed" if follow and not on_terminal else "inspect"
    if not states <= {"working", "idle", "done"}:
        return "inspect"
    if task and on_ack and states <= {"working", "done"} and any(not r.get("id") for r in current):
        if acknowledged(tail, task, app):
            on_ack()
    if "working" in states:
        if not follow:
            return "pending"
        if any(not r.get("id") and r["state"] == "working" for r in current):
            if on_repeat:
                hint = repeated_work(tail, task, app)
                if hint:
                    on_repeat(hint)
            return progress(tail, task, app) or "running"
        return "running"
    if task is None:
        return "check_input"
    if on_terminal and states <= {"idle", "done"}:
        return on_terminal()
    if states != {"done"} or not any(not r.get("id") for r in current):
        return "pending"
    if app == "omp":
        return omp_receipt(visible, task, on_result=on_result)
    return receipt(tail, task, app, follow=follow, on_result=on_result)


AGY_HINT = "> Accept-edits mode: file edits auto-approved (shift+tab to cycle)"
CODEX_HINT = "› Ask Codex to do anything"


def turn_start(tail):
    # A new user turn invalidates older markers. Do not match wrapped prompt text.
    prompt = re.compile(r"^[❯›>]\s+")
    start = next((i + 1 for i in reversed(range(len(tail))) if prompt.match(tail[i])
                  and tail[i] not in (CODEX_HINT, AGY_HINT)), 0)
    return start


def lines(tail, start):
    for line in tail[start:]:
        if re.match(r"^(?:─{3,}|[❯›>]$|› Ask Codex to do anything|✻ |⏵|\? for shortcuts)", line):
            break
        yield line


def omp_turn(tail, task):
    # The OMP composer shows suggested input even after a finished turn.
    end = next((i for i in reversed(range(1, len(tail)))
                if tail[i].startswith("❯") and tail[i - 1].startswith("───")), len(tail))
    body = tail[:end]
    for i in reversed(range(len(body))):
        if re.match(r"^\[[A-Za-z0-9_-]{1,64}\]\s", body[i]):
            return body[i + 1:] if body[i].startswith(f"[{task}] ") else []
    return body


def omp_receipt(tail, task, *, on_result=None):
    # Plain OMP output has no assistant bullet. Require a final standalone tag
    # above the completed-turn timer, never an inline instruction or draft.
    body = omp_turn(tail, task)
    while body and (body[-1].startswith(("───", "※ recap: ")) or re.fullmatch(r"\S+\s+[\d.]+\s+tok/s?", body[-1])):
        body.pop()
    if not body or not re.search(r"\b(?:tok|tokens?)(?: · <?\$\d+(?:\.\d+)?)? this turn\b", body[-1]):
        return "pending"
    body.pop()
    if len(body) < 2:
        return "pending"
    footer = re.fullmatch(r"\[([A-Za-z0-9_-]{1,64}) (DONE|BLOCKED|FAILED)\]", body[-1])
    if not footer:
        return "pending"
    if footer[1] != task:
        # A mistyped receipt in the requested turn needs inspection, never fuzzy matching.
        return "inspect" if any(line.startswith(f"[{task}] ") for line in tail) else "pending"
    if not any(line.startswith(body[-1] + " ") for line in body[:-1]):
        return "pending"
    if footer[2] == "DONE" and on_result:
        marker = re.compile(r"^\[" + re.escape(task) + r" DONE\]\s+\[result\]\s+(\S.*)$")
        for line in reversed(body[:-1]):
            match = marker.match(line)
            if match and "[/]" in match[1]:
                on_result(match[1].partition("[/]")[0].strip())
                break
    return {"DONE": "report", "BLOCKED": "blocked", "FAILED": "failed"}[footer[2]]


def repeated_work(tail, task, app):
    """Count completed operations in one view, never identical polling samples."""
    seen = {}
    body = omp_turn(tail, task) if app == "omp" else tail[turn_start(tail):]
    for line in body:
        if f"[{task} PROGRESS]" in line:
            seen.clear()
        call = re.match(r"^(?:\uf00c|✔|✓|⏺|●|•)\s+(.+)$", line)
        if not call:
            continue
        op = call[1]
        if re.match(r"(Edit|Write|Update|Patch|Apply patch)\b", op):
            seen.clear()
            continue
        if re.match(r"Read(?:ing)?[ (]", op) and not re.match(r"Read(?:ing)? \d+ files?\b", op):
            kind = "read"
        elif re.match(r"(?:Bash\(|Ran |Run |\$ )(?:go test|pytest|python3? -m unittest|npm test|cargo test)\b", op):
            kind = "test"
        elif re.match(r"(?:SnapCompact|Compacted context)\b", op):
            kind = op = "compact"
        else:
            continue
        key = (kind, op)
        seen[key] = seen.get(key, 0) + 1
    return next((kind for (kind, _), count in seen.items() if count >= 3), None)


def acknowledged(tail, task, app):
    marker = f"[{task} ACK]"
    if app == "omp":
        return marker in omp_turn(tail, task)
    bullets = "⏺•●▸" if app == "antigravity" else "⏺•●"
    after_thought = False
    for line in lines(tail, turn_start(tail)):
        if (line[:1] in bullets and line[1:].strip() == marker) or (after_thought and line == marker):
            return True
        after_thought = app == "antigravity" and line.startswith("▸ Thought for ")
    return False


def progress(tail, task, app):
    # Require an assistant header and a monotonically increasing checkpoint number.
    marker = re.compile(r"^([⏺•●▸])\s+\[" + re.escape(task) + r" PROGRESS\]\s+([1-9]\d{0,5})\s+\S")
    if app == "omp":
        plain = re.compile(r"^\[" + re.escape(task) + r" PROGRESS\]\s+([1-9]\d{0,5})\s+\S")
        return max((int(m[1]) for line in omp_turn(tail, task) if (m := plain.match(line))), default=0)
    step = 0
    start = turn_start(tail)
    for line in lines(tail, start):
        match = marker.match(line)
        if match and (match[1] != "▸" or app == "antigravity"):
            step = max(step, int(match[2]))
    return step


def display_progress(tail, task, app):
    """Return explicit displayable progress entries from the verified current turn."""
    marker = re.compile(r"\[" + re.escape(task) + r" PROGRESS\]\s+([1-9]\d{0,5})\s+"
                        r"\[(step|retrying|recovered)\]\s+(\S.*)$")
    if app == "omp":
        candidates = omp_turn(tail, task)
    else:
        bullets = "⏺•●▸" if app == "antigravity" else "⏺•●"
        bullet = re.compile(r"^[" + bullets + r"]\s+")
        candidates = []
        for line in lines(tail, turn_start(tail)):
            prefix = bullet.match(line)
            if prefix:
                candidates.append(line[prefix.end():])
    items = []
    for line in candidates:
        match = marker.match(line)
        if match:
            # OMP also renders quoted examples as plain output. Only admit bounded captions.
            caption = match[3].strip()
            caption, end, _ = caption.partition("[/]")
            if app == "omp" and not end:
                continue
            caption = caption.strip()
            if caption:
                items.append((int(match[1]), match[2], caption))
    return items


def result_text(match):
    if not match or match[1] != "DONE" or not match[2]:
        return None
    found = re.match(r"\[result\]\s+(\S.*)$", match[2].strip())
    return found[1].partition("[/]")[0].strip() if found else None


def receipt(tail, task, app, *, follow=False, on_result=None):
    body = []
    assistant = ack_block = False
    marker = re.compile(r"\[" + re.escape(task) + r" (DONE|BLOCKED|FAILED)\](?:\s+(.+))?")
    start = turn_start(tail)
    visible = list(lines(tail, start))
    if app == "codex" and visible and re.fullmatch(
            r"⚠\s+weekly limit: \d{1,3}% left · (?:resets at \d{1,2}:\d{2}(?: [AP]M)? on \d{1,2} [A-Za-z]{3} · )?/status",
            visible[-1]):
        visible.pop()
    for index, line in enumerate(visible):
        bullet = re.match(r"^[⏺•●]\s+", line)
        if app == "antigravity" and line.startswith("▸ "):
            line = line[2:].strip()
            assistant = True
        if bullet:
            assistant = True
            line = line[bullet.end():]
            # Evidence may appear between ACK and DONE in one assistant response.
            ack_block = line == f"[{task} ACK]"
        header = bool(bullet) or ack_block or (app == "antigravity" and assistant)
        match = marker.fullmatch(line)
        # Codex may put the tagged result after a prose bullet, immediately before the footer.
        if (app == "codex" and assistant and result_text(match) and line.endswith("[/]")
                and index == len(visible) - 2 and visible[-1] == f"[{task} DONE]"):
            header = True
        body.append((match, header))
    for i in reversed(range(len(body))):
        match, header = body[i]
        if not match:
            continue
        # A bare footer is useful when the header scrolled beyond the viewport.
        footer = i > 0 and i == len(body) - 1 and not match[2] and (assistant or not start)
        verdict = match[2] or (i + 1 < len(body) and not body[i + 1][0])
        if (header and verdict) or (footer and not body[i - 1][0]):
            if match[1] == "FAILED":
                return "failed" if follow else "inspect"
            if match[1] == "DONE":
                if on_result:
                    text = result_text(match)
                    if text is None and footer:
                        for earlier, earlier_header in reversed(body[:i]):
                            if earlier_header and earlier and earlier[1] == "DONE":
                                text = result_text(earlier)
                                if text is not None:
                                    break
                    if text is not None:
                        on_result(text)
                return "report"
            return "blocked"
    return "pending"


def wait(session, targets, timeout, *, expected=None, emit=None, stall=180, on_ack=None, on_display=None, on_terminal=None):
    start = time.monotonic()
    deadline = start + timeout
    results = {block: {"state": "pending"} for block in targets}
    follow = emit is not None or on_display is not None
    last = dict.fromkeys(targets, start)
    steps = dict.fromkeys(targets, 0)
    warned = set()
    delay = 1
    active = {"pending", "running", "progress", "stalled"}
    while time.monotonic() < deadline:
        changed = False
        for block, task in targets.items():
            previous = results[block]["state"]
            if previous not in active:
                continue
            hints = []
            try:
                state = observe(session, block, task, deadline, expected[block] if expected else None,
                                follow=follow, on_repeat=hints.append if emit is not None else None,
                                on_ack=(lambda: on_ack(block, task)) if on_ack else None,
                                on_display=on_display, on_terminal=on_terminal)
            except (TimeoutError, subprocess.TimeoutExpired):
                return "timeout", results
            except (subprocess.CalledProcessError, OSError, ValueError, TypeError, KeyError):
                state = "inspect"
            now = time.monotonic()
            elapsed = round((now - start) * 1000)
            if follow:
                if isinstance(state, int):
                    if state > steps[block]:
                        last[block], steps[block] = now, state
                        state = "progress"
                    else:
                        state = "running"
                for kind in hints:
                    key = (block, steps[block], kind)
                    if key not in warned:
                        warned.add(key)
                        if emit is not None:
                            emit({"block": block, "task": task, "state": "repeated_work",
                                  "kind": kind, "step": steps[block], "observed_ms": elapsed})
                if state in ("pending", "running"):
                    if now - last[block] >= stall:
                        state = "stalled"
                    elif previous == "progress" and state == "running":
                        continue
                if state == previous and state != "progress":
                    continue
                changed = True
                results[block] = {"state": state, "observed_ms": elapsed, "step": steps[block]}
                if emit is not None:
                    emit({"block": block, "task": task, **results[block]})
            elif state != "pending":
                results[block] = {"state": state, "observed_ms": elapsed}
                if state == "check_input":
                    results[block]["task"] = "R" + secrets.token_hex(4)
        states = {item["state"] for item in results.values()}
        if states & {"blocked", "inspect", "waiting_input", "failed"}:
            return "attention", results
        if "check_input" in states or not states & active:
            return "observed", results
        if follow:
            delay = 1 if changed else min(5, delay + 1)
        time.sleep(max(0, min(delay, deadline - time.monotonic())))
    return "timeout", results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session", required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--ready", nargs="+", metavar="BLOCK")
    mode.add_argument("--report", action="append", nargs=2, metavar=("BLOCK", "TASK"))
    parser.add_argument("--timeout", type=int, default=60)
    parser.add_argument("--follow", action="store_true", help="stream report transitions as JSON lines")
    parser.add_argument("--stall-after", type=int, default=180, help="seconds without a new checkpoint")
    args = parser.parse_args()
    if (args.follow and not args.report) or args.stall_after <= 0:
        parser.error("Follow requires reports and a positive stall interval")
    pairs = args.report or [(block, None) for block in args.ready]
    try:
        full_id(args.session, "session")
        targets = {full_id(block, "block"): task for block, task in pairs}
    except ValueError:
        parser.error("Use full session and block IDs")
    if len(targets) != len(pairs) or args.timeout <= 0:
        parser.error("Use distinct blocks and a positive timeout in seconds")
    if args.report and (len(set(targets.values())) != len(targets) or any(
            not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", task) for task in targets.values())):
        parser.error("Use distinct alphanumeric task IDs with optional '-' or '_'")
    start = time.monotonic()
    def emit(event):
        print(json.dumps(event), flush=True)

    status, results = wait(args.session, targets, args.timeout,
                           emit=emit if args.follow else None, stall=args.stall_after)
    print(json.dumps({"status": status, "blocks": results,
                      "wait_ms": round((time.monotonic() - start) * 1000)}))
    return {"observed": 0, "attention": 1, "timeout": 124}[status]


if __name__ == "__main__":
    sys.exit(main())
