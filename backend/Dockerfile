# Supported Python 3.13 slim Linux base image with Tesseract OCR & FFmpeg
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app:/app/code

WORKDIR /app

# Install Linux OCR (tesseract-ocr) and video decoding (ffmpeg) runtime binaries
RUN apt-get update && apt-get install -y --no-install-recommends \
    tesseract-ocr \
    ffmpeg \
    && rm -rf /var/lib/apt/lists/*

COPY backend/requirements.txt /app/backend/requirements.txt
RUN pip install --no-cache-dir -r /app/backend/requirements.txt

RUN groupadd --gid 10001 appgroup && useradd --uid 10001 --gid appgroup --create-home appuser

COPY code /app/code
COPY backend /app/backend
COPY dataset /app/dataset

RUN mkdir -p /app/backend/data \
    && chown -R appuser:appgroup /app/backend /app/code \
    && chmod 700 /app/backend/data \
    && chmod -R a-w /app/dataset

USER appuser

EXPOSE 8000
STOPSIGNAL SIGTERM

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)" || exit 1

CMD ["uvicorn", "backend.app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips=127.0.0.1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16"]
