"""Tests for Antigravity CLI (`agy`) session id lookup (`conversation_summaries.db`)."""

import json
import os
import sqlite3
import tempfile
import unittest

from roci.model import AgentDef
from roci.runner.session_ids import SessionIds, agy_matches


def _make_db(path: str, rows: list[tuple]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE conversation_summaries ("
        "conversation_id text PRIMARY KEY, workspace_uris text, preview text, "
        "last_modified_time text, status text)"
    )
    conn.execute(
        "CREATE TABLE conversations_fts (conversation_id text, workspace text, user_body text)"
    )
    for cid, uris, preview, ts, user_body in rows:
        conn.execute(
            "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, 'CASCADE_RUN_STATUS_IDLE')",
            (cid, uris, preview, ts),
        )
        if user_body is not None:
            conn.execute("INSERT INTO conversations_fts VALUES (?, '', ?)", (cid, user_body))
    conn.commit()
    conn.close()


class AgySessionIdsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="roci-agy-sids-")
        self.db = os.path.join(self.tmp, "conversation_summaries.db")
        self.agent = AgentDef(
            name="agy", program="agy", session="lookup",
            resume_args=["--conversation", "{id}"], prompt_flag="-i",
        )

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_matches_by_first_message_and_workspace_uri(self):
        repo = os.path.join(self.tmp, "repo-a")
        other = os.path.join(self.tmp, "repo-b")
        os.makedirs(repo)
        os.makedirs(other)
        _make_db(self.db, [
            ("c-old", json.dumps([f"file://{repo}"]), "Old", "2026-11-23 02:50:00+00:00", "/build TASK-1\n"),
            ("c-other", json.dumps([f"file://{other}"]), "Other", "2026-11-23 03:00:02+00:00", "/build TASK-1\n"),
            ("c-hit", json.dumps([f"file://{repo}"]), "TASK-1", "2026-11-23 03:00:02+00:00", "/build TASK-1\n"),
        ])
        sids = SessionIds(agy_db=self.db)
        self.assertTrue(sids.can_look_up(self.agent))
        found = sids.find(self.agent, cwd=repo, started="2026-11-23T03:00:00Z", first_message="/build TASK-1")
        self.assertEqual(found, "c-hit")

    def test_matches_empty_workspace_uris_and_excludes_held(self):
        repo = os.path.join(self.tmp, "scratch")
        os.makedirs(repo)
        _make_db(self.db, [
            ("c-1", "", "Smoke", "2026-11-23 03:00:01+00:00", "hello\n"),
            ("c-2", "", "Smoke", "2026-11-23 03:00:03+00:00", "hello\n"),
        ])
        sids = SessionIds(agy_db=self.db)
        self.assertIsNone(sids.find(self.agent, cwd=repo, started="2026-11-23T03:00:00Z", first_message="hello"))
        self.assertEqual(
            sids.find(self.agent, cwd=repo, started="2026-11-23T03:00:00Z", first_message="hello", held={"c-1"}),
            "c-2",
        )

    def test_promptless_lookup_excludes_other_first_messages(self):
        repo = os.path.join(self.tmp, "repo-b")
        os.makedirs(repo)
        _make_db(self.db, [
            ("c-kickoff", json.dumps([f"file://{repo}"]), "API", "2026-11-23 03:00:02+00:00", "/build TASK-2\n"),
            ("c-talk", json.dumps([f"file://{repo}"]), "Talk", "2026-11-23 03:00:05+00:00", "hey check this\n"),
        ])
        sids = SessionIds(agy_db=self.db)
        m = sids.matches(self.agent, cwd=repo, started="2026-11-23T03:00:00Z",
                         first_message="", exclude_first=["/build TASK-2"])
        self.assertEqual(m, ["c-talk"])

    def test_missing_db_returns_empty(self):
        self.assertEqual(agy_matches(os.path.join(self.tmp, "nope.db"), cwd=self.tmp, since=0, first_message="hi"), [])


if __name__ == "__main__":
    unittest.main()
