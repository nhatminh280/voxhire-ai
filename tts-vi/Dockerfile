FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

# ffmpeg transcodes gTTS's mp3 into the 24 kHz mono audio LiveKit expects.
RUN apt-get -o Acquire::Retries=5 update \
    && apt-get -o Acquire::Retries=5 install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
# Slow or flaky networks (the home server's Wi-Fi): pip keeps what it downloaded in a BuildKit cache mount, so a
# retried build resumes instead of starting over (the cache is not part of the image); 120 s timeout, 10 retries.
RUN --mount=type=cache,target=/root/.cache/pip env -u PIP_NO_CACHE_DIR pip install --timeout 120 --retries 10 -r requirements.txt
COPY app.py audio.py ./

# 8881 is the port configs/ai-services.yml already expects for tts_vi_base_url.
# PORT stays overridable like the other services.
EXPOSE 8881
CMD ["sh", "-c", "uvicorn app:app --host 0.0.0.0 --port ${PORT:-8881}"]
