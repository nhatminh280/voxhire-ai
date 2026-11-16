"""Giới hạn tài nguyên và trần đọc pipe của runner. Chỉ stdlib."""
import math
from dataclasses import dataclass
from typing import Literal

MiB = 1024 * 1024

FSIZE_MB = 16
NOFILE = 64
STACK_MB = 256
AS_SLACK_MB = 128  # RLIMIT_AS = memory_mb + 128 (Python / C++)

COMPILE_TIME_MS = 20_000
COMPILE_MEMORY_MB = 1024
COMPILE_NOFILE = 256  # javac / g++ mở nhiều file hơn một lời giải

OUTPUT_CAP_STDIN = 64 * MiB  # stdout của chương trình stdin
OUTPUT_CAP_FUNCTION = 16 * MiB  # fd 3 của harness function
STDOUT_TOTAL_CAP = 64 * MiB  # chế độ function: stdout chỉ giữ đuôi, nhưng nuốt quá ngần này thì kill
STDOUT_TAIL = 2 * 1024
STDERR_TAIL = 8 * 1024
STDERR_TOTAL_CAP = 64 * MiB
JOB_OUTPUT_BUDGET = 256 * MiB  # tổng `output` runner giữ lại cho một job (chỉ tính test `ok`); vượt thì test đó là `output_limit`


@dataclass(frozen=True)
class Limits:
    time_ms: int  # wall; runner kill cả nhóm tiến trình khi hết
    memory_mb: int  # ngưỡng báo `memory` (rss) và cơ sở của -Xmx / --max-old-space-size / RLIMIT_AS
    as_mb: int | None  # RLIMIT_AS; None = không đặt (Node, Java)
    fsize_mb: int
    nofile: int
    stack_mb: int
    policy: Literal["exec", "compile"]

    @property
    def cpu_s(self) -> int:
        """RLIMIT_CPU = ceil(time_limit/1000) + 1 giây."""
        return math.ceil(self.time_ms / 1000) + 1


def run_limits(time_ms: int, memory_mb: int, with_as: bool) -> Limits:
    """Giới hạn khi chạy một test. `with_as`: Python / C++ đặt RLIMIT_AS = memory_mb + 128; Node / Java không."""
    return Limits(
        time_ms=time_ms,
        memory_mb=memory_mb,
        as_mb=memory_mb + AS_SLACK_MB if with_as else None,
        fsize_mb=FSIZE_MB,
        nofile=NOFILE,
        stack_mb=STACK_MB,
        policy="exec",
    )


def compile_limits() -> Limits:
    return Limits(
        time_ms=COMPILE_TIME_MS,
        memory_mb=COMPILE_MEMORY_MB,
        as_mb=None,  # JVM/g++ mapping lớn mà thưa; trần thực là rss + wall + RLIMIT_CPU
        fsize_mb=FSIZE_MB * 8,  # binary / .class có thể vài chục MB
        nofile=COMPILE_NOFILE,
        stack_mb=STACK_MB,
        policy="compile",
    )
