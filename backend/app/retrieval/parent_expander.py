import json
import re
import sqlite3
from functools import lru_cache
from contextlib import closing
from app.retrieval.calibration import matching_pages
from pathlib import Path
from time import perf_counter
from typing import Dict, List, Optional

from app.config import settings
from app.observability import checkpoint, event, ranked, measured
from app.retrieval.qdrant_hybrid import HybridSearcher
from app.retrieval.reranker import CrossEncoderReranker
from app.schemas import HydratedParent, RetrievalResponse, RetrievedChild, RetrievalTimings


SCHEDULE_QUERY = re.compile(
    r"\b(?:amb|aqb|fees?|charges?|balance|penalt(?:y|ies)|limits?|annual|shortfall|atm|debit card)\b", re.I,
)
ACCOUNT_NAMES_STOP = {"au", "savings", "saving", "account", "accounts", "for", "and"}
OVERVIEW_QUERY = re.compile(r"\b(?:types*|categories|kinds?|list|options|offerings|how many|number|count|catalog)\b", re.I)


def account_terms(text: str) -> set[str]:
    return set(re.findall(r"[a-z]+", text.lower())) - ACCOUNT_NAMES_STOP


@lru_cache(maxsize=4)
def _catalog_urls(path, stamp):
    with closing(sqlite3.connect(path)) as conn:
        return tuple(row[0] for row in conn.execute(
            "SELECT DISTINCT base_url FROM parent_chunks WHERE base_url LIKE 'https://%' ORDER BY base_url"))


class ParentExpander:
    def __init__(self, parent_db_path: Path = settings.PARENT_DB_PATH):
        self.parent_db_path = parent_db_path

    def named_pages(self, query):
        path = self.parent_db_path
        if not path.is_file():
            return []
        try:
            wal = Path(str(path) + "-wal")
            stamp = (path.stat().st_mtime_ns, wal.stat().st_mtime_ns if wal.exists() else 0)
            return matching_pages(query, _catalog_urls(path, stamp))
        except (OSError, sqlite3.Error, ValueError):
            event("retrieval.catalog", "unavailable")
            return []

    def hydrate(
        self,
        ranked_children: List[RetrievedChild],
        top_n: int = settings.FINAL_PARENT_TOP_N,
    ) -> List[HydratedParent]:
        if not ranked_children:
            return []

        # Deduplicate by parent_id while keeping the highest-scoring child per parent
        best_by_parent: Dict[str, RetrievedChild] = {}
        ordered_parent_ids: List[str] = []

        for child in ranked_children:
            pid = child.parent_id
            if not pid:
                continue
            if pid not in best_by_parent:
                best_by_parent[pid] = child
                ordered_parent_ids.append(pid)
            if len(ordered_parent_ids) >= top_n:
                break

        if not ordered_parent_ids or not self.parent_db_path.exists():
            return []

        placeholders = ",".join("?" for _ in ordered_parent_ids)
        query_sql = f"""
            SELECT parent_id, record_id, url, base_url, category, sub_topic, title, full_text, documents_json
            FROM parent_chunks
            WHERE parent_id IN ({placeholders})
        """

        with sqlite3.connect(self.parent_db_path) as conn:
            rows = conn.execute(query_sql, ordered_parent_ids).fetchall()

        parent_rows = {row[0]: row for row in rows}
        hydrated: List[HydratedParent] = []

        for pid in ordered_parent_ids:
            row = parent_rows.get(pid)
            child = best_by_parent[pid]
            if not row:
                continue

            final_score = child.rerank_score if child.rerank_score is not None else child.rrf_score
            hydrated.append(
                HydratedParent(
                    parent_id=row[0],
                    record_id=row[1],
                    url=row[2],
                    base_url=row[3],
                    category=row[4],
                    sub_topic=row[5],
                    title=row[6],
                    full_text=row[7],
                    matched_child_text=child.text,
                    documents=json.loads(row[8]) if row[8] else [],
                    score=round(float(final_score), 4),
                    is_page_match=child.is_page_match,
                )
            )

        return hydrated

    def matching_schedule_columns(self, query: str) -> list[HydratedParent]:
        if not SCHEDULE_QUERY.search(query) or not self.parent_db_path.exists():
            return []
        query_terms = account_terms(query)
        with sqlite3.connect(self.parent_db_path) as conn:
            rows = conn.execute(
                """SELECT parent_id, record_id, url, base_url, category, sub_topic, title, full_text, documents_json
                   FROM parent_chunks WHERE url LIKE '%.pdf#page=%' AND record_id LIKE '%&section=%'"""
            ).fetchall()
        matches = []
        for row in rows:
            heading = row[5]
            parts = [account_terms(part) for part in heading.split("/")]
            specificity = max((len(part) for part in parts if part and part <= query_terms), default=0)
            if specificity and re.search(r"\b(?:savings|salary|current|deposit)\b", heading, re.I):
                matches.append((specificity, row))
        matches.sort(key=lambda match: (-match[0], match[1][2], match[1][5]))
        return [
            HydratedParent(
                parent_id=row[0], record_id=row[1], url=row[2], base_url=row[3], category=row[4],
                sub_topic=row[5], title=row[6], full_text=row[7], matched_child_text="",
                documents=json.loads(row[8]), score=1.0,
            )
            for _, row in matches[:2]
        ]

    def matching_product_listings(self, query: str) -> list[HydratedParent]:
        if not OVERVIEW_QUERY.search(query) or not self.parent_db_path.exists():
            return []
        nouns = re.findall(r"\b(card|account)s?\b", query.lower())
        if not nouns:
            return []
        catalog_path = "cards" if nouns[0] == "card" else "account"
        with sqlite3.connect(self.parent_db_path) as conn:
            rows = conn.execute(
                """SELECT parent_id, record_id, url, base_url, category, sub_topic, title, full_text, documents_json
                   FROM parent_chunks WHERE url LIKE ? ORDER BY url LIMIT 2""",
                (f"%/apply-now/%/{catalog_path}",),
            ).fetchall()
        return [
            HydratedParent(
                parent_id=row[0], record_id=row[1], url=row[2], base_url=row[3], category=row[4],
                sub_topic=row[5], title=row[6], full_text=row[7], matched_child_text="",
                documents=json.loads(row[8]), score=1.0,
            ) for row in rows
        ]


class AUBankRetriever:
    """Facade combining HybridSearcher -> CrossEncoderReranker -> ParentExpander."""

    def __init__(self):
        self.searcher = HybridSearcher()
        self.reranker = CrossEncoderReranker()
        self.expander = ParentExpander()

    def retrieve(
        self,
        query: str,
        current_url: Optional[str] = None,
        category: Optional[str] = None,
        top_n: int = settings.FINAL_PARENT_TOP_N,
        original_query: str | None = None,
    ) -> RetrievalResponse:
        start = perf_counter()
        targets = self.expander.named_pages(query) if isinstance(self.expander, ParentExpander) else []
        children = self.searcher.search(
            query=query,
            current_url=current_url,
            category=category,
            top_k=settings.RRF_TOP_K,
            **({"target_urls": targets} if targets else {}),
        )
        if original_query and original_query.casefold().strip() != query.casefold().strip():
            # Score both lexical variants. Keep the original for spelling, numbers
            # and negations that a rewrite may have dropped.
            alternate = self.searcher.search(query=original_query, current_url=current_url,
                                             category=category, top_k=settings.RRF_TOP_K)
            by_id = {c.point_id: c for c in children}
            for child in alternate:
                by_id.setdefault(child.point_id, child)
            children = list(by_id.values())
        searched = perf_counter()
        ranked("hybrid", children)
        # The English cross-encoder scores the standalone query. Appending
        # another language here reduced recall on multilingual validation.
        checkpoint()
        reranked = measured("rerank", self.reranker.rerank, query, children)
        checkpoint()
        reranked_at = perf_counter()
        event("reranker", "active" if self.reranker.enabled and children else "skipped")
        ranked("reranked", reranked)
        parents = measured("hydrate", self.expander.hydrate, reranked,
                           max(top_n, len(reranked)) if targets else top_n)
        if targets:
            # Reserve space for each named page without overriding confidence or
            # excluding PDFs and other evidence from the global search.
            groups = [[p for p in parents if p.base_url.rstrip("/") == url
                       and p.score >= settings.RETRIEVAL_CONFIDENCE_THRESHOLD] for url in targets]
            preferred = [group[i] for i in range(2) for group in groups if i < len(group)]
            ids = {p.parent_id for p in preferred}
            parents = (preferred + [p for p in parents if p.parent_id not in ids])[:top_n]
            event("retrieval.product_scope", "matched" if preferred else "weak",
                  count=len(targets), selected=len(preferred))
        # Exact account labels in official PDF tables complement semantic retrieval of individual rows.
        schedule = self.expander.matching_schedule_columns(query)
        overview_query = f"{original_query} {query}" if original_query and original_query != query else query
        direct_sources = schedule or self.expander.matching_product_listings(overview_query)
        ranked("hydrated", parents)
        if direct_sources:
            ranked("pdf_priority" if schedule else "listing_priority", direct_sources)
            by_id = {parent.parent_id: parent for parent in parents}
            ordered = [by_id.get(parent.parent_id, parent) for parent in direct_sources]
            direct_ids = {parent.parent_id for parent in direct_sources}
            ordered.extend(parent for parent in parents if parent.parent_id not in direct_ids)
            parents = ordered[:top_n]

        ranks = {}
        for position, child in enumerate(children, 1):
            ranks.setdefault(child.parent_id, position)
        for parent in parents:
            parent.hybrid_rank = ranks.get(parent.parent_id)
        ranked("parents", parents)
        return RetrievalResponse(
            query=query,
            current_url=current_url,
            results=parents,
            timings=RetrievalTimings(
                hybrid_ms=(searched - start) * 1000,
                rerank_ms=(reranked_at - searched) * 1000,
                hydrate_ms=(perf_counter() - reranked_at) * 1000,
                child_count=len(children),
            ),
        )
