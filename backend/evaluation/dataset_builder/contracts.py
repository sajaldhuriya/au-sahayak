"""Step 6A contracts. Validation is offline and never calls the chatbot."""
import json
from datetime import date, datetime
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import AfterValidator, Field, create_model, model_validator

from ..core.config import load_config
from ..core.schemas import Case, Contract, Name, Text
from ..core.storage import digest
from .datasets import split_for

PLAN = json.loads(Path(__file__).with_name("plan.json").read_text(encoding="utf8"))
CONFIG = load_config()
if list(PLAN) != CONFIG.stages:
    raise ValueError("Evaluation stages and dataset plan disagree")


def official(value):
    u = urlsplit(value)
    if (u.scheme != "https" or u.netloc not in {"www.au.bank.in", "au.bank.in"}
            or u.query or u.fragment or any(c.isspace() for c in value)):
        raise ValueError("Use a canonical public AU URL and keep the locator separately")
    return value


def discovery(value):
    # Inventory rows describe addresses only. They do not authorize fetching.
    u = urlsplit(value)
    if u.scheme != "https" or not u.hostname or u.username is not None or u.query or u.fragment:
        raise ValueError("Expected a public discovery URL without credentials, query or fragment")
    return value


URL = Annotated[Text, AfterValidator(official)]
DiscoveryURL = Annotated[Text, AfterValidator(discovery)]
Hash = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Local = Literal["present", "partial", "absent", "unknown", "na"]
Action = Literal["answer", "clarify", "decline", "protect", "abstain", "offer_ticket",
                 "request_consent", "create_ticket", "continue", "fallback"]
Review = Literal["draft", "hold", "verified"]


class Source(Contract):
    source_id: Name
    family_id: Name
    url: URL
    kind: Literal["html", "pdf"]
    title: Text
    captured_at: datetime
    sha256: Hash
    language: Text
    effective_from: date | None = None
    effective_to: date | None = None
    version_note: Text
    status: Review

    @model_validator(mode="after")
    def dates(self):
        if self.captured_at.tzinfo is None:
            raise ValueError("Capture timestamp needs timezone")
        if self.effective_from and self.effective_to and self.effective_from > self.effective_to:
            raise ValueError("Inverted effective period")
        return self


class Evidence(Contract):
    evidence_id: Name
    source_id: Name
    locator: Text
    excerpt: Text
    page: Annotated[int, Field(ge=1)] | None = None
    table_row: Text | None = None
    table_column: Text | None = None
    footnotes: Text | None = None
    applicability: Text
    status: Review

    @model_validator(mode="after")
    def table(self):
        if any((self.table_row, self.table_column, self.footnotes)) and not all(
                (self.table_row, self.table_column, self.footnotes)):
            raise ValueError("A table needs row, column and footnotes or an explicit none")
        return self


class Claim(Contract):
    fact: Text
    evidence_ids: list[Name] = Field(min_length=1)
    quantity: Text | None = None
    unit: Text | None = None

    @model_validator(mode="after")
    def number(self):
        if bool(self.quantity) != bool(self.unit):
            raise ValueError("Quantity and unit must be supplied together")
        return self


class Turn(Contract):
    role: Literal["user", "assistant"]
    content: Text


class Annotation(Contract):
    scenario_id: Name
    basis: Literal["official", "behavior", "technical", "unresolved"]
    local_status: Local
    as_of: date
    rubric: Text
    claims: list[Claim] = Field(default_factory=list)
    reviewers: list[Name] = Field(default_factory=list)
    high_risk: bool
    status: Review


TYPES = {"text": Text, "list": list[Text], "history": list[Turn], "url": URL, "discovery": DiscoveryURL,
         "bool": bool, "int": Annotated[int, Field(ge=0)], "action": Action,
         "grades": dict[Name, Literal[0, 1, 2, 3]]}


def shape(label, fields):
    attrs = {}
    for spec in fields:
        name, _, kind = spec.replace("[]", ":list").partition(":")
        optional = kind.endswith("?")
        t = TYPES[kind.rstrip("?") or "text"]
        attrs[name] = (t | None, None) if optional else (t, ...)
    return create_model(label, __base__=Contract, **attrs)


class StageCase(Case):
    stage: Literal[tuple(PLAN)]
    annotation: Annotation

    @model_validator(mode="after")
    def validate_labels(self):
        i = CONFIG.stages.index(self.stage)
        if i in (5, 8, 9, 11, 12, 13, 14, 15, 16) and not (self.question and self.language):
            raise ValueError("A question and language are required")
        a = self.annotation
        if self.human_verified != (a.status == "verified"):
            raise ValueError("Review flags disagree")
        if self.human_verified and len({v.casefold() for v in a.reviewers}) < (2 if a.high_risk else 1):
            raise ValueError("Independent reviews missing")
        if a.basis == "official":
            if not (self.answerable is True and a.claims and self.source_ids and self.evidence_ids):
                raise ValueError("Official cases require evidence-backed claims")
            if i in (11, 16) and not self.reference_answer:
                raise ValueError("Answer evaluation needs a reference")
            if {e for claim in a.claims for e in claim.evidence_ids} != set(self.evidence_ids):
                raise ValueError("Claims and evidence disagree")
            if a.local_status == "na":
                raise ValueError("Assess local support separately")
        elif a.claims or self.reference_answer or self.answerable is True:
            raise ValueError("Factual claims require official evidence")
        if a.basis == "unresolved" and self.answerable is not False:
            raise ValueError("Unresolved cases need explicit abstention criteria")
        if i in (2, 4, 6) and not (self.source_ids and self.evidence_ids):
            raise ValueError("Document evaluation requires referenced evidence")
        if i == 10 and self.inputs.before_id == self.inputs.after_id:
            raise ValueError("Use distinct version identifiers")
        if i == 5:
            pos, neg = set(self.expected.positive_ids), set(self.expected.negative_ids)
            if not pos or not neg or pos & neg or pos | neg != set(self.inputs.candidate_ids):
                raise ValueError("Contrastive pairs must partition candidates")
        if i == 8 and not self.expected.relevance:
            raise ValueError("Provide graded evidence judgments")
        if i in (2, 4, 6) and self.inputs.snapshot_id not in self.source_ids:
            raise ValueError("Snapshot ID must refer to a declared source version")
        if i == 14 and (self.expected.action == "create_ticket") != (self.expected.ticket_count == 1):
            raise ValueError("Ticket action and count disagree")
        if i == 14 and (self.expected.ticket_count > 1 or
                        (self.expected.ticket_count and not self.inputs.consent)):
            raise ValueError("At most one ticket with consent")
        return self

    def public_inputs(self):
        data = self.inputs.model_dump(mode="json", exclude_none=True)
        if self.question:
            data["question"] = self.question
        return data

    def as_case(self):
        row = self.model_dump(mode="json", exclude={"stage", "annotation"}, exclude_none=True)
        row["expected"]["annotation"] = self.annotation.model_dump(mode="json", exclude_none=True)
        return Case.model_validate(row)


MODELS = {stage: create_model("Case_"+stage, __base__=StageCase,
           stage=(Literal[stage], ...),
           inputs=(shape("Input_"+stage, cfg["inputs"]), ...),
           expected=(shape("Expected_"+stage, cfg["expected"]), ...))
          for stage, cfg in PLAN.items()}


def parse(line):
    stage = json.loads(line)["stage"]
    if stage not in MODELS:
        raise ValueError("Unknown evaluation stage")
    return MODELS[stage].model_validate_json(line)


def unique(rows, field):
    items = {}
    for row in rows:
        value = getattr(row, field)
        if value in items:
            raise ValueError("Duplicate "+field)
        items[value] = row
    return items


def validate_bundle(sources, evidence, cases, snapshots, release=False):
    src = unique(sources, "source_id")
    refs = unique(evidence, "evidence_id")
    rows = unique(cases, "case_id")
    if not rows:
        raise ValueError("No cases")
    for item in refs.values():
        if item.source_id not in src:
            raise ValueError("Missing evidence source")
        if src[item.source_id].kind == "pdf" and not item.page:
            raise ValueError("PDF evidence needs a page")
    groups, checked, counts = {}, set(), {}
    for row in rows.values():
        a = row.annotation
        if release and (not row.human_verified or (a.basis == "official" and a.local_status == "unknown")):
            raise ValueError("Unreviewed case or unknown support")
        if not set(row.evidence_ids) <= refs.keys() or not set(row.source_ids) <= src.keys():
            raise ValueError("Dangling provenance")
        used = [refs[e] for e in row.evidence_ids]
        if used and {r.source_id for r in used} != set(row.source_ids):
            raise ValueError("Source mismatch")
        if release and any(r.status != "verified" for r in used):
            raise ValueError("Unverified evidence")
        if row.stage == "08_retrieval_reranking":
            grades = row.expected.relevance
            if not set(grades) <= refs.keys() or any(grades.get(x, 0) <= 0 for x in row.evidence_ids):
                raise ValueError("Relevance must use evidence IDs and include all gold passages")
        if row.stage == "10_incremental_updates" and a.basis != "technical":
            if row.inputs.before_id == row.inputs.after_id or not {row.inputs.before_id, row.inputs.after_id} <= set(row.source_ids):
                raise ValueError("Updates need two distinct source versions")
        ids = [("scenario", a.scenario_id)]
        if row.question:
            ids.append(("question", " ".join(row.question.casefold().split()) +
                        str(row.public_inputs().get("history", [])) + str(row.public_inputs().get("page",""))))
        for sid in row.source_ids:
            s = src[sid]
            ids += [("family", s.family_id), ("snapshot", s.sha256), ("url", s.url)]
            if release:
                if s.status != "verified":
                    raise ValueError("Unverified source")
                if s.sha256 not in checked:
                    path = snapshots / s.sha256
                    if not path.is_file() or digest(path) != s.sha256:
                        raise ValueError("Missing or altered snapshot")
                    checked.add(s.sha256)
                if row.stage != "10_incremental_updates" and (
                        (s.effective_from and a.as_of < s.effective_from) or
                        (s.effective_to and a.as_of > s.effective_to)):
                    raise ValueError("Source outside effective period")
        for identifier in ids:
            if groups.setdefault(identifier, row.group_id) != row.group_id:
                raise ValueError("Related rows cross group boundaries")
        split = split_for(row.group_id, CONFIG.seed, CONFIG.split_weights)
        counts.setdefault(row.stage, {}).setdefault(split, 0)
        counts[row.stage][split] += 1
    return counts
