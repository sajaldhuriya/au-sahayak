import json
import math
import re
import time
import unicodedata
import uuid
from functools import lru_cache
from pathlib import Path
from typing import Any

from fastembed import TextEmbedding
from pydantic import BaseModel

from app.config import settings
from app.operations import operational, postgres


# Collapse only equivalent question frames. Never remove arbitrary stop words,
# sort tokens, round amounts or substitute product names. If the rest differs,
# pay for a fresh retrieval rather than guess which differences matter.
_FRAMES = (
    ("procedure", re.compile(r"how (?:do i|can i|to) (.+)")),
    ("definition", re.compile(r"(?:what is|what's) (.+)")),
    ("requirements", re.compile(r"(?:what|which) documents (?:do i need|are required) (.+)")),
)
_POLITE = re.compile(r"^(?:please|kindly|कृपया|kripya)[, ]+")


@lru_cache(maxsize=512)
def _reuse_key(normalized_query: str) -> tuple[str, str]:
    """Preserve the ordered question body, including negation and symbols."""
    text = unicodedata.normalize("NFC", normalized_query).replace("’", "'")
    text = _POLITE.sub("", text).rstrip("?？। ").strip()
    proof = re.fullmatch(r"can i use (.+) for kyc|is (.+) an acceptable kyc document", text)
    if proof:
        return "kyc_document", proof[1] or proof[2]
    for frame, pattern in _FRAMES:
        match = pattern.fullmatch(text)
        if match:
            body = match[1]
            if frame == "procedure":
                body = re.sub(r"^top up (?=(?:my |a |the )?(?:fastag|wallet)\b)", "recharge ", body)
            return frame, body
    return "literal", text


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
    """Revision-scoped cache for repeatable public AU Bank answers."""

    def __init__(
        self,
        db_path: Path | None = None,
        dense_model: TextEmbedding | None = None,
        similarity_threshold: float = 0.94,
        ttl_seconds: int = 86400,
    ):
        self.db_path = db_path or settings.CACHE_DB_PATH
        self.dense_model = dense_model if dense_model is not None else TextEmbedding(model_name=settings.DENSE_MODEL_NAME)
        self._lookup_embedding = lru_cache(maxsize=128)(self._embed)
        self.similarity_threshold = similarity_threshold
        self.ttl_seconds = ttl_seconds
        self._init_db(self.db_path)

    @staticmethod
    def _init_db(path: Path) -> None:
        with operational(path, write="cache", wal=True) as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS semantic_cache (
                    cache_id TEXT PRIMARY KEY, normalized_url TEXT NOT NULL, query_text TEXT NOT NULL,
                    embedding_json TEXT NOT NULL, answer_text TEXT NOT NULL, citations_json TEXT NOT NULL,
                    hit_count INTEGER NOT NULL DEFAULT 0, created_at DOUBLE PRECISION NOT NULL, scope TEXT NOT NULL DEFAULT ''
                )
            """)
            if not postgres() and "scope" not in {column[1] for column in conn.execute("PRAGMA table_info(semantic_cache)")}:
                conn.execute("ALTER TABLE semantic_cache ADD COLUMN scope TEXT NOT NULL DEFAULT ''")
            conn.execute("""
                CREATE INDEX IF NOT EXISTS semantic_cache_scope
                ON semantic_cache (scope, normalized_url, created_at)
            """)
            conn.execute("CREATE TABLE IF NOT EXISTS semantic_cache_revision (id INTEGER PRIMARY KEY, revision TEXT NOT NULL)")
            conn.execute("INSERT INTO semantic_cache_revision VALUES (1, ?) ON CONFLICT(id) DO NOTHING", (uuid.uuid4().hex,))

    @classmethod
    def begin_refresh(cls, path: Path) -> str:
        """Fence all processes before the first index write, without loading a model."""
        cls._init_db(path)
        pending = "pending-" + uuid.uuid4().hex
        with operational(path, write="cache") as conn:
            conn.execute("DELETE FROM semantic_cache")
            conn.execute("UPDATE semantic_cache_revision SET revision = ? WHERE id = 1", (pending,))
        return pending

    @staticmethod
    def pending_refresh(path: Path) -> str | None:
        if not postgres() and not path.is_file():
            return None
        with operational(path) as conn:
            if not postgres() and not conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='semantic_cache_revision'"
            ).fetchone():
                return None
            row = conn.execute(
                "SELECT revision FROM semantic_cache_revision WHERE id=1 AND revision LIKE 'pending-%'"
            ).fetchone()
            return row[0] if row else None

    @staticmethod
    def finish_refresh(path: Path, pending: str) -> None:
        # A newer ingestion may already have started. Only release our own fence.
        if not pending.startswith("pending-"):
            raise ValueError("Expected pending cache revision")
        with operational(path, write="cache") as conn:
            conn.execute(
                "UPDATE semantic_cache_revision SET revision = ? WHERE id = 1 AND revision = ?",
                (uuid.uuid4().hex, pending),
            )

    @staticmethod
    def _available(conn, revision: str | None) -> bool:
        current = conn.execute("SELECT revision FROM semantic_cache_revision WHERE id = 1").fetchone()[0]
        return not current.startswith("pending-") and (revision is None or current == revision)

    def revision(self) -> str:
        with operational(self.db_path) as conn:
            return conn.execute("SELECT revision FROM semantic_cache_revision WHERE id = 1").fetchone()[0]

    @staticmethod
    def _norm_url(url: str | None) -> str:
        return url.split("#")[0].strip().rstrip("/").lower() if url else ""

    @staticmethod
    def _norm_query(query: str) -> str:
        return " ".join(query.casefold().split())

    def _embed(self, text: str) -> list[float]:
        # Embed the same conservative form used by the ordered eligibility
        # check. Product names, qualifiers, currencies and numbers remain.
        frame, body = _reuse_key(text)
        if frame == "kyc_document":
            text = f"Is {body} accepted for KYC?"
        elif frame == "procedure":
            text = f"How do I {body}?"
        return next(self.dense_model.embed([text])).tolist()

    def lookup(
        self, query: str, current_url: str | None = None, *, scope: str = "", revision: str | None = None,
    ) -> CachedResponse | None:
        norm_url = self._norm_url(current_url)
        query_key = self._norm_query(query)
        cutoff = time.time() - self.ttl_seconds
        with operational(self.db_path) as conn:
            if not self._available(conn, revision):
                return None
            row = conn.execute("""
                SELECT cache_id, query_text, answer_text, citations_json, hit_count
                FROM semantic_cache WHERE scope = ? AND normalized_url = ? AND query_text = ? AND created_at > ?
                ORDER BY created_at DESC LIMIT 1
            """, (scope, norm_url, query_key, cutoff)).fetchone()
            similarity = 1.0
            if row is None:
                key = _reuse_key(query_key)
                if not key[1]:
                    return None
                rows = conn.execute("""
                    SELECT cache_id, query_text, answer_text, citations_json, hit_count, embedding_json
                    FROM semantic_cache WHERE scope = ? AND normalized_url = ? AND created_at > ?
                    ORDER BY created_at DESC
                """, (scope, norm_url, cutoff))
                query_vector = None
                similarity = -1.0
                for candidate in rows:
                    if _reuse_key(candidate[1]) != key:
                        continue
                    if query_vector is None:
                        query_vector = self._lookup_embedding(query_key)
                    score = _cosine_sim(query_vector, json.loads(candidate[5]))
                    if math.isfinite(score) and score > similarity:
                        similarity, row = score, candidate
                if row is None or similarity < self.similarity_threshold:
                    return None
            return CachedResponse(
                cache_id=row[0], query=row[1], answer=row[2], citations=json.loads(row[3]),
                similarity=round(similarity, 4), hit_count=row[4],
            )

    def confirm_hit(self, cache_id: str, revision: str) -> bool:
        """Recheck freshness after classification, only counting selected answers."""
        with operational(self.db_path, write="cache") as conn:
            if not self._available(conn, revision):
                return False
            return conn.execute("""
                UPDATE semantic_cache SET hit_count = hit_count + 1
                WHERE cache_id = ? AND created_at > ?
            """, (cache_id, time.time() - self.ttl_seconds)).rowcount == 1

    def store(
        self, query: str, answer: str, citations: list[dict[str, Any]], current_url: str | None = None,
        *, scope: str = "", revision: str | None = None,
    ) -> None:
        query_key = self._norm_query(query)
        if not query_key or not answer.strip():
            return
        # Snapshot even for callers that don't pass a revision. Recheck under
        # the write lock so a slow embedding cannot resurrect an old answer.
        if revision is None:
            revision = self.revision()
        if revision.startswith("pending-"):
            return
        vec = self._embed(query_key)
        now = time.time()
        with operational(self.db_path, write="cache") as conn:
            if not self._available(conn, revision):
                return
            conn.execute("DELETE FROM semantic_cache WHERE created_at <= ?", (now - self.ttl_seconds,))
            conn.execute("""
                DELETE FROM semantic_cache WHERE scope = ? AND normalized_url = ? AND query_text = ?
            """, (scope, self._norm_url(current_url), query_key))
            conn.execute("""
                INSERT INTO semantic_cache
                    (cache_id, normalized_url, query_text, embedding_json, answer_text, citations_json, created_at, scope, hit_count)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0)
            """, (
                uuid.uuid4().hex, self._norm_url(current_url), query_key,
                json.dumps(vec), answer, json.dumps(citations), now, scope,
            ))

    def clear(self) -> int:
        with operational(self.db_path, write="cache") as conn:
            removed = conn.execute("DELETE FROM semantic_cache").rowcount
            # A manual clear or staff promotion must not reopen a partial index.
            conn.execute("UPDATE semantic_cache_revision SET revision = ? "
                         "WHERE id = 1 AND revision NOT LIKE 'pending-%'", (uuid.uuid4().hex,))
            return removed

    def stats(self) -> dict[str, int]:
        with operational(self.db_path) as conn:
            count, hits = conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(hit_count), 0) FROM semantic_cache WHERE created_at > ?",
                (time.time() - self.ttl_seconds,)
            ).fetchone()
        return {"cached_entries": count, "total_cache_hits": hits}
