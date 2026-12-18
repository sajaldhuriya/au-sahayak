FROM python:3.13-slim-bookworm@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3 AS python-deps
COPY backend/requirements.lock /tmp/requirements.lock
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install --disable-pip-version-check -r /tmp/requirements.lock && pip check

FROM python:3.13-slim-bookworm@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3 AS runtime
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates fonts-liberation fonts-lohit-deva \
    libgomp1 tesseract-ocr-eng tini && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 au \
    && install -d -o au -g au /app/data /app/data/sqlite /app/data/indexes /app/data/indexes/v2_cpu /app/data/indexes/v2_cpu/raw /opt/models
COPY --from=python-deps /usr/local /usr/local
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/app/backend:/app \
    FASTEMBED_CACHE_PATH=/opt/models/fastembed HF_HOME=/opt/models/huggingface \
    TESSDATA_PREFIX=/usr/share/tesseract-ocr/5/tessdata HF_HUB_DISABLE_TELEMETRY=1
WORKDIR /app/backend
USER au
COPY backend/app/config.py app/config.py
RUN python - <<'PY'
from app.config import settings
from fastembed import TextEmbedding, SparseTextEmbedding
from fastembed.rerank.cross_encoder import TextCrossEncoder
for cls, name in [(TextEmbedding, settings.DENSE_MODEL_NAME),
                  (SparseTextEmbedding, settings.SPARSE_MODEL_NAME),
                  (TextCrossEncoder, settings.RERANKER_MODEL_NAME)]:
    print("Preparing", name)
    cls(model_name=name, threads=1)
PY
ENV HF_HUB_OFFLINE=1
COPY backend/app/ app/
COPY admin_scraper/__init__.py admin_scraper/fast_au_scraper.py admin_scraper/browser_pdf.py admin_scraper/pdf_discovery.py /app/admin_scraper/
RUN --network=none python -c "import app.main, nodriver, bs4, markdownify, pymupdf" \
    && test -s "$TESSDATA_PREFIX/eng.traineddata"
ENV AU_ENV=production
EXPOSE 8000
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
