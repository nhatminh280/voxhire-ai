FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    GREENTEMIS_REPO_ROOT=/app

WORKDIR /app

# System deps occasionally needed by pypdf / asyncpg wheels.
RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential \
    && rm -rf /var/lib/apt/lists/*

# Build context is the repo ROOT (so configs/ can be bundled). Paths are
# therefore prefixed with backend/. See docker-compose.yml build.context: "."
COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY backend/app ./app
# Bundle non-secret YAML config into the image. In compose it's also volume-
# mounted, but on AgentBase Runtime (no mounts) the baked copy is what's read.
COPY configs ./configs

# Local default 8000; AgentBase Runtime sets PORT=8080 (platform routes to 8080).
EXPOSE 8000
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
