"""Read the frozen manifests and emit auditable set differences."""
import json
from collections import Counter
from pathlib import Path

def audit(root):
    def load(rel):
        return json.loads((root / rel).read_text(encoding="utf8"))
    def urls(rel):
        return {x["url"] for x in load(rel)}
    sitemap = urls("raw/au_sitemap_complete.json")
    raw = urls("raw/au_bank_rag_clean.json") & sitemap
    built = urls("build_inputs/au_bank_rag_clean.json") & sitemap
    selected = {x["sha256"] for x in load("build_inputs/eligible.json")}
    cached = {x.stem for x in (root/"raw/pdf_cache").rglob("*.pdf")}
    manifest = {x.get("sha256"):x for x in load("raw/pdf_selection.json").values()}
    return dict(unmatched={u: "excluded_blog" if "/blogs/" in u else "no_saved_text_unknown"
                           for u in sorted(sitemap-raw)},
                omitted={u:"absent_from_frozen_build" for u in sorted(raw-built)},
                excluded={h:dict(url=manifest.get(h,{}).get("url"),
                                 reason=manifest.get(h,{}).get("status","unknown"))
                          for h in sorted(cached-selected)})

if __name__ == "__main__":
    import sys
    result = audit(Path("data/indexes/v2_cpu"))
    for group, rows in result.items():
        print(group,len(rows),Counter(v["reason"] if isinstance(v,dict) else v for v in rows.values()))
    if len(sys.argv)>1:
        Path(sys.argv[1]).write_text(json.dumps(result,indent=2),encoding="utf8")
