"""Giao thức runner ↔ API qua unix socket: mỗi kết nối một yêu cầu và một trả lời, mỗi bên là một khung = 4 byte độ dài big-endian + JSON UTF-8.

Yêu cầu: job (xem `Job` trong plan; thêm tuỳ chọn `result_budget_bytes`: ngân sách byte của trả lời, runner dùng min(trường, 256 MiB))
hoặc `{"op": "ping"}` → `{"ok": true, "workers": n, "busy": k}`.
Trả lời job: `JobResult`; hoặc `{"error": "..."}` khi job không hợp lệ / runner gặp lỗi. Khung sai (độ dài 0, quá `MAX_JOB_BYTES`, không phải
JSON object UTF-8, đứt giữa chừng) thì server đóng kết nối mà không trả lời. Client không đóng nửa chiều sau khi gửi. Chỉ stdlib.

Mã hoá theo luồng: khung không bao giờ được dựng thành một chuỗi / bytes lớn. `iter_encoded` sinh JSON từng mảnh (chuỗi dài được cắt mỗi
`SLICE_CHARS` ký tự), `frame_length` cộng độ dài các mảnh (lượt 1) và `send_frame` gửi lại các mảnh đó (lượt 2). Lý do: một byte điều khiển
thành `\\u00XX` (6 byte) nên khung có thể gấp 6 lần dữ liệu; dựng nguyên khối thì đỉnh bộ nhớ là ~3 lần khung.
"""
import json
import socket
import time
from typing import Iterator

MAX_JOB_BYTES = 128 * 1024 * 1024  # trần khung yêu cầu
RESULT_BUDGET_BYTES = 256 * 1024 * 1024  # ngân sách byte đã mã hoá của một trả lời job (server tính từng test, test vượt → output_limit)
MAX_RESULT_BYTES = 512 * 1024 * 1024  # trần tuyệt đối của khung trả lời (server gửi; `send_job` thì dùng `reply_limit`, nhỏ hơn nhiều khi job khai ngân sách)
REPLY_SLACK_BYTES = 2 * 1024 * 1024  # dư trên ngân sách byte của job: phần khung ngoài `output` (id, trạng thái... của mỗi test, tối đa 2 000-10 000 test) mà ngân sách không tính hết
SLICE_CHARS = 1 << 20  # chuỗi dài được mã hoá từng lát chừng này ký tự
FLUSH_BYTES = 64 * 1024  # gộp các mảnh nhỏ thành một lần gửi
_RECV_CHUNK = 1024 * 1024


class RunnerUnavailable(Exception):
    """Không tới được runner (không có socket, bị từ chối, không đủ quyền), runner đóng kết nối không trả lời, hoặc quá hạn `timeout_s`.
    API đổi thành HTTP 503 để BE gửi `judge_error`."""


class RunnerRejected(RunnerUnavailable):
    """Runner trả `{"error": ...}`: job không hợp lệ hoặc runner gặp lỗi khi chạy nó. Là con của RunnerUnavailable (mặc định cũng là 503), nhưng
    phân biệt được với "runner sập" để log / báo lỗi cho đúng."""


class FrameError(Exception):
    """Khung sai: độ dài 0 hoặc quá trần, đứt giữa chừng, không phải JSON object UTF-8."""


def _string_body(s: str) -> bytes:
    return json.dumps(s, ensure_ascii=False)[1:-1].encode("utf-8", "replace")  # chuỗi lẻ surrogate → '?' (không phát sinh từ output đã decode)


def iter_encoded(obj: object) -> Iterator[bytes]:
    """JSON gọn (không khoảng trắng, không escape ký tự không phải ASCII) của `obj`, từng mảnh. Nối lại bằng đúng
    `json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")`."""
    if isinstance(obj, str):
        yield b'"'
        for i in range(0, len(obj), SLICE_CHARS):
            yield _string_body(obj[i : i + SLICE_CHARS])
        yield b'"'
    elif isinstance(obj, dict):
        yield b"{"
        for i, (k, v) in enumerate(obj.items()):
            if i:
                yield b","
            yield from iter_encoded(k if isinstance(k, str) else str(k))
            yield b":"
            yield from iter_encoded(v)
        yield b"}"
    elif isinstance(obj, (list, tuple)):
        yield b"["
        for i, v in enumerate(obj):
            if i:
                yield b","
            yield from iter_encoded(v)
        yield b"]"
    else:  # số, bool, None
        yield json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def frame_length(obj: object) -> int:
    """Độ dài (byte) của phần JSON của khung, không giữ gì trong bộ nhớ ngoài một mảnh."""
    return sum(len(c) for c in iter_encoded(obj))


def _send_obj(sock: socket.socket, obj: object, n: int) -> None:
    sock.sendall(n.to_bytes(4, "big"))
    sent, buf = 0, bytearray()
    for c in iter_encoded(obj):
        if len(c) >= FLUSH_BYTES:
            if buf:
                sock.sendall(buf)
                sent += len(buf)
                buf.clear()
            sock.sendall(c)
            sent += len(c)
        else:
            buf += c
            if len(buf) >= FLUSH_BYTES:
                sock.sendall(buf)
                sent += len(buf)
                buf.clear()
    if buf:
        sock.sendall(buf)
        sent += len(buf)
    if sent != n:  # đối tượng bị sửa giữa hai lượt: khung đã hỏng, không để bên kia đợi tiếp
        raise RuntimeError(f"frame length changed while sending ({sent} != {n})")


def send_frame(sock: socket.socket, obj: object, max_bytes: "int | None" = None) -> None:
    n = frame_length(obj)
    limit = MAX_JOB_BYTES if max_bytes is None else max_bytes
    if n > limit:
        raise ValueError(f"frame of {n} bytes exceeds the {limit} byte limit")
    _send_obj(sock, obj, n)


def encode(obj: object) -> bytes:
    return b"".join(iter_encoded(obj))


def _recv_exact(sock: socket.socket, n: int, deadline: "float | None", idle_s: "float | None") -> bytearray:
    """Nhận đúng n byte. Bộ đệm lớn dần theo dữ liệu thật đến, không cấp phát theo độ dài do bên kia khai trong header."""
    buf = bytearray()
    while len(buf) < n:
        timeout = idle_s
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise socket.timeout("frame read deadline exceeded")
            timeout = remaining if idle_s is None else min(remaining, idle_s)
        sock.settimeout(timeout)
        chunk = sock.recv(min(_RECV_CHUNK, n - len(buf)))
        if not chunk:
            raise FrameError(f"connection closed after {len(buf)} of {n} bytes")
        buf += chunk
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


def reply_limit(job: dict) -> int:
    """Trần khung trả lời mà client chịu nhận cho `job`: ngân sách byte của CHÍNH job (`result_budget_bytes`, runner dùng min(trường, 256 MiB); không khai hoặc không dùng được thì
    256 MiB) + `REPLY_SLACK_BYTES`; `ping` chỉ vài byte. Không còn 512 MiB: API (768 MiB) không được tin một header khai khung lớn hơn thứ nó đã xin."""
    if job.get("op") == "ping":
        return REPLY_SLACK_BYTES
    budget = job.get("result_budget_bytes")
    if isinstance(budget, bool) or not isinstance(budget, int) or budget < 1:
        budget = RESULT_BUDGET_BYTES
    return min(budget, RESULT_BUDGET_BYTES) + REPLY_SLACK_BYTES


def send_job(sock_path: str, job: dict, timeout_s: float) -> dict:
    """Gửi một job (hoặc `{"op": "ping"}`) tới runner và đợi trả lời, tổng thời gian không quá `timeout_s`.

    Ném RunnerRejected khi runner trả `{"error": ...}` (job không hợp lệ / lỗi khi chạy), và RunnerUnavailable (lớp cha) khi không kết nối được,
    runner đóng kết nối không trả lời hoặc quá hạn. Job quá `MAX_JOB_BYTES` thì ném ValueError (lỗi của người gọi, trước khi kết nối).
    """
    n = frame_length(job)
    if n > MAX_JOB_BYTES:
        raise ValueError(f"job of {n} bytes exceeds the {MAX_JOB_BYTES} byte limit")
    deadline = time.monotonic() + timeout_s
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.settimeout(max(timeout_s, 0.001))
        try:
            s.connect(sock_path)
            _send_obj(s, job, n)
            reply = recv_frame(s, reply_limit(job), deadline)
        except socket.timeout:
            raise RunnerUnavailable(f"runner did not answer within {timeout_s:g}s") from None
        except (OSError, FrameError) as e:
            raise RunnerUnavailable(f"runner unreachable: {type(e).__name__}: {e}") from e
    finally:
        s.close()
    if "error" in reply:
        raise RunnerRejected(f"runner rejected the job: {str(reply['error'])[:300]}")
    return reply
