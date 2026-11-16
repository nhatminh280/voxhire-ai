"""API judge (FastAPI): `POST /run`, `POST /run_stdin` (chỉ khi bật), `GET /health`, `GET /version`.

    python -m uvicorn judge.api.app:app_from_env --factory --host 0.0.0.0 --port 8000     # cấu hình qua biến môi trường, xem `config_from_env`

Thứ tự xử lý một yêu cầu POST (mỗi bước chỉ chạy khi bước trước qua):
  1. `X-Service-Key` (so sánh hằng thời gian) → 401. Kiểm TRƯỚC khi đọc body: người chưa có khoá không bắt API đệm 64 MB.
  2. `Content-Length` > trần byte (`JUDGE_MAX_BODY_BYTES`, mặc định 16 MiB; trần cứng của hợp đồng 64 MB) → 413 (chưa đọc gì).
  3. Xin một khe `JUDGE_API_CONCURRENCY` (asyncio.Semaphore). Khe được xin TRƯỚC khi đọc body để bộ nhớ của API bị chặn theo số khe: tối đa N body
     (+ bản parse, + trả lời runner) cùng lúc, hàng chờ chỉ là coroutine rỗng.
  4. Đọc body theo luồng (quá trần → 413) → (chỉ /run) số giá trị JSON `count(,) + count([) + count({)` > MAX_JSON_VALUES → 413, TRƯỚC khi parse →
     `json.loads` chặt + pydantic strict (422) → kiểm theo chữ ký (422) → chạy trong luồng (CPU nặng không chặn event loop).
Lỗi 422 chỉ có `loc` và `type`, không có `input` / `msg`. `/health` và `/version` không cần khoá và không chiếm khe.
"""
import asyncio
import hmac
import json
import os
import time
from dataclasses import dataclass
from typing import Callable, Mapping

from fastapi import FastAPI, Request, Response
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from judge import JUDGE_VERSION
from judge.jsonsize import MAX_BODY_VALUES, MAX_OUTPUT_VALUES, count_json_values
from judge.runner.protocol import RunnerRejected, RunnerUnavailable

from . import service
from .models import RunRequest, StdinRequest

HARD_MAX_BODY_BYTES = 64 * 1024 * 1024  # trần của hợp đồng 7.1: quá thì 413
DEFAULT_MAX_BODY_BYTES = 16 * 1024 * 1024  # mặc định của API (prod 768m); overlay pipeline đặt 8 MiB (4 yêu cầu cùng lúc trong 1536m)
MIN_MAX_BODY_BYTES = 1024
# Đếm `,` + `[` + `{` của body: số giá trị JSON, không phụ thuộc hình dạng body (đếm byte thì cạnh `[1,2],` tốn gấp ~10 lần số nguyên rời trên mỗi byte).
# Đo toàn đường POST /run (json.loads + model_validate + dựng stdin + chấm, gồm cả bản sao của TestClient), đỉnh RSS tăng thêm trên mỗi giá trị:
# cạnh `[1234,5678]` 66-68 B, `[7]` 58, `[1,2]` 41, chuỗi 2 ký tự 72, float 61, số 7 chữ số 64. Trần 4 triệu giá trị ⇒ ≤ ~290 MiB mỗi yêu cầu:
# prod 1 khe = 290 + nền ~60 = ~350 MiB trong 768m; pipeline 4 khe = 4 x 290 + 60 = ~1,2 GiB trong 1536m (body ≤ 8 MiB nên nhiều hình dạng còn thấp hơn).
MAX_JSON_VALUES = MAX_BODY_VALUES  # judge/jsonsize.py (stdlib): cùng quy tắc đếm với ngân sách output và với bộ chia lô của Task 6
BODY_READ_TIMEOUT_S = 120.0
MAX_CONCURRENCY = 32  # dưới số luồng mặc định của anyio (40): /health không bị đói luồng
DEFAULT_SOCKET = "/run/judge/runner.sock"
BUILD_JSON = "/opt/judge/BUILD.json"


@dataclass(frozen=True)
class Config:
    key: str
    socket: str
    allow_stdin: bool
    concurrency: int
    max_body_bytes: int = DEFAULT_MAX_BODY_BYTES


def config_from_env(env: Mapping[str, str]) -> Config:
    """JUDGE_KEY (bắt buộc, không rỗng), JUDGE_SOCKET, JUDGE_STDIN (0|1), JUDGE_API_CONCURRENCY (1..32, mặc định 1), JUDGE_MAX_BODY_BYTES (1024..64 MiB,
    mặc định 16 MiB). Sai → ValueError (app không khởi động)."""
    key = (env.get("JUDGE_KEY") or "").strip()
    if not key:
        raise ValueError("JUDGE_KEY is empty: refusing to start (create judge/.env.judge with judge/scripts/new-key.sh)")
    stdin = env.get("JUDGE_STDIN") or "0"
    if stdin not in ("0", "1"):
        raise ValueError(f"JUDGE_STDIN must be 0 or 1, got {stdin!r}")
    raw = env.get("JUDGE_API_CONCURRENCY") or "1"
    try:
        concurrency = int(raw)
    except ValueError:
        raise ValueError(f"JUDGE_API_CONCURRENCY must be an integer, got {raw!r}") from None
    if not 1 <= concurrency <= MAX_CONCURRENCY:
        raise ValueError(f"JUDGE_API_CONCURRENCY must be between 1 and {MAX_CONCURRENCY}, got {concurrency}")
    raw = env.get("JUDGE_MAX_BODY_BYTES") or str(DEFAULT_MAX_BODY_BYTES)
    try:
        max_body = int(raw)
    except ValueError:
        raise ValueError(f"JUDGE_MAX_BODY_BYTES must be an integer, got {raw!r}") from None
    if not MIN_MAX_BODY_BYTES <= max_body <= HARD_MAX_BODY_BYTES:
        raise ValueError(f"JUDGE_MAX_BODY_BYTES must be between {MIN_MAX_BODY_BYTES} and {HARD_MAX_BODY_BYTES}, got {max_body}")
    return Config(key, env.get("JUDGE_SOCKET") or DEFAULT_SOCKET, stdin == "1", concurrency, max_body)


def load_build_info(path: str = BUILD_JSON) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            info = json.load(f)
        return info if isinstance(info, dict) else {}
    except (OSError, ValueError):
        return {}


class BadJson(Exception):
    pass


def parse_json_body(body: bytes) -> object:
    """Body → đối tượng Python. UTF-8 chặt (json.loads(bytes) dùng `surrogatepass` nên để lọt surrogate lẻ dạng byte), NaN / Infinity / surrogate lẻ là lỗi."""
    try:
        return service.parse_text(body.decode("utf-8"))
    except (ValueError, RecursionError):  # UnicodeDecodeError, JSONDecodeError là con của ValueError
        raise BadJson from None


def _json(status: int, obj: object) -> Response:
    # ensure_ascii=False + replace: chuỗi có surrogate lẻ (từ `got` của ứng viên) không làm hỏng trả lời; đầu ra lớn không phình ×6 vì escape
    data = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "replace")
    return Response(content=data, status_code=status, media_type="application/json")


def _error(status: int, detail: str) -> Response:
    return _json(status, {"detail": detail})


def _authorized(request: Request, key: bytes) -> bool:
    for name, value in request.scope["headers"]:  # byte thô: header không phải ASCII không làm compare_digest ném TypeError
        if name == b"x-service-key":
            return hmac.compare_digest(value, key)
    return False


def create_app(
    runner: Callable[[dict], dict],
    key: str,
    allow_stdin: bool,
    *,
    concurrency: int = 1,
    max_body_bytes: int = DEFAULT_MAX_BODY_BYTES,
    max_json_values: int = MAX_JSON_VALUES,
    max_output_values: int = MAX_OUTPUT_VALUES,
    build_info: "dict | None" = None,
) -> FastAPI:
    if not isinstance(key, str) or not key.strip():
        raise ValueError("JUDGE_KEY is empty: refusing to start")
    if not isinstance(concurrency, int) or not 1 <= concurrency <= MAX_CONCURRENCY:
        raise ValueError(f"JUDGE_API_CONCURRENCY must be between 1 and {MAX_CONCURRENCY}")
    if not isinstance(max_body_bytes, int) or not 1 <= max_body_bytes <= HARD_MAX_BODY_BYTES:
        raise ValueError(f"max_body_bytes must be between 1 and {HARD_MAX_BODY_BYTES}")
    key_bytes = key.encode("utf-8")
    info = load_build_info() if build_info is None else build_info
    slots = asyncio.Semaphore(concurrency)
    app = FastAPI(title="voxhire-judge", docs_url=None, redoc_url=None, openapi_url=None)

    def handle(holder: list, model, semantic, process, summarize, count_values: bool) -> Response:
        """Chạy trong luồng: đếm giá trị → parse → kiểm → chấm. `holder` giữ body để thả nó ngay sau khi parse (body có thể tới 64 MB)."""
        t0 = time.monotonic()
        body = holder.pop()
        try:
            if count_values and count_json_values(body) > max_json_values:
                del body
                return _error(413, "request has too many JSON values")  # trước khi parse: chưa tốn bộ nhớ nào cho cây đối tượng
            try:
                obj = parse_json_body(body)
            except BadJson:
                return _invalid([{"loc": ["body"], "type": "json_invalid"}])
            finally:
                del body
            try:
                req = model.model_validate(obj)
            except ValidationError as e:
                errs = e.errors(include_url=False, include_context=False, include_input=False)
                return _invalid([{"loc": ["body", *service.safe_loc(x["loc"])], "type": x["type"]} for x in errs[: service.MAX_ERRORS]])
            finally:
                del obj  # cây JSON và cây của pydantic dùng chung các đối tượng con; bản sao danh sách ngoài cùng được thả
            errors = semantic(req)
            if errors:
                return _invalid(errors)
            out = process(req, runner, max_output_values)
            service.log(summarize(out, req.language, len(req.tests), time.monotonic() - t0))
            return _json(200, out)
        except service.JobTooLarge:
            service.log("job frame too large for the runner")
            return _error(413, "request too large for the runner")
        except RunnerRejected:  # trước RunnerUnavailable (lớp cha): job API dựng bị từ chối = lỗi của API
            service.log("runner rejected a job built by the API (bug)")
            return _error(500, "judge internal error")
        except RunnerUnavailable:
            service.log("runner unavailable")
            return _error(503, "judge runner unavailable")
        except Exception as e:  # noqa: BLE001  chỉ ghi tên lớp: thông điệp có thể chứa dữ liệu của người dùng
            service.log(f"internal error: {type(e).__name__}")
            return _error(500, "judge internal error")

    def _invalid(errors: list) -> Response:
        return _json(422, {"detail": errors[: service.MAX_ERRORS]})

    async def serve(request: Request, model, semantic, process, summarize, count_values: bool) -> Response:
        if not _authorized(request, key_bytes):
            return _error(401, "invalid or missing service key")
        declared = request.headers.get("content-length")
        if declared is not None and declared.isdigit() and int(declared) > max_body_bytes:
            return _error(413, "request body too large")
        async with slots:
            try:
                async with asyncio.timeout(BODY_READ_TIMEOUT_S):
                    chunks, total = [], 0
                    async for chunk in request.stream():
                        total += len(chunk)
                        if total > max_body_bytes:
                            return _error(413, "request body too large")
                        chunks.append(chunk)
            except TimeoutError:
                return _error(408, "request body not received in time")
            except Exception:  # noqa: BLE001  client bỏ đi giữa chừng
                return _error(400, "request body not received")
            holder = [b"".join(chunks)]
            chunks.clear()
            return await run_in_threadpool(handle, holder, model, semantic, process, summarize, count_values)

    @app.post("/run")
    async def run(request: Request) -> Response:
        return await serve(request, RunRequest, service.validate_run, service.process_run, service.summarize_run, True)

    if allow_stdin:

        @app.post("/run_stdin")
        async def run_stdin(request: Request) -> Response:
            return await serve(request, StdinRequest, service.validate_stdin, service.process_stdin, service.summarize_stdin, False)

    @app.get("/health")
    def health() -> Response:
        try:
            ok = runner({"op": "ping"}).get("ok") is True
        except Exception:  # noqa: BLE001
            ok = False
        return _json(200 if ok else 503, {"ok": ok, "runner": ok})

    @app.get("/version")
    def version() -> dict:
        toolchains = {k: info[k] for k in ("python", "node", "gcc", "java") if info.get(k)}
        return {"judge_version": JUDGE_VERSION, "build_id": info.get("build_id") or "dev", "toolchains": toolchains}

    return app


def app_from_env() -> FastAPI:
    """Nhà máy cho `uvicorn --factory`: đọc cấu hình từ môi trường (khoá từ env_file của compose)."""
    cfg = config_from_env(os.environ)
    return create_app(service.socket_runner(cfg.socket), cfg.key, cfg.allow_stdin, concurrency=cfg.concurrency, max_body_bytes=cfg.max_body_bytes)
