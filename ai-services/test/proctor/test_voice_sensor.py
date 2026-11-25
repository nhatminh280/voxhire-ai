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
    s.add(seg(7, 3.0, CAND))
    assert not s.enrolled  # candidate cluster 6 s, total 10 s: not enough from one voice
    sigs = s.add(seg(10, 4.0, CAND))  # candidate cluster 10 s -> enrolled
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
    # the agent test only covers segments tagged agent_speaking: the same voice in a silent answer or quiet region
    # (e.g. a phone app reading answers aloud with a TTS voice) is a stranger
    assert [x.level for x in s.add(seg(t + 2, 2.0, AGENT))] == ["cao"]
    assert [x.level for x in s.add(seg(t + 3, 2.0, AGENT, SegmentKind.quiet))] == ["cao"]
    # a different stranger while the AI speaks is still caught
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


def test_prompter_larger_at_ten_seconds_does_not_enrol():
    s = VoiceSensor()
    sigs = []
    sigs += s.add(seg(0, 3.0, OTHER))
    sigs += s.add(seg(3, 3.0, OTHER))  # prompter 6 s
    sigs += s.add(seg(6, 2.0, CAND))
    sigs += s.add(seg(8, 2.0, CAND))  # candidate 4 s, total answer speech 10 s: still not enrolled
    assert not s.enrolled and sigs == []
    sigs += s.add(seg(10, 3.0, CAND))
    assert not s.enrolled  # candidate 7 s
    sigs += s.add(seg(13, 3.0, CAND))  # candidate 10 s, now the largest cluster with >= min_enroll_s
    assert s.enrolled
    assert [x.ts for x in sigs] == [0, 3]  # only the prompter's segments, never the candidate's
    assert s.add(seg(16, 2.0, CAND)) == []
    assert len(s.add(seg(18, 2.0, OTHER))) == 1


def test_exact_mark_threshold_is_not_a_signal():
    half = unit(1, 1, 1, 1)  # cosine with CAND is exactly 0.5
    s = VoiceSensor(mark_sim=0.5)
    t = enroll(s)
    assert s.add(seg(t, 2.0, half)) == []
    s2 = VoiceSensor(mark_sim=0.5000001)
    t = enroll(s2)
    assert len(s2.add(seg(t, 2.0, half))) == 1


def test_exact_agent_threshold_is_an_echo():
    ref = unit(0, 0, 0, 0, 1, 1, 1, 1)
    voice = unit(0, 0, 0, 0, 1)  # cosine with ref is exactly 0.5; a stranger to the candidate
    s = VoiceSensor(agent_sim=0.5)
    t = enroll(s)
    s.add_agent(ref)
    assert s.add(seg(t, 2.0, voice, SegmentKind.agent_speaking)) == []
    s2 = VoiceSensor(agent_sim=0.5000001)
    t = enroll(s2)
    s2.add_agent(ref)
    assert len(s2.add(seg(t, 2.0, voice, SegmentKind.agent_speaking))) == 1


def test_kind_given_as_plain_string_still_works():
    s = VoiceSensor()
    for i in range(4):
        s.add(VoiceSegment(start_ts=3 * i, duration_s=3.0, kind="answer", vector=CAND))
    assert s.enrolled


def test_pending_dropped_counted():
    s = VoiceSensor(max_pending=3)
    for i in range(10):
        s.add(seg(i, 1.0, OTHER, SegmentKind.quiet))
    assert s.stats()["pending_dropped"] == 7


def test_signals_counted_per_kind():
    s = VoiceSensor()
    t = enroll(s)
    s.add(seg(t, 2.0, OTHER))
    s.add(seg(t + 2, 2.0, OTHER, SegmentKind.quiet))
    s.add(seg(t + 4, 2.0, OTHER, SegmentKind.quiet))
    s.add(seg(t + 6, 2.0, OTHER, SegmentKind.agent_speaking))
    st = s.stats()
    assert (st["signals_answer"], st["signals_quiet"], st["signals_agent_speaking"], st["signals"]) == (1, 2, 1, 4)


def test_answer_clusters_capped_and_largest_kept():
    n = 200
    eye = np.eye(n, dtype=np.float32)
    s = VoiceSensor()
    for i in range(4):
        s.add(seg(3 * i, 3.0, eye[0]))  # candidate: 12 s in cluster 0
    for i in range(1, 150):
        s.add(seg(100 + i, 1.0, eye[i]))  # 149 distinct one-off voices
    assert s.stats()["answer_clusters"] <= 64
    assert s.add(seg(500, 2.0, eye[0])) == []  # the candidate's cluster survived
    assert len(s.add(seg(502, 2.0, eye[199]))) == 1


def test_candidate_flips_counts_largest_cluster_changes_after_enrolment():
    s = VoiceSensor()
    t = enroll(s)  # the candidate's cluster is the largest: 12 s
    assert s.stats()["candidate_flips"] == 0
    # a second voice grows past the candidate in the answer clusters: the largest changes once, then stays
    for i in range(5):
        s.add(seg(t + 3 * i, 3.0, OTHER))
    assert s.stats()["candidate_flips"] == 1
    s.add(seg(t + 20, 3.0, OTHER))
    assert s.stats()["candidate_flips"] == 1


def test_candidate_flips_zero_before_enrolment_and_counts_only():
    s = VoiceSensor()
    s.add(seg(0, 3.0, OTHER))  # the largest cluster appears: not a flip
    s.add(seg(3, 5.0, CAND))  # and changes before enrolment: not counted either
    assert s.stats()["candidate_flips"] == 0
    assert all(isinstance(v, int) for v in s.stats().values())
