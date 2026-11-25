# Đợt 3a: câu hỏi lấy từ plan và sửa luồng hỏi đáp (spec)

Ngày 06/11/2026. Nguồn: buổi chạy thật `e2820ffd`, ngày 05–06/11, vị trí Kỹ sư AI Junior (transcript và log nằm ở scratchpad phiên). Phạm vi chỉ gồm phía AI: Orchestrator, interview core, worker giọng nói. Không sửa BE/FE.

## 1. Vì sao

Buổi 05–06/11 cho thấy năm vấn đề người dùng nhận ra ngay khi ngồi phỏng vấn:

| # | Thấy gì | Nguyên nhân gốc (đã kiểm trong code) |
|---|---|---|
| P1 | Câu hỏi chung chung, lặp khuôn: "Bạn đã dùng {python/fastapi/docker} để giải quyết vấn đề gì, và vì sao chọn nó?" | Buổi live dùng `mock_ports`. Câu hỏi hỏi đáp sinh từ khuôn mẫu trong `adapters/mock/assignment.py:54`. Plan do Planning Agent của team sinh (có các câu tốt về RAG, guardrail, FastAPI, xử lý tiếng Việt) đi tới glue (`voxhire.py:69`) nhưng chỉ được dùng để ghép JD |
| P2 | Ứng viên nói "chuyển câu đi" thì agent hỏi tiếp về FastAPI. "Chuyển sang câu tiếp theo" thì agent đáp kiểu từ chối "Phần này mình chưa chia sẻ được…" | Nhóm cụm "chuyển câu" (`detect.py:24`) chỉ được xét ngay sau câu agent tự đề nghị chuyển. Ở chỗ khác, câu này đi vào LLM và bị hiểu thành `redirect_trick` |
| P3 | Một câu trả lời bị tách thành 4–5 lượt; agent nói dở "Được", "Về việc dùng" | Gộp mảnh (S4) chỉ chạy khi câu trả lời còn đang tính. Khi agent đã bắt đầu nói, mảnh mới bị coi là chen lời, thành một lượt riêng (quyết định I2 còn treo) |
| P4 | Ứng viên đang trả lời câu cuối thì agent chuyển sang phần làm bài | Mảnh đầu của câu trả lời cuối kích hoạt `qa_last_asked`, FSM sang `in_coding` ngay, phần còn lại của câu trả lời rơi vào lời giới thiệu bài |
| P5 | Đề bài 2 được đọc kèm "## Tính toán…", "**Role context**" | `scripted.py:75` đọc nguyên `statement` (markdown) của đề |
| P6 | Có 9 lần vi phạm mới bị kết thúc | Mỗi lần F5, worker mở job mới và `ProctorEpisodes` đếm lại từ 0. Số đếm chỉ nằm trong bộ nhớ worker |

## 2. Quyết định của người dùng (06/11)

- **D1. Không cho ứng viên tự xin chuyển câu.** Người dùng: "khi đi interview thì người ta làm gì cho chuyển câu, biết gì nói đó chứ". Ứng viên nói "chuyển câu", "câu khác", "bỏ qua" thì agent **không chuyển**, mà đáp một câu cố định khuyến khích nói những gì biết, rồi giữ nguyên câu hỏi.
- **D2. Giữ nguyên việc agent tự đề nghị chuyển câu khi ứng viên im lâu.** Im 30 s thì nhắc; thêm 30 s thì hỏi "Bạn cần thêm thời gian, hay mình chuyển câu nhé?". Nếu ứng viên đồng ý ở đây thì chuyển như hiện tại.
- **D3. "Em không biết" là một câu trả lời, và là tín hiệu trừ điểm.** Người dùng: "nói em không biết là em này không có tìm hiểu, không có trách nhiệm". Agent ghi nhận lịch sự rồi sang câu chính kế tiếp, không gặng hỏi. Lượt đó được gắn nhãn để Inspector tính là điểm yếu của năng lực câu hỏi đang đánh giá. (25/11, luật KL: lần đầu được khích lệ một lần trên cùng câu, xem `docs/orchestrator/thiet-ke-khich-le-khi-khong-biet.md`.)

## 3. Yêu cầu

### R1. Câu hỏi hỏi đáp lấy từ plan (P1)
- Câu chính của phần hỏi đáp lấy từ plan, theo thứ tự: các câu của phase `intro`, rồi phase `qa`. Mỗi câu giữ `text`, `competency` và `probe` (gợi ý hướng hỏi tiếp, đưa vào ngữ cảnh khi LLM viết câu hỏi tiếp).
- Số câu chính bằng số câu trong plan, tối đa bằng `directive.qa_count` của cấp. Thời lượng phần hỏi đáp giữ theo cấp. Phần thời gian dư dành cho câu hỏi tiếp (`followups_per_main` = 2 như hiện tại).
- Plan không có câu nào (thiếu plan, sai cấu trúc) thì dùng lại bộ khuôn mẫu hiện tại, kèm một dòng log `qa questions: template fallback (no plan questions)`.
- Câu của phase `coding` và `wrapup` trong plan **không** đưa vào phần hỏi đáp ở đợt này.
- Không đổi hợp đồng với BE: plan đã có sẵn trong detail mà glue nhận. Thay đổi nằm ở `VoxHireAssignment` (glue), không đụng lõi FSM.

### R2. Ứng viên xin chuyển câu (P2, D1)
- Nhận diện bằng luật (dùng lại `STRONG_MOVE_ON` / `NEGATED_MOVE_ON`), **ngoài** bối cảnh câu agent tự đề nghị chuyển, khi câu nói **ngắn** (nghĩa là không phải một câu trả lời có nội dung; ngưỡng do Claude chọn và ghi trong plan).
- Agent đáp một câu cố định (`fixed_reply`, không gọi LLM), giữ câu chính hiện tại. Nước đi mới `skip_refused`, không tính vào `followups_per_main`, không đặt lại đồng hồ im lặng của câu. Có 3 biến thể câu chữ, chọn xoay vòng:
  - "Bạn cứ chia sẻ những gì bạn biết về phần này nhé, chưa chắc cũng không sao."
  - "Mình muốn nghe cách bạn nghĩ về câu này, bạn cứ nói những gì bạn biết nhé."
  - "Bạn thử trả lời theo hiểu biết của mình nhé, chưa đầy đủ cũng được."
- Trong bối cảnh agent tự đề nghị chuyển câu (D2): giữ nguyên hành vi hiện tại.
- Không bao giờ đi vào nhánh `redirect_trick` vì câu xin chuyển.

### R3. "Em không biết" (D3)
- Nhận diện bằng luật các cụm nhận là không biết hoặc chưa làm ("em không biết", "mình không biết", "chưa tìm hiểu", "chưa làm cái này", "không rõ phần này"…), khi câu nói ngắn và không có nội dung trả lời khác.
- Agent đáp một câu cố định ngắn rồi hỏi luôn câu chính kế tiếp, giống câu nối chuyển câu hiện có, ví dụ "Không sao, mình sang câu tiếp theo nhé." + câu chính kế. Không hỏi tiếp, không gợi ý.
- **Cập nhật 25/11 (luật KL):** "không biết" lần đầu của một câu chính (hoặc câu hỏi thêm của nó) nay được khích lệ một lần trên cùng câu; chỉ lần "không biết" thứ hai (hoặc im lặng) mới sang câu kế như mô tả trên. Xem `docs/orchestrator/thiet-ke-khich-le-khi-khong-biet.md`.
- Lượt của ứng viên được gắn nhãn `admits_unknown`, kèm `competency` của câu chính, trong transcript gửi BE (trường `kind` / `tags` hiện có của `append_transcript_turn`) và trong báo cáo của Orchestrator.
- Inspector: thêm vào prompt rằng một lượt `admits_unknown` là **tín hiệu trừ điểm** cho năng lực đó (ứng viên chưa tìm hiểu), nhưng không tự động loại ứng viên.

### R4. Gộp mảnh câu cả khi agent đã bắt đầu đáp (P3; chốt I2)
- Nếu ứng viên nói tiếp trong lúc agent đang đọc câu đáp cho chính lượt trước đó, và mảnh mới bắt đầu trong vòng **2,5 s** kể từ lúc agent bắt đầu phát (Claude chọn, chỉnh sau khi chạy thật): worker dừng câu đang đọc, báo Orchestrator rút câu đó (`reply_retracted`), gộp chữ của mảnh mới vào lượt trước rồi gửi lại thành một lượt.
- Quá 2,5 s thì vẫn là chen lời bình thường, như hiện tại.
- Câu cố định ngắn ("Được rồi.") cũng áp dụng cùng luật.
- Log: `candidate turn merged after reply started (x.x s)`, không ghi nội dung.

### R5. Không cắt ngang câu trả lời cuối của phần hỏi đáp (P4)
- Khi câu đang trả lời là câu chính cuối, hoặc hết giờ hỏi đáp: chỉ chuyển sang phần làm bài khi lượt nói của ứng viên đã **xong hẳn**, tức là không có mảnh mới trong cửa sổ gộp của R4, tính cả mảnh tới sau 1,5 s im.
- Giới hạn trên dùng `qa_answer_grace_s` (120 s) đã có. Ứng viên vẫn đang nói thì không chuyển, trừ khi vượt giới hạn này.

### R6. Đọc đề không kèm markdown (P5)
- Lời giới thiệu bài chỉ đọc: "Bài i: {tiêu đề}." + câu đầu của đề sau khi bỏ markdown (bỏ tiêu đề `#`, `**`, danh sách, khối code, bảng), tối đa ~30 từ, kèm "Đề chi tiết đã hiện trên màn hình." Không đổi nội dung đề hiện trên màn hình.

### R7. F5 không xoá số vi phạm giám sát (P6)
- Số đợt vi phạm (`ProctorEpisodes.count`) phải sống qua việc worker mở job mới cho cùng buổi.
- Cách lưu do plan quyết, phải dùng được với cả đường Orchestrator lẫn đường legacy. Phương án ưu tiên: lưu ở Orchestrator, qua một sự kiện mới từ worker hoặc trong ctx; worker đọc lại khi vào lại. Không thêm yêu cầu cho BE.
- Đủ 5 đợt (tính cả trước F5) thì kết thúc như hiện tại.

## 4. Ngoài phạm vi
- Độ trễ LLM (Đợt 3b), lớp sửa lỗi ASR (Đợt 3c).
- Câu hỏi phase `coding` / `wrapup` của plan; câu hỏi sinh bằng LLM thay plan.
- Cờ tắt khung plan/transcript của FE, sự kiện `tab_return` (chờ team, #9).

## 5. Nghiệm thu
- Test tự động cho từng yêu cầu R1–R7. Kịch bản mới trong `app.orchestrator.run`: buổi lấy câu hỏi từ plan; xin chuyển câu bị từ chối; "em không biết" rồi sang câu kế; câu trả lời cuối có hai mảnh.
- Toàn bộ test và 20 kịch bản cũ vẫn ĐẠT. Kịch bản cũ nào mâu thuẫn với D1 thì sửa kịch bản, và ghi lý do trong plan.
- Chạy thật một buổi Kỹ sư AI Junior (kịch bản `test-dot-2/03-kich-ban.md`, cập nhật bước A8 và thêm bước "xin chuyển câu" và "em không biết"):
  - câu hỏi đúng các câu trong plan;
  - xin chuyển câu bị từ chối lịch sự;
  - "em không biết" thì sang câu kế;
  - câu trả lời có chỗ ngừng chỉ được đáp một lần;
  - câu trả lời cuối không bị cắt;
  - đề không bị đọc kèm markdown;
  - F5 rồi vi phạm tiếp thì số đếm cộng dồn.
