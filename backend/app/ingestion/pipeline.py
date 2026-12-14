import argparse
import json
import logging
import time

from app.ingestion.chunker import StructureChunker
from app.ingestion.delta_detector import DeltaDetector
from app.ingestion.embedder import HybridEmbedder
from app.ingestion.qdrant_sync import QdrantSync
from app.schemas import IngestionStats

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)


def run_ingestion_pipeline(full_rebuild: bool = False) -> IngestionStats:
    t_pipeline_start = time.perf_counter()
    timings: dict[str, float] = {}

    detector = DeltaDetector()

    t0 = time.perf_counter()
    logger.info("Loading and deduplicating dataset...")
    with detector.write_transaction() as connection:
        total_raw, deduped_records = detector.load_and_dedup()
        delta = detector.detect_changes(
            deduped_records, full_rebuild=full_rebuild, connection=connection
        )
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

        chunker = StructureChunker()
        embedder = HybridEmbedder()
        qdrant.ensure_collection(dense_dim=embedder.dense_dim)
        timings["init_models_and_qdrant_s"] = round(time.perf_counter() - t0, 2)

        t0 = time.perf_counter()
        parents, children, record_point_map, dropped_stubs = chunker.chunk_records(delta.to_upsert)
        timings["chunking_s"] = round(time.perf_counter() - t0, 2)
        logger.info(
            "Chunking complete in %.2fs: %d parent chunks | %d child chunks | %d stubs dropped",
            timings["chunking_s"],
            len(parents),
            len(children),
            dropped_stubs,
        )

        t0 = time.perf_counter()
        embedded_chunks = embedder.embed_chunks(children, batch_size=16)
        timings["embedding_s"] = round(time.perf_counter() - t0, 2)

        t0 = time.perf_counter()
        upserted_points = qdrant.upsert_chunks(embedded_chunks)
        timings["qdrant_upsert_s"] = round(time.perf_counter() - t0, 2)

        # Replacement points can reuse their deterministic IDs.
        replacement_ids = {child.point_id for child in children}
        obsolete_ids = [point_id for point_id in delta.stale_point_ids if point_id not in replacement_ids]
        t0 = time.perf_counter()
        deleted_points = qdrant.delete_points(obsolete_ids)
        timings["qdrant_delete_s"] = round(time.perf_counter() - t0, 2)

        t0 = time.perf_counter()
        records_to_clear = [r.record_id for r in delta.to_upsert] + delta.deleted_record_ids
        chunker.sync_parent_db(parents, records_to_clear)
        detector.mark_committed(record_point_map, delta.deleted_record_ids, connection=connection)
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
