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


class JudgeError(Exception):
    def __init__(self, status: "int | None", detail: object = None):
        self.status, self.detail = status, detail
        super().__init__(f"judge returned HTTP {status}: {detail!r}" if status else f"judge unreachable: {detail}")


class JudgeUnavailable(JudgeError):
    """503 của API (runner sập / quá hạn), không kết nối được tới API, hoặc API không trả lời kịp `timeout_s`."""


class JudgeClient:
    def __init__(self, base_url: str, key: str, timeout_s: float = 1800):
        self.base_url = base_url.rstrip("/")
        self.timeout_s = timeout_s
        self._http = httpx.Client(
            base_url=self.base_url,
            headers={"X-Service-Key": key},
            timeout=httpx.Timeout(timeout_s, connect=min(float(timeout_s), 10.0)),
        )

    def __repr__(self) -> str:
        return f"JudgeClient({self.base_url!r})"  # không có khoá

    def __enter__(self) -> "JudgeClient":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def close(self) -> None:
        self._http.close()

    def _call(self, method: str, path: str, body: "dict | None" = None) -> dict:
        kwargs: dict = {}
        if body is not None:
            # ASCII-escape: chuỗi có surrogate lẻ hay NaN không làm hỏng việc mã hoá; server giải mã đúng
            kwargs = {"content": json.dumps(body).encode("ascii"), "headers": {"Content-Type": "application/json"}}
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
