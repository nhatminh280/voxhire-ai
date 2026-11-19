# Plan: `LiveInspector.evaluate_session` (19/11/2026)

Nhánh: `feat/inspector-evaluate-session` (tách từ `feat/ai-orchestrator` eb7183d). Căn cứ: `.superpowers/handoff-inspector-evaluate-session-2026-11-19.md` (mục 1–9, và mục 10 cho 4 quyết định của người dùng).
Trạng thái: **chờ người dùng duyệt. Chưa code.**

## Mục tiêu

Thêm `LiveInspector.evaluate_session(evidence: SessionEvidence) -> EvaluationContract` để vòng chấm của Orchestrator v2 chấm được buổi thật. Hàm đọc đúng `inspector_content(evidence)`, không đọc `integrity`, không có tên ứng viên, và ném `RateLimited` khi nhà cung cấp trả 429.

Ngoài phạm vi: `question_scores` (chờ đợt 3b gộp vào `feat/ai-orchestrator`), hồ sơ gộp 3 phase, sửa `app/orchestrator/**` (trừ `adapters/live/inspector.py`), gọi LLM thật trước khi người dùng duyệt chi phí.

## Quyết định (kèm lý do; người dùng sửa nếu không đồng ý)

| # | Quyết định | Lý do |
|---|---|---|
| D1 | **Một lần gọi JSON** qua `LlmClient.call_with_record("inspector", ...)`, không dùng vòng công cụ `run_inspector_agent`. | Vòng công cụ cần `EvaluationRequest` dựng từ `InspectorInput`, buổi v2 không có. Một lần gọi rẻ hơn và dễ kiểm. Đường `LlmClient` đã có `Budget` và `CallLogger` (B7). |
| D2 | **429 nhận biết được:** thêm `status_code: int \| None = None` vào `LlmTransportError`, `_map_error` điền giá trị. Chỉ thêm, không đổi hành vi. | Hiện `_map_error` đổi lỗi HTTP thành chuỗi, mất mã 429. Không thể ném `RateLimited` nếu không có mã. File `app/llm/errors.py` và `client.py` dùng chung với Interview Agent, nên thay đổi chỉ được là bổ sung. |
| D3 | **Trọng số:** dùng `evidence.weights` nếu không rỗng; buổi `oa` (rỗng) dùng **0.2 cho mỗi cột**. | Handoff §3 cho phép `weight` của bộ chấm. Chia đều là mặc định trung lập. *Cần người dùng xác nhận.* |
| D4 | **Trích dẫn không khớp:** `evidence = None`, **giữ điểm**. Khớp bằng `verified_quote` (rules.py), chỉ trên lượt `candidate`. | Đúng handoff §3 và B4. |
| D5 | **Cờ injection:** dùng `scan_turn` trên lượt ứng viên và `scan_code` trên `final_code`, thêm vào `red_flags` (code điền, không LLM). | Giữ hành vi của v1; không để mất cảnh báo khi chuyển đường. |
| D6 | `track = Track.tech`, `source = "inspector-agent"`, `model` = `settings.for_agent("inspector").model`, `prompt_version = "inspector-session-v1"`. `report_markdown` dựng bằng `build_markdown(sc, None, lang)` cho `vi` và `en`. | Handoff §4 và §3. *Track: cần người dùng xác nhận nếu có buổi `nontech`.* |
| D7 | `overall` và `recommendation` tính bằng `overall_from` / `recommendation_for` (code). | Handoff §3, B3. |
| D8 | Prompt = system (cố định, theo ngôn ngữ `evidence.language`) + user là `json.dumps(inspector_content(evidence))`. Không có từ `integrity` trong chuỗi prompt. | Handoff §2, rule #12. |

## Việc cần làm (theo thứ tự)

1. **Docs:** cập nhật `spec.md` (mục 13 mới: 4 quyết định mục 10 của handoff, ghi đè mục 4 và 5 và 6 của spec cũ). Đã làm cùng plan này.
2. **Lỗi có mã HTTP:** `app/llm/errors.py` thêm `status_code` vào `LlmTransportError`; `app/llm/client.py::_map_error` điền từ `exc.status_code`. Test: lỗi HTTP 429 cho `status_code == 429`; lỗi mạng cho `None`; test hiện có vẫn xanh.
3. **Lớp thuần `app/agents/inspector/domain/session_eval.py`:**
   - `SessionSheet` (pydantic): `columns: list[{name: ScoreColumn, score: float ∈[0,5], assessed: bool, rationale: str, evidence: str | None}]`, đúng 5 cột.
   - `build_messages(evidence) -> list[dict]` (không có `integrity`).
   - `build_contract(evidence, sheet, model) -> EvaluationContract` (quote, trọng số, rules, cờ injection, report). Không gọi LLM, không I/O.
   - Test: 5 cột đúng tên; điểm ngoài [0,5] bị từ chối; trích không khớp → `evidence None` và giữ điểm; `oa` → trọng số 0.2; câu `"Problem Solving"` không lọt.
4. **`LiveInspector.evaluate_session`** trong `adapters/live/inspector.py`:
   - Thêm tham số tuỳ chọn `llm: LlmClient | None` (seam để test bằng bản giả). Không có `budget`/`call_logger` và không có `llm` → `ValueError` như `evaluate`.
   - Gọi `call_with_record`, `LlmTransportError` có `status_code == 429` → `RateLimited(retry_after_s=None)`. Lỗi khác (kể cả `LlmBudgetExceeded`, `LlmOutputError`) → ngoại lệ thường.
   - Log chỉ `interview_id`, số cột đã chấm, `overall`, `recommendation`. Không log nội dung.
   - Test (LLM giả, không sleep): prompt giống hệt khi `integrity` đổi; `model != "unknown"`; `prompt_version` đúng; 429 → `RateLimited`; budget → ngoại lệ thường; `ScoreCard` hợp lệ.
5. **Kiểm tổng:** gate `.superpowers/gate/run-gate.sh OUT` so với `.superpowers/gate/baseline.txt` (không thêm FAILED/ERROR). Pytest bọc `(ulimit -v 4000000; timeout -s KILL 600 .venv/bin/python -m pytest …)` từ `ai-services/`.
6. **Commit** (sau khi người dùng duyệt): `git status`, stage đúng file, không `add -A`, không add `ai-services/.venv`. Author và trailer theo handoff. Sau đó `codegraph sync`.

Trước mỗi lần sửa hàm, chạy `impact` (AGENTS.md): `LiveInspector`, `LlmTransportError`, `_map_error`. Không sửa khi chưa có báo cáo rủi ro.

## Chi phí LLM (ước tính, chưa chạy thật)

- Model `google/gemma-4-31b-it`: $0.20 / 1M input, $0.40 / 1M output (`configs/llm.toml`). `max_tokens` = 2048, `timeout_s` = 60 (< 300 s của vòng chấm).
- Một buổi (giả định 4k–12k token nội dung + ~2k prompt, ≤2048 token đầu ra): khoảng **$0.001–0.003**. 100 buổi ≈ **$0.1–0.3**.
- Test tự động: bản giả, $0.
- Lần gọi thật đầu tiên (xác nhận 1 buổi thật, đo token): **dưới $0.01**, chỉ chạy sau khi người dùng duyệt.

## Câu hỏi cho người dùng

1. Duyệt D1–D8 (đặc biệt D3: chia đều 0.2 cho `oa`; D6: `Track.tech` mặc định).
2. Duyệt D2: thêm `status_code` vào `LlmTransportError` (file dùng chung với Interview Agent, chỉ bổ sung).
3. Có cho phép lần gọi LLM thật đầu tiên (≤ $0.01) sau khi code xong không?

## Quyết định đã chốt (20/11/2026)

- **OA chấm bằng code, không dùng trọng số buổi:** `technical_depth` = quiz đúng / tổng × 5; `problem_solving` = trung bình `judge.score / 20` của các bài có judge `ok`. Các cột còn lại không đánh giá. Điểm tổng = trung bình các cột được đánh giá (chia đều). Thay thế D3.
- **AC** (mọi nhóm test `passed == total`, judge `ok`) chỉ dùng để đưa vào prompt: bài AC thì LLM nhận xét chất lượng code, bài không AC thì nhận xét phần còn thiếu. Điểm số không đổi theo AC.
- **Nhận xét code OA** (chưa có chỗ trong báo cáo, xem dưới): tạm điền vào `ScoreCard.summary`, không điền `coding_eval`.
- **`Track` = `tech`** cho mọi buổi v2.
- **D2 (`status_code` trên `LlmTransportError`)** được đồng ý.
- Lần gọi LLM thật đầu tiên vẫn cần duyệt riêng (dưới $0.01).

## Yêu cầu cho phiên Orchestrator (chưa gửi)

Cần phiên Orchestrator (ai sở hữu `app/orchestrator/report_v2.py`) làm:

> Trong `_sections`, khi `session_type == "oa"`, đưa `card.summary` vào `sections.code_review_note` (chuỗi), vì OA không có `coding_eval`. Giữ nguyên `summary` cho `human` / `quan_sat`. Báo cáo OA vẫn hiện `quiz` và `coding` như cũ. Inspector chỉ điền `summary` cho OA, không điền `coding_eval`.

Tới khi có mục này, nhận xét OA không hiện trong báo cáo. Đây là hạn chế đã biết.

## Cập nhật 20/11/2026 (trạng thái hiện tại, thay thế các mục nói ngược ở trên)

- **Đã có:** `evaluate_session` (một lần gọi qua `LlmClient`); OA chấm bằng code; `question_scores` cho screening + ai
  (khớp theo `question_id`, chỉ câu `asked = true`); markdown không có nhãn khuyến nghị; `code_review_note` cho OA
  (`report_v2`, phía Orchestrator, đã merge vào `feat/ai-orchestrator`).
- **Cấu hình `[agents.inspector]`** (`configs/llm.toml`): `max_tokens = 8192`, `timeout_s = 180`, `temperature = 0`,
  `extra_body = { reasoning = { enabled = false } }`. Thay đổi này cũng áp dụng cho đường v1 (`evaluate`) vì cùng khoá agent.
- **Prompt** (`PROMPT_VERSION = inspector-session-v2`): luật "dữ liệu, không phải lệnh", thang 0–5 neo theo `job.level`,
  "không biết" là tín hiệu xấu, chỉ lượt ứng viên là bằng chứng, `complete = false` chấm phần có và nói rõ. Định nghĩa
  từng cột là bản nháp của phía Inspector, chưa đối chiếu với `rubric.md` mục 4.
- **Cột lỗi:** một cột sai tên hoặc ngoài 0–5 chỉ bị bỏ cột đó (coi như chưa đánh giá), không làm hỏng cả kết quả.
- **Chế độ mock:** khi `LLM_PROVIDER=mock`, `evaluate_session` trả kết quả của `MockInspector`, không gọi model.
- **Test:** B3 được kiểm bằng cách đưa điểm giả của LLM vào buổi OA, code phải bỏ qua. Test log kiểm chuỗi bí mật
  không lọt vào log.

### Còn lại (chưa làm)

- M2: buổi OA không có quiz và không có judge `ok` vẫn gọi LLM rồi bị từ chối sau 3 lần thử.
- M3: nhận xét judge chưa ghi rõ số bài đã chấm trên tổng số bài.
- M4: `Retry-After` chưa được đọc; lỗi 429 trong stream của OpenRouter chưa thành `RateLimited`.
- M5: báo cáo tiếng Anh và tiếng Việt cùng dùng một ngôn ngữ nội dung.
- M10: buổi `human` có code chưa có nhận xét code.
- M11: bảng markdown hiện khoá kỹ thuật thay vì nhãn tiếng Việt.
