# Orchestrator + Interview core (nhập từ đồ án)

## Nguồn

- Repo đồ án `adaptive-interview-agents`, commit `cead4bf`. Chép nguyên code, test, kịch bản;
  chỉ đổi import (`contracts` -> `app.contracts`, `orchestrator` -> `app.orchestrator`,
  `interview_agent` -> `app.agents.interview_core`, `llm` -> `app.llm`, `proctor` -> `app.proctor`,
  `tests` -> `test.orchestrator`) và đường dẫn.
- Quyết định của người dùng (2026-10-27): phần AI theo quy ước của đồ án, không theo quy ước code VoxHire.
- Luồng phỏng vấn hiện tại là luồng của đồ án: precheck -> quiz -> hỏi đáp (Q&A) -> bài code ->
  đánh giá -> báo cáo. Đây là luồng tạm cho tới khi người dùng chốt luồng cuối cùng với team.
- Repo đồ án là nơi lưu thiết kế, quyết định, benchmark. Ở VoxHire chỉ giữ code chạy được.

## Bố trí

| Thành phần | Đường dẫn trong `ai-services/` |
| --- | --- |
| Orchestrator (FSM, graph, runner, báo cáo, CLI) | `app/orchestrator/` |
| Adapter mock / live của Orchestrator | `app/orchestrator/adapters/{mock,live}/` |
| Hợp đồng dữ liệu (pydantic) | `app/contracts.py` |
| Interview core + guard | `app/agents/interview_core/` |
| Prompt của Interview / guard (theo phiên bản) | `app/agents/interview_core/prompt_files/` |
| Tầng LLM (client, budget, call log) | `app/llm/` |
| Proctor (episode) | `app/proctor/` |
| Cấu hình LLM | `../configs/llm.toml` (đổi gốc repo bằng `VOXHIRE_REPO_ROOT`) |
| Kịch bản | `scenarios/` |
| Corpus + rubric đánh giá | `evaluation/` |
| Test | `test/orchestrator/` (fixture: `test/orchestrator/fixtures/`) |

Thư mục prompt tên `prompt_files/` (không phải `prompts/`) để không trùng module `prompts.py`.
`LLM_CONFIG` vẫn ghi đè đường dẫn `llm.toml`.

## Chạy

Chạy từ `ai-services/`, dùng `.venv` (Python 3.12, `uv pip install -r requirements-dev.txt`).

```bash
.venv/bin/python -m pytest -q test/orchestrator      # 424 passed, 3 deselected (không cần mạng/key)
.venv/bin/python -m app.orchestrator.run --all --quiet   # 19 kịch bản, kỳ vọng 19 dòng ĐẠT
.venv/bin/python -m evaluation.corpus evaluation/corpus  # kiểm corpus, kỳ vọng OK
.venv/bin/python -m app.orchestrator.run --manual --level intern --variant V3          # chạy tay, agent giả lập
.venv/bin/python -m app.orchestrator.run --manual --live --level intern --variant V3   # chạy tay, agent thật
```

- Test mặc định `-m 'not live'` (đặt trong `pytest.ini`); 3 test `live` cần key trong `.env` gốc repo.
- Chạy test / CLI ghi `ai-services/logs/llm-calls.jsonl` (đã gitignore).
- `pytest -q` toàn bộ `ai-services/` đỏ từ trước khi nhập: 3 lỗi collect và 16 test fail ở
  `test/interview` và `test/planning`. Phần nhập không làm đổi kết quả của chúng.

## Trạng thái hiện tại

- Worker LiveKit đã nối với Orchestrator ở buổi `vi` (lát 1, xem mục "Chạy lát 1" bên dưới); chưa nối với backend, backend/frontend
  không sửa. Lát 2-3 sẽ nối tiếp.
- Ranh giới import: `app/orchestrator/` không import `interview_core`, trừ `adapters/live/` và
  `adapters/mock/interview.py` (dùng lại câu thoại scripted). Test:
  `test_orchestrator_never_imports_interview_core`.
- Dockerfile chỉ chép `app`, `mock`, `configs`: `scenarios/` và `evaluation/` không có trong image,
  nên CLI kịch bản và công cụ corpus chỉ chạy từ bản checkout.
- GitNexus: `npx gitnexus` chưa cài (không tải về), nên chưa chạy `analyze` / `detect_changes`.
  Thay đổi chỉ thêm file mới và sửa file cấu hình, không sửa symbol nào của VoxHire.

## Chạy lát 1

Lát 1 gắn Orchestrator vào buổi phỏng vấn **tiếng Việt**; BE/FE không sửa. Luồng đổi: `docs/orchestrator/lat-1-thay-doi-luong.md`;
hợp đồng API: `docs/orchestrator/hop-dong-api.md`; requirement cho infra: `docs/orchestrator/yeu-cau-infra.md`.

### Ba lớp

| Lớp | Là gì | Nằm ở |
|---|---|---|
| **Lõi** | FSM, graph, runner, Interview core + guard. Không biết VoxHire hay LiveKit. | `app/orchestrator/` (trừ `adapters/voxhire.py`), `app/agents/interview_core/` |
| **Tay chân** | Server HTTP của Orchestrator, và phía worker: client, driver, nhánh `vi` trong `agent.py`. | `app/orchestrator/serve.py`, `app/agents/interview/{agent,orchestrator_path}.py` |
| **Keo** | Bù cho phần VoxHire chưa có (K1-K4). Xoá được mà không động tới lõi; chỉ `serve.py` import. | `app/orchestrator/adapters/voxhire.py` |

### Chạy cục bộ

Cách 1, không Docker (từ `ai-services/`, cần Postgres nếu muốn lưu bền; bỏ `ORCHESTRATOR_DSN` thì dùng bộ nhớ, mất khi tắt):

```bash
cd ai-services
ORCHESTRATOR_VOXHIRE_GLUE=1 \
ORCHESTRATOR_DSN='postgresql://USER:PASS@localhost:5433/DB' \
OPENROUTER_API_KEY=... \
.venv/bin/python -m app.orchestrator.serve        # cổng 8002; kiểm: curl localhost:8002/health
```

Cách 2, Docker với file override cục bộ (`docker-compose.override.yml` ở gốc repo, **không commit**, nằm trong `.git/info/exclude`;
nội dung là khối trong `yeu-cau-infra.md`). Docker tự nạp nó cùng `docker-compose.yml`:

```bash
docker compose up -d --build orchestrator interview-agent   # cần .env có POSTGRES_*, OPENROUTER_API_KEY
```

Stack CPU: tên service (`postgres`, `interview-agent`) và network (`voxhire`) giống hệt nên override dùng được; vì có `-f` thì phải
liệt kê cả hai file:

```bash
docker compose -f docker-compose.cpu.yml -f docker-compose.override.yml up -d --build
```

Điều chỉnh: override không có `deploy.resources.limits`, nên `orchestrator` chạy không giới hạn CPU/RAM trong stack CPU (muốn
đặt thì thêm `cpus: "0.5"`, `memory: 512m`, như `yeu-cau-infra.md` mục 3). Stack CPU đòi `OPENAI_BASE_URL` trong `.env`. Chạy **một**
trong hai stack, không chạy cùng lúc (trùng container name, cổng). Stack GPU (`deploy/`) chưa có service này.

### Biến môi trường

| Biến | Phía | Ý nghĩa |
|---|---|---|
| `ORCHESTRATOR_PORT` | server | Cổng nghe, mặc định `8002` |
| `ORCHESTRATOR_HOST` | server | Địa chỉ nghe, mặc định `0.0.0.0` |
| `ORCHESTRATOR_DSN` | server | URL `postgresql://` (psycopg) tới Postgres của VoxHire; schema `orchestrator` tự tạo. Rỗng: `MemorySaver`, mất buổi khi restart. Mật khẩu có `@ : /` phải URL-encode |
| `ORCHESTRATOR_VOXHIRE_GLUE` | server | `1` bật keo K1-K4 và nhận `voxhire_detail`; khác `1` thì tắt |
| `OPENROUTER_API_KEY` | server | Khoá LLM (theo `configs/llm.toml`); chỉ trong `.env`, không commit |
| `ORCHESTRATOR_URL` | worker | Địa chỉ Orchestrator; mặc định `http://localhost:8002` (compose đặt `http://orchestrator:8002`) |

Phía worker còn các cài đặt trong `configs/ai-services.yml` (ghi đè bằng biến cùng tên viết hoa): `orchestrator_languages`,
`orchestrator_default_level`, `orchestrator_unreachable_s`.

### Công tắc ngôn ngữ, mất kết nối (SOW-08)

- `orchestrator_languages` (mặc định `["vi", "en"]`, task 3.17) là danh sách **tiền tố** ngôn ngữ đi qua Orchestrator: mọi ngôn
  ngữ của buổi. Câu thoại kịch bản có cả hai thứ tiếng; buổi AI-led đọc câu hỏi HR đã duyệt nên không cần LLM theo ngôn ngữ.
- Worker không bao giờ tự kết thúc buổi hay chuyển sang luồng cũ vì Orchestrator không gọi được (task 3.12). Worker vào phòng trước,
  rồi tạo buổi; mọi sự kiện mang dữ liệu được gửi lại với backoff 0,5 s → 30 s, cùng `event_id` (server chỉ áp một lần), đúng thứ tự.
  Mất kết nối quá `orchestrator_unreachable_s` (60 s) thì ứng viên thấy màn hình tạm dừng (`ui:paused {reason: connection}`); nối lại
  được thì `ui:resumed`.
- Ứng viên rớt mạng: worker ở lại phòng tới khi server nhắc HR (`notify_disconnect_s`, 10'), gửi một `tick` để nhắc đó đi, rồi rời phòng.
  Buổi vẫn ở `disconnected`; ứng viên vào lại thì backend gọi worker mới.
- Ngôn ngữ nào bị bỏ khỏi danh sách sẽ chạy luồng cũ (một LLM dẫn buổi) — luồng này sẽ bị xoá ở task 3.18.

### Keo K1-K4

Chi tiết, dữ liệu do keo tạo và giới hạn: `docs/orchestrator/hop-dong-api.md` §9.

| Keo | Làm gì | Xoá khi |
|---|---|---|
| K1 | Ghép JD/CV từ `position`, tóm tắt kế hoạch, `cv_fields`; cấp từ `level` hoặc `default_level` | B1 + B8 |
| K2 | Dùng đề code của VoxHire; số phút mặc định theo cấp | B3 |
| K3a | Tự gửi `precheck_result` (đạt, đồng ý ghi hình) khi ứng viên vào phòng lần đầu | F2 |
| K3b | Quiz vừa mở thì tự nộp, vào thẳng hỏi đáp | F3 |
| K4 | Buổi không có đề code VoxHire (cognitive): agent im lặng ở phần làm bài | F3 + D3 |

Mỗi buổi tạo qua keo ghi một dòng log cảnh báo `glue_notes interview_id=...`.

### Giới hạn lát 1

Đã biết và chấp nhận ở lát 1; mã R là mã trong rà soát lát 1.

- **Im lặng đo từ lúc sinh câu hỏi (R7):** đồng hồ nhắc im lặng tính từ lúc Orchestrator sinh câu hỏi, không phải lúc agent đọc xong,
  nên câu hỏi dài hoặc TTS chậm làm ứng viên có ít thời gian hơn danh nghĩa.
- **Ứng viên không quay lại:** buổi ở `disconnected` không hạn; nhắc HR chỉ đi khi còn worker gửi `tick` (worker ở lại 10' rồi
  gửi một `tick` trước khi rời phòng).
- **Câu chưa ai nghe (R15):** nếu một lời gọi HTTP quá thời gian, FSM có thể đã ghi nhận một câu hỏi mà ứng viên chưa hề nghe.
- **Proctoring ngắt lời agent (R19):** cảnh báo proctoring có thể cắt ngang câu agent đang nói.
- **Worker sập (R20):** thời gian worker không chạy vẫn trôi theo đồng hồ FSM (tính là đã qua).
- **Dữ liệu do keo tạo, không phải dữ liệu thật:** đồng ý ghi hình tự động (K3a), điểm quiz 0/N (K3b), JD/CV ghép từ bản tóm tắt (K1).
- **Buổi cognitive (K4):** agent im ~34' ở phần làm bài vì ứng viên không thấy đề nào.
- **Hẹn lại sau khi Orchestrator restart:** buổi mới dùng đề giả (mock), không còn đề VoxHire (đề chỉ gắn lúc tạo buổi).
- **Đường Postgres chưa thử trên DB thật:** `postgres_checkpointer` chưa chạy với Postgres thật (test chỉ dùng bộ nhớ/giả lập); lần chạy đầu cần theo dõi log khởi động.
- **§2.5(b) còn mở (D2):** số bài code và cách kết thúc phần làm bài chưa chốt với team.
