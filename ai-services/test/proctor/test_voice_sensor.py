"""VoiceSensor decision logic, with small hand-made unit vectors (no model, no audio)."""
import numpy as np

from app.proctor.voice import SegmentKind, VoiceSegment, VoiceSensor, VoiceSignal

DIM = 8


def unit(*parts: float) -> np.ndarray:
    v = np.zeros(DIM, dtype=np.float32)
    v[: len(parts)] = parts
    return v / np.linalg.norm(v)


def at_cos(c: float) -> np.ndarray:
    """A unit vector whose cosine with unit(1) is exactly c (axis 0 = candidate, axis 1 = other)."""
    return unit(c, float(np.sqrt(1 - c * c)))


CAND = unit(1)
OTHER = unit(0, 1)  # cosine 0.0 with the candidate -> "cao"
AGENT = unit(0, 0, 1)


def seg(ts, dur, vec, kind=SegmentKind.answer) -> VoiceSegment:
    return VoiceSegment(start_ts=ts, duration_s=dur, kind=kind, vector=vec)


def enroll(sensor: VoiceSensor, upto_ts: float = 0.0) -> float:
    """Feed 12 s of candidate answer speech; return the next free timestamp."""
    out = []
    for i in range(4):
        out += sensor.add(seg(upto_ts + 3 * i, 3.0, CAND))
    assert out == []
    assert sensor.enrolled
    return upto_ts + 12


def test_no_signal_before_enrolment():
    s = VoiceSensor()
    assert s.add(seg(0, 3.0, CAND)) == []
    assert s.add(seg(3, 3.0, OTHER)) == []  # 6 s only: still learning
    assert not s.enrolled


def test_pending_judged_once_at_enrolment():
    s = VoiceSensor()
    s.add(seg(0, 4.0, OTHER))
    s.add(seg(4, 3.0, CAND))
    s.add(seg(7, 2.0, CAND))
    assert not s.enrolled  # 9 s so far
    sigs = s.add(seg(10, 3.0, CAND))  # candidate cluster 8 s vs 4 s, total 12 s -> enrolled
    assert s.enrolled
    assert [x.ts for x in sigs] == [0]
    assert isinstance(sigs[0], VoiceSignal)
    assert sigs[0].level == "cao"
    # judged once: a further segment does not re-emit the old signal
    assert s.add(seg(13, 3.0, CAND)) == []


def test_other_voice_marked_cao_and_vua():
    s = VoiceSensor()
    t = enroll(s)
    far = s.add(seg(t, 2.0, at_cos(0.1)))
    assert [(x.ts, x.level) for x in far] == [(t, "cao")]
    assert abs(far[0].similarity - 0.1) < 1e-4
    mid = s.add(seg(t + 2, 2.0, at_cos(0.3)))
    assert [(x.ts, x.level) for x in mid] == [(t + 2, "vua")]
    assert abs(mid[0].similarity - 0.3) < 1e-4


def test_candidate_voice_not_marked():
    s = VoiceSensor()
    t = enroll(s)
    assert s.add(seg(t, 2.0, at_cos(0.8))) == []
    assert s.add(seg(t + 2, 2.0, at_cos(0.4))) == []  # a bit off, above mark_sim 0.35
    assert s.add(seg(t + 4, 2.0, CAND, SegmentKind.agent_speaking)) == []


def test_agent_echo_not_marked():
    s = VoiceSensor()
    t = enroll(s)
    s.add_agent(AGENT)
    echo = seg(t, 2.0, AGENT, SegmentKind.agent_speaking)
    assert s.add(echo) == []
    # the same voice while the AI is silent is also not a stranger (echo tail)
    assert s.add(seg(t + 2, 2.0, AGENT)) == []
    # a different stranger is still caught
    assert len(s.add(seg(t + 4, 2.0, OTHER, SegmentKind.agent_speaking))) == 1


def test_agent_ref_added_after_pending_still_used():
    s = VoiceSensor()
    s.add(seg(0, 4.0, AGENT, SegmentKind.agent_speaking))
    s.add_agent(AGENT)
    for i in range(4):
        out = s.add(seg(4 + 3 * i, 3.0, CAND))
    assert s.enrolled and out == []


def test_without_agent_refs_second_test_passes():
    s = VoiceSensor()
    t = enroll(s)
    assert len(s.add(seg(t, 2.0, AGENT, SegmentKind.agent_speaking))) == 1


def test_short_segments_ignored():
    s = VoiceSensor()
    t = enroll(s)
    assert s.add(seg(t, 0.9, OTHER)) == []
    assert s.add(seg(t, 0.99, OTHER, SegmentKind.quiet)) == []
    # short answers do not count towards enrolment either
    s2 = VoiceSensor()
    for i in range(40):
        s2.add(seg(i, 0.5, CAND))
    assert not s2.enrolled


def test_quiet_segments_never_enroll():
    s = VoiceSensor()
    for i in range(10):
        s.add(seg(3 * i, 3.0, CAND, SegmentKind.quiet))
    assert not s.enrolled
    t = enroll(s, 100)
    # quiet regions are judged with the same thresholds once enrolled ...
    assert len(s.add(seg(t, 2.0, OTHER, SegmentKind.quiet))) == 1
    assert s.add(seg(t + 2, 2.0, CAND, SegmentKind.quiet)) == []
    # ... but never move the candidate's voice
    before = s.stats()
    for i in range(20):
        s.add(seg(t + 10 + 3 * i, 3.0, OTHER, SegmentKind.quiet))
    assert s.stats()["answer_clusters"] == before["answer_clusters"]
    assert len(s.add(seg(t + 100, 2.0, OTHER))) == 1  # OTHER answer: still foreign


def test_prompter_first_does_not_become_candidate():
    s = VoiceSensor()
    sigs = s.add(seg(0, 4.0, OTHER))
    assert sigs == []
    for i in range(4):
        sigs += s.add(seg(4 + 3 * i, 3.0, CAND))
    assert s.enrolled
    assert [x.ts for x in sigs] == [0]
    # and the prompter speaking again later is marked, the candidate is not
    assert len(s.add(seg(20, 2.0, OTHER))) == 1
    assert s.add(seg(23, 2.0, CAND)) == []


def test_candidate_voice_drifts_with_recompute():
    s = VoiceSensor()
    t = enroll(s)
    drift = at_cos(0.7)  # same cluster (>= 0.5); centroid moves a little towards it
    for i in range(5):
        s.add(seg(t + 3 * i, 3.0, drift))
    assert s.add(seg(t + 20, 2.0, drift)) == []


def test_pending_bounded():
    s = VoiceSensor(max_pending=6)
    # 1 s quiet segments never enroll; the oldest are dropped
    for i in range(50):
        s.add(seg(i, 1.0, OTHER, SegmentKind.quiet))
    assert s.stats()["pending"] == 6
    sigs = []
    for i in range(4):
        sigs += s.add(seg(100 + 3 * i, 3.0, CAND))
    assert s.enrolled
    # the 4 answer segments took 4 of the 6 slots: only the newest 2 quiet segments were still waiting
    assert sorted(x.ts for x in sigs) == [48, 49]
    assert s.stats()["pending"] == 0


def test_stats_counts_only():
    s = VoiceSensor()
    enroll(s)
    s.add(seg(50, 2.0, OTHER))
    st = s.stats()
    assert all(isinstance(k, str) and type(v) is int for k, v in st.items())
    assert st["signals"] == 1
    assert st["enrolled"] == 1
    assert st["judged"] >= 1


def test_thresholds_are_constructor_parameters():
    s = VoiceSensor(mark_sim=0.6, strong_sim=0.5)
    t = enroll(s)
    got = s.add(seg(t, 2.0, at_cos(0.55)))
    assert [x.level for x in got] == ["vua"]
