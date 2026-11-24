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
| 5 | 30 sạch | v9 vs **v10** (v9 bỏ trường focus) | 0,068 USD | giám khảo mù: v9 11, v10 11, hoà 8 (ngang nhau) |

Lần 4 chi tiết (giám khảo mù, thang 1–5):

| | v7 | v9 |
|---|---|---|
| Xoáy vào chi tiết cụ thể | 2,50 | **3,47** |
| Tự nhiên | 3,77 | **3,93** |
| Không có lỗi nào | 9/30 | **18/30** |
| Lỗi hay gặp | hỏi lý do chi tiết vụn 12, hỏi lại 6, lộ ý 3 | chép chữ STT sai 3, chung chung 3, hỏi lại 3 |

Số tự động lần 4 (v7 chạy lại → v9): khuôn "dựa vào đâu" 66% → 0%; lặp kiểu với câu hỏi thêm trước 65% → 1%; Guard chặn 2% → 3%;
lộ từ kỹ thuật lạ 5% → 3%; số từ 16 → 15; focus ghi 100%, từ của focus có trong câu trả lời 90%.
Lần 5 (v10 = v9 không ghi `focus`, vì review thấy v9 viết dài hơn): cụ thể v9 3,27 / v10 3,47; tự nhiên 3,47 / 3,50;
không lỗi 14 / 13; khuôn 2% / 0%; lặp kiểu 3% / 3%; Guard chặn 4% / 4%; lộ từ lạ 3% / 10% (regex, 9/90); số từ 15 / 17.

Độ trễ (chỉ agent interview, OpenRouter không ghim nơi chạy, mỗi bản 90 lần gọi):

| | token ra (trung vị) | chờ token đầu (trung vị / p90) | thời gian viết sau token đầu (trung vị) | tổng (trung vị / p90) |
|---|---|---|---|---|
| lần 4 v7 | 30 | 0,59 / 0,93 s | 0,23 s | 0,85 / 1,47 s |
| lần 4 v9 | 47 | 0,64 / 1,57 s | 0,39 s | 1,08 / 1,87 s |
| lần 5 v9 | 47 | 0,60 / 1,05 s | 0,22 s | 0,89 / 1,44 s |
| lần 5 v10 | 41 | 0,66 / 1,04 s | 0,22 s | 0,94 / 1,40 s |

Đọc: phần chênh do viết thêm token chỉ 0–0,16 s tuỳ nơi chạy nhanh hay chậm; phần còn lại của khoảng chênh 0,23 s ở lần 4 là
chờ token đầu (hàng đợi của nơi chạy), dao động giữa các lần chạy. v10 bớt 6 token so với v9; so với v7 còn hơn ~11 token
(trường `kind` và câu dài hơn). Chỉ so được trong cùng một lần chạy.
Tổng chi phí so thử: ~0,89 USD.

## Giả lập luồng hỏi đáp (`evaluation/qa_flow`), v7 vs v10, cùng một lần chạy (24/11)

Mỗi bản 22 ca × 5 lần = 110 lần, gemma-4-31b qua OpenRouter (chưa ghim nơi chạy), 0,056 USD cả hai.
Đo việc AI chuyển câu chính quá sớm (premature skip) và giữ sai (wrongful hold), thứ phép replay ở trên không đo.

| | v7 | v10 |
|---|---|---|
| quota 1/2 (model quyết): chuyển câu quá sớm | 1/60 | 0/60 |
| quota 2/2 (code quyết, như nhau): chuyển câu quá sớm / giữ sai | 10/30 / 0/20 | 10/30 / 0/20 |
| nhóm lạc đề (off_topic): chuyển câu quá sớm | 11/30 | 10/30 |
| lỗi gọi | 0 | 0 |
| thời gian trung bình một lượt do model sinh (gen + guard, quota 1/2) | 2,03 s | 1,95 s |

Đọc: v10 không làm luồng hỏi đáp xấu đi. Các lần chuyển câu sớm ở quota 2/2 do code quyết (hết lượt hỏi thêm), giống
hệt ở cả hai bản. Ca tự đặt, ít lần chạy: chỉ là phép thử khói, so trong cùng lần chạy.
