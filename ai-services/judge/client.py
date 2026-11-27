"""Client của API judge cho dây chuyền kiểm định (bank/) và ví dụ cho BE. Chỉ cần httpx; không import gì khác của judge.

    key = load_key("judge/.env.judge")
    judge = JudgeClient("http://127.0.0.1:8765", key)
    out = judge.run({...})            # POST /run, JSON như hợp đồng 7.1
    out = judge.run_stdin({...})      # POST /run_stdin (chỉ stack pipeline)
    judge.version()

Lỗi: `JudgeUnavailable` (503, không kết nối được, quá hạn) và `JudgeError` (mọi mã khác ngoài 200; `status`, `detail`). Thông điệp lỗi chỉ chứa mã
trạng thái và `detail` của server (422: chỉ `loc` + `type`), không bao giờ chứa khoá hay request.
"""
import json
from pathlib import Path

import httpx

# Hạn chờ một yêu cầu theo CÙNG công thức với hạn job của server (judge/api/service.py: job_timeout_s = Σ (time_limit_ms + 1000 ms) theo test + 20 s biên
# dịch + 30 s dự phòng), tính cho mọi job của yêu cầu, cộng một đệm. Nếu client bỏ sớm hơn server thì kết quả hợp lệ bị bỏ và khe của server vẫn bị giữ.
JOB_OVERHEAD_S = 50.0  # 20 s biên dịch / nạp + 30 s dự phòng mỗi job
CHECK_JOB_S = 2 * 60.0 + JOB_OVERHEAD_S  # checker custom: lô tối đa 60 s, rồi (nếu timeout / memory) pha chạy lại từng ca trong hạn tổng ≈ một hạn lô (service._run_check) + phần cộng thêm
MARGIN_S = 30.0
FALLBACK_TIMEOUT_S = 1800.0
SHORT_TIMEOUT_S = 30.0  # /version


def request_timeout_s(path: str, req: dict) -> float:
    """Hạn (giây) cho một yêu cầu POST `path` với thân `req`: server có thể dùng tới chừng này trước khi trả lời. /run chạy hai job (thăm dò + phần còn lại)
    và, với checker custom, thêm một job check."""
    try:
        per_test = float(req["time_limit_ms"]) / 1000 + 1.0
        total = per_test * len(req["tests"])
        if path == "/run":
            total += 2 * JOB_OVERHEAD_S + (CHECK_JOB_S if (req.get("checker") or {}).get("type") == "custom" else 0.0)
        else:
            total += JOB_OVERHEAD_S
        return total + MARGIN_S
    except (KeyError, TypeError, ValueError, AttributeError):
        return FALLBACK_TIMEOUT_S  # request hỏng: server sẽ trả 422 ngay


class JudgeError(Exception):
    def __init__(self, status: "int | None", detail: object = None):
        self.status, self.detail = status, detail
        super().__init__(f"judge returned HTTP {status}: {detail!r}" if status else f"judge unreachable: {detail}")


class JudgeUnavailable(JudgeError):
    """503 của API (runner sập / quá hạn), không kết nối được tới API, hoặc API không trả lời kịp `timeout_s`."""


class JudgeClient:
    def __init__(self, base_url: str, key: str, timeout_s: "float | None" = None):
        """`timeout_s=None` (mặc định): hạn chờ tính theo từng yêu cầu (`request_timeout_s`). Đặt số thì dùng số đó cho mọi yêu cầu (ghi đè)."""
        self.base_url = base_url.rstrip("/")
        self.timeout_s = timeout_s
        self._http = httpx.Client(base_url=self.base_url, headers={"X-Service-Key": key}, timeout=SHORT_TIMEOUT_S)

    def __repr__(self) -> str:
        return f"JudgeClient({self.base_url!r})"  # không có khoá

    def __enter__(self) -> "JudgeClient":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def close(self) -> None:
        self._http.close()

    def _call(self, method: str, path: str, body: "dict | None" = None) -> dict:
        seconds = self.timeout_s if self.timeout_s is not None else (request_timeout_s(path, body) if body is not None else SHORT_TIMEOUT_S)
        kwargs: dict = {"timeout": httpx.Timeout(seconds, connect=min(float(seconds), 10.0))}
        if body is not None:
            # UTF-8 thẳng, không khoảng trắng (ensure_ascii=True phình chữ không ASCII 6-12 lần: dễ chạm trần byte của server); surrogate lẻ vẫn được mã hoá
            # (surrogatepass) để server từ chối bằng 422 thay vì client ném UnicodeEncodeError
            kwargs["content"] = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "surrogatepass")
            kwargs["headers"] = {"Content-Type": "application/json"}
        try:
            r = self._http.request(method, path, **kwargs)
        except httpx.HTTPError as e:  # connect / read timeout / đứt kết nối
            raise JudgeUnavailable(None, type(e).__name__) from None
        try:
            payload = r.json()
        except ValueError:
            payload = None
        if r.status_code == 200 and isinstance(payload, dict):
            return payload
        detail = payload.get("detail") if isinstance(payload, dict) else None
        raise (JudgeUnavailable if r.status_code == 503 else JudgeError)(r.status_code, detail)

    def run(self, req: dict) -> dict:
        return self._call("POST", "/run", req)

    def run_stdin(self, req: dict) -> dict:
        return self._call("POST", "/run_stdin", req)

    def version(self) -> dict:
        return self._call("GET", "/version")


def load_key(path: "str | Path") -> str:
    """Đọc `JUDGE_KEY=...` từ file env (bỏ dòng trống / `#`, nhận `export `, bỏ ngoặc kép). Không log, không đưa nội dung file vào lỗi."""
    text = Path(path).read_text(encoding="utf-8")
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        name, sep, value = line.partition("=")
        if sep and name.strip() == "JUDGE_KEY":
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            if value.strip():
                return value.strip()
            break
    raise ValueError(f"no non-empty JUDGE_KEY in {path}")
