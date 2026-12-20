from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


class DocumentLink(BaseModel):
    label: str = ""
    url: str


class RawWebRecord(BaseModel):
    record_id: str
    url: str
    category: str = "general"
    sub_topic: str = ""
    title: str = ""
    content_markdown: str
    documents: List[Dict[str, Any]] = Field(default_factory=list)
    content_hash: Optional[str] = None
    lastmod: Optional[str] = None


class DeltaBatch(BaseModel):
    to_upsert: List[RawWebRecord] = Field(default_factory=list)
    deleted_record_ids: List[str] = Field(default_factory=list)
    stale_point_ids: List[str] = Field(default_factory=list)
    unchanged_count: int = 0
    total_deduped: int = 0


class ParentChunk(BaseModel):
    parent_id: str
    record_id: str
    url: str
    base_url: str
    category: str
    sub_topic: str
    title: str
    full_text: str
    documents: List[Dict[str, Any]] = Field(default_factory=list)


class ChildChunk(BaseModel):
    point_id: str
    parent_id: str
    record_id: str
    chunk_index: int
    url: str
    base_url: str
    category: str
    sub_topic: str
    title: str
    text: str
    documents: List[Dict[str, Any]] = Field(default_factory=list)
    content_hash: str
    lastmod: Optional[str] = None


class EmbeddedChunk(BaseModel):
    chunk: ChildChunk
    dense_vector: List[float]
    sparse_indices: List[int]
    sparse_values: List[float]


class IngestionStats(BaseModel):
    total_raw: int
    total_deduped: int
    unchanged_records: int
    processed_records: int
    dropped_stubs: int
    deleted_records: int
    parent_chunks_saved: int
    child_chunks_upserted: int
    stale_points_deleted: int

class RetrievedChild(BaseModel):
    variant_agreement: bool = Field(default=False, exclude=True)
    point_id: str
    parent_id: str
    record_id: str
    chunk_index: int
    url: str
    base_url: str
    category: str
    sub_topic: str
    title: str
    text: str
    documents: List[Dict[str, Any]] = Field(default_factory=list)
    rrf_score: float = 0.0
    rerank_score: Optional[float] = None
    is_page_match: bool = False


class HydratedParent(BaseModel):
    supporting_children: list[str] = Field(default_factory=list, exclude=True)
    variant_agreement: bool = Field(default=False, exclude=True)
    hybrid_rank: Optional[int] = Field(default=None, ge=1, exclude=True)
    parent_id: str
    record_id: str
    url: str
    base_url: str
    category: str
    sub_topic: str
    title: str
    full_text: str
    matched_child_text: str
    documents: List[Dict[str, Any]] = Field(default_factory=list)
    score: float
    is_page_match: bool = False


class RetrievalTimings(BaseModel):
    hybrid_ms: float = Field(ge=0)
    rerank_ms: float = Field(ge=0)
    hydrate_ms: float = Field(ge=0)
    child_count: int = Field(ge=0)


class RetrievalResponse(BaseModel):
    retry_query: str = ""
    used_alternate: bool = False
    linked_turn: bool = False
    query: str
    current_url: Optional[str] = None
    results: List[HydratedParent] = Field(default_factory=list)
    timings: RetrievalTimings | None = None
