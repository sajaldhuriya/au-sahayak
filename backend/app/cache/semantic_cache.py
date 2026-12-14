import json
import math
import sqlite3
import time
import uuid
from contextlib import closing
from functools import lru_cache
from pathlib import Path
from typing import Any

from fastembed import TextEmbedding
from pydantic import BaseModel

from app.config import settings


def _cosine_sim(a: list[float], b: list[float]) -> float:
    if len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    length = math.sqrt(sum(x * x for x in a) * sum(y * y for y in b))
    return dot / length if length else 0.0


class CachedResponse(BaseModel):
    cache_id: str
    query: str
    answer: str
    citations: list[dict[str, Any]]
    similarity: float
    hit_count: int


class SemanticCache:
    """SQLite-backed cache for repeatable public AU Bank answers."""

    def __init__(
        self,
        db_path: Path | None = None,
        dense_model: TextEmbedding | None = None,
        similarity_threshold: float = 0.94,
        ttl_seconds: int = 86400,
    ):
        self.db_path = db_path or settings.CACHE_DB_PATH
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.dense_model = dense_model if dense_model is not None else TextEmbedding(model_name=settings.DENSE_MODEL_NAME)
        self._lookup_embedding = lru_cache(maxsize=128)(self._embed)
        self.similarity_threshold = similarity_threshold
        self.ttl_seconds = ttl_seconds
        self._init_db()

    def _init_db(self) -> None:
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS semantic_cache (
                    cache_id TEXT PRIMARY KEY, normalized_url TEXT NOT NULL, query_text TEXT NOT NULL,
                    embedding_json TEXT NOT NULL, answer_text TEXT NOT NULL, citations_json TEXT NOT NULL,
                    hit_count INTEGER NOT NULL DEFAULT 1, created_at REAL NOT NULL, scope TEXT NOT NULL DEFAULT ''
                )
            """)
            if "scope" not in {column[1] for column in conn.execute("PRAGMA table_info(semantic_cache)")}:
                conn.execute("ALTER TABLE semantic_cache ADD COLUMN scope TEXT NOT NULL DEFAULT ''")
            conn.execute("""
                CREATE INDEX IF NOT EXISTS semantic_cache_scope
                ON semantic_cache (scope, normalized_url, created_at)
            """)
            conn.execute("CREATE TABLE IF NOT EXISTS semantic_cache_revision (id INTEGER PRIMARY KEY, revision TEXT NOT NULL)")
            conn.execute("INSERT OR IGNORE INTO semantic_cache_revision VALUES (1, ?)", (uuid.uuid4().hex,))

    def revision(self) -> str:
        with closing(sqlite3.connect(self.db_path)) as conn:
            return conn.execute("SELECT revision FROM semantic_cache_revision WHERE id = 1").fetchone()[0]

    @staticmethod
    def _norm_url(url: str | None) -> str:
        return url.split("#")[0].strip().rstrip("/").lower() if url else ""

    @staticmethod
    def _norm_query(query: str) -> str:
        return " ".join(query.casefold().split())

    def _embed(self, text: str) -> list[float]:
        return next(self.dense_model.embed([text])).tolist()

    def lookup(
        self, query: str, current_url: str | None = None, *, scope: str = "", revision: str | None = None,
    ) -> CachedResponse | None:
        norm_url = self._norm_url(current_url)
        query_key = self._norm_query(query)
        cutoff = time.time() - self.ttl_seconds
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            if revision is not None and conn.execute(
                "SELECT revision FROM semantic_cache_revision WHERE id = 1"
            ).fetchone()[0] != revision:
                return None
            row = conn.execute("""
                SELECT cache_id, query_text, answer_text, citations_json, hit_count
                FROM semantic_cache WHERE scope = ? AND normalized_url = ? AND query_text = ? AND created_at >= ?
                ORDER BY created_at DESC LIMIT 1
            """, (scope, norm_url, query_key, cutoff)).fetchone()
            similarity = 1.0
            if row is None:
                rows = conn.execute("""
                    SELECT cache_id, query_text, answer_text, citations_json, hit_count, embedding_json
                    FROM semantic_cache WHERE scope = ? AND normalized_url = ? AND created_at >= ?
                    ORDER BY created_at DESC
                """, (scope, norm_url, cutoff)).fetchall()
                if not rows:
                    return None
                query_vector = self._lookup_embedding(query_key)
                similarity, row = max(
                    ((_cosine_sim(query_vector, json.loads(item[5])), item) for item in rows),
                    key=lambda pair: pair[0],
                )
                if similarity < self.similarity_threshold:
                    return None
            hits = conn.execute("""
                UPDATE semantic_cache SET hit_count = hit_count + 1 WHERE cache_id = ?
                RETURNING hit_count
            """, (row[0],)).fetchone()
            if hits is None:
                return None
            return CachedResponse(
                cache_id=row[0], query=row[1], answer=row[2], citations=json.loads(row[3]),
                similarity=round(similarity, 4), hit_count=hits[0],
            )

    def store(
        self, query: str, answer: str, citations: list[dict[str, Any]], current_url: str | None = None,
        *, scope: str = "", revision: str | None = None,
    ) -> None:
        query_key = self._norm_query(query)
        if not query_key or not answer.strip():
            return
        vec = self._embed(query_key)
        now = time.time()
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            if revision is not None and conn.execute(
                "SELECT revision FROM semantic_cache_revision WHERE id = 1"
            ).fetchone()[0] != revision:
                return
            conn.execute("DELETE FROM semantic_cache WHERE created_at < ?", (now - self.ttl_seconds,))
            conn.execute("""
                DELETE FROM semantic_cache WHERE scope = ? AND normalized_url = ? AND query_text = ?
            """, (scope, self._norm_url(current_url), query_key))
            conn.execute("""
                INSERT INTO semantic_cache
                    (cache_id, normalized_url, query_text, embedding_json, answer_text, citations_json, created_at, scope)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                uuid.uuid4().hex, self._norm_url(current_url), query_key,
                json.dumps(vec), answer, json.dumps(citations), now, scope,
            ))

    def clear(self) -> int:
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            removed = conn.execute("DELETE FROM semantic_cache").rowcount
            conn.execute("UPDATE semantic_cache_revision SET revision = ? WHERE id = 1", (uuid.uuid4().hex,))
            return removed

    def stats(self) -> dict[str, int]:
        with closing(sqlite3.connect(self.db_path)) as conn:
            count, hits = conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(hit_count), 0) FROM semantic_cache"
            ).fetchone()
        return {"cached_entries": count, "total_cache_hits": hits}
