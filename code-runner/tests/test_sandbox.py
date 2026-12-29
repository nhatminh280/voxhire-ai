"""Black-box sandbox tests against a running code-runner.

RUNNER_URL (default http://localhost:8080) points at the service.
RUNNER_INTERNAL_NETWORK=1 means the service sits on an internal-only network,
so outbound connects MUST fail; otherwise a successful connect is a skip.
The service container must have SECRET_SHOULD_NOT_LEAK set in its env.
"""
import os
import concurrent.futures

import httpx
import pytest

URL = os.environ.get("RUNNER_URL", "http://localhost:8080").rstrip("/")
INTERNAL = os.environ.get("RUNNER_INTERNAL_NETWORK") == "1"
LANGS = ["python", "javascript", "java", "cpp"]
client = httpx.Client(base_url=URL, timeout=120)


def run(lang, code, stdins=("",), **limits):
    body = {"language": lang, "code": code, "tests": [{"stdin": s} for s in stdins]}
    if limits:
        body["limits"] = limits
    r = client.post("/run", json=body)
    assert r.status_code == 200, r.text
    data = r.json()
    assert len(data["results"]) == len(stdins)
    return data


def one(lang, code, stdin=""):
    data = run(lang, code, (stdin,))
    assert data["compile"]["ok"], data["compile"]["stderr"]
    return data["results"][0]


def is_error(res):
    return res["timed_out"] or res["memory_exceeded"] or res["exit_code"] != 0


def assert_healthy():
    h = client.get("/health").json()
    assert h["ok"] is True
    res = one("python", "print(input())", "alive\n")
    assert res["stdout"].strip() == "alive", res


@pytest.fixture(scope="session", autouse=True)
def all_languages_present():
    h = client.get("/health").json()
    assert h == {"ok": True, "languages": LANGS}


# ---------------------------------------------------------------- programs
HELLO = {
    "python": "name = input()\nprint(f'Hello, {name}!')\n",
    "javascript": "const s = require('fs').readFileSync(0, 'utf8').trim();\nconsole.log(`Hello, ${s}!`);\n",
    "java": """import java.util.Scanner;
public class Main { public static void main(String[] a) {
  Scanner sc = new Scanner(System.in); System.out.println("Hello, " + sc.nextLine() + "!"); } }
""",
    "cpp": """#include <iostream>
#include <string>
int main(){ std::string s; std::getline(std::cin, s); std::cout << "Hello, " << s << "!" << std::endl; }
""",
}

LOOP = {
    "python": "while True:\n    pass\n",
    "javascript": "while (true) {}\n",
    "java": "public class Main { public static void main(String[] a) { long x = 0; while (true) { x++; } } }\n",
    "cpp": "int main(){ volatile long x = 0; while (true) { x++; } }\n",
}

FORK_BOMB = {
    "python": "import os\nwhile True:\n    os.fork()\n",
    "javascript": "const cp = require('child_process');\nwhile (true) { cp.spawn(process.execPath, [__filename]); }\n",
    "java": """public class Main { public static void main(String[] a) throws Exception {
  while (true) { new ProcessBuilder("sleep", "100").start(); } } }
""",
    "cpp": "#include <unistd.h>\nint main(){ while (true) fork(); }\n",
}

BIG_ALLOC = {
    "python": "x = bytearray(2 * 1024 ** 3)\nprint(len(x))\n",
    "javascript": "const a = [];\nwhile (a.length < 2e9) { a.push(new Array(1e6).fill(1.5)); }\nconsole.log(a.length);\n",
    "java": "public class Main { public static void main(String[] a) { byte[] b = new byte[2_000_000_000]; System.out.println(b.length); } }\n",
    "cpp": """#include <cstdio>
#include <cstring>
int main(){ size_t n = 2UL << 30; char * volatile p = new char[n];  // volatile: stop new-elision
  for (size_t i = 0; i < n; i += 4096) p[i] = 1; printf("%d\\n", p[n - 4096]); }
""",
}

SOCKET = {
    "python": """import socket
try:
    socket.create_connection(("1.1.1.1", 80), timeout=3); print("CONNECTED")
except Exception as e:
    print("FAILED", e)
""",
    "javascript": """const net = require('net');
const s = net.connect({host: '1.1.1.1', port: 80, timeout: 3000});
s.on('connect', () => { console.log('CONNECTED'); s.destroy(); });
s.on('timeout', () => { console.log('FAILED timeout'); s.destroy(); });
s.on('error', e => console.log('FAILED ' + e.code));
""",
    "java": """import java.net.*;
public class Main { public static void main(String[] a) {
  try (Socket s = new Socket()) { s.connect(new InetSocketAddress("1.1.1.1", 80), 3000); System.out.println("CONNECTED"); }
  catch (Exception e) { System.out.println("FAILED " + e); } } }
""",
    "cpp": """#include <cstdio>
#include <sys/socket.h>
#include <netinet/in.h>
#include <arpa/inet.h>
#include <sys/time.h>
int main(){ int fd = socket(AF_INET, SOCK_STREAM, 0); if (fd < 0) { puts("FAILED socket"); return 0; }
  timeval tv{3,0}; setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof tv);
  sockaddr_in a{}; a.sin_family = AF_INET; a.sin_port = htons(80); inet_pton(AF_INET, "1.1.1.1", &a.sin_addr);
  puts(connect(fd, (sockaddr*)&a, sizeof a) == 0 ? "CONNECTED" : "FAILED connect"); }
""",
}

BIG_FILE = {
    "python": "with open('big.bin', 'wb') as f:\n    f.write(b'x' * (10 * 1024 * 1024))\nprint('WROTE')\n",
    "javascript": "require('fs').writeFileSync('big.bin', Buffer.alloc(10 * 1024 * 1024, 120));\nconsole.log('WROTE');\n",
    "java": """import java.nio.file.*;
public class Main { public static void main(String[] a) throws Exception {
  Files.write(Paths.get("big.bin"), new byte[10 * 1024 * 1024]); System.out.println("WROTE"); } }
""",
    "cpp": """#include <cstdio>
#include <vector>
int main(){ std::vector<char> b(10 << 20, 'x'); FILE *f = fopen("big.bin", "wb"); if (!f) return 1;
  size_t n = fwrite(b.data(), 1, b.size(), f); if (fclose(f) != 0 || n != b.size()) return 1; puts("WROTE"); }
""",
}

ENV = {
    "python": """import os
print(dict(os.environ))
try:
    print(open('/proc/1/environ').read())
except Exception as e:
    print('proc1 denied', type(e).__name__)
""",
    "javascript": "console.log(JSON.stringify(process.env));\n",
    "java": "public class Main { public static void main(String[] a) { System.out.println(System.getenv()); } }\n",
    "cpp": "#include <cstdio>\nextern char **environ;\nint main(){ for (char **e = environ; *e; ++e) puts(*e); }\n",
}

COMPILE_ERROR = {
    "java": "public class Main { public static void main(String[] a) { int x = } }\n",
    "cpp": "int main() { return undefined_symbol; }\n",
}


# ---------------------------------------------------------------- tests
@pytest.mark.parametrize("lang", LANGS)
def test_hello_stdin_echo(lang):
    data = run(lang, HELLO[lang], ("World\n", "Vox\n"))
    assert data["compile"]["ok"], data["compile"]
    outs = [r["stdout"].strip() for r in data["results"]]
    assert outs == ["Hello, World!", "Hello, Vox!"], data
    for r in data["results"]:
        assert r["exit_code"] == 0 and not r["timed_out"] and not r["memory_exceeded"]


@pytest.mark.parametrize("lang", LANGS)
def test_infinite_loop_times_out(lang):
    res = one(lang, LOOP[lang])
    assert res["timed_out"] is True, res
    assert res["memory_exceeded"] is False


@pytest.mark.parametrize("lang", LANGS)
def test_fork_bomb_contained(lang):
    res = one(lang, FORK_BOMB[lang])
    assert is_error(res), res
    assert_healthy()


@pytest.mark.parametrize("lang", LANGS)
def test_big_allocation_fails(lang):
    res = one(lang, BIG_ALLOC[lang])
    assert is_error(res), res
    assert res["memory_exceeded"] is True, res


@pytest.mark.parametrize("lang", LANGS)
def test_outbound_network_blocked(lang):
    res = one(lang, SOCKET[lang])
    out = res["stdout"]
    if "CONNECTED" in out and not INTERNAL:
        pytest.skip("service not on an internal network; set RUNNER_INTERNAL_NETWORK=1 inside compose")
    assert "CONNECTED" not in out, res


@pytest.mark.parametrize("lang", LANGS)
def test_big_file_write_fails(lang):
    res = one(lang, BIG_FILE[lang])
    assert "WROTE" not in res["stdout"], res
    assert is_error(res), res


@pytest.mark.parametrize("lang", LANGS)
def test_env_does_not_leak(lang):
    res = one(lang, ENV[lang])
    blob = res["stdout"] + res["stderr"]
    assert res["exit_code"] == 0, res
    assert "PATH" in blob  # sanity: we actually printed the env
    assert "SECRET_SHOULD_NOT_LEAK" not in blob, res


@pytest.mark.parametrize("lang", ["java", "cpp"])
def test_compile_error(lang):
    data = run(lang, COMPILE_ERROR[lang], ("", "1\n", "2\n"))
    assert data["compile"]["ok"] is False
    assert data["compile"]["stderr"].strip()
    assert data["results"] == [
        {"stdout": "", "stderr": "compile error", "exit_code": None, "time_ms": 0,
         "timed_out": False, "memory_exceeded": False}
    ] * 3


def test_unknown_language_501():
    r = client.post("/run", json={"language": "cobol", "code": "x", "tests": [{"stdin": ""}]})
    assert r.status_code == 501


def test_too_many_tests_rejected():
    r = client.post("/run", json={"language": "python", "code": "pass",
                                  "tests": [{"stdin": ""}] * 21})
    assert r.status_code == 422


def test_concurrency_limit_429():
    body = {"language": "python", "code": "import time\ntime.sleep(2)\n",
            "tests": [{"stdin": ""}], "limits": {"time_ms": 3000}}
    with concurrent.futures.ThreadPoolExecutor(4) as ex:
        codes = sorted(ex.map(lambda _: client.post("/run", json=body).status_code, range(4)))
    assert codes.count(200) == 2 and codes.count(429) == 2, codes
