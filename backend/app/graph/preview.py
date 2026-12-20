"""Read-only offline FAQ preview, deliberately separate from the live safety model."""
from app.config import settings
from app.graph.state import AgentState
from app.graph import dialogue
from app.graph.scope import application_route
from app.guardrails.input_guard import validate_user_input
from app.observability import span,event,capture

def search_preview(nodes,question,session,language="en",url=None,previous="",steps=None,*,studio=False,
                   product_context=None, pending=None):
    if settings.AU_ENV!="local" or (not settings.AU_LOCAL_EXCERPTS and not studio) or nodes.llm or nodes._backup:
        raise ValueError("Offline preview disabled")
    guard=validate_user_input(question)
    if guard.blocked or guard.pii_redacted or guard.incident or dialogue.private_request(question):
        return AgentState(session_id=session,user_query="",guardrail_blocked=True,
                          answer="Use the official AU support channel for this request.",intent="out_of_scope")
    if previous:
        prior=validate_user_input(previous)
        if (prior.blocked or prior.incident or prior.pii_redacted or dialogue.private_request(previous)
                or dialogue.switched(question,previous) or dialogue.resolved(previous)):
            previous=""
    state=AgentState(session_id=session,user_query=guard.sanitized_query,sanitized_query=guard.sanitized_query,
                     language=language,current_url=url,prior_query=previous or None,intent="faq_inquiry",trace=steps or [],
                     product_context=product_context, pending_requests=pending or [])
    capture("request",question=guard.sanitized_query)
    # The separate Langflow retrieval playground always searches the supplied phrase.
    if not studio and (route := application_route(state)):
        state = state.model_copy(update=route)
        if state.needs_clarification:
            event("routing.scope", "clarify")
            return state
        event("routing.scope", "resolved")
    with span("node.retrieve_and_sanitize"):
        state=state.model_copy(update=nodes.retrieve_and_sanitize_node(state))
    with span("node.source_preview"):
        result=(nodes.preview(nodes.local_evidence(state.retrieved_parents[:6]))
                if studio else nodes.grounded_answer_node(state))
        event("preview",result["answer_source"],citations=len(result["citations"]))
    return state.model_copy(update=result)
