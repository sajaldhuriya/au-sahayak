FROM python:3.11-slim-bookworm@sha256:239247b4474bd06f64928957080b8b3f0e6b889288c1d1c9cbe77ad489628254
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 HF_HUB_OFFLINE=1 OMP_NUM_THREADS=2 HOME=/tmp
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 && rm -rf /var/lib/apt/lists/*
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir --only-binary=:all: -r /tmp/requirements.txt && pip check
COPY *.py /app/voice/
USER 10002:10002
RUN --network=none python -c "from faster_whisper import WhisperModel; from voice import tts"
CMD ["python","-m","uvicorn","voice.server:app","--host","0.0.0.0","--port","8014","--workers","1","--no-proxy-headers","--ws-max-size","65536","--limit-concurrency","12","--no-access-log"]
