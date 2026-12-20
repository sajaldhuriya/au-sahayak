import json
from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar, copy_context
from app.observability import TurnCancelled, checkpoint
import logging
import re
import time
from typing import Optional
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from app.llm_resilience import GroqHealth, ModelUnavailable
from langchain_core.exceptions import OutputParserException
from pydantic import ValidationError

from app.config import settings
from app.graph import dialogue, offline, prompts as rag_prompts, triage
from app.graph.updates import NoEvidenceDecision
from app.guardrails import grounding
from app.observability import capture, event, evidence, model_call, ranked, span
from app.graph.conversation import RESPONSES, conversation_kind
from app.graph.scope import application_route
from app.graph.state import AgentState, CitationItem, IntentType
from app.graph.trace import TraceStep
from app.graph.updates import EvidenceDecision, GenerationRequest, GenerationResult, IntentDecision, PlannedIntent
from app.guardrails import (
    sanitize_retrieved_parents,
    sanitize_web_hits,
    validate_output_answer,
    validate_user_input,
)
from app.guardrails.context_sanitizer import complete_excerpt, readable_excerpt
from app.retrieval.parent_expander import AUBankRetriever
from app.retrieval.query_plan import plan
from app.guardrails.input_guard import sanitize_pii
from app.guardrails import safety
from app.guardrails.grounding import ClaimAudit, SingleRequestAudit, check_claims, review_messages, valid_resolutions
from app.graph.urgent import urgent_response
from app.retrieval.web_search_tool import AUBankWebFallback, is_au_bank_url
from app.support.clustering import TicketClusterManager
from app.support.models import EscalationPayload

logger = logging.getLogger(__name__)

ESCALATION_KEYWORDS = re.compile(
    r"\b(raise\s+(a\s+)?ticket|escalate|human\s+agent|customer\s+care\s+call|complaint|talk\s+to\s+(someone|agent))\b",
    re.IGNORECASE,
)
TROUBLESHOOT_KEYWORDS = re.compile(
    r"\b(not\s+working|failed|failing|error|unable\s+to|stuck|blocked|declined|debited|not\s+received|otp\s+issue|login\s+issue)\b",
    re.IGNORECASE,
)
PRODUCT_QUESTION = re.compile(
    r"^(?:(?:hi|hello|hey)[,!. ]+)?(?:what (?:is|are)|how (?:do|can) i|where (?:do|can) i|which)\b"
    r".*\b(?:savings account|credit cards?|loans?|fixed deposits?|fees?|interest rates?|minimum balance)\b",
    re.IGNORECASE,
)
BANKING_TOPIC = re.compile(
    r"\b(?:au bank|au 0101|au digital|au value|banking|banks?|savings?|acc[oi]unts?|deposits?|kyc|"
    r"debit|credit|cards?|loans?|upi|neft|imps|rtgs|atm|netbanking|interest|charges?|fees?|"
    r"balance|payments?|transactions?|bank statements?|ifsc|cheques?|documents?|eligibility|"
    r"monthly limits?|beneficiar(?:y|ies))\b|"
    r"खाता|बैंक|शुल्क|ब्याज|ऋण",
    re.IGNORECASE,
)
PAGE_REFERENCE = re.compile(r"\b(?:documents?|eligibility|eligible|this account|this product|opening process)\b", re.I)
NAMED_PRODUCT = re.compile(r"\b(?:digital|value|kisan|royale|lit|ixigo|zenith)\b", re.I)
GENERAL_AI_QUESTION = re.compile(
    r"(?:what (?:is|are)|define|explain|tell me about)\s+(?:(?:a|an)\s+)?"
    r"(?:llms?|large language models?|chatgpt|generative ai|artificial intelligence|machine learning)[?.! ]*",
    re.I,
)
NUMBER = re.compile(
    r"(\d+(?:[,\u00a0\u202f]\d+)*(?:\.\d+)?)(?:\s*(crores?|lakhs?|lacs?|thousand)\b)?", re.I,
)
SCOPE_REPLY = {
    "en": "I can help with AU Bank products and services. What would you like to know about AU Bank?",
    "hi": "मैं AU बैंक के उत्पादों और सेवाओं के बारे में मदद कर सकता हूँ। आप AU बैंक के बारे में क्या जानना चाहते हैं?",
    "hinglish": "Main AU Bank ke products aur services ke baare mein help kar sakta hoon. Aap AU Bank ke baare mein kya jaanana chahte hain?",
}


def has_banking_topic(query: str) -> bool:
    return bool(BANKING_TOPIC.search(query))


def number_values(text: str) -> set[float]:
    values = {0.0} if re.search(r"\b(?:nil|zero)\b", text, re.I) else set()
    scale = {"crore": 10_000_000, "crores": 10_000_000, "lakh": 100_000, "lakhs": 100_000,
             "lac": 100_000, "lacs": 100_000, "thousand": 1000}
    for digits, unit in NUMBER.findall(text):
        values.add(float(re.sub(r"[,\u00a0\u202f]", "", digits)) * scale.get(unit.lower(), 1))
    return values


def classify_intent(query: str, diagnostic_turn_count: int) -> IntentType:
    if conversation_kind(query) is not None:
        return "conversation"
    if dialogue.explicit(query):
        return "explicit_escalation"
    if dialogue.REFUSE.search(query):
        return "troubleshooting"
    if dialogue.INFORMATIONAL_FAILURE.search(query) and not diagnostic_turn_count:
        return "faq_inquiry"
    if dialogue.ISSUE.search(query) or TROUBLESHOOT_KEYWORDS.search(query):
        return "troubleshooting"
    if diagnostic_turn_count > 0 and not PRODUCT_QUESTION.search(query):
        return "troubleshooting"
    return "faq_inquiry"


class LiveDraft(EvidenceDecision):
    unresolved_conflict: bool


def india_today():
    return datetime.now(timezone(timedelta(hours=5, minutes=30))).date().isoformat()


@dataclass
class VerificationBudget:
    """Per-request limits shared by the original, expanded, cached and live drafts."""
    failures: set[str] = field(default_factory=set)
    last_failure: str = ""
    repaired: bool = False
    rechecked: bool = False
    stopped: bool = False
    reviewed: set[tuple] = field(default_factory=set)
    as_of: str = field(default_factory=india_today)
    disputed: list[tuple[CitationItem, str]] = field(default_factory=list)

    def rejected(self, reason):
        if reason in self.failures:
            self.stopped = True
            event("grounding.retry", "same_evidence_stopped", reason=reason, count=len(self.failures))
        self.failures.add(reason)


_focused_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="au-focused")


class GraphNodes:
    def __init__(
        self,
        retriever: Optional[AUBankRetriever] = None,
        web_fallback: Optional[AUBankWebFallback] = None,
        cluster_manager: Optional[TicketClusterManager] = None,
        live_client=None,
    ):
        self.retriever = retriever or AUBankRetriever()
        self.web_fallback = web_fallback or AUBankWebFallback()
        self.cluster_manager = cluster_manager or TicketClusterManager(
            dense_model=self.retriever.searcher.dense_model
        )
        self.health = self.web_fallback.health if isinstance(self.web_fallback, AUBankWebFallback) else GroqHealth()
        self.provider = live_client.provider if live_client else "groq"
        self._primary_name = live_client.model if live_client else settings.LLM_MODEL_NAME
        self._backup_name = "" if live_client else settings.LLM_FALLBACK_MODEL_NAME.strip()
        self._last_provider = ContextVar("last_provider", default=self.provider)
        self._backup = {}
        self.llm = live_client or self._init_llm()
        if live_client:
            if settings.WEB_FALLBACK_ENABLED:
                self.web_fallback.use_groq_browser = False
            if (getattr(live_client, "allow_fallback", False) and settings.GROQ_FAILOVER_ENABLED
                    and settings.GROQ_API_KEY and settings.LLM_MODEL_NAME.strip()):
                self._backup_name = settings.LLM_MODEL_NAME.strip()
                backup = self._make_client(self._backup_name)
                self._backup = self._bindings(backup, self._backup_name)
        primary = self._bindings(self.llm, self._primary_name)
        self._safety = primary.get("safety")
        self._triage = primary.get("no_evidence_triage")
        self._intent_router = primary.get("classify_rewrite")
        self._evidence_writer = primary.get("grounded")
        self._claim_reviewer = primary.get("verify_claims")
        self._multi_reviewer = primary.get("verify_requests")
        self.confidence_threshold = float(getattr(settings, "RETRIEVAL_CONFIDENCE_THRESHOLD", 0.25))
        self.min_diagnostic_turns = int(getattr(settings, "MIN_DIAGNOSTIC_TURNS", 2))

    @staticmethod
    def _bindings(client, name):
        if client is None:
            return {}
        options = {"method": "json_schema", "strict": True} if name.startswith("openai/gpt-oss-") else {}
        return {
            "generate": client,
            "safety": client.with_structured_output(safety.SafetyDecision, **options),
            "classify_rewrite": client.with_structured_output(PlannedIntent, **options),
            "no_evidence_triage": client.with_structured_output(NoEvidenceDecision, **options),
            "grounded": client.with_structured_output(LiveDraft, **options),
            "verify_claims": client.with_structured_output(SingleRequestAudit, **options),
            "verify_requests": client.with_structured_output(ClaimAudit, **options),
        }

    def _call(self, role, primary, messages):
        checkpoint({"safety": "safety", "classify_rewrite": "understanding",
                    "grounded": "drafting", "verify_claims": "verifying",
                    "verify_requests": "verifying"}.get(role))
        def invoke(role, runnable, messages, *, model_name):
            response = model_call(role, runnable, messages, model_name=model_name)
            if response is None or (role == "generate" and (
                    not isinstance(getattr(response, "content", None), str) or not response.content.strip())):
                raise ModelUnavailable("empty provider response")
            self._last_provider.set(getattr(runnable, "provider", "groq"))
            return response

        candidates = [(self._primary_name, primary), (self._backup_name, self._backup.get(role))]
        if role == "no_evidence_triage":
            candidates = [(name, client) for name, client in candidates
                          if client is not None and self.health.ready(name)][:1]
        return self.health.invoke(role, messages, candidates, invoke)

    def screen_request(self, query, history, parent, category):
        try:
            result = self._call("safety", self._safety, safety.messages(query, history, parent, category))
            return safety.SafetyDecision.model_validate(result).decision
        except TurnCancelled:
            raise
        except Exception as exc:
            event("safety.provider", "unavailable", error=type(exc).__name__)
            return "unavailable"

    def model_route(self):
        """Local eligibility only. Health requests never spend provider quota."""
        if self.llm is not None and self.health.ready(self._primary_name):
            return "primary"
        if self._backup and self.health.ready(self._backup_name):
            return "fallback"
        return "local"

    def _init_llm(self):
        if settings.GROQ_API_KEY and self._backup_name and self._backup_name != self._primary_name:
            backup = self._make_client(self._backup_name)
            self._backup = self._bindings(backup, self._backup_name)
        return self._make_client(self._primary_name)

    @staticmethod
    def _make_client(model_name):
        api_key = getattr(settings, "GROQ_API_KEY", None)
        if not api_key:
            logger.warning("GROQ_API_KEY not configured; using grounded context fallback synthesizer.")
            return None
        try:
            from langchain_groq import ChatGroq

            return ChatGroq(
                api_key=api_key,
                model_name=model_name,
                temperature=0.1,
                max_tokens=1500,
                timeout=10,
                max_retries=0,
                reasoning_effort="low" if model_name.startswith("openai/gpt-oss-") else None,
            )
        except Exception as exc:
            logger.warning("ChatGroq initialization failed (%s); using fallback synthesizer.", type(exc).__name__)
            return None

    def _generate(self, system_prompt: str, user_prompt: str) -> Optional[str]:
        try:
            prompt = GenerationRequest(system_prompt=system_prompt, user_prompt=user_prompt)
            response = self._call("generate", self.llm, [("system", prompt.system_prompt), ("human", prompt.user_prompt)])
            result = GenerationResult(text=response.content if isinstance(response.content, str) else "")
            return result.text.strip() or None
        except ModelUnavailable as exc:
            logger.warning("LLM request failed (%s); using a local response.", type(exc).__name__)
            return None

    def input_guard_node(self, state: AgentState) -> dict:
        guard = validate_user_input(state.user_query)
        if state.incident or guard.incident:
            return dict(incident=state.incident or guard.incident, sanitized_query="",
                        guardrail_blocked=True, intent="troubleshooting")
        if guard.blocked or guard.pii_redacted:
            return {
                "sanitized_query": guard.sanitized_query,
                "guardrail_blocked": True,
                "guardrail_reason": guard.reason,
                "intent": "out_of_scope",
                "answer": guard.reason or "Please use AU Bank’s secure support channel for private account details.",
            }
        return {
            "sanitized_query": guard.sanitized_query,
            "guardrail_blocked": False,
        }

    def urgent_assistance_node(self, state: AgentState) -> dict:
        path = getattr(getattr(self.retriever, "expander", None), "parent_db_path", None)
        return urgent_response(state, path)

    @staticmethod
    def route_after_guard(state: AgentState) -> str:
        if state.incident:
            return "urgent"
        if state.guardrail_blocked:
            return "blocked"
        return "confirmed_ticket" if state.support_choice == "ticket" and state.diagnostic_notes else "proceed"

    @staticmethod
    def recent_conversation(state: AgentState) -> list[dict[str, str]]:
        return [
            {"role": turn["role"], "content": sanitize_pii(turn.get("content", ""))[0][:450]}
            for turn in state.chat_history[-8:]
            if turn.get("role") in {"user", "assistant"} and turn.get("content")
        ]

    def classify_turn_node(self, state: AgentState) -> dict:
        query = state.sanitized_query
        if not state.support_choice:
            if help_text := triage.ticket_help(query, state.language):
                return dict(intent="conversation", classifier="local_rules", memory_action="pause",
                            pending_requests=state.pending_requests, answer_source="local_prompt", answer=help_text)
            if topic := triage.offered_topic(state):
                return triage.focus(topic, state.language, "local_rules", None)
            kind = conversation_kind(query)
            if not state.pending_requests and dialogue.resolved(query):
                return self.direct_reply(state, "resolved")
            if not state.pending_requests and not state.diagnostic_notes and kind in {
                    "greeting", "thanks", "goodbye", "acknowledgement"}:
                return self.direct_reply(state, kind)
            rejected = bool(state.offered_topic_ids and triage.REJECT.fullmatch(query.strip()))
            if rejected or dialogue.explicit(query) or (state.failure_reason and dialogue.REFUSE.search(query)):
                return dict(intent="faq_inquiry", classifier="local_rules",
                            **triage.support(state, state.failure_reason or "requested", rejected=rejected))
            if not state.pending_requests and dialogue.REFUSE.search(query):
                return self.local_route(state)
        if state.support_choice == "continue" and state.failure_reason:
            message = {"en": "What other detail would you like to check?",
                       "hi": "आप और किस बात की जानकारी चाहते हैं?",
                       "hinglish": "Aap aur kya check karna chahenge?"}
            return dict(intent="faq_inquiry", classifier="local_rules", answer_source="local_prompt",
                        memory_action="pause", needs_clarification=True, answer=message[state.language],
                        diagnostic_notes=[], diagnostic_turn_count=0)
        if state.support_choice == "continue":
            return {"intent": "troubleshooting", "search_query": state.search_query,
                    "classifier": "local_rules"}
        scoped = application_route(state)
        if scoped:
            event("routing.scope", "clarify" if scoped.get("needs_clarification") else "resolved")
            return scoped

        def unavailable():
            if kind := conversation_kind(query):
                return self.direct_reply(state, kind)
            if not state.pending_requests:
                return self.local_route(state)
            event("memory.resolve", "unavailable")
            # A failed classifier isn't missing information from the user. Use the
            # screened local route and let English search resolve an in-scope reply.
            local = self.local_route(state)
            if local["intent"] in {"troubleshooting", "explicit_escalation", "conversation"}:
                return local
            if (dialogue.switched(query, state.pending_requests[-1]) or
                    GENERAL_AI_QUESTION.fullmatch(query) or offline.outside(offline.normalize(query))):
                return local
            return {"intent": "faq_inquiry", "classifier": "classifier_fallback", "cached_answer": None,
                    "prior_query": state.pending_requests[0], "pending_requests": state.pending_requests,
                    "memory_action": "continue"}

        if self._intent_router is None and not self._backup:
            return unavailable()
        context = {
            "clarification_budget": 0 if state.pending_requests else 1,
            "unanswered_user_requests": state.pending_requests,
            "recent_conversation": self.recent_conversation(state),
            "recent_source_labels": list(state.discovery_hints.values())[:3],
            "offered_topics": [{"id": t["id"], "title": t["title"]} for t in state.candidate_topics
                               if t["id"] in state.offered_topic_ids] or None,
            "explicit_previous_question": sanitize_pii(state.prior_query or "")[0][:350],
            "active_issue": state.diagnostic_notes[:1],
            "product_page": state.product_context,
            "language": state.language,
            "message": query[:2000],
        }
        model_input = json.dumps({k: v for k, v in context.items() if v is not None}, ensure_ascii=False, separators=(",", ":"))
        try:
            decision = IntentDecision.model_validate(self._call("classify_rewrite", self._intent_router, [
                ("system", rag_prompts.ROUTER),
                ("human", model_input),
            ]))
        except ModelUnavailable as exc:
            logger.warning("LLM intent classification unavailable (%s).", type(exc).__name__)
            return unavailable()
        except (OutputParserException, ValidationError):
            event("classifier", "invalid_output")
            logger.warning("LLM intent classification returned invalid structured output.")
            return unavailable()

        reply_language = decision.reply_language or state.language
        action = decision.memory_action if state.pending_requests else "new"
        if decision.intent == "conversation":
            kind = decision.conversation_kind or conversation_kind(query) or "acknowledgement"
            return self.direct_reply(state, kind, reply_language, self._last_provider.get())
        topic = triage.offered_topic(state, decision.selected_topic_id)
        if topic and decision.intent in {"banking", "clarification"}:
            return triage.focus(topic, reply_language, self._last_provider.get(),
                                self.safe_search_query(decision.search_query))
        if state.pending_requests and query.strip().casefold() == state.pending_requests[-1].strip().casefold():
            action = "new"
        if action == "pause" or decision.intent not in {"banking", "clarification"}:
            action = "new"
        active = state.pending_requests if action != "new" else []
        route = {"classifier": self._last_provider.get(), "memory_action": action, "pending_requests": active,
                 "request_mode": decision.request_mode}
        if state.pending_requests:
            route.update(prior_query=active[0] if action == "continue" else None, cached_answer=None)
            event("memory.resolve", action, count=len(active))
        if reply_language != state.language:
            # The API looked up a cached answer under the UI language.
            route.update(language=reply_language, cached_answer=None)
        if GENERAL_AI_QUESTION.fullmatch(query):
            return {**route, "intent": "out_of_scope", "answer": SCOPE_REPLY.get(reply_language, SCOPE_REPLY["en"])}
        if state.failure_reason:
            if active:
                route.update(gap_attempts=state.gap_attempts + 1)
            else:
                route.update(gap_attempts=0, offered_topic_ids=[], candidate_topics=[], rejected_topic_ids=[],
                             failure_reason="", diagnostic_notes=[], diagnostic_turn_count=0)
        if decision.request_mode == "explore" and active and decision.intent in {"banking", "clarification"}:
            if decision.needs_scope and not decision.search_query:
                return {**route, "intent": "faq_inquiry", **triage.goal_prompt(state)}
            return {**route, "intent": "faq_inquiry", "search_query": self.safe_search_query(decision.search_query)}
        if active and state.failure_reason and decision.intent in {"banking", "clarification"}:
            return {**route, "intent": "faq_inquiry", "search_query": self.safe_search_query(decision.search_query)}
        clarify = decision.intent == "clarification" or (decision.needs_scope and decision.intent == "banking")
        if clarify and active:
            # The user already answered a question. Resolve the combined request
            # instead of asking for progressively narrower preferences.
            event("routing.scope", "search_after_clarification")
            return {**route, "intent": "faq_inquiry", "cached_answer": None,
                    "search_query": self.safe_search_query(decision.search_query)}
        if clarify:
            question = (decision.clarification or "").strip()
            valid = (question.endswith("?") and question.count("?") == 1 and len(question) <= 200
                     and not re.search(r"\d|₹|%|https?://|[.!](?:\s|$)", question, re.I)
                     and not sanitize_pii(question)[1]
                     and not any(question.casefold() == turn["content"].strip().casefold()
                                 for turn in state.chat_history[-6:] if turn["role"] == "assistant"))
            if not valid and decision.request_mode == "explore":
                return {**route, "intent": "faq_inquiry", **triage.goal_prompt(state)}
            if not valid:
                question = {
                    "en": "Which product or variant do you mean? Please share only its name.",
                    "hi": "आप किस उत्पाद या विकल्प की बात कर रहे हैं? कृपया सिर्फ़ उसका नाम बताएं।",
                    "hinglish": "Aap kis product ya variant ki baat kar rahe hain? Sirf naam batayein.",
                }.get(reply_language, "Which product or variant do you mean?")
            event("routing.scope", "clarify")
            return {**route, "intent": "faq_inquiry", "answer": validate_output_answer(question, [], []),
                    "needs_clarification": True}
        if decision.intent == "banking":
            search_query = self.safe_search_query(decision.search_query)
            parts = []
            for raw in decision.subqueries[:2]:
                part = self.safe_search_query(raw)
                if part and part != search_query and self.english_terms(part) and part not in parts:
                    parts.append(part)
            return {**route, "intent": "faq_inquiry", "search_query": search_query, "subqueries": parts}
        if decision.intent in {"troubleshooting", "explicit_escalation"}:
            # The classifier can propose support. Only a confirmed button action creates a ticket.
            if decision.intent == "explicit_escalation" and not dialogue.allows_escalation_offer(query):
                return self.local_route(state)
            return {**route, "intent": decision.intent, "search_query": self.safe_search_query(decision.search_query)}
        if decision.intent == "out_of_scope" and self.has_banking_context(state) and not offline.outside(offline.normalize(query)):
            return {**route, "intent": "faq_inquiry", "search_query": self.safe_search_query(decision.search_query)}
        return {**route, "intent": "out_of_scope", "answer": SCOPE_REPLY.get(reply_language, SCOPE_REPLY["en"])}

    @staticmethod
    def has_banking_context(state: AgentState) -> bool:
        query = state.sanitized_query
        prior = dialogue.resolve(query, state.chat_history, state.prior_query)
        return has_banking_topic(query) or bool(prior or (state.product_context and PAGE_REFERENCE.search(query)))

    @staticmethod
    def safe_search_query(query: str | None) -> str | None:
        if not query:
            return None
        cleaned = validate_user_input(" ".join(query.split())[:280])
        return cleaned.sanitized_query if not (cleaned.blocked or cleaned.pii_redacted) else None

    @staticmethod
    def local_route(state: AgentState) -> dict:
        query = state.sanitized_query
        route = {"classifier": "classifier_fallback"}
        text = offline.normalize(query)
        if dialogue.resolved(query):
            return GraphNodes.direct_reply(state, "resolved")
        if kind := conversation_kind(query) or offline.small_talk(text):
            return GraphNodes.direct_reply(state, kind)
        decline = {**route, "intent": "out_of_scope", "answer": SCOPE_REPLY.get(state.language, SCOPE_REPLY["en"])}
        if GENERAL_AI_QUESTION.fullmatch(query) or offline.outside(text):
            return decline
        intent = classify_intent(query, state.diagnostic_turn_count)
        if intent == "explicit_escalation" or (state.diagnostic_turn_count and intent == "troubleshooting"):
            return {**route, "intent": intent}
        strong, weak = offline.signals(text)
        prior = dialogue.resolve(query, state.chat_history, state.prior_query) or state.product_context
        if prior and not strong and (offline.follow_up(text) or weak or dialogue.REFERENCE.search(text)):
            context = GraphNodes.safe_search_query(prior)
            if context:
                return {**route, "intent": intent, "search_query": f"{context} | {query}"}
        if strong or weak >= 2 or has_banking_topic(query) or intent == "troubleshooting" or ESCALATION_KEYWORDS.search(query):
            return {**route, "intent": intent}
        if weak:
            return {**route, "intent": "faq_inquiry", "needs_clarification": True,
                    "answer": offline.ASK.get(state.language, offline.ASK["en"])}
        return decline

    @staticmethod
    def route_after_classification(state: AgentState) -> str:
        if state.answer and (state.intent in {"conversation", "out_of_scope"} or state.needs_clarification
                             or state.answer_source == "local_prompt"):
            return "direct"
        if state.intent == "faq_inquiry" and state.cached_answer and state.cached_citations:
            return "cache"
        if state.intent == "explicit_escalation":
            return "offer_support"
        return "conversation" if state.intent == "conversation" else "retrieve"

    @staticmethod
    def cached_answer_node(state: AgentState) -> dict:
        urls = [citation.url for citation in state.cached_citations]
        urls.extend(doc["url"] for citation in state.cached_citations for doc in citation.documents)
        event("cache.use", "hit", citations=len(state.cached_citations))
        return {"answer": validate_output_answer(state.cached_answer, [], [], citation_urls=urls),
                "citations": state.cached_citations}

    @staticmethod
    def direct_reply(state, kind, language=None, classifier="local_rules"):
        language = language or state.language
        responses = RESPONSES.get(language, RESPONSES["en"])
        result = dict(intent="conversation", classifier=classifier, conversation_kind=kind,
                      language=language, answer=responses.get(kind, responses["acknowledgement"]),
                      answer_source="local_prompt", memory_action="pause", pending_requests=state.pending_requests)
        if kind == "resolved":
            result.update(diagnostic_turn_count=0, diagnostic_notes=[])
        return result

    def conversation_node(self, state: AgentState) -> dict:
        kind = state.conversation_kind or conversation_kind(state.sanitized_query) or "acknowledgement"
        reply = self.direct_reply(state, kind)
        return {k: v for k, v in reply.items() if k in {
            "answer", "answer_source", "diagnostic_turn_count", "diagnostic_notes"}}

    def no_evidence_triage_node(self, state: AgentState) -> dict:
        reason = state.failure_reason or "insufficient_evidence"
        query = state.sanitized_query
        rejected = bool(state.offered_topic_ids and triage.REJECT.fullmatch(query.strip()))
        if rejected or dialogue.explicit(query) or dialogue.REFUSE.search(query) or reason == "conflict":
            return triage.support(state, reason, rejected=rejected)
        if state.request_mode == "explore" and state.gap_attempts < 2:
            return triage.goal_prompt(state)
        if state.request_mode == "locate":
            return triage.locator(state)
        if (state.gap_attempts >= 2 or reason == "provider_unavailable" or state.selected_topic_id
                or (not state.candidate_topics and not triage.CONCEPT.fullmatch(query))
                or (self._triage is None and not self._backup)):
            return triage.unavailable(state, reason)
        payload = dict(language=state.language, original_question=query,
                       unanswered_user_requests=state.pending_requests, failure_reason=reason,
                       gap_attempts=state.gap_attempts, already_offered_ids=state.offered_topic_ids,
                       candidate_topics=state.candidate_topics[:3])
        try:
            decision = NoEvidenceDecision.model_validate(self._call("no_evidence_triage", self._triage, [
                ("system", rag_prompts.TRIAGE_NO_EVIDENCE),
                ("human", json.dumps(payload, ensure_ascii=False, separators=(",", ":"))),
            ]))
        except (ModelUnavailable, OutputParserException, ValidationError):
            return triage.unavailable(state, reason)
        return triage.render(state, decision)

    @staticmethod
    def english_terms(text):
        # Catch untranslated scripts and common Romanized Hindi function words.
        return bool(text and re.search("[a-z]", text, re.I) and not re.search(
            r"[\u0900-\u097f]|\b(?:kya|kaise|kitn[aei]|chahiye|liye|mujhe|hai[n]?|hoga|"
            r"batao|nahi|mein|milta|khul[e]?ga|aur|ka|ki|ke|ko|se)\b", text, re.I))

    def english_search(self, state, candidate):
        # Reply preferences are independent of the language of the search index.
        if state.support_choice == "continue" and state.search_query and self.english_terms(candidate):
            event("english_search", "continued")
            return candidate
        if state.selected_topic_id and self.english_terms(candidate):
            return candidate
        routed = state.classifier in ("groq", "deepseek") or (
            state.classifier == "local_rules" and state.memory_action == "continue" and bool(state.pending_requests)
        )
        if self.english_terms(candidate) and (
                (routed and state.search_query) or
                (not routed and self.llm is None and not self._backup)):
            return candidate
        if self.llm is not None or self._backup:
            translated = self._generate(
                rag_prompts.TRANSLATE,
                json.dumps({"request": state.sanitized_query, "candidate": candidate,
                            "unanswered_user_requests": state.pending_requests,
                            "recent_conversation": self.recent_conversation(state),
                            "prior": sanitize_pii(state.prior_query or "")[0][:350],
                            "page": state.product_context}, ensure_ascii=False, separators=(",", ":")))
            result = self.safe_search_query(translated)
            if self.english_terms(result):
                event("english_search", "translated")
                return result
        event("english_search", "unavailable")
        return ""

    def focused_evidence(self, state, query):
        """Search independently and apply the same threshold and sanitization to each part."""
        from app.retrieval.calibration import select_evidence
        checkpoint()
        try:
            with span("retrieval.focused", chars=len(query)):
                batch = self.retriever.retrieve(query=query, original_query=None,
                                                current_url=state.current_url, category=state.category,
                                                top_n=getattr(settings, "FINAL_PARENT_TOP_N", 5))
                parents = sanitize_retrieved_parents(batch.results, batch.query)
                return select_evidence(batch.query, parents, self.confidence_threshold)[:3]
        except TurnCancelled:
            raise
        except Exception as exc:
            event("retrieval.focused", "failed", error=type(exc).__name__)
            return []

    def retrieve_and_sanitize_node(self, state: AgentState) -> dict:
        search_query = state.search_query or state.sanitized_query
        if not state.search_query:
            if state.support_choice == "continue" and state.diagnostic_notes:
                search_query = state.diagnostic_notes[0]
            elif state.intent != "faq_inquiry" and state.diagnostic_notes:
                search_query = f"{state.diagnostic_notes[0]} | {state.sanitized_query}"
            elif state.prior_query:
                search_query = plan(state.sanitized_query, state.prior_query).primary
            elif state.product_context and PAGE_REFERENCE.search(search_query) and not NAMED_PRODUCT.search(search_query):
                search_query = f"{state.product_context} | {search_query}"

        candidate = search_query
        if not self.llm and not self._backup and not state.search_query:
            previous = next((t.get("content", "") for t in reversed(state.chat_history[-6:])
                             if t.get("role") == "user" and t.get("content") != state.sanitized_query), "")
            local = plan(candidate, previous if not state.prior_query and candidate == state.sanitized_query else "")
            candidate = self.safe_search_query(local.primary) or candidate
        search_query = self.english_search(state, candidate)
        event("query.rewrite", "ready" if search_query else "unavailable",
              rewritten=bool(search_query and search_query != state.sanitized_query),
              chars=len(search_query or ""), router_chars=len(state.search_query or ""),
              translated=bool(search_query and search_query != candidate))
        if not search_query:
            return dict(retrieved_parents=[], web_hits=[], used_web_fallback=False,
                        top_confidence=0.0, citations=[], trace=list(state.trace), search_query="")
        capture("query", original=state.sanitized_query, rewritten_query=search_query)
        checkpoint("retrieving")
        # Preserve a short English product name as the primary search. Do not
        # let speculative attributes in the rewrite displace exact title hits.
        raw = state.sanitized_query.strip(" .!?")
        short_name = (not state.pending_requests and not state.selected_topic_id and not state.prior_query
                      and self.english_terms(raw) and 2 <= len(raw.split()) <= 4
                      and re.fullmatch(r"[a-zA-Z][a-zA-Z0-9 &-]*", raw)
                      and not re.search(r"(?i)\b(what|how|which|when|why|who|can|tell|show|my|this|that|it|please)\b", raw)
                      and raw.casefold() in search_query.casefold())
        dual = (settings.DUAL_SEARCH and not state.prior_query and not state.pending_requests
                and not state.selected_topic_id and self.english_terms(raw))
        if short_name:
            event("query.product", "original")
            search_query = raw
        retrieval_res = self.retriever.retrieve(
            query=search_query,
            original_query=(self.safe_search_query(state.sanitized_query) if not state.pending_requests and not state.selected_topic_id
                            and (dual or not short_name) else None),
            current_url=next((t["url"] for t in state.candidate_topics
                              if t["id"] == state.selected_topic_id), state.current_url),
            category=state.category,
            top_n=getattr(settings, "FINAL_PARENT_TOP_N", 5),
        )
        search_query = retrieval_res.query or search_query
        with span("sanitize"):
            parents = sanitize_retrieved_parents(retrieval_res.results, search_query)
        for before, after in zip(retrieval_res.results, parents):
            event("context", parent=before.parent_id, original_chars=len(before.full_text),
                  chars=len(after.full_text), _content={"before": before.full_text, "after": after.full_text})
        trace = list(state.trace)
        if (timings := retrieval_res.timings) is not None:
            trace.extend((
                TraceStep(stage="hybrid_search", elapsedMs=round(timings.hybrid_ms, 1), count=timings.child_count),
                TraceStep(
                    stage="rerank", elapsedMs=round(timings.rerank_ms, 1),
                    outcome="complete" if self.retriever.reranker.enabled and timings.child_count else "skipped",
                ),
                TraceStep(stage="hydrate", elapsedMs=round(timings.hydrate_ms, 1), count=len(parents)),
            ))
        from app.retrieval.calibration import select_evidence
        unfiltered = parents
        selected = select_evidence(search_query, parents, self.confidence_threshold)
        if state.selected_topic_id:
            selected = sorted(selected, key=lambda p: p.parent_id != state.selected_topic_id)
        selected_ids = {p.parent_id for p in selected}
        top_score = selected[0].score if selected else 0.0

        for parent in parents:
            event("threshold", "keep" if parent.parent_id in selected_ids else "drop",
                  parent=parent.parent_id, score=parent.score, threshold=self.confidence_threshold,
                  chars=len(parent.full_text))
        parents = selected
        if state.intent == "faq_inquiry" and state.subqueries and not short_name:
            groups = [selected]
            parts = {}
            primary_key = " ".join(search_query.casefold().split())
            def signature(text):
                # Preserve negations, numbers and comparison operators for distinct questions.
                return tuple(re.findall(r"\w+(?:[.,]\d+)*%?|[<>≤≥=₹$]+",text.casefold()))
            seen_parts={signature(primary_key)}
            for part in state.subqueries[:2]:
                query = self.safe_search_query(part)
                key = " ".join((query or "").casefold().split())
                if query and key != primary_key and self.english_terms(query) and signature(query) not in seen_parts:
                    parts.setdefault(key, query)
                    seen_parts.add(signature(query))
            checkpoint()
            if len(parts) > 1:
                with span("retrieval.parallel", count=len(parts)):
                    jobs = [_focused_pool.submit(copy_context().run, self.focused_evidence, state, q)
                            for q in parts.values()]
                    try:
                        groups.extend(job.result() for job in jobs)
                    finally:
                        for job in jobs:
                            job.cancel()
            elif parts:
                groups.append(self.focused_evidence(state, next(iter(parts.values()))))
            checkpoint()
            # Interleave results so one aspect cannot consume all six source slots.
            mixed = {}
            for depth in range(6):
                for group in groups:
                    if depth < len(group):
                        parent = group[depth]
                        mixed.setdefault(parent.parent_id, parent)
            parents = list(mixed.values())[:6]
            event("retrieval.compound", "complete", count=len(groups) - 1, selected=len(parents))
        candidates = triage.topics([*parents, *unfiltered])
        ranked("selected", parents)
        return {
            "retrieved_parents": parents,
            "candidate_topics": candidates or state.candidate_topics,
            "web_hits": [],
            "used_web_fallback": False,
            "top_confidence": top_score,
            "citations": [],
            "trace": trace,
            "search_query": search_query,
        }

    def route_after_retrieval(self, state: AgentState) -> str:
        if state.intent == "faq_inquiry":
            return "answer_faq"
        return "ask_diagnostic"

    @staticmethod
    def _format_context_block(state: AgentState) -> str:
        blocks = []
        for idx, p in enumerate(state.retrieved_parents[:4], start=1):
            blocks.append(f"[Source {idx}: {p.title} ({p.url})]\n{p.full_text[:1800]}")
        for idx, w in enumerate(state.web_hits[:2], start=len(blocks) + 1):
            blocks.append(f"[Web Source {idx}: {w.title} ({w.url})]\n{w.snippet}")
        return "\n\n---\n\n".join(blocks)

    def draft_grounded(self, state, sources, *, gaps=None, recovery=None, repair_reason=None):
        from app.retrieval.calibration import disputed_rates, source_type

        def missing(reason):
            if recovery is not None:
                recovery.last_failure = reason
            if gaps is not None:
                gaps.append("missing_evidence")
            event("evidence_gap", "seek_evidence", reason=reason)

        def recover(reason, feedback=None):
            # One shared regeneration budget across local, cached and fresh evidence.
            # The retry sees no rejected text and passes the complete review pipeline.
            if reason not in rag_prompts.REPAIR_HINTS:
                return missing(reason)
            if recovery is not None:
                recovery.rejected(reason)
            if settings.AU_SINGLE_PASS or recovery is None or recovery.stopped or recovery.repaired or repair_reason:
                return missing(reason)
            recovery.repaired = True
            event("writer.repair", "started", reason=reason)
            result = self.draft_grounded(state, sources, gaps=gaps, recovery=recovery,
                                         repair_reason={"check": reason, **(feedback or {})})
            event("writer.repair", "accepted" if result else "rejected", reason=reason)
            if not result and not gaps:
                missing(reason)
            return result

        if not sources or (self._evidence_writer is None and not self._backup):
            available = self._evidence_writer is not None or bool(self._backup)
            if not sources and available and gaps is not None:
                gaps.append("no_sources")
            event("writer", "no_sources" if available else "unavailable")
            return None
        # Keep the original source order and scope, omitting exact duplicates
        # before assigning the shared writer/reviewer source numbers.
        as_of = recovery.as_of if recovery else india_today()
        disputed = recovery.disputed if recovery else []
        unique = {}
        for item, text in [*disputed, *sources]:
            unique.setdefault((item.url, item.title, text), (item, text))
        sources = list(unique.values())
        if not getattr(state, "selected_topic_id", None):
            sources.sort(key=lambda pair: source_type(pair[0].url) == "blog")
        from app.graph.source_budget import prepare
        sources = prepare(sources, preserve=bool(disputed or getattr(state, "selected_topic_id", None)),
                          query=state.search_query or state.sanitized_query)
        event("writer.budget",selected=len(sources),count=len(unique),chars=sum(len(t) for _,t in sources))
        if not sources:
            if gaps is not None:
                gaps.append("insufficient_evidence")
            return None
        evidence(sources)
        pairs = disputed_rates(sources, state.search_query or state.sanitized_query)

        def conflict():
            if recovery is not None:
                recovery.disputed = sources
            if gaps is not None:
                gaps.append("conflict")
            event("evidence.conflict", "withheld", count=len(sources))

        try:
            draft = LiveDraft.model_validate(self._call("grounded", self._evidence_writer, [
                ("system", rag_prompts.WRITER + rag_prompts.LIVE_CONFLICT + ("\n" + rag_prompts.REPAIR if repair_reason else "")),
                ("human", json.dumps({
                    "as_of_ist": as_of, "prior_conflict": bool(disputed),
                    "request_mode": getattr(state, "request_mode", "standard"),
                    "language": state.language, "original_question": state.sanitized_query,
                    **({"chosen_topic": sources[0][0].title} if getattr(state, "selected_topic_id", None) else {}),
                    "search_query": state.search_query or state.sanitized_query,
                    "unanswered_user_requests": state.pending_requests,
                    **({"failure": repair_reason, "guidance": rag_prompts.REPAIR_HINTS.get(
                        repair_reason["check"], "Check each full identifier, numeric value and unit against its own row."
                    )} if repair_reason else {}),
                    "passages": grounding.passage_payload(sources),
                }, ensure_ascii=False, separators=(",", ":"))),
            ]))
        except ModelUnavailable as exc:
            if recovery is not None:
                recovery.last_failure = "provider_unavailable"
            logger.warning("LLM evidence check unavailable (%s).", type(exc).__name__)
            return None
        except (OutputParserException, ValidationError):
            event("writer", "invalid_output")
            return None
        writer_provider = self._last_provider.get()
        if any(source_type(sources[n-1][0].url) == "blog" for n in draft.source_numbers
               if 1 <= n <= len(sources)) and any(source_type(i.url) in {"pdf", "schedule"} for i, _ in sources):
            return conflict()
        if draft.unresolved_conflict:
            return conflict()
        if getattr(state, "selected_topic_id", None) and draft.claims and 1 not in draft.source_numbers:
            return missing("chosen_topic_omitted")
        if not draft.claims:
            event("writer", "insufficient_evidence")
            if gaps is not None:
                gaps.append("insufficient_evidence")
            return None
        if any(
            number < 1 or number > len(sources) for number in draft.source_numbers
        ):
            event("writer", "invalid_source_selection")
            return recover("invalid_source_selection")
        event("writer.selection", numbers=",".join(map(str, draft.source_numbers)))
        selected = [sources[number - 1] for number in draft.source_numbers]
        if any(not is_au_bank_url(item.url) for item, _ in selected):
            event("grounding", "invalid_source")
            return None
        passages = {i: sources[i - 1][1] for i in draft.source_numbers}
        resolved = []
        dropped_claims = []
        for index, claim in enumerate(draft.claims, 1):
            n = claim.source_number
            verdict = check_claims([claim], {n: passages[n]}, state.sanitized_query,
                                   resolved=resolved, urls={n: sources[n-1][0].url})
            if verdict != "accepted":
                dropped_claims.append(dict(rank=index, source_number=n, reason=verdict,
                                           summary=sanitize_pii(claim.text)[0][:200]))
                event("grounding", verdict, reason="claim", rank=index, number=n,
                      _content={"dropped_claims": json.dumps(dropped_claims[-1:], ensure_ascii=False)})
        if dropped_claims:
            first = dropped_claims[0]
            if all(d["reason"] == "partial_word" for d in dropped_claims):
                spans = [dict(source_number=d["source_number"], text=line)
                         for d in dropped_claims for line in passages[d["source_number"]].splitlines()
                         if draft.claims[d["rank"]-1].quote.strip() in line]
                if spans:
                    return recover("quote_boundary", dict(spans=spans[:4]))
            if not resolved:
                return missing(first["reason"])
            selected = [sources[c.source_number-1] for c in resolved]
        # Reject non-displayable text before spending a review call. Reuse the
        # single repair budget and never expose a redacted or unreviewed draft.
        composed = "\n".join(c.text.strip() for c in resolved)
        urls = [item.url for item, _ in selected]
        spans = [dict(source_number=c.source_number, text=c.quote) for c in resolved]
        if not composed or validate_output_answer(composed, [], [], citation_urls=urls) != composed:
            event("validation", "modified", scope="draft")
            return missing("output_modified") if dropped_claims else recover("wording", dict(spans=spans))
        if not dropped_claims:
            if grounding.decision_missing(state.sanitized_query, composed):
                return recover("direct_decision_missing", dict(spans=spans))
            if len({grounding.compact(c.text).casefold() for c in resolved}) != len(resolved):
                return recover("duplicate", dict(spans=spans))
        # The reviewer and the displayed citations must see identical evidence.
        draft = draft.model_copy(update={"claims": resolved})
        role, reviewer, schema = (
            ("verify_requests", self._multi_reviewer, ClaimAudit) if state.pending_requests
            else ("verify_claims", self._claim_reviewer, SingleRequestAudit)
        )
        if reviewer is None and not self._backup.get(role):
            event("grounding", "unavailable")
            return None
        if recovery is not None:
            key = (draft.model_dump_json(), tuple(d["rank"] for d in dropped_claims),
                   tuple((item.url, item.title, text) for item, text in sources))
            if key in recovery.reviewed:
                event("grounding.retry", "duplicate_draft")
                return missing("duplicate_draft")
            recovery.reviewed.add(key)
        messages = review_messages(state, draft, sources, as_of=as_of, prior_conflict=bool(disputed),
                                   dropped_claims=dropped_claims)
        turns = 1 if getattr(state, "request_mode", "") == "refine" else len(state.pending_requests) + 1
        try:
            for attempt in range(1 if settings.AU_SINGLE_PASS else 2):
                audit = schema.model_validate(self._call(role, reviewer, messages))
                verdict = audit.result(len(draft.claims), turns)
                if verdict == "accepted" and getattr(state, "selected_topic_id", None) and 1 not in draft.source_numbers:
                    verdict = "incomplete"
                if verdict == "accepted" and dropped_claims and (
                        all(grounding.metadata_only(c.text) for c in resolved)
                        or grounding.decision_missing(state.sanitized_query, composed)
                        or any(grounding.material_omission(d["summary"], composed) for d in dropped_claims)):
                    verdict = "incomplete"
                if verdict == "accepted" and not valid_resolutions(
                        audit, draft, sources, prior_conflict=bool(disputed), as_of=as_of,
                        question=" ".join([*state.pending_requests, state.sanitized_query])):
                    verdict = "conflict"
                if verdict == "accepted" and pairs - {(r.chosen, r.alternative) for r in audit.resolutions}:
                    verdict = "conflict"
                omitted = sorted(set(range(1, len(draft.claims) + 1)) - set(audit.supported_ids))
                event("grounding.audit", verdict, count=len(draft.claims), retry_count=attempt,
                      rejected_ids=",".join(map(str, omitted)) or "none")
                if isinstance(audit, ClaimAudit):
                    # Log bounded ordinals only, never user text or arbitrary model numbers.
                    ids = [str(i) if 1 <= i <= 99 else "invalid" for i in audit.covered_turns[:10]]
                    event("memory.coverage", verdict, count=turns, selected=len(set(audit.covered_turns)),
                          expected_ids=",".join(map(str, range(1, turns + 1))),
                          returned_ids=",".join(ids) or "empty", retry_count=attempt)
                else:
                    event("memory.coverage", verdict, count=1, scope="single", retry_count=attempt)
                if verdict not in {"invalid_claim_ids", "invalid_turn_ids"} or attempt:
                    break
                if recovery is not None:
                    if recovery.rechecked or settings.AU_SINGLE_PASS:
                        break
                    recovery.rechecked = True
                event("review_retry", verdict)
                messages = [("system", messages[0][1] + "\n" + rag_prompts.RECHECK), *messages[1:]]
        except ModelUnavailable as exc:
            if recovery is not None:
                recovery.last_failure = "provider_unavailable"
            logger.warning("LLM claim review unavailable (%s).", type(exc).__name__)
            event("grounding", "unavailable")
            return None
        except (OutputParserException, ValidationError):
            event("grounding", "invalid_output")
            return None
        event("grounding", verdict, count=len(draft.claims), selected=len(set(audit.supported_ids)),
              missing_count=len(audit.missing_aspects),
              _content={"draft": composed, "missing_aspects": json.dumps(audit.missing_aspects, ensure_ascii=False)})
        if verdict == "conflict":
            return conflict()
        if verdict in {"unsupported", "incomplete", "missing_evidence"}:
            return missing(verdict)
        if verdict != "accepted":
            return None

        # There is no free-form answer outside the independently approved claims.
        # Display the verified passages instead of a possibly unrelated
        # preview of the first child chunk on the same page.
        by_url = {}
        for claim in draft.claims:
            item = sources[claim.source_number - 1][0]
            if item.url not in by_url:
                by_url[item.url] = (item, [])
            quotes = by_url[item.url][1]
            if claim.quote not in quotes:
                quotes.append(claim.quote)
        citations = [item.model_copy(update={"excerpt": " … ".join(quotes)})
                     for item, quotes in by_url.values()]
        with span("output_validation"):
            answer = validate_output_answer(composed, [], [], citation_urls=[item.url for item in citations])
        if not answer or answer != composed:
            event("validation", "modified")
            return None
        for choice in audit.resolutions:
            event("evidence.conflict", "resolved", reason=choice.basis, number=choice.chosen,
                  rank=choice.alternative)
        event("validation", "accepted", citations=len(citations))
        return {"answer": answer, "answer_source": writer_provider, "citations": citations}

    def grounded_answer_node(self, state: AgentState) -> dict:
        if state.search_query == "" and state.pending_requests:
            service_error = {
                "en": "I couldn’t process your reply right now. Please try again later.",
                "hi": "अभी आपका जवाब समझने में समस्या आ रही है। कृपया थोड़ी देर बाद फिर कोशिश करें।",
                "hinglish": "Abhi aapka jawab process nahi ho paaya. Thodi der baad phir koshish karein.",
            }
            return {"answer": service_error.get(state.language, service_error["en"]),
                    "answer_source": "no_evidence", "generation_failed": True,
                    "fallback_reason": "weak_evidence", "citations": []}
        if state.search_query == "":
            prompts = {
                "hi": "अभी अनुवाद उपलब्ध नहीं है। क्या आप अपना सवाल अंग्रेज़ी में लिख सकते हैं?",
                "hinglish": "Abhi translation available nahi hai. Kya aap apna sawaal English mein likh sakte hain?",
            }
            return {"answer": prompts.get(state.language, "Could you rephrase your question in English?"),
                    "answer_source": "local_prompt", "needs_clarification": True, "citations": []}
        parents = state.retrieved_parents[:6]
        if state.selected_topic_id:
            # Keep conflicting passages available to the auditor.
            if not parents or parents[0].parent_id != state.selected_topic_id:
                return triage.unavailable(state, "topic_unavailable")
        local = self.local_evidence(parents)
        if state.selected_topic_id and (not local or local[0][0].url != parents[0].url):
            return triage.unavailable(state, "topic_unavailable")
        if settings.AU_ENV=="local" and settings.AU_LOCAL_EXCERPTS and not self.llm and not self._backup:
            return self.preview(local)
        return self.answer_with_evidence(state, local)

    @staticmethod
    def preview(local):
        """Offline development only. Explicitly label excerpts and never initiate actions."""
        evidence(local)
        for item, body in local:
            text = complete_excerpt(body, 800)
            if text and "[FILTERED]" not in text:
                return dict(answer="Offline source excerpt · " + validate_output_answer(
                    text, [], [], citation_urls=[item.url]), answer_source="local_excerpt",citations=[item])
        return dict(answer="No matching AU excerpt was found. Please clarify the service or product.",
                    answer_source="no_evidence",needs_clarification=True,citations=[])

    @staticmethod
    def local_evidence(parents):
        local = []
        for parent in parents:
            if not is_au_bank_url(parent.url) or urlsplit(parent.url).path.rstrip("/") == "/service-fee":
                # This scraped page interleaves variant selectors and unlabeled tables.
                # The separately ingested source PDF preserves the exact column.
                continue
            excerpt = readable_excerpt(parent.matched_child_text)
            # PDF rows are already cleaned and kept together with their scope.
            # The generic excerpt filter drops standalone headings and short values.
            table = ".pdf" in parent.url.casefold()
            body = parent.full_text.strip() if table else readable_excerpt(parent.full_text)
            if not body and not excerpt:
                continue
            local.append((CitationItem(
                title=parent.title, url=parent.url, sub_topic=parent.sub_topic,
                is_page_match=parent.is_page_match, excerpt=complete_excerpt(excerpt, 380) or None, documents=parent.documents,
            ), body if excerpt in body else f"{excerpt}\n{body}"))
        return local

    @staticmethod
    def trace_web_evidence(answer, pages):
        from app.observability import fingerprint
        cited = {item.url for item in answer.get("citations", [])}
        for item, text in pages:
            event("web.evidence", "cited" if item.url in cited else "unused",
                  source=fingerprint(item.url), chars=len(text))

    def answer_with_evidence(self, state, local):
        gaps, recovery = [], VerificationBudget()
        if answer := self.draft_grounded(state, local, gaps=gaps, recovery=recovery):
            event("web.gate", "skipped", reason="local_verified")
            return answer
        if recovery.disputed:
            return triage.support(state, "conflict")
        if recovery.last_failure == "provider_unavailable":
            return triage.unavailable(state, recovery.last_failure)
        if not settings.WEB_FALLBACK_ENABLED:
            reason = recovery.last_failure or (gaps[-1] if gaps else "validation_failed")
            event("web.gate", "skipped", reason="disabled")
            return dict(answer="", evidence_gap=True, failure_reason=reason, citations=[])
        # Try a second local query before consulting official pages.
        query = state.search_query or state.sanitized_query
        if settings.AU_SINGLE_PASS:
            event("recovery", "disabled",reason="single_pass")
            message = {
                "en":"I couldn't verify this from AU's published information. Please confirm the applicable terms with AU Bank.",
                "hi":"एयू की उपलब्ध जानकारी से इसकी पुष्टि नहीं हुई। कृपया लागू शर्तें एयू बैंक से जाँच लें।",
                "hinglish":"AU ki published information se iski pushti nahi ho paayi. Kripya AU Bank se applicable terms confirm karein.",
            }.get(state.language,"I could not verify this from AU's published information.")
            if recovery.disputed:
                message=rag_prompts.CONFLICT_REPLY.get(state.language,message)
            return dict(answer=message,
                        answer_source="no_evidence", fallback_reason="weak_evidence", citations=[])
        if gaps and (state.subqueries or gaps[-1] in {"no_sources", "insufficient_evidence", "conflict",
                                                       "missing_evidence", "unresolved_coverage"}):
            phrase = self._generate(rag_prompts.EXPAND, json.dumps({
                "question": state.sanitized_query, "searches": [query, *state.subqueries],
                "unanswered_user_requests": state.pending_requests,
                "failure": gaps[-1], "titles": [item.title for item, _ in local],
            }, ensure_ascii=False, separators=(",", ":")))
            alternate = self.safe_search_query(phrase)
            previous = {q.casefold() for q in [query, *state.subqueries]}
            if (alternate and self.english_terms(alternate) and alternate.casefold() not in previous
                    and alternate.casefold() != "none" and len(alternate) <= 200):
                extra = self.local_evidence(self.focused_evidence(state, alternate))
                existing = {(item.url, text) for item, text in local}
                new = [(item, text) for item, text in extra if (item.url, text) not in existing]
                event("retrieval.recovery", "expanded" if new else "unchanged", count=len(new))
                if new:
                    local = [*new[:2], *local][:8]
                    gaps.clear()
                    result = self.draft_grounded(state, local, gaps=gaps, recovery=recovery)
                    if result:
                        event("web.gate", "skipped", reason="expanded_local_verified")
                        return result
        if recovery.disputed:
            return triage.support(state, "conflict")
        if recovery.last_failure == "provider_unavailable":
            return triage.unavailable(state, recovery.last_failure)
        # Only an explicit evidence gap permits a network lookup.
        search = bool(gaps) and gaps[-1] in {
            "no_sources", "insufficient_evidence", "missing_evidence", "conflict", "unresolved_coverage",
        }
        event("web.gate", "search" if search else "skipped",
              reason=gaps[-1] if gaps else "generation_or_validation_failed")

        started = time.perf_counter()
        diagnostics = []
        options = {}
        trace = list(state.trace)
        cached_hits = []
        seen_evidence = {(item.url, " ".join(text.split())) for item, text in local}

        def new_evidence(hit):
            key = (hit.url, " ".join(hit.snippet.split()))
            if not key[1] or key in seen_evidence:
                return False
            seen_evidence.add(key)
            return True

        if isinstance(self.web_fallback, AUBankWebFallback):
            options = {"diagnostics": diagnostics, "hints": state.discovery_hints}
            if search and self.web_fallback.page_selector is not None:
                cached_hits = sanitize_web_hits(self.web_fallback.cached_hits(query, state.discovery_hints))
                cached_web = [(CitationItem(title=hit.title, url=hit.url, sub_topic="Official AU Bank page",
                                            excerpt=hit.snippet[:380]), hit.snippet)
                              for hit in cached_hits if new_evidence(hit)]
                cached_answer = None
                if cached_web:
                    extra = local[:2]  # Same page can supply complementary sections.
                    gaps.clear()
                    cached_answer = self.draft_grounded(state, [*cached_web, *extra], gaps=gaps, recovery=recovery)
                    search = bool(gaps)
                elapsed = round((time.perf_counter() - started) * 1000, 1)
                trace.append(TraceStep(stage="web_cache", elapsedMs=elapsed, count=len(cached_web),
                                       outcome="hit" if cached_answer else "miss"))
                event("web.cache_check", "accepted" if cached_answer else
                      "insufficient" if cached_web else "miss", elapsed, count=len(cached_web))
                if cached_web:
                    self.trace_web_evidence(cached_answer or {}, cached_web)
                if cached_answer:
                    return {**cached_answer, "trace": trace, "used_web_fallback": True}
                started = time.perf_counter()
        if search:
            checkpoint("web")
        candidates = []
        if search:
            with span("tool.official_web"):
                candidates = self.web_fallback.search(query, **options)
        checkpoint()
        web_hits = [hit for hit in sanitize_web_hits(candidates)
                    if urlsplit(hit.url).path.rstrip("/") != "/service-fee" and new_evidence(hit)]
        outcome = "hit" if web_hits else (diagnostics[0] if diagnostics else "miss" if search else "skipped")
        trace = [*trace, TraceStep(
            stage="web_search", elapsedMs=round((time.perf_counter() - started) * 1000, 1),
            outcome=outcome, count=len(web_hits),
        )]
        event("web_search", outcome, trace[-1].elapsedMs, count=len(web_hits))
        web = [(CitationItem(title=hit.title, url=hit.url, sub_topic="Official AU Bank page",
                             excerpt=hit.snippet[:380]), hit.snippet) for hit in web_hits[:3]]
        web_urls = {item.url for item, _ in web}
        supplemental = local  # new_evidence already filters repeated passages.
        additional = [hit for hit in cached_hits if hit.url not in web_urls and hit.snippet.strip()]
        web.extend((CitationItem(title=h.title, url=h.url, sub_topic="Official AU Bank page",
                                 excerpt=h.snippet[:380]), h.snippet) for h in additional[:1])
        fresh = any(hit not in cached_hits for hit in web_hits)
        if fresh and web and (answer := self.draft_grounded(state, [*web, *supplemental[:2]], recovery=recovery)):
            self.trace_web_evidence(answer, web)
            return {**answer, "trace": trace, "used_web_fallback": True}
        if web:
            self.trace_web_evidence({}, web)

        if recovery.disputed:
            # A failed follow-up or web challenge cannot erase a prior contradiction.
            event("evidence.conflict", "unresolved", count=len(recovery.disputed))
            return {**triage.support(state, "conflict"), "trace": trace, "used_web_fallback": bool(web_hits)}

        if outcome == "challenge":
            unavailable = {
                "en": "AU’s website required browser verification, so I couldn’t check this detail. Please try again later.",
                "hi": "AU की वेबसाइट पर ब्राउज़र सत्यापन ज़रूरी था, इसलिए मैं इस जानकारी की पुष्टि नहीं कर पाया। कृपया बाद में फिर कोशिश करें।",
                "hinglish": "AU ki website par browser verification zaroori tha, isliye main ye detail verify nahi kar paaya. Kripya baad mein phir try karein.",
            }
            return {"answer": unavailable.get(state.language, unavailable["en"]),
                    "answer_source": "no_evidence", "fallback_reason": "weak_evidence",
                    "citations": [], "trace": trace, "used_web_fallback": False}

        # Only intent routing can request product scope. A rejected draft is
        # a verification failure, not a reason to interrogate the customer.
        fallback = {
            "en": "I couldn’t verify this detail in AU Bank’s published information.",
            "hinglish": "AU Bank ki published jaankari se main is baat ki pushti nahi kar paaya.",
            "hi": "मैं एयू बैंक की प्रकाशित जानकारी से इस बात की पुष्टि नहीं कर सका।",
        }
        if self.model_route() == "local":
            fallback = {
                "en": "I can’t verify this while my answer service is offline. Please try again shortly.",
                "hi": "अभी उत्तर सेवा उपलब्ध नहीं है, इसलिए मैं पुष्टि नहीं कर सकता। कृपया थोड़ी देर बाद फिर कोशिश करें।",
                "hinglish": "Abhi answer service offline hai, isliye main verify nahi kar sakta. Thodi der baad phir try karein.",
            }
        return {"answer": fallback.get(state.language, fallback["en"]),
                "answer_source": "no_evidence", "fallback_reason": "weak_evidence",
                "citations": [], "trace": trace, "used_web_fallback": bool(web_hits)}

    def diagnostic_question_node(self, state: AgentState) -> dict:
        next_turn = state.diagnostic_turn_count + 1
        updated_notes = state.diagnostic_notes if state.support_choice == "continue" else [
            *state.diagnostic_notes, state.sanitized_query,
        ]
        requested = state.intent == "explicit_escalation" and dialogue.allows_escalation_offer(state.sanitized_query)
        refused = any(dialogue.REFUSE.search(t) for t in updated_notes)
        offer_choice = state.support_choice != "continue" and (
            requested or (not refused and next_turn >= min(5, max(3, self.min_diagnostic_turns + 1)))
        )
        context_block = self._format_context_block(state)

        raw_question = None
        # The consent UI must not claim any action has already happened.
        if not offer_choice and (self.llm is not None or self._backup):
            system_prompt = rag_prompts.SUPPORT
            user_prompt = json.dumps(dict(language=state.language, support_choices_follow=offer_choice,
                                          recent_conversation=self.recent_conversation(state),
                                          customer_notes=updated_notes, context=context_block),
                                     ensure_ascii=False, separators=(",", ":"))
            raw_question = self._generate(system_prompt, user_prompt)

        answer_source = self._last_provider.get() if raw_question is not None else "local_prompt"
        if raw_question is None:
            if offer_choice:
                raw_question = {
                    "en": "We can keep working through this issue here, or open a demo support ticket.",
                    "hinglish": "Hum yahin troubleshooting continue kar sakte hain, ya ek demo support ticket bana sakte hain.",
                    "hi": "हम यहीं समस्या की जाँच जारी रख सकते हैं या एक डेमो सहायता टिकट बना सकते हैं।",
                }[state.language]
            elif state.language in ("hi", "hinglish"):
                raw_question = {
                    "hi": "किस सेवा में समस्या है और क्या संदेश दिखाई देता है? कृपया पिन या ओटीपी न भेजें।"
                          if next_turn == 1 else "समस्या कब शुरू हुई और आपने अभी तक क्या आज़माया है?",
                    "hinglish": "Kis service mein dikkat hai aur kya error dikh raha hai? PIN ya OTP share na karein."
                                if next_turn == 1 else "Dikkat kab shuru hui aur aapne ab tak kya try kiya?",
                }[state.language]
            elif next_turn == 1:
                raw_question = (
                    "Let’s check two details to narrow this down:\n"
                    "1. Which channel are you using (**AU 0101 App**, **NetBanking**, **UPI**, or **Debit/Credit Card**)?\n"
                    "2. What exact error message or code appears on your screen? *(Please do not share your PIN, OTP, or full card number.)*"
                )
            else:
                raw_question = (
                    "Thanks. Let’s check when this started and what you’ve already tried:\n"
                    "Have you tried switching between Wi-Fi and mobile data or updating the AU 0101 app, and when did this issue start?"
                )

        validated = validate_output_answer(raw_question, state.retrieved_parents, state.web_hits)
        return {
            "diagnostic_turn_count": next_turn,
            "diagnostic_notes": updated_notes,
            "needs_clarification": True,
            "answer": validated,
            "answer_source": answer_source,
            "offer_support_choice": offer_choice,
        }

    def escalate_ticket_node(self, state: AgentState) -> dict:
        all_notes = state.diagnostic_notes
        issue_summary = " | ".join(dict.fromkeys(all_notes))[:350]
        inferred_category = (
            state.retrieved_parents[0].category
            if state.retrieved_parents
            else (state.category or (state.page_key if state.page_key != "home" else "general"))
        )

        payload = EscalationPayload(
            session_id=state.session_id,
            original_question=state.pending_requests[0] if state.pending_requests else all_notes[0],
            pending_requests=state.pending_requests, candidate_topics=state.candidate_topics,
            rejected_topic_ids=state.rejected_topic_ids, failure_reason=state.failure_reason,
            user_query=all_notes[0],
            issue_summary=issue_summary,
            category=inferred_category,
            current_url=state.current_url,
            diagnostic_turns=state.diagnostic_turn_count,
            diagnostic_notes=all_notes,
        )
        checkpoint("committing")
        cluster, is_new = self.cluster_manager.record_escalation(payload)

        # Confirm only after persistence. Do not echo diagnostic notes or
        # expose a different customer's summary when merging into a cluster.
        opened, joined = {
            "en": ("I’ve opened demo support ticket", "I’ve added your report to demo support ticket"),
            "hi": ("डेमो सहायता टिकट बनाया गया है", "आपकी रिपोर्ट इस डेमो सहायता टिकट में जोड़ दी गई है"),
            "hinglish": ("Demo support ticket ban gaya hai", "Aapki report is demo support ticket mein jod di gayi hai"),
        }[state.language]
        return {
            "escalated_cluster": cluster,
            "is_new_cluster": is_new,
            "needs_clarification": False,
            "diagnostic_turn_count": 0,
            "diagnostic_notes": [],
            "answer": f"{opened if is_new else joined} **{cluster.cluster_id}**.",
        }
