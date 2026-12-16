"""Step 5C. Join frozen snapshots offline. Priority is for review only, never runtime routing."""
import argparse
import csv
import hashlib
import json
import re
from collections import Counter
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from urllib.parse import urlsplit, unquote

from evaluation.core.config import DEFAULT_ROOT
from evaluation.inventory.knowledge import key, export


def tier(url):
    parts = urlsplit(url)
    path = unquote(parts.path).lower()
    if parts.hostname != "www.au.bank.in":
        return "Verify", "Other host or legacy address"
    if "/old/" in path:
        return "Defer", "Archive path"
    if "/service-fees/fincare/" in path:
        return "Targeted", "Fincare migration and legacy products"
    if "consolidated-soc-telugu" in path:
        return "High", "Fees / savings-account"
    if "/service-fees/" in path:
        return "High", "Fees / " + path.split("/service-fees/")[1].split("/")[0].replace(".pdf","")
    if "/au-forms/" in path:
        if re.search("account.closure|nomination.form|re-+kyc|customer.updation|aof-individual-english",path):
            return "High", "Customer forms / check versions and language"
        if "/loan-agreements/" in path:
            return "Targeted", "Loan agreements and language copies"
        return "Targeted", "Form / " + path.split("/au-forms/")[1].split("/")[0]
    if path.startswith("/notice-board-language/"):
        topic = path.split("/")[2]
        if re.search("deposit-policy|grievance|compensation|know-your-customer|kyc|fraud|ombudsman|schedule-of-charges|nomination|rtgs-neft|emergency-contact|faqs-on-atm|protection-for-bank-depositors|senior-citizen|term-deposits|recurring-deposit|rates-at-a-quick|retail-fd|customer-protection",topic):
            return "High", "Customer policy / "+topic
        if re.search("maternity|wages|remuneration|payment-of-bonus|workplace|whistle-blower|bribery|child-labour|evacuation",topic):
            return "Defer", "Workplace and governance"
        return "Targeted", "Other notices / "+topic
    if re.search("^/(au-insights/|pdfs/(stock-exchange-disclosure|quaterly-|yearly-compliance|regulatory-disclosures|press-release|other-reports|market-research)|content-fragmnets/(disclosure/|pdf/reports-presentation)|pdf/(notice-agm|annual-report|reporting/|market-insights))",path):
        return "Defer", "Corporate, investor or regulatory publication"
    if re.search("lounge|welcome.benefit|concierge|amazon-|cheq-rewards|insurance-terms|liability-insurance|card-usage-tnc",path):
        return "Targeted", "Card benefits or promotions"
    if re.search("credit.card|mitc|dispute|chargeback|unauthori|fraud|customer-protection|grievance",path):
        return "High", "Cards, disputes and customer protection"
    if re.search("/terms-and-conditions/(upi|neft|imps|rtgs|bank-general|general-terms)|/rd-interest-rates",path):
        return "High", "Payment and banking terms"
    if "/terms-and-conditions/" in path:
        return "Targeted", "Product-specific terms"
    return "Verify", "Manual scope review"


def load_csv(path):
    with path.open(encoding="utf-8-sig",newline="") as f:
        return list(csv.DictReader(f))


def compare(web, knowledge, reviews):
    source = web/"report/inventory.jsonl"
    summary = json.loads((knowledge/"summary.json").read_text(encoding="utf8"))
    if hashlib.sha256(source.read_bytes()).hexdigest() != summary["reference_sha256"]:
        raise ValueError("Step 5B used a different website inventory")
    entries = [json.loads(line) for line in source.read_text(encoding="utf8").splitlines()]
    known = {r["url"]:r for r in load_csv(knowledge/"sources.csv")}
    pages, docs = [], []
    origins = {key(r["url"]):" | ".join(r["found_on"]) for r in entries}
    for r in entries:
        if r["type"] == "pdf":
            continue
        u = key(r["url"])
        item = known.get(u,{})
        scope = ("Additional link" if not r["in_sitemap"] else
                 "Blog" if r["section"]=="blogs" else "Main")
        status = ("Indexed" if int(item.get("linked_hybrid",0)) else
                  "Raw only" if int(item.get("raw_records",0)) else "Absent from raw")
        pages.append(dict(scope=scope,status=status,section=r["section"],url=r["url"],
                          points=item.get("points",0),found_on=origins[u]))
    notes = {r["url"]:r for r in reviews}
    for r in load_csv(knowledge/"pdf_coverage.csv"):
        u = r["url"]
        priority,group = tier(u)
        if int(r["linked_hybrid"]):
            priority = "Indexed"
        note = notes.get(u,{})
        if note.get("review")=="Read" and priority!="Indexed":
            priority = "High"
        docs.append(dict(priority=priority,group=group,scope="Step 5A" if int(r["website_pdf"]) else "Additional",
                         url=u,review=note.get("review","Path triage"),topic=note.get("topic",""),
                         metadata=int(r["raw_link"]),points=int(r["points"]),found_on=origins.get(u,"")))
    if not set(notes).issubset({d["url"] for d in docs}):
        raise ValueError("Review outside current PDF set")
    if len([r for r in docs if r["scope"]=="Step 5A"]) != summary["website_pdfs"]:
        raise ValueError("PDF count mismatch")
    return pages,docs


def run(web, knowledge, review_path):
    reviews = load_csv(review_path) if review_path else []
    pages,docs = compare(web,knowledge,reviews)
    out = DEFAULT_ROOT/"06_knowledge_inventory/comparisons"/datetime.now(timezone.utc).strftime("gaps_%Y%m%dT%H%M%S%fZ")
    out.mkdir(parents=True)
    export(out,"page_coverage",pages)
    export(out,"main_gaps",[r for r in pages if r["scope"]=="Main" and r["status"]!="Indexed"])
    export(out,"pdf_triage",docs)
    export(out,"priority_pdfs",[d for d in docs if d["priority"]=="High"])
    export(out,"review",reviews)
    sections = Counter(p["section"] for p in pages if p["scope"]=="Main")
    missing = Counter(p["section"] for p in pages if p["scope"]=="Main" and p["status"]!="Indexed")
    export(out,"section_gaps",[dict(section=k,listed=n,missing=missing[k],indexed=n-missing[k])
                               for k,n in sections.most_common()])
    counts = {scope:Counter(p["status"] for p in pages if p["scope"]==scope)
              for scope in ("Main","Blog","Additional link")}
    tiers = {scope:Counter(d["priority"] for d in docs if d["scope"]==scope)
             for scope in ("Step 5A","Additional")}
    stats = dict(website=web.name,knowledge=knowledge.name,pages=counts,pdf=tiers,
                 review=Counter(r["review"] for r in reviews))
    (out/"summary.json").write_text(json.dumps(stats,indent=2),encoding="utf8")
    html = """<!doctype html><html lang=en><meta charset=utf-8><meta name=viewport content="width=device-width">
    <title>AU Sahayak | Source gaps</title><style>body{max-width:1050px;margin:4% auto;padding:0 4%;color:#381633;font:16px/1.5 system-ui}
    h1{border-top:6px solid #ef6d30;padding-top:20px}h2{margin-top:36px}table{border-collapse:collapse;width:100%}
    td,th{padding:9px;text-align:left;border-bottom:1px solid #e5dce4;vertical-align:top}th{background:#f6f0f6}
    a{color:#702d6e}small{color:#715c6d}td:first-child{min-width:120px}</style>
    <h1>AU Sahayak | Source gaps</h1>"""
    html += f"<small>{escape(web.name)} &middot; {escape(knowledge.name)}</small>"
    for title,data,labels in [("Page coverage",counts,["Indexed","Raw only","Absent from raw"]),
                              ("PDF review queue",tiers,["High","Targeted","Verify","Defer","Indexed"])]:
        html += "<h2>"+title+"</h2><table><tr><th>Inventory</th>"+"".join(f"<th>{key}</th>" for key in labels)+"</tr>"
        for label,row in data.items():
            html += "<tr><td>"+label+"</td>"+"".join(f"<td>{row[k]:,}</td>" for k in labels)+"</tr>"
        html += "</table>"
    html += """<p>Missing URLs can be redirects, aliases or material covered elsewhere. Additional links include assets.
    PDF tiers reflect likely customer relevance from URL paths and selected document reviews. Translations and versions
    can overlap. Review dates, product and audience before use. Defer assumes a retail support scope.</p>
    <a href="main_gaps.csv">Main sitemap gaps</a> · <a href="section_gaps.csv">Sections</a> ·
    <a href="page_coverage.csv">All page links</a> · <a href="priority_pdfs.csv">Priority PDFs</a> ·
    <a href="pdf_triage.csv">All PDFs</a>"""
    if reviews:
        html += "<h2>Document spot checks</h2><table><tr><th>Source</th><th>Question</th><th>Indexed evidence or review notes</th></tr>"
        for r in reviews:
            html += '<tr><td><a href="'+escape(r["url"])+'">'+escape(r["topic"])+'</a><br><small>'+escape(r["review"])+'</small></td>'
            html += "<td>"+escape(r["question"])+"</td><td>"+escape(r["finding"])+"</td></tr>"
        html += "</table><p>Manual and term-based checks of parent text. No chatbot answers scored.</p>"
    (out/"index.html").write_text(html+"</html>",encoding="utf8")
    print(out,json.dumps(stats))


if __name__=="__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("web",type=Path)
    parser.add_argument("knowledge",type=Path)
    parser.add_argument("--reviews",type=Path)
    args = parser.parse_args()
    run(args.web,args.knowledge,args.reviews)
