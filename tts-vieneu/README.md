# tts-vieneu — Vietnamese TTS (VieNeu-TTS, GPU, streaming)

The interview agent's Vietnamese voice. It wraps **VieNeu-TTS v3 Turbo** (PyTorch on an NVIDIA GPU)
behind an OpenAI-compatible `/v1/audio/speech`, so the worker's existing `tts_vi_*` adapter calls it directly.
The gTTS shim (`tts-vi`) stays as the **fallback**: when `tts_vi_fallback_base_url` is set the worker builds
`FallbackAdapter([VieNeu, gTTS])` (see `ai-services/app/infra/tts/__init__.py`).

## API

| Method | Path | Notes |
|---|---|---|
| `GET` | `/health` | `{"status":"ok","service":"tts-vieneu","engine":"vieneu","model":...,"ready":bool}`; `ready` flips once the model is loaded (loading runs in the background at startup) |
| `POST` | `/v1/audio/speech` | `{model, input, voice, response_format, speed}` |

* `response_format`: `pcm` (s16le, mono, 24 kHz, `audio/pcm`) or `wav` (same samples behind a 44-byte header with
  unknown length, sizes `0xFFFFFFFF`, `audio/wav`). Anything else is **400**. Default `wav`.
* `input`: used as-is (the worker normalizes: numbers, dates, acronyms). 1-4096 characters; empty is 400.
* `voice`: a VieNeu preset name (`Thiện Minh`, `Mai Anh`, `Hải Đăng`, ...; case-insensitive), or `main` / `default` / empty for the
  service default (`VIENEU_VOICE`). Unknown names are 400. `model`, `speed`, `stream_format` are accepted and ignored
  (VieNeu has no speed control).
* The body is **streamed**: bytes leave as VieNeu produces frames (first audio about 0.12 s after the request on the dev
  laptop). Engine audio is 48 kHz and is resampled to 24 kHz chunk by chunk (soxr).
* Leading silence of the stream is trimmed to at most 40 ms; trailing silence is capped at 120 ms; pauses between
  sentences are kept (`audio.py`).
* Errors before the first audio (engine failure, nothing audible, no audio within `FIRST_AUDIO_TIMEOUT_S`) are a real
  HTTP status (500 / 503), not an empty 200, so the worker's fallback reacts at once. An engine error or a stall of
  `CHUNK_TIMEOUT_S` after audio started aborts the response (the client sees a failure, not a clean end).
* `GET /health` is **200** only when the model is loaded and the engine thread is alive; otherwise **503** with
  `ready:false` and `error` (an exception type name, `null` while loading, or `stalled`). Docker does not restart an
  unhealthy container by itself.
* **One synthesis at a time**: a single worker thread runs the model, later requests queue. A client that disconnects
  stops its synthesis between two chunks. Logs carry request id, text length, voice, TTFA and RTF, never the text.

## Environment variables

| Variable | Default | Meaning |
|---|---|---|
| `VIENEU_DEVICE` | `cuda` in the image (`cpu` in engine.py) | `cuda` (or `gpu`): PyTorch on the GPU; the CPU settings below are then ignored |
| `VIENEU_THREADS` | physical cores / 2 (logical / 4) | ONNX Runtime intra-op threads |
| `VIENEU_VOICE` | `Thiện Minh` | Default preset voice (male, North; chosen 06/11 after a 5-voice measurement: 0 bad clips of 64, 4.3 syl/s) |
| `VIENEU_PRECISION` | `int8` | `int8` (needs AVX-VNNI or AVX512-VNNI, see below) or `fp32` (needs the fp32 weights, not in the image) |
| `VIENEU_ALLOW_NO_VNNI` | unset | `1` skips the VNNI check at load (speech will likely be garbled) |
| `VIENEU_BACKEND` | `onnx` | CPU only: `onnx`. On the GPU the backend is always `pytorch` |
| `VIENEU_ONNX_DIR` | unset | Load graphs from a local directory instead of the image's cache |
| `FIRST_AUDIO_TIMEOUT_S` | `3` | Longest wait for the first audio (queue + model) before a 503. Keep it below the worker's 4 s read timeout |
| `CHUNK_TIMEOUT_S` | `3` | No chunk for this long mid-stream: the response is aborted with an error |
| `STALL_AFTER_S` | `15` | A synthesis silent this long = model thread wedged: `/health` is 503 |
| `PORT` | `8882` | Listening port |
| `LOG_LEVEL` | `INFO` | |

## CPU engine (not built into an image)

`engine.py` keeps the CPU path (`VIENEU_DEVICE=cpu`, int8 ONNX, torch-free) for a run outside Docker. int8 needs **AVX-VNNI or AVX512-VNNI** (Intel Alder Lake+ / Ice Lake-SP+, AMD Zen 4+). **AVX2 alone is not enough**: the
model then produces garbled speech while still looking healthy. Check with
`grep -o -m1 -E 'avx512_vnni|avx_vnni' /proc/cpuinfo`. At load the service reads `/proc/cpuinfo` and, without a VNNI flag,
refuses to load (`/health` 503, `error: UnsupportedCpuError`; the worker falls back to gTTS) unless
`VIENEU_ALLOW_NO_VNNI=1`.

## Image (`Dockerfile`)

The engine runs VieNeu's PyTorch path on an NVIDIA GPU (`VIENEU_DEVICE=cuda`): torch 2.8 (cu128 wheels, Turing and
newer), fp16 on cards without bfloat16. The image installs the pinned `requirements.txt` plus `vieneu==3.8.3` with
`--no-deps` (its metadata also asks for gradio and librosa, which this service never imports). `fetch_model.py --gpu`
puts the PyTorch checkpoint (`update/` of `pnnbao-ump/VieNeu-TTS-v3-Turbo`) and the PyTorch
`OpenMOSS-Team/MOSS-Audio-Tokenizer-Nano` codec (its modeling code included, pinned revision) into the image; it runs
offline. Measured on an RTX 2060: load ~30 s, first audio ~0.14 s, real-time factor ~0.72, ~1.1 GB VRAM.

## Run and test

```bash
docker compose up -d --build tts-vieneu
curl -s localhost:8882/health
curl -s -o hello.wav localhost:8882/v1/audio/speech \
  -H 'Content-Type: application/json' \
  -d '{"input": "Chào bạn, mình là người phỏng vấn.", "response_format": "wav"}'

ai-services/.venv/bin/python -m pytest -q tts-vieneu tts-vi
```

Tests use a fake engine (no model). The test files are named `test_vieneu_*.py` because pytest cannot collect two
`test_app.py` files from sibling directories without `__init__.py` packages (and `tts-vi` is not a valid package name).

## Licenses

Code `vieneu`: Apache-2.0. Weights `pnnbao-ump/VieNeu-TTS-v3-Turbo`: Apache-2.0. Codec `MOSS-Audio-Tokenizer-Nano`:
Apache-2.0. The licence of the training data (`VieNeu-TTS-10k-ENVI`) could not be verified (the dataset is not on
Hugging Face): ask the author or cover it in the legal note. The Perth watermark is not installed, so the audio carries no watermark.
