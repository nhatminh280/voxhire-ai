# GreenTemis Backend

`backend/` là API trung tâm của GreenTemis Agent. Service này giữ trạng thái chính của hệ thống: user HR, buổi phỏng vấn, CV, kế hoạch phỏng vấn, room LiveKit, transcript, assignment, recording, proctoring events và report.

Backend không tự chạy LLM. Khi cần AI, nó gọi `ai-services` qua REST; khi cần realtime, nó gọi LiveKit API để cấp token, dispatch Interview Agent và gửi data message tới room.

## Use Case

- HR đăng ký/đăng nhập bằng JWT.
- HR tạo interview link từ CV, JD, vị trí, yêu cầu bổ sung, ngôn ngữ và slot hẹn.
- Backend trích xuất CV, gọi Planning Agent và Assignment Agent, lưu plan/assignment vào Postgres.
- Backend cấp LiveKit join token cho candidate và dispatch `interview-agent` khi candidate vào room.
- Frontend/agent đồng bộ transcript, code, Sandpack files, cognitive answers và kết quả chạy code.
- Backend nhận proctoring events từ browser, log lại và broadcast cho agent trong room.
- Backend upload CV, recording và report PDF lên MinIO/S3-compatible storage.
- Backend gọi Inspector Agent khi interview kết thúc và phát SSE khi report sẵn sàng.
- HR xem danh sách interview, tải report PDF và mở hồ sơ candidate.

## Tech Stack

| Nhóm | Công nghệ |
| --- | --- |
| API | Python 3.12, FastAPI, Uvicorn |
| Config | pydantic-settings, YAML config, `.env.{DEPLOY_ENV}` |
| Database | PostgreSQL, SQLAlchemy 2 async, asyncpg |
| Auth | JWT bằng `python-jose`, password hash bằng bcrypt |
| Realtime | LiveKit API: access token, room data, agent dispatch |
| File/CV | `pypdf`, `python-docx`, S3-compatible storage qua boto3 |
| Logging | ClickHouse qua `clickhouse-connect`, activity/conversation logs |
| HTTP client | httpx |
| Test | pytest, pytest-asyncio/httpx qua requirements dev |

## Kiến Trúc Backend

![Sơ đồ tương tác Backend với các service bên ngoài](../assets/backend-service-interactions.svg)

Pipeline tạo interview:

```text
POST /api/v1/interviews/generate-link
  -> đọc CV upload
  -> extract CV fields/text
  -> gọi Planning Agent và Assignment Agent song song
  -> tạo room_name + meeting_url
  -> lưu Interview vào Postgres
  -> trả link cho HR
```

Pipeline candidate join:

```text
GET /api/v1/interviews/{id}/join-token
  -> kiểm tra slot open/expired
  -> tạo LiveKit access token
  -> dispatch interview-agent nếu chưa có agent trong room
  -> chuyển status scheduled -> in_progress
```

Pipeline kết thúc:

```text
POST /api/v1/interviews/{id}/end
  -> chuyển status -> evaluating
  -> chạy Inspector Agent ở background
  -> lưu report/report_path khi xong
  -> phát SSE report_ready
```

## API Chính

| Method | Path | Mục đích |
| --- | --- | --- |
| `GET` | `/api/v1/health` | Liveness probe |
| `POST` | `/api/v1/auth/register` | Tạo HR user và trả JWT |
| `POST` | `/api/v1/auth/login` | Đăng nhập HR |
| `GET` | `/api/v1/auth/me` | Lấy user hiện tại |
| `GET` | `/api/v1/interviews/slots` | Lấy slot trống |
| `POST` | `/api/v1/interviews/generate-link` | CV + JD -> plan + assignment + meeting link |
| `GET` | `/api/v1/interviews` | Danh sách interview của HR hoặc service caller |
| `GET` | `/api/v1/interviews/{id}` | Chi tiết interview |
| `GET` | `/api/v1/interviews/{id}/join-token` | Token LiveKit cho candidate/agent |
| `POST` | `/api/v1/interviews/{id}/end` | Kết thúc và bắt đầu evaluation |
| `GET` | `/api/v1/interviews/{id}/report` | Lấy report JSON |
| `GET` | `/api/v1/interviews/{id}/report.pdf` | Tải report PDF |
| `GET` | `/api/v1/interviews/{id}/events` | SSE report lifecycle |
| `POST` | `/api/v1/interviews/{id}/proctor-event` | Nhận tín hiệu proctoring |
| `POST` | `/api/v1/interviews/{id}/generate-assignment` | Tạo lại assignment |
| `POST` | `/api/v1/interviews/{id}/submit-assignment` | Nộp bài coding/cognitive/sandbox |
| `POST` | `/api/v1/interviews/{id}/code-assist` | Gọi AI coding assistant |
| `GET` | `/api/v1/candidate/{candidate_id}` | Hồ sơ đầy đủ của candidate |

Swagger UI: <http://localhost:8000/docs>

## Cấu Hình

Thứ tự ưu tiên cấu hình:

```text
biến môi trường > .env.{DEPLOY_ENV} > configs/backend-services.yml
```

`configs/backend-services.yml` chỉ chứa giá trị không secret. Các secret như database URL, JWT secret, LiveKit secret, MinIO key và ClickHouse password phải lấy từ env file hoặc biến môi trường.

Biến quan trọng:

| Biến | Vai trò |
| --- | --- |
| `DEPLOY_ENV` | Chọn `.env.dev` hoặc `.env.prod` cho backend |
| `DATABASE_URL` | Async PostgreSQL DSN |
| `JWT_SECRET` | Ký access token HR |
| `INTERNAL_SERVICE_KEY` | Cho phép ai-services gọi endpoint cần quyền service |
| `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET` | Cấp token và dispatch agent |
| `AI_SERVICE_URL` | Base URL của ai-services |
| `MINIO_*` | S3-compatible storage cho CV, recording, report |
| `CLICKHOUSE_*` | Log hệ thống và testcase |

## Chạy Local

Khởi động hạ tầng từ repo root:

```bash
docker compose up -d postgres livekit minio clickhouse ai-services
```

Chạy backend native:

```bash
cd backend
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cd ..
uvicorn backend.app.main:app --reload --port 8000
```

Hoặc chạy bằng Docker Compose:

```bash
docker compose up -d --build backend
```

## Test

```bash
cd backend
pip install -r requirements-dev.txt
python -m pytest
```

Một số test API cần Postgres test database khả dụng qua `TEST_DATABASE_URL`.

## Cấu Trúc Thư Mục

```text
backend/
├── app/
│   ├── main.py
│   ├── config.py
│   ├── api/
│   ├── models/
│   ├── schemas/
│   ├── services/
│   ├── databases/
│   ├── common/
│   └── utils/
├── test/
├── requirements.txt
├── requirements-dev.txt
└── Dockerfile
```

## Ghi Chú Phát Triển

- Backend không import model từ `ai-services`; khi đổi schema assignment/plan/evaluation cần cập nhật cả hai phía.
- MinIO và ClickHouse là optional khi dev: app vẫn start, nhưng chức năng liên quan sẽ degrade.
- Endpoint dùng cho cả HR và service nên dùng `require_hr_or_service` để chấp nhận JWT hoặc `X-Service-Key`.
- `run-code` hiện chỉ hỗ trợ Python MVP và chạy subprocess với timeout.
- Report generation chạy background; frontend nên theo dõi `/events` thay vì chờ `/end` trả report ngay.
