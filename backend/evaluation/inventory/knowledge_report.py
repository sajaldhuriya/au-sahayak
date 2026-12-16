"""Offline Step 5B report. Reads only the audit exports."""
import csv
import json
from html import escape
from pathlib import Path


def dashboard(folder):
    def rows(name):
        with (folder/name).open(encoding="utf-8-sig", newline="") as f:
            return list(csv.DictReader(f))

    s = json.loads((folder/"summary.json").read_text(encoding="utf8"))
    t = s["totals"]
    pdfs = [r for r in rows("pdf_coverage.csv") if r["website_pdf"] == "1"]
    assert len(pdfs) == s["website_pdfs"]
    for r in pdfs:
        r["status"] = ("Hybrid with parent" if int(r["linked_hybrid"]) else
                       "Point needs review" if int(r["points"]) else
                       "Extracted without point" if int(r["text_parents"]) else
                       "Link only" if any(int(r[k]) for k in ("raw_link","parent_link","vector_metadata_link"))
                       else "No direct evidence")
    pdfs.sort(key=lambda r: (r["status"],r["url"]))
    with (folder/"website_pdf_status.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=["status",*list(pdfs[0])[:-1]])
        writer.writeheader()
        writer.writerows(pdfs)
    page = """<!doctype html><html lang=en><meta charset=utf-8><meta name=viewport content="width=device-width">
<title>AU Sahayak | Knowledge inventory</title>
<style>body{font:16px/1.5 system-ui;max-width:1060px;margin:4% auto;padding:0 4%;color:#361c3f}
h1{border-top:6px solid #f17133;padding-top:24px}h2{margin-top:36px}section{display:flex;gap:12px;flex-wrap:wrap}
article{flex:1;background:#f7f2f8;padding:18px;border-radius:12px;min-width:140px}
b{display:block;font-size:26px}a{color:#712f6c}table{width:100%;border-collapse:collapse}
td,th{text-align:right;padding:6px;border-bottom:1px solid #eee}td:first-child,th:first-child{text-align:left}
meter{width:95%;accent-color:#72275c}small{color:#604562}summary{cursor:pointer}p{max-width:86ch}</style>
<h1>AU Sahayak | Knowledge inventory</h1>"""
    page += f"<small>{escape(s['collection'])} &nbsp; / &nbsp; {s['started'][:19]} UTC</small><section>"
    for title, field in [("Raw web URLs","raw_records_urls"),("Indexed sources","points_urls"),
                         ("SQLite parents","parents"),("Hybrid points with parents","linked_hybrid")]:
        page += f"<article><b>{t[field]:,}</b>{title}</article>"
    page += f"</section><h2>PDF coverage across {len(pdfs):,} discovered links</h2><section>"
    for label in sorted({r["status"] for r in pdfs}):
        n = sum(r["status"] == label for r in pdfs)
        page += f"<article><b>{n:,}</b>{label} ({100*n/len(pdfs):.3f}%)</article>"
    page += """</section><p>Link metadata can point users to a document. Only PDF-sourced text with vectors
and a parent counts as directly searchable here. Some facts may also appear in HTML.
The discovery set covers selected pages. Different URLs may serve identical files.</p>
<a href="website_pdf_status.csv">PDF status by URL</a> &nbsp; <a href="pdf_coverage.csv">All known PDF links</a>"""
    for d in s["pdf_details"]:
        page += f"<p>{escape(d['url'].split('/')[-1])}<br>{d['pages_with_text']} of {d['pages']} pages with text, {d['matching_hashes']} of {d['records']} extracted records matched ingestion hashes.</p>"
    page += """<h2>Knowledge by URL section</h2><table><tr><th>Section</th><th>Raw URLs</th>
<th>Indexed URLs</th><th>Parents</th><th>Points</th><th>Share of points</th></tr>"""
    for r in sorted(rows("sections.csv"),key=lambda v:-int(v["points"])):
        share = 100*int(r["points"])/max(1,t["points"])
        page += "<tr>"+"".join("<td>"+escape(r[k])+"</td>" for k in
                ["section","raw_records_urls","points_urls","parents","points"])
        page += f'<td>{share:.2f}% <meter value="{share}" max="100"></meter></td></tr>'
    page += f"""</table><p>Sections reflect URL paths. Point counts measure storage volume.
Retrieval quality and factual accuracy require separate evaluation.</p>
<h2>Integrity</h2><p>{s['missing_expected_points']} missing expected points,
{s['unexpected_points']} unexpected points, {s['parents_without_points']} parents without points.
Point check failures by type: {escape(str(s['point_check_failures'] or 'none'))}.</p>
<a href="sources.csv">Source records</a> &nbsp; <a href="sections.csv">Sections</a> &nbsp;
<a href="summary.json">Summary</a>"""
    if (folder/"raw_without_points.csv").exists():
        page += ' &nbsp; <a href="raw_without_points.csv">Raw pages without points</a>'
    (folder/"index.html").write_text(page+"</html>",encoding="utf8")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("folder",type=Path)
    dashboard(parser.parse_args().folder)
