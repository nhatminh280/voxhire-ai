"""CPU guard for the int8 model: flag parsing and the load-time check."""

import pytest

AVX2_ONLY = "processor : 0\nflags : fpu sse4_2 avx avx2 avx512f fma\n"
VNNI_256 = "processor : 0\nflags : fpu sse4_2 avx avx2 avx_vnni fma\n"
VNNI_512 = "processor : 0\nflags\t\t: fpu avx512f avx512_vnni avx512bw\n"
NOT_A_VNNI = "processor : 0\nflags : fpu avx2 avx_vnni_int8 avx512_vnni_foo\n"
ARM = "processor : 0\nFeatures : fp asimd asimddp\n"


@pytest.fixture
def engine(vieneu_modules):
    return vieneu_modules[2]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (VNNI_256, True),
        (VNNI_512, True),
        (AVX2_ONLY, False),  # AVX2 / AVX-512F alone is not enough
        (NOT_A_VNNI, False),  # only the exact flags count, not look-alikes
        (ARM, False),
        ("", False),
    ],
)
def test_cpu_has_vnni_parses_the_flags_line(engine, text, expected):
    assert engine.cpu_has_vnni(text) is expected


def test_int8_without_vnni_refuses_to_load(engine):
    with pytest.raises(engine.UnsupportedCpuError):
        engine.check_cpu(AVX2_ONLY, precision="int8", allow_no_vnni=False)


def test_int8_with_vnni_loads(engine):
    engine.check_cpu(VNNI_256, precision="int8", allow_no_vnni=False)
    engine.check_cpu(VNNI_512, precision="int8", allow_no_vnni=False)


def test_override_allows_a_cpu_without_vnni(engine):
    engine.check_cpu(AVX2_ONLY, precision="int8", allow_no_vnni=True)


def test_fp32_does_not_need_vnni(engine):
    engine.check_cpu(AVX2_ONLY, precision="fp32", allow_no_vnni=False)


def test_unreadable_cpuinfo_does_not_block_the_load(engine):
    engine.check_cpu(None, precision="int8", allow_no_vnni=False)


def test_allow_no_vnni_comes_from_the_environment(engine, monkeypatch):
    monkeypatch.delenv("VIENEU_ALLOW_NO_VNNI", raising=False)
    assert engine.allow_no_vnni_from_env() is False
    monkeypatch.setenv("VIENEU_ALLOW_NO_VNNI", "1")
    assert engine.allow_no_vnni_from_env() is True
    monkeypatch.setenv("VIENEU_ALLOW_NO_VNNI", "0")
    assert engine.allow_no_vnni_from_env() is False


@pytest.mark.parametrize(
    ("value", "expected"),
    [(None, "cpu"), ("", "cpu"), ("cpu", "cpu"), ("cuda", "cuda"), ("GPU", "cuda"), ("cuda:0", "cuda")],
)
def test_device_comes_from_the_environment(engine, monkeypatch, value, expected):
    if value is None:
        monkeypatch.delenv("VIENEU_DEVICE", raising=False)
    else:
        monkeypatch.setenv("VIENEU_DEVICE", value)
    assert engine.device_from_env() == expected


class _FakeVieneu:
    """Stands in for ``vieneu.Vieneu``: records how it was built, speaks silence."""

    built: list[dict] = []

    def __init__(self, **kwargs):
        _FakeVieneu.built.append(kwargs)
        self.sample_rate = 48000
        self._preset_voices = {"Thiện Minh": object()}

    def resolve_voice_name(self, name):
        return "Thiện Minh"

    def infer_stream(self, text, voice, apply_watermark):
        yield [0.0] * 10


@pytest.fixture
def fake_vieneu(monkeypatch):
    import sys
    import types

    _FakeVieneu.built = []
    monkeypatch.setitem(sys.modules, "vieneu", types.SimpleNamespace(Vieneu=_FakeVieneu))
    return _FakeVieneu


def test_cuda_runs_pytorch_on_the_gpu_and_ignores_the_cpu_flags(engine, fake_vieneu, monkeypatch):
    monkeypatch.setattr(engine, "read_cpuinfo", lambda: AVX2_ONLY)  # would refuse int8 on the CPU
    eng = engine.VieneuEngine(device="cuda", precision="int8")
    assert fake_vieneu.built == [{"mode": "v3turbo", "device": "cuda", "backend": "pytorch"}]
    assert eng.device == "cuda"


def test_cpu_keeps_the_onnx_int8_path_and_its_guard(engine, fake_vieneu, monkeypatch):
    monkeypatch.setattr(engine, "read_cpuinfo", lambda: AVX2_ONLY)
    with pytest.raises(engine.UnsupportedCpuError):
        engine.VieneuEngine(device="cpu", precision="int8")
    monkeypatch.setattr(engine, "read_cpuinfo", lambda: VNNI_256)
    engine.VieneuEngine(device="cpu", precision="int8", threads=3)
    assert fake_vieneu.built == [
        {"mode": "v3turbo", "backend": "onnx", "precision": "int8", "threads": 3, "onnx_dir": None}
    ]
