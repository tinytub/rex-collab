"""Read-only identity preview. Never infer a conversation from recency or title."""
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import sqlite3

if __package__:
    from . import codex_titles as titles
else:
    import codex_titles as titles


def candidate(row, db):
    bound = row.get("conversation_id") or row.get("thread_id")
    if row["cli"] != "codex":
        return ("已登记", bound) if bound else ("无绑定证据", "")
    if db is None:
        return "索引不可用", bound or ""
    if bound:
        item = db.execute("SELECT archived, cwd FROM threads WHERE id=?", (bound,)).fetchone()
        if not item or item["cwd"] != row.get("cwd"):
            return "登记待核实", bound
        return ("已归档" if item["archived"] else "已登记"), bound
    rows = db.execute("SELECT id, originator, cwd, first_user_message, archived FROM threads "
                      "WHERE cwd=? AND first_user_message LIKE ?",
                      (row.get("cwd"), "[" + row["task"] + "]%"))
    hits = [r for r in rows if titles.matches(dict(r), row)]
    if len(hits) == 1:
        return ("已归档" if hits[0]["archived"] else "唯一候选"), hits[0]["id"]
    return ("匹配冲突" if hits else "无绑定证据"), ""


def preview(tasks, db):
    rows = []
    for row in sorted(tasks.values(), key=lambda r: -r["created"]):
        state, cid = candidate(row, db)
        name = titles.title_for(row, {}).replace("|", "｜")
        rows.append((row["task"], row["cli"], name, state, cid))
    print("# Rex 历史会话绑定预览\n")
    print("仅供核对。唯一候选要求 Codex 首条派发内容摘要、票号、来源和工作目录全部匹配。已登记仍需恢复前核验。\n")
    print(" · ".join(f"{k} {v}" for k, v in Counter(r[3] for r in rows).items()))
    print("\n| 任务 | CLI | 项目与任务摘要 | 证据 | 会话 ID |\n|---|---|---|---|---|")
    for row in rows:
        print("| " + " | ".join(row) + " |")


if __name__ == "__main__":
    tasks = json.loads((Path.home()/".local/state/rex-collab/tasks.json").read_text())
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exclude-run", action="append", default=[])
    args = parser.parse_args()
    tasks = {k: v for k, v in tasks.items() if v.get("run_id") not in args.exclude_run}
    try:
        with closing(titles.codex_db()) as db:
            preview(tasks, db)
    except sqlite3.Error:
        preview(tasks, None)
