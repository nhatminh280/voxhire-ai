# Kịch bản thử: AI không nói đè khi ứng viên nghỉ giữa câu (R4c)

Buổi `screening` / `ai`, tiếng Việt, 6 câu hỏi, khoảng 8–10 phút. Bạn đóng vai ứng viên trong tab Meet. Claude theo dõi log và đo.
Không bật chép lại cho báo cáo (AssemblyAI), nên không cần khoá AssemblyAI.

## Cách đọc
- **(nghỉ 3 giây)**: im hẳn, đếm thầm "một, hai, ba", rồi đọc tiếp. Đây là chỗ thử xem AI có chen vào không.
- **(nghỉ 1 giây)**: nghỉ ngắn bình thường, AI không được chen vào.
- Đọc tự nhiên, không cần đúng từng chữ. Bài thử này đo chuyện ngắt lời, không chấm STT.
- Sau mỗi câu, ghi vào bảng ở cuối: AI có nói đè lên bạn không, và AI trả lời có thấy chậm hơn bình thường không.

## Các câu

### Câu 1: "Bạn giới thiệu ngắn về dự án backend gần nhất của bạn?"
**Thử: nghỉ 3 giây rồi nói tiếp (ca chính đã hỏng ở m-stt6).**
> Dạ, dự án gần nhất của em là hệ thống đặt lịch khám cho một phòng khám nhỏ. Em làm phần backend bằng Python. **(nghỉ 3 giây)**
> Bệnh nhân đặt lịch trên web, còn bác sĩ xem lịch và xác nhận trên một trang quản trị riêng. Nhóm em có ba người.

**Mong đợi:** AI **không** nói gì trong lúc bạn đọc tiếp. Đọc xong và im thì AI hỏi tiếp, khoảng 3–4 giây sau.

### Câu 2: "Bạn dùng công nghệ gì để viết API và lưu dữ liệu?"
**Thử: câu bình thường, không nghỉ (đo tốc độ chuẩn).**
> Em dùng FastAPI để viết API, vì nó nhanh và tự sinh tài liệu Swagger. Dữ liệu chính nằm trong PostgreSQL, em có tạo index cho những cột hay lọc.

**Mong đợi:** AI trả lời nhanh như trước (khoảng 3–4 giây sau khi bạn im). Nhớ cảm giác tốc độ này để so với các câu sau.

### Câu 3: "Bạn làm gì với những truy vấn nặng?"
**Thử: "ừm" rồi nghỉ ngắn, rồi nói tiếp.**
> Em cache kết quả truy vấn nặng trong Redis, hết hạn sau mười phút. Ừm… **(nghỉ 1 giây)** còn báo cáo thống kê thì em cho chạy nền bằng Celery vào ban đêm.

**Mong đợi:** AI không chen vào sau "ừm". (Nếu AI có bắt đầu nói ngay sau "ừm" thì ghi lại: đây là điểm cần xem.)

### Câu 4: "Kể về một lần bạn xử lý API chạy chậm?"
**Thử: nghỉ 3 giây, rồi đọc tiếp một đoạn DÀI (trên 10 giây) không dừng (ca lỗi mốc thời gian).**
> Có lần API đặt lịch của em chậm hẳn vào giờ cao điểm, có lúc mất hơn 3 giây mới trả về. **(nghỉ 3 giây)**
> Em không đoán mò mà mở log lên xem trước, thì thấy một câu SQL quét cả bảng trong PostgreSQL vì chưa có index. Em thêm index, thời gian giảm còn khoảng 200 mili giây. Sau đó em cache danh sách bác sĩ bằng Redis, nhưng em không cache dữ liệu thanh toán, vì sai một lần là rất nguy hiểm.

**Mong đợi:** AI không hỏi thêm giữa chừng. Sau buổi, câu 4 là **một** lượt trong transcript, không bị cắt thành hai.

### Câu 5: "Bạn bảo mật API như thế nào?"
**Thử: trả lời xong, chờ khoảng 1 giây rồi ho (hoặc hắng giọng) một tiếng, sau đó im hẳn.**
> Em dùng JWT để xác thực, token hết hạn sau mười lăm phút và có refresh token. Mật khẩu thì em băm bằng bcrypt. **(chờ 1 giây, ho một tiếng, rồi im)**

**Mong đợi:** AI vẫn hỏi tiếp, chậm hơn bình thường tối đa khoảng 1–2 giây. AI **không** im luôn.

### Câu 6: "Bạn đã dùng Docker hoặc CI/CD chưa?"
**Thử: trả lời ngắn rồi im lâu (5 giây trở lên). Đây là cách nói xong thật.**
> Dạ em có viết Dockerfile và Docker Compose để chạy ở máy local, còn CI/CD thì em mới thử GitHub Actions.

**Mong đợi:** AI nhận là bạn đã nói xong và nói tiếp bình thường, không chờ lâu hơn trước.

### Nếu AI hỏi thêm (câu hỏi phụ)
Trả lời ngắn một câu rồi im, ví dụ:
- "Em hay dùng async/await trong Python để các request không phải chờ nhau."
- "Em thêm một lớp middleware để kiểm tra JWT trước khi request đi vào các endpoint."
- "Dạ phần đó em chưa làm thực tế ạ."

### Khi AI mời bạn hỏi lại
**Thử: câu mời chuyển phần không bị mất.** Nghe rõ được câu mời thì hỏi:
> Dạ cho em hỏi, nếu em được nhận thì em sẽ làm với team nào ạ?

**Mong đợi:** bạn nghe rõ câu mời hỏi lại, và AI trả lời câu hỏi của bạn.

## Claude đo gì trong log
- `reply held` (AI giữ câu trả lời vì bạn đang nói tiếp), `reply cut off` (AI đã cất tiếng rồi bị cắt), `cut reply replayed`
  (phát lại câu đã giữ), `continuation expired`, `candidate turn merged`.
- Thời gian từ lúc bạn ngừng nói tới lúc AI cất tiếng, so câu 2 (chuẩn) với câu 5 và câu 6.
- Sau buổi: transcript có bao nhiêu lượt cho mỗi câu (mong đợi: mỗi câu 1 lượt).
- Những điều cần xem thêm: xem README, mục "Cần xem ở buổi thử".

## Bảng kết quả (bạn điền phần cảm nhận, Claude điền phần log)

| Câu | Thử gì | AI nói đè? (bạn) | Thấy chậm? (bạn) | Log (Claude) | Số lượt trong transcript |
|---|---|---|---|---|---|
| 1 | nghỉ 3 giây | | | | |
| 2 | bình thường | | | | |
| 3 | "ừm" rồi nghỉ ngắn | | | | |
| 4 | nghỉ 3 giây + đoạn dài | | | | |
| 5 | ho rồi im | | | | |
| 6 | nói xong, im lâu | | | | |
| Mời hỏi lại | câu chuyển phần | | | | |
