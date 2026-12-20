import asyncio
import hashlib
import hmac
import json
import logging
import re
import secrets
import sqlite3
import time
from functools import lru_cache
from urllib.parse import urlsplit
from datetime import UTC, datetime
from http import HTTPStatus
from typing import Annotated, Literal

from fastapi import APIRouter, BackgroundTasks, Header, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from app.observability import TurnCancelled, checkpoint, track_turn
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.api.chat_session_store import SESSION_TTL, ReservedTurn, SessionStore
from app.api.telemetry_routes import TelemetryEvent
from app.config import settings
from app.operations import DATABASE_ERRORS
from app.observability import event, turn_trace
from app.graph.nodes import classify_intent, has_banking_topic
from app.graph import dialogue
from app.graph.state import AgentState, CitationItem, IntentType
from app.graph.trace import TraceStep
from app.graph.urgent import POLICY as URGENT_POLICY, REPORT_URL
from app.graph.prompts import VERSION as PROMPT_VERSION
from app.guardrails import validate_user_input
from app.guardrails.input_guard import InputGuardResult, sanitize_pii
from app.guardrails.safety import refusal
from app.retrieval.web_search_tool import is_au_bank_url
from app.support.models import TicketStatus

logger = logging.getLogger(__name__)
PREFIX = "/v1/chat/sessions"
COOKIE = "au_widget"
SUPPORT_URL = "https://www.au.bank.in/support/contact-us"
FEES_URL = "https://www.au.bank.in/service-fee"
POLICY_VERSION = "public-faq-v15-privacy-" + PROMPT_VERSION
SUPPORT_CHOICES = {
    "en": ("Continue troubleshooting", "Create demo ticket"),
    "hinglish": ("Yahin troubleshoot karein", "Demo ticket banayein"),
    "hi": ("जाँच जारी रखें", "डेमो टिकट बनाएँ"),
}
TOKEN_RE = re.compile(r"[0-9a-f]{64}")
FINANCIAL_QUERY = re.compile(
    r"\b(?:fees?|charges?|rates?|interest|penalt(?:y|ies)|minimum balance|monthly balance|how much|charges kya)\b|"
    r"[₹$€£%％]|\b(?:inr|usd|eur|gbp|rs|rupees?|percent|per cent|bps|apr|apy|amb|aqb|mab|"
    r"limits?|surcharges?|waivers?|tariffs?|commission|pricing|costs?|lakh[s]?|crores?)\b|"
    r"शुल्क|ब्याज|न्यूनतम शेष|रुपये|रुपए|प्रतिशत|जुर्माना|सीमा", re.IGNORECASE,
)
FOLLOW_UP = re.compile(
    r"^(?:and\b|aur\b|what about\b|how about\b|और|how many[?.! ]*$|"
    r"(?:au )?(?:digital|value)(?: savings(?: account)?)?[?.! ]*$|"
    r"(?:how (?:do|can|should) i|can i|where (?:do|can) i)\b.{0,90}\b(?:it|them|that)\b)",
    re.IGNORECASE,
)

PAGES = {
    "home": ("AU Bank", "https://www.au.bank.in/"),
    "savings": ("Savings Accounts", "https://www.au.bank.in/personal-banking/savings-account"),
    "digital-savings": ("AU Digital Savings Account", "https://www.au.bank.in/personal-banking/savings-account/digital-savings-account"),
    "value-savings": ("AU Value Savings Account", "https://www.au.bank.in/personal-banking/savings-account/savings-account-value"),
    "credit-cards": ("Credit Cards", "https://www.au.bank.in/personal-banking/credit-cards"),
    "loans": ("Loans", "https://www.au.bank.in/loans-faq"),
    "au-0101-app": ("AU 0101 App", "https://www.au.bank.in/personal-banking/digital-banking/au-0101"),
    "fees": ("Fees and Charges", FEES_URL),
    "support": ("Customer Support", "https://www.au.bank.in/support/contact-us/retail/contact-us"),
}
PAGES["savings-accounts"] = PAGES["savings"]
LEGACY_PAGE_URLS = {
    "credit-cards": "https://www.au.bank.in/cards/credit-card",
    "loans": "https://www.au.bank.in/personal-banking/loans",
    "support": SUPPORT_URL,
}

Identifier = Annotated[str, StringConstraints(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")]
Language = Literal["en", "hi", "hinglish"]
TurnStatus = Literal["queued", "processing", "complete", "failed"]


class ChatAPIRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def respond(request: Request) -> Response:
            try:
                response = await handler(request)
            except (HTTPException, RequestValidationError) as exc:
                status = exc.status_code if isinstance(exc, HTTPException) else 422
                code = str(exc.detail) if isinstance(exc, HTTPException) else "invalid_request"
                response = JSONResponse(
                    {
                        "type": "about:blank",
                        "title": HTTPStatus(status).phrase,
                        "status": status,
                        "code": code,
                        "requestId": secrets.token_hex(12),
                    },
                    status_code=status,
                    headers=exc.headers if isinstance(exc, HTTPException) else None,
                    media_type="application/problem+json",
                )
            response.headers["Cache-Control"] = "no-store"
            return response

        return respond


router = APIRouter(tags=["Customer Chat"], route_class=ChatAPIRoute)


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


@lru_cache(maxsize=2)
def indexed_pages(path, modified):
    pages = {}
    if modified:
        with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as db:
            for url, title in db.execute("SELECT base_url, min(title) FROM parent_chunks GROUP BY base_url"):
                if is_au_bank_url(url) and not urlsplit(url).path.lower().endswith(".pdf"):
                    key = "au_" + hashlib.sha256(url.rstrip("/").encode()).hexdigest()[:24]
                    pages[key] = (title[:180], url)
    return pages


def page_index():
    path = settings.PARENT_DB_PATH.resolve()
    return indexed_pages(path, path.stat().st_mtime_ns if path.is_file() else 0)


def page_for_url(url):
    if not is_au_bank_url(url):
        raise ValueError("Untrusted page")
    canonical = urlsplit(url)._replace(fragment="", query="").geturl().rstrip("/")
    for key, (_, stored) in PAGES.items():
        if canonical == stored.rstrip("/"):
            return key
    key = "au_" + hashlib.sha256(canonical.encode()).hexdigest()[:24]
    if key not in page_index():
        raise ValueError("Unknown indexed page")
    return key


class PageContext(Contract):
    pageKey: Identifier

    @model_validator(mode="before")
    @classmethod
    def resolve_url(cls, value):
        if isinstance(value, dict) and set(value) == {"pageUrl"} and isinstance(value["pageUrl"], str):
            return {"pageKey": page_for_url(value["pageUrl"])}
        return value


class SessionCreate(Contract):
    language: Language
    pageContext: PageContext


class SessionUpdate(Contract):
    language: Language | None = None
    pageContext: PageContext | None = None


class SessionResponse(SessionCreate):
    id: Identifier
    expiresAt: datetime
    officialSupportUrl: str
    prompts: list[dict[str, str]]
    featureFlags: dict[str, bool]


class TextInput(Contract):
    type: Literal["text"]
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]


class SupportChoiceInput(Contract):
    type: Literal["support_choice"]
    choice: Literal["continue", "ticket"]


class TurnCreate(Contract):
    input: Annotated[TextInput | SupportChoiceInput, Field(discriminator="type")]
    pageContext: PageContext
    replyToTurnId: Identifier | None = None


class ChatRequest(Contract):
    session_id: Identifier
    message: str = Field(max_length=2000)
    current_url: str | None = None
    category: str | None = Field(default=None, max_length=120)


class ChatTicket(BaseModel):
    cluster_id: str
    status: TicketStatus


class ChatResponse(BaseModel):
    session_id: str
    intent: IntentType
    answer: str
    citations: list[CitationItem] = Field(default_factory=list)
    diagnostic_turn_count: int = 0
    needs_clarification: bool = False
    used_web_fallback: bool = False
    cache_hit: bool = False
    latency_ms: float = 0.0
    escalated_cluster: ChatTicket | None = None
    is_new_cluster: bool | None = None


class AnswerCitation(BaseModel):
    id: Identifier
    title: str
    sourceUrl: str
    locator: str
    documents: list[dict] = Field(default_factory=list)
    excerpt: str | None = None
    pageMatch: bool = False


class AnswerAction(BaseModel):
    id: Identifier
    label: str
    type: Literal["open_url"]
    url: str


class SupportChoiceAction(BaseModel):
    id: Identifier
    label: str
    type: Literal["support_choice"]
    choice: Literal["continue", "ticket"]


class Answer(BaseModel):
    id: Identifier
    kind: Literal["conversation", "cited_answer", "clarification", "safe_fallback", "ticket_created"]
    language: Language
    text: str
    snapshotId: Identifier
    whyThisAnswer: dict[str, str]
    fallbackReason: str | None = None
    citations: list[AnswerCitation] = Field(default_factory=list)
    actions: list[AnswerAction | SupportChoiceAction] = Field(default_factory=list)
    ticket: ChatTicket | None = None
    cacheHit: bool
    latencyMs: float
    diagnosticTurnCount: int


class TurnResponse(BaseModel):
    id: Identifier
    createdAt: datetime
    status: TurnStatus
    question: str
    answer: Answer | None = None
    failureCode: str | None = None
    firstVisibleMs: int | None = None


class PaintTiming(Contract):
    firstVisibleMs: int = Field(strict=True, ge=0, le=300000)


class TurnPage(BaseModel):
    items: list[TurnResponse]
    nextCursor: Identifier | None = None


def page(key: str) -> tuple[str, str]:
    if key.startswith("au_") and key in page_index():
        return page_index()[key]
    if key not in PAGES:
        raise HTTPException(422, "unknown_page")
    return PAGES[key]


def require_origin(request: Request) -> None:
    target = f"{request.url.scheme}://{request.url.netloc}"
    origins = request.headers.getlist("origin")
    sites = request.headers.getlist("sec-fetch-site")
    if (
        target not in settings.CHAT_ALLOWED_ORIGINS
        or origins not in ([], [target])
        or sites not in ([], ["same-origin"])
        or (not origins and not sites)
    ):
        raise HTTPException(403, "forbidden_origin")


def cookie_name(request: Request) -> str:
    return f"__Host-{COOKIE}" if request.url.scheme == "https" else COOKIE


def owner_token(request: Request) -> str | None:
    token = request.cookies.get(cookie_name(request), "")
    return token if TOKEN_RE.fullmatch(token) else None


def owner_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def csrf_token(token: str, session_id: str) -> str:
    return hmac.digest(bytes.fromhex(token), f"chat-csrf:{session_id}".encode(), "sha256").hex()


def authorize(request: Request, session_id: str, *, write: bool = False) -> tuple[str, str, dict]:
    if write or "origin" in request.headers or "sec-fetch-site" in request.headers:
        require_origin(request)
    token = owner_token(request)
    if token is None:
        raise HTTPException(404, "not_found")
    digest = owner_hash(token)
    session = request.app.state.sessions.get(session_id, digest)
    if write:
        supplied = request.headers.get("x-csrf-token", "")
        if (len(request.headers.getlist("x-csrf-token")) != 1 or not TOKEN_RE.fullmatch(supplied)
                or not hmac.compare_digest(supplied, csrf_token(token, session_id))):
            raise HTTPException(403, "invalid_csrf")
    return token, digest, session


def session_response(row: dict) -> SessionResponse:
    return SessionResponse(
        id=row["id"], expiresAt=datetime.fromtimestamp(row["expires_at"], UTC),
        language=row["language"], pageContext=PageContext(pageKey=row["page_key"]),
        officialSupportUrl=SUPPORT_URL, prompts=[{"id": "documents", "label": "What documents do I need?"}],
        featureFlags={"voice": False, "demoTickets": True, "liveTickets": False},
    )


@router.post(PREFIX, status_code=201, response_model=SessionResponse, operation_id="createChatSession")
def create_session(payload: SessionCreate, request: Request, response: Response):
    require_origin(request)
    page(payload.pageContext.pageKey)
    secure = request.url.scheme == "https"
    if not secure and request.url.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise HTTPException(403, "https_required")
    token = owner_token(request) or secrets.token_hex(32)
    row = request.app.state.sessions.create(owner_hash(token), payload.pageContext.pageKey, payload.language)
    response.set_cookie(cookie_name(request), token, httponly=True, secure=secure, samesite="strict", max_age=SESSION_TTL)
    response.headers.update({"Location": f"{PREFIX}/{row['id']}", "X-CSRF-Token": csrf_token(token, row["id"])})
    return session_response(row)


@router.get(PREFIX + "/{session_id}", response_model=SessionResponse, operation_id="getChatSession")
def get_session(session_id: Identifier, request: Request, response: Response):
    token, _, session = authorize(request, session_id)
    response.headers["X-CSRF-Token"] = csrf_token(token, session_id)
    return session_response(session)


@router.patch(PREFIX + "/{session_id}", response_model=SessionResponse, operation_id="updateChatSession")
def update_session(session_id: Identifier, payload: SessionUpdate, request: Request):
    _, owner, _ = authorize(request, session_id, write=True)
    page_key = payload.pageContext.pageKey if payload.pageContext else None
    if page_key is not None:
        page(page_key)
    return session_response(request.app.state.sessions.update(session_id, owner, page_key, payload.language))


@router.delete(PREFIX + "/{session_id}", status_code=204, operation_id="deleteChatSession")
def delete_session(session_id: Identifier, request: Request):
    _, owner, _ = authorize(request, session_id, write=True)
    request.app.state.sessions.delete(session_id, owner)


def reserve_turn(request: Request, session_id: str, token: str, owner: str, payload: BaseModel,
                 key: str, message: str, page_key: str, reply_to: str | None = None,
                 support_choice: Literal["continue", "ticket"] | None = None):
    guard = validate_user_input(message)
    digest = hmac.digest(
        bytes.fromhex(token), f"chat-turn:{session_id}:{payload.model_dump_json()}".encode(), "sha256"
    ).hex()
    # Persist user text only after the full policy succeeds. Even a failed
    # or interrupted background job must never leave an unscreened question.
    # The caller controls this header. Keep only a session-specific digest.
    retry_digest = hmac.digest(bytes.fromhex(token), f"retry:{session_id}:{key}".encode(), "sha256").hex()
    reserved = request.app.state.sessions.reserve(
        session_id, owner, retry_digest, digest, "", page_key, reply_to, legacy_key=key,
        use_previous=False,  # Resolve from bounded, sanitized history after the input guard.
        support_choice=support_choice,
    )
    return reserved, guard


@router.post(PREFIX + "/{session_id}/turns", status_code=202, response_model=TurnResponse,
             response_model_exclude_none=True, operation_id="createTurn")
def submit_turn(session_id: Identifier, payload: TurnCreate, request: Request, response: Response,
                background: BackgroundTasks, idempotency_key: Annotated[str, Header(min_length=1, max_length=100)]):
    token, owner, session = authorize(request, session_id, write=True)
    page(payload.pageContext.pageKey)
    choice = payload.input.choice if isinstance(payload.input, SupportChoiceInput) else None
    message = (
        SUPPORT_CHOICES[session["language"]][choice == "ticket"]
        if choice else payload.input.text
    )
    reserved, guard = reserve_turn(
        request, session_id, token, owner, payload, idempotency_key,
        message, payload.pageContext.pageKey, payload.replyToTurnId, choice,
    )
    if reserved.created:
        background.add_task(process_turn, request.app.state, reserved, guard, payload.replyToTurnId)
    response.headers.update({
        "Location": f"{PREFIX}/{session_id}/turns/{reserved.turn['id']}", "Retry-After": "1",
    })
    return turn_response({**reserved.turn, "status": "queued", "answer": None, "failure_code": None})


@router.get(PREFIX + "/{session_id}/turns/{turn_id}", response_model=TurnResponse,
            response_model_exclude_none=True, operation_id="getTurn")
def get_turn(session_id: Identifier, turn_id: Identifier, request: Request, response: Response):
    _, owner, _ = authorize(request, session_id)
    rows = request.app.state.sessions.turns(session_id, owner, turn_id=turn_id)
    if not rows:
        raise HTTPException(404, "not_found")
    if rows[0]["status"] in {"queued", "processing"}:
        response.headers["Retry-After"] = "1"
    return turn_response(rows[0])


@router.post(PREFIX + "/{session_id}/turns/{turn_id}/paint", status_code=204, operation_id="recordTurnPaint")
def record_turn_paint(session_id: Identifier, turn_id: Identifier, payload: PaintTiming, request: Request):
    _, owner, _ = authorize(request, session_id, write=True)
    if request.app.state.sessions.record_paint(session_id, owner, turn_id, payload.firstVisibleMs):
        from app.trace_export import export_paint
        export_paint(turn_id, payload.firstVisibleMs)
    return Response(status_code=204)


@router.post(PREFIX + "/{session_id}/turns/{turn_id}/cancel", response_model=TurnResponse,
             response_model_exclude_none=True, operation_id="cancelTurn")
def cancel_turn(session_id: Identifier, turn_id: Identifier, request: Request):
    _, owner, _ = authorize(request, session_id, write=True)
    return turn_response(request.app.state.sessions.cancel(session_id, owner, turn_id))


@router.get(PREFIX + "/{session_id}/turns/{turn_id}/events", operation_id="streamTurn")
def stream_turn(session_id: Identifier, turn_id: Identifier, request: Request):
    _, owner, _ = authorize(request, session_id)
    store = request.app.state.sessions
    rows = store.turns(session_id, owner, turn_id=turn_id)
    if not rows:
        raise HTTPException(404, "not_found")

    def frame(kind, **payload):
        return "data: " + json.dumps({"kind": kind, **payload}) + "\n\n"

    async def events(row):
        previous = None
        heartbeat = time.monotonic()
        while row["status"] in {"queued", "processing"}:
            current = (row["stage"] or row["status"], row["question"])
            if current != previous:
                yield frame("progress", stage=current[0], question=current[1])
                previous = current
            elif time.monotonic() - heartbeat > 10:
                yield ": keepalive\n\n"
                heartbeat = time.monotonic()
            await asyncio.sleep(0.25)
            try:
                latest = await asyncio.to_thread(store.turns, session_id, owner, turn_id=turn_id)
            except HTTPException:
                return
            if not latest:
                return
            row = latest[0]
        turn = turn_response(row).model_dump(mode="json", exclude_none=True)
        # Stream complete verified statements only after final validation and persistence.
        answer = turn.get("answer", {})
        if row["status"] == "complete" and answer.get("kind") == "cited_answer":
            for line in answer["text"].splitlines(keepends=True):
                yield frame("verified", text=line)
        yield frame("final", turn=turn)

    return StreamingResponse(events(rows[0]), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store, no-transform", "X-Accel-Buffering": "no"})


@router.get(PREFIX + "/{session_id}/turns", response_model=TurnPage,
            response_model_exclude_none=True, operation_id="listTurns")
def list_turns(session_id: Identifier, request: Request, cursor: Identifier | None = None,
               limit: Annotated[int, Query(ge=1, le=50)] = 20):
    _, owner, _ = authorize(request, session_id)
    rows = request.app.state.sessions.turns(session_id, owner, before=cursor, limit=limit + 1)
    return TurnPage(items=[turn_response(row) for row in rows[:limit]],
                    nextCursor=rows[limit - 1]["id"] if len(rows) > limit else None)


@router.post("/api/chat", response_model=ChatResponse, deprecated=True)
def send_message(payload: ChatRequest, request: Request,
                 idempotency_key: Annotated[str, Header(min_length=1, max_length=100)]):
    token, owner, session = authorize(request, payload.session_id, write=True)
    _, url = page(session["page_key"])
    accepted_urls = {url.rstrip("/"), LEGACY_PAGE_URLS.get(session["page_key"], "")}
    if payload.current_url and payload.current_url.rstrip("/") not in accepted_urls:
        raise HTTPException(422, "page_context_mismatch")
    reserved, guard = reserve_turn(
        request, payload.session_id, token, owner, payload, idempotency_key,
        payload.message, session["page_key"],
    )
    if reserved.created:
        process_turn(request.app.state, reserved, guard, None, payload.category)
    rows = request.app.state.sessions.turns(payload.session_id, owner, turn_id=reserved.turn["id"])
    if not rows:
        raise HTTPException(404, "not_found")
    result = rows[0]
    if result["status"] in {"queued", "processing"}:
        raise HTTPException(409, "turn_in_progress", headers={"Retry-After": "1"})
    if result["status"] == "failed":
        raise HTTPException(503, "turn_failed")
    return ChatResponse.model_validate(json.loads(result["answer"])["chat"])


@router.get("/api/chat/session/{session_id}", deprecated=True)
def get_legacy_session(session_id: Identifier, request: Request):
    _, _, row = authorize(request, session_id)
    return {
        "session_id": session_id, "diagnostic_turn_count": row["diagnostic_turns"],
        "diagnostic_notes": json.loads(row["diagnostic_notes"]),
        "chat_history": [{"role": turn["role"], "content": turn["content"]}
                         for turn in json.loads(row["history"])],
    }


@router.delete("/api/chat/session/{session_id}", deprecated=True)
def reset_legacy_session(session_id: Identifier, request: Request):
    delete_session(session_id, request)
    return {"session_id": session_id, "cleared": True}


def turn_response(row: dict) -> TurnResponse:
    saved = json.loads(row["answer"]) if row.get("answer") else None
    return TurnResponse(
        id=row["id"], createdAt=datetime.fromtimestamp(row["created_at"], UTC), status=row["status"],
        question=row["question"], answer=saved["answer"] if saved else None, failureCode=row.get("failure_code"),
        firstVisibleMs=row.get("first_visible_ms"),
    )


def official_citations(items: list[CitationItem]) -> list[CitationItem]:
    return [
        item.model_copy(update={"documents": [
            doc for doc in item.documents
            if isinstance(doc.get("url"), str) and is_au_bank_url(doc["url"])
        ]})
        for item in items if is_au_bank_url(item.url)
    ]


def cache_revision(cache):
    try:
        return cache.revision()
    except DATABASE_ERRORS:
        event("cache.lookup", "unavailable")
        return "pending-unavailable"


def reusable_answer(answer: str, citations: list[CitationItem]) -> bool:
    # A public question can still produce sensitive or time-dependent evidence.
    if not answer.strip() or not citations or FINANCIAL_QUERY.search(answer):
        return False
    if sanitize_pii(answer)[1]:
        return False
    return all(not sanitize_pii(item.model_dump_json())[1] for item in citations)


def process_turn(state, reserved: ReservedTurn, guard: InputGuardResult,
                 reply_to: str | None, category: str | None = None) -> None:
    sessions: SessionStore = state.sessions
    turn_id = reserved.turn["id"]
    if not sessions.start(turn_id):
        return
    try:
        with turn_trace(turn_id,session=reserved.session["id"]), track_turn(sessions, turn_id):
            process_and_save(state, reserved, guard, reply_to, category)
    except TurnCancelled:
        return
    except Exception as exc:
        # Exception messages can contain customer data.
        logger.error("Chat turn failed (%s)", type(exc).__name__)
        sessions.fail(turn_id)


def process_and_save(state, reserved: ReservedTurn, guard: InputGuardResult,
                     reply_to: str | None, category: str | None) -> None:
    started = time.perf_counter()
    session, turn = reserved.session, reserved.turn
    page_key, language = session["page_key"], session["language"]
    label, url = page(page_key)
    query = guard.sanitized_query
    # Existing sessions can predate the current guard. Screen them again
    # before reusing context for a model, retrieval or ticket request.
    history = [
        {**item, "content": sanitize_pii(item["content"])[0]}
        for item in json.loads(session["history"])
    ]
    # The latest assistant entry carries a bounded list of approved user requests.
    # Pull it out before topic filtering and never forward arbitrary history metadata.
    pending = []
    gap = history[-1].get("gap_context", {}) if history else {}
    if history and (gap or not reserved.support_choice):
        saved_requests = history[-1].get("pending_requests", [])
        if isinstance(saved_requests, list):
            for request in saved_requests[-4:]:
                if isinstance(request, str) and 0 < len(request) <= 2000:
                    checked = validate_user_input(request)
                    if not (checked.blocked or checked.pii_redacted or dialogue.private_request(request)):
                        pending.append(checked.sanitized_query)
    # Only the server-validated Continue button can reuse the last offer's search.
    resume_search = None
    if reserved.support_choice == "continue" and history:
        candidate = history[-1].get("support_search")
        if isinstance(candidate, str) and not dialogue.private_request(candidate):
            checked = validate_user_input(candidate)
            if not (checked.blocked or checked.pii_redacted or checked.incident):
                resume_search = checked.sanitized_query
    for entry in history:
        entry.pop("gap_context", None)
        entry.pop("support_search", None)
        entry.pop("pending_requests", None)
    notes = [sanitize_pii(note)[0] for note in json.loads(session["diagnostic_notes"])]
    if category and sanitize_pii(category)[1]:
        category = None
    parent = reserved.previous_question
    if parent and sanitize_pii(parent)[1]:
        parent = None
    account_specific = dialogue.private_request(query)
    safety_history = []
    # Both API endpoints enter here before topic switches, cache or graph execution.
    if guard.incident:
        decision = "urgent"
    elif guard.pii_redacted:
        decision = "private_data"
    elif guard.blocked:
        decision = "local_policy"
    elif account_specific:
        decision = "account_specific"
    elif (settings.AU_ENV=="local" and settings.AU_LOCAL_EXCERPTS and not state.workflow.nodes.llm
          and not state.workflow.nodes._backup and not reserved.support_choice):
        # An explicit read-only search mode with no model, web, ticket or cache actions.
        decision = "offline_preview"
    elif reserved.support_choice:
        # Server-defined button labels, bound to a previously offered action.
        decision = "support_choice"
    else:
        safety_history = [{**item, "content": sanitize_pii(item["content"])[0]}
                          for item in state.sessions.safety_history(session["id"])]
        decision = state.workflow.nodes.screen_request(query, safety_history, parent, category)
    if decision in {"urgent_fraud", "urgent_scam", "urgent_card", "urgent_device"}:
        guard = guard.model_copy(update={
            "incident": decision.removeprefix("urgent_"), "blocked": True, "sanitized_query": "",
        })
        decision = "urgent"
    event("safety.decision", decision, count=len(safety_history))
    if decision not in {"allow", "urgent", "support_choice", "account_specific", "local_policy","offline_preview"}:
        if decision not in {"private_data", "harmful_activity", "instruction_abuse"}:
            decision = "unavailable"
        guard = guard.model_copy(update={
            "blocked": True, "sanitized_query": "", "reason": refusal(decision, language),
            "pii_redacted": decision == "private_data",
        })
    denied = guard.blocked or account_specific
    if not denied:
        from app.observability import capture
        capture("request", query=query)
    event("guardrail.input", "urgent" if guard.incident else "blocked" if denied else "allowed",
          reason=guard.incident or guard.rejection_category or decision,
          sensitive=bool(guard.pii_redacted or account_specific))
    approved_question = "" if denied else query
    if denied:
        query = ""
    elif not state.sessions.approve_question(turn["id"], session["id"], query):
        return
    previous = None if denied else dialogue.resolve(query, history, parent)
    diagnostic_turns = session["diagnostic_turns"]
    checkpoint()
    revision = "urgent" if guard.incident else "policy" if denied else cache_revision(state.semantic_cache)
    scope = json.dumps([POLICY_VERSION, revision, language, page_key, category or "",
                        state.workflow.nodes.provider, state.workflow.nodes._primary_name], separators=(",", ":"))
    product_context = label if page_key != "home" and not dialogue.switched(query, label) else None
    use_context = bool(previous)
    financial = bool(FINANCIAL_QUERY.search(query))
    if not denied and notes and dialogue.switched(query, notes[0]) and not getattr(reserved, "support_choice", None):
        notes, diagnostic_turns = [], 0
    if not denied and not pending and history and (dialogue.SWITCH.search(query) or
                    (not previous and dialogue.topics(query) and any(
                        dialogue.switched(query, t["content"]) for t in history[-4:] if t["role"] == "user"))):
        history = []
    cacheable = (
        settings.ANSWER_CACHE_ENABLED and
        diagnostic_turns == 0 and not pending and not history and not guard.blocked and not guard.pii_redacted
        and not reply_to and not use_context and (has_banking_topic(query) or re.search(r"\bfastag\b", query, re.I))
        and not reserved.support_choice and not guard.incident and not notes and not financial and not account_specific and not revision.startswith("pending-")
    )
    cache_url = None if page_key == "home" else url
    event("cache.eligibility", "eligible" if cacheable else "skipped")
    policy_step = TraceStep(stage="request_policy", elapsedMs=round((time.perf_counter() - started) * 1000, 1),
                            outcome="blocked" if denied else "allowed")
    cache_started = time.perf_counter()
    cached = None
    citations = []
    if cacheable:
        try:
            candidate = state.semantic_cache.lookup(query, cache_url, scope=scope, revision=revision)
            if candidate:
                items = [CitationItem.model_validate(item) for item in candidate.citations]
                official = official_citations(items)
                if official == items and reusable_answer(candidate.answer, official):
                    cached, citations = candidate, official
        except (ValueError, *DATABASE_ERRORS):
            event("cache.lookup", "failed")
            logger.warning("Chat cache lookup failed")
    cache_hit = False
    response_trace = [policy_step, TraceStep(
        stage="cache", elapsedMs=round((time.perf_counter() - cache_started) * 1000, 1),
        outcome=("hit" if citations else "miss") if cacheable else "skipped",
    )]
    for step in response_trace:
        event(step.stage, step.outcome, step.elapsedMs)
    failure_reason = None
    ran_workflow = False

    if guard.incident:
        ran_workflow = True
        final = state.workflow.invoke(AgentState(
            session_id=session["id"], user_query="", language=language,
            incident=guard.incident, trace=response_trace,
        ))
        checkpoint("committing")
        final.citations = official_citations(final.citations)
    elif guard.blocked:
        final = AgentState(session_id=session["id"], user_query="", intent="out_of_scope",
                           guardrail_blocked=True, answer=guard.reason or "Please enter an AU Bank question.")
        failure_reason = ("sensitive_input" if guard.pii_redacted else
                          "safety_unavailable" if decision == "unavailable" else "input_policy")
    elif account_specific:
        final = AgentState(
            session_id=session["id"], user_query=query, intent="out_of_scope",
            guardrail_blocked=True,
            answer="For help with your account, please use AU Bank’s official support channel.",
        )
        failure_reason = "account_specific"
    elif decision=="offline_preview" and settings.AU_ENV=="local" and settings.AU_LOCAL_EXCERPTS:
        ran_workflow = True
        from app.graph.preview import search_preview
        final = search_preview(state.workflow.nodes,query,session["id"],language,
                               url if product_context else None,previous,response_trace,
                               product_context=product_context, pending=pending)
        final.citations=official_citations(final.citations)
        failure_reason = final.fallback_reason
    else:
        ran_workflow = True
        # Prior verified citations are navigation hints only, never current evidence.
        hints = {}
        if history and not reserved.support_choice:
            for item in state.sessions.recent_citations(session["id"], page_key):
                if is_au_bank_url(item["sourceUrl"]):
                    label = (item.get("title") or "")[:100] + " " + (item.get("excerpt") or "")[:200]
                    hints[item["sourceUrl"]] = sanitize_pii(label)[0]
        workflow_input = AgentState(
            discovery_hints=hints, pending_requests=pending, **(gap if pending else {}),
            session_id=session["id"], user_query=query, current_url=url if product_context else None, category=category,
            language=language, prior_query=previous if use_context else None,
            product_context=product_context, page_key=page_key,
            support_choice=reserved.support_choice, search_query=resume_search,
            cached_answer=cached.answer if citations else None, cached_citations=citations,
            diagnostic_turn_count=diagnostic_turns, diagnostic_notes=notes, chat_history=history,
            trace=response_trace,
        )
        final = state.workflow.invoke(workflow_input)
        used_cached = citations and final.trace[-1].stage == "use_cached_answer"
        if used_cached:
            try:
                valid = state.semantic_cache.confirm_hit(cached.cache_id, revision)
            except DATABASE_ERRORS:
                valid = False
            if not valid:
                # Only the side-effect-free cache path can reach this retry.
                cacheable = False
                revision = cache_revision(state.semantic_cache)
                final = state.workflow.invoke(workflow_input.model_copy(update={
                    "cached_answer": None, "cached_citations": [],
                }))
                event("cache.lookup", "expired_or_invalidated")
        if final.language != language:
            # An explicit request overrides the toggle for this response only.
            language = final.language
            cacheable = False
        final.citations = official_citations(final.citations)
        cache_hit = final.trace[-1].stage == "use_cached_answer"
        if citations and not cache_hit:
            final.trace[1] = final.trace[1].model_copy(update={"outcome": "skipped"})
        failure_reason = final.fallback_reason
        if cacheable and not cache_hit and final.intent == "faq_inquiry" and final.citations and not any((
            final.guardrail_blocked, final.needs_clarification, final.generation_failed, final.used_web_fallback,
            final.fallback_reason, final.offer_support_choice, not reusable_answer(final.answer, final.citations),
        )):
            try:
                state.semantic_cache.store(
                    query, final.answer, [item.model_dump() for item in final.citations],
                    cache_url, scope=scope, revision=revision,
                )
            except (ValueError, *DATABASE_ERRORS):
                event("cache.store", "failed")
                logger.warning("Chat cache write failed")

    from app.observability import capture
    capture("response",answer=final.answer)
    event("turn.result",final.answer_source or "unknown",citations=len(final.citations),intent=final.intent)
    latency = (time.perf_counter() - started) * 1000
    cluster = final.escalated_cluster
    chat = ChatResponse(
        session_id=session["id"], intent=final.intent, answer=final.answer, citations=final.citations,
        diagnostic_turn_count=final.diagnostic_turn_count, needs_clarification=final.needs_clarification,
        used_web_fallback=final.used_web_fallback, cache_hit=cache_hit, latency_ms=round(latency, 1),
        escalated_cluster=ChatTicket(cluster_id=cluster.cluster_id, status=cluster.status) if cluster else None,
        is_new_cluster=final.is_new_cluster,
    )
    why = {"pageKey": page_key, "pageLabel": label, "intent": final.intent}
    if reply_to:
        why["previousTurnId"] = reply_to
    actions = []
    if guard.incident:
        actions.append({"id": "urgent-report", "label": URGENT_POLICY[language]["link"],
                        "type": "open_url", "url": REPORT_URL})
    if final.offer_support_choice:
        labels = SUPPORT_CHOICES[language]
        actions.extend([
            {"id": "support-continue", "label": labels[0], "type": "support_choice", "choice": "continue"},
            {"id": "support-ticket", "label": labels[1], "type": "support_choice", "choice": "ticket"},
        ])
    if failure_reason in {"account_specific", "sensitive_input", "weak_evidence"}:
        actions.append({"id": "official-support", "label": "AU Bank support", "type": "open_url", "url": SUPPORT_URL})
    if chat.escalated_cluster is not None:
        kind = "ticket_created"
    elif final.intent == "conversation":
        kind = "conversation"
    elif final.needs_clarification:
        kind = "clarification"
    elif failure_reason:
        kind = "safe_fallback"
    else:
        kind = "cited_answer" if final.citations else "safe_fallback"
    answer = Answer(
        id="a_" + turn["id"][2:], kind=kind, language=language, text=final.answer,
        snapshotId="index-" + revision, whyThisAnswer=why, fallbackReason=failure_reason,
        citations=[
            {"id": "c_" + hashlib.sha256(f"{turn['id']}:{source.url}".encode()).hexdigest()[:32],
             "title": source.title, "sourceUrl": source.url, "locator": source.sub_topic or source.title,
             "documents": source.documents, "excerpt": source.excerpt, "pageMatch": source.is_page_match}
            for source in final.citations
        ],
        actions=actions, cacheHit=cache_hit, latencyMs=round(latency, 1),
        diagnosticTurnCount=final.diagnostic_turn_count,
        ticket=chat.escalated_cluster,
    )
    event("response", kind, intent=final.intent, cache_used=cache_hit, citations=len(final.citations), reason=failure_reason)
    if ran_workflow:
        diagnostic_turns = 0 if cluster else final.diagnostic_turn_count
        notes = [] if cluster else final.diagnostic_notes
    if cluster or final.conversation_kind in {"resolved", "goodbye"} or guard.incident:
        history, notes, diagnostic_turns = [], [], 0
    elif not ran_workflow or not reserved.support_choice or (gap and reserved.support_choice == "continue"):
        history.extend([
            {"role": "user", "content": approved_question},
            {"role": "assistant", "content": final.answer},
        ])
        if (final.offer_support_choice and final.intent == "troubleshooting" and final.search_query
                and not dialogue.private_request(final.search_query) and not sanitize_pii(final.search_query)[1]):
            history[-1]["support_search"] = final.search_query
        outstanding = []
        if not denied and not final.guardrail_blocked and not cluster:
            if final.memory_action == "pause":
                outstanding = pending
            elif final.intent == "faq_inquiry" and final.needs_clarification and approved_question:
                # Persist screened user text only, never model-generated answers or guesses.
                outstanding = [*final.pending_requests, approved_question]
                if len(outstanding) > 4:
                    outstanding = [outstanding[0], *outstanding[-3:]]
        if outstanding:
            history[-1]["pending_requests"] = outstanding
            if final.failure_reason:
                history[-1]["gap_context"] = final.model_dump(include={
                    "gap_attempts", "candidate_topics", "offered_topic_ids",
                    "rejected_topic_ids", "failure_reason",
                })
        if pending or outstanding:
            event("memory.session", "pending" if outstanding else "cleared", count=len(outstanding))
    # Retain only a coarse incident or refusal category outside regular history.
    # This metadata stays server-side and follows the session's delete/expiry rules.
    policy = "urgent_" + guard.incident if guard.incident else decision
    if final.conversation_kind in {"resolved", "goodbye"}:
        policy = "reset"
    saved = state.sessions.finish(
        turn["id"], session["id"], json.dumps({"answer": answer.model_dump(),
                                               "chat": chat.model_dump(mode="json"), "policy": policy}),
        diagnostic_turns, notes, history,
    )
    if saved:
        state.telemetry.record(TelemetryEvent(
            session_id=session["id"], intent=final.intent, latency_ms=latency, cache_hit=cache_hit,
            used_web_fallback=final.used_web_fallback, top_confidence=cached.similarity if cache_hit else final.top_confidence,
            escalated=cluster is not None, guardrail_blocked=final.guardrail_blocked,
        ))
