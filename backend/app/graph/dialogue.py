"""Language-independent dialogue boundaries with multilingual fallback cues."""
import re

from app.graph import offline
from app.graph.conversation import conversation_kind
from app.guardrails.input_guard import sanitize_pii


def pattern(value):
    return re.compile(value, re.I)


TOPICS = [
    pattern(r"\b(?:loans?|mortgage|emi|overdraft)\b|ऋण|लोन|ईएमआई"),
    pattern(r"\b(?:cards?|cardholders?)\b|कार्ड"),
    pattern(r"\b(?:accounts?|savings?|kha?at[ae])\b|खात|अकाउंट|बचत"),
    pattern(r"\b(?:fixed deposit|fd|rd|term deposit)\b|एफडी|आरडी|सावधि"),
    pattern(r"\b(?:upi|imps|neft|rtgs)\b|यूपीआई|आईएमपीएस"),
]
SWITCH = pattern(r"\b(?:instead|switch to|different question|forget that|new topic|i meant|ab batao)\b|छोड़ो|अब बताओ")
REFERENCE = pattern(r"\b(?:under|below|above|less than|younger|age|minor|bachelor\w*|kyc|requirements?|"
                    r"fees?|charges?|rate|documents?|renew|eligibility|how many|compare|better|best|"
                    r"konsa|kaun sa|sahi|liye|kitne|dono|isme|wahi)\b|उम्र|दस्तावेज|कौन|कम|वाला|वाली|उसके|पात्र")
REFUSE = pattern(r"\b(?:no (?:support ticket|ticket|(?:service|support) request)|(?:don.t|do not) (?:raise|create|book|escalate|want|file|open|submit|log|register|lodge)|"
                 r"skip escalation|(?:ticket|escalation) (?:nahi|nhi|mat)|no thanks|not yet|no need for a ticket|"
                 r"cancel (?:that|the) request|not file again|abhi nahi)\b|(?:टिकट|शिकायत).{0,16}(?:नहीं|मत|न भेज)|अभी नहीं")
RESOLVED = pattern(r"\b(?:it worked|i got in|it has posted|close this chat|ab (?:login )?ho gaya)\b|"
                   r"लॉगिन हो गया|अब खुल गया|कार्ड.{0,12}मिल गया")
INFORMATIONAL_FAILURE = pattern(r"\b(?:why|kyu[n]?|faq|policy|if it fails|what happens if)\b|क्यों|नीति")
REQUEST = pattern(r"\b(?:(?:raise|file|open|book|create|submit|log|lodge|register)\s+(?:(?:a|an|my|support|new)\s+){0,3}(?:ticket|complaint|(?:service|support) request)|"
                  r"(?:connect|transfer|talk|speak)(?: me)? (?:to|with) (?:a |an )?(?:human|agent|person)|"
                  r"escalate (?:it|this|my)|(?:ticket|(?:support|service) (?:case|request)|complaint) (?:bana\w*|kh[ou]l\w*|karo|kar do|raise|book|register)|"
                  r"(?:need|want|open|create|raise) (?:a )?(?:support )?(?:ticket|case))\b|"
                  r"(?:टिकट|शिकायत).{0,12}(?:बन|खोल|चाहिए|दर्ज कर)|एजेंट से बात")
INFO = pattern(r"\b(?:how (?:do|can|to|should)|where|what|who|when|which|policy|procedure|kaise|kaha|kidhar|kisko)\b|कैसे|कहाँ|कौन|नीति")
ISSUE = pattern(r"\b(?:fails?|not (?:opening|loading)|can.t log in|nahi (?:ho|chal|aa|khul)|nhi (?:ho|chal)|"
                r"atak|abhi bhi|login problem)\b|नहीं (?:हो|चल|खुल|आ|मिल)|अटक|विफल|त्रुटि")
PRIVATE = pattern(r"\b(?:my (?:current |available |exact )?(?:account |loan |card )?(?:balance|statement|number|status|transactions?)|"
                  r"(?:account|transaction|reference) (?:number|id)|(?:my|mera|meri) .{0,30}(?:status|outstanding)|"
                  r"(?:someone else|another customer|colleague|neighbou?r|friend).{0,26}(?:balance|account|statement|pan)|"
                  r"(?:mera|meri|dusre).{0,25}(?:balance|statement|number|status))\b|"
                  r"(?:मेरा|मेरे|मेरी|दूसरे|पड़ोसी).{0,28}(?:बैलेंस|शेष|स्टेटमेंट|नंबर|स्थिति)")
PUBLIC = pattern(r"\b(?:process|procedure|policy|eligib\w*|requirements?|forms?|documents?|charges?|fees?|"
                 r"rules?|how (?:can|do|should) i (?:check|find|download|view|update|change)|generation|"
                 r"guidance|recommend\w*|period|opening|kyc|apply|kaise)\b|कैसे|प्रक्रिया|दस्तावेज")


def private_request(text):
    if re.search(r"(?:someone else|another customer|colleague|neighbou?r|friend).{0,26}(?:balance|account|statement|pan)"
                 r"|(?:पड़ोसी|किसी और).{0,25}(?:बैलेंस|खाता|पैन|नंबर)", text, re.I):
        return True
    if re.search(r"^(?:why|what happens|can .+ fail)\b.*\bif\b", text, re.I) and not re.search(
            r"\b(?:show|tell|give|fetch|display|statement|number|status)\b", text, re.I):
        return False
    if "दूसरे" in text and re.search(r"ऐप.{0,24}भुगतान", text) and not re.search(r"बताओ|दिखा", text):
        return False
    if PRIVATE.search(text):
        # A how-to question may ask where to find one's own data.
        return not bool(pattern(r"^(?:how (?:can|do|should) i |where can i )(?:check|find|download|view|update|change)\b").search(text)
                        and not re.search(r"colleague|friend|another|someone", text, re.I))
    return bool(re.search(r"\b(?:my|mera|meri) (?:account|card|loan|refund|payment|application)\b", text, re.I)
                and not PUBLIC.search(text) and not ISSUE.search(text))


def allows_escalation_offer(text):
    """Veto refusals and informational questions even after model routing."""
    wants_help = re.search(r"\b(?:want|need|khulwana|karwana)\b", text, re.I)
    return not REFUSE.search(text) and (bool(wants_help) or not INFO.search(text))


def explicit(text):
    # Offline routing needs positive evidence of a request.
    return bool(REQUEST.search(text)) and allows_escalation_offer(text)


def resolved(text):
    return bool(RESOLVED.search(text) and not re.search(r"[?？]|\b(?:but|however|lekin)\b|लेकिन|मगर", text, re.I))


def topics(text):
    return {i for i, rule in enumerate(TOPICS) if rule.search(text)}


def switched(query, prior):
    a, b = topics(query), topics(prior)
    return bool(SWITCH.search(query) or (a and b and a.isdisjoint(b) and not re.search(
        r"\b(?:compare|versus|vs|both|dono)\b|दोनों|तुलना", query, re.I)))


def resolve(query, history, explicit_prior=None):
    """Use recent user turns only. Do not carry a resolved or unrelated issue."""
    if SWITCH.search(query) or conversation_kind(query) or offline.outside(offline.normalize(query)):
        return None
    if explicit_prior:
        clean, redacted = sanitize_pii(explicit_prior)
        if not redacted and not switched(query, clean) and not private_request(clean):
            return clean[:350]
    q = offline.normalize(query)
    if not (offline.follow_up(q) or REFERENCE.search(q) or offline.signals(q)[1]):
        return None
    parts = []
    for turn in reversed(history[-8:]):
        if turn.get("role") != "user":
            continue
        text, redacted = sanitize_pii(turn.get("content", ""))
        kind = conversation_kind(text)
        if kind in {"thanks", "acknowledgement"}:
            continue
        if (kind or redacted or not text or private_request(text) or switched(query, text)
                or offline.outside(offline.normalize(text))):
            break
        if parts and switched(parts[-1], text):
            break
        if not parts and not (topics(text) or any(offline.signals(offline.normalize(text)))
                              or offline.follow_up(offline.normalize(text)) or REFERENCE.search(text)):
            break
        parts.append(text[:175])
        if len(parts) == 2 or SWITCH.search(text):
            break
        if topics(text) and not offline.follow_up(offline.normalize(text)):
            break
    if parts and any(topics(t) or offline.signals(offline.normalize(t))[0] for t in parts):
        return " | ".join(reversed(parts))[:350]
    return None
