import argparse
import json
import logging
import time
from pathlib import Path

from app.cache.semantic_cache import SemanticCache
from app.config import settings
from app.ingestion.chunker import StructureChunker, audit_coverage
from app.ingestion.delta_detector import DeltaDetector
from app.ingestion.embedder import HybridEmbedder
from app.ingestion.pdf_queue import write
from app.ingestion.qdrant_sync import QdrantSync
from app.schemas import IngestionStats

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)


def _receipt(conn):
    if not conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='cache_publication'"
    ).fetchone():
        return None
    row = conn.execute("SELECT token FROM cache_publication WHERE id=1").fetchone()
    return row[0] if row else None


def _recover_changes(journal, receipt, records, delta):
    """Replay only writes that may have escaped a rolled-back ingestion transaction."""
    if not journal.exists():
        return
    previous = json.loads(journal.read_text(encoding="utf-8"))
    if previous["base_receipt"] != receipt:
        # A later receipt means the preceding transaction committed. Keep cleanup
        # under the writer lock so we cannot remove another worker's journal.
        journal.unlink()
        return

    affected = set(previous["records"])
    scheduled = {record.record_id for record in delta.to_upsert}
    for record in records:
        if record.record_id in affected and record.record_id not in scheduled:
            # The source may have reverted while a partially written version is live.
            delta.to_upsert.append(record)
            delta.unchanged_count -= 1
    removed = affected.difference(record.record_id for record in records)
    delta.deleted_record_ids = sorted(removed.union(delta.deleted_record_ids))
    delta.stale_point_ids = sorted(set(previous["points"]).union(delta.stale_point_ids))


def run_ingestion_pipeline(full_rebuild: bool = False, *, cache_path: Path | None = None,
                           progress=None) -> IngestionStats:
    t_pipeline_start = time.perf_counter()
    timings: dict[str, float] = {}

    detector = DeltaDetector()
    cache_path = cache_path or settings.CACHE_DB_PATH

    t0 = time.perf_counter()
    logger.info("Loading and deduplicating dataset...")
    with detector.write_transaction() as connection:
        from app.observability import span,event
        with span("ingest.extract"):
            total_raw, deduped_records = detector.load_and_dedup(progress=progress) if progress else detector.load_and_dedup()
            event("source.records",count=total_raw,selected=len(deduped_records))
        if not deduped_records:
            raise RuntimeError("Refusing to replace the index with an empty source snapshot")
        delta = detector.detect_changes(
            deduped_records, full_rebuild=full_rebuild, connection=connection
        )
        journal = detector.state_db_path.with_suffix(".publication.json")
        receipt = _receipt(connection)
        _recover_changes(journal, receipt, deduped_records, delta)
        if progress:
            from app.ingestion.refresh import repair_missing
            if not total_raw or not settings.RAW_JSON_PATH.is_file():
                raise RuntimeError("Missing refresh inputs")
            repair_missing(connection, deduped_records, delta, progress)
            progress(stage="Comparing records", unchanged=delta.unchanged_count,
                     changed=len(delta.to_upsert), removed=len(delta.deleted_record_ids))
        timings["load_and_delta_s"] = round(time.perf_counter() - t0, 2)

        logger.info(
            "Delta check: %d deduped | %d unchanged | %d to upsert | %d deleted",
            delta.total_deduped,
            delta.unchanged_count,
            len(delta.to_upsert),
            len(delta.deleted_record_ids),
        )

        t0 = time.perf_counter()
        qdrant = QdrantSync()
        # An unchanged corpus needs no models when the collection already exists.
        collection_exists = qdrant.client.collection_exists(qdrant.collection_name)
        if collection_exists and not delta.to_upsert and not delta.deleted_record_ids:
            # Recover a crash between the ingestion commit and cache activation.
            # A partial (rolled-back) update has no matching commit receipt.
            pending = SemanticCache.pending_refresh(cache_path)
            if pending:
                if pending != receipt:
                    raise RuntimeError("Incomplete index update. Retry the failed ingestion or use --full-rebuild.")
                SemanticCache.finish_refresh(cache_path, pending)
            audit_coverage(deduped_records, settings.PARENT_DB_PATH)
            return IngestionStats(
                total_raw=total_raw,
                total_deduped=delta.total_deduped,
                unchanged_records=delta.unchanged_count,
                processed_records=0,
                dropped_stubs=0,
                deleted_records=0,
                parent_chunks_saved=0,
                child_chunks_upserted=0,
                stale_points_deleted=0,
            )

        if not collection_exists and delta.unchanged_count:
            raise RuntimeError("Qdrant collection is missing. Rebuild the index with --full-rebuild.")

        if progress:
            progress(stage="Preparing changed content")
        chunker = StructureChunker()
        embedder = HybridEmbedder()
        chunker.use_encoder(getattr(embedder, "dense_model", None))
        timings["init_models_and_qdrant_s"] = round(time.perf_counter() - t0, 2)

        t0 = time.perf_counter()
        with span("ingest.chunk",count=len(delta.to_upsert)):
            parents, children, record_point_map, dropped_stubs = chunker.chunk_records(delta.to_upsert)
            event("ingest.chunks",count=len(children),selected=len(parents))
        timings["chunking_s"] = round(time.perf_counter() - t0, 2)
        logger.info(
            "Chunking complete in %.2fs: %d parent chunks | %d child chunks | %d stubs dropped",
            timings["chunking_s"],
            len(parents),
            len(children),
            dropped_stubs,
        )

        t0 = time.perf_counter()
        if progress:
            from app.ingestion.refresh import embed_pending
            with span("ingest.embed",model=settings.DENSE_MODEL_NAME,count=len(children)):
                embedded_chunks = embed_pending(embedder, children, qdrant, progress)
            progress(stage="Updating index")
        else:
            embedded_chunks = embedder.embed_chunks(children, batch_size=16)
        timings["embedding_s"] = round(time.perf_counter() - t0, 2)

        t0 = time.perf_counter()
        # Preparation failures leave the previous index and cache untouched.
        # After this boundary Qdrant and SQLite can be temporarily inconsistent.
        # Leave the cache disabled on any error until a successful retry.
        # Parent and vector writes commit independently. Persist their complete
        # write set first, including earlier attempts that still need cleanup.
        records_to_clear = [r.record_id for r in delta.to_upsert] + delta.deleted_record_ids
        replacement_ids = {child.point_id for child in children}
        write(journal, {
            "base_receipt": receipt,
            "records": records_to_clear,
            "points": sorted(replacement_ids.union(delta.stale_point_ids)),
        })
        pending = SemanticCache.begin_refresh(cache_path)
        qdrant.ensure_collection(dense_dim=embedder.dense_dim)
        with span("tool.qdrant_upsert",count=len(embedded_chunks)):
            upserted_points = qdrant.upsert_chunks(embedded_chunks)
        timings["qdrant_upsert_s"] = round(time.perf_counter() - t0, 2)

        # Replacement points can reuse their deterministic IDs.
        obsolete_ids = [point_id for point_id in delta.stale_point_ids if point_id not in replacement_ids]
        t0 = time.perf_counter()
        deleted_points = qdrant.delete_points(obsolete_ids)
        timings["qdrant_delete_s"] = round(time.perf_counter() - t0, 2)

        t0 = time.perf_counter()
        chunker.sync_parent_db(parents, records_to_clear)
        detector.mark_committed(record_point_map, delta.deleted_record_ids, connection=connection)
        connection.execute("CREATE TABLE IF NOT EXISTS cache_publication "
                           "(id INTEGER PRIMARY KEY, token TEXT NOT NULL)")
        connection.execute("INSERT OR REPLACE INTO cache_publication VALUES (1, ?)", (pending,))
    SemanticCache.finish_refresh(cache_path, pending)
    audit_coverage(deduped_records, chunker.parent_db_path)
    timings["sqlite_commit_s"] = round(time.perf_counter() - t0, 2)

    timings["total_wall_s"] = round(time.perf_counter() - t_pipeline_start, 2)
    timings["total_wall_min"] = round(timings["total_wall_s"] / 60.0, 2)

    stats = IngestionStats(
        total_raw=total_raw,
        total_deduped=delta.total_deduped,
        unchanged_records=delta.unchanged_count,
        processed_records=len(delta.to_upsert),
        dropped_stubs=dropped_stubs,
        deleted_records=len(delta.deleted_record_ids),
        parent_chunks_saved=len(parents),
        child_chunks_upserted=upserted_points,
        stale_points_deleted=deleted_points,
    )
    logger.info("Stage timings: %s", json.dumps(timings))
    logger.info("Ingestion finished: %s", stats.model_dump_json())
    return stats


def main() -> None:
    parser = argparse.ArgumentParser(description="Run AU Bank RAG incremental ingestion pipeline.")
    parser.add_argument("--full-rebuild", action="store_true", help="Re-chunk and re-index all records.")
    args = parser.parse_args()
    run_ingestion_pipeline(full_rebuild=args.full_rebuild)


if __name__ == "__main__":
    main()
