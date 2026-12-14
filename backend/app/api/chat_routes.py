import hashlib
import hmac
import json
import logging
import re
import secrets
import sqlite3
import time
from datetime import UTC, datetime
from http import HTTPStatus
from typing import Annotated, Literal

from fastapi import APIRouter, BackgroundTasks, Header, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.api.chat_session_store import SESSION_TTL, ReservedTurn, SessionStore
from app.api.telemetry_routes import TelemetryEvent
from app.config import settings
from app.observability import event, turn_trace
from app.graph.nodes import classify_intent, has_banking_topic
from app.graph.state import AgentState, CitationItem, IntentType
from app.graph.trace import TraceStep
from app.guardrails import validate_user_input
from app.guardrails.input_guard import InputGuardResult, sanitize_pii
from app.retrieval.web_search_tool import is_au_bank_url
from app.support.models import TicketStatus

logger = logging.getLogger(__name__)
PREFIX = "/v1/chat/sessions"
COOKIE = "au_widget"
SUPPORT_URL = "https://www.au.bank.in/support/contact-us"
FEES_URL = "https://www.au.bank.in/service-fee"
POLICY_VERSION = "public-faq-v6-rag"
SUPPORT_CHOICES = {
    "en": ("Continue troubleshooting", "Create demo ticket"),
    "hinglish": ("Yahin troubleshoot karein", "Demo ticket banayein"),
    "hi": ("जाँच जारी रखें", "डेमो टिकट बनाएँ"),
}
TOKEN_RE = re.compile(r"[0-9a-f]{64}")
FINANCIAL_QUERY = re.compile(
    r"\b(?:fees?|charges?|rates?|interest|penalt(?:y|ies)|minimum balance|monthly balance|how much|charges kya)\b|"
    r"शुल्क|ब्याज|न्यूनतम शेष", re.IGNORECASE,
)
ACCOUNT_QUERY = re.compile(
    r"\b(?:my (?:account|balance|transaction|loan|card|application|statement|payment|refund)|"
    r"mera (?:account|balance|loan|card)|(?:account|transaction|reference) (?:number|id))\b", re.IGNORECASE,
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


class PageContext(Contract):
    pageKey: Identifier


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
    category: str | None = None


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
    kind: Literal["conversation", "cited_answer", "clarification", "safe_fallback"]
    language: Language
    text: str
    snapshotId: Identifier
    whyThisAnswer: dict[str, str]
    fallbackReason: str | None = None
    claims: list[dict] = Field(default_factory=list)
    citations: list[AnswerCitation] = Field(default_factory=list)
    actions: list[AnswerAction | SupportChoiceAction] = Field(default_factory=list)
    trace: list[TraceStep] = Field(default_factory=list)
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


class TurnPage(BaseModel):
    items: list[TurnResponse]
    nextCursor: Identifier | None = None


def page(key: str) -> tuple[str, str]:
    if key not in PAGES:
        raise HTTPException(422, "unknown_page")
    return PAGES[key]


def require_origin(request: Request) -> None:
    target = f"{request.url.scheme}://{request.url.netloc}"
    origin = request.headers.get("origin")
    if (
        target not in settings.CHAT_ALLOWED_ORIGINS
        or (origin is not None and origin != target)
        or request.headers.get("sec-fetch-site") in {"cross-site", "same-site"}
        or (origin is None and request.headers.get("sec-fetch-site") != "same-origin")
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
    if write:
        require_origin(request)
    token = owner_token(request)
    if token is None:
        raise HTTPException(404, "not_found")
    digest = owner_hash(token)
    session = request.app.state.sessions.get(session_id, digest)
    if write:
        supplied = request.headers.get("x-csrf-token", "")
        if not TOKEN_RE.fullmatch(supplied) or not hmac.compare_digest(supplied, csrf_token(token, session_id)):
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
    question = guard.sanitized_query if not guard.blocked and not guard.pii_redacted else ""
    reserved = request.app.state.sessions.reserve(
        session_id, owner, key, digest, question, page_key, reply_to,
        use_previous=bool(question and FOLLOW_UP.search(question)),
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
        "diagnostic_notes": json.loads(row["diagnostic_notes"]), "chat_history": json.loads(row["history"]),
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
    )


def official_citations(items: list[CitationItem]) -> list[CitationItem]:
    return [
        item.model_copy(update={"documents": [
            doc for doc in item.documents
            if isinstance(doc.get("url"), str) and is_au_bank_url(doc["url"])
        ]})
        for item in items if is_au_bank_url(item.url)
    ]


def process_turn(state, reserved: ReservedTurn, guard: InputGuardResult,
                 reply_to: str | None, category: str | None = None) -> None:
    sessions: SessionStore = state.sessions
    turn_id = reserved.turn["id"]
    if not sessions.start(turn_id):
        return
    try:
        with turn_trace(turn_id):
            process_and_save(state, reserved, guard, reply_to, category)
    except Exception as exc:
        # Exception messages can contain customer data.
        logger.error("Chat turn %s failed (%s)", turn_id, type(exc).__name__)
        sessions.fail(turn_id)


def process_and_save(state, reserved: ReservedTurn, guard: InputGuardResult,
                     reply_to: str | None, category: str | None) -> None:
    started = time.perf_counter()
    session, turn = reserved.session, reserved.turn
    page_key, language = session["page_key"], session["language"]
    label, url = page(page_key)
    query = guard.sanitized_query
    history = json.loads(session["history"])
    notes = json.loads(session["diagnostic_notes"])
    diagnostic_turns = session["diagnostic_turns"]
    revision = state.semantic_cache.revision()
    scope = json.dumps([POLICY_VERSION, revision, language, page_key, category or ""], separators=(",", ":"))
    product_context = label if page_key in {"digital-savings", "value-savings"} else None
    use_context = bool(reserved.previous_question)
    financial = bool(FINANCIAL_QUERY.search(query))
    account_specific = bool(ACCOUNT_QUERY.search(query)
                            and not re.search(r"\b(?:open|opening|apply|eligibility|documents?|kyc)\b", query, re.I)
                            and classify_intent(query, diagnostic_turns) == "faq_inquiry")
    cacheable = (
        diagnostic_turns == 0 and not history and not guard.blocked and not guard.pii_redacted
        and not reply_to and not use_context and has_banking_topic(query)
        and not financial and not account_specific
    )
    cache_url = None if page_key == "home" else url
    policy_step = TraceStep(stage="request_policy", elapsedMs=round((time.perf_counter() - started) * 1000, 1),
                            outcome="blocked" if guard.blocked or guard.pii_redacted else "allowed")
    cache_started = time.perf_counter()
    cached = None
    if cacheable:
        try:
            cached = state.semantic_cache.lookup(query, cache_url, scope=scope, revision=revision)
        except (ValueError, sqlite3.Error):
            event("cache.lookup", "failed")
            logger.warning("Chat cache lookup failed")
    citations = official_citations([CitationItem.model_validate(item) for item in cached.citations]) if cached else []
    cache_hit = False
    response_trace = [policy_step, TraceStep(
        stage="cache", elapsedMs=round((time.perf_counter() - cache_started) * 1000, 1),
        outcome=("hit" if citations else "miss") if cacheable else "skipped",
    )]
    for step in response_trace:
        event(step.stage, step.outcome, step.elapsedMs)
    failure_reason = None
    ran_workflow = False

    if guard.blocked:
        final = AgentState(session_id=session["id"], user_query="", intent="out_of_scope",
                           guardrail_blocked=True, answer=guard.reason or "Please enter an AU Bank question.")
        failure_reason = "sensitive_input" if guard.pii_redacted else "input_policy"
    elif guard.pii_redacted or account_specific:
        final = AgentState(
            session_id=session["id"], user_query=query, intent="out_of_scope",
            guardrail_blocked=guard.pii_redacted,
            answer="For help with your account, please use AU Bank’s official support channel.",
        )
        failure_reason = "sensitive_input" if guard.pii_redacted else "account_specific"
    else:
        ran_workflow = True
        final = state.workflow.invoke(AgentState(
            session_id=session["id"], user_query=query, current_url=url, category=category,
            language=language, prior_query=reserved.previous_question if use_context else None,
            product_context=product_context, page_key=page_key,
            support_choice=reserved.support_choice,
            cached_answer=cached.answer if citations else None, cached_citations=citations,
            diagnostic_turn_count=diagnostic_turns, diagnostic_notes=notes, chat_history=history,
            trace=response_trace,
        ))
        final.citations = official_citations(final.citations)
        cache_hit = final.trace[-1].stage == "use_cached_answer"
        if citations and not cache_hit:
            final.trace[1] = final.trace[1].model_copy(update={"outcome": "skipped"})
        failure_reason = final.fallback_reason
        if cacheable and not cache_hit and final.intent == "faq_inquiry" and final.citations and not any((
            final.guardrail_blocked, final.needs_clarification, final.generation_failed, final.used_web_fallback,
            FINANCIAL_QUERY.search(final.answer), sanitize_pii(final.answer)[1],
        )):
            try:
                state.semantic_cache.store(
                    query, final.answer, [item.model_dump() for item in final.citations],
                    cache_url, scope=scope, revision=revision,
                )
            except (ValueError, sqlite3.Error):
                event("cache.store", "failed")
                logger.warning("Chat cache write failed")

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
    if final.offer_support_choice:
        labels = SUPPORT_CHOICES[language]
        actions.extend([
            {"id": "support-continue", "label": labels[0], "type": "support_choice", "choice": "continue"},
            {"id": "support-ticket", "label": labels[1], "type": "support_choice", "choice": "ticket"},
        ])
    if failure_reason in {"account_specific", "sensitive_input"}:
        actions.append({"id": "official-support", "label": "AU Bank support", "type": "open_url", "url": SUPPORT_URL})
    if final.intent == "conversation":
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
        trace=final.trace if ran_workflow else response_trace,
        ticket=chat.escalated_cluster,
    )
    event("response", kind, intent=final.intent, cache_used=cache_hit, citations=len(final.citations), reason=failure_reason)
    if ran_workflow:
        diagnostic_turns = 0 if cluster else final.diagnostic_turn_count
        notes = [] if cluster else final.diagnostic_notes
    history.extend([
        {"role": "user", "content": turn["question"]},
        {"role": "assistant", "content": final.answer},
    ])
    saved = state.sessions.finish(
        turn["id"], session["id"], json.dumps({"answer": answer.model_dump(), "chat": chat.model_dump(mode="json")}),
        diagnostic_turns, notes, history,
    )
    if saved:
        state.telemetry.record(TelemetryEvent(
            session_id=session["id"], intent=final.intent, latency_ms=latency, cache_hit=cache_hit,
            used_web_fallback=final.used_web_fallback, top_confidence=cached.similarity if cache_hit else final.top_confidence,
            escalated=cluster is not None, guardrail_blocked=final.guardrail_blocked,
        ))
