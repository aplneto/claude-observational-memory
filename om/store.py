"""Per-project SQLite store.

Tiers:
  observations  status active|dropped        (thread-scoped; dropped = tombstone, still searchable)
  reflections   status active|archived       (thread-scoped while active; archived = long-term,
                                              searchable from every thread in the project)

A *thread* is one continuous memory line. It survives /clear (new session id, same Claude
process) and compaction; a fresh `claude` start begins a new thread. `claude --resume`
re-joins the thread the resumed session belonged to.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
from pathlib import Path

from .config import project_dir

SCHEMA = """
CREATE TABLE IF NOT EXISTS threads(
  id TEXT PRIMARY KEY, created_at REAL, raw_since_reflect INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS sessions(
  session_id TEXT PRIMARY KEY, thread_id TEXT, transcript_path TEXT,
  observed_offset INTEGER DEFAULT 0, warned_ratio REAL DEFAULT 0, started_at REAL);
CREATE TABLE IF NOT EXISTS observations(
  id TEXT PRIMARY KEY, thread_id TEXT, content TEXT, ts TEXT, relevance TEXT,
  sources TEXT, tokens INTEGER, status TEXT DEFAULT 'active', created_at REAL);
CREATE TABLE IF NOT EXISTS reflections(
  id TEXT PRIMARY KEY, thread_id TEXT, content TEXT, supporting TEXT, tokens INTEGER,
  status TEXT DEFAULT 'active', created_at REAL, archived_at REAL, restored_count INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS obs_thread ON observations(thread_id, status);
CREATE INDEX IF NOT EXISTS refl_thread ON reflections(thread_id, status);
CREATE VIRTUAL TABLE IF NOT EXISTS obs_fts USING fts5(id UNINDEXED, content);
CREATE VIRTUAL TABLE IF NOT EXISTS refl_fts USING fts5(id UNINDEXED, content);
"""


def new_id(*parts: str) -> str:
    h = hashlib.sha1("\x1f".join(parts + (str(time.time_ns()), str(os.getpid()))).encode())
    return h.hexdigest()[:12]


def est_tokens(text: str) -> int:
    return max(1, len(text) // 4)


class Store:
    def __init__(self, root: str):
        self.root = root
        self.path: Path = project_dir(root) / "om.db"
        self.db = sqlite3.connect(self.path, timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)

    def close(self):
        self.db.close()

    # ---- threads / sessions -------------------------------------------------
    def new_thread(self) -> str:
        tid = new_id("thread", self.root)
        with self.db:
            self.db.execute("INSERT INTO threads(id, created_at) VALUES(?,?)", (tid, time.time()))
        return tid

    def session(self, session_id: str) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM sessions WHERE session_id=?", (session_id,)).fetchone()

    def bind_session(self, session_id: str, thread_id: str, transcript_path: str | None):
        with self.db:
            self.db.execute(
                "INSERT INTO sessions(session_id, thread_id, transcript_path, started_at) VALUES(?,?,?,?) "
                "ON CONFLICT(session_id) DO UPDATE SET thread_id=excluded.thread_id, "
                "transcript_path=COALESCE(excluded.transcript_path, sessions.transcript_path)",
                (session_id, thread_id, transcript_path, time.time()))

    def set_observed(self, session_id: str, offset: int):
        with self.db:
            self.db.execute("UPDATE sessions SET observed_offset=? WHERE session_id=?", (offset, session_id))

    def set_warned(self, session_id: str, ratio: float):
        with self.db:
            self.db.execute("UPDATE sessions SET warned_ratio=? WHERE session_id=?", (ratio, session_id))

    def add_raw_since_reflect(self, thread_id: str, n: int, reset: bool = False):
        with self.db:
            if reset:
                self.db.execute("UPDATE threads SET raw_since_reflect=0 WHERE id=?", (thread_id,))
            else:
                self.db.execute("UPDATE threads SET raw_since_reflect=raw_since_reflect+? WHERE id=?",
                                (n, thread_id))

    def raw_since_reflect(self, thread_id: str) -> int:
        r = self.db.execute("SELECT raw_since_reflect FROM threads WHERE id=?", (thread_id,)).fetchone()
        return r[0] if r else 0

    # ---- observations -------------------------------------------------------
    def add_observations(self, thread_id: str, obs: list[dict]) -> list[str]:
        ids = []
        with self.db:
            for o in obs:
                oid = new_id("obs", thread_id, o["content"])
                self.db.execute(
                    "INSERT INTO observations(id, thread_id, content, ts, relevance, sources, tokens, created_at) "
                    "VALUES(?,?,?,?,?,?,?,?)",
                    (oid, thread_id, o["content"], o["ts"], o["relevance"], json.dumps(o["sources"]),
                     est_tokens(o["content"]), time.time()))
                self.db.execute("INSERT INTO obs_fts(id, content) VALUES(?,?)", (oid, o["content"]))
                ids.append(oid)
        return ids

    def observations(self, thread_id: str, status: str = "active") -> list[sqlite3.Row]:
        return self.db.execute(
            "SELECT * FROM observations WHERE thread_id=? AND status=? ORDER BY created_at, rowid",
            (thread_id, status)).fetchall()

    def drop_observations(self, thread_id: str, ids: list[str]) -> int:
        with self.db:
            cur = self.db.executemany(
                "UPDATE observations SET status='dropped' WHERE id=? AND thread_id=? AND status='active'",
                [(i, thread_id) for i in ids])
        return cur.rowcount

    # ---- reflections --------------------------------------------------------
    def add_reflections(self, thread_id: str, refl: list[dict]) -> list[str]:
        ids = []
        with self.db:
            for r in refl:
                rid = new_id("refl", thread_id, r["content"])
                self.db.execute(
                    "INSERT INTO reflections(id, thread_id, content, supporting, tokens, created_at) "
                    "VALUES(?,?,?,?,?,?)",
                    (rid, thread_id, r["content"], json.dumps(r["supporting"]), est_tokens(r["content"]),
                     time.time()))
                self.db.execute("INSERT INTO refl_fts(id, content) VALUES(?,?)", (rid, r["content"]))
                ids.append(rid)
        return ids

    def reflections(self, thread_id: str, status: str = "active") -> list[sqlite3.Row]:
        return self.db.execute(
            "SELECT * FROM reflections WHERE thread_id=? AND status=? ORDER BY created_at, rowid",
            (thread_id, status)).fetchall()

    def archive_reflections(self, thread_id: str, ids: list[str]) -> int:
        with self.db:
            cur = self.db.executemany(
                "UPDATE reflections SET status='archived', archived_at=? "
                "WHERE id=? AND thread_id=? AND status='active'",
                [(time.time(), i, thread_id) for i in ids])
        return cur.rowcount

    def restore_reflections(self, thread_id: str, ids: list[str]) -> list[str]:
        """Bring archived reflections (from any thread in the project) back into this thread."""
        restored = []
        with self.db:
            for i in ids:
                cur = self.db.execute(
                    "UPDATE reflections SET status='active', thread_id=?, archived_at=NULL, "
                    "restored_count=restored_count+1 WHERE id=? AND status='archived'", (thread_id, i))
                if cur.rowcount:
                    restored.append(i)
        return restored

    def coverage(self, thread_id: str) -> dict[str, int]:
        """How many active reflections cite each observation."""
        cov: dict[str, int] = {}
        for r in self.reflections(thread_id):
            for oid in json.loads(r["supporting"] or "[]"):
                cov[oid] = cov.get(oid, 0) + 1
        return cov

    def archived_count(self) -> int:
        return self.db.execute("SELECT count(*) FROM reflections WHERE status='archived'").fetchone()[0]

    # ---- lookup -------------------------------------------------------------
    def get(self, item_id: str) -> tuple[str, sqlite3.Row] | None:
        r = self.db.execute("SELECT * FROM observations WHERE id=?", (item_id,)).fetchone()
        if r:
            return "observation", r
        r = self.db.execute("SELECT * FROM reflections WHERE id=?", (item_id,)).fetchone()
        if r:
            return "reflection", r
        return None

    def search(self, thread_id: str | None, query: str, limit: int = 10) -> list[dict]:
        q = fts_query(query)
        if not q:
            return []
        out = []
        for row in self.db.execute(
                "SELECT r.*, bm25(refl_fts) AS score FROM refl_fts JOIN reflections r ON r.id=refl_fts.id "
                "WHERE refl_fts MATCH ? AND (r.status='archived' OR r.thread_id=?) ORDER BY score LIMIT ?",
                (q, thread_id or "", limit)):
            out.append({"kind": "reflection", **dict(row)})
        if thread_id:
            for row in self.db.execute(
                    "SELECT o.*, bm25(obs_fts) AS score FROM obs_fts JOIN observations o ON o.id=obs_fts.id "
                    "WHERE obs_fts MATCH ? AND o.thread_id=? ORDER BY score LIMIT ?",
                    (q, thread_id, limit)):
                out.append({"kind": "observation", **dict(row)})
        out.sort(key=lambda d: d["score"])
        return out[:limit]


def fts_query(text: str) -> str:
    """Turn free text into a forgiving FTS5 OR-query of quoted terms."""
    import re
    terms = [t for t in re.findall(r"[\w][\w.-]*", text.lower()) if len(t) > 1]
    stop = {"the", "and", "for", "what", "did", "was", "why", "how", "with", "that", "this", "about", "we", "do"}
    terms = [t for t in terms if t not in stop][:16]
    return " OR ".join('"' + t.replace('"', "") + '"' for t in terms)
