import hashlib
import logging
from collections import Counter, defaultdict
from contextlib import closing
from urllib.parse import urlsplit
import json
import re
import sqlite3
import uuid
from pathlib import Path
from typing import Dict, List, Tuple

from app.config import settings
from app.schemas import ChildChunk, ParentChunk, RawWebRecord

# The previous cleaner discarded everything from this point. Only inspect
# that region for extra widgets, leaving previously indexed prose intact.
_WIDGET_START = re.compile(
    r"^(?:Category\s*\nList|Why AU\b|Bank anywhere anytime|Download AU 0101|"
    r"©\s*Copyright|Frequently Asked Questions\s*\nView All)", re.I | re.M
)


def cleaning_revision(text: str) -> str | None:
    first = _WIDGET_START.search(text)
    if not first:
        return None
    previous = text[:first.start()].strip() if first.start() else text.strip()
    cleaned = StructureChunker.strip_boilerplate(text)
    if previous != cleaned:
        return hashlib.sha256(cleaned.encode()).hexdigest()
    return None


# Match complete UI components. Never consume an arbitrary section up to the
# next heading: even plain text and list items can contain product conditions.
_RULE = r"(?:[-=]{3,}\n)?"
_COMPONENTS = [
    r"Category\nList\n(?:Showing results for\n)?(?:No results found\n)?"
    r"(?:#{1,6} [^\n]+\n[\d,]+ Articles?\n)+",
    rf"(?:AU )?Blogs\n{_RULE}(?:### [^\n]+\n\d+ min read[^\n]*\n)+",
    rf"Why AU\??\n{_RULE}"
    r"(?:\* ### (?:National presence|Get a bit more|Visit branches without the wait|"
    r"Superfast app|Sustained growth)\n(?![#*])[^?\n]{1,140}\.\n)+",
    rf"(?:### )?Bank anywhere anytime, on the AU 0101\nmobile app\n{_RULE}"
    r"(?:\* [^?\n]{1,60}\n){0,5}Download the app\n"
    r"(?:[\d,+.]+ lakh customers bank(?:ing)? on (?:the )?app\n)?",
    rf"More from the world of AU\n{_RULE}### Home Loans\n[^?\n]{{1,100}}\n"
    r"### Loans Against Vehicle\n[^?\n]{1,100}\n### Credit Cards\n"
    r"Our range of cards for your range of needs\n",
    rf"(?:### )?Our range of cards for your range of needs\n{_RULE}"
    r"(?:\* (?:Xpress EMI|Silverspoon Dining Program|[\d,+]+ exclusive AU Rewardz)\n)*",
    rf"(?:(?:### )?Great things are best enjoyed together\n{_RULE})?Refer this account to your friends and family\.\n",
    r"Expand\n(?=Category\nList\n|#{1,6} )",
    r"Fees & charges\nProduct features\nStatement and payment\nLost/stolen/damaged card\nGeneral Queries\n",
    rf"Not sure which product is right for you\?\n{_RULE}### Customer support\n",
    r"(?:Download AU 0101 - Digital Banking app\n)?©\s*Copyright[^\n]*\n"
    r"(?:Disclaimer\n)?(?:Privacy Policy\n)?(?:[↑✕]\n)?",
    r"Download AU 0101 - Digital Banking app\n",
]
_NAVIGATION = re.compile(r"^(?:" + "|".join(_COMPONENTS) + ")", re.I | re.M)


def audit_coverage(records, parent_db_path=None):
    """Compare the full source inventory with persisted parents after publication.

    Missing peer topics are review hints, never evidence or an ingestion veto.
    """
    db = parent_db_path or settings.PARENT_DB_PATH
    if not db.is_file():
        return
    path = db.with_suffix(".coverage.json")
    try:
        with closing(sqlite3.connect(db)) as conn:
            indexed = dict(conn.execute("SELECT record_id, full_text FROM parent_chunks"))
        pages = defaultdict(list)
        for record in records:
            pages[record.url.split("#")[0].split("?")[0]].append(record)
        groups = defaultdict(list)
        findings = {}
        for url, rows in pages.items():
            missing = sum(r.record_id not in indexed for r in rows)
            if missing:
                findings[url] = {"unindexed_records": missing}
            if url.lower().endswith(".pdf"):
                continue
            route = urlsplit(url).path.strip("/").split("/")
            if len(route) < 2:
                continue
            # Compare section labels within the same website directory.
            labels = {" ".join(r.sub_topic.casefold().split()) for r in rows
                      if r.sub_topic.strip() and len(r.sub_topic) <= 90 and r.sub_topic != r.title}
            # A single record may hold an entire page with many nested sections.
            for record in rows:
                labels.update(" ".join(h.casefold().split()) for h in re.findall(
                    r"(?m)^#{1,6}[ \t]+([^\r\n]{2,90})$", record.content_markdown.replace("\r", "")))
            content = " ".join(indexed.get(r.record_id, "").casefold() for r in rows)
            groups[tuple(route[:-1])].append((url, labels, " ".join(content.split())))
        for siblings in groups.values():
            if len(siblings) < 4:
                continue
            counts = Counter(label for _, labels, _ in siblings for label in labels)
            common = {label for label, count in counts.items() if count >= 0.6 * len(siblings)}
            for url, _, content in siblings:
                absent = sorted(label for label in common if label not in content)
                if absent:
                    findings.setdefault(url, {})["peer_sections_to_check"] = absent
                if not content:
                    findings.setdefault(url, {})["no_indexed_content"] = True
        summary = {"pages": len(pages), "records": len(records),
                   "unindexed_records": sum(v.get("unindexed_records", 0) for v in findings.values()),
                   "pages_to_check": len(findings), "findings": findings}
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
        logging.getLogger(__name__).info("Coverage audit: %d pages to check in %s", len(findings), path)
    except (OSError, sqlite3.Error, ValueError) as exc:
        logging.getLogger(__name__).warning("Coverage audit unavailable (%s)", type(exc).__name__)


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
        self.tokenizer = None
        self.token_limit = 512
        self._init_parent_db()

    def use_encoder(self, encoder):
        """Clone the tokenizer so counting cannot change embedding behavior."""
        from tokenizers import Tokenizer
        source = getattr(getattr(encoder, "model", None), "tokenizer", None)
        if isinstance(source, Tokenizer):
            self.token_limit = min(512, (source.truncation or {}).get("max_length", 512))
            self.tokenizer = Tokenizer.from_str(source.to_str())
            self.tokenizer.no_truncation()
            self.tokenizer.no_padding()

    @staticmethod
    def boundary(text, limit):
        # Keep complete rows, paragraphs and sentences together when possible.
        if len(text) <= limit:
            return len(text)
        start = limit // 2
        for pattern in (r"\n[ \t]*\n", r"\n", r"[.!?।](?=\s)", r"\s"):
            matches = list(re.finditer(pattern, text[start:limit + 1]))
            for match in reversed(matches):
                if start + match.end() <= limit:
                    return start + match.end()
        return limit

    def advance(self, text, end):
        start = end - min(end // 5, self.chunk_overlap)
        if settings.AU_SECTION_CHUNKING:
            # Don't start the next window halfway through a number or word.
            if start and not text[start - 1].isspace():
                match = re.search(r"\s+", text[start:end])
                start = start + match.end() if match else end
        return text[start:].strip()

    def fit(self, header, piece):
        if self.tokenizer is None:
            yield piece
            return
        while piece:
            encoded = self.tokenizer.encode(header + "\n" + piece)
            if len(encoded.ids) <= self.token_limit:
                yield piece
                break
            end = encoded.offsets[self.token_limit - 2][1] - len(header) - 1
            if end <= 0:
                raise ValueError("Chunk header exceeds the encoder budget")
            boundary = max(piece.rfind("\n", end // 2, end), piece.rfind(" ", end // 2, end))
            end = self.boundary(piece, end) if settings.AU_SECTION_CHUNKING else (boundary if boundary > 0 else end)
            while end and len(self.tokenizer.encode(header + "\n" + piece[:end]).ids) > self.token_limit:
                end -= 1
            if not end:
                raise ValueError("No text fits in the encoder budget")
            yield piece[:end].strip()
            piece = self.advance(piece, end)

    def _init_parent_db(self) -> None:
        with closing(sqlite3.connect(self.parent_db_path)) as conn, conn:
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
        first = _WIDGET_START.search(text)
        if not first:
            return text.strip()
        prefix = text[:first.start()]
        tail = text[first.start():].replace("\r\n", "\n")
        cleaned = _NAVIGATION.sub("", tail.rstrip("\n") + "\n")
        return re.sub(
            r"^(Frequently Asked Questions(?: \(FAQs\))?\n(?:[-=]{3,}\n)?)View All\n",
            r"\1", prefix + cleaned, flags=re.I | re.M,
        ).strip()

    @staticmethod
    def is_stub(cleaned_text: str, title: str, sub_topic: str) -> bool:
        body = re.sub(r"^Page:.*?\| Section:.*?\n+", "", cleaned_text, flags=re.MULTILINE)
        body = re.sub(r"[-=]{3,}", "", body)
        body = body.replace(title, "").replace(sub_topic, "")
        body = re.sub(r"\s+", " ", body).strip()
        return len(body) < 40 and not re.search(r"\?\s+\S|(?:₹|INR|Rs\.?)\s*\d|\d+(?:\.\d+)?%", body, re.I)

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
                elif settings.AU_SECTION_CHUNKING:
                    if self.chunk_size < 1 or self.chunk_overlap < 0:
                        raise ValueError("Invalid section chunking settings")
                    while sec:
                        end = self.boundary(sec, self.chunk_size)
                        chunks.append(sec[:end].strip())
                        if end >= len(sec):
                            break
                        sec = self.advance(sec, end)
                    current = ""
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

            pieces = list(dict.fromkeys(part for piece in pieces
                                        for part in self.fit(context_header, piece) if part))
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
        with closing(sqlite3.connect(self.parent_db_path)) as conn, conn:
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
