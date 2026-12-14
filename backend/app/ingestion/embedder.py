import logging
import os
import time
from functools import cached_property
from typing import List
from fastembed import SparseTextEmbedding, TextEmbedding

from app.config import settings
from app.schemas import ChildChunk, EmbeddedChunk

logger = logging.getLogger(__name__)


class HybridEmbedder:
    def __init__(
        self,
        dense_model_name: str = settings.DENSE_MODEL_NAME,
        sparse_model_name: str = settings.SPARSE_MODEL_NAME,
        threads: int | None = None,
        *,
        dense_model: TextEmbedding | None = None,
        sparse_model: SparseTextEmbedding | None = None,
    ):
        cpu_threads = threads or min(4, max(1, (os.cpu_count() or 4) // 2))
        self.dense_model = (
            dense_model if dense_model is not None
            else TextEmbedding(model_name=dense_model_name, threads=cpu_threads)
        )
        self.sparse_model = (
            sparse_model if sparse_model is not None
            else SparseTextEmbedding(model_name=sparse_model_name, threads=cpu_threads)
        )

    @cached_property
    def dense_dim(self) -> int:
        return len(next(self.dense_model.embed(["dimension probe"])))

    def embed_chunks(self, chunks: List[ChildChunk], batch_size: int = 16) -> List[EmbeddedChunk]:
        if not chunks:
            return []

        total = len(chunks)
        total_batches = (total + batch_size - 1) // batch_size
        embedded: List[EmbeddedChunk] = []
        t0 = time.perf_counter()

        for batch_idx, i in enumerate(range(0, total, batch_size), start=1):
            b_start = time.perf_counter()
            batch = chunks[i : i + batch_size]
            texts = [c.text for c in batch]

            dense_vectors = list(self.dense_model.embed(texts, batch_size=batch_size))
            sparse_vectors = list(self.sparse_model.embed(texts, batch_size=batch_size))

            for chunk, d_vec, s_vec in zip(batch, dense_vectors, sparse_vectors):
                embedded.append(
                    EmbeddedChunk(
                        chunk=chunk,
                        dense_vector=d_vec.tolist(),
                        sparse_indices=s_vec.indices.tolist(),
                        sparse_values=s_vec.values.tolist(),
                    )
                )

            done = len(embedded)
            if batch_idx == 1 or batch_idx % 5 == 0 or done == total:
                now = time.perf_counter()
                elapsed = now - t0
                batch_sec = now - b_start
                speed = done / elapsed if elapsed > 0 else 0.0
                eta_min = ((total - done) / speed / 60.0) if speed > 0 else 0.0
                logger.info(
                    "Batch %d/%d | Chunks: %d/%d (%.1f%%) | Batch: %.2fs | Speed: %.2f chunks/s | Elapsed: %.1fs | ETA: %.1f min",
                    batch_idx,
                    total_batches,
                    done,
                    total,
                    (done / total) * 100,
                    batch_sec,
                    speed,
                    elapsed,
                    eta_min,
                )

        return embedded