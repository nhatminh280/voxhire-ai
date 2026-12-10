# Hướng mắt trên trình duyệt: đo trên OEP (04/12)

Câu hỏi: thêm kiểm tra hướng mắt vào luật "nhìn ra ngoài" của trình duyệt có bắt thêm gian lận mà không tăng báo nhầm không?

Công cụ `ai-services/evaluation/proctor_video/browser_eye.py`. Nó chạy lại luật trình duyệt (`baseline.detect_old`) và thêm kiểm tra mắt: `|eye - mốc| > ngưỡng`. Mốc mắt là trung bình 3 giây đầu, các đồng hồ khác giữ như trình duyệt (5 s để mở, 1 s để đóng). Hướng mắt là số đo của server (`features.eye_gaze`); `frontend/src/lib/eyeGaze.js` là bản chép sang JS, có test so khớp với Python.

Đặc trưng được trích lại từ 24 video OEP (cache `replay`, chỉ có số). Số liệu đầy đủ ở `runs/2026-12-04-browser-eye.json`. Dung sai 2 s; mức ngẫu nhiên tính bằng 200 lần dời ngẫu nhiên.

| Biến thể (tất cả 24 người) | Trúng / 564 | Mức ngẫu nhiên | Vượt ngẫu nhiên | p | Báo nhầm / 10 phút |
|---|---|---|---|---|---|
| Trình duyệt hiện tại | 99 | 93 | +6 | 0,29 | 2,25 |
| + mắt 0,4, mốc chỉ do mắt **được tính** | 155 | 126 | +29 | 0,03 | 2,78 |
| **+ mắt 0,4, mốc chỉ do mắt chỉ liệt kê** | 137 | 114 | **+23** | **0,04** | **2,32** |
| + mắt 0,5, chỉ liệt kê | 118 | 104 | +14 | 0,09 | 2,28 |
| + mắt 0,6, chỉ liệt kê | 115 | 99 | +16 | 0,08 | 2,21 |

Theo nhóm, với 0,4 chỉ liệt kê:
- Diễn viên: +17 so với ngẫu nhiên (p 0,01), hiện tại là +12.
- Sinh viên thật: +6 (p 0,27), hiện tại là −6.
- Không mất khoảng nào luật hiện tại đang bắt.

**Chọn (Claude): ngưỡng 0,4, mốc chỉ do mắt chỉ liệt kê (`reason: "eyes"`, không tính).**
- Số khoảng trúng vượt ngẫu nhiên tăng từ +6 lên +23.
- Báo nhầm tăng 0,07 / 10 phút.
- Phần bắt thêm chủ yếu đến từ việc mắt nối các lần quay đầu ngắn thành một đợt đủ 5 giây. Các đợt đó có khung quay đầu nên vẫn được tính.
- Mốc chỉ do mắt nằm ngoài khoảng gian lận: 0,46 / 10 phút. Mốc này chỉ để HR xem, không vào số đếm, không gây cảnh báo trực tiếp.

## Lưu ý trước khi tin các số
- Ngưỡng 0,4 được chỉnh trên 5 người OEP (phía server, 27/11). Ở đây có thử 4 ngưỡng trên cả 24 người, nên các số này có thiên lệch chọn lựa nhẹ.
- So "vượt ngẫu nhiên" giữa các biến thể không phải phép kiểm định hiệu số.
- Số đặc trưng lấy từ landmarker của server, chạy từng ảnh trên video đã ghi. Trình duyệt chạy chế độ video có bám theo. Bản JS giả định cùng công thức, chưa đo trên trình duyệt thật.
- Trình duyệt quyết định "chỉ do mắt" lúc mở mốc (5 s đầu của đợt). Bộ đo xét cả đợt.
- OEP là bài thi, chưa có bản ghi buổi thật của VoxHire.

## Hạ ngưỡng quay mặt và chuyển tab (người dùng chốt 04/12)

Quét ngưỡng trình duyệt trên cùng 24 video, mức ngẫu nhiên 100 lần dời:

| Ngưỡng (có kiểm mắt 0,4, mốc chỉ do mắt chỉ liệt kê) | Trúng / 564 | Vượt ngẫu nhiên | Báo nhầm / 10 phút |
|---|---|---|---|
| 28°/22°, 5 s (cũ) | 137 | +24 | 2,32 |
| 28°/22°, 3 s | 203 | +50 | 3,96 |
| **25°/18°, 3 s (chọn)** | **220** | **+61** | **4,14** |
| 20°/15°, 3 s | 235 | +58 | 4,89 |
| 20°/15°, 2 s | 272 | +66 | 6,60 |

Người dùng chọn 25°/18° trong 3 s (chế độ strict: 2 s): bắt được nhiều hơn rõ, báo nhầm tăng khoảng 1,8 lần. Báo nhầm ở đây là cận trên, vì landmarker của server mất mặt nhiều hơn landmarker có bám theo của trình duyệt. Thời gian chờ chuyển tab hạ từ 1,5 s xuống 0,5 s; OEP không có dữ liệu tab nên phần này chưa đo. Luật server (`VideoRules`) giữ nguyên, vì đã được kiểm chéo.

## Chọn ngưỡng bằng kiểm chéo (04/12, thay cho mức chọn tay ở trên)

Công cụ `browser_cv.py`, số liệu ở `runs/2026-12-04-browser-cv.json`.
- **Lưới thử:** quay ngang 10–32°, cúi/ngẩng 8–26°, thời gian 2–5 s, mắt không kiểm hoặc 0,2–0,6. Tổng cộng 1764 cấu hình.
- **Chia nhóm:** 4 nhóm chia theo người, mỗi nhóm có cả diễn viên và sinh viên thật.
- **Tiêu chí (người dùng chốt giới hạn):** số khoảng trúng **vượt mức ngẫu nhiên** nhiều nhất (50 lần dời), với điều kiện báo nhầm được tính ≤ 4 / 10 phút. Lần chạy đầu tối đa hoá số trúng thô nên chọn 12°/8°: 415 khoảng trúng nhưng 367 trong đó là ăn may. Vì vậy tiêu chí được đổi sang phần vượt ngẫu nhiên.
- **Cách đo:** mỗi nhóm được chọn ngưỡng trên 3 nhóm còn lại rồi đo trên chính nó.

| | Trúng / 564 | Vượt ngẫu nhiên (200 lần dời) | Báo nhầm / 10 phút | Mốc chỉ do mắt (liệt kê) / 10 phút |
|---|---|---|---|---|
| **Kiểm chéo: người chưa thấy** | 322 | **+75** | **3,96** | 3,07 |
| Cũ 28°/22°, 5 s | 99 | +6 | 2,25 | 0 |
| Chọn tay 25°/18°, 3 s, mắt 0,4 | 220 | +58,5 | 4,14 | 1,11 |
| **Chọn cuối trên 24 người: 12°/22°, 4 s, mắt 0,25** | 340 | +89 (trong mẫu) | 3,86 | 1,32 |

- **Số trung thực:** +75 và 3,96 / 10 phút là số đo trên người mà ngưỡng chưa từng thấy. Số +89 của cấu hình cuối là trong mẫu, nên lạc quan hơn.
- **Ngưỡng từng nhóm chọn dao động khá rộng:** quay ngang 12–25°, cúi/ngẩng 18–26°, thời gian 2–4 s. Điểm ổn định là **mắt kiểm ở mức thấp (0,2–0,25)**. Vì mặt cong khá phẳng, con số đúng từng độ không có ý nghĩa.
- **Chế độ strict:** 3 s, nhạy hơn mặc định (lựa chọn của Claude).
- **Chuyển tab 0,5 s:** vẫn là lựa chọn thiết kế, OEP không có dữ liệu chuyển tab.
- **Giới hạn của dữ liệu:** OEP là bài thi; trình duyệt thật bám mặt tốt hơn bản đo, nên báo nhầm thật có thể thấp hơn.

## Precision / recall / F1 (04/12)

Chỉ tính luật nhìn ra ngoài của trình duyệt, so với **mọi** khoảng gian lận có nhãn. Ở đây recall là cận dưới, vì điện thoại, nhiều người và chuyển tab do luật khác bắt. Định nghĩa:
- **Precision:** số mốc được tính có trúng một khoảng gian lận (dung sai ±2 s), chia cho tổng số mốc được tính.
- **Recall:** số khoảng gian lận có ít nhất một mốc trúng, chia cho tổng số khoảng gian lận.

| Cấu hình | Precision | Recall | F1 |
|---|---|---|---|
| Cũ 28°/22°, 5 s | 0,556 | 0,176 | 0,267 |
| Chọn tay 25°/18°, 3 s, mắt 0,4 | 0,566 | 0,390 | 0,462 |
| Kiểm chéo, ngưỡng của từng nhóm đo trên người chưa thấy | **0,643** | **0,571** | **0,605** |
| Chọn cuối 12°/22°, 4 s, mắt 0,25 (trong mẫu) | 0,655 | 0,603 | 0,628 |
