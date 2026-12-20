FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    HF_HOME=/root/.cache/huggingface \
    VOXHIRE_REPO_ROOT=/app

WORKDIR /app

# System deps occasionally needed when building wheels (agent-framework, etc.). libgl1 + libglib: mediapipe imports cv2
# (opencv-contrib-python, not the headless build), which links them; python:3.12-slim has neither. The glib package is
# libglib2.0-0t64 on Debian trixie (the current base) and libglib2.0-0 on bookworm and older, so try the new name first.
# libegl1 + libgles2: mediapipe's tasks library (libmediapipe.so, every vision task) needs libEGL.so.1 and libGLESv2.so.2,
# which the wheel does not bundle and libgl1 does not pull in; without them the vision models never load.
RUN apt-get -o Acquire::Retries=5 update \
    && apt-get -o Acquire::Retries=5 install -y --no-install-recommends build-essential libgl1 libegl1 libgles2 \
    && { apt-get -o Acquire::Retries=5 install -y --no-install-recommends libglib2.0-0t64 || apt-get -o Acquire::Retries=5 install -y --no-install-recommends libglib2.0-0; } \
    && rm -rf /var/lib/apt/lists/*

# Build context is the repo ROOT (so configs/ can be bundled). Paths are
# therefore prefixed with ai-services/. See docker-compose.yml build.context: "."
COPY ai-services/requirements.txt .
# Slow or flaky networks (the home server's Wi-Fi): pip keeps what it downloaded in a BuildKit cache mount, so a
# retried build resumes instead of starting over (the cache is not part of the image); 120 s timeout, 10 retries.
RUN --mount=type=cache,target=/root/.cache/pip env -u PIP_NO_CACHE_DIR pip install --timeout 120 --retries 10 -r requirements.txt
# ORT_GPU=1 (the default; the server has an NVIDIA GPU): the same onnxruntime version with CUDA, plus the CUDA / cuDNN
# wheels it loads, so the proctor phone model runs on the GPU (PROCTOR_PHONE_DEVICE=cuda). It still runs every model on
# the CPU when no GPU is passed in. About 3 GB larger; --build-arg ORT_GPU=0 for the CPU-only wheel.
ARG ORT_GPU=1
RUN --mount=type=cache,target=/root/.cache/pip if [ "$ORT_GPU" = "1" ]; then \
      ORT="$(pip show onnxruntime | sed -n 's/^Version: //p')" && pip uninstall -y onnxruntime \
      && env -u PIP_NO_CACHE_DIR pip install --timeout 120 --retries 10 "onnxruntime-gpu[cuda,cudnn]==$ORT"; \
    fi

# Pre-download model assets (incl. the multilingual turn detector) so the
# interview-agent starts without network access. The generic download-files
# command misses the multilingual turn detector, so use a targeted script.
COPY ai-services/scripts/prefetch_models.py ./scripts/prefetch_models.py
# Retried in place: huggingface_hub resumes a partly downloaded file.
RUN for i in 1 2 3 4 5; do python scripts/prefetch_models.py && exit 0; echo "prefetch: retry $i"; sleep 15; done; exit 1

# Vietnamese word list for the ASR fix layer (CC BY-SA 4.0, never committed). Fetched before `COPY app` so the layer
# stays cached across code changes; written outside app/ and found via ASR_FIX_VI_WORDS. A failed fetch never fails the
# build: the layer then runs Latin-only.
COPY ai-services/scripts/fetch_vi_words.py ./scripts/fetch_vi_words.py
RUN for i in 1 2 3; do python scripts/fetch_vi_words.py --out /app/vi_words && exit 0; sleep 10; done; \
    echo "vi_words: not fetched, layer 2 runs Latin-only"
ENV ASR_FIX_VI_WORDS=/app/vi_words/vi_words.txt

# Speaker-embedding model for the other_voice proctoring sensor (WeSpeaker ResNet34 trained on VoxCeleb, CC BY 4.0:
# credit WeSpeaker and the VoxCeleb authors, ONNX conversion by k2-fsa/sherpa-onnx; never committed). Pinned sha256 in the
# script. A failed fetch never fails the build: the sensor is then off. Docker caches a failed step too: if the build log
# shows "voice model: not fetched", rebuild this stage with --no-cache.
COPY ai-services/scripts/fetch_voice_model.py ./scripts/fetch_voice_model.py
RUN for i in 1 2 3; do python scripts/fetch_voice_model.py --out /app/voice_model && exit 0; sleep 10; done; \
    echo "voice model: not fetched, other_voice off"
ENV PROCTOR_VOICE_MODEL=/app/voice_model/voice_embed.onnx

# Vision models for the server-side video review of proctored phases (MediaPipe FaceLandmarker, BlazeFace short range,
# D-FINE-S ONNX for the phone; all Apache 2.0, LICENSE-vision_models.txt is written next to them; never committed).
# Pinned sha256 in the script. A failed fetch never fails the build: the server video check is then off ("not checked").
# Docker caches a failed step too: if the build log shows "vision models: not fetched", rebuild this stage with --no-cache.
COPY ai-services/scripts/fetch_vision_models.py ./scripts/fetch_vision_models.py
RUN for i in 1 2 3; do python scripts/fetch_vision_models.py --dest /app/vision_model && exit 0; sleep 10; done; \
    echo "vision models: not fetched, server video check off"
ENV PROCTOR_VISION_MODEL_DIR=/app/vision_model

COPY ai-services/app ./app
COPY ai-services/mock ./mock

# Smoke check: when the vision models were fetched, load them once (MediaPipe + its system libraries, onnxruntime).
# A failure prints one line and never fails the build: the server video check is then off ("not checked").
RUN if [ -d /app/vision_model ]; then \
      python -c "from app.proctor.video.features import VisionModels as V; import sys; sys.exit(0 if V.load('/app/vision_model') is not None else 1)" \
        && echo "vision models: load check ok" \
        || echo "vision models: present but failed to load in this image, server video check off (see the warning above)"; \
    fi
# Bundle non-secret YAML config into the image (works without volume mounts).
COPY configs ./configs

# Local default 8001; container platforms can override it with PORT.
# Set AGENT_MODE=interview to run the LiveKit voice worker instead of the REST server.
EXPOSE 8001
CMD ["sh", "-c", "if [ \"$AGENT_MODE\" = 'interview' ]; then exec python -m app.agents.interview.agent start; else exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8001}; fi"]
