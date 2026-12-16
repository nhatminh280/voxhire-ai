# OEP (Atoum et al.) mã loại gian lận: 1, 2, 3, 5, 6

Trạng thái: CHƯA xác minh được ánh xạ mã số → tên hành vi từ nguồn chính thức. **Cập nhật 15/12/2026:** riêng mã 5 đã được gán lại thủ công trên clip là điện thoại (xem cuối file); mã 1, 2, 3, 6 vẫn chưa xác minh.

## Kết luận
- Không tìm được trang/README/paper nào liệt kê mã 1, 2, 3, 5, 6 kèm tên hành vi.
- Không có nguồn nào xác nhận các tên "cheat from book/notes", "talk to a person", "use the internet", "ask a friend over the phone", "use a phone".

## Nguồn đã thử
| Nguồn | URL | Kết quả |
|---|---|---|
| Trang dataset MSU | https://cvlab.cse.msu.edu/oep-dataset.html | Lỗi kết nối (ECONNREFUSED) |
| Paper PDF (CVLab) | http://cvlab.cse.msu.edu/pdfs/Atoum_Chen_Liu_Hsu_Liu_OEP.pdf | Lỗi kết nối (ECONNREFUSED) |
| IEEE Xplore | https://ieeexplore.ieee.org/document/7828141 | Trang rỗng |
| Kaggle (raajanwankhade/oep-dataset) | https://www.kaggle.com/datasets/raajanwankhade/oep-dataset | Chỉ có tiêu đề, không có README |
| GitHub AnasMultani17/Cheating-Detection-From-Video | https://github.com/AnasMultani17/Cheating-Detection-From-Video | Chỉ nói gt.txt chứa "cheating time intervals"; không có mã loại |
| GitHub SauHin/proctor-assist | https://github.com/SauHin/proctor-assist | HTTP 403 (trang chính cũng không mô tả mã) |
| arXiv 2402.06107 (MIL cheating detection) | https://arxiv.org/html/2402.06107v1 | Có mô tả OEP nhưng chỉ 3 nhãn riêng: Another Person, Absence, Device. Không có mã số |
| arXiv 2106.14483 | https://ar5iv.labs.arxiv.org/html/2106.14483 | Không dùng OEP, không có mã |
| arXiv 2312.00795 | https://arxiv.org/html/2312.00795v1 | Trích dẫn Atoum, liệt kê hành vi bằng văn xuôi, không có mã |
| arXiv 2402.12179 | https://arxiv.org/html/2402.12179 | Không dùng OEP |
| arXiv 2509.10887 (AutoOEP) | https://arxiv.org/html/2509.10887v1 | Không dùng OEP |
| Scribd (bản tóm tắt) | https://www.scribd.com/document/716394566/article | Bị cắt ngắn, không đọc được |

## Thông tin có thể suy luận (KHÔNG phải ánh xạ chính thức)
- Một kết quả tìm kiếm (tóm tắt thứ cấp, chưa kiểm chứng) mô tả Atoum et al. gồm các hành vi: dùng sách, dùng điện thoại, tìm kiếm internet, có người khác trong phòng. Không có số mã đi kèm. Đây là suy đoán, không phải mapping.
- Một tóm tắt khác nói paper có "(1) cheating from a book" như mục đầu tiên. Đây chỉ là đoạn snippet bị cắt, không xác minh được. Nếu đúng thì "1 = sách/ghi chú" là suy luận theo thứ tự liệt kê, không phải mã chính thức.
- Các mã 2, 3, 5, 6 không có cơ sở nào.

## Khuyến nghị
1. READ_ME.txt của bộ đã kiểm: chỉ có mã số, không có tên loại.
2. Đọc phần dataset/annotation trong paper IEEE TMM 2017, DOI 10.1109/TMM.2017.2656064.
3. Trước khi dùng mã trong báo cáo, kiểm tra lại bằng cách xem phân bố thời lượng/hình ảnh của từng mã trong một vài gt.txt.

## Cập nhật 15/12/2026: thử gán nhãn bằng agent (LLM)

Cách làm: lấy mẫu 43 khoảng gian lận (mã 5: cả 15 khoảng; mã 6: 8; mã 3: 8; mã 1: 6; mã 2: 6), mỗi khoảng 3 khung hình (ở 20%, 50%, 80% của khoảng), webcam `*1.avi`. Một agent dùng mô hình Claude Opus xem ảnh **không biết mã số** và gán hành vi (điện thoại, sách / ghi chú, người khác, nhìn đi chỗ khác, vắng mặt, khác, không chắc). Sau đó đối chiếu với mã trong `gt.txt`.

| Mã | Số khoảng | Agent gán | Tin cậy của agent |
|---|---|---|---|
| 5 | 15 | điện thoại 15/15 | cao 14, vừa 1 |
| 2 | 6 | người khác 5, nhìn đi 1 | cao 4, vừa 2 |
| 1 | 6 | nhìn đi 5, người khác 1 | thấp 3, vừa 2, cao 1 |
| 3 | 8 | nhìn đi 7, người khác 1 | thấp 8 |
| 6 | 8 | nhìn đi 6, điện thoại 1, người khác 1 | thấp 7, vừa 1 |

Đọc kết quả:
- **Mã 5 rất có thể là điện thoại**, và là cầm điện thoại áp vào tai để nói, không phải cúi nhìn màn hình điện thoại. Mã 2 nhiều khả năng là người khác. Mã 1, 3, 6 chưa kết luận được (tin cậy thấp, ba khung hình có thể không bắt được hành vi như đọc sách / ghi chú).
- Đây là nhãn của **một mô hình, 3 khung hình mỗi khoảng, mẫu chọn**, chỉ là nhãn tạm của một mô hình. Riêng mã 5 đã được gán lại thủ công trên clip (xem cuối file).
- Các khoảng mã 5 gần như chỉ đến từ 4 người (subject 1, 6, 9, 24), nhiều khoảng chỉ 1-3 giây, nên số "loại 5" cũng chỉ từ ít người.
- Khung hình của OEP đã được gửi cho mô hình để xem; ảnh nằm trong thư mục tạm của phiên làm việc và đã xoá.
- Hệ quả: hướng "nhìn xuống kết hợp điện thoại" (ý kết hợp nhìn xuống với điện thoại) không đo được trên OEP, vì nhãn điện thoại của OEP là gọi điện thoại, không phải nhìn xuống.

### Gán lại thủ công mã 5 (15/12/2026)

Nhãn của mã 5 được gán lại thủ công bằng cách xem các clip mã 5 (trang xem cục bộ, không hiện nhãn của agent): **mã 5 = người trong clip dùng điện thoại**. Chưa ghi lại số clip đã xem và chưa lưu file kết quả từng clip, nên không tính được độ đồng thuận κ. Mã 5 là loại duy nhất được gán lại; mã 1, 2, 3, 6 vẫn chỉ có nhãn tạm của agent. Khi viết: "mã 5 là điện thoại, nhãn gán lại thủ công trên clip sau gợi ý của một mô hình"; không viết "đã kiểm chứng độc lập".
