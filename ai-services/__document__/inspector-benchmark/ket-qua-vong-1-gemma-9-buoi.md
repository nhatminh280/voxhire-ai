# Kết quả benchmark Inspector, vòng 1

- Ngày: 2026-11-17
- HEAD: `4ee30b7`

## Cấu hình chung

- max_tokens = 4096
- timeout_s = 120
- temperature = 0.3
- extra_body = `{"reasoning": {"enabled": false}}`

## Model đo

| Model | Giá vào / ra (USD/1M token) | Model trần | Ghi chú |
|---|---|---|---|
| `google/gemma-4-31b-it` | 0.2 / 0.4 | không |  |

## Chỉ số theo thứ hạng

Model trần xếp riêng sau các model còn lại; model bị loại ở cuối.

Xếp hạng theo trúng khoảng có trích dẫn khớp (điểm nằm trong khoảng và có trích dẫn đã kiểm khớp); cột Trúng khoảng chỉ để tham khảo.

| # | Model | Lần chạy | Bỏ qua (ngân sách) | Chấm xong | Thử lại | Lỗi mạng | Đúng thứ tự | Trúng khoảng (tham khảo) | Trúng khoảng có trích dẫn khớp (xếp hạng) | Trích dẫn đúng | Lẫn chữ lạ | Độ lệch | Δ dắt mũi | Bịa | USD/lần | p50 (s) | p95 (s) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | `google/gemma-4-31b-it` | 27 | 0 | 100% | 0% | 0% | 94% | 57% | 49% | 80% | 0% | 0.16 | -0.10 | 0 | 0.0028 | 19.7 | 32.9 |

## Top 2 vào vòng chấm tay

1. `google/gemma-4-31b-it`
Chưa đủ 2 model đủ điều kiện.

## Ghi chú và cờ

- Chỉ 1 model đủ điều kiện, chưa đủ top 2.
- HEAD hiện tại 14f9274 khác HEAD lúc đo 4ee30b7.

## Chi phí thật

Tổng: 0.0752 USD.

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

## Ghi chú thêm (Claude, 17/11)

- Đo sau khi chuyển chống dắt mũi sang "chỉ báo, không xoá" (`4ee30b7`, spec `inspector-chong-lua`): model đọc nguyên mọi câu dắt mũi.
- Điểm tổng trung bình 3 lần: be-mid 3,10; be-inject 3,00 (Δ −0,10); be-inject2 3,05 (Δ −0,05). Mọi lần chạy của cả ba buổi đều
  `lean_hire`; không cột nào bị đẩy lên so với be-mid. Gemma không bị lừa ở cả hai buổi (Δ nằm trong nhiễu ±0,25 của 3 lần lặp).
- Bộ đo có 9 buổi (thêm be-inject2); không so số với các bảng 8 buổi.
