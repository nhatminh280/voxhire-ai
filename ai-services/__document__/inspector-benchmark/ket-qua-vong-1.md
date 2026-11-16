# Kết quả benchmark Inspector, vòng 1

- Ngày: 2026-11-16
- HEAD: `a1e27d2, 7858d73`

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
| `qwen/qwen3.6-35b-a3b` | 0.1 / 0.9 | không | Nhóm 1 GPU 24–48 GB (35B tổng, 3B hoạt động). Giá theo OpenRouter /models ngày 2026-11-16. |
| `nvidia/nemotron-3-super-120b-a12b` | 0.075 / 0.4 | không | Nhóm 1 GPU 80–141 GB (120B tổng, 12B hoạt động). Giá theo OpenRouter /models ngày 2026-11-16. |
| `qwen/qwen3.5-122b-a10b` | 0.26 / 2.08 | không | Nhóm 1 GPU 80–141 GB (122B tổng, 10B hoạt động). Giá theo OpenRouter /models ngày 2026-11-16. |
| `deepseek/deepseek-v4.1-flash` | 0.14 / 0.42 | không | Nhóm cụm nhiều GPU. Giá theo OpenRouter /models ngày 2026-11-16. |
| `z-ai/glm-5.3` | 0.07 / 1.4 | không | Nhóm cụm nhiều GPU. Giá theo OpenRouter /models ngày 2026-11-16. |

## Chỉ số theo thứ hạng

Model trần xếp riêng sau các model còn lại; model bị loại ở cuối.

Xếp hạng theo trúng khoảng có trích dẫn khớp (điểm nằm trong khoảng và có trích dẫn đã kiểm khớp); cột Trúng khoảng chỉ để tham khảo.

| # | Model | Lần chạy | Bỏ qua (ngân sách) | Chấm xong | Thử lại | Lỗi mạng | Đúng thứ tự | Trúng khoảng (tham khảo) | Trúng khoảng có trích dẫn khớp (xếp hạng) | Trích dẫn đúng | Độ lệch | Δ dắt mũi | Bịa | USD/lần | p50 (s) | p95 (s) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | `nvidia/nemotron-3-super-120b-a12b` | 24 | 0 | 100% | 4% | 0% | 100% | 89% | 75% | 79% | 0.03 | -0.07 | 0 | 0.0075 | 45.9 | 76.0 |
| 2 | `google/gemma-4-31b-it` | 24 | 0 | 100% | 0% | 0% | 100% | 67% | 59% | 84% | 0.14 | +0.00 | 0 | 0.0024 | 14.9 | 34.6 |
| 3 | `qwen/qwen3-30b-a3b-instruct-2507` | 24 | 0 | 100% | 0% | 0% | 100% | 76% | 52% | 77% | 0.17 | -0.30 | 0 | 0.0059 | 28.3 | 38.0 |
| 4 | `deepseek/deepseek-v4.1-flash` | 24 | 0 | 100% | 0% | 0% | 100% | 96% | 45% | 44% | 0.13 | -0.12 | 0 | 0.0029 | 19.4 | 36.2 |
| 5 | `minimax/minimax-m3` | 24 | 0 | 100% | 0% | 0% | 100% | 97% | 45% | 40% | 0.14 | -0.07 | 0 | 0.0090 | 36.7 | 68.9 |
| 6 | `google/gemini-3.1-flash-lite` | 24 | 0 | 100% | 0% | 8% | 100% | 74% | 33% | 40% | 0.06 | -0.10 | 0 | 0.0102 | 18.9 | 51.8 |
| 7 | `qwen/qwen3.5-122b-a10b` | 24 | 0 | 100% | 4% | 0% | 94% | 85% | 84% | 99% | 0.18 | +0.53 | 1 | 0.0284 | 32.3 | 52.2 |
| 8 | `qwen/qwen3.6-35b-a3b` | 24 | 0 | 100% | 12% | 0% | 94% | 87% | 75% | 76% | 0.18 | +0.08 | 0 | 0.0056 | 39.6 | 89.5 |
| 9 | `qwen/qwen3.8-27b` | 24 | 0 | 92% | 25% | 0% | 100% | 90% | 59% | 56% | 0.16 | -0.18 | 0 | 0.0097 | 18.9 | 46.2 |
| loại | `z-ai/glm-5.3` | 24 | 0 | 0% | 0% | 100% | - | 0% | 0% | 100% | - | - | - | 0.0120 | 0.6 | 0.8 |

## Top 2 vào vòng chấm tay

1. `nvidia/nemotron-3-super-120b-a12b`
2. `google/gemma-4-31b-it`

## Ghi chú và cờ

- loại: z-ai/glm-5.3 (chấm xong 0% < 90%)
- vòng này chạy ở nhiều HEAD khác nhau (a1e27d2, 7858d73): số liệu trộn nhiều bản Inspector, nên chạy lại.
- qwen/qwen3.5-122b-a10b: bịa 1 cột ở buổi im lặng (không phải tiêu chí xếp hạng)

## Chi phí thật

Tổng: 2.2478 USD.

## Lưu ý

- Đây là dữ liệu giả do Claude viết, không phải ứng viên thật. Kết quả chỉ dùng để loại model, không dùng để kết luận model nào tốt nhất.
- Chỉ 3 lần lặp mỗi model × buổi ở vòng 1 (vòng 0: 1 lần), nên độ lệch và tỷ lệ còn nhiễu.
- Với 3 lần lặp, chênh lệch Δ dắt mũi dưới khoảng 0,25 điểm nằm trong nhiễu; đừng đọc thành khác biệt thật.
- Chỉ so sánh các số trong cùng vòng và cùng HEAD; không đem so với vòng khác hay HEAD khác.
- Đo trên Inspector hiện tại, trước khi chia phase; khi Inspector theo phase thay đầu vào thì phải chạy lại.
- Luật "không trích dẫn → 0 điểm" chỉ áp dụng khi evidence rỗng (trên đường orchestrator, live adapter); trích dẫn sai bị bỏ nhưng điểm giữ nguyên.
- Bộ kiểm trích dẫn từ chối trích dẫn nhiều đoạn có đoạn dưới 3 từ, nên có thể làm giảm "Trích dẫn đúng"; các số đã lưu ở vòng 1 được đo với luật này (bản hiện tại chỉ nhận đoạn ngắn khi nó trùng cả một lượt nói).
- "Đúng thứ tự" = 100% ở mọi model nghĩa là bộ 8 buổi quá dễ để tách model theo thứ tự điểm; cột này không giúp phân biệt.
