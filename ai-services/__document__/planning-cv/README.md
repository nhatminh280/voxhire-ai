# Đo chọn model cho bước phân tích CV (Planning Agent, P2 v2)

Ngày 02/12. Spec: `docs/orchestrator/thiet-ke-planning-phan-tich-cv.md` mục 5.1. Bộ đo: `evaluation/planning_cv/`.

## Cảnh báo, đọc trước khi dùng số

- **Bộ thử nhỏ:** 8 cặp CV/JD, mỗi cặp chạy 2 lần cho mỗi model, tức 16 lần gọi mỗi model. Có 7 cặp là CV tự viết, đáp án
  được viết trước khi chạy model. Cặp còn lại là fixture có sẵn trong `data/fixtures`.
- **Chỉ so các model trong cùng một vòng.** Vòng 1 dùng cách so câu trích cũ nên không so được với vòng 2 (xem bên dưới).
- **p50/p90** chỉ tính các lần gọi thành công. Cột `err` và `json` đếm số lần lỗi.
- **Lệch cấu hình giữa các model:** Sonnet 5.5 và Gemini 3.8 Flash bắt buộc bật suy nghĩ (OpenRouter trả HTTP 400
  "Reasoning is mandatory" nếu tắt). Hai model này chạy với `reasoning = { effort = "low" }`, `max_tokens = 4000`,
  `timeout_s = 60`. Các model còn lại tắt suy nghĩ, `max_tokens = 1200`, `timeout_s = 20`.
- **Chi phí** tính theo bảng giá trong `configs/llm.toml` (giá OpenRouter ngày 01/12).

## Vòng 1 (`runs/2026-12-02.json`, bỏ)

Phát hiện hai vấn đề:

- Sonnet 5.5 và Gemini 3.8 Flash lỗi cả 16/16 lần, vì cấu hình tắt suy nghĩ.
- Tỉ lệ "câu trích bịa" bị đếm sai. Mình kiểm lại từng câu bị đánh là bịa của gemma và haiku (chạy thêm một lần): không có
  câu nào bịa thật. Model chỉ thêm dấu ":" sau tiêu đề ("Skills: Python" so với "Skills\nPython") hoặc nối hai đoạn có
  thật bằng "...".

Cách sửa (commit 30d0638): `quote_in_cv` bỏ dấu câu trước khi so, và tách câu trích theo "..." rồi tìm từng đoạn theo
đúng thứ tự trong CV. Sau đó chạy lại toàn bộ thành vòng 2.

## Vòng 2 (thay bằng vòng 3)

`runs/2026-12-02-r2.json` (code 30d0638) và `runs/2026-12-02-r2-reasoning-low.json` (code 9b6771b). Hai lần chạy dùng
cùng prompt (`prompt_sha` 61acf1bd5fb2) và cùng luật chấm.

| Model | Đúng (acc_all) | Câu trích bịa | Nhận nhầm có bằng chứng | p50 | p90 | Lỗi | Chi phí mỗi buổi |
|---|---|---|---|---|---|---|---|
| anthropic/claude-sonnet-5.5 (suy nghĩ low) | **0.95** | 4.0% | 0 | 4.9 s | 6.5 s | 0 | ~$0.0096 |
| google/gemma-4-31b-it | 0.90 | 1.4% | 0 | 2.6 s | 9.0 s | 0 | ~$0.0002 |
| anthropic/claude-haiku-5.5 | 0.81 | 2.1% | 1 | 3.4 s | 4.0 s | 0 | ~$0.0005 |
| google/gemini-3.1-flash-lite | 0.78 | **12.5%** | 2 | 1.5 s | 1.9 s | 0 | ~$0.0006 |
| google/gemini-3.8-flash (suy nghĩ low) | 0.74 | 0.0% | 0 | 3.6 s | 5.1 s | 0 | ~$0.0017 |
| qwen/qwen3-30b-a3b-instruct-2507 | 0.67 | **14.0%** | 8 | 7.5 s | 9.2 s | 0 | ~$0.0002 |
| minimax/minimax-m3 | 0.43 | 4.9% | 0 | 3.5 s | 5.7 s | 0 | ~$0.0006 |

Giải thích các cột:

- **Đúng:** tỉ lệ kỹ năng trong đáp án mà model nhận đúng. Kỹ năng có bằng chứng phải đi kèm một câu trích có thật; kỹ
  năng thiếu phải được ghi vào danh sách thiếu.
- **Nhận nhầm có bằng chứng:** model khẳng định CV có bằng chứng cho một kỹ năng mà đáp án ghi là thiếu.

## Áp luật chọn (spec 5.1)

1. **Loại** model có câu trích bịa trên 5% hoặc p90 trên 20 s: bị loại là gemini-3.1-flash-lite (12.5%) và qwen3-30b
   (14.0%).
2. **Trong các model còn lại, model đúng nhất** là Sonnet 5.5 (0.95), hơn gemma (0.90) 5 điểm. Khoảng cách này lớn hơn
   mức 3 điểm, nên không xét tới luật "chọn model nhanh hơn".

Ghi chú khi dùng thật:

- Câu trích bịa của Sonnet (4.0%) gần ngưỡng 5%. Mình kiểm một ví dụ: model bỏ bớt một cụm ở giữa câu có thật mà không ghi
  "..." ("Wrote 120 Jest tests; coverage went from 30% to 78%", trong khi CV ghi "...Jest tests for the dashboard
  components; coverage..."). Đây là rút gọn câu chứ không phải bịa. Khi chạy thật, câu như vậy bị bỏ, nên agent phỏng vấn
  không bao giờ trích một câu không có trong CV.
- **Đề xuất:** dùng Sonnet 5.5 với suy nghĩ low, giữ gemma-4-31b làm phương án rẻ. Gemma kém Sonnet 5 điểm, nhưng chỉ tốn
  khoảng 1/50 chi phí. Người dùng chốt.

## Vòng 3 (số dùng để chọn)

Review tổng thể phát hiện `quote_in_cv` còn khớp *bên trong* một từ: "Java" khớp "JavaScript", "Go" khớp "Google". Lỗi
này làm tỉ lệ câu trích bịa trông thấp hơn thực tế. Bản sửa ở commit d760c8f:

- so khớp theo nguyên từ;
- mỗi đoạn của câu trích nối bằng "..." phải có ít nhất 2 từ.

Sau đó chạy lại toàn bộ thành vòng 3: `runs/2026-12-02-r3.json` và `runs/2026-12-02-r3-reasoning-low.json`, cùng code
d760c8f và cùng prompt.

| Model | Đúng (acc_all) | Câu trích bịa | Nhận nhầm có bằng chứng | p50 | p90 | Lỗi | Chi phí mỗi buổi |
|---|---|---|---|---|---|---|---|
| anthropic/claude-sonnet-5.5 (suy nghĩ low) | **0.93** | 4.1% | 0 | 4.2 s | 5.1 s | 0 | ~$0.0096 |
| google/gemma-4-31b-it | **0.93** | 4.1% | 0 | 2.0 s | 6.2 s | 0 | ~$0.0002 |
| anthropic/claude-haiku-5.5 | 0.83 | 1.0% | 0 | 3.2 s | 4.0 s | 0 | ~$0.0005 |
| google/gemini-3.1-flash-lite | 0.77 | 0.0% | 2 | 1.5 s | 1.9 s | 0 | ~$0.0006 |
| google/gemini-3.8-flash (suy nghĩ low) | 0.67 | 4.3% | 0 | 3.5 s | 4.5 s | 0 | ~$0.0017 |
| qwen/qwen3-30b-a3b-instruct-2507 | 0.63 | **16.3%** | 8 | 7.8 s | 8.8 s | 0 | ~$0.0002 |
| minimax/minimax-m3 | 0.47 | **9.2%** | 0 | 2.1 s | 3.0 s | 0 | ~$0.0006 |

**Số dao động giữa các vòng khá lớn.** Gemma đi từ 0.90 lên 0.93, Flash Lite từ 12.5% xuống 0.0% câu bịa. Một phần là do
cách chấm đổi giữa các vòng, phần còn lại là do model trả lời khác nhau giữa các lần chạy. Bộ thử 8 cặp chỉ đủ để tách
nhóm model tốt khỏi nhóm kém, không đủ để phân định hai model chênh nhau vài điểm.

Áp luật chọn (spec 5.1):

1. Loại qwen3-30b (16.3%) và minimax-m3 (9.2%) vì câu trích bịa trên 5%.
2. Sonnet và gemma bằng điểm nhau (0.93). Chênh dưới 3 điểm thì luật chọn model nhanh hơn: Sonnet có p90 5.1 s, gemma
   6.2 s. Nhưng cả hai đều chạy ngầm và đều dưới ngưỡng 15 s, nên khoảng chênh 1 s này không ảnh hưởng tới buổi phỏng
   vấn.
3. Gemma rẻ hơn khoảng 50 lần, đã được dùng cho agent phỏng vấn, và không cần bật chế độ suy nghĩ.

**Người dùng chốt gemma-4-31b-it (02/12).** Cấu hình `[agents.cv_analysis]` trong `configs/llm.toml`: tắt suy nghĩ,
`max_tokens = 1200`, `timeout_s = 12` (p90 6.2 s cộng 5 s). Sonnet 5.5 (suy nghĩ low) là phương án dự phòng nếu sau này
cần chính xác hơn.
