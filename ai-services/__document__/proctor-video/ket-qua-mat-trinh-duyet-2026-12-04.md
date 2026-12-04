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
