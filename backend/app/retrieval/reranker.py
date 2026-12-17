import logging
from typing import List
from app.config import settings
from app.schemas import RetrievedChild

logger = logging.getLogger(__name__)


class CrossEncoderReranker:
    def __init__(
        self,
        model_name: str = settings.RERANKER_MODEL_NAME,
        enabled: bool = settings.ENABLE_RERANKER,
    ):
        self.enabled = enabled
        self.model = None
        if self.enabled:
            try:
                from fastembed.rerank.cross_encoder import TextCrossEncoder

                self.model = TextCrossEncoder(model_name=model_name)
            except Exception as exc:
                logger.warning("CrossEncoder unavailable (%s); falling back to RRF scores.", type(exc).__name__)
                self.enabled = False

    def rerank(self, query: str, candidates: List[RetrievedChild]) -> List[RetrievedChild]:
        if not candidates:
            return []
        if not self.enabled or self.model is None:
            return sorted(candidates, key=lambda c: c.rrf_score, reverse=True)

        docs = [c.text for c in candidates]
        scores = list(self.model.rerank(query, docs))

        for child, score in zip(candidates, scores):
            # Preserve subtle page-context boost on top of cross-encoder logit
            boost = 0.35 if child.is_page_match else 0.0
            child.rerank_score = float(score) + boost

        return sorted(
            candidates,
            key=lambda c: c.rerank_score if c.rerank_score is not None else c.rrf_score,
            reverse=True,
        )