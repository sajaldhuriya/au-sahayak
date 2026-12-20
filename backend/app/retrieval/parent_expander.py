import json
import re
import sqlite3
from functools import lru_cache
from contextlib import closing
from app.retrieval.calibration import matching_pages, supporting_pages, terms
from app.retrieval.query_plan import plan, retry_query
from app.retrieval.fusion import fuse, shortlist, preserve_consensus
from pathlib import Path
from time import perf_counter
from typing import Dict, List, Optional

from app.config import settings
from app.observability import checkpoint, event, ranked, span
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
            urls = _catalog_urls(path, stamp)
            direct = matching_pages(query, urls)
            return list(dict.fromkeys(direct + supporting_pages(query, urls)))[:3]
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
            articles = {}
            for row in rows:
                match = re.search(r"#page=(\d+)$", row[2])
                if row[4] != "customer rights" or not match:
                    continue
                page = int(match[1])
                body = re.sub(r"\s+\b" + str(page) + r"\s*$", "", row[7]).strip()
                if not body or body.endswith((".", "?", "!", "।")):
                    continue
                following = conn.execute(
                    "SELECT full_text FROM parent_chunks WHERE record_id=? AND base_url=?",
                    (f"{row[3]}#page={page+1}&section=0", row[3])).fetchone()
                if following:
                    tail = re.sub(r"(?s)^.*?# Page \d+\s+(?:\d+\s+)?", "", following[0], count=1)
                    if re.match(r"[a-z]", tail):
                        end = re.search(r"(?<=\.)\s+(?=\d+\.\s|[A-Z]\.\d+ )", tail)
                        if end and end.start() <= 1000:
                            articles[row[2]] = body + " " + tail[:end.start()] + f"\n[Continued on page {page+1}]"
            for url in {r[2] for r in rows if r[4] == "blogs" and "/blogs/" in r[2]}:
                # Keep a short article's footnotes with its feature list. Never
                # carry eligibility between URLs or mix in other editions.
                parts = conn.execute(
                    "SELECT full_text FROM parent_chunks WHERE url=? AND category='blogs' ORDER BY rowid LIMIT 9",
                    (url,)).fetchall()
                combined = "\n\n".join(part[0] for part in parts)
                if len(parts) < 9 and len(combined) <= 2200:
                    articles[url] = combined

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
                    full_text=articles.get(row[2], row[7]),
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

    def schedule_row(self, url, query):
        from app.retrieval.calibration import terms
        facets = terms(query) - terms(url) - set("amount minimum maximum percentage fees fee charges charge".split())
        with closing(sqlite3.connect(self.parent_db_path.resolve().as_uri()+"?mode=ro", uri=True)) as conn:
            rows = conn.execute("""SELECT parent_id,record_id,url,base_url,category,sub_topic,title,
                                   full_text,documents_json FROM parent_chunks
                                   WHERE base_url=? ORDER BY url,parent_id""", (url,))
            for row in rows:
                text = row[7]
                if not re.search(r"(?i)schedule of charges", text):
                    continue
                if not any(facets & terms(line) and re.search(r"(?i)\b(fees?|charges?|rates?|limits?)\b",line)
                           for line in text.splitlines()):
                    continue
                return HydratedParent(parent_id=row[0],record_id=row[1],url=row[2],base_url=row[3],
                                      category=row[4],sub_topic=row[5],title=row[6],full_text=text,
                                      matched_child_text="",documents=json.loads(row[8] or "[]"),score=1.0)
        return None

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
                   FROM parent_chunks WHERE url LIKE ? ORDER BY url, parent_id""",
                (f"%/apply-now/%/{catalog_path}",),
            ).fetchall()
        # A catalog is supplemental evidence. URL order can otherwise promote
        # unrelated business listings over the requested personal products.
        def keywords(text):
            generic = {"account", "accounts", "card", "cards", "type", "types", "categories",
                       "kind", "kinds", "list", "options", "offerings", "number", "count",
                       "catalog", "many", "banking", "product", "products", "apply", "now"}
            return {word.removesuffix("s") for word in terms(text) - generic}

        requested = keywords(query)
        if requested:
            # A single matching word in unrelated copy doesn't identify a product.
            # Preserve the qualifier next to the requested category when present.
            qualifiers = [w for w in re.findall(r"\b([a-z]+)\s+" + nouns[0] + r"s?\b", query.lower())
                          if keywords(w)]
            phrases = [re.compile(r"\b" + re.escape(w.removesuffix("s")) + r"s?[\s-]+"
                                  + nouns[0] + r"s?\b", re.I) for w in qualifiers]

            def relevance(row):
                if phrases and not any(p.search(f"{row[6]} {row[7]}") for p in phrases):
                    return 0
                title = keywords(row[6] or "")
                body = keywords(row[7] or "")
                return 2 * len(requested & title) + len(requested & body)

            scored = [(relevance(row), row) for row in rows]
            rows = [row for score, row in sorted(scored, key=lambda pair: pair[0], reverse=True) if score]
        return [
            HydratedParent(
                parent_id=row[0], record_id=row[1], url=row[2], base_url=row[3], category=row[4],
                sub_topic=row[5], title=row[6], full_text=row[7], matched_child_text="",
                documents=json.loads(row[8]), score=1.0,
            ) for row in rows[:2]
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
        previous_query: str = "",
    ) -> RetrievalResponse:
        start = perf_counter()
        search = plan(query, previous_query, original_query)
        query, original_query = search.primary, search.secondary
        from app.observability import capture
        capture("query.variants",query=query,original=original_query or "")
        if current_url and re.search(r"\b(?:this page|on here|this screen)\b", query, re.I):
            from app.api.chat_routes import PAGES
            label = next((title for title,url in PAGES.values()
                          if url.rstrip("/") == current_url.rstrip("/") and not url.endswith("/")), "")
            if label and label.casefold() not in query.casefold():
                original_query = original_query or query
                query += " | " + label
        event("query.variants", count=1 + int(bool(original_query)), linked=search.linked)
        targets = self.expander.named_pages(query) if isinstance(self.expander, ParentExpander) else []
        from .calibration import schedule_urls, source_type

        schedules = []
        if isinstance(self.expander, ParentExpander) and self.expander.parent_db_path.is_file():
            path = self.expander.parent_db_path
            try:
                catalog = _catalog_urls(path, (path.stat().st_mtime_ns, 0))
                schedules = schedule_urls(original_query or query, catalog) or schedule_urls(query, catalog)
            except (OSError, sqlite3.Error):
                event("retrieval.catalog", "unavailable")
        children = self.searcher.search(
            query=query,
            current_url=current_url,
            category=category,
            top_k=settings.RRF_TOP_K * 2,
            **({"target_urls": targets} if targets else {}),
        )
        if original_query and original_query.casefold().strip() != query.casefold().strip():
            # Score both lexical variants. Keep the original for spelling, numbers
            # and negations that a rewrite may have dropped.
            alternate = self.searcher.search(query=original_query, current_url=current_url,
                                             category=category, top_k=settings.RRF_TOP_K)
            ranked("raw", alternate)
            ranked("rewrite", children)
            children = fuse(children, alternate)
        retry = retry_query(query, children)
        if retry:
            capture("query.retry",query=retry)
            checkpoint()
            extra = self.searcher.search(query=retry, current_url=current_url, category=category,
                                         top_k=settings.RRF_TOP_K)
            children = fuse(children, extra)
            event("retrieval.aspect_retry", count=len(extra))
        pool_size = len(children)
        children = shortlist(query, children, settings.RRF_TOP_K, bool(original_query))
        if isinstance(self.expander, ParentExpander) and self.reranker.enabled:
            from app.retrieval.lexical import supplement
            children.extend(supplement(self.searcher,self.expander.parent_db_path,query,children,category))
        event("rerank.budget", count=pool_size, selected=len(children))
        searched = perf_counter()
        # The English cross-encoder scores the standalone query. Appending
        # another language here reduced recall on multilingual validation.
        checkpoint()
        with span("rerank", count=len(children), model=settings.RERANKER_MODEL_NAME):
            ranked("hybrid", children)
            reranked = self.reranker.rerank(query, children)
            ranked("reranked", reranked)
        checkpoint()
        reranked_at = perf_counter()
        event("reranker", "active" if self.reranker.enabled and children else "skipped")
        with span("hydrate", count=len(reranked)):
            parents = self.expander.hydrate(reranked, max(top_n, len(reranked)))
            ranked("hydrated", parents)
        if not targets:
            parents = preserve_consensus(parents, children, top_n, settings.RETRIEVAL_CONFIDENCE_THRESHOLD)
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
        if direct_sources:
            ranked("pdf_priority" if schedule else "listing_priority", direct_sources)
            by_id = {parent.parent_id: parent for parent in parents}
            if schedule:
                ordered = [by_id.get(parent.parent_id, parent) for parent in schedule]
                direct_ids = {parent.parent_id for parent in schedule}
                ordered.extend(parent for parent in parents if parent.parent_id not in direct_ids)
            else:
                extra = [p for p in direct_sources if p.parent_id not in by_id]
                ordered = [*parents[:2], *extra, *parents[2:]]
            parents = ordered[:top_n]

        # Exact catalog matches are a separate evidence route, like schedule columns.
        # Never promote an unrelated date or variant on the strength of the URL alone.
        if schedules and top_n >= 2:
            present = {p.base_url for p in parents if p.score >= settings.RETRIEVAL_CONFIDENCE_THRESHOLD}
            for url in schedules:
                if url in present:
                    continue
                extra = self.expander.schedule_row(url, query)
                if extra:
                    rest = [p for p in parents if p.parent_id != extra.parent_id]
                    parents = (rest[:1] + [extra] + rest[1:])[:top_n]
                    event("retrieval.schedule", "paired")
        parents.sort(key=lambda p: source_type(p.url) == "blog")
        ranks = {}
        for position, child in enumerate(children, 1):
            ranks.setdefault(child.parent_id, position)
        for parent in parents:
            parent.hybrid_rank = ranks.get(parent.parent_id)
            related = [c for c in reranked if c.parent_id == parent.parent_id]
            parent.variant_agreement = any(c.variant_agreement for c in related[:2])
            if ".pdf" not in parent.url.casefold():
                parent.supporting_children = list(dict.fromkeys(c.text for c in related))[:2]
        ranked("parents", parents)
        return RetrievalResponse(
            retry_query=retry,
            used_alternate=bool(original_query),
            linked_turn=search.linked,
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
