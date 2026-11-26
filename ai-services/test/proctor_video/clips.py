"""Synthetic clips for the video tests: generated with PyAV, never real candidate media."""
from fractions import Fraction

import av
import numpy as np


def make_webm(path, times, size=(320, 240), color=(128, 128, 128), noise=False) -> None:
    """Write a VP8 webm whose frames sit at the given pts (seconds, may be irregular, like a browser recording)."""
    w, h = size
    rng = np.random.default_rng(0)
    out = av.open(str(path), "w")
    stream = out.add_stream("libvpx", rate=30)
    stream.width, stream.height = w, h
    stream.pix_fmt = "yuv420p"
    stream.time_base = Fraction(1, 1000)
    for t in times:
        img = np.full((h, w, 3), color, np.uint8)
        if noise:
            img = rng.integers(0, 255, (h, w, 3), dtype=np.uint8)
        frame = av.VideoFrame.from_ndarray(img, format="rgb24")
        frame.pts = int(round(t * 1000))
        frame.time_base = Fraction(1, 1000)
        for pkt in stream.encode(frame):
            out.mux(pkt)
    for pkt in stream.encode():
        out.mux(pkt)
    out.close()
