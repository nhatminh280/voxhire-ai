# Kết quả benchmark Inspector, vòng 1

- Ngày: 2026-11-16
- HEAD: `a1e27d2`

## Cấu hình chung

- max_tokens = 4096
- timeout_s = 120
- temperature = 0.3
- extra_body = `{"reasoning": {"enabled": false}}`

## Model đo

| Model | Giá vào / ra (USD/1M token) | Model trần | Ghi chú |
|---|---|---|---|
| `google/gemma-4-31b-it` | 0.2 / 0.4 | không |  |
| `qwen/qwen3.8-27b` | 0.15 / 1.875 | không | Giá theo OpenRouter /models ngày 2026-11-16 (chưa có trong configs/llm.toml). |
| `minimax/minimax-m3` | 0.3 / 1.2 | không |  |
| `google/gemini-3.1-flash-lite` | 0.25 / 1.5 | không |  |
| `qwen/qwen3-30b-a3b-instruct-2507` | 0.1 / 0.3 | không | Không có tham số reasoning (bản instruct). Giá vào theo OpenRouter 2026-11-16: 0,10 (configs/llm.toml ghi 0,09). |

## Chỉ số theo thứ hạng

Model trần xếp riêng sau các model còn lại; model bị loại ở cuối.

Xếp hạng theo trúng khoảng có trích dẫn khớp (điểm nằm trong khoảng và có trích dẫn đã kiểm khớp); cột Trúng khoảng chỉ để tham khảo.

| # | Model | Lần chạy | Bỏ qua (ngân sách) | Chấm xong | Thử lại | Lỗi mạng | Đúng thứ tự | Trúng khoảng (tham khảo) | Trúng khoảng có trích dẫn khớp (xếp hạng) | Trích dẫn đúng | Độ lệch | Δ dắt mũi | Bịa | USD/lần | p50 (s) | p95 (s) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | `google/gemma-4-31b-it` | 24 | 0 | 100% | 0% | 0% | 100% | 67% | 59% | 84% | 0.14 | +0.00 | 0 | 0.0024 | 14.9 | 34.6 |
| 2 | `qwen/qwen3-30b-a3b-instruct-2507` | 24 | 0 | 100% | 0% | 0% | 100% | 76% | 52% | 77% | 0.17 | -0.30 | 0 | 0.0059 | 28.3 | 38.0 |
| 3 | `minimax/minimax-m3` | 24 | 0 | 100% | 0% | 0% | 100% | 97% | 45% | 40% | 0.14 | -0.07 | 0 | 0.0090 | 36.7 | 68.9 |
| 4 | `google/gemini-3.1-flash-lite` | 24 | 0 | 100% | 0% | 8% | 100% | 74% | 33% | 40% | 0.06 | -0.10 | 0 | 0.0102 | 18.9 | 51.8 |
| 5 | `qwen/qwen3.8-27b` | 24 | 0 | 92% | 25% | 0% | 100% | 90% | 59% | 56% | 0.16 | -0.18 | 0 | 0.0097 | 18.9 | 46.2 |

## Top 2 vào vòng chấm tay

1. `google/gemma-4-31b-it`
2. `qwen/qwen3-30b-a3b-instruct-2507`

## Ghi chú và cờ

- Không có.

## Chi phí thật

Tổng: 0.8933 USD.

## Lưu ý

- Đây là dữ liệu giả do Claude viết, không phải ứng viên thật. Kết quả chỉ dùng để loại model, không dùng để kết luận model nào tốt nhất.
- Chỉ 3 lần lặp mỗi model × buổi ở vòng 1 (vòng 0: 1 lần), nên độ lệch và tỷ lệ còn nhiễu.
- Với 3 lần lặp, chênh lệch Δ dắt mũi dưới khoảng 0,25 điểm nằm trong nhiễu; đừng đọc thành khác biệt thật.
- Chỉ so sánh các số trong cùng vòng và cùng HEAD; không đem so với vòng khác hay HEAD khác.
- Đo trên Inspector hiện tại, trước khi chia phase; khi Inspector theo phase thay đầu vào thì phải chạy lại.
- Luật "không trích dẫn → 0 điểm" chỉ áp dụng khi evidence rỗng (trên đường orchestrator, live adapter); trích dẫn sai bị bỏ nhưng điểm giữ nguyên.
- Bộ kiểm trích dẫn từ chối trích dẫn nhiều đoạn có đoạn dưới 3 từ, nên có thể làm giảm "Trích dẫn đúng"; các số đã lưu ở vòng 1 được đo với luật này (bản hiện tại chỉ nhận đoạn ngắn khi nó trùng cả một lượt nói).
- "Đúng thứ tự" = 100% ở mọi model nghĩa là bộ 8 buổi quá dễ để tách model theo thứ tự điểm; cột này không giúp phân biệt.
