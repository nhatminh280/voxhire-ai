"""A browser recording remuxed into a seekable file (SOW-13 P6).

The fixtures are written the way ``MediaRecorder`` writes: as a live
stream, with no Duration and no Cues (seek index).
"""

import io

import pytest
from fastapi.testclient import TestClient

from app.infra.media.remux import remux
from app.main import app

av = pytest.importorskip("av")
np = pytest.importorskip("numpy")

CUES = b"\x1c\x53\xbb\x6b"  # the Matroska Cues element id


def _need(*codecs: str) -> None:
    missing = [c for c in codecs if c not in av.codecs_available]
    if missing:
        pytest.skip(f"codec unavailable here: {', '.join(missing)}")


def live_webm(seconds: float = 2.0, *, video: bool = True, fps: int = 10,
              rate: int = 48_000) -> bytes:
    """A tiny VP8 + Opus (or Opus only) webm written as a live stream."""
    buf = io.BytesIO()
    with av.open(buf, "w", format="webm", options={"live": "1"}) as out:
        # every stream is added before the first packet (the header is written then)
        vs = out.add_stream("libvpx", rate=fps) if video else None
        audio = out.add_stream("libopus", rate=rate)
        audio.layout = "mono"
        if vs is not None:
            vs.width, vs.height, vs.pix_fmt = 64, 48, "yuv420p"
            for i in range(int(seconds * fps)):
                img = np.full((48, 64, 3), (i * 20) % 255, dtype=np.uint8)
                frame = av.VideoFrame.from_ndarray(img, format="rgb24")
                frame.pts = i
                for packet in vs.encode(frame):
                    out.mux(packet)
            for packet in vs.encode(None):
                out.mux(packet)
        n = int(rate * seconds)
        tone = (0.2 * np.sin(2 * np.pi * 440 * np.arange(n) / rate) * 32767).astype(np.int16)
        for i in range(0, n, 960):
            frame = av.AudioFrame.from_ndarray(tone[i:i + 960].reshape(1, -1), format="s16",
                                               layout="mono")
            frame.sample_rate = rate
            for packet in audio.encode(frame):
                out.mux(packet)
        for packet in audio.encode(None):
            out.mux(packet)
    return buf.getvalue()


def seconds(container) -> float | None:  # a PyAV container
    return None if container.duration is None else container.duration / av.time_base


def test_a_camera_recording_gets_a_duration_and_a_seek_index(tmp_path):
    _need("libvpx", "libopus")
    src = live_webm()
    with av.open(io.BytesIO(src)) as c:
        assert seconds(c) is None  # what the browser uploads
    assert CUES not in src

    dest = tmp_path / "out.webm"
    assert remux(io.BytesIO(src), str(dest)) == "webm"

    assert CUES in dest.read_bytes()
    with av.open(str(dest)) as c:
        assert seconds(c) == pytest.approx(2.0, abs=0.2)
        assert sorted(s.type for s in c.streams) == ["audio", "video"]


def test_a_mic_only_part_gets_a_duration(tmp_path):
    _need("libopus")
    dest = tmp_path / "mic.webm"
    assert remux(io.BytesIO(live_webm(3.0, video=False)), str(dest)) == "webm"
    with av.open(str(dest)) as c:
        assert seconds(c) == pytest.approx(3.0, abs=0.2)
        assert [s.type for s in c.streams] == ["audio"]


def test_a_cut_off_recording_keeps_what_it_has(tmp_path):
    _need("libvpx", "libopus")
    src = live_webm(4.0)
    dest = tmp_path / "cut.webm"
    remux(io.BytesIO(src[: len(src) * 3 // 4]), str(dest))  # the page died mid-chunk
    with av.open(str(dest)) as c:
        assert 0.5 < seconds(c) < 4.0


def test_something_that_is_not_media_is_refused(tmp_path):
    with pytest.raises(ValueError):
        remux(io.BytesIO(b"not a media file at all"), str(tmp_path / "x.webm"))


def test_the_route_returns_the_seekable_file():
    _need("libvpx", "libopus")
    client = TestClient(app)
    resp = client.post(
        "/api/v1/media/remux", files={"file": ("rec.webm", live_webm(), "video/webm")}
    )
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"] == "video/webm"
    with av.open(io.BytesIO(resp.content)) as c:
        assert seconds(c) == pytest.approx(2.0, abs=0.2)

    bad = client.post(
        "/api/v1/media/remux", files={"file": ("x.webm", b"nope", "video/webm")}
    )
    assert bad.status_code == 422
