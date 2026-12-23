FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    EMG_WORKSPACE_ROOT=/app/workspace \
    EMG_PUBLIC_DEMO_MODE=true \
    EMG_MAX_UPLOAD_BYTES=5242880 \
    EMG_RATE_LIMIT_PER_MIN=30 \
    PORT=7860

WORKDIR /app

RUN adduser --disabled-password --gecos "" appuser \
    && mkdir -p /app/workspace \
    && chown -R appuser:appuser /app

COPY pyproject.toml README.md requirements.txt ./
COPY src ./src

RUN pip install --no-cache-dir -r requirements.txt \
    && pip install --no-cache-dir --no-deps .

USER appuser

EXPOSE 7860

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.getenv(\"PORT\", \"7860\")}/health')" || exit 1

CMD ["sh", "-c", "uvicorn emg_export.api:app --host 0.0.0.0 --port ${PORT:-7860}"]
