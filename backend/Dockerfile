FROM python:3.12-slim-bookworm
RUN apt-get -o Acquire::Retries=5 update && apt-get -o Acquire::Retries=5 install -y --no-install-recommends ffmpeg tzdata && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY backend/requirements.txt .
# Slow or flaky networks (the home server's Wi-Fi): pip keeps what it downloaded in a BuildKit cache mount, so a
# retried build resumes instead of starting over (the cache is not part of the image); 120 s timeout, 10 retries.
RUN --mount=type=cache,target=/root/.cache/pip env -u PIP_NO_CACHE_DIR pip install --timeout 120 --retries 10 -r requirements.txt
COPY backend/app ./app
COPY backend/scripts ./scripts
COPY data/bank ./data/bank
COPY backend/entrypoint.sh /entrypoint.sh
RUN useradd --create-home --uid 1000 app
EXPOSE 8000
ENTRYPOINT ["/entrypoint.sh"]
# ONE process: orchestrator.phase_guard and the server-check / post-session jobs are in-process (never set WEB_CONCURRENCY)
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--proxy-headers", "--forwarded-allow-ips=*"]
