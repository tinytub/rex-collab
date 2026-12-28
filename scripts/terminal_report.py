"""Verify the latest native CLI turn against its original dispatch."""

from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import runpy


require = runpy.run_path(str(Path(__file__).with_name("board_common.py")))["require"]
codex_db = runpy.run_path(str(Path(__file__).with_name("codex_titles.py")))["codex_db"]


def _digest(text):
    return sha256(text.encode()).hexdigest()


def _codex(row, entries):
    turn = prompt = reply = None
    for entry in entries:
        kind, item = entry["type"], entry.get("payload", {})
        if kind == "session_meta":
            require(item["id"] == row["conversation_id"], "Codex 会话不匹配")
        elif kind == "event_msg":
            event = item["type"]
            if event in ("task_started", "turn_aborted"):
                turn = item.get("turn_id") if event == "task_started" else None
                prompt = reply = None
            elif event == "task_complete" and turn and item.get("turn_id") == turn:
                reply = item.get("last_agent_message")
        elif kind == "response_item" and item.get("role") == "user":
            prompt = "".join(part.get("text", "") for part in item["content"])
            reply = None
    return turn, prompt, reply


def _claude(row, entries):
    turn = prompt = reply = None
    last_message = None
    compacting = False
    for entry in entries:
        if entry["type"] == "system" and entry.get("subtype") == "compact_boundary":
            # Attachments can separate the boundary from Claude's synthetic user summary.
            compacting = (entry.get("sessionId") == row["conversation_id"] and last_message is not None
                          and entry.get("logicalParentUuid") == last_message)
            reply = None
            continue
        if entry["type"] not in ("user", "assistant"):
            continue
        require(entry["sessionId"] == row["conversation_id"], "Claude 会话不匹配")
        last_message = entry.get("uuid")
        if entry["type"] == "user" and entry.get("isCompactSummary") is True:
            if not compacting:
                prompt = None
            compacting = False
            reply = None
            continue
        compacting = False
        message = entry["message"]
        content = message["content"]
        reply = None
        if entry["type"] == "user":
            if isinstance(content, list) and content and all(p["type"] == "tool_result" for p in content):
                continue
            prompt = content if isinstance(content, str) else "".join(p.get("text", "") for p in content)
        elif message.get("stop_reason") == "end_turn":
            turn = entry["uuid"]
            reply = "".join(p["text"] for p in content if p["type"] == "text")
    if prompt and "<pasted_content " in prompt:
        # Claude can split within a line or consume the newline at the paste boundary.
        wrapper = r'\n\n<pasted_content id="([0-9a-f]+)">\n(.*?)\n</pasted_content id="\1">\n(?:\n|\Z)'
        for join in (r'\2', r'\2\n'):
            candidate = re.sub(wrapper, join, prompt, flags=re.S)
            if _digest(candidate) == row["digest"]:
                prompt = candidate
                break
    return turn, prompt, reply


_OPEN_FENCE = re.compile(r"^\s*(`{3,}|~{3,})(.*)$")
_LIST_PREFIX = re.compile(r"^(?:(?:[-*+]|\d+[.)])\s+(?:\[[ xX]\]\s+)?)+")
_RESULT_PREFIX = re.compile(r"\[result\]\s+")


def _classify_lines(reply):
    tagged = []
    fence = None
    for line in reply.strip().splitlines():
        if fence is not None:
            stripped = line.strip()
            if len(stripped) >= fence[1] and set(stripped) == {fence[0]}:
                fence = None
            tagged.append((line, True))
            continue
        match = _OPEN_FENCE.match(line)
        if match and not (match[1][0] == "`" and "`" in match[2]):
            fence = (match[1][0], len(match[1]))
            tagged.append((line, True))
            continue
        tagged.append((line, False))
    return tagged


def _parse_result(text, *, standalone=False):
    match = _RESULT_PREFIX.match(text)
    if not match:
        return None
    caption, end, tail = text[match.end():].partition("[/]")
    if not end or (standalone and tail.strip()):
        return None
    caption = caption.strip()
    return caption if caption and caption.isprintable() else None


def result_caption(reply, ticket):
    if not isinstance(reply, str) or not reply.strip() or not isinstance(ticket, str) or not ticket:
        return None
    tagged = _classify_lines(reply)
    if tagged and not tagged[-1][1]:
        if re.fullmatch(r"\[" + re.escape(ticket) + r" (BLOCKED|FAILED)\]", tagged[-1][0]):
            return None
    prefix = f"[{ticket} DONE] "
    for line, fenced in reversed(tagged):
        if fenced:
            continue
        text = line[len(prefix):].lstrip() if line.startswith(prefix) else line
        caption = _parse_result(text)
        if caption is not None:
            return caption
    return None


def _report(row, entries):
    read = _codex if row["cli"] == "codex" else _claude
    turn, prompt, reply = read(row, entries)
    ticket = row["task"]
    require(turn and prompt and prompt.startswith(f"[{ticket}] ") and _digest(prompt) == row["digest"],
            "当前轮次与原派发不符")
    require(isinstance(reply, str) and reply.strip(), "缺少当前轮次终态回报")
    tagged = _classify_lines(reply)
    marker = re.compile(r"\[" + re.escape(ticket) + r" (DONE|BLOCKED|FAILED)\]")
    last_line, last_fenced = tagged[-1]
    footer = None if last_fenced else marker.fullmatch(last_line)
    require(footer, "缺少本票终态末行标记")
    body = [(line, fenced) for line, fenced in tagged[:-1] if line.strip()]
    verdicts = {footer[1]}
    for line, fenced in body:
        if fenced:
            continue
        match = marker.match(_LIST_PREFIX.sub("", line.lstrip()))
        if match:
            verdicts.add(match[1])
    require(len(verdicts) == 1, "本票存在冲突终态")
    header = any(
        not fenced and line.startswith(last_line + " ") and line[len(last_line):].strip()
        for line, fenced in body
    )
    caption = (
        footer[1] == "DONE"
        and bool(body)
        and not body[-1][1]
        and _parse_result(body[-1][0], standalone=True) is not None
    )
    require(header or caption, "缺少本票终态正文")
    return turn, footer[1], reply


def source_path(row):
    cid = row["conversation_id"]
    if row["cli"] == "codex":
        with closing(codex_db()) as db:
            record = db.execute("SELECT rollout_path FROM threads WHERE id=? AND archived=0", (cid,)).fetchone()
        require(record, "未找到活动 Codex 会话")
        path = Path(record["rollout_path"]).resolve()
        home = Path(os.getenv("CODEX_HOME") or Path.home() / ".codex")
        require(path.is_relative_to((home / "sessions").resolve()) and path.name.endswith(f"-{cid}.jsonl"),
                "Codex 会话路径不符")
    else:
        root = Path(os.getenv("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"
        files = list(root.glob(f"*/{cid}.jsonl"))
        require(len(files) == 1 and files[0].resolve().is_relative_to(root.resolve()), "无法唯一定位 Claude 会话")
        path = files[0].resolve()
    return path


def source_stamp(row):
    return file_stamp(source_path(row))


def file_stamp(path):
    stat = path.stat()
    return path, stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def read_report(row, *, path=None):
    if path is None:
        path = source_path(row)
    with path.open(encoding="utf-8") as stream:
        return _report(row, (json.loads(line) for line in stream))


def receipt(turn, verdict, reply):
    return dict(turn=turn, verdict=verdict, sha256=_digest(reply))


def check_status(row, records):
    require(len(records) == 1, "进程状态不唯一")
    status = records[0]
    app = {"codex": "codex", "claude": "claude-code"}[row["cli"]]
    require(not status.get("id") and status["app"] == app and status["state"] in ("done", "idle")
            and all(status["owner"][k] == row[k] for k in ("pid", "name")), "成员忙碌或进程不符")
