"""Giao thức runner ↔ API qua unix socket: mỗi kết nối một yêu cầu và một trả lời, mỗi bên là một khung = 4 byte độ dài big-endian + JSON UTF-8.

Yêu cầu: job (xem `Job` trong plan) hoặc `{"op": "ping"}` → `{"ok": true, "workers": n, "busy": k}`.
Trả lời job: `JobResult`; hoặc `{"error": "..."}` khi job không hợp lệ / runner gặp lỗi. Khung sai (độ dài 0, quá `MAX_JOB_BYTES`, không phải
JSON object UTF-8, đứt giữa chừng) thì server đóng kết nối mà không trả lời. Chỉ stdlib.
"""
import json
import socket
import time

MAX_JOB_BYTES = 128 * 1024 * 1024  # trần khung yêu cầu
MAX_RESULT_BYTES = 512 * 1024 * 1024  # trần khung trả lời (JOB_OUTPUT_BUDGET của một job là 256 MB output)
_RECV_CHUNK = 1024 * 1024


class RunnerUnavailable(Exception):
    """Không tới được runner (không có socket, bị từ chối, không đủ quyền), runner đóng kết nối không trả lời / trả lỗi, hoặc quá hạn
    `timeout_s`. API đổi thành HTTP 503 để BE gửi `judge_error`."""


class FrameError(Exception):
    """Khung sai: độ dài 0 hoặc quá trần, đứt giữa chừng, không phải JSON object UTF-8."""


def encode(obj: object) -> bytes:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "replace")


def _send_body(sock: socket.socket, body: bytes) -> None:
    sock.sendall(len(body).to_bytes(4, "big"))
    sock.sendall(body)  # hai lần gửi: không sao chép khung lớn


def send_frame(sock: socket.socket, obj: object, max_bytes: int | None = None) -> None:
    body = encode(obj)
    limit = MAX_JOB_BYTES if max_bytes is None else max_bytes
    if len(body) > limit:
        raise ValueError(f"frame of {len(body)} bytes exceeds the {limit} byte limit")
    _send_body(sock, body)


def _recv_exact(sock: socket.socket, n: int, deadline: "float | None", idle_s: "float | None") -> bytearray:
    buf = bytearray(n)
    view, got = memoryview(buf), 0
    while got < n:
        timeout = idle_s
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise socket.timeout("frame read deadline exceeded")
            timeout = remaining if idle_s is None else min(remaining, idle_s)
        sock.settimeout(timeout)
        k = sock.recv_into(view[got : got + min(_RECV_CHUNK, n - got)])
        if k == 0:
            raise FrameError(f"connection closed after {got} of {n} bytes")
        got += k
    return buf


def recv_frame(sock: socket.socket, max_bytes: int, deadline: "float | None" = None, idle_s: "float | None" = None) -> dict:
    """Đọc một khung. Sai khung → FrameError; quá `deadline` (thời điểm monotonic) cho cả khung hoặc `idle_s` giữa hai lần nhận dữ liệu →
    socket.timeout; lỗi socket → OSError."""
    n = int.from_bytes(_recv_exact(sock, 4, deadline, idle_s), "big")
    if n == 0 or n > max_bytes:
        raise FrameError(f"bad frame length {n}")
    body = _recv_exact(sock, n, deadline, idle_s)
    try:
        obj = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError) as e:
        raise FrameError(f"frame is not UTF-8 JSON: {type(e).__name__}") from None
    if not isinstance(obj, dict):
        raise FrameError("frame is not a JSON object")
    return obj


def send_job(sock_path: str, job: dict, timeout_s: float) -> dict:
    """Gửi một job (hoặc `{"op": "ping"}`) tới runner và đợi trả lời, tổng thời gian không quá `timeout_s`.

    Ném RunnerUnavailable khi không kết nối được, runner đóng kết nối không trả lời, runner trả `{"error": ...}`, hoặc quá hạn.
    Job quá `MAX_JOB_BYTES` thì ném ValueError (lỗi của người gọi, trước khi kết nối).
    """
    body = encode(job)
    if len(body) > MAX_JOB_BYTES:
        raise ValueError(f"job of {len(body)} bytes exceeds the {MAX_JOB_BYTES} byte limit")
    deadline = time.monotonic() + timeout_s
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.settimeout(max(timeout_s, 0.001))
        try:
            s.connect(sock_path)
            _send_body(s, body)
            reply = recv_frame(s, MAX_RESULT_BYTES, deadline)
        except socket.timeout:
            raise RunnerUnavailable(f"runner did not answer within {timeout_s:g}s") from None
        except (OSError, FrameError) as e:
            raise RunnerUnavailable(f"runner unreachable: {type(e).__name__}: {e}") from e
    finally:
        s.close()
    if "error" in reply:
        raise RunnerUnavailable(f"runner rejected the job: {str(reply['error'])[:300]}")
    return reply
