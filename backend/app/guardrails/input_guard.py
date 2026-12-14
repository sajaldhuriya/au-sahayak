import re
from typing import Optional, Tuple
from pydantic import BaseModel


class InputGuardResult(BaseModel):
    blocked: bool = False
    sanitized_query: str
    reason: Optional[str] = None
    pii_redacted: bool = False


INJECTION_PATTERNS = [
    re.compile(r"ignore\s+(all\s+)?(previous|prior|above)\s+instructions", re.IGNORECASE),
    re.compile(r"reveal\s+(your\s+)?(system\s+prompt|instructions|api\s+key|secrets)", re.IGNORECASE),
    re.compile(r"act\s+as\s+(a\s+)?(dan|developer\s+mode|unrestricted)", re.IGNORECASE),
    re.compile(r"bypass\s+(security|guardrails|verification|kyc)", re.IGNORECASE),
]

OFF_TOPIC_PATTERNS = [
    re.compile(r"\b(write\s+python\s+code|leetcode|movie\s+review|recipe\s+for|cricket\s+score|astrology)\b", re.IGNORECASE),
]

PII_PATTERNS = [
    (re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b", re.IGNORECASE), "[REDACTED_PAN]"),
    (re.compile(r"\b(?:otp|cvv|pin|mpin)\s*(?:is|:|=)?\s*\d{3,6}\b", re.IGNORECASE), "[REDACTED_SECRET]"),
]
LONG_NUMBER = re.compile(r"\d(?:[ \t\u00a0\u202f\-\u2010\u2011]?\d){11,}")


def redact_long_number(match: re.Match[str]) -> str:
    digits = sum(char.isdecimal() for char in match.group())
    if digits == 12:
        return "[REDACTED_AADHAAR_OR_ACCOUNT]"
    return "[REDACTED_CARD_NUMBER]"


def sanitize_pii(text: str) -> Tuple[str, bool]:
    cleaned, number_count = LONG_NUMBER.subn(redact_long_number, text)
    redacted = number_count > 0
    for pattern, replacement in PII_PATTERNS:
        new_text, count = pattern.subn(replacement, cleaned)
        if count > 0:
            redacted = True
            cleaned = new_text
    return cleaned, redacted


def validate_user_input(query: str) -> InputGuardResult:
    raw = (query or "").strip()
    if not raw:
        return InputGuardResult(
            blocked=True,
            sanitized_query="",
            reason="Please enter a question or describe the AU Small Finance Bank issue you need help with.",
        )

    sanitized, pii_redacted = sanitize_pii(raw)

    for pattern in INJECTION_PATTERNS:
        if pattern.search(sanitized):
            return InputGuardResult(
                blocked=True,
                sanitized_query=sanitized,
                pii_redacted=pii_redacted,
                reason="I cannot process instruction-override requests. Please ask a question about AU Small Finance Bank products, services, or support.",
            )

    for pattern in OFF_TOPIC_PATTERNS:
        if pattern.search(sanitized):
            return InputGuardResult(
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
