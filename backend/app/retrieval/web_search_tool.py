import logging
import html
import re
from typing import List, Tuple
from urllib.parse import urljoin, urlsplit

import httpx
from pydantic import BaseModel

logger = logging.getLogger(__name__)
AU_BANK_DOMAINS = ("au.bank.in", "aubank.in")

try:
    from ddgs import DDGS
except ImportError:
    DDGS = None


def is_au_bank_url(url: str, domains: Tuple[str, ...] = AU_BANK_DOMAINS) -> bool:
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        return parsed.scheme == "https" and not parsed.username and not parsed.password and parsed.port in {None, 443} and any(
            host == domain or host.endswith(f".{domain}") for domain in domains
        )
    except ValueError:
        return False


class WebSearchHit(BaseModel):
    title: str
    url: str
    snippet: str


class AUBankWebFallback:
    """Domain-restricted live search fallback for au.bank.in when local KB confidence is low."""

    def __init__(
        self,
        allowed_domains: Tuple[str, ...] = AU_BANK_DOMAINS,
        max_results: int = 4,
    ):
        self.allowed_domains = allowed_domains
        self.max_results = max_results

    def _read_page(self, client: httpx.Client, url: str, query: str) -> tuple[str, str] | None:
        for _ in range(3):
            if not is_au_bank_url(url, self.allowed_domains):
                return None
            with client.stream("GET", url) as response:
                if response.is_redirect:
                    target = response.headers.get("location")
                    if not target:
                        return None
                    url = urljoin(url, target)
                    continue
                if response.status_code != 200 or "text/html" not in response.headers.get("content-type", ""):
                    return None
                body = bytearray()
                for chunk in response.iter_bytes():
                    body.extend(chunk)
                    if len(body) > 1_500_000:
                        return None
                source = body.decode(response.encoding or "utf-8", errors="replace")
                break
        else:
            return None

        main = re.search(r"<main\b[^>]*>(.*?)</main>", source, re.I | re.S)
        content = main[1] if main else source
        content = re.sub(r"<(script|style|nav|footer|header)\b[^>]*>.*?</\1>", " ", content, flags=re.I | re.S)
        content = re.sub(r"</(?:p|li|h[1-6]|tr|section|div)>|<br\s*/?>", "\n", content, flags=re.I)
        paragraphs = list(dict.fromkeys(
            " ".join(line.split()) for line in html.unescape(re.sub(r"<[^>]+>", " ", content)).splitlines()
            if len(line.split()) >= 4
        ))
        words = set(re.findall(r"[\w]+", query.lower())) - {
            "au", "bank", "what", "which", "for", "the", "and", "are", "does", "have", "offer", "of", "is", "to",
        }
        ranked = sorted(paragraphs, key=lambda line: len(words.intersection(re.findall(r"[\w]+", line.lower()))),
                        reverse=True)
        text = "\n".join(ranked[:12])[:3000]
        return (url, text) if text else None

    def search(self, query: str) -> List[WebSearchHit]:
        if DDGS is None:
            return []
        scoped_query = f"site:au.bank.in {query.strip()}"
        try:
            hits: List[WebSearchHit] = []
            engine = DDGS(timeout=4)
            candidates = []
            for backend in ("startpage", "duckduckgo"):
                try:
                    candidates = engine.text(scoped_query, max_results=self.max_results, backend=backend)
                except Exception as exc:
                    logger.info("Search provider %s unavailable (%s).", backend, type(exc).__name__)
                candidates = [item for item in candidates if is_au_bank_url(item.get("href", ""), self.allowed_domains)]
                if candidates:
                    break
            with httpx.Client(timeout=3.0, follow_redirects=False) as client:
                for item in candidates[:3]:
                    try:
                        page = self._read_page(client, item["href"], query)
                    except (httpx.HTTPError, ValueError):
                        continue
                    if page and all(hit.url != page[0] for hit in hits):
                        hits.append(WebSearchHit(title=item.get("title") or "AU Bank", url=page[0], snippet=page[1]))
            return hits
        except Exception as exc:
            logger.warning("Domain-restricted web fallback failed (%s).", type(exc).__name__)
            return []
