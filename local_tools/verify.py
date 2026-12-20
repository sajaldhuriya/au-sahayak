"""Audit the local collection against SQLite, then exercise only local search."""
import json
import math
import sqlite3
import sys
import time
from pathlib import Path

import httpx

root = Path(__file__).resolve().parents[1]
index = root / "data/indexes/v2_cpu"
base = "http://127.0.0.1:6339/collections/au_bank_rag_v3"
api = "http://127.0.0.1:8003"


def rows(path, sql):
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    try:
        return db.execute(sql).fetchall()
    finally:
        db.close()


def audit(client):
    state_sql = "SELECT record_id, point_ids_json FROM ingestion_state"
    state = rows(index / "ingestion_state.db", state_sql)
    expected = {point: rid for rid, ids in state for point in json.loads(ids)}
    parents = dict(rows(index / "parent_chunks.db",
                        "SELECT parent_id,record_id FROM parent_chunks WHERE length(trim(full_text))>0"))
    count = client.post(base + "/points/count", json={"exact": True}).raise_for_status().json()["result"]["count"]
    if not expected or count != len(expected):
        raise RuntimeError(f"SQLite expects {len(expected)} points, Qdrant has {count}")
    got, linked, pdfs = set(), set(), set()
    pdf_chunks = 0
    req = {"limit": 192, "with_vector": True, "with_payload": ["record_id", "parent_id", "url", "text"]}
    while True:
        batch = client.post(base + "/points/scroll", json=req).raise_for_status().json()["result"]
        for p in batch["points"]:
            pid, obj = str(p["id"]), p["payload"]
            parent, record = obj["parent_id"], obj["record_id"]
            if (pid in got or expected.get(pid) != record or parents.get(parent) != record
                    or not obj["text"].strip()):
                raise RuntimeError(f"Invalid reference or text for {pid}")
            dense, sparse = p["vector"]["dense"], p["vector"]["sparse"]
            if (len(dense) != 768 or not any(dense) or not all(map(math.isfinite, dense))
                    or len(sparse["indices"]) != len(sparse["values"])
                    or not all(map(math.isfinite, sparse["values"]))):
                raise RuntimeError(f"Invalid vectors for {pid}")
            got.add(pid)
            linked.add(parent)
            url = obj["url"]
            if ".pdf" in url.lower() or "#page=" in url:
                pdfs.add(url.partition("#")[0])
                pdf_chunks += 1
        req["offset"] = batch.get("next_page_offset")
        if req["offset"] is None:
            break
    if got != expected.keys() or linked != parents.keys():
        raise RuntimeError("Incomplete ID or parent coverage")
    print(f"Verified {len(got)} dense + sparse points, {len(linked)} linked parents, {len(state)} state records.")
    print(f"PDF passages: {pdf_chunks} from {len(pdfs)} distinct source URLs. Other passages: {count-pdf_chunks}.")
    if "--compare" in sys.argv:  # Optional legacy comparison only. Not used at startup.
        reference = root.parent / "au-sahayak/au-sahayak/data/indexes/v2_cpu/ingestion_state.db"
        if reference.exists():
            old = {pid for _, ids in rows(reference, state_sql) for pid in json.loads(ids)}
            print(f"Original ID comparison: {len(got & old)} shared, {len(old-got)} absent, {len(got-old)} new.")


def check_search(client):
    for _ in range(24):
        health = client.get(api + "/health").json()
        if all(health["checks"].values()):
            break
        time.sleep(2)
    print("Backend checks", health["checks"], "chat route", health["llm_route"])
    if (not all(health["checks"].values()) or health["llm_configured"]
            or health["fallback_configured"] or health["llm_route"] != "local"):
        raise RuntimeError("Unexpected service configuration or failed component")
    if "Retrieval inspector" not in client.get(api + "/inspect").raise_for_status().text:
        raise RuntimeError("Inspector unavailable")
    client.get("http://127.0.0.1:5175/").raise_for_status()
    for q in ("How do I get an education loan?", "Can I get a study loan?", "Savings account fees and charges"):
        resp = client.post(api + "/inspect/search", headers={"Origin": api, "X-Local-Search": "1"},
                           json={"question": q}).raise_for_status().json()
        if (not resp["reranker"] or not resp["parents"] or not resp["children"]
                or any(c["score"] is None for c in resp["children"])):
            raise RuntimeError("No reranked results")
        print(q, len(resp["children"]), "children,", len(resp["parents"]), "parents.")
        for p in resp["parents"][:3]:
            print(" ", p["title"][:100], p["url"][:135])


if __name__ == "__main__":
    with httpx.Client(timeout=90, trust_env=False) as client:
        if "--search-only" not in sys.argv:
            audit(client)
        if "--index-only" not in sys.argv:
            check_search(client)
