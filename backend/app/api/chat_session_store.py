import hmac
import json
import secrets
import sqlite3
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from fastapi import HTTPException

from app.config import settings

SESSION_TTL = 30 * 60
TURN_TIMEOUT = 5 * 60
MAX_TURNS = 60


@dataclass(frozen=True)
class ReservedTurn:
    turn: dict
    session: dict
    previous_question: str | None
    created: bool
    support_choice: Literal["continue", "ticket"] | None = None


class SessionStore:
    def __init__(self, db_path: Path | None = None):
        self.db_path = db_path or settings.SESSION_DB_PATH
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            # Legacy records never had an owner. Start owned sessions in new tables.
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS widget_sessions (
                    id TEXT PRIMARY KEY, owner_hash TEXT NOT NULL, expires_at REAL NOT NULL,
                    page_key TEXT NOT NULL, language TEXT NOT NULL,
                    diagnostic_turns INTEGER NOT NULL DEFAULT 0,
                    diagnostic_notes TEXT NOT NULL DEFAULT '[]', history TEXT NOT NULL DEFAULT '[]'
                );
                CREATE INDEX IF NOT EXISTS widget_sessions_expiry ON widget_sessions (expires_at);
                CREATE TABLE IF NOT EXISTS widget_turns (
                    id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES widget_sessions(id) ON DELETE CASCADE,
                    idempotency_key TEXT NOT NULL, fingerprint TEXT NOT NULL,
                    question TEXT NOT NULL, page_key TEXT NOT NULL,
                    created_at REAL NOT NULL, status TEXT NOT NULL DEFAULT 'queued',
                    answer TEXT, failure_code TEXT,
                    UNIQUE(session_id, idempotency_key)
                );
                CREATE UNIQUE INDEX IF NOT EXISTS one_active_widget_turn
                ON widget_turns (session_id) WHERE status IN ('queued', 'processing');
            """)

    @contextmanager
    def connect(self, *, write: bool = False):
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            if write:
                conn.execute("BEGIN IMMEDIATE")
            yield conn

    @staticmethod
    def owned(conn, session_id: str, owner_hash: str) -> dict:
        row = conn.execute("SELECT * FROM widget_sessions WHERE id = ?", (session_id,)).fetchone()
        if not row or not hmac.compare_digest(row["owner_hash"], owner_hash):
            raise HTTPException(404, "not_found")
        if row["expires_at"] <= time.time():
            raise HTTPException(410, "session_expired")
        return dict(row)

    def create(self, owner_hash: str, page_key: str, language: str) -> dict:
        session_id = "s_" + secrets.token_urlsafe(24)
        now = time.time()
        with self.connect(write=True) as conn:
            # Give clients time to receive a 410 before old records are purged.
            conn.execute("DELETE FROM widget_sessions WHERE expires_at < ?", (now - SESSION_TTL,))
            conn.execute(
                "INSERT INTO widget_sessions (id, owner_hash, expires_at, page_key, language) VALUES (?, ?, ?, ?, ?)",
                (session_id, owner_hash, now + SESSION_TTL, page_key, language),
            )
            return self.owned(conn, session_id, owner_hash)

    def get(self, session_id: str, owner_hash: str) -> dict:
        with self.connect() as conn:
            return self.owned(conn, session_id, owner_hash)

    @staticmethod
    def require_idle(conn, session_id: str) -> None:
        conn.execute(
            """UPDATE widget_turns SET status = 'failed', failure_code = 'turn_interrupted'
               WHERE session_id = ? AND status IN ('queued', 'processing') AND created_at < ?""",
            (session_id, time.time() - TURN_TIMEOUT),
        )
        if conn.execute(
            "SELECT 1 FROM widget_turns WHERE session_id = ? AND status IN ('queued', 'processing')",
            (session_id,),
        ).fetchone():
            raise HTTPException(409, "turn_in_progress", headers={"Retry-After": "1"})

    def update(self, session_id: str, owner_hash: str, page_key: str | None, language: str | None) -> dict:
        with self.connect(write=True) as conn:
            self.owned(conn, session_id, owner_hash)
            self.require_idle(conn, session_id)
            conn.execute(
                "UPDATE widget_sessions SET page_key = COALESCE(?, page_key), language = COALESCE(?, language) WHERE id = ?",
                (page_key, language, session_id),
            )
            return self.owned(conn, session_id, owner_hash)

    def delete(self, session_id: str, owner_hash: str) -> None:
        with self.connect(write=True) as conn:
            self.owned(conn, session_id, owner_hash)
            self.require_idle(conn, session_id)
            conn.execute("DELETE FROM widget_sessions WHERE id = ?", (session_id,))

    def reserve(
        self, session_id: str, owner_hash: str, key: str, fingerprint: str,
        question: str, page_key: str, reply_to: str | None, *, use_previous: bool = False,
        support_choice: Literal["continue", "ticket"] | None = None,
    ) -> ReservedTurn:
        with self.connect(write=True) as conn:
            session = self.owned(conn, session_id, owner_hash)
            existing = conn.execute(
                "SELECT * FROM widget_turns WHERE session_id = ? AND idempotency_key = ?", (session_id, key)
            ).fetchone()
            if existing:
                if not hmac.compare_digest(existing["fingerprint"], fingerprint):
                    raise HTTPException(409, "idempotency_conflict")
                return ReservedTurn(dict(existing), session, None, False)
            if session["page_key"] != page_key:
                raise HTTPException(422, "page_context_mismatch")
            self.require_idle(conn, session_id)
            if support_choice:
                latest = conn.execute(
                    "SELECT id, page_key, answer FROM widget_turns WHERE session_id = ? AND status = 'complete' "
                    "ORDER BY rowid DESC LIMIT 1", (session_id,),
                ).fetchone()
                if (not latest or latest["id"] != reply_to or latest["page_key"] != page_key
                        or not json.loads(session["diagnostic_notes"])
                        or not any(action.get("type") == "support_choice" and action.get("choice") == support_choice
                                   for action in json.loads(latest["answer"])["answer"]["actions"])):
                    raise HTTPException(409, "support_choice_unavailable")
            previous = None
            if reply_to:
                previous = conn.execute(
                    """SELECT question, page_key, answer FROM widget_turns
                       WHERE id = ? AND session_id = ? AND status = 'complete'""",
                    (reply_to, session_id),
                ).fetchone()
                if not previous:
                    raise HTTPException(404, "not_found")
            elif use_previous:
                previous = conn.execute(
                    """SELECT question, page_key, answer FROM widget_turns
                       WHERE session_id = ? AND page_key = ? AND status = 'complete' AND question <> ''
                         AND json_extract(answer, '$.chat.intent') = 'faq_inquiry'
                       ORDER BY rowid DESC LIMIT 1""",
                    (session_id, page_key),
                ).fetchone()
            count = conn.execute("SELECT COUNT(*) FROM widget_turns WHERE session_id = ?", (session_id,)).fetchone()[0]
            if count >= MAX_TURNS:
                raise HTTPException(429, "turn_limit")
            turn_id = "t_" + secrets.token_urlsafe(24)
            created_at = time.time()
            conn.execute(
                """INSERT INTO widget_turns (id, session_id, idempotency_key, fingerprint, question, page_key, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (turn_id, session_id, key, fingerprint, question, page_key, created_at),
            )
            turn = {"id": turn_id, "question": question, "created_at": created_at, "status": "queued"}
            parent_question = None
            if previous and previous["page_key"] == page_key and previous["question"]:
                previous_answer = json.loads(previous["answer"])["chat"]
                if previous_answer["intent"] == "faq_inquiry":
                    parent_question = previous["question"]
            return ReservedTurn(turn, session, parent_question, True, support_choice)

    def start(self, turn_id: str) -> bool:
        with self.connect(write=True) as conn:
            return bool(conn.execute(
                """UPDATE widget_turns SET status = 'processing'
                   WHERE id = ? AND status = 'queued' AND created_at >= ?""",
                (turn_id, time.time() - TURN_TIMEOUT),
            ).rowcount)

    def finish(
        self, turn_id: str, session_id: str, answer: str, diagnostic_turns: int,
        diagnostic_notes: list, history: list,
    ) -> bool:
        with self.connect(write=True) as conn:
            updated = conn.execute(
                "UPDATE widget_turns SET status = 'complete', answer = ? WHERE id = ? AND status = 'processing'",
                (answer, turn_id),
            ).rowcount
            if updated:
                conn.execute(
                    "UPDATE widget_sessions SET diagnostic_turns = ?, diagnostic_notes = ?, history = ? WHERE id = ?",
                    (diagnostic_turns, json.dumps(diagnostic_notes), json.dumps(history[-20:]), session_id),
                )
            return bool(updated)

    def fail(self, turn_id: str) -> None:
        with self.connect(write=True) as conn:
            conn.execute(
                "UPDATE widget_turns SET status = 'failed', failure_code = 'turn_failed' WHERE id = ? AND status = 'processing'",
                (turn_id,),
            )

    def turns(self, session_id: str, owner_hash: str, *, turn_id: str | None = None,
              before: str | None = None, limit: int = 20) -> list[dict]:
        with self.connect() as conn:
            self.owned(conn, session_id, owner_hash)
            if turn_id:
                rows = conn.execute("SELECT * FROM widget_turns WHERE session_id = ? AND id = ?", (session_id, turn_id))
            elif before:
                cursor = conn.execute(
                    "SELECT rowid FROM widget_turns WHERE session_id = ? AND id = ?", (session_id, before)
                ).fetchone()
                if not cursor:
                    raise HTTPException(404, "not_found")
                rows = conn.execute(
                    "SELECT * FROM widget_turns WHERE session_id = ? AND rowid < ? ORDER BY rowid DESC LIMIT ?",
                    (session_id, cursor[0], limit),
                )
            else:
                rows = conn.execute(
                    "SELECT * FROM widget_turns WHERE session_id = ? ORDER BY rowid DESC LIMIT ?", (session_id, limit)
                )
            turns = [dict(row) for row in rows]
        for turn in turns:
            if turn["status"] in ("queued", "processing") and turn["created_at"] < time.time() - TURN_TIMEOUT:
                turn.update(status="failed", failure_code="turn_interrupted")
        return turns
