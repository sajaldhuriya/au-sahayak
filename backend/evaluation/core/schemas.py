"""Versioned contracts for reviewed datasets and local results."""
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, StringConstraints, model_validator

Name = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Split = Literal["development", "validation", "test"]
SPLITS = ("development", "validation", "test")


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)


class Case(Contract):
    """group_id keeps paraphrases, products or related sources together."""
    case_id: Name
    group_id: Name
    inputs: dict[str, JsonValue] = Field(min_length=1)
    expected: dict[str, JsonValue] = Field(min_length=1)
    question: Text | None = None
    language: Text | None = None
    category: Text | None = None
    tags: list[Text] = Field(default_factory=list)
    source_ids: list[Text] = Field(default_factory=list)
    evidence_ids: list[Text] = Field(default_factory=list)
    answerable: bool | None = None
    reference_answer: Text | None = None
    human_verified: bool = False

    @model_validator(mode="after")
    def provenance(self):
        if self.answerable is False and self.reference_answer:
            raise ValueError("Use expected for refusal or clarification criteria")
        if self.human_verified and self.answerable and not (self.source_ids and self.evidence_ids):
            raise ValueError("Reviewed answerable cases require source and evidence IDs")
        return self


class DatasetManifest(Contract):
    schema_version: Literal[1] = 1
    stage: Name
    version: Name
    created_at: datetime
    seed: int
    split_weights: dict[Split, int]
    counts: dict[Split, int]
    sha256: dict[Split, str]
    reviewed_count: int = Field(ge=0)


class Result(Contract):
    case_id: Name
    status: Literal["pass", "fail", "error", "skipped"]
    trace_id: Name | None = None
    failure_stage: Name | None = None
    scores: dict[Name, float] = Field(default_factory=dict)
    details: dict[str, JsonValue] = Field(default_factory=dict)


class Trace(Contract):
    case_id: Name
    trace_id: Name
    stage: Name
    outcome: Text
    elapsed_ms: float = Field(ge=0)
    details: dict[str, JsonValue] = Field(default_factory=dict)
