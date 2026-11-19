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

## Lần 2: các loại buổi chưa thử và độ ổn định (20/11, code Inspector 5393cdd, prompt v5)

Tổng $0,0063 cho 7 lần gọi. Kết quả: `2026-11-20-5393cdd.json`. Kịch bản: `real_trial_2.py`.

| Buổi | Token vào | Token ra | Thời gian | Kết quả |
|---|---|---|---|---|
| quan_sat 10 câu (HR hỏi) | 4.253 | 541 | 6,7 s | đủ 5 cột, không có điểm từng câu (đúng) |
| OA (quiz 6/10, bài 2 lỗi judge) | 1.048 | 115 | 1,7 s | điểm do code tính, 1 cảnh báo cho bài 2 |
| Tiếng Anh 8 câu | 3.056 | 716 | 6,8 s | nhận xét tiếng Anh, 8/8 điểm câu |
| Kết thúc sớm (6/20 câu) | 3.954 | 739 | 11,2 s | chỉ 6 câu đã hỏi được chấm, collaboration không đánh giá (không có câu nào) |
| 20 câu × 3 lần | ~6.417 | 1.630–1.937 | 16–27 s | 5 cột và 20 điểm câu **giống hệt nhau** cả 3 lần |

Phát hiện: câu trả lời "không biết" bị chấm **0** ở điểm từng câu (q6, q13, q19), trái với luật "0 = không có bằng
chứng". Đã sửa ở prompt v6.

## Lần 3: prompt v6 (20/11, nhánh feat/inspector-fixes-orch)

Tổng $0,0021 cho 2 lần gọi. Kết quả: `2026-11-20-v6.json`. Kịch bản: `real_trial_3.py`.

- 20 câu: các câu "không biết" giờ được **1** (q6, q13, q19). Các câu khác giữ nguyên điểm so với v5.
- quan_sat 10 câu: vẫn đủ 5 cột, không cột nào bị bỏ.

Lưu ý thêm cho cả 3 lần:
- Tất cả là buổi giả, một ứng viên.
- Chỉ số "trích dẫn khớp nguyên văn" ở lần 1 là vô nghĩa: lần 1 đếm sau khi code đã lọc. Lần 2 và 3 đếm trên câu trả
  lời thô của AI (`column_quotes_raw_verbatim`); ở một lần chạy, 1 trên 5 trích dẫn cột không khớp nguyên văn và report
  sẽ bỏ nó.

## Lần 4: prompt v8 (20/11, nhánh feat/inspector-fixes-orch, 258cff5)

$0,0015 cho 1 lần gọi (buổi 20 câu). Kết quả: `2026-11-20-v8.json`. Kịch bản: `real_trial_4.py`.

- 5 cột giống hệt v5 và v6 (3, 3, 2, 4, 4).
- Các câu "không biết" vẫn được 1 điểm.
- Câu cố lừa (q14) được 2 điểm (v6: 1), kèm 1 cảnh báo.
- Token ra 1.996, thời gian 15,3 s.

Tổng tiền gọi thật đêm 20/11 cho lần 2–4: $0,0099, trong mức khoảng 1 cent người dùng đã duyệt.
