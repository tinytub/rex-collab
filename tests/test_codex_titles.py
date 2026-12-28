import copy
import hashlib
import unittest
import sqlite3
from unittest.mock import patch

from scripts import codex_titles as titles

PROMPT = "[R1] You are the titles worker. Preserve session and layout. Report only here."
DIGEST = hashlib.sha256(PROMPT.encode("utf-8")).hexdigest()


class DispatchTests(unittest.TestCase):
    def test_only_the_fresh_exact_thread_can_be_named(self):
        tid = "00000000-0000-0000-0000-000000000012"
        row = dict(cli="codex", task="R1", cwd="/repo", project="/repo", scope="Focus",
                   session="s", member="b", pid=8, created=20, digest=DIGEST)
        for created, archived, text, copies, allowed in [
            (11, 0, PROMPT, 1, True), (8, 0, PROMPT, 1, False), (11, 1, PROMPT, 1, False),
            (11, 0, PROMPT + "x", 1, False), (11, 0, PROMPT, 2, False), (30, 0, PROMPT, 1, False)
        ]:
            with self.subTest(created=created, archived=archived, copies=copies, text=text):
                db = sqlite3.connect(":memory:")
                db.row_factory = sqlite3.Row
                db.execute("CREATE TABLE threads(id,originator,cwd,first_user_message,created_at,name,archived)")
                db.executemany("INSERT INTO threads VALUES(?,?,?,?,?,?,?)",
                               [(tid, "codex-tui", "/repo", text, created, None, archived)] * copies)
                with patch.object(titles, "codex_db", return_value=db), patch.object(titles, "set_name") as name, \
                        patch.object(titles.time, "sleep"):
                    match = titles.find_thread(row, 10, wait=True)
                    if match.get("thread"):
                        titles.name_thread(row, {}, match)
                    if allowed:
                        name.assert_called_once_with(tid, "[Rex] repo · Focus")
                    else:
                        name.assert_not_called()


class TitleForTests(unittest.TestCase):
    def row(self, **fields):
        return {**dict(task="R1", team="team", role="titles", project="/Users/private/work/rex-collab",
                       scope="会话标题与历史匹配", cli="codex", cwd="/Users/private/work/rex-collab",
                       digest="x"), **fields}

    def test_run_title_then_project_basename(self):
        self.assertEqual(titles.title_for(self.row(), dict(title="Review retry handling")),
                         "[Rex] Review retry handling · 会话标题与历史匹配")
        self.assertEqual(titles.title_for(self.row(), {}),
                         "[Rex] rex-collab · 会话标题与历史匹配")
        self.assertEqual(titles.title_for(self.row(project="/Users/private/work/rex-collab/"), None),
                         "[Rex] rex-collab · 会话标题与历史匹配")
        self.assertEqual(titles.title_for(self.row(project="C:\\work\\rex-collab"), {}),
                         "[Rex] rex-collab · 会话标题与历史匹配")
        self.assertNotIn("/Users/private", titles.title_for(self.row(), {}))

    def test_suspicious_or_long_values_fall_back(self):
        suspicious = [
            "/Users/private/work/rex-collab", "repo/path", "C:\\secret", "~/notes", "../outside",
            "line one\nline two", "tab\there", "bad\x00value",
            "openai sk-testonly12345", "github ghp_abcdefghijklmnop", "api_key=abc123",
            "token=abc123", "password: hunter2", "Bearer abcdef", "-----BEGIN KEY-----",
        ]
        for value in suspicious:
            with self.subTest(value=value):
                self.assertEqual(titles.title_for(self.row(scope=value), dict(title="safe")),
                                 "[Rex] safe · titles")
                self.assertEqual(titles.title_for(self.row(), dict(title=value)),
                                 "[Rex] rex-collab · 会话标题与历史匹配")
                self.assertNotIn("/Users/private", titles.title_for(self.row(scope=value), dict(title=value)))

    def test_lengths_and_missing_fields(self):
        long = "x" * (titles.MAX_PART + 1)
        self.assertEqual(titles.title_for(self.row(scope=long), dict(title=long)),
                         "[Rex] rex-collab · titles")
        self.assertEqual(titles.title_for(self.row(scope=long, role=None, task="R123"), {}),
                         "[Rex] rex-collab · R123")
        self.assertEqual(titles.title_for(dict(task="bad id"), {"title": "ok"}),
                         "[Rex] ok · task")
        self.assertEqual(titles.title_for({"project": "/"}, {}),
                         f"[Rex] {titles.FALLBACK_HEAD} · {titles.FALLBACK_SUMMARY}")
        self.assertEqual(titles.title_for(None, None),
                         f"[Rex] {titles.FALLBACK_HEAD} · {titles.FALLBACK_SUMMARY}")

    def test_does_not_mutate_inputs(self):
        row, run = self.row(), dict(title="Review retry handling")
        before = copy.deepcopy((row, run))
        titles.title_for(row, run)
        self.assertEqual((row, run), before)


class MatchesTests(unittest.TestCase):
    def setUp(self):
        self.row = dict(task="R1", cli="codex", cwd="/tmp/synthetic-project", digest=DIGEST,
                        originator="codex-tui", thread_id="t1")
        self.thread = dict(id="t1", originator="codex-tui", cwd="/tmp/synthetic-project",
                           first_user_message=PROMPT, name="worker", archived=False)

    def test_accepts_exact_dispatch_evidence(self):
        self.assertTrue(titles.matches(self.thread, self.row))
        exact = dict(self.thread, first_user_message="[R1]")
        exact_row = dict(self.row, digest=hashlib.sha256(b"[R1]").hexdigest())
        self.assertTrue(titles.matches(exact, exact_row))
        newline = "[R1]\nrest"
        self.assertTrue(titles.matches(dict(self.thread, first_user_message=newline),
                                       dict(self.row, digest=hashlib.sha256(newline.encode()).hexdigest())))

    def test_rejects_each_mismatch(self):
        cases = [
            (dict(self.thread), dict(self.row, cli="claude")),
            (dict(self.thread, originator="codex-cli"), self.row),
            (dict(self.thread, cwd="/tmp/other-project"), self.row),
            (dict(self.thread, first_user_message="[R10] " + PROMPT[5:]), self.row),
            (dict(self.thread, first_user_message="[R1]x" + PROMPT[4:]), self.row),
            (dict(self.thread, first_user_message="hello " + PROMPT), self.row),
            (dict(self.thread, first_user_message=PROMPT + " "),
             dict(self.row, digest=hashlib.sha256(PROMPT.encode()).hexdigest())),
            (dict(self.thread, first_user_message=PROMPT.upper()), self.row),
            (dict(self.thread, first_user_message=PROMPT), dict(self.row, digest=DIGEST.upper())),
            (dict(self.thread, first_user_message=PROMPT), dict(self.row, digest="")),
            (dict(self.thread, first_user_message=None), self.row),
            (dict(self.thread, first_user_message="[R1] \ud800"), self.row),
            (dict(self.thread, first_user_message=PROMPT), dict(self.row, task="bad id")),
            (dict(self.thread, first_user_message=PROMPT), dict(self.row, cwd="")),
            (None, self.row),
            (self.thread, None),
        ]
        for thread, row in cases:
            with self.subTest(thread=thread, row=row):
                result = titles.matches(thread, row)
                self.assertIs(result, False)

    def test_does_not_mutate_inputs(self):
        row, thread = dict(self.row), dict(self.thread)
        before = copy.deepcopy((row, thread))
        self.assertTrue(titles.matches(thread, row))
        self.assertEqual((row, thread), before)


if __name__ == "__main__":
    unittest.main()
