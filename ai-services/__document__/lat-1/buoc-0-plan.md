# Chuyển code đồ án sang VoxHire — bước 0 (chuyển một lần, chưa nối) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Đưa toàn bộ code chạy được của đồ án (Orchestrator, Interview Agent thật + rào, lớp gọi LLM, Proctor gộp đợt, contracts, kịch bản, test) vào `VoxHire/ai-services/` trên nhánh `feat/ai-orchestrator`, xanh đủ như ở repo đồ án, **không đổi hành vi nào của VoxHire**.

**Architecture:** Chép một lần (plain copy, ghi rõ commit nguồn `cead4bf` của `<source-repo-owner>/adaptive-interview-agents`), đặt các gói dưới `ai-services/app/`, đổi import sang gốc `app.`, sửa các chỗ tìm đường dẫn file, gộp dependency vào `ai-services/requirements.txt`. Chưa nối Orchestrator với backend / worker giọng nói (đó là lát 1–3).

**Tech Stack:** Python 3.12, pytest 8.3.4 (của VoxHire), pydantic 2.14.0, langgraph 1.2.14, openai 3.36.1, httpx 0.28.1; VoxHire: FastAPI, Microsoft Agent Framework, livekit-agents 1.6.

**Spec:** Quyết định của người dùng 2026-10-27 (ghi ở `docs/HANDOFF.md` §2 mục MỚI NHẤT): thay dần phần AI của VoxHire bằng Orchestrator, đủ phạm vi, xong trước cuối tháng 11; Orchestrator nằm trong `ai-services`, chạy thành process riêng từ cùng image (lát 2); không sửa `main` của VoxHire. So sánh kiến trúc: `voxhire-vs-thesis.md` (scratchpad phiên 2026-10-27; tóm tắt trong HANDOFF).

## Global Constraints

- Mọi thay đổi ở `~/Desktop/VoxHire` trên nhánh `feat/ai-orchestrator` tạo từ `origin/main` (`ac76344`). **Không commit, không merge vào `main`. Không push** (controller hỏi người dùng sau).
- Không sửa file sẵn có của VoxHire ngoài: `ai-services/requirements.txt`, `ai-services/requirements-dev.txt`, `ai-services/pytest.ini`, `ai-services/README.md` (thêm một mục), và `.gitignore` nếu cần. Không đụng `backend/`, `frontend/`, `deploy/`, `docker-compose*.yml`, `ai-services/Dockerfile`.
- Không sửa `~/Desktop/GreenAI-Temis`. Repo đồ án `~/Desktop/adaptive-interview-agents` chỉ đọc (là nguồn chép).
- `AGENTS.md` của VoxHire yêu cầu GitNexus: nếu lệnh `npx gitnexus` chạy được thì chạy `npx gitnexus analyze` rồi `detect_changes` trước commit và ghi kết quả vào report; không chạy được thì ghi rõ lý do. Bước 0 chỉ thêm file mới và sửa 4 file cấu hình nêu trên, không sửa symbol nào của VoxHire.
- Key không bao giờ vào log / output / file commit. Bí mật nằm ở `.env` gốc repo (quy ước VoxHire); test mặc định không cần mạng hay key (`-m 'not live'`).
- JSON tiếng Việt `ensure_ascii=False`; giữ nguyên nội dung, comment, tên hàm của code đồ án — chỉ đổi import và đường dẫn.
- Commit trailer: `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`.

## Bố trí (người dùng duyệt plan = duyệt bảng này)

| Đồ án (`adaptive-interview-agents@cead4bf`) | VoxHire | Import mới |
|---|---|---|
| `contracts.py` | `ai-services/app/contracts.py` | `app.contracts` |
| `orchestrator/` | `ai-services/app/orchestrator/` | `app.orchestrator` |
| `adapters/` (`mock/`, `live/`) | `ai-services/app/orchestrator/adapters/` | `app.orchestrator.adapters` |
| `interview_agent/` | `ai-services/app/agents/interview_core/` (cạnh worker giọng nói `app/agents/interview/`, không đụng nó) | `app.agents.interview_core` |
| `prompts/` (`interview/v5,v6,v7`, `guard/v1`) | `ai-services/app/agents/interview_core/prompts/` (nằm trong `app/` để Dockerfile sẵn có tự chép vào image) | — |
| `llm/` | `ai-services/app/llm/` (không đụng `app/infra/llm/` của VoxHire) | `app.llm` |
| `proctor/` | `ai-services/app/proctor/` | `app.proctor` |
| `configs/llm.toml` | `configs/llm.toml` (gốc VoxHire, cạnh `ai-services.yml`; Dockerfile sẵn có chép `configs/`) | — |
| `scenarios/` | `ai-services/scenarios/` | — |
| `evaluation/corpus.py`, `evaluation/corpus/`, `rubric.md`, `cau-hoi-ngo-ngan.md` | `ai-services/evaluation/` | `evaluation` |
| `tests/` | `ai-services/test/orchestrator/` | — |
| `evaluation/benchmark/vong-3/prompt-v5/` (chỉ dùng làm mốc cho một test) | `ai-services/test/orchestrator/fixtures/bench-prompt-v5/` | — |

**Không chuyển** (ở lại repo đồ án làm lưu trữ): `docs/`, `contexte/`, `livrables/`, `evaluation/benchmark/` (trừ fixture trên), `logs/`, `MAP.md`, `CLAUDE.md`.

## Đối chiếu với VoxHire trước khi code (controller, 2026-10-27)

Đã `git fetch`: `main` = `origin/main` = `ac76344`, không có nhánh khác. Đã đọc `ai-services/app` (7.589 dòng) và worker phỏng vấn.

- Mọi `__init__.py` của VoxHire trống → đặt `app/agents/interview_core/` **cạnh** `app/agents/interview/` (worker LiveKit) để không đụng worker; lát 1 mới nối hai bên.
- VoxHire dùng `app/schemas/` cho model I/O của API; `contracts.py` của đồ án là contract nội bộ giữa Orchestrator và agent → để riêng `app/contracts.py`.
- Test helper của đồ án là gói `tests` (`tests.factories`, `tests.llm_fakes`, `tests.test_llm_client`) → đổi thành `test.orchestrator.…` (VoxHire có `ai-services/test/__init__.py`, `pythonpath = .`).
- **Người dùng (2026-10-27): "phần AI mình sẽ toàn quyền nên không cần phải theo bên voxhire code".** Code AI giữ quy ước của đồ án (comment tiếng Việt, cấu trúc gói, `llm.toml`, cách test); chỉ cần không làm hỏng phần còn lại của VoxHire.
- VoxHire cấu hình bằng `configs/ai-services.yml` + pydantic-settings; đồ án dùng `configs/llm.toml` → giữ `llm.toml` (theo câu trên).
- Worker VoxHire phỏng vấn được cả tiếng Anh và tiếng Việt (`language`); Interview core của đồ án chỉ có prompt và luật từ khoá tiếng Việt → **câu hỏi thiết kế cho lát 1**, không ảnh hưởng bước 0.
- GitNexus CLI chưa cài trên máy (`npx --no-install gitnexus` lỗi); không tự tải gói npm → ghi lý do trong report.

## Review Focus

1. **Đường dẫn file theo vị trí mới:** thư mục prompt (`interview_core/prompts.py`), thư mục kịch bản (`orchestrator/run.py`, các test), `configs/llm.toml` — phải đúng cả khi chạy từ `ai-services/` lẫn trong image (`/app`, `VOXHIRE_REPO_ROOT=/app`). Mặc định `llm.toml` = `Path(os.environ.get("VOXHIRE_REPO_ROOT", <gốc repo suy từ __file__>)) / "configs" / "llm.toml"`, vẫn ưu tiên tham số rồi `LLM_CONFIG` như cũ.
2. **Ranh giới import:** test cũ "`orchestrator/` không import `interview_agent/`" phải chuyển thành "`app/orchestrator/` (trừ `adapters/live/`) không import `app.agents.interview_core`" và vẫn đỏ được khi vi phạm.
3. **Không làm hỏng VoxHire:** bộ test sẵn có của `ai-services` (`app/test`, `test/interview`, `test/planning`) cho đúng số pass như trước khi chuyển; `from app.main import app` vẫn import được.
4. **Dependency:** `openai==3.36.1` mới ghim ảnh hưởng mọi agent VoxHire — `uv pip compile` của file mới phải giải được và giữ `agent-framework`, `livekit-agents~=1.5`, `mcp<2`.
5. **pytest 8.3.4 thay 9.1.1** và `asyncio_mode = auto` của VoxHire: test đồ án (đồng bộ) phải pass y nguyên, không bỏ hay sửa kỳ vọng nào.

---

### Task 1: Chuyển code và xanh đủ trong VoxHire

**Files:** tạo mọi đích trong bảng Bố trí; sửa `ai-services/requirements.txt`, `ai-services/requirements-dev.txt`, `ai-services/pytest.ini`.

- [ ] **Step 1: Mốc trước khi chuyển.** `git -C ~/Desktop/VoxHire checkout -b feat/ai-orchestrator origin/main`. Tạo môi trường `ai-services/.venv` bằng `uv venv --python 3.12` + `uv pip install -r requirements-dev.txt` (đã bị `.gitignore` bỏ qua: `*.venv/`). Chạy `cd ai-services && .venv/bin/python -m pytest -q` → ghi số pass/fail/skip làm **mốc VoxHire** vào report (nếu có test đỏ sẵn từ trước, ghi tên, không sửa).
- [ ] **Step 2: Chép file** theo bảng (giữ nguyên nội dung), bỏ `__pycache__`.
- [ ] **Step 3: Đổi import** (`contracts` → `app.contracts`, `orchestrator` → `app.orchestrator`, `adapters` → `app.orchestrator.adapters`, `interview_agent` → `app.agents.interview_core`, `llm` → `app.llm`, `proctor` → `app.proctor`), cả trong chuỗi `python -m …` của docstring / help text CLI (`python -m app.orchestrator.run`). Sửa đường dẫn theo Review Focus 1; `test_interview_prompts.py` so v5 với fixture `bench-prompt-v5/`.
- [ ] **Step 4: Dependency.** Thêm vào `requirements.txt` (mục có comment "Orchestrator + Interview core (đồ án)"): `langgraph==1.2.14`, `pydantic==2.14.0`, `openai==3.36.1` (thay dòng `openai` không ghim), `python-dotenv==1.2.4`. `requirements-dev.txt` giữ `pytest==8.3.4`. Kiểm `uv pip compile requirements-dev.txt` giải được; cài lại.
- [ ] **Step 5: pytest.ini.** Thêm `test/orchestrator` vào `testpaths`; thêm marker `live` và `-m 'not live'` vào `addopts` (giữ mọi dòng cũ).
- [ ] **Step 6: Chạy đủ** (từ `ai-services/`):
  - `.venv/bin/python -m pytest -q test/orchestrator` → **424 passed, 3 deselected**.
  - `.venv/bin/python -m pytest -q` → mốc VoxHire + 424, không test VoxHire nào đổi kết quả.
  - `.venv/bin/python -m app.orchestrator.run --all --quiet` → **19 dòng `ĐẠT`**.
  - `.venv/bin/python -m evaluation.corpus evaluation/corpus` → `OK`.
  - `.venv/bin/python -c "import app.main"` không lỗi.
- [ ] **Step 7: Commit** `feat(ai-services): import thesis orchestrator + interview core (adaptive-interview-agents@cead4bf)`.

### Task 2: Tài liệu và kiểm phạm vi thay đổi

**Files:** tạo `ai-services/__document__/orchestrator.md`; sửa `ai-services/README.md` (thêm một mục ngắn trỏ tới file trên).

- [ ] **Step 1:** `__document__/orchestrator.md` (tiếng Việt, ≤ 80 dòng): nguồn (repo + commit `cead4bf`), bảng Bố trí, cách chạy test / kịch bản / chạy tay (`--manual`, `--manual --live`), trạng thái hiện tại (chưa nối với backend / worker; lát 1–3 sẽ nối), và "repo đồ án là nơi lưu thiết kế, quyết định, benchmark".
- [ ] **Step 2:** GitNexus theo Global Constraints (hoặc ghi lý do không chạy được). `git diff --stat origin/main` chỉ gồm file mới + 4 file cấu hình được phép + README.
- [ ] **Step 3:** Chạy lại Task 1 Step 6 (đủ 5 lệnh). Commit `docs(ai-services): orchestrator import notes`.

**Dừng — báo người dùng kết thúc bước 0** (đề xuất tiếp: thiết kế lát 1 — worker giọng nói gọi Interview core; hỏi duyệt push nhánh `feat/ai-orchestrator`).
