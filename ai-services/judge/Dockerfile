# syntax=docker/dockerfile:1
#
# Ảnh judge. Build context = ai-services/judge (chạy qua scripts/build.sh, không `docker build` tay).
#   target runtime  : python + node + jail  → judge-runner (uid 10001) và judge-api (uid 10002)
#   target pipeline : runtime + g++ + JDK 17 + pytest → chỉ cho dây chuyền kiểm định và test sandbox
#
# Bản ghim (đổi thì ghi lại ở đây):
#   python:3.12.7-slim-bookworm   Debian 12, glibc 2.36, libseccomp 2.5.4
#   node:22.11.0-bookworm-slim    chỉ lấy binary /usr/local/bin/node
ARG PYTHON_IMAGE=python:3.12.7-slim-bookworm
ARG NODE_IMAGE=node:22.11.0-bookworm-slim

FROM ${NODE_IMAGE} AS node

# ---- build jail (cần libseccomp-dev; không đưa vào ảnh cuối) -------------------------------------------------------------
FROM ${PYTHON_IMAGE} AS jailbuild
RUN apt-get update \
 && apt-get install -y --no-install-recommends gcc libc6-dev libseccomp-dev \
 && rm -rf /var/lib/apt/lists/*
COPY jail/jail.c /src/jail.c
RUN mkdir /out && gcc -O2 -Wall -Wextra -Werror -o /out/jail /src/jail.c -lseccomp

# ---- runtime ---------------------------------------------------------------------------------------------------------------
FROM ${PYTHON_IMAGE} AS runtime
ARG JUDGE_BUILD_ID=dev
ENV JUDGE_BUILD_ID=${JUDGE_BUILD_ID} \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1
RUN apt-get update \
 && apt-get install -y --no-install-recommends libseccomp2 \
 && rm -rf /var/lib/apt/lists/* \
 && groupadd --gid 10000 judge \
 && useradd --uid 10001 --gid 10000 --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin runner \
 && useradd --uid 10002 --gid 10000 --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin api \
 && mkdir -p /run/judge /work /opt/judge/bin /app \
 && chown 10001:10000 /run/judge && chmod 0770 /run/judge \
 && chown 10001:10000 /work && chmod 0750 /work
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=jailbuild /out/jail /opt/judge/bin/jail
COPY requirements.txt /tmp/requirements.txt
# API (Task 4) cần các gói này; harness chạy `-I -S` nên không bao giờ thấy chúng.
RUN pip install -r /tmp/requirements.txt && rm /tmp/requirements.txt
COPY <<'PY' /opt/judge/write_build.py
import json, os, subprocess, sys


def version(*cmd):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        return (r.stdout + r.stderr).strip().splitlines()[0]
    except Exception:
        return None


info = {
    "build_id": os.environ["JUDGE_BUILD_ID"],
    "python": sys.version.split()[0],
    "node": version("node", "--version"),
    "gcc": version("g++", "--version"),
    "java": version("java", "-version"),
}
with open("/opt/judge/BUILD.json", "w") as f:
    json.dump(info, f)
PY
COPY . /app/judge
RUN chmod -R a+rX /app/judge /opt/judge && chmod 0755 /opt/judge/bin/jail && python3 /opt/judge/write_build.py
WORKDIR /app
USER 10001:10000

# ---- pipeline: thêm trình biên dịch và test ---------------------------------------------------------------------------
FROM runtime AS pipeline
USER root
RUN apt-get update \
 && apt-get install -y --no-install-recommends g++ openjdk-17-jdk-headless \
 && rm -rf /var/lib/apt/lists/* \
 && pip install pytest==8.3.5 \
 && python3 /opt/judge/write_build.py
USER 10001:10000
