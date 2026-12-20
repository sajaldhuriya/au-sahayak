from typing import Dict, List, Optional
from urllib.parse import urlsplit
from fastembed import SparseTextEmbedding, TextEmbedding
from qdrant_client import QdrantClient, models

from app.config import settings
from app.observability import diagnostic_search, event, measured
from app.schemas import RetrievedChild


class HybridSearcher:
    def __init__(
        self,
        qdrant_url: str = settings.QDRANT_URL,
        api_key: Optional[str] = settings.QDRANT_API_KEY,
        collection_name: str = settings.QDRANT_COLLECTION,
        dense_model_name: str = settings.DENSE_MODEL_NAME,
        sparse_model_name: str = settings.SPARSE_MODEL_NAME,
    ):
        self.client = QdrantClient(url=qdrant_url, api_key=api_key)
        self.collection_name = collection_name
        self.dense_model = TextEmbedding(model_name=dense_model_name)
        self.sparse_model = SparseTextEmbedding(model_name=sparse_model_name)

    def _encode_query(self, query: str):
        dense_vec = next(self.dense_model.embed([query])).tolist()
        sparse_raw = next(self.sparse_model.embed([query]))
        sparse_vec = models.SparseVector(
            indices=sparse_raw.indices.tolist(),
            values=sparse_raw.values.tolist(),
        )
        return dense_vec, sparse_vec

    def _run_rrf_query(
        self,
        dense_vec: List[float],
        sparse_vec: models.SparseVector,
        qdrant_filter: Optional[models.Filter],
        prefetch_limit: int,
        limit: int,
    ) -> list:
        response = measured("tool.qdrant_search", lambda: self.client.query_points(
            collection_name=self.collection_name,
            prefetch=[
                models.Prefetch(
                    query=dense_vec,
                    using="dense",
                    filter=qdrant_filter,
                    limit=prefetch_limit,
                ),
                models.Prefetch(
                    query=sparse_vec,
                    using="sparse",
                    filter=qdrant_filter,
                    limit=prefetch_limit,
                ),
            ],
            query=models.FusionQuery(fusion=models.Fusion.RRF),
            limit=limit,
            with_payload=True,
        ),scope="filtered" if qdrant_filter else "global",count=limit)
        diagnostic_search(self.client, self.collection_name, dense_vec, sparse_vec, qdrant_filter, prefetch_limit)
        return response.points

    @staticmethod
    def _normalize_base_url(url: str) -> List[str]:
        clean = url.split("#")[0].strip().rstrip("/")
        return [clean, f"{clean}/"]

    def search(
        self,
        query: str,
        current_url: Optional[str] = None,
        category: Optional[str] = None,
        top_k: int = settings.RRF_TOP_K,
        target_urls: Optional[List[str]] = None,
    ) -> List[RetrievedChild]:
        dense_vec, sparse_vec = measured("query_embedding", self._encode_query, query)
        merged: Dict[str, RetrievedChild] = {}

        # 1. Page-aware pass if user is viewing a specific AU Bank page
        normalized_bases: List[str] = []
        if current_url and urlsplit(current_url).path.strip("/"):
            normalized_bases = self._normalize_base_url(current_url)
        target_bases = [base for url in target_urls or [] for base in self._normalize_base_url(url)]
        if target_bases or normalized_bases:
            page_filter = models.Filter(
                must=[
                    models.FieldCondition(
                        key="base_url",
                        match=models.MatchAny(any=target_bases or normalized_bases),
                    )
                ]
            )
            page_hits = self._run_rrf_query(
                dense_vec=dense_vec,
                sparse_vec=sparse_vec,
                qdrant_filter=page_filter,
                prefetch_limit=max(10, settings.RRF_PREFETCH_LIMIT // 2),
                limit=max(4, min(top_k, settings.RRF_TOP_K) // 2),
            )
            for pt in page_hits:
                payload = pt.payload or {}
                pid = str(pt.id)
                merged[pid] = RetrievedChild(
                    point_id=pid,
                    parent_id=payload.get("parent_id", ""),
                    record_id=payload.get("record_id", ""),
                    chunk_index=payload.get("chunk_index", 0),
                    url=payload.get("url", ""),
                    base_url=payload.get("base_url", ""),
                    category=payload.get("category", "general"),
                    sub_topic=payload.get("sub_topic", ""),
                    title=payload.get("title", ""),
                    text=payload.get("text", ""),
                    documents=payload.get("documents", []),
                    rrf_score=float(pt.score or 0.0) * settings.PAGE_BOOST_MULTIPLIER,
                    is_page_match=payload.get("base_url", "") in normalized_bases,
                )

        # 2. Global bank-wide hybrid RRF pass
        global_filter = None
        if category:
            global_filter = models.Filter(
                must=[
                    models.FieldCondition(
                        key="category",
                        match=models.MatchValue(value=category.strip()),
                    )
                ]
            )

        global_hits = self._run_rrf_query(
            dense_vec=dense_vec,
            sparse_vec=sparse_vec,
            qdrant_filter=global_filter,
            prefetch_limit=settings.RRF_PREFETCH_LIMIT,
            limit=top_k,
        )

        for pt in global_hits:
            payload = pt.payload or {}
            pid = str(pt.id)
            is_same_page = bool(normalized_bases and payload.get("base_url", "").rstrip("/") in normalized_bases)
            score = float(pt.score or 0.0) * (settings.PAGE_BOOST_MULTIPLIER if is_same_page else 1.0)

            if pid in merged:
                merged[pid].rrf_score = max(merged[pid].rrf_score, score)
                merged[pid].is_page_match = merged[pid].is_page_match or is_same_page
            else:
                merged[pid] = RetrievedChild(
                    point_id=pid,
                    parent_id=payload.get("parent_id", ""),
                    record_id=payload.get("record_id", ""),
                    chunk_index=payload.get("chunk_index", 0),
                    url=payload.get("url", ""),
                    base_url=payload.get("base_url", ""),
                    category=payload.get("category", "general"),
                    sub_topic=payload.get("sub_topic", ""),
                    title=payload.get("title", ""),
                    text=payload.get("text", ""),
                    documents=payload.get("documents", []),
                    rrf_score=score,
                    is_page_match=is_same_page,
                )

        event("fusion", count=len(merged), boost=settings.PAGE_BOOST_MULTIPLIER, page_match=bool(current_url))
        ranked = sorted(merged.values(), key=lambda c: c.rrf_score, reverse=True)
        if target_bases:
            # Protect a few scoped candidates before the expensive cross-encoder.
            scoped = [c for c in ranked if c.base_url in target_bases][:max(1, min(top_k, settings.RRF_TOP_K) // 3)]
            reserved = {c.point_id for c in scoped}
            ranked = scoped + [c for c in ranked if c.point_id not in reserved]
        return ranked[:top_k]
