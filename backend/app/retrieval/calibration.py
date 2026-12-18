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


def source_type(url):
    path = urlsplit(url).path.lower()
    if re.search(r"/blogs?/", path):
        return "blog"
    if path.endswith(".pdf"):
        return "schedule" if re.search(r"service-fees/|schedule.of.charges|/soc[-_]", path) else "pdf"
    return "web"


def schedule_urls(query, urls):
    words = set(_words(query))
    if not words.intersection("fee fees charge charges rate rates limit limits".split()):
        return []
    ignore = set("pdf schedule of charges for soc au bank and fees service".split())
    found = []
    for url in urls:
        if source_type(url) != "schedule":
            continue
        label = {w for w in _words(urlsplit(url).path.split("/")[-1]) if not w.isdigit()} - ignore
        if len(label) >= 2 and label <= words:
            found.append((-len(label), url))
    return [url for _, url in sorted(found)[:2]]


def disputed_rates(sources, question):
    """Require explicit resolution of competing percentages for the same fee label."""
    labels = terms(question) - set("loan fee fees charge charges rate rates amount minimum maximum".split())
    products = set(re.findall(r"\b([a-z]+)\s+loans?\b",question.lower()))
    values = {}
    for i, (item, body) in enumerate(sources, 1):
        title = getattr(item, "title", "")
        if source_type(item.url) == "schedule" and not schedule_urls(question, [item.url]):
            continue
        if products and title and source_type(item.url) == "web":
            # Exclude clearly different product headings, retaining generic pages.
            named = set(re.findall(r"\b([a-z]+)\s+loans?\b",title.lower()))
            if named and products.isdisjoint(named) and not products.intersection(terms(title)):
                continue
        for line in body.splitlines():
            if labels & terms(line) and re.search(r"\b(?:fees?|charges?|rates?)\b", line, re.I):
                for value in re.findall(r"\b\d+(?:\.\d+)?\s*%", line):
                    values.setdefault(i, set()).add(value.replace(" ", ""))
    return {(i, j) for i in values for j in values
            if source_type(sources[i-1][0].url) == "schedule"
            and source_type(sources[j-1][0].url) == "web" and values[i].isdisjoint(values[j])}
