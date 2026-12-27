FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HF_HOME=/app/.cache/huggingface \
    HOST=0.0.0.0 \
    PORT=8765 \
    OLLAMA_HOST=http://host.docker.internal:11434

RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    fontconfig \
    libass9 \
    curl \
    ca-certificates \
  && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Pre-cache Whisper tiny & small int8 models so first stream upload starts immediately
RUN python -c 'from faster_whisper import WhisperModel; WhisperModel("tiny", device="cpu", compute_type="int8"); WhisperModel("small", device="cpu", compute_type="int8")'

COPY assets ./assets
COPY clipper ./clipper
COPY web ./web
COPY pyproject.toml README.md run_studio.sh ./

RUN fc-cache -fv /app/assets/fonts || true \
  && mkdir -p /app/output /app/uploads /app/samples /app/secrets /app/browser_profile

EXPOSE 8765

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD curl -fsS http://127.0.0.1:8765/api/health || exit 1

CMD ["python", "-m", "uvicorn", "web.server:app", "--host", "0.0.0.0", "--port", "8765", "--proxy-headers", "--forwarded-allow-ips", "*"]
