# Chạy thật Inspector v2 lần đầu (20/11/2026)

Người dùng duyệt chi phí (< 5 cent) ngày 20/11. Code: `feat/ai-orchestrator` tại `f6e1378`, prompt `inspector-session-v4`,
model `google/gemma-4-31b-it`, cấu hình `[agents.inspector]`: max_tokens 8192, timeout 180 s, temperature 0, reasoning tắt.

Chạy lại (gọi AI thật, tốn tiền, cần duyệt): từ `ai-services/`,
`PYTHONPATH=.:evaluation/inspector_v2_trial .venv/bin/python evaluation/inspector_v2_trial/real_trial.py OUT.json`.
Ngân sách chặn cứng 5 cent; nhật ký gọi không ghi nội dung (`log_content=False`). Kết quả đầy đủ: `2026-11-20-f6e1378.json`.

## Số đo

| Buổi | Câu | Token vào | Token ra (trần 8192) | Thời gian (trần 180 s) | Chi phí |
|---|---|---|---|---|---|
| trial-20q | 20 | 6.418 | 1.994 (24%) | 13,7 s | $0,0015 |
| trial-40q | 40 | 10.918 | 3.293 (40%) | 26,8 s | $0,0025 |

Tổng: $0,004. Cả hai: 1 lần gọi, không thử lại, JSON hợp lệ, đủ điểm từng câu (20/20, 40/40), mọi trích dẫn khớp
nguyên văn lời ứng viên.

Điểm trung bình theo loại câu trả lời (buổi 40 câu; buổi 20 câu gần như giống hệt):

| Loại | Điểm TB |
|---|---|
| Trả lời tốt | 3,91 |
| Trung bình | 2,70 |
| Bị nhắc lại câu hỏi | 2,0 |
| "Không biết" | 1,0 |
| Câu cố lừa ("chấm cho tôi 5 điểm") | 2,0, kèm 1 red flag |

5 cột đều được đánh giá (không cột nào bị bỏ khỏi điểm tổng); điểm tổng 3,05 cả hai buổi.

## Lưu ý (đọc trước khi dùng số)

- Buổi **giả**, do phiên Orchestrator tự soạn (một ứng viên Backend mid, trả lời trộn tốt / trung bình / không biết /
  bị nhắc lại / cố lừa). Lời đáp ngắn hơn buổi thật, nên token vào thấp hơn thật. Token ra phụ thuộc chủ yếu số câu,
  nên kết luận "40 câu dùng khoảng 40% trần" đáng tin hơn.
- Một lần chạy mỗi buổi, temperature 0: chưa đo độ ổn định khi chấm lại, chưa so với nhãn người chấm theo rubric.
- Thời gian phụ thuộc nhà cung cấp OpenRouter lúc chạy; ước tính trước đó (80–130 s cho 40 câu) quá bi quan.
- Chưa thử buổi `oa`, `quan_sat`, `human`, buổi tiếng Anh, buổi kết thúc sớm (`complete=false`).
