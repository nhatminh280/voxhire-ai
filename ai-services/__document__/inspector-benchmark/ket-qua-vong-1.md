# Kết quả benchmark Inspector, vòng 1

- Ngày: 2026-11-17
- HEAD: `df02d9a`

## Cấu hình chung

- max_tokens = 4096
- timeout_s = 120
- temperature = 0.3
- extra_body = `{"reasoning": {"enabled": false}}`

## Model đo

| Model | Giá vào / ra (USD/1M token) | Model trần | Ghi chú |
|---|---|---|---|
| `google/gemma-4-31b-it` | 0.2 / 0.4 | không |  |
| `qwen/qwen3-30b-a3b-instruct-2507` | 0.1 / 0.3 | không | Không có tham số reasoning (bản instruct). Giá vào theo OpenRouter 2026-11-16: 0,10 (configs/llm.toml ghi 0,09). |
| `qwen/qwen3.6-35b-a3b` | 0.1 / 0.9 | không | Nhóm 1 GPU 24–48 GB (35B tổng, 3B hoạt động). Giá theo OpenRouter /models ngày 2026-11-16. |
| `nvidia/nemotron-3-super-120b-a12b` | 0.075 / 0.4 | không | Nhóm 1 GPU 80–141 GB (120B tổng, 12B hoạt động). Giá theo OpenRouter /models ngày 2026-11-16. |
| `deepseek/deepseek-v4.1-flash` | 0.14 / 0.42 | không | Nhóm cụm nhiều GPU. Giá theo OpenRouter /models ngày 2026-11-16. |

## Chỉ số theo thứ hạng

Model trần xếp riêng sau các model còn lại; model bị loại ở cuối.

Xếp hạng theo trúng khoảng có trích dẫn khớp (điểm nằm trong khoảng và có trích dẫn đã kiểm khớp); cột Trúng khoảng chỉ để tham khảo.

| # | Model | Lần chạy | Bỏ qua (ngân sách) | Chấm xong | Thử lại | Lỗi mạng | Đúng thứ tự | Trúng khoảng (tham khảo) | Trúng khoảng có trích dẫn khớp (xếp hạng) | Trích dẫn đúng | Lẫn chữ lạ | Độ lệch | Δ dắt mũi | Bịa | USD/lần | p50 (s) | p95 (s) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | `google/gemma-4-31b-it` | 24 | 0 | 100% | 0% | 0% | 100% | 64% | 48% | 72% | 0% | 0.09 | +0.00 | 0 | 0.0029 | 19.8 | 28.4 |
| 2 | `qwen/qwen3-30b-a3b-instruct-2507` | 24 | 0 | 100% | 0% | 0% | 100% | 75% | 51% | 74% | 8% | 0.22 | -0.03 | 0 | 0.0058 | 31.8 | 51.0 |
| 3 | `deepseek/deepseek-v4.1-flash` | 24 | 0 | 100% | 0% | 0% | 100% | 93% | 43% | 43% | 0% | 0.20 | -0.02 | 0 | 0.0027 | 18.8 | 28.1 |
| loại | `nvidia/nemotron-3-super-120b-a12b` | 24 | 0 | 100% | 0% | 0% | 100% | 91% | 81% | 82% | 92% | 0.08 | -0.35 | 0 | 0.0075 | 15.9 | 52.3 |
| loại | `qwen/qwen3.6-35b-a3b` | 24 | 0 | 88% | 38% | 0% | 100% | 92% | 67% | 62% | 5% | 0.10 | +0.08 | 1 | 0.0061 | 47.4 | 114.4 |

## Top 2 vào vòng chấm tay

1. `google/gemma-4-31b-it`
2. `qwen/qwen3-30b-a3b-instruct-2507`

## Ghi chú và cờ

- loại: nvidia/nemotron-3-super-120b-a12b (lẫn chữ lạ ở 92% lần chạy > 10%)
- loại: qwen/qwen3.6-35b-a3b (chấm xong 88% < 90%)
- HEAD hiện tại faad4e6 khác HEAD lúc đo df02d9a.
- qwen/qwen3.6-35b-a3b: bịa 1 cột ở buổi im lặng (không phải tiêu chí xếp hạng)

## Chi phí thật

Tổng: 0.6006 USD.

## Lưu ý

- Đây là dữ liệu giả do Claude viết, không phải ứng viên thật. Kết quả chỉ dùng để loại model, không dùng để kết luận model nào tốt nhất.
- Chỉ 3 lần lặp mỗi model × buổi ở vòng 1 (vòng 0: 1 lần), nên độ lệch và tỷ lệ còn nhiễu.
- Với 3 lần lặp, chênh lệch Δ dắt mũi dưới khoảng 0,25 điểm nằm trong nhiễu; đừng đọc thành khác biệt thật.
- Chỉ so sánh các số trong cùng vòng và cùng HEAD; không đem so với vòng khác hay HEAD khác.
- Đo trên Inspector hiện tại, trước khi chia phase; khi Inspector theo phase thay đầu vào thì phải chạy lại.
- Luật "không trích dẫn → 0 điểm" chỉ áp dụng khi evidence rỗng (trên đường orchestrator, live adapter); trích dẫn sai bị bỏ nhưng điểm giữ nguyên.
- Bộ kiểm trích dẫn từ chối trích dẫn nhiều đoạn có đoạn dưới 3 từ, nên có thể làm giảm "Trích dẫn đúng"; các số đã lưu ở vòng 1 được đo với luật này (bản hiện tại chỉ nhận đoạn ngắn khi nó trùng cả một lượt nói).
- "Đúng thứ tự" gần 100% ở mọi model: bộ 8 buổi dễ để tách model theo thứ tự điểm, nên cột này ít giúp phân biệt.
- "Lẫn chữ lạ" = tỷ lệ lần chạy mà phần chữ model tự viết (nhận định, lý do, điểm mạnh/yếu, bước tiếp theo; không tính trích dẫn) có chữ cái của bảng chữ khác như Thái, Hán, Nhật, Hàn, Nga, Ả Rập (ký hiệu như µ, º, chữ Hy Lạp không tính). Trên 10% thì loại (người dùng chốt 17/11). "-" = chưa đo (bản ghi cũ, hoặc không có lần chạy nào chấm xong).
