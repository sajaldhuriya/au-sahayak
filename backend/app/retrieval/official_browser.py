"""Discover links through Google and the sitemap, then read only public AU pages."""
import json
import math
import os
import re
import shutil
import subprocess
from collections import Counter, OrderedDict
from functools import lru_cache
from threading import BoundedSemaphore, Lock, Thread, Timer

import numpy as np
from time import monotonic
from urllib.parse import urlsplit

from app.config import settings
from app.retrieval.calibration import matching_pages
from app.graph.prompts import WEB_SELECT
from app.observability import TurnCancelled, checkpoint, event, fingerprint, span
from app.retrieval.web_search_tool import AUBankWebFallback, is_au_bank_url

_slot = BoundedSemaphore(1)
_script = settings.PROJECT_ROOT / "frontend/scripts/au-public-pages.mjs"
_sitemap = settings.PROJECT_ROOT / "data/raw/au_sitemap_complete.json"
_source = _sitemap.with_name("au_bank_rag_clean.json")
_stop = set("au bank small finance the what are which how can for with and from does about".split())


def _terms(text):
    return {word.rstrip("s") for word in re.findall(r"[a-z0-9]{2,}", text.casefold())
            if word not in _stop}


@lru_cache(maxsize=1)
def _catalog(stamp, source_stamp):
    # These labels are discovery hints only. Never use stored page bodies as web evidence.
    titles = {}
    if source_stamp:
        try:
            for record in json.loads(_source.read_text(encoding="utf-8-sig")):
                title = record.get("title") or ""
                if isinstance(title, str):
                    titles.setdefault(record.get("url"), title.split("|")[0].strip()[:95])
        except (OSError, ValueError, AttributeError, TypeError):
            event("web.catalog", "titles_unavailable")
    rows = json.loads(_sitemap.read_text(encoding="utf-8-sig"))
    pages = {}
    for row in rows:
        url = row.get("url") if isinstance(row, dict) else row
        if not isinstance(url, str) or not re.fullmatch(
            r"https://(?:www\.)?au\.bank\.in/[a-zA-Z0-9/_-]+", url
        ):
            continue
        path = urlsplit(url).path.strip("/")
        if path and path != "service-fee":
            label = path + (" / " + titles[url] if titles.get(url) else "")
            pages[url] = (label, _terms(label))
    return pages, Counter(token for _, words in pages.values() for token in words)


def _stamp():
    return _sitemap.stat().st_mtime_ns, _source.stat().st_mtime_ns if _source.exists() else 0


class SitemapRanker:
    """In-memory navigation index only. Never insert URL labels into the answer corpus."""

    def __init__(self, model):
        self.model = model
        self._lock = Lock()
        self._index = None
        self.status = "building"
        self.warm()

    def warm(self):
        if not self._lock.acquire(blocking=False):
            return
        self.status = "building"
        Thread(target=self._build, name="au-sitemap", daemon=True).start()

    def _build(self):
        try:
            stamp = _stamp()
            pages, _ = _catalog(*stamp)
            labels = [label.replace("-", " ").replace("/", " ") for label, _ in pages.values()]
            vectors = np.stack(list(self.model.embed(labels, batch_size=16))).astype(np.float32)
            vectors /= np.maximum(np.linalg.norm(vectors, axis=1, keepdims=True), 1e-8)
            self._index = (stamp, tuple(pages), vectors)
            self.status = "ready"
        except Exception as exc:
            self.status = "unavailable"
            event("web.index", "failed", error=type(exc).__name__)
        finally:
            self._lock.release()

    @property
    def count(self):
        return len(self._index[1]) if self._index else 0

    def rank(self, query, stamp):
        index = self._index
        if not index or index[0] != stamp:
            if self.status == "ready":
                self.warm()
            event("web.semantic", self.status)
            return []
        try:
            with span("web.semantic", count=len(index[1])):
                vector = next(iter(self.model.embed([query])))
                scores = index[2] @ vector
                return [index[1][i] for i in np.argsort(-scores)[:32]]
        except Exception as exc:
            event("web.semantic", "failed", error=type(exc).__name__)
            return []


def _related(query, label):
    shared = _terms(query) & _terms(label)
    return any(len(word) >= 3 and word not in {"and", "the", "account", "banking", "location",
                                               "address", "difference", "versu", "compare"}
               for word in shared)


def _choose(query, generate, hints=None, ranker=None):
    stamp = _stamp()
    pages, counts = _catalog(*stamp)
    direct = matching_pages(query, pages)
    terms = _terms(query)
    if not pages or not terms:
        return [], query

    def score(url):
        _, words = pages[url]
        overlap = terms & words
        return sum(math.log1p(len(pages) / counts[w]) for w in overlap) / (1 + .04 * len(words))

    ranked = sorted((url for url in pages if terms & pages[url][1]), key=score, reverse=True)
    semantic = ranker.rank(query, stamp) if ranker else []
    # Reciprocal rank fusion avoids comparing raw cosine and keyword scores.
    votes = Counter()
    for ranking in (ranked, semantic):
        for rank, url in enumerate(ranking[:48], 1):
            votes[url] += 1 / (32 + rank)
    recent = {url: label for url, label in (hints or {}).items() if url in pages}
    related = [u for u, label in recent.items() if _related(query, label)]
    ranked = [u for u, _ in votes.most_common()]
    # Include short navigation labels for queries whose words differ from the URL.
    nav = [u for u in pages if "/" not in urlsplit(u).path.strip("/") and len(urlsplit(u).path) <= 41]
    choices = list(dict.fromkeys(list(recent) + ranked[:40] + nav))[:160]
    selected = []
    if choices and generate:
        try:
            with span("web.select", count=len(choices)):
                result = generate(WEB_SELECT, json.dumps({
                    "query": query,
                    "recent": {i: recent[u] for i, u in enumerate(choices, 1) if u in recent},
                    "paths": {i: pages[u][0] for i, u in enumerate(choices, 1)}
                }))
                decision = json.loads(result or "{}")
                for i in decision.get("pages", [])[:3]:
                    if type(i) is int and 1 <= i <= len(choices):
                        selected.append(choices[i - 1])
                synonyms = decision.get("terms")
                if isinstance(synonyms, str) and re.fullmatch(r"[a-zA-Z ,;-]{1,120}", synonyms):
                    query += " " + synonyms
                    # Re-run discovery with semantic expansions across the entire sitemap,
                    # including paths outside the model's initial candidate list.
                    terms = terms | _terms(synonyms)
                    expanded = sorted((u for u in pages if terms & pages[u][1]), key=score, reverse=True)
                    ranked = list(dict.fromkeys(ranked[:2] + expanded + ranked))
        except (TypeError, ValueError, AttributeError):
            event("web.select", "invalid_output")
    urls = list(dict.fromkeys(direct + selected + related[:1] + ranked))[:3]
    # Only canonical entries from the public sitemap can supply trace URLs.
    for rank, url in enumerate(urls, 1):
        if url in pages:
            event("web.selected", "selected", page_url=url, source=fingerprint(url), rank=rank)
    event("web.discovery", "hybrid" if semantic else "lexical", count=len(urls),
          page_match=any(url in recent for url in urls))
    return urls, query


_worker = None
_cache = OrderedDict()


def close_reader():
    global _worker
    worker, _worker = _worker, None
    if worker is None:
        return
    try:
        worker.stdin.close()
        worker.wait(timeout=2)
    except (OSError, subprocess.TimeoutExpired):
        worker.kill()
        worker.wait()
    finally:
        worker.stdout.close()


def _render(node, urls, interactive):
    global _worker
    command = [node, str(_script)] + (["--interactive"] if interactive else [])
    if _worker is None or _worker.poll() is not None or _worker.args != command:
        close_reader()
        env = {k: v for k, v in os.environ.items() if k.upper() in {
            "PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "HOME", "USERPROFILE", "LOCALAPPDATA",
            "APPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432", "DISPLAY", "XDG_RUNTIME_DIR",
        }}
        _worker = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            encoding="utf-8", env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    worker = _worker
    watchdog = Timer(24 if interactive else 16, worker.kill)
    watchdog.daemon = True
    watchdog.start()
    try:
        worker.stdin.write(json.dumps(urls) + "\n")
        worker.stdin.flush()
        line = worker.stdout.readline()
        if not line:
            close_reader()
            return [{"reason": "timeout"}]
        return json.loads(line)
    except (OSError, ValueError):
        close_reader()
        raise
    finally:
        watchdog.cancel()


def cached_pages(query, hints):
    """Check recent public documents before paying for page selection or navigation."""
    if not _slot.acquire(blocking=False):
        return []
    try:
        terms = _terms(query)
        ranked = []
        for url, (expiry, page) in list(_cache.items()):
            if expiry <= monotonic():
                del _cache[url]
                continue
            related = url in hints and _related(query, hints[url])
            title = _terms(page["title"] + " " + urlsplit(url).path)
            overlap = terms & _terms(page["text"])
            if not overlap or (not related and len(overlap) < min(3, len(terms))):
                continue
            score = len(overlap) + len(title & terms) * 2 + 4 * related
            ranked.append((score, page))
        return [row for _, row in sorted(ranked, key=lambda item: -item[0])[:3]]
    finally:
        _slot.release()


def _public_result(url):
    if not isinstance(url, str) or len(url) > 2048 or not is_au_bank_url(url):
        return False
    parsed = urlsplit(url)
    return bool(parsed.scheme == "https" and re.fullmatch(r"(?:[a-z0-9-]+\.)*(?:au\.bank\.in|aubank\.in)", parsed.netloc)
                and not parsed.fragment and not re.search(r"[\s\\]", url)
                and (not parsed.query or re.fullmatch(r"page=\d{1,4}", parsed.query))
                and not parsed.path.lower().endswith(".pdf"))


def _discover(node, query, interactive, *, directory=False):
    from app.guardrails.input_guard import validate_user_input
    guard = validate_user_input(query)
    if guard.blocked or guard.pii_redacted or not guard.sanitized_query.strip():
        return []
    provider = "au_directory" if directory else "google"
    try:
        with span("web.search", provider=provider):
            result = _render(node, {"directory" if directory else "query": guard.sanitized_query.strip()[:350]}, interactive)
        if not isinstance(result, dict):
            event("web.provider", "unavailable", provider=provider)
            return []
        urls = list(dict.fromkeys(u for u in result.get("urls", []) if _public_result(u)))
        event("web.provider", result["reason"], provider=provider,
              count=len(urls), status_code=result.get("status"))
        return urls
    except (OSError, ValueError, KeyError, TypeError):
        event("web.provider", "unavailable", provider=provider)
        return []


def read_official(query, generate, interactive, hints=None, ranker=None):
    """Discover links with a screened query and read public AU pages for evidence."""
    if not _slot.acquire(blocking=False):
        return [], query, "busy"
    try:
        node = shutil.which("node")
        if not node or not _script.is_file():
            return [], query, "browser_unavailable"
        checkpoint()
        urls = _discover(node, query, interactive)[:3]
        checkpoint()
        terms = query
        if len(urls) < 3 and _sitemap.is_file():
            try:
                local, terms = _choose(query, None if urls else generate, hints, ranker)
                urls = list(dict.fromkeys([*urls, *local]))[:3]
            except (OSError, ValueError, TypeError):
                event("web.catalog", "unavailable")
        if any(urlsplit(u).path.rstrip("/") == "/branch-locator" for u in urls) and not any(
                urlsplit(u).hostname == "locate.au.bank.in" and urlsplit(u).path.strip("/") for u in urls):
            directories = _discover(node, query, interactive, directory=True)
            checkpoint()
            if directories:
                urls = list(dict.fromkeys(directories + urls))[:3]
        if not urls:
            return [], query, "no_candidates"
        now = monotonic()
        for url in list(_cache):
            if _cache[url][0] <= now:
                del _cache[url]
        found = {}
        pending = []
        for rank, url in enumerate(urls, 1):
            hit = url in _cache
            event("web.cache", "hit" if hit else "miss", source=fingerprint(url), rank=rank)
            if hit:
                found[url] = _cache[url][1]
                _cache.move_to_end(url)
            else:
                pending.append(url)
        rows = []
        if pending:
            with span("web.render", provider="au_browser", count=len(pending)):
                rows = _render(node, pending, interactive)
        for url, row in zip(pending, rows):
            event("web.page", row["reason"], row.get("elapsed"), provider="au_browser",
                  source=fingerprint(url), status_code=row.get("status"))
            if row["reason"] != "read" or row.get("status") != 200:
                continue
            # Never cache login redirects, challenges or material from unknown origins.
            if not _public_result(row["url"]):
                continue
            if AUBankWebFallback._challenge(row["text"]):
                row["reason"] = "challenge"
                continue
            found[url] = row
            if row.get("ttl") and row["url"] == url:
                _cache[url] = (monotonic() + min(120, row["ttl"]), row)
                while len(_cache) > 24:
                    _cache.popitem(last=False)
        reasons = {row["reason"] for row in rows}
        reason = next((key for key in ("challenge", "timeout", "browser_unavailable", "http_error",
                                       "redirect", "navigation", "empty") if key in reasons), "miss")
        return [found[u] for u in urls if u in found], terms, reason
    except TurnCancelled:
        raise
    except Exception as exc:
        event("web.render", "failed", provider="au_browser", error=type(exc).__name__)
        return [], query, "browser_unavailable"
    finally:
        _slot.release()
