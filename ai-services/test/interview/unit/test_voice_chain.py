"""The other_voice chain end to end (fake embedder, no model, no network): candidate frames -> real ``VoiceTap`` -> real
``VoiceSensor`` -> real ``LocalProctorFeed`` -> real ``wire_proctoring_v2`` (the proctoring test rig's fake room and
sender). It pins the contract between the layers: the mark's kind, the level in the note, its time at the segment start,
the HR live message, no mark from the AI's echo, nothing after close, ``worker_closed`` once."""
import asyncio
import time

import numpy as np
from livekit import rtc

from app.agents.interview.v2.proctor_v2 import LocalProctorFeed
from app.agents.interview.voice.voice_tap import PRE_START_S, VAD_END_SILENCE_S, VoiceTap
from app.proctor.voice import VoiceSensor
from test.interview.unit.test_proctor_v2 import Rig, _until

CANDIDATE, PROMPTER, AI = 1000, 2000, 3000  # the PCM level stands for the voice: the fake embedder reads it back
_VECTORS = {CANDIDATE: 0, PROMPTER: 1, AI: 2}
FRAME_S = 0.01


class LevelEmbedder:
    """One-hot vector of the voice whose level the audio carries."""

    def embed(self, pcm, sample_rate):
        vec = np.zeros(8, dtype=np.float32)
        vec[_VECTORS[int(np.median(pcm[-1600:]))]] = 1.0
        return vec


def _frame(level: int) -> rtc.AudioFrame:
    return rtc.AudioFrame(np.full(160, level, dtype=np.int16).tobytes(), 16000, 1, 160)


async def test_second_voice_marks_through_the_real_proctoring_wire_and_the_ai_echo_does_not():
    feed = LocalProctorFeed()
    rig = Rig(local=feed)
    rig.room.remote_participants.update({"hr-s1-1": object()})  # an HR viewer: the live message has a reader
    try:
        base, mono, agent = time.time(), [0.0], {"on": False}
        tap = VoiceTap(LevelEmbedder(), VoiceSensor(), feed, agent_speaking=lambda: agent["on"],
                       clock=lambda: base + mono[0], embed_defer_s=0.0)

        def push(level: int, secs: float) -> None:
            for _ in range(round(secs / FRAME_S)):
                mono[0] += FRAME_S
                tap.push(_frame(level), mono[0])

        async def segment(level: int, secs: float, silence: float = 1.0) -> None:
            tap.speech_started(mono[0])
            push(level, secs + VAD_END_SILENCE_S)  # the speech and the VAD's trailing silence
            tap.speech_ended(mono[0])
            push(1, silence)
            await asyncio.sleep(0.05)  # the embedding runs in the executor

        for _ in range(1200):  # the AI's greeting: 12 s of its TTS give the reference voices
            tap.agent_frame(_frame(AI))
        await asyncio.sleep(0.1)
        for _ in range(3):  # the candidate's own answers (12 s) enrol the voice
            await segment(CANDIDATE, 4.0)
        prompter_start = mono[0]
        await segment(PROMPTER, 2.0)  # a second voice while the AI is silent
        agent["on"] = True
        await segment(AI, 2.0, silence=0.0)  # the AI's echo in the mic while it speaks
        agent["on"] = False
        push(1, 3.0)
        await asyncio.sleep(0.2)
        await _until(lambda: rig.sender.of_type("proctor_checkpoints"))

        cps = [c for e in rig.sender.of_type("proctor_checkpoints") for c in e["checkpoints"]]
        assert {c["kind"] for c in cps} == {"other_voice"}
        assert len({c["checkpoint_id"] for c in cps}) == 1  # one mark: the echo made none
        cp = cps[-1]
        assert cp["note"].endswith("độ chắc cao")
        assert abs(cp["start_ts"] - (base + prompter_start)) < PRE_START_S + 0.05  # at the segment start
        assert rig.room.of_type("ui:proctor_checkpoint")  # the HR live message

        await tap.aclose()
        await rig.close()
        feed.emit("other_voice", time.time(), "cao")  # after close: dropped
        await asyncio.sleep(0.05)
        assert len(rig.sender.of_type("worker_closed")) == 1
        assert len({c["checkpoint_id"] for e in rig.sender.of_type("proctor_checkpoints")
                    for c in e["checkpoints"]}) == 1
    finally:
        rig.closed.set()
        await asyncio.sleep(0.05)
