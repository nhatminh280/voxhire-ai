# Spec — Inspector theo phase (VoxHire)

Ngày: 16/11/2026 · Nhánh: `feat/ai-orchestrator` · Trạng thái: **bản thảo, chờ người dùng duyệt một lần**
Căn cứ: `.superpowers/handoff-inspector-2026-11-16.md`, bộ nhớ `voxhire-refactor-flow-2026-11-15`, spec `ai-services/__document__/inspector-chuan-hoa/spec.md` (mục 9b).

## 1. Mục đích

Inspector là agent **chấm điểm và viết báo cáo** cho HR sau mỗi buổi. HR đọc, sửa, rồi tự quyết. AI không tự quyết.

Luồng mới có 3 phase, và **Orchestrator chạy mọi buổi**:
- **Phase 1 — OA:** bài code + quiz. Có theo dõi gian lận.
- **Phase 2 — Screening:** HR soạn câu hỏi. Hai chế độ: `ai` (AI hỏi) hoặc `quan_sat` (người hỏi, AI chỉ ghi).
- **Phase 3 — Phỏng vấn người:** màn hình đổi qua lại giữa code và QA. AI theo dõi.

Mỗi buổi có `session_type` (`oa` / `screening` / `human`) và `mode` (`ai` / `quan_sat`).

## 2. Mục tiêu / không phải mục tiêu

**Mục tiêu**
1. Một gói bằng chứng chung (`SessionEvidence`) cho mọi buổi. Orchestrator đóng gói khi buổi kết thúc và gọi Inspector qua port.
2. Điểm tổng của mỗi phase dùng 5 mục cố định (đã có ở `inspector-chuan-hoa`).
3. Mỗi câu hỏi HR soạn có một tiêu chí (`competency`) gắn kèm. Báo cáo chấm chi tiết theo câu hỏi đó.
4. Ba mẫu báo cáo dùng chung một khung.
5. Hồ sơ gộp ba phase: **mỗi phase một điểm riêng, không cộng lại** (đã chốt).

**Không phải mục tiêu (spec khác)**
- Giao diện HR, lưu lịch sử sửa báo cáo.
- Kho đề và judge (phiên chính đang làm, `kho-de-kiem-dinh/`).
- Thay đổi Interview Agent và `fsm.py` phần hỏi đáp (phiên chính).
- Đường HTTP cũ: **không sửa**, giữ cho bản demo `main`.

## 3. Bất biến (không được vi phạm)

Đây là phần dễ làm luồng đi sai nhất. Mỗi bất biến đều có test.

- **B1. Inspector không đọc trạng thái bên trong FSM.** Chỉ nhận `SessionEvidence`.
- **B2. Dữ liệu gian lận không vào điểm.** Gói có hai phần tách bạch: `content` (đưa cho LLM) và `integrity` (chỉ đi vào báo cáo, ghép bằng code). Đây là quyết định đã chốt từ trước.
- **B3. LLM không tự điền con số.** Số test, điểm đúng sai lấy từ kết quả chạy code (judge). LLM chỉ viết nhận xét.
- **B4. Trích dẫn phải khớp transcript** (khớp theo từ, bỏ dấu và hoa thường). Không khớp thì bỏ trích, ghi cảnh báo, giữ điểm.
- **B5. Câu chưa được hỏi là `skip`, không phải 0 điểm.** Dùng lại quy tắc coverage đã có.
- **B6. Phase là tham số, không là nhánh logic riêng.** Một hàm chấm, một khung báo cáo. Khác nhau ở cấu hình và mẫu, không ở code chấm.
- **B7. Mọi lần gọi Inspector đi qua bộ đếm chi phí và sổ ghi LLM của phiên** (sửa R14).

## 4. Gói bằng chứng `SessionEvidence` (đề xuất)

Tên trường chưa được phiên chính chốt. Đây là đề xuất để phiên chính đối chiếu với `app/orchestrator/` (C1).

```
SessionEvidence
  interview_id, candidate_name, position, language
  session_type: oa | screening | human
  mode: ai | quan_sat
  content:
    transcript: [{speaker: agent|candidate|hr, text, t_start_s, t_end_s}]
    questions:  [{question_id, text, competency, probe, asked: bool, skipped_by: engine|hr|null}]
    qa_pairs:   [{question_id, answer_turn_idx}]        # ghép câu hỏi với câu trả lời
    code:       {submission, judge: {groups: {sample,basic,edge,large}, passed, total}} | null
    quiz:       {correct, total, by_skill} | null
    hr_note:    text | null
  integrity:
    checkpoints: [{checkpoint_id, kind, start_s, end_s}]   # tua video ±2–3 s
    counts: {tab_leaves, gaze_away, ...}
```

- `t_start_s` / `t_end_s` tính **theo giây từ đầu buổi** (không dùng giờ hệ thống). Đây là cách tránh lệch múi giờ và lệch giây khi tua video.
- `content` và `integrity` được Orchestrator tách trước khi gọi. Inspector không nhận `integrity` vào prompt.

## 5. Chấm điểm

- **Điểm tổng phase:** 5 mục cố định, trọng số từ kế hoạch (như `inspector-chuan-hoa`). Không có mục ngoài 5 mục.
- **Chi tiết theo câu hỏi:** mỗi câu có `competency`, điểm 0–5, trích dẫn đã kiểm tra. Câu `skip` không tính.
- **Chế độ `ai`:** chấm theo câu hỏi (cả câu hỏi do AI hỏi thêm, gắn vào câu gốc của HR).
- **Chế độ `quan_sat`:** vẫn chấm theo câu hỏi HR soạn, vì người hỏi đọc đúng câu đó. Thêm tóm tắt transcript. *(Quyết định của mình.)*
- **Phase 3, phần code:** điểm đúng sai lấy từ `code.judge`. LLM chỉ nhận xét cách viết và cấu trúc. Chưa có judge thì dùng kết quả test hiện có, ghi nguồn là `thô`.
- **Phase 1 (OA):** điểm bài theo nhóm test (judge). Điểm quiz theo kỹ năng. LLM nhận xét code.

## 6. Ngưỡng "đạt" và khuyến nghị

- Ngưỡng là **tham số của buổi**, do HR đặt khi tạo buổi. Mặc định **3.0** cho cả ba loại buổi. *(Quyết định của mình, HR có thể đổi.)*
- Hệ thống chỉ khuyến nghị `đạt` / `chưa đạt` theo ngưỡng. HR luôn là người quyết.
- Khuyến nghị dùng ngưỡng cố định trên điểm tổng phase, không để LLM chọn (như `inspector-chuan-hoa`).

## 7. Ba mẫu báo cáo (một khung)

Khung chung: tiêu đề, thông tin buổi, điểm theo 5 mục, chi tiết theo câu hỏi (kèm trích dẫn và mốc giờ), mục gian lận (link mốc, không tính điểm), khuyến nghị theo ngưỡng, ô nhận xét của HR.

| Mẫu | Khác biệt |
|---|---|
| OA | điểm bài theo nhóm test, điểm quiz theo kỹ năng, nhận xét code, mốc gian lận |
| Screening | chấm từng câu theo competency; danh sách câu AI hỏi thêm; với `quan_sat` có tóm tắt transcript |
| Phỏng vấn người | tóm tắt transcript QA; đánh giá code từ nội dung editor và kết quả judge; mốc gian lận |

## 8. Hồ sơ gộp ba phase

- Mỗi phase một khối riêng: điểm, khuyến nghị, link tới báo cáo phase.
- **Không có điểm tổng gộp.** *(Đã chốt.)*

## 9. Việc 1 (sửa cũ, tách plan riêng, làm trước)

*(Người dùng duyệt 16/11, bản sửa sau khi làm rõ.)*

1. **Inspector gọi OpenRouter qua đường LLM của mình** (`app/llm`, `configs/llm.toml` mục `[agents.inspector]`), có Budget + CallLogger như Interview Agent (B7, thay R14). Hiện Inspector gọi đường của nhóm (`app/infra/llm`, mặc định vLLM) nên không được đếm tiền. Rủi ro: gemma-4-31b có thể gọi công cụ không ổn. Kiểm bằng 1–2 lần gọi thật (ước tính < 0,05 USD, **chờ duyệt trước khi chạy**). Nếu không ổn → chọn model khác cho riêng Inspector (hỏi người dùng).
2. **Test tự động dùng bản chấm giả** (không tốn tiền, kết quả cố định). `LLM_PROVIDER=mock` không làm Inspector lỗi.
3. Số test/điểm code lấy từ judge hoặc kết quả chạy test, có ghi nguồn. Bỏ đường LLM tự điền `coding_eval` (B3).
4. **Mỗi báo cáo tạo file một lần**: Inspector chỉ chấm, không tạo file; bước ghép (điểm + mục gian lận thật) tạo PDF/markdown một lần (bỏ render kép R8). Mỗi phase vẫn có báo cáo riêng, mỗi báo cáo hai bản vi/en. Kèm polish nhỏ (test yếu, comment cũ).

## 10. Rủi ro và cách xử lý (quyết định của mình)

| # | Rủi ro | Cách xử lý |
|---|---|---|
| R1 | `SessionEvidence` chưa có, phiên chính đang chốt tên trường. Inspector code trước sẽ phải đổi lại. | Viết spec trước, đánh dấu tên trường là đề xuất. Chỉ code gói bằng chứng sau khi phiên chính đồng ý. |
| R2 | Điểm code cần judge, judge chưa xong. | Đọc định dạng judge theo `kho-de-kiem-dinh` mục 7. Trước đó dùng kết quả test hiện có, ghi nguồn `thô`. |
| R3 | Gian lận lẫn vào điểm. | B2: tách `content` và `integrity` ở Orchestrator. Test: prompt không có từ `integrity`, `risk`, `checkpoint`. |
| R4 | STT sai vài chữ làm trích dẫn đúng bị loại. | B4: khớp theo từ. Không khớp thì bỏ trích, không trừ điểm. |
| R5 | Mốc video lệch giây hoặc lệch múi giờ. | Mốc tính theo giây từ đầu buổi (mục 4). Inspector chỉ trích mốc, không tính lại. |
| R6 | Ba phase tách thành ba đường code, khó bảo trì. | B6: một hàm chấm, một khung báo cáo. Phase là cấu hình. |
| R7 | Chế độ `quan_sat` bị chấm câu chưa hỏi. | B5: câu chưa hỏi là `skip`. Test: câu `asked=false` không có điểm. |
| R8 | Thêm lần gọi Inspector làm vượt ngân sách mà không biết. | B7 (Việc 1). Mỗi lần gọi ghi vào sổ của phiên. |
| R9 | Gộp đường HTTP làm hỏng bản demo `main`. | Không sửa đường HTTP cũ. Đường mới thêm vào, không thay. |
| R10 | Đoán sai ngưỡng, HR thấy khuyến nghị lạ. | Mặc định 3.0, HR đặt được. Báo cáo ghi rõ ngưỡng đã dùng. |

## 11. Tiêu chí hoàn thành

- Test B1–B7 đều xanh.
- Ba mẫu báo cáo chạy được với dữ liệu giả, không gọi LLM thật.
- Trích dẫn đúng 100% trên bộ mẫu có sẵn (đo bằng khớp từ, không gọi LLM).
- Chạy thử bằng `LLM_PROVIDER=mock` không lỗi.
- Chưa chạy LLM thật. Trước khi chạy thật, ước tính chi phí và chờ duyệt.

## 12. Còn mở (không chặn bản thảo)

- Tên trường của `SessionEvidence`: chờ phiên chính đối chiếu.
- Định dạng judge chính thức: theo `kho-de-kiem-dinh` mục 7.

## 13. Cập nhật 19/11/2026 (theo handoff mục 10; ghi đè mục 4, 5, 6 ở trên)

Người dùng chốt 4 điểm:

1. **Không gửi tên ứng viên cho AI chấm.** Dùng `SessionEvidence` của Orchestrator (`app/contracts/evidence.py`). Bỏ đề xuất `candidate_name` ở mục 4. BE gắn tên khi hiện report.
2. **Điểm từng câu hỏi HR soạn, chỉ cho `screening` + `mode=ai`.** Mỗi câu `asked=true`: điểm 0–5, nhận xét ngắn, trích dẫn khớp transcript (B4). Câu `asked=false` bỏ (B5). `quan_sat` / `oa` / `human` giữ 5 mục tổng (`quan_sat` có thêm tóm tắt transcript), không chấm từng câu. Hợp đồng `QuestionScore` / `EvaluationContract.question_scores` do đợt 3b của Orchestrator thêm vào `app/contracts/evaluation.py`; nhánh Inspector không tự thêm và sẽ điền sau khi gộp.
3. **Khuyến nghị = đạt / chưa đạt theo ngưỡng HR đặt cho từng buổi** (mặc định 3.0). Orchestrator tính từ điểm tổng, Inspector không quyết.
4. **Hồ sơ gộp 3 phase làm sau** (mục 8), khi chấm từng phase đã chạy thật.

Kế hoạch triển khai: `plan-evaluate-session.md` cùng thư mục.
