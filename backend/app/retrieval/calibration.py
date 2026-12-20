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


def supporting_pages(query, urls):
    """Look for distinctive operation and service terms in published slugs."""
    from app.retrieval.query_plan import intent_terms
    if not intent_terms(query):
        return []
    tokens = terms(query)
    general = set("account accounts loan card credit debit savings deposit fixed mobile banking payment service interest rate services online money business transactions method open".split())
    choices = []
    for url in urls:
        path = urlsplit(url).path.casefold()
        leaf = terms(path.split("/")[-1])
        if "." in path.split("/")[-1] or not leaf:
            continue
        common = leaf & tokens
        if not (common - general) or (len(common) < 2 and not ("faq" in path and len(leaf) <= 3)):
            continue
        if "/blogs/" in path and len(common)<2:
            continue
        weight = len(common) / (len(leaf) ** .5)
        choices.append((weight, url))
    return [url for _,url in sorted(choices, reverse=True)[:2]]


def _ranked_evidence(query, parents, threshold):
    """Keep strong matches in order. Recover only corroborated near misses."""
    tokens = terms(query)
    available = [p for p in parents if math.isfinite(p.score) and p.full_text.strip()]
    kept = [p for p in available if p.score >= threshold]
    if not tokens:
        return kept
    # Logits are ordinal, not probabilities. Admit at most one borderline
    # candidate supported by both ranking signals and a lexical match.
    best = max((p.score for p in available), default=threshold)
    for p in available:
        if p.score >= threshold or p.score < threshold - 0.75 or not p.hybrid_rank:
            continue
        if p.hybrid_rank > 4 or best - p.score > 1.75:
            continue
        title = terms(f"{p.title} {p.sub_topic}")
        body = terms(p.matched_child_text or p.full_text)
        shared = tokens & (title | body)
        if len(shared) >= 2 and (tokens & title or p.variant_agreement or len(shared) >= 3):
            return kept + [p]
    # A second, narrower check for explicit page/product agreement. A lone
    # search term or a high fusion rank by itself cannot admit weak context.
    for p in available:
        if p in kept or not p.hybrid_rank or p.hybrid_rank > 6 or p.score < threshold - 1.6:
            continue
        heading = terms(p.title + " " + p.sub_topic + " " + urlsplit(p.url).path)
        shared = tokens & terms(p.full_text + " " + p.matched_child_text)
        if (len(shared) >= 3 and tokens & heading and
                (p.variant_agreement or p.is_page_match or len(heading & tokens) >= 2)):
            return kept + [p]
    if kept:
        return kept
    for p in available:
        if p.hybrid_rank != 1:
            continue
        heading = terms(f"{p.title} {p.sub_topic}")
        shared = tokens & (heading | terms(p.full_text) | terms(p.matched_child_text))
        if p.score < threshold - 4 and not (p.variant_agreement and len(shared) >= 3):
            continue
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
def select_evidence(query, parents, threshold):
    """Supplement an incomplete section with one corroborated operation."""
    from app.retrieval.query_plan import aspect_query
    chosen = _ranked_evidence(query, parents, threshold)
    focus = aspect_query(query)
    if not focus:
        return chosen
    def coverage(p):
        if not p.hybrid_rank or not math.isfinite(p.score) or p.score < threshold - 5:
            return 0
        # Test a single passage, never a bag of tokens from unrelated parents.
        topic = terms(p.title + " " + p.sub_topic + " " + urlsplit(p.url).path)
        parts = re.split(r"(?m)(?=^### )|\n\n(?=\d+\. )",p.full_text+"\n\n"+p.matched_child_text)
        best = 0
        for part in parts:
            if not part.strip():
                continue
            words = terms(part)
            words.update(w[:-1] for w in list(words) if len(w)>4 and w.endswith("s"))
            shared = words & terms(focus)
            channel = terms(focus) & {"whatsapp","upi","netbanking","business","nri","tax","credit","debit","recurring"}
            if not channel <= words | topic:
                continue
            if "availability" in focus:
                if not re.search(r"(?i)\b(?:hours?|open|available|timings?|24\s*[x×/]\s*[7])\b",part):
                    continue
                service = terms(focus)-{"banking","service","availability","hours"}
                if service and service <= topic and service <= words:
                    best = max(best, 4)
            elif "premature" in focus:
                if "premature" in words and words & {"except","unless","exception","exceptions"} and len(shared)>=3:
                    best = max(best, len(shared))
            elif "block" in focus and len(shared)>=3 and {"block","temporarily"} <= words:
                best = max(best,len(shared))
            elif len(shared)>=4 and len(shared)>=len(terms(focus))*.8:
                best = max(best,len(shared))
        return best
    if not any(coverage(p) for p in chosen):
        matches = [(coverage(p),p.score,p) for p in parents if p not in chosen and math.isfinite(p.score)]
        if matches:
            count,_,extra=max(matches,key=lambda row:row[:2])
            if count:
                chosen.append(extra)
    return chosen
