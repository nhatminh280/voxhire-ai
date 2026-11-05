"""Pure helpers for the ASR benchmark recorder (no Gradio, no network).

Everything here is testable without a browser or a real microphone.
"""

from __future__ import annotations

import hmac
import json
import math
import os
import shutil
import subprocess
import threading
import wave
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
ASR_FIX_DIR = HERE.parent
KIT_FILE = ASR_FIX_DIR / "kit" / "cau-ghi-am.jsonl"
DEFAULT_DATA_DIR = ASR_FIX_DIR / "data"

SPEAKERS = ("nguoi1", "nguoi2", "nguoi3")
SET_ALL = "50 câu (ngắn + dài)"
SET_SHORT = "40 câu ngắn"
SET_LONG = "10 câu dài"
SETS = (SET_ALL, SET_SHORT, SET_LONG)

MIN_DURATION_S = 0.5
TARGET_SR = 16000
SILENT_PEAK_DBFS = -50.0  # below this nothing was captured at all
QUIET_PEAK_DBFS = -20.0
QUIET_RMS_DBFS = -42.0
CLIP_LEVEL = 0.99
CLIP_RATIO = 0.0005  # share of samples at/near full scale
FLOOR_DBFS = -120.0

VERDICT_OK = "Ổn"
VERDICT_QUIET = "Quá nhỏ — nói to hơn hoặc lại gần mic"
VERDICT_CLIPPED = "Bị rè/quá to"
VERDICT_SILENT = "Không nghe thấy tiếng — kiểm tra micro đã bật và đã cho phép trình duyệt dùng chưa"
VERDICT_SHORT = "Bản ghi quá ngắn"

_META_LOCK = threading.Lock()


class RecordingError(Exception):
    """Raised when a recording cannot be accepted (message is user-facing)."""


@dataclass(frozen=True)
class Levels:
    """Duration and level statistics of one clip."""

    duration_s: float
    peak_dbfs: float
    rms_dbfs: float
    clip_ratio: float


# ----------------------------------------------------------------- kit / sets


def load_items(path: Path = KIT_FILE) -> list[dict]:
    """Load the benchmark items from the kit JSONL (order preserved)."""
    items = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                items.append(json.loads(line))
    return items


def select_items(items: list[dict], set_name: str) -> list[dict]:
    """Return the items of the chosen set, keeping kit order."""
    if set_name == SET_ALL:
        return list(items)
    if set_name == SET_SHORT:
        return [i for i in items if i["id"].startswith("s")]
    if set_name == SET_LONG:
        return [i for i in items if i["id"].startswith("l")]
    raise ValueError("unknown set")


# --------------------------------------------------------------- access code


def check_code(expected: str | None, given: str | None) -> bool:
    """True when no code is required, or the given code matches."""
    if not expected:
        return True
    return hmac.compare_digest(
        (given or "").strip().encode("utf-8"), expected.strip().encode("utf-8")
    )


# ------------------------------------------------------------------- levels


def _to_dbfs(value: float) -> float:
    if value <= 0:
        return FLOOR_DBFS
    return max(FLOOR_DBFS, 20.0 * math.log10(value))


def compute_levels(samples: np.ndarray, sample_rate: int) -> Levels:
    """Duration, peak and RMS (dBFS) of float samples in [-1, 1]."""
    x = np.asarray(samples, dtype=np.float64)
    if x.ndim > 1:
        x = x.mean(axis=1)
    if x.size == 0:
        return Levels(0.0, FLOOR_DBFS, FLOOR_DBFS, 0.0)
    abs_x = np.abs(x)
    peak = float(abs_x.max())
    rms = float(np.sqrt(np.mean(x * x)))
    clip_ratio = float(np.mean(abs_x >= CLIP_LEVEL))
    return Levels(
        duration_s=round(x.size / sample_rate, 3),
        peak_dbfs=round(_to_dbfs(peak), 1),
        rms_dbfs=round(_to_dbfs(rms), 1),
        clip_ratio=clip_ratio,
    )


def verdict(levels: Levels) -> tuple[str, str]:
    """Plain verdict for a clip: (code, Vietnamese text)."""
    if levels.peak_dbfs < SILENT_PEAK_DBFS:
        return "silent", VERDICT_SILENT
    if levels.duration_s < MIN_DURATION_S:
        return "short", VERDICT_SHORT
    if levels.clip_ratio >= CLIP_RATIO:
        return "clipped", VERDICT_CLIPPED
    if levels.peak_dbfs < QUIET_PEAK_DBFS or levels.rms_dbfs < QUIET_RMS_DBFS:
        return "quiet", VERDICT_QUIET
    return "ok", VERDICT_OK


def read_wav(path: str | Path) -> tuple[np.ndarray, int]:
    """Read a 16-bit PCM WAV into float samples (mono mix) and its rate."""
    with wave.open(str(path), "rb") as wf:
        sr = wf.getframerate()
        channels = wf.getnchannels()
        width = wf.getsampwidth()
        raw = wf.readframes(wf.getnframes())
    if width != 2:
        raise RecordingError("Định dạng âm thanh không đọc được.")
    data = np.frombuffer(raw, dtype="<i2").astype(np.float64) / 32768.0
    if channels > 1:
        data = data.reshape(-1, channels).mean(axis=1)
    return data, sr


# ------------------------------------------------------------------- ffmpeg


def ffmpeg_path() -> str:
    """Locate the ffmpeg binary."""
    found = shutil.which("ffmpeg")
    if found:
        return found
    if os.path.exists("/usr/bin/ffmpeg"):
        return "/usr/bin/ffmpeg"
    raise RecordingError("Máy chủ chưa có ffmpeg.")


def convert_to_wav16k(src: str | Path, dst: str | Path) -> None:
    """Convert any audio file to 16 kHz mono 16-bit PCM WAV."""
    cmd = [
        ffmpeg_path(), "-y", "-v", "error", "-nostdin",
        "-i", str(src),
        "-vn", "-ac", "1", "-ar", str(TARGET_SR),
        "-c:a", "pcm_s16le", "-f", "wav",
        str(dst),
    ]  # fmt: skip
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=120)
    except subprocess.TimeoutExpired as exc:
        raise RecordingError("Chuyển đổi âm thanh quá lâu, thử lại.") from exc
    if proc.returncode != 0 or not Path(dst).exists():
        raise RecordingError("Không đọc được file ghi âm, hãy ghi lại.")


def analyze_file(src: str | Path, work_dir: Path) -> Levels:
    """Convert a clip to a temp WAV in work_dir and measure it (not kept)."""
    work_dir.mkdir(parents=True, exist_ok=True)
    tmp = work_dir / f".probe_{os.getpid()}_{threading.get_ident()}.wav"
    try:
        convert_to_wav16k(src, tmp)
        samples, sr = read_wav(tmp)
        return compute_levels(samples, sr)
    finally:
        tmp.unlink(missing_ok=True)


# -------------------------------------------------------------------- meta


def speaker_dir(data_dir: Path, speaker: str) -> Path:
    """Directory of one speaker; rejects anything but the known codes."""
    if speaker not in SPEAKERS:
        raise RecordingError("Mã người nói không hợp lệ.")
    return Path(data_dir) / speaker


def wav_name(speaker: str, item_id: str) -> str:
    """File name of one recording: <speaker>_<id>.wav."""
    return f"{speaker}_{item_id}.wav"


def load_meta(meta_path: Path) -> dict[str, dict]:
    """Read meta.jsonl into {id: row}; unreadable lines are skipped."""
    rows: dict[str, dict] = {}
    if not Path(meta_path).exists():
        return rows
    with open(meta_path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict) and "id" in row:
                rows[row["id"]] = row
    return rows


def upsert_meta(meta_path: Path, row: dict) -> None:
    """Append the row, or replace the existing row with the same id."""
    meta_path = Path(meta_path)
    with _META_LOCK:
        rows = load_meta(meta_path)
        rows[row["id"]] = row  # dict keeps first-insert position on replace
        tmp = meta_path.with_suffix(".jsonl.tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            for r in rows.values():
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        os.replace(tmp, meta_path)


def recorded_ids(data_dir: Path, speaker: str) -> set[str]:
    """Ids with a meta row and an existing WAV for this speaker."""
    sdir = speaker_dir(data_dir, speaker)
    meta = load_meta(sdir / "meta.jsonl")
    return {
        i for i, row in meta.items() if (sdir / row.get("file", "")).is_file()
    }


def first_unrecorded_index(ids: list[str], recorded: set[str]) -> int | None:
    """Index of the first id without a recording, or None when all done."""
    for idx, item_id in enumerate(ids):
        if item_id not in recorded:
            return idx
    return None


# -------------------------------------------------------------------- save


def save_recording(
    src: str | Path,
    speaker: str,
    item_id: str,
    data_dir: Path,
    user_agent: str | None = None,
    now: datetime | None = None,
) -> tuple[dict, str]:
    """Validate, convert and store one recording.

    Returns (meta row, verdict code); the code lets the UI warn about
    "quiet"/"clipped" takes that were still accepted.

    Overwrites the previous take of the same item. Raises RecordingError
    (with a user-facing message) when the clip is too short or silent; in
    that case any previous take is left untouched.
    """
    sdir = speaker_dir(data_dir, speaker)
    sdir.mkdir(parents=True, exist_ok=True)
    name = wav_name(speaker, item_id)
    final = sdir / name
    tmp = sdir / f".{name}.{threading.get_ident()}.tmp.wav"
    try:
        convert_to_wav16k(src, tmp)
        samples, sr = read_wav(tmp)
        levels = compute_levels(samples, sr)
        code, text = verdict(levels)
        if code in ("silent", "short"):
            raise RecordingError(text + ". Hãy ghi lại câu này.")
        os.replace(tmp, final)
    finally:
        tmp.unlink(missing_ok=True)
    row = {
        "id": item_id,
        "file": name,
        "duration_s": round(levels.duration_s, 2),
        "peak_dbfs": levels.peak_dbfs,
        "rms_dbfs": levels.rms_dbfs,
        "recorded_at": (now or datetime.now().astimezone()).isoformat(
            timespec="seconds"
        ),
    }
    if user_agent:
        row["user_agent"] = user_agent
    upsert_meta(sdir / "meta.jsonl", row)
    return row, code
