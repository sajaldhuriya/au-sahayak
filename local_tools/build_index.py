"""Build or resume the local V3 index using the supplied pipeline and local files."""
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
os.chdir(ROOT / "backend")
for key in ("GROQ_API_KEY", "DEEPSEEK_API_KEY", "LANGSMITH_API_KEY", "LANGCHAIN_API_KEY"):
    os.environ[key] = ""
os.environ.update(HF_HUB_OFFLINE="1", AU_TRACE_EXPORT="langfuse", AU_TRACE_MODE="development", LANGSMITH_TRACING="false",
                  LANGCHAIN_TRACING_V2="false", FASTEMBED_CACHE_PATH=str(ROOT / "data/models"))

from app.config import settings
from app.ingestion.chunker import StructureChunker
from app.ingestion.pipeline import run_ingestion_pipeline
from app.ingestion.qdrant_sync import QdrantSync

start = time.monotonic()
total = 0


def progress(**event):
    global total
    if event.get("stage") == "Embedding changes":
        total = event["total"]
    if "stage" in event or "generated" in event or "extract_done" in event:
        print(f"{time.monotonic()-start:.1f}s", event, f"of {total}" if total else "", flush=True)


if __name__ == "__main__":
    if (str(settings.QDRANT_URL).rstrip("/") != "http://127.0.0.1:6339"
            or settings.QDRANT_COLLECTION != "au_bank_rag_v3"
            or not all(p.resolve().is_relative_to(ROOT / "data" / "indexes" / "v2_cpu")
                       for p in (settings.STATE_DB_PATH, settings.PARENT_DB_PATH))):
        raise RuntimeError("Expected the isolated local V3 configuration.")
    StructureChunker()
    db = QdrantSync()
    db.ensure_collection(dense_dim=768)
    from uuid import uuid4
    from app.observability import turn_trace
    from app.langfuse_export import flush, config
    if config()[0]!="http://127.0.0.1:3000":
        raise RuntimeError("Expected local V3 Langfuse")
    try:
        with turn_trace(uuid4().hex,operation="AU local indexing"):
            stats = run_ingestion_pipeline(full_rebuild=False, progress=progress)
    finally:
        flush()
    print("Finished", stats.model_dump_json(), flush=True)
