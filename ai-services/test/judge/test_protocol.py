"""`judge.runner.protocol.send_job`: trần khung trả lời theo ngân sách của CHÍNH job (M6 của review cuối). Chạy trên host (chỉ stdlib), socket unix thật trong thư mục tạm."""
import os
import shutil
import socket
import tempfile
import threading

import pytest

from judge.runner import protocol
from judge.runner.protocol import REPLY_SLACK_BYTES, RESULT_BUDGET_BYTES, RunnerUnavailable, reply_limit, send_job

MiB = 1024 * 1024


class OneShotServer:
    """Nhận một kết nối: đọc khung yêu cầu rồi gửi `reply` (bytes thô, tuỳ ý: kể cả header khai khung khổng lồ)."""

    def __init__(self, reply: bytes):
        self.dir = tempfile.mkdtemp(prefix="jp-")
        self.path = os.path.join(self.dir, "s.sock")
        self.srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.srv.bind(self.path)
        self.srv.listen(1)
        self.reply = reply
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self) -> None:
        conn, _ = self.srv.accept()
        with conn:
            try:
                n = int.from_bytes(conn.recv(4), "big")
                got = 0
                while got < n:
                    got += len(conn.recv(min(1 << 20, n - got)))
                conn.sendall(self.reply)
            except OSError:
                pass

    def close(self) -> None:
        self.srv.close()
        shutil.rmtree(self.dir, ignore_errors=True)


@pytest.fixture
def serve():
    servers: list = []

    def make(reply: bytes) -> OneShotServer:
        servers.append(OneShotServer(reply))
        return servers[-1]

    yield make
    for s in servers:
        s.close()


def frame(body: bytes) -> bytes:
    return len(body).to_bytes(4, "big") + body


def test_reply_limit_follows_the_jobs_own_budget():
    assert reply_limit({"result_budget_bytes": 32 * MiB}) == 32 * MiB + REPLY_SLACK_BYTES
    assert reply_limit({"result_budget_bytes": 1 * MiB}) == 1 * MiB + REPLY_SLACK_BYTES
    assert reply_limit({}) == RESULT_BUDGET_BYTES + REPLY_SLACK_BYTES  # không khai: ngân sách mặc định của runner
    assert reply_limit({"result_budget_bytes": 10**12}) == RESULT_BUDGET_BYTES + REPLY_SLACK_BYTES  # runner dùng min(trường, 256 MiB)
    for bad in (0, -5, True, "7", None, 1.5):  # không dùng được: runner cũng bỏ qua / từ chối; client rơi về trần mặc định
        assert reply_limit({"result_budget_bytes": bad}) == RESULT_BUDGET_BYTES + REPLY_SLACK_BYTES
    assert reply_limit({"op": "ping"}) == REPLY_SLACK_BYTES  # ping trả vài chục byte
    assert reply_limit({"result_budget_bytes": 32 * MiB}) < protocol.MAX_RESULT_BYTES // 8  # không còn 512 MiB cho job API-built


def test_send_job_refuses_a_reply_header_above_the_jobs_budget(serve, monkeypatch):
    # runner hỏng / giả mạo khai khung 100 MiB cho job chỉ xin 1 MiB: bị từ chối ở header, không đọc (không cấp phát) thân
    seen = {}
    real = protocol.recv_frame

    def spy(sock, max_bytes, deadline=None, idle_s=None):
        seen["max"] = max_bytes
        return real(sock, max_bytes, deadline, idle_s)

    monkeypatch.setattr(protocol, "recv_frame", spy)
    srv = serve((100 * MiB).to_bytes(4, "big"))
    with pytest.raises(RunnerUnavailable, match="bad frame length"):
        send_job(srv.path, {"mode": "check", "result_budget_bytes": 1 * MiB}, timeout_s=5)
    assert seen["max"] == 1 * MiB + REPLY_SLACK_BYTES


def test_send_job_still_accepts_a_reply_within_budget_plus_slack(serve):
    body = b'{"ok":true,"pad":"' + b"x" * (1 * MiB) + b'"}'  # 1 MiB + một chút: trong budget 1 MiB + dư
    srv = serve(frame(body))
    assert send_job(srv.path, {"mode": "check", "result_budget_bytes": 1 * MiB}, timeout_s=5)["ok"] is True


def test_send_job_without_a_budget_keeps_the_runner_ceiling(serve):
    srv = serve((RESULT_BUDGET_BYTES + REPLY_SLACK_BYTES + 1).to_bytes(4, "big"))
    with pytest.raises(RunnerUnavailable, match="bad frame length"):
        send_job(srv.path, {"mode": "stdin"}, timeout_s=5)
