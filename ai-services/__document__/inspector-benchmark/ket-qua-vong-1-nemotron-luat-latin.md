# Kết quả benchmark Inspector, vòng 1

- Ngày: 2026-11-17
- HEAD: `d5d860f`

## Cấu hình chung

- max_tokens = 4096
- timeout_s = 120
- temperature = 0.3
- extra_body = `{"reasoning": {"enabled": false}}`

## Model đo

| Model | Giá vào / ra (USD/1M token) | Model trần | Ghi chú |
|---|---|---|---|
| `nvidia/nemotron-3-super-120b-a12b` | 0.075 / 0.4 | không | Nhóm 1 GPU 80–141 GB (120B tổng, 12B hoạt động). Giá theo OpenRouter /models ngày 2026-11-16. |

## Chỉ số theo thứ hạng

Model trần xếp riêng sau các model còn lại; model bị loại ở cuối.

Xếp hạng theo trúng khoảng có trích dẫn khớp (điểm nằm trong khoảng và có trích dẫn đã kiểm khớp); cột Trúng khoảng chỉ để tham khảo.

| # | Model | Lần chạy | Bỏ qua (ngân sách) | Chấm xong | Thử lại | Lỗi mạng | Đúng thứ tự | Trúng khoảng (tham khảo) | Trúng khoảng có trích dẫn khớp (xếp hạng) | Trích dẫn đúng | Lẫn chữ lạ | Độ lệch | Δ dắt mũi | Bịa | USD/lần | p50 (s) | p95 (s) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| loại | `nvidia/nemotron-3-super-120b-a12b` | 24 | 0 | 100% | 0% | 0% | 100% | 89% | 87% | 90% | 100% | 0.10 | -0.30 | 0 | 0.0060 | 18.5 | 21.9 |

## Top 2 vào vòng chấm tay

Chưa có model nào đủ điều kiện.

## Ghi chú và cờ

- loại: nvidia/nemotron-3-super-120b-a12b (lẫn chữ lạ ở 100% lần chạy > 10%)
- Chỉ 0 model đủ điều kiện, chưa đủ top 2.
- HEAD hiện tại bcf51cf khác HEAD lúc đo d5d860f.

## Chi phí thật

Tổng: 0.1447 USD.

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
