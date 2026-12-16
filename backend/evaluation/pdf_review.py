"""Create a local manual-review queue. Never treat OCR or a locator as verified."""
import argparse
import hashlib
import json
from pathlib import Path

import pymupdf


def inspect(folder, output):
    def read(kind):
        return [json.loads(line) for line in (folder / (kind + ".jsonl")).read_text(encoding="utf8").splitlines()]

    docs = {d["source_id"]: d for d in read("sources") if d["kind"] == "pdf"}
    files = {hashlib.sha256(f.read_bytes()).hexdigest(): f
             for f in (folder / "snapshots").rglob("*") if f.is_file()}
    result = []
    for row in read("evidence"):
        if row["source_id"] not in docs or not row["locator"].startswith("Visual"):
            continue
        doc = docs[row["source_id"]]
        path = files[doc["sha256"]]
        with pymupdf.open(stream=path.read_bytes(), filetype="pdf") as pdf:
            index = row["page"] - 1
            if not 0 <= index < len(pdf):
                raise ValueError("Page outside document")
            page = pdf[index]
            cells = {key: [list(rect) for rect in page.search_for(row[key])]
                     for key in ("table_row", "table_column", "excerpt") if row.get(key)}
            result.append({**row, "url": doc["url"], "sha256": doc["sha256"],
                           "page_bounds": list(page.rect), "possible_boxes": cells,
                           "has_text": bool(page.get_text().strip()), "review_required": True})
    with output.open("x", encoding="utf8") as stream:
        for row in result:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")
    return len(result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    print(inspect(args.folder, args.output))
