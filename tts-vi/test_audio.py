"""Tests for the pure helpers in audio.py (stdlib only, no gTTS)."""

import array
import math

import pytest

from audio import compress_silences, join_pcm, split_segments, trim_pcm

RATE = 24000


def _tone(ms: int, amp: int = 8000, freq: int = 220) -> bytes:
    n = RATE * ms // 1000
    return array.array(
        "h", (int(amp * math.sin(2 * math.pi * freq * i / RATE)) for i in range(n))
    ).tobytes()


def _silence(ms: int) -> bytes:
    return bytes(2 * (RATE * ms // 1000))


def _ms(pcm: bytes) -> float:
    return len(pcm) / 2 / RATE * 1000


# --- split_segments ---------------------------------------------------------


def test_split_no_tags_is_one_vi_segment():
    assert split_segments("xin chào các bạn") == [("vi", "xin chào các bạn")]


def test_split_one_en_span():
    # The lone "?" has nothing to speak, so it is dropped.
    assert split_segments("tại sao chọn <en>FastAPI</en>?") == [
        ("vi", "tại sao chọn"),
        ("en", "FastAPI"),
    ]


def test_split_adjacent_same_language_merges():
    assert split_segments("<en>CI</en> <en>CD</en> tốt") == [
        ("en", "CI CD"),
        ("vi", "tốt"),
    ]
    assert split_segments("a <en>b</en><en>c</en> d") == [
        ("vi", "a"),
        ("en", "b c"),
        ("vi", "d"),
    ]


def test_split_stray_and_unbalanced_tags_dropped():
    assert split_segments("xin </en> chào <en> bạn") == [("vi", "xin chào bạn")]
    assert split_segments("<en>docker") == [("vi", "docker")]


def test_split_leading_and_trailing_en():
    assert split_segments("<en>Docker</en> là gì <en>API</en>") == [
        ("en", "Docker"),
        ("vi", "là gì"),
        ("en", "API"),
    ]


def test_split_punctuation_between_en_spans_merges_them():
    # One English chunk (one gTTS call), single space, comma dropped.
    assert split_segments("<en>Docker</en>, <en>pandas</en> hay <en>SQL</en>") == [
        ("en", "Docker pandas"),
        ("vi", "hay"),
        ("en", "SQL"),
    ]
    assert split_segments("dùng <en>A</en> , . <en>B</en>?") == [
        ("vi", "dùng"),
        ("en", "A B"),
    ]


def test_split_empty_chunks_dropped():
    assert split_segments("<en></en>  <en> </en>") == []
    assert split_segments("   ") == []


# --- trim_pcm ---------------------------------------------------------------


def test_trim_removes_trailing_silence_keeping_at_most_40ms():
    pcm = _tone(500) + _silence(800)
    out = trim_pcm(pcm, rate=RATE)
    assert 500 <= _ms(out) <= 540 + 1


def test_trim_removes_leading_silence_too():
    pcm = _silence(300) + _tone(400) + _silence(300)
    out = trim_pcm(pcm, rate=RATE)
    assert 400 <= _ms(out) <= 480 + 1


def test_trim_all_silence_returns_empty():
    assert trim_pcm(_silence(500), rate=RATE) == b""


def test_trim_empty_input():
    assert trim_pcm(b"", rate=RATE) == b""


# --- compress_silences ------------------------------------------------------


def test_compress_shortens_long_gap_to_max():
    pcm = _tone(300) + _silence(500) + _tone(300)
    out = compress_silences(pcm, rate=RATE)
    assert _ms(out) == pytest.approx(300 + 220 + 300, abs=15)


def test_compress_leaves_short_gap_alone():
    pcm = _tone(300) + _silence(100) + _tone(300)
    out = compress_silences(pcm, rate=RATE)
    assert out == pcm


def test_compress_keeps_both_tones_intact():
    pcm = _tone(300) + _silence(500) + _tone(300)
    out = compress_silences(pcm, rate=RATE)
    assert out.startswith(_tone(300)[:2000])
    assert out.endswith(_tone(300)[-2000:])


# --- join_pcm ---------------------------------------------------------------


def test_join_length_is_sum_plus_gaps():
    a, b, c = _tone(100), _tone(200), _tone(50)
    out = join_pcm([a, b, c], rate=RATE, gap_ms=60)
    assert len(out) == len(a) + len(b) + len(c) + 2 * len(_silence(60))


def test_join_single_part_has_no_gap():
    a = _tone(100)
    assert join_pcm([a], rate=RATE) == a


def test_join_empty_list():
    assert join_pcm([], rate=RATE) == b""
