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

- Chưa nối với backend và chưa nối với worker LiveKit; không có route REST nào mới. Lát 1-3 sẽ nối.
- Ranh giới import: `app/orchestrator/` không import `interview_core`, trừ `adapters/live/` và
  `adapters/mock/interview.py` (dùng lại câu thoại scripted). Test:
  `test_orchestrator_never_imports_interview_core`.
- Dockerfile chỉ chép `app`, `mock`, `configs`: `scenarios/` và `evaluation/` không có trong image,
  nên CLI kịch bản và công cụ corpus chỉ chạy từ bản checkout.
- GitNexus: `npx gitnexus` chưa cài (không tải về), nên chưa chạy `analyze` / `detect_changes`.
  Thay đổi chỉ thêm file mới và sửa file cấu hình, không sửa symbol nào của VoxHire.
