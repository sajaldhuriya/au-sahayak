"""Recognize underspecified applications before a rewrite can invent a product type."""
import re
import unicodedata

from app.retrieval.query_plan import local_english


# These are questions about user intent, never eligibility or product guidance.
_QUESTIONS = {
    "account": {
        "en": "Which type of account would you like to open — savings, current or another type?",
        "hi": "आप किस तरह का खाता खोलना चाहते हैं — बचत खाता, चालू खाता या कोई और?",
        "hinglish": "Aap kaunsa account kholna chahte hain — savings, current ya koi aur?",
    },
    "card": {
        "en": "Which card would you like to apply for — debit, credit or another type?",
        "hi": "आप किस कार्ड के लिए आवेदन करना चाहते हैं — डेबिट, क्रेडिट या कोई और?",
        "hinglish": "Aap kis card ke liye apply karna chahte hain — debit, credit ya koi aur?",
    },
    "loan": {
        "en": "What would you like the loan for?",
        "hi": "आपको किस काम के लिए लोन चाहिए?",
        "hinglish": "Aapko kis kaam ke liye loan chahiye?",
    },
}

# Only handle simple, unqualified requests. Leave conditions, negation, comparisons,
# support, explicit language changes and potentially ambiguous replies to the router.
_FILLER = frozenset("""
    i we me my a an the to for with from at in on do can could would like want need
    how please tell you new au small finance bank process steps procedure what is are
    apna naya chahata chahta chahti chahte chahiye mujhe main mai
    चाहती चाहते नया चाहिए
""".split())
_ACTIONS = {
    "account": {"open", "opening", "create", "apply", "get"},
    "card": {"apply", "applying", "get"},
    "loan": {"apply", "applying", "get", "take"},
}
_TYPES = {
    "account": {"saving": "savings", "savings": "savings", "current": "current",
                "salary": "salary", "joint": "joint", "सेविंग": "savings"},
    "card": {"credit": "credit", "debit": "debit", "क्रेडिट": "credit", "डेबिट": "debit"},
}


def _words(text):
    text = unicodedata.normalize("NFKC", text).casefold()
    return re.findall(r"[\w\u0900-\u0963]+", local_english(text).casefold())


def _broad_application(text):
    words = set(_words(text)) - _FILLER
    for family, verbs in _ACTIONS.items():
        if family in words and words & verbs and words <= verbs | {family}:
            return family
    return None


def application_route(state):
    """Return a narrow routing decision after the safety and urgent assistance gates."""
    if state.support_choice or state.diagnostic_notes or state.diagnostic_turn_count:
        return None
    query = state.sanitized_query
    pending = state.pending_requests
    if len(pending) == 1 and (family := _broad_application(pending[0])):
        # A one-word choice completes the screened goal. Don't translate it in isolation.
        words = [w for w in _words(query) if w not in {family, "please"}]
        if len(words) == 1 and (choice := _TYPES.get(family, {}).get(words[0])):
            verb = "open" if family == "account" else "apply for"
            return {"intent": "faq_inquiry", "classifier": "local_rules", "cached_answer": None,
                    "memory_action": "continue", "prior_query": pending[0], "pending_requests": pending,
                    "search_query": f"How to {verb} an AU {choice} {family}"}

    family = _broad_application(query)
    if not family:
        return None
    if any(_broad_application(previous) == family for previous in pending):
        # Rephrasing the original request is a request for general guidance.
        return None
    # Preserve previous selections and relevant product pages. A repeated vague
    # question alone doesn't identify a product.
    for context in (state.product_context, state.prior_query, *pending):
        if not context:
            continue
        terms = set(_words(context))
        if terms & _TYPES.get(family, {}).keys():
            return None
        labels = {family, family + "s"}
        if terms & labels and terms - labels - _FILLER and not _broad_application(context):
            return None
    choices = _QUESTIONS[family]
    return {"intent": "faq_inquiry", "classifier": "local_rules", "cached_answer": None,
            "needs_clarification": True, "answer": choices.get(state.language, choices["en"]),
            "memory_action": "new", "pending_requests": [], "prior_query": None}
