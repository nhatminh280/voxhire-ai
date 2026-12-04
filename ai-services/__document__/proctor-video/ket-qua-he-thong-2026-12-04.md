# Bộ dữ liệu OEP và metric phát hiện gian lận của cả hệ thống (04/12/2026)

- **Công cụ:** `ai-services/evaluation/proctor_video/dataset_stats.py` (thống kê) và `system_eval.py` (metric).
- **Số liệu đầy đủ:** `runs/2026-12-04-oep-stats.json`, `runs/2026-12-04-system-eval.json`.
- **Cách chạy:** chỉ đếm, không lưu frame. Đặc trưng được trích lại ngày 04/12 vào `~/datasets/oep-cache`, nằm ngoài repo.

## 1. Bộ dữ liệu

**Nguồn:** OEP, Michigan State University. Bài báo: Y. Atoum, L. Chen, A. X. Liu, S. D. H. Hsu, X. Liu, *Automated Online Exam Proctoring*, IEEE Transactions on Multimedia 19(7), 2017. Trang dự án: http://cvlab.cse.msu.edu/project-OEP.html.

**Chọn và gán nhãn người tham gia:**
- 24 sinh viên MSU.
- 15 **diễn viên** được dặn tự gian lận, không ai chỉ cách làm.
- 9 **sinh viên thi thật**; giám thị chủ động tạo tình huống gian lận (nói chuyện, đi tới gần, đưa sách).
- Mỗi lần gian lận được gán nhãn giờ bắt đầu, giờ kết thúc và loại (`gt.txt`).
- Chỉ dùng video webcam (`*1.avi`); bỏ camera đeo trên kính và âm thanh.
- **Dùng để đo, không dùng để huấn luyện.**

| | Tổng | Diễn viên | Sinh viên thật |
|---|---|---|---|
| Video webcam | 24 | 15 | 9 |
| Thời lượng | 419,0 phút | 237,2 phút | 181,8 phút |
| Định dạng | 640×480, 25 fps | | |
| Frame gốc | **628.476** | 355.833 | 272.643 |
| Frame gốc trong lúc gian lận | **168.075** (26,7%) | 89.975 | 78.100 |
| Frame phân tích (4 frame/giây, đúng tần số chạy thật) | **100.563** | 56.938 | 43.625 |
| Frame phân tích trong lúc gian lận | **27.363** (27,2%) | 14.670 | 12.693 |
| Frame phân tích đo được tư thế đầu | 86.844 (86,4%) | 52.135 | 34.709 |
| Frame phân tích có ≥ 2 khuôn mặt (BlazeFace, điểm ≥ 0,5) | 21.147 (21,0%) | 13.039 | 8.108 |
| Lần gian lận có nhãn | **564** | 301 | 263 |
| Thời gian gian lận (đã gộp chồng lấn) | 112,0 phút | 60,0 phút | 52,1 phút |
| Thời gian không gian lận (ngoài mọi nhãn ± 2 s) | 280,1 phút | 161,4 phút | 118,7 phút |

**Theo loại.** README của bộ dữ liệu chỉ ghi mã số, không ghi tên loại. Tên loại cần tra trong bài báo.

| Loại | Số lần | Thời gian | Diễn viên / sinh viên thật |
|---|---|---|---|
| 1 | 192 | 24,0 phút | 123 / 69 |
| 2 | 285 | 60,8 phút | 92 / 193 |
| 3 | 52 | 25,6 phút | 52 / 0 |
| 5 | 15 | 1,8 phút | 15 / 0 |
| 6 | 20 | 7,5 phút | 19 / 1 |

## 2. Metric

**Theo khoảng gian lận** (cách HR nhìn thấy). Một mốc được tính là "trúng" khi nó chồng lên một khoảng có nhãn, cho lệch ± 2 s.
- **Recall:** số khoảng có ít nhất một mốc trúng, chia cho tổng số khoảng.
- **Precision:** số mốc trúng, chia cho tổng số mốc.
- **Báo nhầm / 10 phút:** mốc chỉ nằm trong thời gian không gian lận, tính trên 10 phút.

**Theo frame** (4 frame/giây). Frame "bị gắn cờ" là frame có mốc phủ lên; frame "gian lận" là frame nằm trong khoảng có nhãn. Tính precision, recall, F1 trên toàn bộ 100.563 frame.

**Các bộ phát hiện:**
- `browser_gaze`: nhìn ra ngoài trên trình duyệt (12°/22°, 4 s, mắt 0,25).
- `browser_faces`: ≥ 2 khuôn mặt trong 2 s.
- `server_*`: luật server mặc định (`VideoRules`).
- `system`: tất cả cộng lại. Mốc server trùng mốc trình duyệt cùng loại bị bỏ, như backend đang làm.
- Luật chạy theo pha OA: cúi xuống lâu không được tính.

| Bộ phát hiện | Precision | Recall | F1 | Số mốc | Báo nhầm / 10 phút | Frame P | Frame R | Frame F1 |
|---|---|---|---|---|---|---|---|---|
| browser_gaze | 0,655 | 0,603 | 0,628 | 313 | 3,86 | 0,332 | 0,430 | 0,374 |
| browser_faces | 0,480 | 0,266 | 0,342 | 179 | 3,32 | 0,156 | 0,103 | 0,124 |
| server_gaze | 0,500 | 0,016 | 0,031 | 16 | 0,29 | 0,323 | 0,010 | 0,020 |
| server_faces | 0,595 | 0,053 | 0,098 | 37 | 0,54 | 0,355 | 0,021 | 0,039 |
| server_phone | 0,322 | 0,046 | 0,081 | 59 | 1,43 | 0,318 | 0,015 | 0,029 |
| **system** | **0,562** | **0,722** | **0,632** | 552 | 8,64 | 0,279 | 0,489 | 0,356 |
| system, diễn viên | 0,580 | 0,728 | 0,645 | 319 | 8,30 | 0,287 | 0,511 | 0,368 |
| system, sinh viên thật | 0,536 | 0,715 | 0,613 | 233 | 9,10 | 0,269 | 0,465 | 0,341 |

**So với ngẫu nhiên.** Cả hệ thống trúng 407/564 khoảng. Dời ngẫu nhiên các mốc 200 lần thì trung vị chỉ trúng 313, p = 0,005.

**Recall theo loại (24 người)**

| Bộ phát hiện | Loại 1 | Loại 2 | Loại 3 | Loại 5 | Loại 6 |
|---|---|---|---|---|---|
| browser_gaze | 82% | 50% | 29% | 40% | 85% |
| browser_faces | 40% | 25% | 0% | 7% | 5% |
| server_gaze | 0% | 3% | 0% | 0% | 5% |
| server_faces | 8% | 5% | 0% | 0% | 0% |
| server_phone | 4% | 4% | 0% | **53%** | 0% |
| **system** | **90%** | **67%** | **29%** | **80%** | **85%** |

## 3. Đọc đúng các số

- **Phần lớn số lần bắt được đến từ trình duyệt.** Luật server được đặt rất chặt (tư thế chuẩn 60 s, ngưỡng mắt 0,4, nhiều người ≥ 5 s, điện thoại 3/3). Recall của server thấp nhưng nó bắt thêm những gì trình duyệt không thấy: loại 5 là điện thoại, server bắt 53%.
- **Loại 3 (29%) thấp ở mọi bộ.** Nhiều khả năng loại này không thể hiện bằng hình ảnh (ví dụ nói chuyện, nghe), nên bộ phát hiện hình ảnh khó bắt. Cần tên loại từ bài báo để kết luận.
- **Báo nhầm của cả hệ thống là 8,6 lần / 10 phút**, tức khoảng 26 mốc nhầm trong buổi 30 phút. Phần lớn đến từ nhìn ra ngoài (3,9) và nhiều khuôn mặt trên trình duyệt (3,3). Vì vậy mức rủi ro chỉ để cảnh báo, và HR phải duyệt từng mốc.
- **Metric theo frame thấp hơn metric theo khoảng.** Lý do: mốc bắt đầu sau một thời gian chờ (2–5 s), và độ dài mốc không trùng với độ dài nhãn.

## 4. Lưu ý

- **`browser_faces` là bản mô phỏng.** Bộ đo dùng BlazeFace của server để đếm mặt; trình duyệt thật dùng FaceLandmarker có bám theo khuôn mặt. 21% frame có ≥ 2 mặt theo BlazeFace, nên số báo nhầm này có thể cao hơn thực tế.
- **Ngưỡng `browser_gaze` được chọn trên chính 24 người này.** Số kiểm chéo trên người chưa thấy là: precision 0,643, recall 0,571, F1 0,605 (`ket-qua-mat-trinh-duyet-2026-12-04.md`). Các ngưỡng server mặc định có phần được chỉnh trên 5 người của bộ này.
- **Chưa đo các mốc của trình duyệt mà video không thấy được:** chuyển tab, màn hình thứ 2, dán code, phím tắt.
- **OEP là bài thi**, không phải phỏng vấn. Chưa có dữ liệu VoxHire thật.
