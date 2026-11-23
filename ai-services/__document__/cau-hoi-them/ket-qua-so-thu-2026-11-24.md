# Kết quả so thử câu hỏi thêm (23–24/11)

Công cụ: `ai-services/evaluation/followup_replay` (chạy lại đúng ngữ cảnh đã ghi, chỉ đổi prompt; gemma-4-31b qua OpenRouter;
mỗi điểm 3 lần; Guard chạy trên mỗi câu). Giám khảo mù = một subagent Claude Opus chỉ đọc `pairs.jsonl` (không thấy khoá).
Bộ sạch = 30 điểm từ 4 buổi đọc chung một kịch bản (m-stt4, m-stt5b, m-stt6, m-r4c): các điểm không độc lập, số chỉ để tham khảo.

| Lần | Bộ | So | Chi phí | Kết quả chính |
|---|---|---|---|---|
| 1 | 166 điểm (88 người thật) | v7 vs v8 | 0,436 USD | khuôn "dựa vào đâu" 50% → 0%, nhưng v8 dồn vào "kể từng bước" 51% |
| 2 | 88 người thật | v7 vs v8 (cân lại) | 0,234 USD | khuôn 46% → 0%, lặp kiểu 41% → 3%; người dùng: câu trả lời STT rác, câu hỏi chung chung "chả có ngữ nghĩa" |
| 3 | 30 sạch | v7 vs v8 (focus) | 0,082 USD | giám khảo mù: v7 thắng 15, v8 10, hoà 5; v8 máy móc (chép chữ STT sai, chép khung câu mẫu 48%) |
| 4 | 30 sạch | v7 vs **v9** | 0,070 USD | giám khảo mù: **v9 thắng 19, v7 7, hoà 4** |

Lần 4 chi tiết (giám khảo mù, thang 1–5):

| | v7 | v9 |
|---|---|---|
| Xoáy vào chi tiết cụ thể | 2,50 | **3,47** |
| Tự nhiên | 3,77 | **3,93** |
| Không có lỗi nào | 9/30 | **18/30** |
| Lỗi hay gặp | hỏi lý do chi tiết vụn 12, hỏi lại 6, lộ ý 3 | chép chữ STT sai 3, chung chung 3, hỏi lại 3 |

Số tự động lần 4 (v7 chạy lại → v9): khuôn "dựa vào đâu" 66% → 0%; lặp kiểu với câu hỏi thêm trước 65% → 1%; Guard chặn 2% → 3%;
lộ từ kỹ thuật lạ 5% → 3%; số từ 16 → 15; focus ghi 100%, từ của focus có trong câu trả lời 90%.
Tổng chi phí so thử: ~0,82 USD.
