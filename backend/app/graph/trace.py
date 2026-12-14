from typing import Literal

from pydantic import BaseModel, Field


class TraceStep(BaseModel):
    stage: Literal[
        "request_policy", "cache", "input_guard", "classify_turn", "conversation",
        "hybrid_search", "rerank", "hydrate", "web_search", "retrieve_and_sanitize",
        "grounded_answer", "diagnostic_question", "escalate_ticket", "catalog_overview", "reviewed_fees",
        "use_cached_answer",
    ]
    elapsedMs: float = Field(ge=0)
    outcome: Literal[
        "complete", "allowed", "blocked", "hit", "miss", "skipped",
        "groq", "local_excerpt", "local_prompt", "no_evidence", "logged",
        "local_rules", "classifier_fallback", "official_catalog",
    ] = "complete"
    count: int | None = Field(default=None, ge=0)
