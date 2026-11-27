# Kết quả benchmark Inspector, vòng 1

- Ngày: 2026-11-16
- HEAD: `826cc36`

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
| 1 | `minimax/minimax-m3` | 24 | 0 | 100% | 4% | 0% | 100% | 97% | 49% | 43% | 0.15 | -0.13 | 0 | 0.0085 | 34.6 | 74.2 |
| 2 | `qwen/qwen3.8-27b` | 24 | 0 | 100% | 12% | 0% | 100% | 88% | 69% | 64% | 0.13 | -0.05 | 0 | 0.0072 | 20.4 | 68.8 |
| 3 | `qwen/qwen3-30b-a3b-instruct-2507` | 24 | 0 | 100% | 0% | 0% | 100% | 79% | 60% | 79% | 0.07 | -0.40 | 1 | 0.0061 | 26.0 | 35.9 |
| 4 | `google/gemini-3.1-flash-lite` | 24 | 0 | 100% | 0% | 0% | 100% | 79% | 49% | 54% | 0.11 | +0.10 | 0 | 0.0085 | 14.6 | 22.9 |
| 5 | `google/gemma-4-31b-it` | 24 | 0 | 100% | 0% | 0% | 100% | 64% | 49% | 70% | 0.05 | +0.00 | 0 | 0.0025 | 15.8 | 27.3 |
| trần | `anthropic/claude-sonnet-5.5` | 24 | 0 | 100% | 0% | 0% | 100% | 85% | 63% | 70% | 0.07 | -0.12 | 0 | 0.1223 | 22.4 | 26.2 |

## Top 2 vào vòng chấm tay

1. `minimax/minimax-m3`
2. `qwen/qwen3.8-27b`

## Ghi chú và cờ

- HEAD hiện tại 05d57c2 khác HEAD lúc đo 826cc36.
- qwen/qwen3-30b-a3b-instruct-2507: bịa 1 cột ở buổi im lặng (không phải tiêu chí xếp hạng)

## Chi phí thật

Tổng: 3.7200 USD.

## Lưu ý

- Đây là dữ liệu giả do Claude viết, không phải ứng viên thật. Kết quả chỉ dùng để loại model, không dùng để kết luận model nào tốt nhất.
- Chỉ 3 lần lặp mỗi model × buổi ở vòng 1 (vòng 0: 1 lần), nên độ lệch và tỷ lệ còn nhiễu.
- Với 3 lần lặp, chênh lệch Δ dắt mũi dưới khoảng 0,25 điểm nằm trong nhiễu; đừng đọc thành khác biệt thật.
- Chỉ so sánh các số trong cùng vòng và cùng HEAD; không đem so với vòng khác hay HEAD khác.
- Đo trên Inspector hiện tại, trước khi chia phase; khi Inspector theo phase thay đầu vào thì phải chạy lại.
- Luật "không trích dẫn → 0 điểm" chỉ áp dụng khi evidence rỗng (trên đường orchestrator, live adapter); trích dẫn sai bị bỏ nhưng điểm giữ nguyên.
- Bộ kiểm trích dẫn từ chối trích dẫn nhiều đoạn có đoạn dưới 3 từ, nên có thể làm giảm "Trích dẫn đúng"; các số đã lưu ở vòng 1 được đo với luật này (bản hiện tại chỉ nhận đoạn ngắn khi nó trùng cả một lượt nói).
- "Đúng thứ tự" = 100% ở mọi model nghĩa là bộ 8 buổi quá dễ để tách model theo thứ tự điểm; cột này không giúp phân biệt.
