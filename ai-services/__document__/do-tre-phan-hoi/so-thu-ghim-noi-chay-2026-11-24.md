# So thử: gemma để OpenRouter tự chọn nơi chạy vs ghim Friendli/CoreWeave (24/11, ~00:45 giờ VN)

`evaluation/provider_check` (commit de04b4f), 30 lượt interview đã ghi (ưu tiên buổi người thật), mỗi lượt 2 lần × 2 cách,
xen kẽ mặc định → ghim. Mỗi lượt = 1 lần soạn câu + 1 lần Guard (cùng cách định tuyến). 120 lần soạn, 0 lỗi, 0,051 USD.
Số giây tính từ lúc gửi yêu cầu (gồm kết nối). Lần 2 gửi lại đúng câu lệnh nên có thể trúng bộ nhớ đệm của nhà cung cấp
(ghim luôn về Friendli nên dễ trúng hơn): số "lần 1" là so công bằng nhất.

| | Mặc định | Ghim |
|---|---|---|
| Nơi chạy lần soạn | Friendli 27, NextBit 20, CoreWeave 8, Venice 3, DeepInfra 2 | Friendli 60 |
| Chữ đầu tiên, trung vị (lần 1 / cả hai) | 0,82 / 0,76 s | 0,64 / 0,63 s |
| Soạn câu, trung vị (lần 1) | 1,12 s | 0,95 s |
| Guard, trung vị | 0,65 s | 0,61 s |
| Soạn + Guard, trung vị (lần 1 / cả hai) | 1,87 / 1,89 s | 1,61 / 1,57 s |
| Soạn + Guard, p90 / lâu nhất (cả hai) | 2,79 / 3,42 s | 2,82 / 4,06 s |
| Lỗi / hết giờ | 0 / 0 | 0 / 0 |
| Guard chặn | 4/60 | 4/60 |
| Nước đi giống log gốc | 48/60 | 50/60 |
| Hai cách cùng nước đi (cùng lượt, cùng lần) | 49/60 | |

Kết luận (mẫu nhỏ, một buổi tối): ghim nhanh hơn **~0,3 s ở trung vị mỗi lượt**, chất lượng như nhau (cùng tỉ lệ Guard chặn,
nước đi khớp log như nhau). Đuôi chậm (p90, lâu nhất) không tốt hơn trong mẫu này: Friendli cũng có vài lần chậm; không lần nào
kẹt (tỉ lệ kẹt lịch sử ~1%, 120 lần gọi chưa đủ để thấy). Phần đổi nơi chạy khi kẹt (commit c6e0e88, a948bf8) mới là phần nhắm
vào các lần 8–12 s; cần buổi thật để thấy.
