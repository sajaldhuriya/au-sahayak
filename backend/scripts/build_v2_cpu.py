"""Build the isolated CPU index. Re-run after interruption to resume matching points."""
import hashlib
import json
import logging
import os
from pathlib import Path
import shutil
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
OUT = ROOT / "data/indexes/v2_cpu"
BASE = OUT / "build_inputs"
RAW = OUT / "raw"
URL = "http://127.0.0.1:6339"
NAME = "au_bank_rag_v3"
os.environ.update(HF_HUB_OFFLINE="1", QDRANT_URL=URL, QDRANT_COLLECTION=NAME,
                  QDRANT_API_KEY="", RAW_JSON_PATH=str(RAW / "au_bank_rag_clean.json"),
                  STATE_DB_PATH=str(OUT / "ingestion_state.db"),
                  PARENT_DB_PATH=str(OUT / "parent_chunks.db"),
                  CACHE_DB_PATH=str(OUT / "semantic_cache.db"))

from app.config import settings
from app.ingestion.chunker import StructureChunker, audit_coverage
from app.ingestion.delta_detector import DeltaDetector
from app.ingestion.embedder import HybridEmbedder
from app.ingestion.qdrant_sync import QdrantSync
from app.ingestion.pdf_queue import official_pdf

started = time.monotonic()
progress = {"pid": os.getpid(), "url": URL, "collection": NAME}


def report(stage, **values):
    progress.update(stage=stage, elapsed_seconds=round(time.monotonic() - started), **values)
    tmp = OUT / "progress.tmp"
    tmp.write_text(json.dumps(progress, indent=2), encoding="utf8")
    tmp.replace(OUT / "progress.json")
    print(time.strftime("%Y-%m-%d %H:%M:%S"), stage, values, flush=True)


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run():
    logging.getLogger("httpx").setLevel(logging.WARNING)
    require(settings.QDRANT_URL == URL and settings.QDRANT_COLLECTION == NAME and
            all(p.parent == OUT for p in (settings.STATE_DB_PATH, settings.PARENT_DB_PATH,
                                         settings.CACHE_DB_PATH)), "Unexpected target")
    sync = QdrantSync()
    db = sync.client
    exists = db.collection_exists(NAME)
    fingerprint = OUT / "fingerprint.txt"
    require(not exists or fingerprint.is_file(), "Target collection is not owned by this build")
    report("checking_inputs")
    docs = json.loads((BASE / "eligible.json").read_text(encoding="utf8"))
    approved = {d["url"]: d for d in docs}
    require(len(docs) == len(approved) == len({d["sha256"] for d in docs}) == 314, "Unexpected PDF manifest")
    # Reproduce the original build from immutable inputs, never from the live crawl.
    baseline = BASE
    checksums = json.loads((baseline / "checksums.json").read_text(encoding="utf8"))
    sources = {}
    for name in ("au_bank_rag_clean.json", "au_sitemap_complete.json"):
        key = f"knowledge/raw/{name}"
        src = baseline / name
        require(digest(src) == checksums[key], f"Archived source mismatch: {name}")
        target = RAW / name
        require(not target.exists() or digest(target) == checksums[key],
                "V2 sources changed. Use dashboard refresh instead of the historical builder.")
        sources[target] = src
    selection = RAW / "pdf_selection.json"
    require(not selection.exists() or json.loads(selection.read_text(encoding="utf8")) == approved,
            "V2 PDF selection changed. Refusing to overwrite the active snapshot.")
    folder = RAW / "pdf_cache/discovered"
    folder.mkdir(parents=True, exist_ok=True)
    for d in docs:
        require(d["status"] == "ready" and official_pdf(d["url"]), "Unapproved PDF")
        name = d["sha256"] + ".pdf"
        src = BASE / "snapshots" / name
        require(src.parent == BASE / "snapshots" and digest(src) == d["sha256"], "PDF hash mismatch")
        shutil.copyfile(src, folder / name)
    for target, src in sources.items():
        if not target.exists():
            shutil.copyfile(src, target)
    selection.write_text(json.dumps(approved), encoding="utf8")
    report("extracting", pdfs=len(docs), html_sha256=digest(settings.RAW_JSON_PATH))
    detector = DeltaDetector()
    count, records = detector.load_and_dedup()
    chunker = StructureChunker()
    model = HybridEmbedder(threads=4)
    chunker.use_encoder(model.dense_model)
    parents, children, mapping, stubs = chunker.chunk_records(records)
    expected = {c.point_id: c for c in children}
    require(len(expected) == len(children) > 0, "Duplicate or empty chunk set")
    require(set(approved) <= {c.base_url for c in children}, "Missing PDF after chunking")
    require({p.parent_id for p in parents} == {c.parent_id for c in children}, "Parent mismatch")
    signature = hashlib.sha256(json.dumps([settings.DENSE_MODEL_NAME, settings.SPARSE_MODEL_NAME,
        sorted((k, v.content_hash) for k, v in expected.items())]).encode()).hexdigest()
    if fingerprint.exists():
        require(fingerprint.read_text() == signature, "Inputs have changed since the first run")
    else:
        fingerprint.write_text(signature)
    sync.ensure_collection(model.dense_dim)
    def inspect(verify):
        offset = None
        ids = set()
        empty_sparse = 0
        while True:
            pts, offset = db.scroll(NAME, limit=128, offset=offset, with_vectors=verify,
                                    with_payload=["content_hash", "parent_id", "text", "base_url"])
            for pt in pts:
                key = str(pt.id)
                c = expected[key]
                require(pt.payload == dict(content_hash=c.content_hash, parent_id=c.parent_id,
                        text=c.text, base_url=c.base_url), "Stored payload mismatch")
                if verify:
                    vec = pt.vector["dense"]
                    require(len(vec) == model.dense_dim and .98 < sum(x*x for x in vec) < 1.02,
                            "Invalid dense vector")
                    if not pt.vector["sparse"].indices:
                        empty_sparse += 1
                ids.add(key)
            if offset is None:
                return ids, empty_sparse
    done, _ = inspect(False)
    todo = sorted((c for k, c in expected.items() if k not in done), key=lambda c: len(c.text))
    report("embedding", raw=count, unique=len(records), dropped=stubs, parents=len(parents),
           total=len(children), completed=len(done), dimension=model.dense_dim)
    for i in range(0, len(todo), 64):
        batch = todo[i:i+64]
        embedded = model.embed_chunks(batch, batch_size=16)
        require(len(embedded) == len(batch), "Incomplete embeddings")
        sync.upsert_chunks(embedded)
        report("embedding", completed=len(done)+i+len(batch))
    report("verifying")
    ids, empty = inspect(True)
    require(ids == expected.keys(), "Incomplete collection")
    chunker.sync_parent_db(parents, list(mapping))
    audit_coverage(records, chunker.parent_db_path)
    with detector.write_transaction() as conn:
        detector.mark_committed(mapping, [], connection=conn)
    report("verified", empty_sparse=empty, pdf_points=sum(c.base_url in approved for c in children),
           html_points=sum(c.base_url not in approved for c in children))


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    try:
        run()
    except Exception as exc:
        report("failed", error=type(exc).__name__)
        raise
