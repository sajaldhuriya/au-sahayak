"""Select evidence without treating cross-encoder logits as probabilities."""
import math
import re
from functools import lru_cache
from urllib.parse import urlsplit


def _words(value):
    return tuple(re.findall(r"[a-z0-9]+", value.casefold()))


@lru_cache(maxsize=8)
def _page_names(urls):
    """Build exact names from published leaf URLs, excluding category directories."""
    names = {}
    directories = set()
    for url in urls:
        path = urlsplit(url).path.strip("/").split("/")
        directories.update(path[:-1])
        if "." in path[-1]:
            continue
        name = _words(path[-1])
        if name[:1] == ("au",):
            name = name[1:]
        if len(name) >= 2 and any(len(w) > 2 for w in name):
            names.setdefault(name, set()).add(url.rstrip("/"))
    return {name: next(iter(matches)) for name, matches in names.items()
            if len(matches) == 1 and "-".join(name) not in directories}


def matching_pages(query, urls):
    """Prefer the longest non-overlapping names in the standalone query."""
    names = _page_names(tuple(urls))
    words = _words(query)
    matches = []
    start = 0
    while start < len(words) and len(matches) < 3:
        for end in range(len(words), start + 1, -1):
            url = names.get(words[start:end])
            if url:
                if url not in matches:
                    matches.append(url)
                start = end
                break
        else:
            start += 1
    return matches


_STOP = set("""the and with this that what where which when will would can could does have has
are for both any from about how there who your please tell get want need bank small finance
hai hain kya aur par kar mujhe nahi wala liye kaise kitna kitne mein bhi hota
क्या है हैं के लिए का की और में से को यह बैंक पर कैसे या भी नहीं मुझे""".split())


def terms(text):
    return {t for t in re.findall(r"[a-z]+|[\u0900-\u0963]+", text.casefold())
            if len(t) >= 3 and t not in _STOP}


def select_evidence(query, parents, threshold):
    """Keep strong matches in order. Recover only corroborated near misses."""
    tokens = terms(query)
    available = [p for p in parents if math.isfinite(p.score) and p.full_text.strip()]
    kept = [p for p in available if p.score >= threshold]
    if kept or not tokens:
        return kept
    for p in available:
        if p.hybrid_rank != 1:
            continue
        heading = terms(f"{p.title} {p.sub_topic}")
        shared = tokens & (heading | terms(p.full_text))
        if len(shared) >= 2 or any(len(t) >= 4 for t in tokens & heading):
            return [p]
    return []
