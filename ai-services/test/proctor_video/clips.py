"""Synthetic clips for the video tests: generated with PyAV, never real candidate media."""
from fractions import Fraction

import av
import numpy as np

AUDIO_RATE = 48000  # Opus' native rate; the audio given to make_webm must be at this rate


def make_webm(path, times, size=(320, 240), color=(128, 128, 128), noise=False, audio=None) -> None:
    """Write a VP8 webm whose frames sit at the given pts (seconds, may be irregular, like a browser recording).

    `color` is an RGB tuple, or a function of the frame time returning one (so a test can script the picture).
    `audio`: optional int16 mono PCM at AUDIO_RATE, written as an Opus track starting at pts 0."""
    w, h = size
    rng = np.random.default_rng(0)
    out = av.open(str(path), "w")
    stream = out.add_stream("libvpx", rate=30)
    stream.width, stream.height = w, h
    stream.pix_fmt = "yuv420p"
    stream.time_base = Fraction(1, 1000)
    astream = out.add_stream("libopus", rate=AUDIO_RATE, layout="mono") if audio is not None else None
    for t in times:
        rgb = color(t) if callable(color) else color
        img = np.full((h, w, 3), rgb, np.uint8)
        if noise:
            img = rng.integers(0, 255, (h, w, 3), dtype=np.uint8)
        frame = av.VideoFrame.from_ndarray(img, format="rgb24")
        frame.pts = int(round(t * 1000))
        frame.time_base = Fraction(1, 1000)
        for pkt in stream.encode(frame):
            out.mux(pkt)
    for pkt in stream.encode():
        out.mux(pkt)
    if astream is not None:
        n = 960  # 20 ms, one Opus frame
        for i in range(0, len(audio) - n + 1, n):
            af = av.AudioFrame.from_ndarray(audio[None, i:i + n], format="s16", layout="mono")
            af.sample_rate = AUDIO_RATE
            af.pts = i
            for pkt in astream.encode(af):
                out.mux(pkt)
        for pkt in astream.encode():
            out.mux(pkt)
    out.close()


def voice(seconds: float, f0: float = 120.0, rate: int = AUDIO_RATE, seed: int = 0) -> np.ndarray:
    """Synthetic speech-like sound as int16 mono PCM: 120-280 ms "syllables" (a glottal pulse train at about f0, shaped by
    three vowel-like resonances that change each syllable) with short gaps. Silero takes this for speech (a steady tone or a
    plain harmonic buzz it does not), without any real voice."""
    rng = np.random.default_rng(seed)
    vowels = [(700, 1200, 2600), (300, 2300, 3000), (350, 800, 2500), (500, 1800, 2500), (700, 1000, 2400)]
    out, total = [], 0.0
    while total < seconds:
        d = rng.uniform(0.12, 0.28)
        n = int(d * rate)
        t = np.arange(n) / rate
        f = f0 * rng.uniform(0.85, 1.2) * (1 + 0.1 * (t / d - 0.5))
        src = np.diff(np.floor(np.cumsum(f) / rate), prepend=0).astype(float)
        freqs = np.fft.rfftfreq(n, 1 / rate)
        gain = np.zeros_like(freqs)
        for fc, bw in zip(vowels[rng.integers(len(vowels))], (90, 110, 160)):
            gain += 1 / (1 + ((freqs - fc) / bw) ** 2)
        y = np.fft.irfft(np.fft.rfft(src) * gain, n) * np.hanning(n) ** 0.5
        out.append(y / np.abs(y).max())
        out.append(np.zeros(int(rng.uniform(0.02, 0.08) * rate)))
        total += d + 0.05
    y = np.concatenate(out)[: int(seconds * rate)]
    y = y + 0.005 * rng.standard_normal(len(y))
    return (y / np.abs(y).max() * 8000).astype(np.int16)


def silence(seconds: float, rate: int = AUDIO_RATE) -> np.ndarray:
    return np.zeros(int(rate * seconds), np.int16)
