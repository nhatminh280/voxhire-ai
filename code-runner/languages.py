"""Language table for the code runner.

Each entry: source file name, compile command (or None), run command, time
multiplier, memory override (MB, replaces the request's memory_mb), and the
RLIMIT_AS value to use (None = use the effective memory limit; a number = a
fixed large address-space cap for runtimes that reserve lots of virtual memory
up front — the JVM and V8 — where heap is bounded by a runtime flag instead).

Commands may contain "{memory_mb}" which is substituted at run time.
"""
from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class Language:
    file_name: str
    compile_cmd: Optional[list]
    run_cmd: list
    time_mult: float = 1.0
    memory_override_mb: Optional[int] = None
    address_space_mb: Optional[int] = None  # None -> effective memory limit


LANGUAGES = {
    "python": Language(
        file_name="main.py",
        compile_cmd=None,
        run_cmd=["python3", "main.py"],
    ),
    "javascript": Language(
        file_name="main.js",
        compile_cmd=None,
        run_cmd=["node", "--max-old-space-size={memory_mb}", "main.js"],
        address_space_mb=4096,
    ),
    "java": Language(
        file_name="Main.java",
        compile_cmd=["javac", "Main.java"],
        run_cmd=["java", "-Xmx192m", "-Xss64m", "-XX:+UseSerialGC",
                 "-XX:TieredStopAtLevel=1", "Main"],
        time_mult=2.0,
        memory_override_mb=384,
        address_space_mb=4096,
    ),
    "cpp": Language(
        file_name="main.cpp",
        compile_cmd=["g++", "-O2", "-std=c++17", "-o", "main", "main.cpp"],
        run_cmd=["./main"],
    ),
}
