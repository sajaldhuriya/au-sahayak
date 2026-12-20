import hashlib
import json
import sqlite3
from contextlib import closing, contextmanager, nullcontext
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Tuple

from app.config import settings
from app.ingestion.chunker import cleaning_revision
from app.ingestion.pdf_extractor import load_source_documents
from app.schemas import DeltaBatch, RawWebRecord


class DeltaDetector:
    def __init__(self, state_db_path: Path = settings.STATE_DB_PATH):
        self.state_db_path = state_db_path
        self.state_db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _init_db(self) -> None:
        with sqlite3.connect(self.state_db_path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS ingestion_state (
                    record_id TEXT PRIMARY KEY,
                    url TEXT NOT NULL,
                    content_hash TEXT NOT NULL,
                    point_ids_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.commit()

    @contextmanager
    def write_transaction(self):
        # Serialize CLI and API refreshes against the same ingestion state.
        with closing(sqlite3.connect(self.state_db_path, timeout=30)) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            yield conn

    @staticmethod
    def compute_hash(rec: RawWebRecord) -> str:
        revision = cleaning_revision(rec.content_markdown)
        canonical = json.dumps(
            {
                **({"cleaned_sha256": revision} if revision else {}),
                **({"chunking": ["sections-1", settings.CHILD_CHUNK_SIZE, settings.CHILD_CHUNK_OVERLAP]}
                   if settings.AU_SECTION_CHUNKING else {}),
                "url": rec.url.strip(),
                "category": rec.category.strip(),
                "sub_topic": rec.sub_topic.strip(),
                "title": rec.title.strip(),
                "content_markdown": rec.content_markdown.strip(),
                "documents": rec.documents,
            },
            sort_keys=True,
            ensure_ascii=False,
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def load_and_dedup(self, json_path: Path | None = None, *, progress=None) -> Tuple[int, List[RawWebRecord]]:
        target = json_path or (
            settings.RAW_JSON_PATH if settings.RAW_JSON_PATH.exists() else settings.FALLBACK_JSON_PATH
        )
        if not target.exists():
            raise FileNotFoundError(f"JSON file not found at {settings.RAW_JSON_PATH} or {settings.FALLBACK_JSON_PATH}")

        raw_list = json.loads(target.read_text(encoding="utf-8"))
        records = [RawWebRecord(**item) for item in raw_list]
        records.extend(load_source_documents(target, progress=progress) if progress else load_source_documents(target))
        deduped = {}
        ids = set()
        for rec in records:
            digest = self.compute_hash(rec)
            if digest in deduped:
                continue
            if rec.record_id in ids:
                rec.record_id += "-" + digest[:16]
            if rec.record_id in ids:
                raise ValueError("Duplicate record identity")
            ids.add(rec.record_id)
            rec.content_hash = digest
            deduped[digest] = rec

        return len(records), list(deduped.values())

    def detect_changes(
        self,
        records: List[RawWebRecord],
        full_rebuild: bool = False,
        *,
        connection: sqlite3.Connection | None = None,
    ) -> DeltaBatch:
        database = nullcontext(connection) if connection is not None else closing(sqlite3.connect(self.state_db_path))
        with database as conn:
            rows = conn.execute("SELECT record_id, content_hash, point_ids_json FROM ingestion_state").fetchall()

        stored: Dict[str, Tuple[str, List[str]]] = {
            row[0]: (row[1], json.loads(row[2])) for row in rows
        }

        incoming_ids = {rec.record_id for rec in records}
        to_upsert: List[RawWebRecord] = []
        stale_point_ids: List[str] = []
        unchanged_count = 0

        for rec in records:
            rec_hash = rec.content_hash or self.compute_hash(rec)
            if not full_rebuild and rec.record_id in stored:
                old_hash, old_points = stored[rec.record_id]
                if old_hash == rec_hash:
                    unchanged_count += 1
                    continue
                stale_point_ids.extend(old_points)
            elif full_rebuild and rec.record_id in stored:
                _, old_points = stored[rec.record_id]
                stale_point_ids.extend(old_points)

            to_upsert.append(rec)

        deleted_record_ids = [rid for rid in stored if rid not in incoming_ids]
        for rid in deleted_record_ids:
            stale_point_ids.extend(stored[rid][1])

        return DeltaBatch(
            to_upsert=to_upsert,
            deleted_record_ids=deleted_record_ids,
            stale_point_ids=list(set(stale_point_ids)),
            unchanged_count=unchanged_count,
            total_deduped=len(records),
        )

    def mark_committed(
        self,
        committed_records: Dict[str, Tuple[RawWebRecord, List[str]]],
        deleted_record_ids: List[str],
        *,
        connection: sqlite3.Connection | None = None,
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        database = nullcontext(connection) if connection is not None else closing(sqlite3.connect(self.state_db_path))
        with database as conn:
            if deleted_record_ids:
                conn.executemany(
                    "DELETE FROM ingestion_state WHERE record_id = ?",
                    [(rid,) for rid in deleted_record_ids],
                )
            for rid, (rec, point_ids) in committed_records.items():
                conn.execute(
                    """
                    INSERT INTO ingestion_state (record_id, url, content_hash, point_ids_json, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(record_id) DO UPDATE SET
                        url = excluded.url,
                        content_hash = excluded.content_hash,
                        point_ids_json = excluded.point_ids_json,
                        updated_at = excluded.updated_at
                    """,
                    (
                        rid,
                        rec.url,
                        rec.content_hash or self.compute_hash(rec),
                        json.dumps(point_ids),
                        now,
                    ),
                )
            if connection is None:
                conn.commit()
