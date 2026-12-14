import hashlib
import json
import re
import sqlite3
import uuid
from pathlib import Path
from typing import Dict, List, Tuple

from app.config import settings
from app.schemas import ChildChunk, ParentChunk, RawWebRecord

BOILERPLATE_MARKERS = [
    r"\nCategory\s*\nList",
    r"\nWhy AU\b",
    r"\nBank anywhere anytime",
    r"\nDownload AU 0101",
    r"\n©\s*Copyright",
    r"\nFrequently Asked Questions\s*\nView All",
]


class StructureChunker:
    def __init__(
        self,
        parent_db_path: Path = settings.PARENT_DB_PATH,
        chunk_size: int = settings.CHILD_CHUNK_SIZE,
        chunk_overlap: int = settings.CHILD_CHUNK_OVERLAP,
    ):
        self.parent_db_path = parent_db_path
        self.parent_db_path.parent.mkdir(parents=True, exist_ok=True)
        self.chunk_size = chunk_size
        self.chunk_overlap = chunk_overlap
        self._init_parent_db()

    def _init_parent_db(self) -> None:
        with sqlite3.connect(self.parent_db_path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS parent_chunks (
                    parent_id TEXT PRIMARY KEY,
                    record_id TEXT NOT NULL,
                    url TEXT NOT NULL,
                    base_url TEXT NOT NULL,
                    category TEXT NOT NULL,
                    sub_topic TEXT NOT NULL,
                    title TEXT NOT NULL,
                    full_text TEXT NOT NULL,
                    documents_json TEXT NOT NULL
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_parent_record_id ON parent_chunks(record_id)")
            conn.commit()

    @staticmethod
    def strip_boilerplate(text: str) -> str:
        cleaned = text
        for pattern in BOILERPLATE_MARKERS:
            match = re.search(pattern, cleaned, flags=re.IGNORECASE)
            if match:
                cleaned = cleaned[: match.start()]
        return cleaned.strip()

    @staticmethod
    def is_stub(cleaned_text: str, title: str, sub_topic: str) -> bool:
        body = re.sub(r"^Page:.*?\| Section:.*?\n+", "", cleaned_text, flags=re.MULTILINE)
        body = re.sub(r"[-=]{3,}", "", body)
        body = body.replace(title, "").replace(sub_topic, "")
        body = re.sub(r"\s+", " ", body).strip()
        return len(body) < 40

    def split_markdown_sections(self, text: str) -> List[str]:
        sections = re.split(r"\n(?=#{1,4}\s+|[^\n]+\n[=-]{3,}\n)", text)
        chunks: List[str] = []
        current = ""

        for sec in sections:
            sec = sec.strip()
            if not sec:
                continue

            if len(current) + len(sec) + 2 <= self.chunk_size:
                current = f"{current}\n\n{sec}".strip()
            else:
                if current:
                    chunks.append(current)
                if len(sec) <= self.chunk_size:
                    current = sec
                else:
                    start = 0
                    step = max(1, self.chunk_size - self.chunk_overlap)
                    while start < len(sec):
                        chunks.append(sec[start : start + self.chunk_size].strip())
                        start += step
                    current = ""

        if current:
            chunks.append(current)
        return chunks

    def chunk_records(
        self, records: List[RawWebRecord]
    ) -> Tuple[List[ParentChunk], List[ChildChunk], Dict[str, Tuple[RawWebRecord, List[str]]], int]:
        parents: List[ParentChunk] = []
        children: List[ChildChunk] = []
        record_point_map: Dict[str, Tuple[RawWebRecord, List[str]]] = {}
        dropped_stubs = 0

        for rec in records:
            title = rec.title.strip()
            category = rec.category.strip() or "general"
            sub_topic = rec.sub_topic.strip()
            url = rec.url.strip()
            base_url = url.split("#")[0]

            cleaned_md = self.strip_boilerplate(rec.content_markdown)
            if self.is_stub(cleaned_md, title, sub_topic):
                dropped_stubs += 1
                record_point_map[rec.record_id] = (rec, [])
                continue

            body_only = re.sub(r"^Page:.*?\| Section:.*?\n+", "", cleaned_md).strip()
            context_header = f"[Page: {title} | Category: {category} | Section: {sub_topic}]"
            parent_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"parent::{rec.record_id}"))

            parents.append(
                ParentChunk(
                    parent_id=parent_id,
                    record_id=rec.record_id,
                    url=url,
                    base_url=base_url,
                    category=category,
                    sub_topic=sub_topic,
                    title=title,
                    full_text=f"{context_header}\n{body_only}",
                    documents=rec.documents,
                )
            )

            is_anchor_section = "#" in url
            if is_anchor_section and len(body_only) <= int(self.chunk_size * 1.5):
                pieces = [body_only]
            else:
                pieces = self.split_markdown_sections(body_only)

            point_ids: List[str] = []
            for idx, piece in enumerate(pieces):
                full_text = f"{context_header}\n{piece}"
                point_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{rec.record_id}::{idx}"))
                point_ids.append(point_id)

                children.append(
                    ChildChunk(
                        point_id=point_id,
                        parent_id=parent_id,
                        record_id=rec.record_id,
                        chunk_index=idx,
                        url=url,
                        base_url=base_url,
                        category=category,
                        sub_topic=sub_topic,
                        title=title,
                        text=full_text,
                        documents=rec.documents,
                        content_hash=hashlib.sha256(full_text.encode("utf-8")).hexdigest()[:16],
                        lastmod=rec.lastmod,
                    )
                )

            record_point_map[rec.record_id] = (rec, point_ids)

        return parents, children, record_point_map, dropped_stubs

    def sync_parent_db(self, parents: List[ParentChunk], record_ids_to_clear: List[str]) -> None:
        with sqlite3.connect(self.parent_db_path) as conn:
            if record_ids_to_clear:
                conn.executemany(
                    "DELETE FROM parent_chunks WHERE record_id = ?",
                    [(rid,) for rid in set(record_ids_to_clear)],
                )
            for p in parents:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO parent_chunks
                    (parent_id, record_id, url, base_url, category, sub_topic, title, full_text, documents_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        p.parent_id,
                        p.record_id,
                        p.url,
                        p.base_url,
                        p.category,
                        p.sub_topic,
                        p.title,
                        p.full_text,
                        json.dumps(p.documents, ensure_ascii=False),
                    ),
                )
            conn.commit()