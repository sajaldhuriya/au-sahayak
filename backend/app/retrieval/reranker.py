import logging
import re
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

                self.model = TextCrossEncoder(model_name=model_name, threads=4)
            except Exception as exc:
                logger.warning("CrossEncoder unavailable (%s); falling back to RRF scores.", type(exc).__name__)
                self.enabled = False

    def _score(self,query,docs):
        """Avoid padding every short FAQ to the length of the largest table."""
        unique=list(dict.fromkeys(docs))
        ordered=sorted(unique,key=len)
        scores={}
        for start in range(0,len(ordered),5):
            batch=ordered[start:start+5]
            values=list(self.model.rerank(query,batch))
            if len(values)!=len(batch):
                raise ValueError("Cross-encoder returned incomplete scores")
            scores.update(zip(batch,values))
        return [scores[d] for d in docs]

    def rerank(self, query: str, candidates: List[RetrievedChild]) -> List[RetrievedChild]:
        if not candidates:
            return []
        if not self.enabled or self.model is None:
            return sorted(candidates, key=lambda c: c.rrf_score, reverse=True)

        docs = [c.text for c in candidates]
        scores = self._score(query, docs)
        from app.retrieval.query_plan import aspect_query
        focused = aspect_query(query)
        if focused and max(scores, default=0) < 4:
            # Keep the stronger score. Require a literal scope match before a
            # compressed query can lift a hit, especially across channels.
            from app.retrieval.calibration import terms
            attributes = set(re.findall(r"\b(?:whatsapp|netbanking|upi|debit|credit|nri|business|"
                                        r"recurring|tax|inoperative|doorstep)\b", focused))
            eligible = [i for i,c in enumerate(candidates)
                        if attributes and attributes <= terms(c.text + " " + c.base_url)]
            if eligible:
                extra = self._score(focused, [docs[i] for i in eligible])
                for i, score in zip(eligible, extra):
                    scores[i] = max(scores[i], float(score) - 0.35)

        for child, score in zip(candidates, scores):
            # Preserve subtle page-context boost on top of cross-encoder logit
            boost = 0.35 if child.is_page_match else 0.0
            child.rerank_score = float(score) + boost

        return sorted(
            candidates,
            key=lambda c: c.rerank_score if c.rerank_score is not None else c.rrf_score,
            reverse=True,
        )
