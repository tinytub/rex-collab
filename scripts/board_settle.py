"""Resolve one explicitly selected ticket against its current native CLI reply."""

import json
import time

if __package__:
    from . import board_data as data
    from .board_common import conversation_busy, require
    from .terminal_report import _digest, _report, read_report as _source, check_status, receipt
else:
    import board_data as data
    from board_common import conversation_busy, require
    from terminal_report import _digest, _report, read_report as _source, check_status, receipt


def _observe(row):
    data.verify_target(row)
    deadline = time.monotonic() + data.TIMEOUT
    records = json.loads(data.life["read"](deadline, "block", "call", "-s", row["session"],
                                           "-b", row["member"], "program_status"))["records"]
    check_status(row, records)
    return _source(row)


def _check(tasks, row):
    require(tasks.get(row["task"]) == row and row["state"] not in data.CLOSED, "票据已变化，请刷新")
    require(row["cli"] in ("codex", "claude") and row.get("conversation_id") and row.get("generation")
            and not row.get("codex_binding_conflict") and not row.get("contested_thread_id"), "无法核实会话绑定")
    require(not conversation_busy(tasks, row["cli"], row["conversation_id"], exclude=row["task"]),
            "会话存在其他在途票")


def settle(row, confirm):
    life = data._release_life()
    _check(life["load_records"]("tasks.json")[0], row)
    turn, verdict, reply = _observe(row)
    if confirm(row, reply) is not True:
        return False
    # Never hold the registry lock while waiting for a person.
    with life["registry"]():
        tasks, save = life["load_records"]("tasks.json")
        _check(tasks, row)
        require(_observe(row) == (turn, verdict, reply), "回报已变化，请重新核验")
        digest = _digest(reply)
        tasks[row["task"]].update(
            state="resolved", closed_at=int(time.time()),
            evidence=f"人工核验 [{row['task']} {verdict}] · {row['cli']} · 第 {row['generation']} 代 · {digest[:12]}",
            manual_settlement=receipt(turn, verdict, reply))
        save()
    return True
