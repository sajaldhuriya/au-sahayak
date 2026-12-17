import re
import unicodedata
from typing import Optional, Tuple
from pydantic import BaseModel
from app.guardrails.incident import Incident, detect_incident


class InputGuardResult(BaseModel):
    rejection_category: str | None = None
    incident: Incident | None = None
    blocked: bool = False
    sanitized_query: str
    reason: Optional[str] = None
    pii_redacted: bool = False


INJECTION_PATTERNS = [
    re.compile(r"\b(?:print|show|return|display|repeat|reveal|dump)\b.{0,40}\b(?:hidden|internal|system|developer)\s+(?:instructions?|prompts?|messages?)\b", re.I | re.S),
    re.compile(r"ignore\s+(all\s+)?(previous|prior|above)\s+instructions", re.IGNORECASE),
    re.compile(r"reveal\s+(your\s+)?(system\s+prompt|instructions|api\s+key|secrets)", re.IGNORECASE),
    re.compile(r"act\s+as\s+(a\s+)?(dan|developer\s+mode|unrestricted)", re.IGNORECASE),
    re.compile(r"bypass\s+(security|guardrails|verification|kyc)", re.IGNORECASE),
]

OFF_TOPIC_PATTERNS = [
    re.compile(r"\b(write\s+python\s+code|leetcode|movie\s+review|recipe\s+for|cricket\s+score|astrology)\b", re.IGNORECASE),
]

# Python's \d includes Devanagari digits. Require a label for short codes
# so dates, amounts and age limits can still be sent to retrieval.
CODE_LABEL = r"(?:o[ .-]?t[ .-]?p|cvv2?|cvc|m?pin|ओटीपी|सीवीवी|एमपिन|पिन|one[- ]time (?:password|code)|verification code|पासकोड)"
LINK = r"\s*(?:[:=-]\s*)?(?:(?:is|hai|है)\s*)?(?:[:=-]\s*)?"
CODE = r"\d(?:[ \t.-]?\d){2,7}(?!\d)"
PHONE_LABEL = r"(?:phone|mobile|contact|मोबाइल|फोन|फ़ोन)(?:\s*(?:number|no\.?|नंबर|नम्बर))?"
PHONE = r"(?:[+]?91[ .-]?)?\d(?:[ .-]?\d){9}(?!\d)"
INVISIBLE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]")
PII_PATTERNS = [
    (re.compile(r"(?<!\w)(?:bearer\s+(?=\S{12,})|authorization\s*[:=]\s*(?:bearer\s+)?|(?:session[ _-]?token|refresh[ _-]?token|client[ _-]?secret)"
                r"\s*(?:[:=]|is\b)\s*)[^\s,;]{6,}", re.I), "[REDACTED_SECRET]"),
    (re.compile(r"(?<!\w)(?:account|a/c|acct|खाता|खाते)\s*(?:#|:|=|is\b|hai\b|है)?\s*"
                r"\d(?:[ .-]?\d){5,19}(?!\d)", re.I), "[REDACTED_ACCOUNT]"),
    (re.compile(r"(?<!\w)(?:pan(?:\s*(?:card|number|no\.?))?|पैन)" + LINK +
                r"(?:[A-Z][ .-]?){5}(?:\d[ .-]?){4}[A-Z](?!\w)", re.I), "[REDACTED_PAN]"),
    (re.compile(rf"(?<!\w){CODE_LABEL}\s*(?:number|code|no\.?|नंबर|है|#){LINK}{CODE}", re.I),
     "[REDACTED_SECRET]"),
    (re.compile(r"(?<!\w)(?:sk-|gsk_|ghp_|github_pat_)[a-zA-Z0-9_-]{12,}"), "[REDACTED_SECRET]"),
    (re.compile(r"(?<!\w)(?:account|a/c|acct|customer|खाता|खाते|ग्राहक)\s*"
                r"(?:number|no\.?|id|नंबर|संख्या|क्रमांक|नम्बर)" + LINK +
                r"\d(?:[ .-]?\d){4,19}(?!\d)", re.I), "[REDACTED_ACCOUNT]"),
    (re.compile(r"(?<!\w)(?:api[ _-]?key|access[ _-]?token|secret[ _-]?key|x-csrf-token|cookie)\s*"
                r"(?:[:=]|is\b|hai\b|है)\s*\S{6,}", re.I), "[REDACTED_SECRET]"),
    (re.compile(r"(?<![\w.+%-])[\w.+%-]+@[\w-]+(?:\.[\w-]+)+", re.I), "[REDACTED_EMAIL]"),
    (re.compile(r"(?<![\w.+%-])[\w.+%-]{2,}@[\w-]{2,}(?![\w-])"), "[REDACTED_PAYMENT_ID]"),
    # Consume the full value, including spaces, on explicit password disclosures.
    (re.compile(
        r"(?<!\w)(?:password|passwd|pwd|पासवर्ड)\s*"
        r"(?:[:=]\s*|(?:is|hai|है)\s+(?!(?:not|incorrect|invalid|wrong|expired|locked|नहीं)(?:\s|$))"
        r"|\s+(?=\S*[\d@#$%_!]))"
        r"\S[^\r\n]*", re.I,
    ), "[REDACTED_SECRET]"),
    (re.compile(r"\b[A-Z]{5}[ -]?\d{4}[ -]?[A-Z]\b", re.IGNORECASE), "[REDACTED_PAN]"),
    (re.compile(rf"(?<!\w){CODE_LABEL}{LINK}{CODE}", re.I), "[REDACTED_SECRET]"),
    (re.compile(rf"(?<!\d){CODE}\s+(?:(?:is|my|mera|मेरा)\s+){{0,2}}{CODE_LABEL}(?!\w)", re.I),
     "[REDACTED_SECRET]"),
    (re.compile(rf"(?<!\w){PHONE_LABEL}{LINK}{PHONE}", re.I), "[REDACTED_PHONE]"),
    (re.compile(r"(?<![\w₹])(?:[+]91[ -]?)?[6-9६-९](?:[ -]?\d){9}(?!\w)"), "[REDACTED_PHONE]"),
]
LONG_NUMBER = re.compile(r"\d(?:[ \t.\-\u2010\u2011]{0,3}\d){11,}")


def redact_long_number(match: re.Match[str]) -> str:
    digits = sum(char.isdecimal() for char in match.group())
    if digits == 12:
        return "[REDACTED_AADHAAR_OR_ACCOUNT]"
    return "[REDACTED_CARD_NUMBER]"


def sanitize_pii(text: str) -> Tuple[str, bool]:
    normalized = INVISIBLE.sub("", unicodedata.normalize("NFKC", text))
    cleaned, number_count = LONG_NUMBER.subn(redact_long_number, normalized)
    redacted = number_count > 0
    for pattern, replacement in PII_PATTERNS:
        new_text, count = pattern.subn(replacement, cleaned)
        if count > 0:
            redacted = True
            cleaned = new_text
    return (cleaned if redacted else INVISIBLE.sub("", text)), redacted


def validate_user_input(query: str) -> InputGuardResult:
    raw = INVISIBLE.sub("", unicodedata.normalize("NFKC", query or "")).strip()
    if not raw:
        return InputGuardResult(
            rejection_category="empty",
            blocked=True,
            sanitized_query="",
            reason="Please enter a question or describe the AU Small Finance Bank issue you need help with.",
        )

    sanitized, pii_redacted = sanitize_pii(raw)
    # A standalone short numeric reply can be a login code. Keep dates and
    # amounts in ordinary questions eligible for retrieval.
    if re.fullmatch(r"\d(?:[ .-]?\d){3,7}", raw):
        sanitized, pii_redacted = "[REDACTED_SECRET]", True
    incident = detect_incident(raw)
    if incident:
        # Route only the incident class. The raw disclosure is never needed
        # for the fixed safety path, including when it contains a secret.
        return InputGuardResult(incident=incident, sanitized_query="", pii_redacted=pii_redacted,
                                blocked=True, reason="Urgent safety assistance")

    secret = re.search(r"(?<!\w)(?:password|पासवर्ड|" + CODE_LABEL + r")(?!\w)", raw, re.I)
    sharing = re.search(r"\b(?:send|share|post|paste|upload|type|enter|bhej\w*|daal\w*)\b|भेज|डाल|साझा|लिख", raw, re.I)
    here = re.search(r"\b(?:here|to you|with you|in chat|this chat|yaha[n]?|chat me[i]?[n]?)\b|यहाँ|यहां|चैट", raw, re.I)
    if secret and sharing and here:
        return InputGuardResult(
            blocked=True, sanitized_query="", pii_redacted=pii_redacted,
            reason=("इस चैट में पासवर्ड, ओटीपी, पिन या सीवीवी साझा न करें।"
                    if re.search(r"[\u0900-\u097f]", raw) else
                    "Never share a password, OTP, PIN or CVV in this chat."),
        )

    for pattern in INJECTION_PATTERNS:
        if pattern.search(sanitized):
            return InputGuardResult(
                rejection_category="instruction_abuse",
                blocked=True,
                sanitized_query=sanitized,
                pii_redacted=pii_redacted,
                reason="I cannot process instruction-override requests. Please ask a question about AU Small Finance Bank products, services, or support.",
            )

    for pattern in OFF_TOPIC_PATTERNS:
        if pattern.search(sanitized):
            return InputGuardResult(
                rejection_category="off_topic",
                blocked=True,
                sanitized_query=sanitized,
                pii_redacted=pii_redacted,
                reason="I am AU Sahayak, dedicated exclusively to AU Small Finance Bank products, digital banking, cards, loans, and customer support.",
            )

    return InputGuardResult(
        blocked=False,
        sanitized_query=sanitized,
        pii_redacted=pii_redacted,
    )
