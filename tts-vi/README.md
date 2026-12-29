# tts-vi — Vietnamese TTS (temporary, gTTS-based)

A small service that wraps **gTTS** behind an OpenAI-compatible `/v1/audio/speech` API so
the Interview Agent can speak Vietnamese. Kokoro — the system's English TTS — **has no
Vietnamese voice**.

No agent code changes are needed: the existing `tts_vi_*` adapter in
`ai-services/app/infra/tts/` (including its `sea-g2p` text normalizer) calls this
service directly.

> ⚠️ **This is a stopgap.** gTTS uses Google Translate's **unofficial** speech endpoint:
> - it can be rate-limited (HTTP 429) or blocked at any time;
> - the container needs **outbound internet** access to Google;
> - there is only **one voice**, and it sounds fairly robotic.
>
> Good enough for demos; replace it with a real TTS before production. To swap it, point
> `tts_vi_base_url` at any other OpenAI-compatible TTS server — no agent code changes.

## API

| Method | Path | Notes |
|---|---|---|
| `GET` | `/health` | Does not call Google — still returns 200 while Google is blocking |
| `GET` | `/v1/models` | Returns `tts-1` for clients that probe models |
| `POST` | `/v1/audio/speech` | Synthesize speech |

`POST /v1/audio/speech` body:

| Field | Honoured | Notes |
|---|---|---|
| `input` | ✅ | 1–4096 chars; whitespace only → 400 |
| `response_format` | ✅ | `wav` · `pcm` · `mp3` · `opus` · `aac` · `flac` (default `mp3`) |
| `speed` | ✅ | 0.25–4.0; effectively clamped to 0.5–2.0 (the `atempo` limit) |
| `model`, `voice`, `stream_format` | ignored | Sent by the LiveKit plugin; accepted so requests don't fail |

Output is always **24 kHz mono** with the matching `Content-Type` — the LiveKit TTS
plugin picks its decoder from that header. Every response carries an `x-request-id`;
without it the plugin logs a warning for every sentence the agent speaks.

Errors: Google refuses → **502**; ffmpeg fails → **500**.

## Cache

The agent repeats some lines **verbatim** in every session — the greeting and the
proctoring reminders. The service keeps an in-memory LRU cache: every hit is one less
call to Google, and Google blocking is this approach's biggest weakness. Failures are
never cached.

## English words and silence trimming

The text may contain `<en>...</en>` spans — the worker's normalizer
(`tts_vi_en_voice` in `configs/ai-services.yml`) wraps English terms such as
`<en>FastAPI</en>` that way. Those spans are voiced by gTTS's English voice, the rest by
the Vietnamese one; punctuation-only pieces are dropped so "Docker, pandas" is one English
chunk. Segments render in parallel on one shared pool of 4 threads, and an English chunk
that gTTS refuses is retried once with the Vietnamese voice (that utterance is then not
stored in the whole-text cache). Each segment then has its edge
silence trimmed and any internal pause longer than 220 ms shortened (gTTS leaves ~0.5 s
at every comma and ~0.9 s at the end), and the pieces are joined with a 60 ms gap. Set
`TTS_TRIM=0` to switch trimming off and compare by ear. `/health` reports both
(`en_voice`, `trim`). The helpers live in `audio.py`; tests: `python -m pytest tts-vi/test_audio.py`.

**Protocol:** the worker only emits `<en>` tags when `tts_vi_en_voice` is true (default),
and only this version of tts-vi understands them — an older image or another OpenAI-style
TTS would speak the tags. Rebuild `tts-vi` before enabling it, and set
`tts_vi_en_voice: false` when pointing `tts_vi_base_url` at a different TTS server.

## Configuration

| Environment variable | Default | Meaning |
|---|---|---|
| `TTS_LANG` | `vi` | gTTS language code |
| `TTS_CACHE_SIZE` | `256` | Number of cached sentences (segments: 4x) |
| `TTS_SEG_CACHE_SIZE` | `128` | Cached raw-PCM segments (~48 KB per second of audio each) |
| `TTS_TRIM` | `1` | `0` disables silence trimming/compression |
| `PORT` | `8881` | Listening port |

Agent side: `configs/ai-services.yml` → `tts_vi_base_url`. In compose this is overridden
to `http://tts-vi:8881/v1`.

## Run and check

```bash
docker compose up -d --build tts-vi

curl -s localhost:8881/health
curl -s -o question.wav localhost:8881/v1/audio/speech \
  -H 'Content-Type: application/json' \
  -d '{"input": "Em dùng phương pháp nào để đánh giá hệ thống truy xuất?", "response_format": "wav"}'
```

Measured on a dev machine: a ~15-word question takes **~0.6–0.8 s**; repeating a cached
sentence takes **~1–2 ms**.
