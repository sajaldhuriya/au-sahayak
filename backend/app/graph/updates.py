from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.graph.conversation import ConversationKind
from app.graph.state import CitationItem, IntentType
from app.graph.trace import TraceStep
from app.guardrails.incident import Incident
from app.guardrails.grounding import Claim
from app.retrieval.web_search_tool import WebSearchHit
from app.schemas import HydratedParent
from app.support.models import TicketCluster


class NodeUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")


class GuardUpdate(NodeUpdate):
    incident: Incident | None = None
    sanitized_query: str
    guardrail_blocked: bool
    guardrail_reason: str | None = None
    intent: IntentType = "faq_inquiry"
    answer: str = ""


class IntentUpdate(NodeUpdate):
    pending_requests: list[str] = Field(default_factory=list)
    memory_action: Literal["new", "continue", "revise", "pause"] = "new"
    prior_query: str | None = None
    intent: IntentType
    language: Literal["en", "hi", "hinglish"] | None = None
    cached_answer: str | None = None
    conversation_kind: ConversationKind | None = None
    classifier: Literal["local_rules", "groq", "deepseek", "classifier_fallback"] = "local_rules"
    search_query: str | None = None
    subqueries: list[str] = Field(default_factory=list)
    answer: str = ""
    needs_clarification: bool = False


class RetrievalUpdate(NodeUpdate):
    retrieved_parents: list[HydratedParent]
    web_hits: list[WebSearchHit]
    used_web_fallback: bool
    top_confidence: float
    citations: list[CitationItem]
    trace: list[TraceStep] = Field(default_factory=list)
    search_query: str


class AnswerUpdate(NodeUpdate):
    answer: str
    needs_clarification: bool = False
    fallback_reason: Literal["weak_evidence"] | None = None
    diagnostic_turn_count: int = Field(default=0, ge=0)
    diagnostic_notes: list[str] = Field(default_factory=list)
    generation_failed: bool = False
    offer_support_choice: bool = False
    trace: list[TraceStep] = Field(default_factory=list)
    used_web_fallback: bool = False
    answer_source: Literal["groq", "deepseek", "local_excerpt", "local_prompt", "no_evidence", "official_catalog"] | None = None
    citations: list[CitationItem] = Field(default_factory=list)


class EscalationUpdate(AnswerUpdate):
    escalated_cluster: TicketCluster
    is_new_cluster: bool


class GenerationRequest(BaseModel):
    system_prompt: str = Field(min_length=1)
    user_prompt: str = Field(min_length=1)


class GenerationResult(BaseModel):
    text: str


class IntentDecision(NodeUpdate):
    memory_action: Literal["new", "continue", "revise", "pause"] = "new"
    reply_language: Literal["en", "hi", "hinglish"] | None = None
    intent: Literal["conversation", "banking", "troubleshooting", "explicit_escalation", "out_of_scope", "clarification"]
    conversation_kind: ConversationKind | None
    search_query: str | None
    subqueries: list[str] = Field(default_factory=list)
    needs_scope: bool = False
    clarification: str | None


class PlannedIntent(IntentDecision):
    memory_action: Literal["new", "continue", "revise", "pause"]
    # Strict provider schema. Missing scope must be settled before retrieval.
    subqueries: list[str]
    needs_scope: bool


class EvidenceDecision(NodeUpdate):
    claims: list[Claim]

    @property
    def source_numbers(self):
        return list(dict.fromkeys(c.source_number for c in self.claims))
