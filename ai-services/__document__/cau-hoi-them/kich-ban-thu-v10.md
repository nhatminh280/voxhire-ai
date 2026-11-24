# Kịch bản thử: câu hỏi thêm v10 + ghim nơi chạy + AI không nói đè

Buổi `screening` / `ai`, tiếng Việt, 6 câu hỏi chính, mỗi câu tối đa 1 câu hỏi thêm, khoảng 10 phút.
Bản chạy: v10 (câu hỏi thêm; = v9 không ghi trường focus), ghim nơi chạy gemma (Friendli, CoreWeave), R4c (AI giữ lời khi bạn nói tiếp).
Bạn đóng vai ứng viên trong tab Meet. Claude theo dõi log: độ trễ từng lượt, nơi chạy gemma, các lần giữ/cắt lời.

## Thử gì
1. **Câu hỏi thêm có tự nhiên không**: có hỏi vào đúng chi tiết bạn vừa nói không, có hỏi "dựa vào đâu / tiêu chí nào"
   về chi tiết vụn không, có chép chữ nghe sai không.
2. **AI trả lời có nhanh hơn trước không** (lần trước bạn thấy "đôi khi hơi chậm").
3. **AI không nói đè** khi bạn nghỉ giữa câu (đã đạt ở buổi trước, xem lại cho chắc).

## Cách đọc
- Câu trả lời chính: đọc gần đúng đoạn dưới (giống các buổi trước, để so được).
- **Câu hỏi thêm: trả lời tự nhiên theo ý bạn**, 1–3 câu, như đi phỏng vấn thật. Không cần đọc theo mẫu.
  Nếu không biết thì nói thật, ví dụ "Dạ phần đó em chưa làm ạ".
- **(nghỉ 3 giây)**: im hẳn, đếm thầm "một, hai, ba", rồi đọc tiếp.
- Sau mỗi câu hỏi thêm, nhớ (hoặc ghi nhanh) cảm nhận để điền bảng ở cuối.

## Các câu

### Câu 1: "Bạn giới thiệu ngắn về dự án backend gần nhất của bạn?"
> Dạ, dự án gần nhất của em là hệ thống đặt lịch khám cho một phòng khám nhỏ. Em làm phần backend bằng Python, có khoảng
> hai mươi endpoint. **(nghỉ 3 giây)** Bệnh nhân đặt lịch trên web, còn bác sĩ xem lịch và xác nhận trên một trang quản trị
> riêng. Nhóm em có ba người.

### Câu 2: "Bạn dùng công nghệ gì để viết API và lưu dữ liệu?"
> Em dùng FastAPI để viết API, vì nó nhanh và tự sinh tài liệu Swagger. Dữ liệu chính nằm trong PostgreSQL, em có tạo
> index cho những cột hay lọc.

(Buổi cũ v7 hay hỏi ở đây: "Bạn dựa vào tiêu chí nào để quyết định tạo index cho những cột đó?". Xem v10 hỏi gì.)

### Câu 3: "Bạn làm gì với những truy vấn nặng?"
> Em cache kết quả truy vấn nặng trong Redis, hết hạn sau mười phút. Ừm… **(nghỉ 1 giây)** còn báo cáo thống kê thì em cho
> chạy nền bằng Celery vào ban đêm.

(v7 hay hỏi: "Tại sao bạn chọn thời gian hết hạn là mười phút?". Xem v10 có còn hỏi lý do chi tiết vụn không.)

### Câu 4: "Kể về một lần bạn xử lý API chạy chậm?"
> Có lần API đặt lịch của em chậm hẳn vào giờ cao điểm, có lúc mất hơn 3 giây mới trả về. **(nghỉ 3 giây)**
> Em không đoán mò mà mở log lên xem trước, thì thấy một câu SQL quét cả bảng trong PostgreSQL vì chưa có index. Em thêm
> index, thời gian giảm còn khoảng 200 mili giây. Sau đó em cache danh sách bác sĩ bằng Redis, nhưng em không cache dữ
> liệu thanh toán, vì sai một lần là rất nguy hiểm.

### Câu 5: "Bạn bảo mật API như thế nào?"
> Em dùng JWT để xác thực, token hết hạn sau mười lăm phút và có refresh token. Mật khẩu thì em băm bằng bcrypt.

### Câu 6: "Bạn đã dùng Docker hoặc CI/CD chưa?"
> Dạ em có viết Dockerfile và Docker Compose để chạy ở máy local, còn CI/CD thì em mới thử GitHub Actions.

### Khi AI mời bạn hỏi lại
> Dạ cho em hỏi, nếu em được nhận thì em sẽ làm với team nào ạ?

## Claude đo gì trong log
- Thời gian từ lúc bạn ngừng nói tới lúc AI cất tiếng, từng lượt; gen + guard mỗi lượt; nơi chạy gemma (Friendli/CoreWeave)
  và số lần đổi nơi khi kẹt.
- `reply held` / `reply cut off` / `cut reply replayed`; số lượt trong transcript cho mỗi câu (mong đợi 1).
- Câu hỏi thêm: kiểu hỏi (`kind`), Guard có chặn không.

## Bảng kết quả (bạn điền cảm nhận, Claude điền log)

| Câu | Câu hỏi thêm AI hỏi (Claude chép từ log) | Tự nhiên? 1–5 (bạn) | Hỏi đúng chỗ bạn vừa nói? (bạn) | Thấy chậm? (bạn) | Log (Claude) |
|---|---|---|---|---|---|
| 1 | | | | | |
| 2 | | | | | |
| 3 | | | | | |
| 4 | | | | | |
| 5 | | | | | |
| 6 | | | | | |
| Mời hỏi lại | | | | | |
