"""Build an offline, source-attributed inventory from a website run."""
import csv
import hashlib
import json
from collections import Counter
from html import escape
from pathlib import Path
from urllib.parse import urlsplit, urldefrag

from .website import BASE, public, hub


def canonical(url):
    url = urldefrag(url.strip()).url
    if url == BASE:
        return BASE + "/"
    return url if public(url) else None


def inventory(pages):
    records = {}
    for page in pages:
        for kind, raw, modified in page.get("items", []):
            url = canonical(raw)
            if not url or kind == "sitemap" or url.endswith(".xml"):
                continue
            path = urlsplit(url).path
            item = records.setdefault(url, dict(
                source_id=hashlib.sha256(url.encode()).hexdigest(), url=url,
                section=path.strip("/").split("/")[0] or "home",
                type="pdf" if path.lower().endswith(".pdf") else "other",
                in_sitemap=False, lastmod="", found_on=[]))
            if kind == "url":
                item["in_sitemap"] = True
                item["lastmod"] = max(modified, item["lastmod"])
            if page["url"] not in item["found_on"]:
                item["found_on"].append(page["url"])
    return [records[k] for k in sorted(records)]


def report(folder):
    src = folder / "discovery.json"
    pages = json.loads(src.read_text(encoding="utf8"))
    rows = inventory(pages)
    pdfs = [r for r in rows if r["type"] == "pdf"]
    counts = Counter(r["section"] for r in rows if r["in_sitemap"])
    sources = [dict(page=p["url"], status=p["status"], links=len(p.get("items", [])),
                    unique_pdf_links=sum(p["url"] in r["found_on"] for r in pdfs))
               for p in pages]
    summary = dict(snapshot_sha256=hashlib.sha256(src.read_bytes()).hexdigest(),
                   discovered=len(rows), sitemap_unique=sum(counts.values()),
                   sitemap_pdfs=sum(r["in_sitemap"] for r in pdfs),
                   unique_pdf_links=len(pdfs), outside_sitemaps=len(rows)-sum(counts.values()),
                   rendered_pages=sum(p["kind"]=="html" and p["status"]=="read" for p in pages),
                   failures=[s["page"] for s in sources if s["status"]!="read"],
                   hubs_pending=[r["url"] for r in rows if r["in_sitemap"] and hub(r["url"])
                                 and r["url"] not in {p["url"] for p in pages}],
                   scope="Public www.au.bank.in discovery only. Partial link traversal. "
                         "PDF extensions identify links, not validated files. No query strings.")
    out = folder / "report"
    out.mkdir()
    (out / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf8")
    with (out / "inventory.jsonl").open("w", encoding="utf8") as f:
        for row in rows:
            print(json.dumps(row), file=f)
    for name, data in [("inventory", rows), ("pdf_links", pdfs), ("discovery_pages", sources)]:
        with (out / (name+".csv")).open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(data[0]) if data else ["url"])
            writer.writeheader()
            for r in data:
                writer.writerow({k: " | ".join(v) if isinstance(v, list) else v for k,v in r.items()})
    html = """<!doctype html><meta charset=utf-8><title>AU Sahayak | Source discovery</title>
    <style>body{font:16px system-ui;color:#421a44;margin:4% auto;width:92%;max-width:1100px}
    h1{border-top:6px solid #eb5b29;padding-top:20px}article{display:flex;gap:12px;flex-wrap:wrap}
    div{background:#f8f3f7;padding:18px;border-radius:12px;flex:1}b{display:block;font-size:30px}
    table{border-collapse:collapse;width:100%}td,th{padding:7px;text-align:left;border-bottom:1px solid #eee}
    a{color:#693068}small{color:#604960}</style><h1>AU Sahayak | Website inventory</h1>"""
    html += "<small>"+escape(folder.name)+"</small><article>"
    for key in ["sitemap_unique","outside_sitemaps","unique_pdf_links","rendered_pages"]:
        html += f'<div><b>{summary[key]:,}</b>{key.replace("_"," ")}</div>'
    html += "</article><p>"+summary["scope"]+"</p>"
    html += '<a href="inventory.csv">All links</a> &nbsp; <a href="pdf_links.csv">PDF links</a>'
    html += "<h2>Discovery sources</h2><table><tr><th>Page</th><th>Status</th><th>Entries</th><th>PDF links</th></tr>"
    for s in sources:
        html += "<tr>"+"".join("<td>"+escape(str(v))+"</td>" for v in s.values())+"</tr>"
    html += "</table><h2>Sitemap entries by first path segment</h2><table>"
    for name, n in counts.most_common():
        html += f"<tr><td>{escape(name)}</td><td>{n}</td></tr>"
    (out / "index.html").write_text(html+"</table>", encoding="utf8")
    print(json.dumps(summary), counts.most_common(7))


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    report(parser.parse_args().folder)
