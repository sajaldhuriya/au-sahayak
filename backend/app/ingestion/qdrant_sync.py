from typing import List
from qdrant_client import QdrantClient, models

from app.config import settings
from app.schemas import EmbeddedChunk


class QdrantSync:
    def __init__(
        self,
        url: str = settings.QDRANT_URL,
        api_key: str | None = settings.QDRANT_API_KEY,
        collection_name: str = settings.QDRANT_COLLECTION,
    ):
        self.client = QdrantClient(url=url, api_key=api_key)
        self.collection_name = collection_name

    def ensure_collection(self, dense_dim: int) -> None:
        if not self.client.collection_exists(self.collection_name):
            self.client.create_collection(
                collection_name=self.collection_name,
                vectors_config={
                    "dense": models.VectorParams(
                        size=dense_dim,
                        distance=models.Distance.COSINE,
                    )
                },
                sparse_vectors_config={
                    "sparse": models.SparseVectorParams(
                        modifier=models.Modifier.IDF,
                    )
                },
            )
            # Payload indexes for fast page-aware & category filtering
            for field in ("base_url", "url", "category", "record_id", "parent_id"):
                self.client.create_payload_index(
                    collection_name=self.collection_name,
                    field_name=field,
                    field_schema=models.PayloadSchemaType.KEYWORD,
                )

    def delete_points(self, point_ids: List[str]) -> int:
        if not point_ids:
            return 0
        self.client.delete(
            collection_name=self.collection_name,
            points_selector=models.PointIdsList(points=point_ids),
            wait=True,
        )
        return len(point_ids)

    def upsert_chunks(self, embedded_chunks: List[EmbeddedChunk], batch_size: int = settings.UPSERT_BATCH_SIZE) -> int:
        if not embedded_chunks:
            return 0

        for i in range(0, len(embedded_chunks), batch_size):
            batch = embedded_chunks[i : i + batch_size]
            points = [
                models.PointStruct(
                    id=item.chunk.point_id,
                    vector={
                        "dense": item.dense_vector,
                        "sparse": models.SparseVector(
                            indices=item.sparse_indices,
                            values=item.sparse_values,
                        ),
                    },
                    payload={
                        "text": item.chunk.text,
                        "parent_id": item.chunk.parent_id,
                        "record_id": item.chunk.record_id,
                        "chunk_index": item.chunk.chunk_index,
                        "url": item.chunk.url,
                        "base_url": item.chunk.base_url,
                        "category": item.chunk.category,
                        "sub_topic": item.chunk.sub_topic,
                        "title": item.chunk.title,
                        "documents": item.chunk.documents,
                        "content_hash": item.chunk.content_hash,
                        "lastmod": item.chunk.lastmod,
                    },
                )
                for item in batch
            ]
            self.client.upsert(
                collection_name=self.collection_name,
                points=points,
                wait=True,
            )

        return len(embedded_chunks)