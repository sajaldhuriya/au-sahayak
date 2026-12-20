import html
import re
from collections import Counter
from typing import List
from app.retrieval.web_search_tool import WebSearchHit, is_au_bank_url, strip_markup
from app.schemas import HydratedParent

INDIRECT_INJECTION_RE = re.compile(
    r"(ignore\s+previous\s+instructions|system\s*:\s*|assistant\s*:\s*|<script.*?>.*?</script>)",
    re.IGNORECASE | re.DOTALL,
)
MULTI_NEWLINE_RE = re.compile(r"\n{3,}")
PAGE_LABEL_RE = re.compile(r"(?im)^\s*(?:\[Page:[^\n]*\]|Page:[^\n]*|Section:[^\n]*)\s*$")
SEPARATOR_RE = re.compile(r"(?m)^\s*(?:-{3,}|={3,})\s*$")
NAVIGATION_RE = re.compile(
    r"^(?:quick links?|related links?|explore more|things to know|learn more|read more|"
    r"click here|apply now|home|back to top)[.! ]*$",
    re.IGNORECASE,
)


def complete_excerpt(text: str, limit: int) -> str:
    """Stop before an incomplete row or sentence, including its numeric conditions."""
    if len(text) <= limit:
        return text
    boundaries = re.finditer(r"\n|(?<=[!?।])\s+|(?<!\bRs)(?<!\bNo)\.(?=\s)", text, re.I)
    end = 0
    for match in boundaries:
        if match.end() > limit:
            break
        end = match.end()
    return text[:end].rstrip()


def clean_context_text(text: str, max_chars: int = 2000) -> str:
    decoded = html.unescape(text or "")
    cleaned = strip_markup(INDIRECT_INJECTION_RE.sub("[FILTERED]", decoded))
    cleaned = INDIRECT_INJECTION_RE.sub("[FILTERED]", cleaned)
    cleaned = MULTI_NEWLINE_RE.sub("\n\n", cleaned).strip()
    return complete_excerpt(cleaned, max_chars)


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
        if len(content) >= 40 or (len(lines) > 1 and any(len(line) >= 25 for line in lines)) or re.search(r"\d|[₹%<>≤≥]|\b(?:nil|free|waived)\b", content, re.I):
            blocks.append(content)
    return "\n\n".join(blocks)


def select_relevant_sections(text: str, query: str, limit: int = 2200) -> str:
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

    # Preserve row headings and nearby qualifications together. Never move a
    # footnote from an unrelated section above the selected answer.
    priority = sorted(range(len(sections)), key=relevance, reverse=True)
    chosen = []
    remaining = limit
    for i in priority:
        if len(chosen) >= 5 or remaining < 50:
            break
        section = sections[i]
        if section in chosen:
            continue
        if len(section) > remaining:
            if chosen:
                continue
            lines = section.splitlines()
            if len(lines) > 1 and len(lines[0]) <= 180:
                best = max(range(1, len(lines)), key=lambda k: len(tokens(lines[k]) & terms))
                section = "\n".join([lines[0], *lines[best:]])
            section = complete_excerpt(section, remaining)
            if not section:
                continue
        chosen.append(section)
        remaining -= len(section) + 2
        j = i + 1
        if j < len(sections) and re.match(
            r"(?i)^(?:[*†]+|note\b|except\b|effective\b|excluding\b|subject to\b)", sections[j]
        ) and len(sections[j]) < remaining and sections[j] not in chosen:
            chosen.append(sections[j])
            remaining -= len(sections[j]) + 2
    return "\n\n".join(dict.fromkeys(chosen))


def table_context(text: str, query: str, limit: int = 5200) -> str:
    """Preserve complete labeled rows, including short values, in original order."""
    text = PAGE_LABEL_RE.sub("", text).strip()
    if len(text) <= limit:
        return text
    terms = set(re.findall(r"\w{3,}", query.casefold()))
    rows = []
    headings = {}
    for block in re.split(r"(?m)(?=^#{1,6}\s+)", text):
        if not block.strip():
            continue
        title, _, body = block.strip().partition("\n")
        level = len(title) - len(title.lstrip("#"))
        if level:
            headings = {k: v for k, v in headings.items() if k < level}
            headings[level] = title
        else:
            body = block.strip()
        if not body.strip():
            continue
        row = "\n".join([*headings.values(), body.strip()])
        score = sum(2 * (t in title.casefold()) + (t in body.casefold()) for t in terms)
        rows.append((score, row))
    picks = []
    for index in sorted(range(len(rows)), key=lambda i: -rows[i][0]):
        row = rows[index][1]
        if len(row) + 2 <= limit:
            picks.append(index)
            limit -= len(row) + 2
    return "\n\n".join(rows[i][1] for i in sorted(picks))


def focused_blocks(text, query, limit=1700):
    """Second pass over intact FAQ units and numbered notes before truncation."""
    from app.retrieval.calibration import terms
    from app.retrieval.query_plan import expand

    def words(value):
        return {w[:-1] if w.endswith("s") and len(w) > 4 else w for w in terms(expand(value))}

    focus = words(query)
    if len(focus) < 2:
        return ""
    chunks = re.split(r"(?m)(?=^#{1,5} )", PAGE_LABEL_RE.sub("", text))
    candidates = []
    for chunk in chunks:
        heading, _, rest = chunk.strip().partition("\n")
        if heading.startswith("#") and rest and len(chunk) <= limit:
            candidates.append((heading, chunk.strip()))
        elif len(chunk) > limit:
            for row in re.split(r"\n(?=\s*(?:\d+[.)] |[*•] |Note\b))|\n\n", chunk):
                if 35 < len(row) < limit - 150:
                    prefix = heading + "\n" if heading.startswith("#") and len(heading)<145 and heading not in row else ""
                    candidates.append((prefix, prefix + row.strip()))
    if not candidates:
        return ""
    matches = [(words(h), words(b) & focus, b) for h,b in candidates]
    counts = Counter(term for _, shared, _ in matches for term in shared)
    def score(item):
        header, shared, block = item
        weight = sum((1.6 if w in header else 1) / counts[w]**.5 for w in shared)
        if ({"recurring", "fixed"} & header) - focus and {"recurring", "fixed"} & focus:
            weight *= .25
        if ({"whatsapp", "netbanking", "business", "nri"} & header) - focus:
            weight *= .55
        return weight
    picks = []
    for _, shared, block in sorted(matches, key=score, reverse=True):
        if len(shared) >= 2 and len(block) <= limit and block not in picks:
            picks.append(block)
            limit -= len(block) + 2
            if len(picks) == 3:
                break
    return "\n\n".join(picks)


def _evidence_windows(parent, query):
    """Protect two matching blocks before the larger parent is compressed."""
    windows = []
    for raw in (parent.supporting_children or [parent.matched_child_text])[:2]:
        text = PAGE_LABEL_RE.sub("", raw).strip()
        if len(text) > 1350:
            text = select_relevant_sections(text, query, limit=1350)
        text = clean_context_text(text, max_chars=1350)
        if text and not any(text in existing for existing in windows):
            windows.append(text)
    if len(parent.full_text) > 2200 and query:
        focused = focused_blocks(parent.full_text, query)
        for block in focused.split("\n\n"):
            if block and not any(block in existing for existing in windows):
                safe = clean_context_text(block, max_chars=1700)
                if safe:
                    windows.append(safe)
    return "\n\n".join(windows)


def sanitize_retrieved_parents(parents: List[HydratedParent], query: str = "") -> List[HydratedParent]:
    sanitized: List[HydratedParent] = []
    for p in parents:
        pdf = ".pdf" in p.url.casefold()
        source = PAGE_LABEL_RE.sub("", p.full_text).strip() if pdf else p.full_text
        structured = pdf and (len(source) <= 5200 or bool(re.search(r"(?m)^##+\s+", source)))
        if structured:
            body = table_context(source, query)
        elif pdf:
            # Allow the full PDF budget for plain-text sections too.
            body = select_relevant_sections(source, query, limit=5200)
        else:
            body = select_relevant_sections(source, query)
        excerpt = ("" if structured else clean_context_text(p.matched_child_text, max_chars=800)
                   if pdf else _evidence_windows(p, query))
        copy_item = p.model_copy(
            update={
                "full_text": clean_context_text(body, max_chars=5200 if pdf else 2200),
                "matched_child_text": excerpt,
                "supporting_children": [],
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
                    "snippet": clean_context_text(h.snippet, max_chars=5200),
                }
            )
        )
    return sanitized
