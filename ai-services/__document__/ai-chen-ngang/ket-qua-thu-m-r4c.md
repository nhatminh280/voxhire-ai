# Kết quả buổi thử m-r4c (23/11, nhánh feat/khong-chen-ngang d85b80a)

Một người đọc `kich-ban-thu.md`, mic laptop, screening/ai tiếng Việt, 6 câu + câu hỏi phụ. Report STT tắt. Log worker JSON
(thời gian chính xác tới ms). Giờ trong buổi = giây kể từ t0.

| Câu | Thử gì | Sự kiện log | Số lượt trong transcript |
|---|---|---|---|
| 1 | nghỉ 3 s rồi nói tiếp | `reply cut off ... 0.0 s` lúc 69 s: câu trả lời về (15:52:53.83) đúng lúc ứng viên vừa nói tiếp, AI phát ~0,6 s rồi bị cắt; R4 ghép (`merged after reply started`) | **1** |
| 2 | bình thường | trả lời 2,2 s sau khi chốt lượt | 1 |
| 3 | "ừm" rồi nghỉ | 2 mẩu ghép S4 (`held for merging`), **12,6 s** mới có câu trả lời: lần gọi Orchestrator đầu ~8 s (LLM chậm), không phải R4c | **1** |
| 4 | nghỉ 3 s + đoạn dài | **`reply held`** lúc 201 s (AI không cất tiếng), rồi `merged after reply started` | **1** (366 ký tự) |
| 5 | ho rồi im | không có sự kiện giữ/cắt; AI hỏi tiếp bình thường | 1 |
| 5 phụ | ứng viên nói một mẩu, ngừng, nói tiếp | câu trả lời về sau 0,1 s; ứng viên nói tiếp cùng lúc → `reply cut off ... 0.0 s` lúc 280 s, ghép | 1 |
| 6 | nói xong, im lâu | bình thường | 1 |
| Mời hỏi lại | câu chuyển phần | không có phần mời hỏi lại trong buổi này (AI hỏi xong 6 câu thì kết thúc), không kiểm được | — |

Đếm: `reply held` 1, `reply cut off` 2 (cả hai 0,0 s), `cut reply not replayed: text` 3 (cả 3 ca đều ra chữ thật và được ghép),
`continuation expired` 0, `merge refused` 0, `cut reply replayed` 0. **Cả 6 câu kịch bản đều là đúng 1 lượt** (m-stt6: câu 4 bị tách
2 lượt, AI hỏi thêm ở giữa).

Thời gian Orchestrator trả lời (không tính câu chuyển sẵn 0,1–0,2 s): 1,7–3,8 s; một lần 12,6 s (LLM chậm + ghép).

## Nhận xét
- Ca R4c thiết kế cho (ứng viên nói tiếp trong lúc chờ câu trả lời) đã chạy đúng ở câu 4: AI không cất tiếng.
- Còn ca sát nút: ứng viên bắt đầu nói tiếp chỉ trong khoảng ~0,3 s quanh lúc câu trả lời về (độ trễ phát hiện giọng của VAD).
  Khi đó AI vẫn kịp phát ~0,5 s rồi bị cắt; lượt vẫn được ghép đúng. Muốn bỏ hẳn phải chờ thêm ~0,3 s trước mỗi câu trả lời
  (trái quy tắc không chậm hơn) — chưa làm.
- Ngoài phạm vi, ghi lại: lượt 7 là câu bịa kiểu Whisper ("…trong phần bình luận") lọt bộ lọc ảo giác; LLM có lúc trả lời chậm 8 s;
  buổi không có phần mời ứng viên hỏi lại.
