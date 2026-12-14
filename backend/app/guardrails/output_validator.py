import re
from collections.abc import Iterable
from typing import List
from app.guardrails.input_guard import sanitize_pii
from app.schemas import HydratedParent
from app.retrieval.web_search_tool import WebSearchHit, is_au_bank_url

URL_RE = re.compile(r"https?://[^\s\)\]]+", re.IGNORECASE)


def validate_output_answer(
    answer: str,
    parents: List[HydratedParent],
    web_hits: List[WebSearchHit],
    *,
    citation_urls: Iterable[str] = (),
) -> str:
    cleaned, _ = sanitize_pii((answer or "").strip())

    bank_home = "https://www.au.bank.in"
    candidates = [*(p.url for p in parents), *(w.url for w in web_hits), *citation_urls]
    candidates.extend(
        doc["url"] for p in parents for doc in p.documents if isinstance(doc.get("url"), str)
    )
    allowed_urls = {url.rstrip("/") for url in candidates if is_au_bank_url(url)}
    allowed_urls.add(bank_home)

    def _check_url(match: re.Match) -> str:
        raw_url = match.group(0).rstrip(".,;:")
        normalized = raw_url.rstrip("/")
        if normalized in allowed_urls:
            return match.group(0)
        return bank_home + match.group(0)[len(raw_url):]

    cleaned = URL_RE.sub(_check_url, cleaned)
    return cleaned
