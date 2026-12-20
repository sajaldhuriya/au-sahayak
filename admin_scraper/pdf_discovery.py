"""Build a source-attributed PDF catalogue before HTML cleaning removes links."""
import json
import re
from collections import defaultdict
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup

HOST = "www.au.bank.in"
CATALOG = "pdf_candidates.json"


def official(url):
    try:
        p = urlsplit(url)
        return p.scheme == "https" and p.netloc.lower() in (HOST, HOST + ":443")
    except ValueError:
        return False


def pdf_url(page, href):
    if not isinstance(href, str) or not official(page):
        return None
    try:
        url = urljoin(page, href.strip())
        p = urlsplit(url)
        if not official(url) or not unquote(p.path).lower().endswith(".pdf"):
            return None
        # Do not store credentials, signatures or session data from queries.
        return urlunsplit(("https", HOST, p.path.replace(" ", "%20"), "", ""))
    except ValueError:
        return None


def links(html, page, frontier=None):
    soup = BeautifulSoup(html, "html.parser")
    base = soup.find("base", href=True)
    if base:
        page = urljoin(page, base["href"])
    result = {}
    for tag in soup.find_all(True):
        if frontier is not None and tag.name in ("a", "area") and tag.get("href"):
            try:
                target = urlsplit(urljoin(page, tag["href"]))
                path = unquote(target.path)
                if (official(target.geturl()) and not target.query and
                        not re.search(r"(?i)(?:\.(?!html?$)[a-z0-9]{2,6}$|/(?:login|logout|signout|unsubscribe)(?:/|$))", path)):
                    frontier.add(urlunsplit(("https", HOST, target.path or "/", "", "")))
            except ValueError:
                pass
        for attr in ("href", "src", "data", "data-href", "data-url", "data-pdf", "data-src", "data-file", "data-download", "value"):
            if attr == "value" and tag.name != "option":
                continue
            url = pdf_url(page, tag.get(attr))
            if url:
                label = tag.get("title") or tag.get("aria-label") or tag.get_text(" ", strip=True)
                if label or url not in result:
                    result[url] = " ".join(label.split())[:200]
        # Read quoted paths from scripts and CMS attributes without executing them.
        for value in [tag.string if tag.name == "script" else None, *(
                v for k, v in tag.attrs.items() if k == "onclick" or k.startswith("data-"))]:
            if not isinstance(value, str) or ".pdf" not in value.lower():
                continue
            value = value.replace(r"\/", "/")
            for match in re.finditer(r"""(?i)["']([^"'<>\\\r\n]{1,1024}\.pdf)(?=["'?#])""", value):
                if url := pdf_url(page, match[1]):
                    result.setdefault(url, "")
    return result


# Topic signals rank documents, never supply customer answers. An unknown
# path stays visible for review even if it appears on a high-priority page.
EXCLUDE = re.compile(
    r"\b(stock exchange|investors?|annual reports?|agm|quarterly|quaterly|yearly compliance|"
    r"regulatory disclosures?|press releases?|disclosure|reports presentation|market research|"
    r"au insights|reporting|auctions?|tenders?|careers?|remuneration|wages|workplace|whistle blower|labour)\b")
TOPICS = {
    "customer rights": r"citizen(?: s|s)? charter|responsible business conduct(?: directions?)?",
    "fees": r"service fees?|schedule of charges|soc|fee reckoner|tariff|interest rates?|rates at a (?:quick )?glance|branch category",
    "protection": r"grievance|ombudsman|frauds?|dispute|chargeback|unauthori[sz]ed|customer protection|compensation|emergency contact|protection for bank depositors",
    "accounts": r"kyc|know your customer|nomination|account closure|customer updation|aof individual|deposit policy|senior citizen|term deposits?|recurring deposits?|retail fd",
    "cards": r"credit cards?|debit cards?|mitc|key facts?|faqs? on atm",
    "payments": r"upi|neft|rtgs|imps|bank general|general terms",
    "loans": r"loan agreement|loan terms|sanction letter|prepayment|foreclosure",
}


def classify(url, labels):
    path = re.sub(r"[\W_]+", " ", unquote(urlsplit(url).path).casefold())
    context = path + " " + " ".join(sorted(labels)).casefold()
    if re.search(r"\b(old|archives?|archived|expired|superseded|withdrawn|obsolete|discontinued|previous|erstwhile)\b", context):
        return "hold", "historical"
    if EXCLUDE.search(path):
        if re.search(r"\bservice fees?\b", path):
            return "review", "conflicting scope"
        return "exclude", "corporate"
    if re.search(r"\b(fincare|lounge|concierge|promotions?|offers?|welcome benefit|rewards?)\b", path):
        return "review", "special scope"
    for topic, terms in TOPICS.items():
        if re.search(r"\b(?:" + terms + r")\b", context):
            return "select", topic
    return "review", "unclassified"


class Catalog:
    def __init__(self, folder):
        self.path = Path(folder) / CATALOG
        self.pages = {}
        self.frontier = set()
        self.observed = set()
        if self.path.exists():
            self.pages = json.loads(self.path.read_text(encoding="utf8"))["pages"]

    def seed(self, records):
        for row in records:
            page = row["url"].split("#")[0].split("?")[0]
            if official(page) and page not in self.pages:
                self.pages[page] = {"lastmod": None, "links": {}}
            if page in self.pages and self.pages[page]["lastmod"] is None:
                for item in row.get("documents", []):
                    url = pdf_url(page, item.get("url"))
                    if url:
                        self.pages[page]["links"][url] = item.get("label") or ""

    def observe(self, page, html, modified, final=None):
        if not official(page) or not html.strip() or re.search(
            r"performing security verification|<title[^>]*>\s*(just a moment|access denied|attention required|404)", html, re.I
        ):
            return
        page = page.split("?")[0].split("#")[0]
        found = links(html, final or page, self.frontier)
        # Empty interstitials are not evidence that every previous link vanished.
        if not found and self.pages.get(page, {}).get("links") and not re.search(r"<main\b", html, re.I):
            return
        self.pages[page] = {"lastmod": modified, "links": found}
        self.observed.add(page)

    def rows(self):
        by_url = defaultdict(dict)
        for page, snapshot in self.pages.items():
            for url, label in snapshot["links"].items():
                by_url[url][page] = label
        rows = []
        for url, sources in sorted(by_url.items()):
            action, topic = classify(url, set(sources.values()))
            title = " / ".join(unquote(urlsplit(url).path).strip("/").rsplit("/", 2)[-2:])[:-4]
            rows.append(dict(url=url, title=title, category=topic, action=action,
                             found_on=sorted(sources)))
        return rows

    def save(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(dict(pages=self.pages, documents=self.rows()),
                                  ensure_ascii=False, indent=2), encoding="utf8")
        tmp.replace(self.path)
