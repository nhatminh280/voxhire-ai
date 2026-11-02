# Đợt 1 sửa lỗi agent phỏng vấn — spec

> **Bản 03/11/2026.** Rút gọn từ bản tổng hợp nguyên nhân gốc sau buổi chạy thật 02/11/2026 và quyết định của người
> dùng cùng ngày. Bằng chứng chi tiết (log, checkpoint, test tái hiện) nằm ngoài repo, trong `.superpowers/debug-2026-11-03/`
> (gitignore). Mục ghi *(Claude chọn)* là mặc định Claude tự quyết; người dùng đổi được.

## 1. Phạm vi

Đợt này sửa tại gốc bảy nguyên nhân R1, R2, R3, R5, R6, R7, R8, phía `ai-services/`, cộng một tài liệu yêu cầu cho team BE.

**Ngoài phạm vi: R4** (prompt v7 thiếu nước đi "trả lời thẳng / làm rõ đề", luật "luôn là câu hỏi", guard chặn câu
không phải câu hỏi; gây B5, B6). R4 chuyển sang **đợt prompt v8**, vì cần benchmark LLM. Đợt này **không sửa chữ của
prompt phỏng vấn và không sửa luật guard**. Chỗ R2/R3 chồng lên R4 thì chỉ làm phần R2/R3: agent luôn nói một câu, còn
nội dung câu trả lời đúng hay chưa là việc của v8.

## 2. Nguyên nhân gốc trong phạm vi

| Gốc | Tóm tắt | Lỗi đã thấy |
|---|---|---|
| R1 | Không có cổng đầu vào. VAD mặc định (`min_speech_duration=0.05`) cho tiếng động 0,2–0,3 s thành clip ~1,4 s gửi STT; Whisper turbo bịa câu ("Hãy subscribe cho kênh…", "Cảm ơn các bạn đã theo dõi."); sau STT không lọc gì; FSM coi mọi chữ là câu trả lời. Turbo không cho độ tin cậy dùng được, nên không lọc theo `no_speech_prob` | A1, một phần B2/B4/B5 |
| R2 | Phần làm bài: guard chặn cả hai bản nháp thì agent im lặng, không log | B1 |
| R3 | Phần làm bài chỉ đáp ngay khi câu có "?" hoặc khớp `detect()`; STT hay bỏ "?"; `detect()` chỉ hiểu xưng "em" | B4 |
| R5 | Vào lại phòng: bỏ qua mọi lượt sinh bởi im lặng (kể cả câu chính do im lặng đẩy sang), và câu hỏi lại không được ghi vào lịch sử | C1 (hỏi lại câu 1 mỗi lần vào lại; câu trả lời bị gán nhầm câu) |
| R6 | Đồng hồ: im lặng tính từ lúc *yêu cầu* lượt agent (trước khi sinh và phát); lời nhắc giám sát ăn mất cửa sổ; đồng hồ hỏi đáp chạy cả lúc mất kết nối; micro chết bị coi là im lặng nên câu chính trôi | B2, C2 |
| R7 | Ngôn ngữ buổi không tới Assignment (BE không gửi; `AssignmentRequest` không có trường; prompt không có luật) | B7 (đề tiếng Anh trong buổi tiếng Việt) |
| R8 | Lời agent bị cắt (lời nhắc giám sát `interrupt(force=True)`, ứng viên nói chen) mà không ghi nhận, không phát lại | Đọc đề bị cắt ở "1. Use" |

## 3. Quyết định của người dùng (bắt buộc)

1. **Im lặng suốt câu chính** (đã nhắc một lần): agent **hỏi trước rồi mới chuyển**: "Bạn cần thêm thời gian, hay mình
   chuyển câu nhé?". Chỉ chuyển khi ứng viên đồng ý hoặc vẫn im. **Cả buổi chưa có tiếng nào** thì nhắc kiểm tra micro.
2. **Phần làm bài, guard chặn cả hai bản nháp:** nói **một câu cố định an toàn** và **log cảnh báo**; không sinh lần 3.
3. **Đồng hồ hỏi đáp dừng khi ứng viên mất kết nối.** "Câu cuối" vẫn theo **giờ còn lại** (không đổi luật).
4. **Soạn yêu cầu cho team BE**: gửi `language` + `level` cho Assignment, giữ `problems[]`. Trong lúc chờ, phía AI **suy
   ngôn ngữ từ JD**.

## 4. Mặc định Claude chọn

- Bỏ đoạn nói ngắn hơn **0,4 s** trước STT, **chỉ trong đường orchestrator** (replay buổi 02/11: bỏ 3/4 câu bịa, không mất
  lượt thật; lượt thật ngắn nhất 0,64 s). Câu một tiếng rất ngắn ("Có") có thể mất: kiểm lại khi chạy thật.
- Blocklist cụm bịa của Whisper sau STT: chỉ cụm nhiều chữ (không bao giờ chặn "cảm ơn" đứng riêng).
- Lượt chỉ có tiếng đệm ("ừm", "à", "...", "K") ở hỏi đáp: agent nói "Mình nghe chưa rõ…", không tính là câu trả lời,
  không kết thúc hỏi đáp. Ở phần làm bài: im lặng (ứng viên đang nghĩ).
- Vào lại phòng: hỏi lại **câu đang mở** (câu chính mới nhất, hoặc câu hỏi tiếp sau nó); câu hỏi lại được ghi vào lịch sử.
- Cổng lọc và mọi thay đổi worker chỉ áp cho **đường orchestrator**; không đụng `build_stt` dùng chung và đường
  `AgentSession` legacy của team.
- Đồng hồ im lặng tính lại từ lúc agent **phát xong** (sự kiện mới `agent_spoke`, không bắt buộc, tương thích ngược), và từ
  lúc lời nhắc giám sát xong. Mặc định của server đổi 40 s → **30 s** (đo thật: ứng viên hiện được trung bình 31,7 s).
- Đồng hồ phần làm bài vẫn chạy khi mất kết nối (như hợp đồng hiện nay).
- Lời agent bị lời nhắc giám sát cắt thì **phát lại một lần**; bị ứng viên nói chen thì chỉ log.
- Ngôn ngữ đề: BE gửi `language` thì dùng; không gửi thì suy từ JD (tỉ lệ chữ có dấu tiếng Việt). Đề tiếng Anh giữ prompt
  y nguyên từng byte.
- Các câu cố định mới (nghe chưa rõ, hỏi chuyển câu, chờ thêm, kiểm tra micro, câu an toàn phần làm bài) do Claude viết.

## 5. Tiêu chí nghiệm thu

| Gốc | Đạt khi |
|---|---|
| R1 | Worker đường orchestrator nạp VAD với `min_speech_duration=0.4`; final STT chứa cụm bịa không tới Orchestrator, không vào transcript; lời thật có "cảm ơn" vẫn qua; ở hỏi đáp, lượt chỉ có tiếng đệm được hỏi lại và không kết thúc hỏi đáp kể cả ở câu cuối |
| R2 | `coding_speech` bị chặn hai lần (hoặc LLM lỗi) → agent nói câu an toàn, không tốn lượt gợi ý/nhắc; mọi lần rơi vào đường an toàn (cả hỏi đáp) có một dòng WARNING kèm `interview_id`, trigger, lý do |
| R3 | Mọi lời ứng viên ở phần làm bài (trừ tiếng đệm) được một lượt đáp, có "?" hay không; giãn cách 120 s chỉ áp cho `code_run`; `detect()` hiểu "tôi", "mình", "em" |
| R5 | Vào lại sau khi im lặng đã đẩy sang câu chính K: agent hỏi lại K; vào lại nhiều lần vẫn là K; câu hỏi lại nằm trong transcript và question log (`move="reask"`), không làm lệch con trỏ câu chính |
| R6 | Im lặng tính từ lúc phát xong và từ lúc lời nhắc giám sát xong; mất kết nối ở hỏi đáp thì hạn hỏi đáp lùi đúng bằng thời gian vắng; im lặng suốt câu chính → nhắc → hỏi chuyển câu (hoặc kiểm tra micro nếu cả buổi chưa có tiếng) → chỉ chuyển khi đồng ý hoặc vẫn im |
| R7 | `AssignmentRequest.language` có; JD tiếng Việt (hoặc `language="vi"`) → prompt có luật viết đề bằng tiếng Việt, giữ code/định danh/test; JD tiếng Anh → prompt không đổi; có tài liệu yêu cầu BE trong `docs/orchestrator/` |
| R8 | Câu bị lời nhắc giám sát cắt được phát lại đúng một lần, có WARNING; câu bị ứng viên nói chen có dòng log; không phát lại sau khi buổi kết thúc |

Mọi bộ test hiện có giữ xanh (trừ những test đang **ghim chính lỗi**, được sửa có chủ đích và ghi rõ trong plan); kịch bản
mock vẫn 19 `ĐẠT`. Không gọi LLM/STT thật trong test.

## 6. Ràng buộc

- Chỉ sửa `ai-services/` và `docs/orchestrator/`. Không sửa code BE/FE, `docker-compose*.yml`, `configs/*.yml`, hạ tầng.
- Hợp đồng `docs/orchestrator/hop-dong-api.md` cập nhật ở mọi chỗ API hoặc sự kiện đổi; giữ tương thích ngược.
- Không sửa chữ prompt phỏng vấn (`interview_core/prompt_files/`) và luật guard (R4).
