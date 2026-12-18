"""Bounded, non-factual guidance for unanswered requests."""
import re
import unicodedata

from app.graph import dialogue
from app.retrieval.web_search_tool import is_au_bank_url

REJECT = re.compile(r"(?:no(?: thanks)?|nope|neither|none(?: of (?:these|them))?|not (?:that|these|this)|nahi+n?|नहीं|इनमें से कोई नहीं)[.! ]*", re.I)
CONCEPT = re.compile(
    r"(?:(?:what is|define|explain|meaning of)\s+(?:an? |the )?)?"
    r"(neft|rtgs|imps|upi|interest|savings account|fixed deposit|recurring deposit|emi)"
    r"(?: kya hai| क्या है)?[?.। ]*", re.I)
UNSAFE = re.compile(
    r"\d|[%％@:/\\]|www\.|\w\.\w|\b(?:au|inr|rs|usd|rupees?|royale|ivy|zenith|lit|altu[r]?a|"
    r"kyc|otp|pin|security|eligible|eligibility|limits?|fees?|charges?|rates?|free|must|required|instant|guaranteed|"
    r"banking policy|a\s*u\s+bank|au[a-z]+bank|alturas?|xcent|vetta|ixigo|lumin|auroma|"
    r"today|tomorrow|percent|lakh|crore|rupaye|zaroori)\b|एयू|रुप|शुल्क|सीमा|दरें|पात्र|सुरक्षा|प्रतिशत", re.I)
COPY = {
    "en": ("I couldn't confirm that from AU’s records.", "Would you like to explore {}?",
           "Would you like to raise a demo support ticket?", "General information only, outside AU policy. ",
           "No ticket will be opened.", " or "),
    "hi": ("एयू के रिकॉर्ड से इसकी पुष्टि नहीं हो सकी।", "क्या आप {} के बारे में जानना चाहेंगे?",
           "क्या आप डेमो सहायता टिकट बनाना चाहेंगे?", "यह सामान्य जानकारी है, एयू की नीति नहीं। ",
           "कोई टिकट नहीं बनाया जाएगा।", " या "),
    "hinglish": ("AU ke records se iski pushti nahi ho paayi.", "Kya aap {} par jaankari chahenge?",
                 "Kya aap demo support ticket banana chahenge?", "Yeh general information hai, AU ki policy nahi. ",
                 "Koi ticket nahi banega.", " ya "),
}


def topics(parents):
    result = []
    for p in parents:
        title = re.split(r"[|?]", " ".join(p.title.split()))[0].strip()[:90]
        if not title or re.fullmatch(r"page \d+", title, re.I):
            title = re.sub(r"[-_]+", " ", p.url.split("#")[0].rstrip("/").split("/")[-1].split(".")[0])[:90]
            if not title or re.fullmatch(r"page \d+|\d+", title, re.I):
                continue
        if re.search(r"https?://|www\.|@|\d{7,}|[₹$%]", title, re.I):
            continue
        if not title or not is_au_bank_url(p.url) or any(t["title"] == title or t["id"] == p.parent_id for t in result):
            continue
        result.append(dict(id=p.parent_id, title=title, url=p.url, snippet=" ".join(p.full_text.split())[:220]))
        if len(result) == 3:
            break
    return result


def support(state, reason, *, rejected=False):
    from app.graph.prompts import CONFLICT_REPLY
    intro, _, offer, _, declined, _ = COPY[state.language]
    if reason == "requested":
        intro = ""
    if reason == "conflict":
        intro = CONFLICT_REPLY[state.language]
    if dialogue.REFUSE.search(state.sanitized_query):
        return dict(answer=declined, answer_source="local_prompt", offer_support_choice=False,
                    diagnostic_notes=[], diagnostic_turn_count=0, failure_reason="", offered_topic_ids=[])
    notes = list(dict.fromkeys([*state.pending_requests, state.sanitized_query]))
    return dict(answer=(intro + " " + offer).strip(), answer_source="no_evidence", evidence_gap=True,
                failure_reason=reason, needs_clarification=True, offer_support_choice=True,
                offered_topic_ids=[], diagnostic_notes=notes[:5],
                rejected_topic_ids=state.offered_topic_ids if rejected else state.rejected_topic_ids)


def render(state, decision):
    intro, ask, _, label, _, join = COPY[state.language]
    available = {t["id"]: t for t in state.candidate_topics if t["id"] not in state.offered_topic_ids}
    if decision.action == "general_safe":
        raw = decision.reply_text.strip()
        reply = unicodedata.normalize("NFKC", raw)
        if (decision.is_general_concept_only and not state.pending_requests
                and CONCEPT.fullmatch(state.sanitized_query.strip()) and 0 < len(reply) <= 360
                and not UNSAFE.search(reply) and not any(
                    c.isnumeric() or unicodedata.category(c) in {"Sc", "Cf"} for c in raw + reply)):
            return dict(answer=label + reply, answer_source="local_prompt", evidence_gap=False, failure_reason="")
        ids = list(available)[:2]
    elif decision.action == "clarify_from_found":
        ids = list(dict.fromkeys(i for i in decision.offered_topic_ids if i in available))[:2]
    else:
        ids = []
    if not ids:
        return unavailable(state, state.failure_reason)
    # Only server-known titles reach the customer. Never display generated AU facts here.
    labels = join.join(available[i]["title"].rstrip("?") for i in ids)
    return dict(answer=intro + " " + ask.format(labels), answer_source="local_prompt",
                gap_attempts=state.gap_attempts + 1, needs_clarification=True,
                offered_topic_ids=ids, evidence_gap=True)


def ticket_help(query, language):
    """Explain the widget without treating a question or correction as consent."""
    text = query.casefold()
    if not re.search(r"\btickets?\b|टिकट", text):
        return None
    if not re.search(r"\b(?:what|why|mean\w*|explain|kya|kyu\w*|matlab|tumne|you said|you mentioned|i didn't)\b|क्या|मतलब|क्यों", text):
        return None
    if re.search(r"\b(?:status|track|refund|bookings?|flight|rail|movie|travel|number|id)\b|\d", text):
        return None
    return {
        "en": "A demo ticket records an issue in this prototype’s dashboard. It doesn’t contact AU Bank. I only log one when you choose the ticket button. We can keep chatting here.",
        "hi": "डेमो टिकट इस ऐप के डैशबोर्ड में समस्या दर्ज करता है। यह एयू बैंक को नहीं भेजा जाता। टिकट तभी बनता है जब आप उसका बटन चुनते हैं। हम यहीं बात जारी रख सकते हैं।",
        "hinglish": "Demo ticket sirf is prototype ke dashboard mein problem record karta hai. AU Bank ko kuch nahi bheja jaata. Ticket tabhi banta hai jab aap ticket button chunte hain. Hum yahin baat jaari rakh sakte hain.",
    }[language]


def offered_topic(state, selection=None):
    if not state.pending_requests:
        return None
    offered = [t for t in state.candidate_topics if t["id"] in state.offered_topic_ids]
    text = " ".join(state.sanitized_query.casefold().split()).strip(" .!?")
    return next((t for t in offered if t["title"].casefold() == text),
                next((t for t in offered if t["id"] == selection), None))


def focus(topic, language, classifier, query):
    # A chosen alternative replaces the open task. Keep the original in chat history only.
    title = topic["title"]
    search = query if query and title.casefold() in query.casefold() else title + " " + (query or "")
    return dict(intent="faq_inquiry", classifier=classifier, language=language, memory_action="new",
                pending_requests=[], prior_query=None, selected_topic_id=topic["id"], cached_answer=None,
                offered_topic_ids=[], rejected_topic_ids=[], failure_reason="", gap_attempts=0,
                diagnostic_notes=[], diagnostic_turn_count=0, search_query=search.strip()[:280])


def unavailable(state, reason):
    if reason == "provider_unavailable":
        message = {
            "en": "I couldn’t finish generating the answer. Please try again shortly.",
            "hi": "अभी जवाब तैयार नहीं हो सका। थोड़ी देर बाद फिर कोशिश करें।",
            "hinglish": "Abhi jawab taiyaar nahi ho paaya. Thodi der baad phir try karein.",
        }
    else:
        message = {
            "en": "I couldn’t verify that detail. Which part would you like to explore next?",
            "hi": "इस जानकारी की पुष्टि नहीं हो सकी। आप आगे किस बारे में जानना चाहेंगे?",
            "hinglish": "Is baat ki pushti nahi ho paayi. Aap aage kis baare mein jaanna chahenge?",
        }
    return dict(answer=message[state.language], answer_source="no_evidence", evidence_gap=True,
                failure_reason=reason, generation_failed=reason == "provider_unavailable",
                offered_topic_ids=[], offer_support_choice=False, needs_clarification=False)


def goal_prompt(state):
    options = [
        {"en": "When will you need the money, and do you need to access it at short notice?",
         "hi": "आपको पैसे कब चाहिए और क्या आप उन्हें कभी भी निकालना चाहेंगे?",
         "hinglish": "Paise kab chahiye honge, aur kya aap unhe kabhi bhi nikaalna chahenge?"},
        {"en": "Would you like to compare ways to save monthly or put aside a lump sum?",
         "hi": "आप हर महीने बचत करना चाहेंगे या एक बार में रकम जमा करना चाहेंगे?",
         "hinglish": "Aap har mahine bachat karna chahenge ya ek baar mein paise jama karna chahenge?"},
    ]
    previous = {m["content"] for m in state.chat_history if m.get("role") == "assistant"}
    for option in options:
        if option[state.language] not in previous:
            return dict(answer=option[state.language], answer_source="local_prompt", needs_clarification=True,
                        failure_reason="goal_scope", gap_attempts=state.gap_attempts + 1)
    return unavailable(state, "goal_scope")


def locator(state):
    """Offer navigation only when a verified official directory exists in the local index."""
    import sqlite3
    from contextlib import closing
    from app.config import settings
    from app.graph.state import CitationItem

    try:
        path = settings.PARENT_DB_PATH.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(path, uri=True)) as conn:
            row = conn.execute("SELECT url, title FROM parent_chunks WHERE category = ? "
                               "AND lower(title) LIKE '%branch%' LIMIT 1", ("branch-locator",)).fetchone()
    except sqlite3.Error:
        row = None
    if not row or not is_au_bank_url(row[0]):
        return unavailable(state, "location_unverified")
    text = {"en": "I couldn’t verify a specific address. Open the official branch and ATM locator under Sources & links to search your area.",
            "hi": "मैं पते की पुष्टि नहीं कर सका। अपना इलाका खोजने के लिए Sources & links में शाखा और एटीएम लोकेटर खोलें।",
            "hinglish": "Exact address verify nahi hua. Apne area ke liye Sources & links mein branch aur ATM locator kholen."}
    return dict(answer=text[state.language], answer_source="official_catalog",
                citations=[CitationItem(url=row[0], title=row[1])])
