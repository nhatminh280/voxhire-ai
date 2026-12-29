"""The real VieNeu-TTS engine behind ``app.py``.

Two ways to run it, picked by ``VIENEU_DEVICE``:

- ``cpu`` (default, ``Dockerfile``): ONNX, int8, torch-free; needs AVX-VNNI.
- ``cuda`` (the ``Dockerfile`` image): PyTorch on an NVIDIA GPU (fp16 on cards
  without bfloat16, e.g. Turing). The CPU flags do not matter then.

Kept out of ``app.py`` so the HTTP layer can be tested without the model.
Everything is configured through environment variables (see README).
"""

import logging
import os
from typing import Iterator

import numpy as np

logger = logging.getLogger("tts-vieneu")

DEFAULT_VOICE = "Thiện Minh"
_VNNI_FLAGS = frozenset({"avx512_vnni", "avx_vnni"})


class UnsupportedCpuError(RuntimeError):
    """The int8 model would run, but produce garbled speech, on this CPU."""


def cpu_has_vnni(cpuinfo: str) -> bool:
    """True when a ``/proc/cpuinfo`` text lists ``avx512_vnni`` or ``avx_vnni``.

    Exact tokens of the first ``flags`` line only (look-alikes such as
    ``avx_vnni_int8`` do not count). An ARM ``Features`` line has neither flag.
    """
    for line in cpuinfo.splitlines():
        key, _, value = line.partition(":")
        if key.strip() == "flags":
            return not _VNNI_FLAGS.isdisjoint(value.split())
    return False


def read_cpuinfo() -> str | None:
    try:
        with open("/proc/cpuinfo", encoding="utf-8") as fh:
            return fh.read()
    except OSError:
        return None  # not Linux: cannot tell


def check_cpu(cpuinfo: str | None, *, precision: str, allow_no_vnni: bool) -> None:
    """Refuse to load the int8 model on a CPU without VNNI.

    int8 on AVX2-only CPUs "babbles" (upstream docs) while the service would
    still report ready and the worker would never fail over, so the load fails
    loudly instead; ``/health`` then stays 503 and the worker uses gTTS.
    ``VIENEU_ALLOW_NO_VNNI=1`` overrides. An unreadable cpuinfo does not block.
    """
    if precision != "int8" or allow_no_vnni or cpuinfo is None:
        return
    if not cpu_has_vnni(cpuinfo):
        logger.error(
            "int8 needs AVX-VNNI or AVX512-VNNI and this CPU has neither; "
            "refusing to load (VIENEU_ALLOW_NO_VNNI=1 overrides)"
        )
        raise UnsupportedCpuError("CPU has no VNNI; int8 speech would be garbled")


def allow_no_vnni_from_env() -> bool:
    return os.environ.get("VIENEU_ALLOW_NO_VNNI", "").strip().lower() in (
        "1", "true", "yes", "on",
    )


def device_from_env() -> str:
    """``VIENEU_DEVICE``: ``cuda`` (also ``gpu``) runs on the GPU; anything else, or unset, is ``cpu``."""
    value = os.environ.get("VIENEU_DEVICE", "").strip().lower()
    return "cuda" if value in ("cuda", "gpu") or value.startswith("cuda:") else "cpu"


def default_threads() -> int:
    """ONNX Runtime threads: logical CPUs / 4 (physical cores / 2), at least 1.

    Logical CPUs honour the container's cpuset. Physical cores are assumed to be
    half of them (SMT-2); on a hybrid CPU that undercounts (the dev i5 has 14
    physical of 20 logical, giving 5 threads, not 7), which measured fine.
    """
    logical = len(os.sched_getaffinity(0))
    return max(1, logical // 2 // 2)


class VieneuEngine:
    """Loads VieNeu once and streams 48 kHz float32 audio per request."""

    def __init__(
        self,
        *,
        backend: str = "onnx",
        precision: str = "int8",
        threads: int = 0,
        voice: str = DEFAULT_VOICE,
        onnx_dir: str | None = None,
        allow_no_vnni: bool = False,
        device: str = "cpu",
    ) -> None:
        from vieneu import Vieneu  # heavy import: only when really loading

        if device == "cuda":
            # PyTorch on the GPU; precision / threads / VNNI are CPU (ONNX) settings
            backend, precision, threads = "pytorch", "fp16", 0
            self.tts = Vieneu(mode="v3turbo", device="cuda", backend="pytorch")
        else:
            check_cpu(
                read_cpuinfo(), precision=precision, allow_no_vnni=allow_no_vnni
            )
            self.tts = Vieneu(
                mode="v3turbo",
                backend=backend,
                precision=precision,
                threads=threads,
                onnx_dir=onnx_dir,
            )
        self.device = device
        self.sample_rate = int(self.tts.sample_rate)
        resolved = self.tts.resolve_voice_name(voice)
        if resolved is None:
            raise ValueError(f"unknown default voice {voice!r}")
        self.default_voice = resolved
        self._by_lower = {n.lower(): n for n in self.tts._preset_voices}
        # Warm-up: the first synthesis pays one-off allocation costs.
        for _ in self.tts.infer_stream("Xin chào.", voice=resolved, apply_watermark=False):
            pass
        logger.info(
            "VieNeu loaded: device=%s backend=%s precision=%s threads=%s rate=%d voice=%s",
            device, backend, precision, threads or "engine-default", self.sample_rate, resolved,
        )

    @classmethod
    def from_env(cls) -> "VieneuEngine":
        threads = int(os.environ.get("VIENEU_THREADS") or 0) or default_threads()
        return cls(
            device=device_from_env(),
            backend=os.environ.get("VIENEU_BACKEND", "onnx"),
            precision=os.environ.get("VIENEU_PRECISION", "int8"),
            threads=threads,
            voice=os.environ.get("VIENEU_VOICE", DEFAULT_VOICE),
            onnx_dir=os.environ.get("VIENEU_ONNX_DIR") or None,
            allow_no_vnni=allow_no_vnni_from_env(),
        )

    def resolve_voice(self, name: str) -> str | None:
        """Canonical preset name for ``name`` (alias or any casing), else None."""
        resolved = self.tts.resolve_voice_name(name)
        return resolved or self._by_lower.get(name.lower())

    def stream(self, text: str, voice: str) -> Iterator[np.ndarray]:
        """Yield float32 mono chunks at ``sample_rate`` as VieNeu generates them."""
        for chunk in self.tts.infer_stream(text, voice=voice, apply_watermark=False):
            if chunk is not None and len(chunk):
                yield np.asarray(chunk, dtype=np.float32)
