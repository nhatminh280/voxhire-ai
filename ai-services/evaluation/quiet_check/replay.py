"""Offline replay of QuietCheck on a recorded session (dev tool; the recordings are private and live OUTSIDE git).

Feeds the candidate wav in 10 ms frames with simulated time. ``agent_speaking`` comes from the agent wav (100 ms windows
above -45 dBFS = speaking); the VAD START/END come from running Silero (``min_speech_duration=0.25``, as the worker does)
over the candidate audio. Prints each region (wav seconds + session seconds = wav + ``--offset``). With ``--stt`` each
region is also transcribed with the session's Vietnamese STT (paid API; keys come from the env/.env, never printed).

Run from ai-services/:
  .venv/bin/python evaluation/quiet_check/replay.py --candidate /tmp/v2check/rec-ngan2/candidate.wav \
      --agent /tmp/v2check/rec-ngan2/agent.wav --offset 14.866 [--stt]
"""
import argparse
import asyncio
import math
import sys
import wave
from pathlib import Path

import numpy as np
from livekit import rtc
from livekit.agents import vad as lk_vad
from livekit.plugins import silero

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.agents.interview.voice.quiet_check import QuietCheck  # noqa: E402

FRAME_S = 0.01
AGENT_WINDOW_S = 0.1
AGENT_SPEAKING_DB = -45.0


def read_wav(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path)) as w:
        sr, ch = w.getframerate(), w.getnchannels()
        pcm = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
    if ch > 1:
        pcm = pcm.reshape(-1, ch)[:, 0]
    return pcm, sr


def to_frames(pcm: np.ndarray, sr: int, frame_s: float = FRAME_S) -> list[rtc.AudioFrame]:
    n = int(sr * frame_s)
    return [rtc.AudioFrame(pcm[i:i + n].tobytes(), sr, 1, len(pcm[i:i + n])) for i in range(0, len(pcm) - n + 1, n)]


def agent_windows(pcm: np.ndarray, sr: int) -> list[bool]:
    """True for each 100 ms window where the agent is audible."""
    n = int(sr * AGENT_WINDOW_S)
    out = []
    for i in range(0, len(pcm) - n + 1, n):
        rms = math.sqrt(float(np.mean(pcm[i:i + n].astype(np.float64) ** 2))) / 32768.0
        out.append(rms > 0 and 20 * math.log10(rms) > AGENT_SPEAKING_DB)
    return out


async def vad_events(frames: list[rtc.AudioFrame]) -> list[tuple[float, str]]:
    """(time, "start" | "end") of Silero's speech segments over the candidate audio."""
    vad = silero.VAD.load(min_speech_duration=0.25)
    stream = vad.stream()
    events: list[tuple[float, str]] = []

    async def collect() -> None:
        async for ev in stream:
            if ev.type == lk_vad.VADEventType.START_OF_SPEECH:
                events.append((ev.timestamp, "start"))
            elif ev.type == lk_vad.VADEventType.END_OF_SPEECH:
                events.append((ev.timestamp, "end"))

    task = asyncio.create_task(collect())
    for f in frames:
        stream.push_frame(f)
    stream.end_input()
    await task
    return events


def replay(frames: list[rtc.AudioFrame], agent: list[bool], events: list[tuple[float, str]]):
    """Returns [(start_s, end_s, frames)] of every region, in wav seconds."""
    check = QuietCheck(sample_rate_hint=frames[0].sample_rate)
    regions = []
    pending = sorted(events)
    t = 0.0
    for f in frames:
        t += FRAME_S
        while pending and pending[0][0] <= t:
            _, kind = pending.pop(0)
            check.speech_started() if kind == "start" else check.speech_ended()
        w = int((t - FRAME_S) / AGENT_WINDOW_S)
        check.agent_speaking(w < len(agent) and agent[w], t)
        out = check.push(f, t)
        if out is not None:
            dur = sum(x.samples_per_channel / x.sample_rate for x in out)
            regions.append((t - dur, t, out))
    return regions


async def transcribe(frames: list[rtc.AudioFrame]) -> str:
    from app.infra.stt import build_stt  # noqa: PLC0415
    from app.config import settings  # noqa: PLC0415

    result = await build_stt(settings, "vi").recognize(frames)
    return result.alternatives[0].text if result.alternatives else ""


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--candidate", type=Path, required=True)
    ap.add_argument("--agent", type=Path, required=True)
    ap.add_argument("--offset", type=float, default=0.0, help="seconds added to wav time to get session time")
    ap.add_argument("--stt", action="store_true", help="also transcribe each region (paid API)")
    args = ap.parse_args()

    pcm, sr = read_wav(args.candidate)
    apcm, asr = read_wav(args.agent)
    frames = to_frames(pcm, sr)
    events = await vad_events(frames)
    print(f"candidate {len(pcm) / sr:.1f}s @ {sr} Hz, VAD segments: {sum(1 for _, k in events if k == 'start')}")
    regions = replay(frames, agent_windows(apcm, asr), events)
    print(f"regions: {len(regions)}")
    for i, (s, e, fr) in enumerate(regions, 1):
        line = f"{i}. wav {s:7.2f}-{e:7.2f}s  session {s + args.offset:7.2f}-{e + args.offset:7.2f}s  ({e - s:.2f}s)"
        if args.stt:
            line += f"  -> {await transcribe(fr)!r}"
        print(line)


if __name__ == "__main__":
    asyncio.run(main())
