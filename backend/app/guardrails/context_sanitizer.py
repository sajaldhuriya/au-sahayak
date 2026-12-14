import re
from collections import Counter
from typing import List
from app.retrieval.web_search_tool import WebSearchHit, is_au_bank_url
from app.schemas import HydratedParent

INDIRECT_INJECTION_RE = re.compile(
    r"(ignore\s+previous\s+instructions|system\s*:\s*|assistant\s*:\s*|<script.*?>.*?</script>)",
    re.IGNORECASE | re.DOTALL,
)
HTML_TAG_RE = re.compile(r"<[^>]+>")
MULTI_NEWLINE_RE = re.compile(r"\n{3,}")
PAGE_LABEL_RE = re.compile(r"(?im)^\s*(?:\[Page:[^\n]*\]|Page:[^\n]*|Section:[^\n]*)\s*$")
SEPARATOR_RE = re.compile(r"(?m)^\s*(?:-{3,}|={3,})\s*$")
NAVIGATION_RE = re.compile(
    r"^(?:quick links?|related links?|explore more|things to know|learn more|read more|"
    r"click here|apply now|home|back to top)[.! ]*$",
    re.IGNORECASE,
)


def clean_context_text(text: str, max_chars: int = 2000) -> str:
    cleaned = INDIRECT_INJECTION_RE.sub("[FILTERED]", text or "")
    cleaned = HTML_TAG_RE.sub(" ", cleaned)
    cleaned = MULTI_NEWLINE_RE.sub("\n\n", cleaned).strip()
    return cleaned[:max_chars]


def readable_excerpt(text: str) -> str:
    """Remove scrape headers and menu fragments from public source text."""
    text = PAGE_LABEL_RE.sub("", text)
    text = SEPARATOR_RE.sub("", text)
    blocks = []
    for paragraph in re.split(r"\n\s*\n", text):
        lines = [line.strip() for line in paragraph.splitlines() if line.strip()]
        lines = [line for line in lines if not NAVIGATION_RE.fullmatch(line)]
        if not lines:
            continue
        if len(lines) > 1 and re.match(r"^#{1,6}\s", lines[0]):
            # Short values such as NIL and INR 499 remain meaningful under a source row label.
            blocks.append(" ".join(lines))
            continue
        if all(re.match(r"^(?:[-*]|\d+\.)\s+", line) for line in lines):
            blocks.append("\n".join(lines))
            continue
        content = " ".join(lines)
        if len(content) >= 40 or (len(lines) > 1 and any(len(line) >= 25 for line in lines)):
            blocks.append(content)
    return "\n\n".join(blocks)


def select_relevant_sections(text: str, query: str) -> str:
    def tokens(value: str) -> set[str]:
        return {word[:-1] if len(word) > 4 and word.endswith("s") else word
                for word in re.findall(r"\w+", value.lower())}

    terms = tokens(query) - {
        "au", "bank", "what", "which", "are", "is", "the", "for", "and", "to", "of",
    }
    if not terms:
        return text
    sections = [part.strip() for part in re.split(r"\n(?=#{1,6}\s)|\n\s*\n", text) if part.strip()]
    if len(sections) < 2:
        return text
    matches = [terms & tokens(section) for section in sections]
    frequency = Counter(term for matching in matches for term in matching)
    def relevance(index: int) -> float:
        heading, _, body = sections[index].partition("\n")
        heading_terms = tokens(heading) if heading.startswith("#") and body else set()
        return sum((2 if term in heading_terms else 1) / frequency[term] for term in matches[index])

    ranked = [sections[index] for index in sorted(range(len(sections)), key=relevance, reverse=True)]
    return "\n\n".join(section[:1100] for section in ranked[:5])


def sanitize_retrieved_parents(parents: List[HydratedParent], query: str = "") -> List[HydratedParent]:
    sanitized: List[HydratedParent] = []
    for p in parents:
        copy_item = p.model_copy(
            update={
                "full_text": clean_context_text(select_relevant_sections(p.full_text, query), max_chars=2200),
                "matched_child_text": clean_context_text(p.matched_child_text, max_chars=800),
            }
        )
        sanitized.append(copy_item)
    return sanitized


def sanitize_web_hits(hits: List[WebSearchHit]) -> List[WebSearchHit]:
    sanitized: List[WebSearchHit] = []
    for h in hits:
        if not is_au_bank_url(h.url):
            continue
        sanitized.append(
            h.model_copy(
                update={
                    "title": clean_context_text(h.title, max_chars=200),
                "snippet": clean_context_text(h.snippet, max_chars=3000),
                }
            )
        )
    return sanitized
