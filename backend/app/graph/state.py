from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field
from app.graph.conversation import ConversationKind
from app.graph.trace import TraceStep
from app.guardrails.incident import Incident

from app.retrieval.web_search_tool import WebSearchHit
from app.schemas import HydratedParent
from app.support.models import TicketCluster

IntentType = Literal["conversation", "faq_inquiry", "troubleshooting", "explicit_escalation", "out_of_scope"]


class CitationItem(BaseModel):
    title: str
    url: str
    sub_topic: str = ""
    is_page_match: bool = False
    excerpt: str | None = None
    documents: List[Dict[str, Any]] = Field(default_factory=list)


class AgentState(BaseModel):
    incident: Incident | None = None
    session_id: str
    user_query: str
    sanitized_query: str = ""
    current_url: Optional[str] = None
    category: Optional[str] = None
    language: str = "en"
    prior_query: Optional[str] = None
    gap_attempts: int = 0
    candidate_topics: list[dict] = Field(default_factory=list)
    offered_topic_ids: list[str] = Field(default_factory=list)
    rejected_topic_ids: list[str] = Field(default_factory=list)
    selected_topic_id: str | None = None
    evidence_gap: bool = False
    failure_reason: str = ""
    request_mode: Literal["standard", "explore", "refine", "locate"] = "standard"
    pending_requests: list[str] = Field(default_factory=list)
    memory_action: Literal["new", "continue", "revise", "pause"] = "new"
    search_query: str | None = None
    subqueries: list[str] = Field(default_factory=list)
    support_choice: Literal["continue", "ticket"] | None = None
    product_context: str | None = None
    page_key: str = "home"
    cached_answer: str | None = None
    discovery_hints: dict[str, str] = Field(default_factory=dict)
    cached_citations: List[CitationItem] = Field(default_factory=list)

    # Multi-turn conversation & diagnostic gate state
    chat_history: List[Dict[str, str]] = Field(default_factory=list)
    diagnostic_turn_count: int = 0
    diagnostic_notes: List[str] = Field(default_factory=list)

    # Routing & guardrails
    intent: IntentType = "faq_inquiry"
    conversation_kind: ConversationKind | None = None
    classifier: Literal["local_rules", "groq", "deepseek", "classifier_fallback"] = "local_rules"
    guardrail_blocked: bool = False
    guardrail_reason: Optional[str] = None

    # Retrieval context
    retrieved_parents: List[HydratedParent] = Field(default_factory=list)
    web_hits: List[WebSearchHit] = Field(default_factory=list)
    used_web_fallback: bool = False
    top_confidence: float = 0.0

    # Output
    answer: str = ""
    generation_failed: bool = False
    answer_source: Literal["groq", "deepseek", "local_excerpt", "local_prompt", "no_evidence", "official_catalog"] | None = None
    trace: list[TraceStep] = Field(default_factory=list)
    citations: List[CitationItem] = Field(default_factory=list)
    needs_clarification: bool = False
    offer_support_choice: bool = False
    fallback_reason: Literal["weak_evidence"] | None = None
    escalated_cluster: Optional[TicketCluster] = None
    is_new_cluster: Optional[bool] = None
