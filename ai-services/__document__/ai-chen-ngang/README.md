# AI chen ngang khi ứng viên nghỉ giữa câu: tìm hiểu (21/11)

Hai file chi tiết bên cạnh:
- `tim-hieu-code-va-log.md`: cách code đang quyết định "ứng viên đã nói xong", mỗi lần bị cắt trong buổi thử `m-stt5b` và `m-stt6`, kèm dòng code (Opus đọc code + dòng thời gian log).
- `tim-hieu-tren-mang.md`: các mô hình/dịch vụ đoán hết lượt, hỗ trợ tiếng Việt hay không, độ trễ, giấy phép, nguồn có ngày (Sonnet tìm trên mạng).

**Giới hạn của bằng chứng.** Log gốc của hai buổi thử mất do máy khởi động lại (21/11 22:47). Phần log dựa trên dòng thời gian đã ghi lại trước đó (sai số ±1 s), 1 người đọc kịch bản, 2 buổi. Nguyên nhân của ca m-stt6 câu 4 đã tái hiện bằng test tạm, chưa khớp bằng log. Cần xác nhận lại ở buổi thử sau (tìm dòng `continuation expired`).

## Điều tìm được

1. **Hiện tại:** tiếng Việt dùng VAD thuần (mô hình đoán hết lượt của LiveKit không có tiếng Việt). Lượt được chốt khi ứng viên im **1,5 s**. Từ lúc ứng viên ngừng nói đến lúc AI cất tiếng mất khoảng **3,3–4,2 s**: 1,5 s chờ + 1,6–2,1 s Orchestrator/LLM + 0,1–0,2 s TTS.
2. **Nghỉ trong câu** thường 0,2–1,4 s (trung vị ~0,6–0,8 s), không bị cắt. **Nghỉ gây cắt** là 1,8–3,4 s (log), tức trên 1,5 s.
3. **3 lần bị cắt do nghỉ** trong 2 buổi. Cả 3 lần AI đều đã cất tiếng đè lên ứng viên. 2 lần được ghép lại thành một lượt trong transcript, 1 lần không ghép (m-stt6 câu 4: lượt 1 / AI hỏi thêm / lượt 2).
4. **Nguyên nhân chính:** ứng viên nghỉ 2–3 s rồi nói tiếp **trong lúc AI còn đang chờ câu trả lời của LLM** (~2 s). Khi câu trả lời về, worker phát luôn mà không kiểm tra "ứng viên có đang nói không". Cơ chế ghép hiện có (S4, R4) chỉ sửa transcript sau khi AI đã bị cắt.
5. **Lỗi ở ca m-stt6 câu 4:** nếu ứng viên nói tiếp trước khi câu nói của AI bắt đầu, mốc thời gian nói tiếp bị xoá (`orchestrator_path.py:1333-1335`, `:963`). Phần nói tiếp dài hơn 10 s thì bị coi là "hết hạn ghép", nên thành lượt riêng.
6. **Trên mạng:** không có mô hình tiếng Việt nào dùng ngay được.
   - NAMO (dựa trên chữ, Apache-2.0) tự báo độ đúng 82–86%.
   - Pipecat Smart Turn (dựa trên âm thanh) tự xếp tiếng Việt kém nhất trong 23 ngôn ngữ (79%).
   - LiveKit 1.6 cho cắm **bộ đoán tự viết**, chạy trong lúc đang chờ sẵn, nên không làm chậm lượt bình thường.

## Các cách và đề xuất

| Cách | Làm gì | Ảnh hưởng tốc độ AI | Ghi chú |
|---|---|---|---|
| **A** | Worker **không phát câu trả lời khi ứng viên đang nói** (hoặc chữ của họ chưa về). Giữ lại, coi lượt sau là phần nối tiếp, ghép vào. Ứng viên im mà không thêm chữ thì phát câu đã giữ. | 0 (ứng viên im thì phát ngay như cũ) | Sửa đúng ca quan sát được: AI không đè lên ứng viên nữa |
| **B** | Sửa lỗi mốc thời gian ở mục 5 | 0 | Ca kiểu câu 4 được ghép lại thành một lượt |
| C | Bộ đoán hết lượt tiếng Việt cắm vào LiveKit: quy tắc trên chữ (kết thúc bằng "và", "thì", "là", "nhưng", không có dấu chấm…), sau này có thể thêm NAMO | 0 nếu đoán "xong" đúng; đoán sai thì lượt đó chờ thêm 1,5–2 s | Cho ca ứng viên nghỉ lâu mà không nói tiếp; cần dữ liệu đo |
| D | Chờ lâu hơn cho câu hỏi dài | chậm hơn ở các câu đó | Trái quy tắc "không chậm hơn" |
| F | Chế độ "dynamic" của LiveKit | chậm hơn mọi lượt sau khi học | Trái quy tắc |
| — | Đổi sang AssemblyAI streaming (có đoán hết lượt) | không rõ | Phải thay STT Groq, việc lớn |

**Đề xuất:** làm **A + B** trước. Chỉ sửa worker, không làm chậm AI, nhắm đúng lỗi đã thấy. Sau đó chạy lại buổi thử có người. Nếu vẫn còn ca ứng viên nghỉ lâu mà không nói tiếp thì mới làm **C**, kèm một bộ dữ liệu nhỏ tự gán nhãn để đo (dùng lại khung `livekit/eot-bench`).

Việc riêng đáng biết: thời gian từ lúc ứng viên ngừng nói đến lúc AI nói là ~3,5 s, phần lớn là chờ Orchestrator/LLM (~2 s), không phải 1,5 s chờ hết lượt.

## Đã làm

- 21/11, A + B (commit `fix(interview): không phát câu trả lời khi ứng viên đang nói tiếp (R4c) + giữ mốc nói tiếp khi bị cắt`, nhánh `feat/khong-chen-ngang`): quy tắc **R4c** trong `orchestrator_path.py`. Câu trả lời về mà ứng viên đã nói tiếp và vẫn đang nói (hoặc chữ còn đang về) thì không phát, log `reply held: the candidate is speaking again`; lượt sau đi với `merge`; phần nói tiếp chỉ là tiếng động thì phát lại câu đã giữ (R4b). B: ứng viên nói tiếp trước khi câu bị cắt kịp phát thì mốc nói tiếp được giữ, phần nối dài hơn 10 s vẫn ghép. Chưa thử có người.

## Cần xem ở buổi thử có người (sau R4c)
- Đếm dòng `reply held`, `reply cut off`, `cut reply replayed`, `continuation expired` (metrics đã đếm `reply held`).
- Nghi vấn I2 đã sửa: so giờ `cut reply replayed` với `stt request: start` kế tiếp; nếu STT bắt đầu < 0,3 s sau khi phát lại là vẫn còn khe.
- M3: ứng viên cắt ngang câu được phát lại sau khi giữ → lượt sau thành lượt thường, không ghép.
- Ứng viên nói "ừm" rồi ngừng ngắn → AI có thể nói ngay sau tiếng "ừm".
- LiveKit có báo "speaking" ngay đầu lúc nói tiếp không (độ trễ VAD ~0,25 s).
