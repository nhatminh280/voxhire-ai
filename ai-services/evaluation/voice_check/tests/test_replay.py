"""Replay tool of the other_voice sensor: synthetic wavs (sine-mixture "voices"), a fake embedder, no network."""
import json
import re
import wave
from pathlib import Path

import numpy as np
import pytest

from evaluation.voice_check import replay

SR = 16000
VOICE_A = (150, 300, 450)  # the candidate
VOICE_B = (700, 1400, 2100)  # a second person
VOICE_AI = (1000, 2500, 3300)  # the AI's TTS


def tone(freqs, seconds: float, amp: float = 3000.0) -> np.ndarray:
    t = np.arange(int(SR * seconds)) / SR
    return sum(amp * np.sin(2 * np.pi * f * t) for f in freqs).astype(np.int16)


def place(pcm: np.ndarray, start_s: float, sound: np.ndarray) -> None:
    i = int(start_s * SR)
    pcm[i:i + len(sound)] += sound


class FakeEmbedder:
    """Unit magnitude spectrum in 100 Hz bins: different sine mixtures are near-orthogonal, equal ones identical."""

    def embed(self, pcm: np.ndarray, sample_rate: int) -> np.ndarray:
        mag = np.abs(np.fft.rfft(pcm.astype(np.float64)))
        freqs = np.fft.rfftfreq(len(pcm), 1.0 / sample_rate)
        bins = np.zeros(41)
        for b in range(41):
            bins[b] = mag[(freqs >= b * 100 - 50) & (freqs < b * 100 + 50)].sum()
        return (bins / np.linalg.norm(bins)).astype(np.float32)


def write_wav(path: Path, pcm: np.ndarray) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.astype(np.int16).tobytes())


def vad_events(segments: list[tuple[float, float]]) -> list[tuple[float, str]]:
    """What silero would hand over: START 0.3 s into the speech, END 0.55 s after it stopped."""
    out = []
    for s, e in segments:
        out += [(s + 0.3, "start"), (e + 0.55, "end")]
    return out


# candidate: A answers (enrols after 10 s), B cuts in at 17-20 s, A again; the AI speaks 26-32 and 33-38 s, its echo
# is in the candidate's mic at 27-31 s, and B speaks over the AI at 34-37 s
SEGMENTS = [(1, 5), (6, 10), (11, 15), (17, 20), (21, 24), (27, 31), (34, 37)]
LABELS = [
    {"start_s": 0.0, "end_s": 16.0, "who": "candidate"},
    {"start_s": 17.0, "end_s": 20.0, "who": "other"},
    {"start_s": 34.0, "end_s": 37.0, "who": "other"},
    {"start_s": 38.0, "end_s": 39.0, "who": "other"},  # a second person the sensor does not hear (a miss)
]


@pytest.fixture
def session(tmp_path):
    cand = np.zeros(40 * SR, dtype=np.int16)
    for s in (1, 6, 11, 21):
        place(cand, s, tone(VOICE_A, 4.0))
    place(cand, 17, tone(VOICE_B, 3.0))
    place(cand, 27, tone(VOICE_AI, 4.0, amp=1500.0))
    place(cand, 34, tone(VOICE_B, 3.0))
    agent = np.zeros(40 * SR, dtype=np.int16)
    place(agent, 26, tone(VOICE_AI, 6.0))
    place(agent, 33, tone(VOICE_AI, 5.0))
    write_wav(tmp_path / "candidate.wav", cand)
    write_wav(tmp_path / "agent.wav", agent)
    (tmp_path / "labels.json").write_text(json.dumps(LABELS))
    return tmp_path


@pytest.fixture(autouse=True)
def fakes(monkeypatch):
    async def fake_vad(frames):
        return vad_events(SEGMENTS)

    monkeypatch.setattr(replay, "vad_events", fake_vad)
    monkeypatch.setattr(replay.VoiceEmbedder, "load", classmethod(lambda cls, path: FakeEmbedder()))


def run(capsys, *argv: str) -> str:
    assert replay.main(list(argv)) == 0
    return capsys.readouterr().out


def test_replay_reports_marks_numbers_only(session, capsys):
    out = run(capsys, "--candidate", str(session / "candidate.wav"), "--agent", str(session / "agent.wav"),
              "--model", "fake.onnx")
    signals = [line for line in out.splitlines() if line.startswith("signal ")]
    assert len(signals) == 2  # B alone, B over the AI; the AI's echo and the candidate are not marked
    assert re.search(r"session\s+17\.\d\ds\b.*kind=answer.*level=cao", signals[0])
    assert re.search(r"session\s+34\.\d\ds\b.*kind=agent_speaking.*level=cao", signals[1])
    assert "signals_answer=1" in out and "signals_agent_speaking=1" in out and "enrolled=1" in out
    # numbers only: no vector, no array, no text of any kind beyond the fixed labels
    assert "[" not in out and "array" not in out and "tensor" not in out


def test_replay_without_agent_marks_the_echo(session, capsys):
    out = run(capsys, "--candidate", str(session / "candidate.wav"), "--model", "fake.onnx")
    assert "signals_agent_speaking=2" in out or "signals_quiet=" in out
    assert sum(1 for line in out.splitlines() if line.startswith("signal ")) == 3  # the echo is now a stranger


def test_offset_shifts_session_seconds(session, capsys):
    out = run(capsys, "--candidate", str(session / "candidate.wav"), "--agent", str(session / "agent.wav"),
              "--model", "fake.onnx", "--offset", "100")
    first = [line for line in out.splitlines() if line.startswith("signal ")][0]
    assert re.search(r"session\s+117\.\d\ds\b", first)


def test_threshold_flags_reach_the_sensor(session, capsys):
    base = ["--candidate", str(session / "candidate.wav"), "--agent", str(session / "agent.wav"),
            "--model", "fake.onnx"]
    assert "signals=0" in run(capsys, *base, "--mark-sim", "0.0")  # cosine is never below 0 here
    assert "enrolled=0" in run(capsys, *base, "--min-enroll-s", "1000")
    out = run(capsys, *base, "--min-segment-s", "5")  # 4 s segments are all too short
    assert "signals=0" in out and "enrolled=0" in out
    out = run(capsys, *base, "--strong-sim", "0.0")  # no signal is "cao" any more
    assert "level=vua" in out and "level=cao" not in out
    out = run(capsys, *base, "--agent-sim", "1.01")  # no echo is recognised: the AI's echo is marked too
    assert sum(1 for line in out.splitlines() if line.startswith("signal ")) == 3
    out = run(capsys, *base, "--cluster-sim", "0.99")
    assert "answer_clusters=" in out


def test_labels_hits_misses_false_marks(session, capsys):
    out = run(capsys, "--candidate", str(session / "candidate.wav"), "--agent", str(session / "agent.wav"),
              "--model", "fake.onnx", "--labels", str(session / "labels.json"))
    assert "labels: other_windows=3 hits=2 misses=1 false_marks=0" in out
    assert re.search(r"miss\s+38\.00-39\.00s", out)
    # an unlabelled mark counts as false: shrink the labels to the first window only
    only = session / "one.json"
    only.write_text(json.dumps([LABELS[1]]))
    out = run(capsys, "--candidate", str(session / "candidate.wav"), "--agent", str(session / "agent.wav"),
              "--model", "fake.onnx", "--labels", str(only))
    assert "other_windows=1 hits=1 misses=0 false_marks=1" in out
    assert re.search(r"false_mark\s+session\s+34\.\d\ds", out)


def test_sweep_prints_a_table_of_counts(session, capsys):
    out = run(capsys, "--candidate", str(session / "candidate.wav"), "--agent", str(session / "agent.wav"),
              "--model", "fake.onnx", "--sweep", "--sweep-mark", "0.0,0.35", "--sweep-agent", "0.5,1.01")
    rows = [line for line in out.splitlines() if re.match(r"\s*sweep\s+\d", line)]
    assert len(rows) == 4
    by = {tuple(r.split()[1:3]): r.split()[3:] for r in rows}
    assert by[("0.00", "0.50")][3] == "0"  # total signals: mark_sim 0 never marks
    assert by[("0.35", "0.50")][3] == "2"
    assert by[("0.35", "1.01")][3] == "3"
    assert "[" not in out


def test_align_by_record_start_events(tmp_path):
    ev = tmp_path / "events.jsonl"
    ev.write_text("\n".join(json.dumps(x) for x in [
        {"ev": "record_start", "who": "candidate", "t0": 1000.0, "ts": 1000.0},
        {"ev": "level", "who": "candidate", "rms": 0.1, "ts": 1001.0},
        {"ev": "record_start", "who": "agent", "t0": 1002.0, "ts": 1002.0},
        {"ev": "record_start", "who": "iv-1", "t0": 999.5, "ts": 999.5},
    ]))
    starts = replay.record_starts(ev)
    assert starts == {"candidate": 1000.0, "agent": 1002.0, "iv-1": 999.5}
    pcm = np.ones(SR, dtype=np.int16)
    late = replay.shift_pcm(pcm, SR, 2.0)  # started 2 s later: 2 s of silence in front
    assert len(late) == 3 * SR and not late[:2 * SR].any() and late[2 * SR:].all()
    early = replay.shift_pcm(pcm, SR, -0.5)  # started earlier: the head is cut
    assert len(early) == SR // 2


def test_all_judged_lists_numbers(session, capsys):
    out = run(capsys, "--candidate", str(session / "candidate.wav"), "--agent", str(session / "agent.wav"),
              "--model", "fake.onnx", "--all-judged")
    judged = [line for line in out.splitlines() if line.startswith("judged ")]
    assert len(judged) == 7
    assert all(re.fullmatch(r"judged \d+: session\s+[\d.]+s  segment\s+[\d.]+s  kind=\w+  sim=-?[\d.]+"
                            r"(  agent_sim=-?[\d.]+)?", line) for line in judged)
    assert "[" not in out
