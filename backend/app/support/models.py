from enum import Enum
from typing import List, Optional
from pydantic import BaseModel, Field


class TicketStatus(str, Enum):
    OPEN = "open"
    IN_PROGRESS = "in_progress"
    RESOLVED = "resolved"
    PROMOTED_TO_KB = "promoted_to_kb"


class EscalationPayload(BaseModel):
    original_question: str = ""
    pending_requests: list[str] = Field(default_factory=list)
    candidate_topics: list[dict] = Field(default_factory=list)
    rejected_topic_ids: list[str] = Field(default_factory=list)
    failure_reason: str = ""
    session_id: str
    user_query: str
    issue_summary: str
    category: str = "general"
    current_url: Optional[str] = None
    diagnostic_turns: int = 0
    diagnostic_notes: List[str] = Field(default_factory=list)


class TicketCluster(BaseModel):
    cluster_id: str
    canonical_title: str
    issue_summary: str
    category: str
    status: TicketStatus = TicketStatus.OPEN
    ticket_count: int = 1
    sample_queries: List[str] = Field(default_factory=list)
    session_ids: List[str] = Field(default_factory=list)
    page_urls: List[str] = Field(default_factory=list)
    staff_resolution: Optional[str] = None
    kb_point_id: Optional[str] = None
    created_at: str
    updated_at: str


class PromoteKBRequest(BaseModel):
    cluster_id: str
    approved_title: str
    approved_answer: str
    category: Optional[str] = None
    reference_url: str = "https://www.au.bank.in/support/known-resolutions"