# chép từ evaluation/stt/run_groq.py @ 001df4b, không sửa logic
"""Gọi Whisper qua endpoint OpenAI-compatible (Groq): transcribe, _multipart, _retry_after, read_env."""
import json
import mimetypes
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

STT_DIR = Path(__file__).resolve().parent  # ở bản gốc là evaluation/stt; cùng độ sâu nên parents[2] vẫn là gốc repo
REPO_ROOT = STT_DIR.parents[2]
MAX_429_ATTEMPTS = 14  # (Claude chọn)
MAX_OTHER_ATTEMPTS = 5  # (Claude chọn)


def read_env(keys: tuple[str, ...]) -> dict[str, str]:
    """Parse KEY=VALUE lines from the repo-root .env (no shell sourcing; values may contain '>')."""
    vals = {}
    for line in (REPO_ROOT / ".env").read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            if k.strip() in keys:
                vals[k.strip()] = v.strip().strip('"').strip("'")
    missing = [k for k in keys if not vals.get(k)]
    if missing:
        sys.exit(f"missing in .env: {', '.join(missing)}")
    return vals


def _multipart(fields: dict[str, str], file_path: Path) -> tuple[bytes, str]:
    boundary = uuid.uuid4().hex
    parts = []
    for k, v in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    ctype = mimetypes.guess_type(file_path.name)[0] or "audio/wav"
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{file_path.name}"\r\n'
                 f"Content-Type: {ctype}\r\n\r\n".encode() + file_path.read_bytes() + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def _retry_after(headers, attempt: int) -> float:
    try:
        ra = float(headers.get("retry-after", ""))
    except ValueError:
        ra = 0.0
    return min(max(ra + 0.5, 2.0 ** min(attempt, 6)), 900.0)


def transcribe(base_url: str, key: str, model: str, path: Path, prompt: str | None) -> tuple[dict, float, int]:
    """POST one file; returns (json, latency of the successful call, number of 429s).
    Raises RuntimeError (without request details) when retries are exhausted."""
    fields = {"model": model, "language": "vi", "temperature": "0", "response_format": "verbose_json"}
    if prompt:
        fields["prompt"] = prompt
    body, ctype = _multipart(fields, path)
    n429, other = 0, 0
    while True:
        req = urllib.request.Request(
            f"{base_url.rstrip('/')}/audio/transcriptions", data=body, method="POST",
            headers={"Authorization": "Bearer " + key, "Content-Type": ctype, "User-Agent": "voxhire-stt-bench/1.0"})
        t0 = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                data = json.loads(r.read())
            return data, time.perf_counter() - t0, n429
        except urllib.error.HTTPError as e:
            if e.code == 429 and n429 < MAX_429_ATTEMPTS:
                wait = _retry_after(e.headers, n429)
                n429 += 1
                print(f"  429, waiting {wait:.0f}s (retry {n429})", flush=True)
                time.sleep(wait)
                continue
            if e.code >= 500 and other < MAX_OTHER_ATTEMPTS:
                other += 1
                time.sleep(2.0 ** other)
                continue
            raise RuntimeError(f"HTTP {e.code}: {e.read()[:200].decode(errors='replace')}") from None
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            if other < MAX_OTHER_ATTEMPTS:
                other += 1
                time.sleep(2.0 ** other)
                continue
            raise RuntimeError(f"network error: {type(e).__name__}") from None
