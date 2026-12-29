# VieNeu-TTS on an NVIDIA GPU (PyTorch, CUDA 12.8 wheels: Turing and newer), the `tts-vieneu` service of
# docker-compose.yml. engine.py still has the CPU (ONNX) engine for VIENEU_DEVICE=cpu; this image sets cuda.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    HF_HOME=/opt/hf

WORKDIR /app
COPY requirements.txt .
# Pinned, plus PyTorch (cu128) and what VieNeu's PyTorch engine imports. vieneu itself with
# --no-deps (gradio / librosa are never imported). BuildKit pip cache + retries for slow networks.
RUN --mount=type=cache,target=/root/.cache/pip env -u PIP_NO_CACHE_DIR pip install --timeout 120 --retries 10 -r requirements.txt \
    && env -u PIP_NO_CACHE_DIR pip install --timeout 120 --retries 10 \
       --index-url https://download.pytorch.org/whl/cu128 torch==2.8.0 torchaudio==2.8.0 \
    && env -u PIP_NO_CACHE_DIR pip install --timeout 120 --retries 10 \
       transformers==5.27.1 safetensors==0.8.0 einops==0.8.2 \
    && env -u PIP_NO_CACHE_DIR pip install --timeout 120 --retries 10 --no-deps vieneu==3.8.3

# Weights (and the codec's pinned modeling code) go into the image: startup never needs the internet.
COPY fetch_model.py .
RUN for i in 1 2 3 4 5; do python fetch_model.py --gpu && exit 0; echo "fetch_model: retry $i"; sleep 15; done; exit 1

ENV HF_HUB_OFFLINE=1 \
    TRANSFORMERS_OFFLINE=1 \
    VIENEU_DEVICE=cuda
COPY app.py audio.py engine.py ./

EXPOSE 8882
CMD ["sh", "-c", "uvicorn app:app --host 0.0.0.0 --port ${PORT:-8882} --workers 1"]
