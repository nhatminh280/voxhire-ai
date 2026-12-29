FROM python:3.12-slim-bookworm

# Toolchains: Node 18, OpenJDK 17 (bookworm's default-jdk), g++ 12.
# tini reaps orphaned/killed sandbox processes so zombies never pile up
# against the runner user's RLIMIT_NPROC budget.
RUN apt-get -o Acquire::Retries=5 update \
 && apt-get -o Acquire::Retries=5 install -y --no-install-recommends nodejs default-jdk-headless g++ tini \
 && rm -rf /var/lib/apt/lists/* \
 && pip install --no-cache-dir --timeout 120 --retries 10 fastapi==0.115.6 "uvicorn==0.34.0" \
 && groupadd --system runner \
 && useradd --system --gid runner --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin runner \
 && mkdir -p /tmp/runs && chmod 711 /tmp/runs

WORKDIR /app
COPY app.py languages.py ./

# The service runs as root only so it can setuid() each child to `runner`.
EXPOSE 8080
HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=4).status == 200 else 1)"

ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8080", "--workers", "1"]
