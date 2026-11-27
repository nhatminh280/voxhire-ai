"""Cấu hình chung của tests_sandbox (chạy trong container của scripts/test-sandbox.sh)."""
import os

import pytest


@pytest.fixture(scope="session", autouse=True)
def _socket_dir_locked_like_production():
    """test-sandbox.sh mount tmpfs /run/judge thuộc uid runner (0770) để test dựng được thư mục socket tạm. Ở production runner
    khoá nó 0550 ngay sau khi bind; giữ trạng thái đó cho mọi test khác (ví dụ test_execute kiểm ứng viên không ghi được vào đó).
    test_server mở khoá có chủ đích quanh lúc tạo / xoá thư mục socket tạm."""
    try:
        os.chmod("/run/judge", 0o550)
    except OSError:
        pass
    yield
