"""SQLite persistence. The only module that writes SQL; swap for Postgres/pgvector by reimplementing this class.

Deletion boundary: rows (and their embedding column) are deleted inside a transaction with
PRAGMA secure_delete=ON, so freed pages in the main DB file are zeroed. No history/audit table
keeps deleted values. Not covered: OS/filesystem remnants, backups, SSD wear levelling.
"""
import json
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts(
  id TEXT PRIMARY KEY, display_name TEXT NOT NULL,
  generation INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS memories(
  id TEXT PRIMARY KEY,
  account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
  category TEXT NOT NULL, subject_type TEXT NOT NULL, subject_id TEXT NOT NULL,
  scope TEXT NOT NULL, attribute TEXT NOT NULL, value TEXT NOT NULL,
  cardinality TEXT NOT NULL, text TEXT NOT NULL, topics TEXT NOT NULL,
  source_conversation_id TEXT, source_message_index INTEGER,
  observed_at TEXT NOT NULL, valid_until TEXT,
  version INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL, embedding BLOB);
CREATE INDEX IF NOT EXISTS ix_memories_account ON memories(account_id);
CREATE TABLE IF NOT EXISTS processed_events(
  account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
  conversation_id TEXT NOT NULL, last_message_index INTEGER NOT NULL,
  processed_at TEXT NOT NULL, PRIMARY KEY(account_id, conversation_id));
CREATE TABLE IF NOT EXISTS memory_controls(
  id TEXT PRIMARY KEY,
  account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
  kind TEXT NOT NULL, topic TEXT NOT NULL, embedding BLOB, created_at TEXT NOT NULL);
"""

MEMORY_FIELDS = ("category", "subject_type", "subject_id", "scope", "attribute", "value",
                 "cardinality", "text", "topics", "source_conversation_id", "source_message_index",
                 "observed_at", "valid_until")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _blob(v):
    return None if v is None else np.asarray(v, dtype=np.float32).tobytes()


def _row_to_memory(r: sqlite3.Row) -> dict:
    d = dict(r)
    d["topics"] = json.loads(d["topics"])
    emb = d.pop("embedding")
    d["_embedding"] = None if emb is None else np.frombuffer(emb, dtype=np.float32)
    return d


class StaleWrite(Exception):
    """Account generation changed (a delete happened) while a learning batch was in flight."""


class Store:
    def __init__(self, path: str):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        # ponytail: one connection + global lock; per-request connections/pool if throughput matters.
        self.conn = sqlite3.connect(path, check_same_thread=False, timeout=10, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.lock:
            self.conn.execute("PRAGMA foreign_keys=ON")
            self.conn.execute("PRAGMA secure_delete=ON")
            self.conn.executescript(SCHEMA)
            cols = {r[1] for r in self.conn.execute("PRAGMA table_info(accounts)")}
            if "forget_all_at" not in cols:  # migration for databases created before the audit fixes
                self.conn.execute("ALTER TABLE accounts ADD COLUMN forget_all_at TEXT")

    @contextmanager
    def tx(self):
        """BEGIN IMMEDIATE ... COMMIT; rolls back on any exception."""
        with self.lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                yield self.conn
                self.conn.execute("COMMIT")
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise

    def _q(self, sql, args=()):
        with self.lock:
            return self.conn.execute(sql, args).fetchall()

    # accounts -----------------------------------------------------------
    def ensure_account(self, account_id: str, display_name: str | None = None) -> None:
        with self.tx() as c:
            c.execute("INSERT OR IGNORE INTO accounts(id, display_name, created_at) VALUES(?,?,?)",
                      (account_id, display_name or account_id, now_iso()))

    def account_exists(self, account_id: str) -> bool:
        return bool(self._q("SELECT 1 FROM accounts WHERE id=?", (account_id,)))

    def list_accounts(self) -> list[dict]:
        return [dict(r) for r in self._q(
            "SELECT a.id, a.display_name, (SELECT COUNT(*) FROM memories m WHERE m.account_id=a.id) AS memory_count "
            "FROM accounts a ORDER BY a.created_at, a.id")]

    def generation(self, account_id: str) -> int:
        r = self._q("SELECT generation FROM accounts WHERE id=?", (account_id,))
        return r[0][0] if r else 0

    def forget_all_at(self, account_id: str) -> str | None:
        r = self._q("SELECT forget_all_at FROM accounts WHERE id=?", (account_id,))
        return r[0][0] if r else None

    @staticmethod
    def set_forget_all_at(c, account_id: str, at: str) -> None:
        c.execute("UPDATE accounts SET forget_all_at=? WHERE id=?", (at, account_id))

    @staticmethod
    def bump_generation(c, account_id: str) -> None:
        c.execute("UPDATE accounts SET generation = generation + 1 WHERE id=?", (account_id,))

    # memories -----------------------------------------------------------
    def list_memories(self, account_id: str) -> list[dict]:
        return [_row_to_memory(r) for r in self._q(
            "SELECT * FROM memories WHERE account_id=? ORDER BY category, observed_at", (account_id,))]

    def get_memory(self, account_id: str, memory_id: str) -> dict | None:
        r = self._q("SELECT * FROM memories WHERE account_id=? AND id=?", (account_id, memory_id))
        return _row_to_memory(r[0]) if r else None

    @staticmethod
    def insert_memory(c, account_id: str, fields: dict, embedding) -> str:
        mid = "m_" + uuid.uuid4().hex[:12]
        ts = now_iso()
        vals = [json.dumps(fields["topics"]) if k == "topics" else fields.get(k) for k in MEMORY_FIELDS]
        c.execute(f"INSERT INTO memories(id, account_id, {', '.join(MEMORY_FIELDS)}, created_at, updated_at, embedding) "
                  f"VALUES(?,?,{','.join('?' * len(MEMORY_FIELDS))},?,?,?)",
                  (mid, account_id, *vals, ts, ts, _blob(embedding)))
        return mid

    @staticmethod
    def update_memory(c, account_id: str, memory_id: str, fields: dict, embedding) -> bool:
        keys = [k for k in MEMORY_FIELDS if k in fields]
        vals = [json.dumps(fields[k]) if k == "topics" else fields[k] for k in keys]
        sets = ", ".join(f"{k}=?" for k in keys)
        cur = c.execute(f"UPDATE memories SET {sets}, version=version+1, updated_at=?, embedding=? "
                        "WHERE account_id=? AND id=?",
                        (*vals, now_iso(), _blob(embedding), account_id, memory_id))
        return cur.rowcount == 1

    @staticmethod
    def delete_memories(c, account_id: str, memory_ids: list[str]) -> int:
        n = 0
        for mid in memory_ids:  # account_id in the WHERE clause enforces isolation
            n += c.execute("DELETE FROM memories WHERE account_id=? AND id=?", (account_id, mid)).rowcount
        return n

    @staticmethod
    def delete_by_source(c, account_id: str, conversation_id: str) -> int:
        return c.execute("DELETE FROM memories WHERE account_id=? AND source_conversation_id=?",
                         (account_id, conversation_id)).rowcount

    @staticmethod
    def delete_all_memories(c, account_id: str) -> int:
        return c.execute("DELETE FROM memories WHERE account_id=?", (account_id,)).rowcount

    # processed events (idempotency watermark per conversation) --------------
    def last_processed(self, account_id: str, conversation_id: str) -> int:
        r = self._q("SELECT last_message_index FROM processed_events WHERE account_id=? AND conversation_id=?",
                    (account_id, conversation_id))
        return r[0][0] if r else -1

    @staticmethod
    def mark_processed(c, account_id: str, conversation_id: str, last_index: int) -> None:
        c.execute("INSERT INTO processed_events(account_id, conversation_id, last_message_index, processed_at) "
                  "VALUES(?,?,?,?) ON CONFLICT(account_id, conversation_id) DO UPDATE SET "
                  "last_message_index=MAX(last_message_index, excluded.last_message_index), "
                  "processed_at=excluded.processed_at",
                  (account_id, conversation_id, last_index, now_iso()))

    # do-not-remember rules ------------------------------------------------
    def list_rules(self, account_id: str) -> list[dict]:
        out = []
        for r in self._q("SELECT * FROM memory_controls WHERE account_id=? ORDER BY created_at", (account_id,)):
            d = dict(r)
            emb = d.pop("embedding")
            d["_embedding"] = None if emb is None else np.frombuffer(emb, dtype=np.float32)
            out.append(d)
        return out

    @staticmethod
    def insert_rule(c, account_id: str, topic: str, embedding) -> str:
        rid = "r_" + uuid.uuid4().hex[:12]
        c.execute("INSERT INTO memory_controls(id, account_id, kind, topic, embedding, created_at) VALUES(?,?,?,?,?,?)",
                  (rid, account_id, "do_not_remember", topic, _blob(embedding), now_iso()))
        return rid

    def delete_rule(self, account_id: str, rule_id: str) -> bool:
        with self.tx() as c:
            return c.execute("DELETE FROM memory_controls WHERE account_id=? AND id=?",
                             (account_id, rule_id)).rowcount == 1

    # demo reset -----------------------------------------------------------
    def reset(self, account_id: str | None = None) -> None:
        with self.tx() as c:
            if account_id:
                c.execute("DELETE FROM accounts WHERE id=?", (account_id,))  # cascades
            else:
                for t in ("memories", "processed_events", "memory_controls", "accounts"):
                    c.execute(f"DELETE FROM {t}")
        with self.lock:
            self.conn.execute("VACUUM")
