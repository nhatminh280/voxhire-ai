# app/orchestrator/fsm — máy trạng thái, chia theo phase

Hàm thuần: `transition(ctx, event, rules)` trả `Step` (context mới + effect cho `Runner`). Không I/O, không đọc giờ máy:
mọi mốc thời gian lấy từ `event.ts`. Trước khi xử lý sự kiện, mọi hạn đã tới được bắn theo thứ tự (`lifecycle.py:_advance`, `_on_deadline`).

## Đọc file nào trước
1. `__init__.py`: `transition`, `new_context`, và bảng `_HANDLERS` (loại sự kiện -> hàm). **Bảng này chỉ nằm ở đây.**
2. Mở file của phase bạn quan tâm (bảng dưới). Mỗi handler là `_ten(c, event, rules) -> list[Effect]`.
3. `common.py` đọc sau cùng: helper dùng từ 2 phase trở lên.

## Phase -> file
| File | Nội dung |
|---|---|
| `lifecycle.py` | Vòng đời chung: `_start`..`_link_ready` (v1), `_joined`, `_precheck`, `_left`/`_rejoined`/`_continue`, `_to_awaiting_hr`, `_hr`/`_hr_v2` (HR quyết), `_worker_lost`, `_worker_closed`, `_transcript_revised` (chữ chép lại cho báo cáo, nhận đến job chấm đầu), `_evaluation_done` / `_evaluation_failed` + `evidence_due` (v2 `evaluating` có hạn, job chấm), `_review_submitted`, `_advance` + `_on_deadline` (hạn) |
| `phase1_oa.py` | Phase 1 OA: quiz (`_quiz_answered`), `_submitted`, từng bài code (`_start_problem`, `_submit_problem`), `_snapshot`, `_code_run`, `_judge_result` |
| `phase2_ai.py` | Phase 2 chế độ AI: `_spoke`, `_agent_turn`, `_agent_spoke`, `_mic`, nhắc im lặng / micro, `_qa_time_up`, `_hr_question` |
| `quan_sat.py` | Phase 2 người + Phase 3 (AI không nói): `_interviewer_spoke`, `_section_switched`, `_end_requested`, trần giờ (`_observe_warn`) |
| `proctor.py` | Giám sát: `_signal`, `_episodes`, `_proctor_checkpoints` |
| `common.py` | `is_v2`, `observe`, `silent`, `phase_of`, `Step`, `Rejected`, `_enter_qa`, `_finish`, `_cancel`... |

## Thêm một sự kiện mới
Viết handler trong file của phase, import vào `__init__.py`, thêm một dòng vào `_HANDLERS`. Chiều import (không được ngược, kẻo vòng):
`common` <- `phase1_oa`, `quan_sat`, `proctor` <- `phase2_ai` <- `lifecycle` <- `__init__`. Loại sự kiện mới thì thêm lớp vào
`app/contracts/events.py`.

## Đường dẫn cũ còn giữ
`app.orchestrator.fsm` từng là một file `fsm.py`. `__init__.py` vẫn re-export mọi tên công khai mà `fsm.py` cũ tự định nghĩa (xem `__all__`).
Tên `fsm.py` cũ chỉ import (vd `InterviewState`, các lớp event) không còn là thuộc tính ở đây: import từ `app.contracts`.
Test và code ngoài import qua đường này; patch (`monkeypatch`) phải đặt ở file phase **dùng** tên đó, không đặt ở gói.
