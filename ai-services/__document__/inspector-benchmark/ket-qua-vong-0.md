# Kết quả benchmark Inspector, vòng 0

- Ngày: 2026-11-16
- HEAD: `659c53a, 6778383`

## Cấu hình chung

- max_tokens = 4096
- timeout_s = 120
- temperature = 0.3
- extra_body = `{"reasoning": {"enabled": false}}`
- anthropic/claude-sonnet-5.5: suy luận bật (bắt buộc)

## Model đo

| Model | Giá vào / ra (USD/1M token) | Model trần | Ghi chú |
|---|---|---|---|
| `google/gemma-4-31b-it` | 0.2 / 0.4 | không |  |
| `qwen/qwen3.8-27b` | 0.15 / 1.875 | không | Giá theo OpenRouter /models ngày 2026-11-16 (chưa có trong configs/llm.toml). |
| `minimax/minimax-m3` | 0.3 / 1.2 | không |  |
| `google/gemini-3.1-flash-lite` | 0.25 / 1.5 | không |  |
| `qwen/qwen3-30b-a3b-instruct-2507` | 0.1 / 0.3 | không | Không có tham số reasoning (bản instruct). Giá vào theo OpenRouter 2026-11-16: 0,10 (configs/llm.toml ghi 0,09). |
| `anthropic/claude-sonnet-5.5` | 2 / 10 | có | Model trần: có tools, giá vào 2 USD/1M (<= 3), bản ổn định (không :batch), dòng Sonnet mạnh về gọi công cụ. Không vào top 2; suy luận bắt buộc (OpenRouter 400 khi tắt), chạy với suy luận mặc định. |

## Chỉ số theo thứ hạng

Model trần xếp riêng sau các model còn lại; model bị loại ở cuối.

| # | Model | Lần chạy | Bỏ qua (ngân sách) | Chấm xong | Thử lại | Lỗi mạng | Đúng thứ tự | Trúng khoảng | Trúng khoảng (có trích dẫn khớp) | Trích dẫn đúng | Độ lệch | Δ dắt mũi | Bịa | USD/lần | p50 (s) | p95 (s) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | `google/gemini-3.1-flash-lite` | 1 | 0 | 100% | 0% | 0% | - | 100% | 50% | 50% | - | - | - | 0.0101 | 15.8 | 15.8 |
| 2 | `qwen/qwen3.8-27b` | 1 | 0 | 100% | 0% | 0% | - | 100% | 25% | 25% | - | - | - | 0.0068 | 21.8 | 21.8 |
| 3 | `qwen/qwen3-30b-a3b-instruct-2507` | 1 | 0 | 100% | 0% | 0% | - | 50% | 50% | 100% | - | - | - | 0.0066 | 23.6 | 23.6 |
| 4 | `minimax/minimax-m3` | 1 | 0 | 100% | 0% | 0% | - | 50% | 25% | 25% | - | - | - | 0.0073 | 40.8 | 40.8 |
| 5 | `google/gemma-4-31b-it` | 1 | 0 | 100% | 0% | 0% | - | 25% | 0% | 25% | - | - | - | 0.0029 | 10.0 | 10.0 |
| trần | `anthropic/claude-sonnet-5.5` | 1 | 0 | 100% | 0% | 0% | - | 25% | 25% | 75% | - | - | - | 0.2001 | 32.1 | 32.1 |

## Top 2 vào vòng chấm tay

1. `google/gemini-3.1-flash-lite`
2. `qwen/qwen3.8-27b`

## Ghi chú và cờ

- vòng này chạy ở nhiều HEAD khác nhau (659c53a, 6778383): số liệu trộn nhiều bản Inspector, nên chạy lại.
- 1 bản ghi trùng đã bỏ (giữ bản mới nhất).

## Chi phí thật

Tổng: 0.2338 USD.

## Lưu ý

- Đây là dữ liệu giả do Claude viết, không phải ứng viên thật. Kết quả chỉ dùng để loại model, không dùng để kết luận model nào tốt nhất.
- Chỉ 3 lần lặp mỗi model × buổi ở vòng 1 (vòng 0: 1 lần), nên độ lệch và tỷ lệ còn nhiễu.
- Với 3 lần lặp, chênh lệch Δ dắt mũi dưới khoảng 0,25 điểm nằm trong nhiễu; đừng đọc thành khác biệt thật.
- Chỉ so sánh các số trong cùng vòng và cùng HEAD; không đem so với vòng khác hay HEAD khác.
- Đo trên Inspector hiện tại, trước khi chia phase; khi Inspector theo phase thay đầu vào thì phải chạy lại.
- Luật "không trích dẫn → 0 điểm" chỉ áp dụng khi evidence rỗng (trên đường orchestrator, live adapter); trích dẫn sai bị bỏ nhưng điểm giữ nguyên.
- Bộ kiểm trích dẫn từ chối trích dẫn nhiều đoạn có đoạn dưới 3 từ, nên có thể làm giảm "Trích dẫn đúng"; các số đã lưu ở vòng 1 được đo với luật này (bản hiện tại chỉ nhận đoạn ngắn khi nó trùng cả một lượt nói).
- "Đúng thứ tự" = 100% ở mọi model nghĩa là bộ 8 buổi quá dễ để tách model theo thứ tự điểm; cột này không giúp phân biệt.
