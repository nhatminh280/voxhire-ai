# Hướng dẫn ghi âm bộ câu đo (cho thành viên team)

Bạn sẽ đọc to **40 câu** tiếng Việt chen thuật ngữ IT, mỗi câu một file ghi âm. Tổng cộng khoảng **15 phút**. Bộ ghi âm này dùng để đo lớp sửa lỗi nhận dạng giọng nói trong đồ án VoxHire. Cần giọng của nhiều người nên **đọc bằng giọng tự nhiên của chính bạn**.

## Cam kết

> Bản ghi chỉ dùng cho benchmark của đồ án, **không đưa lên git**, không chia sẻ ra ngoài nhóm. Gửi file zip nghĩa là bạn đồng ý với điều này. Muốn rút lại, nhắn người nhận để xoá.

## Mã người nói

Chỉ dùng mã, **không ghi tên thật** ở bất cứ chỗ nào (tên file, tên thư mục):

| Người | Mã |
|---|---|
| Thành viên thứ nhất | `nguoi1` |
| Thành viên thứ hai | `nguoi2` |
| Thành viên thứ ba | `nguoi3` |

Hỏi người nhận nếu chưa biết mình là người số mấy.

## Cách ghi âm

1. **Thiết bị:** micro điện thoại hoặc micro laptop đều được. Dùng ứng dụng ghi âm có sẵn (Voice Memos, Ghi âm, Sound Recorder...). Không cần mua gì thêm. Đừng bật chế độ khử ồn hay hiệu ứng nếu máy có.
2. **Chỗ ghi:** phòng yên tĩnh, tắt quạt, tắt nhạc, tắt thông báo điện thoại. Cầm máy cách miệng khoảng một gang tay, hoặc đặt máy lên bàn trước mặt.
3. **Cách đọc:** đọc **như khi bạn trả lời trong buổi phỏng vấn**, tốc độ bình thường, không đọc chậm từng chữ.
4. **Thuật ngữ tiếng Anh:** đọc **theo cách bạn vẫn nói hằng ngày**. Đừng cố đọc chuẩn tiếng Anh, đừng luyện trước. Đọc lệch giọng Việt là đúng thứ bài đo cần. Ví dụ đọc `pandas` là "pan-đa", "bản-đa" hay "pen-đợt" đều được, miễn đó là cách bạn quen nói.
5. **Đọc đúng chữ trong câu:** đừng thêm, bớt hay đổi chữ, nhất là các chữ **không**, **chưa**. Nếu vấp hoặc đọc sai chữ thì ghi lại câu đó từ đầu, giữ lại bản đúng.
6. **Mỗi câu một file.** Bấm ghi, chờ khoảng 1 giây, đọc, chờ khoảng 1 giây, bấm dừng. Câu ngắn như "Dạ đúng rồi." vẫn ghi thành một file riêng.
7. Trong lúc ghi không đọc số thứ tự câu, không nói thêm gì ngoài câu.

## Đặt tên file

`<mã người>_<mã câu>.m4a` hoặc `.wav`. Ví dụ người số 1 ghi câu s01:

```
nguoi1_s01.m4a
nguoi1_s02.m4a
...
nguoi1_s40.m4a
```

Dùng đúng định dạng điện thoại cho ra (`.m4a`, `.wav` hay `.mp3` đều nhận). **Không cần đổi đuôi, không cần cắt ghép.** Mã câu (`s01`...`s40`) ghi ở danh sách bên dưới.

## Gửi file

1. Gom 40 file vào **một thư mục** tên `ghi-am-<mã người>` (ví dụ `ghi-am-nguoi1`), không chia thư mục con.
2. Thêm một file văn bản `thong-tin.txt` (không bắt buộc) ghi 3 dòng: thiết bị ghi (điện thoại gì hoặc laptop gì), giọng vùng nào (Bắc / Trung / Nam / khác), phòng yên tĩnh hay hơi ồn. Không ghi tên.
3. Nén thư mục thành `ghi-am-<mã người>.zip` và gửi cho người nhận (người dùng chủ đồ án) qua kênh nội bộ của nhóm. Không đăng lên kênh chung, không đưa lên git.
4. Người nhận sẽ chép file vào thư mục local `ai-services/evaluation/asr_fix/data/` (thư mục này bị git bỏ qua).

## Danh sách câu (in ra 4 trang, mỗi trang 10 câu)

Cột "Vai trò" chỉ để bạn hình dung bối cảnh khi trả lời, không đọc to.


### Trang 1/4 (câu s01 đến s10)

| Mã | Vai trò | Câu cần đọc |
|---|---|---|
| s01 | Backend Engineer (Python) | Em dùng FastAPI để viết API cho hệ thống đặt lịch, vì nó nhanh và tự sinh tài liệu Swagger. |
| s02 | Backend Engineer (Python) | Dữ liệu chính của dự án em nằm trong PostgreSQL, em có tạo index cho những cột hay lọc. |
| s03 | Backend Engineer (Python) | Em hay dùng async/await trong Python để các request không phải chờ nhau. |
| s04 | Backend Engineer (Python) | Em thêm một lớp middleware để kiểm tra JWT trước khi request đi vào các endpoint. |
| s05 | Backend Engineer (Python) | Em cache kết quả truy vấn nặng trong Redis, hết hạn sau mười phút. |
| s06 | Backend Engineer (Python) | Em chưa dùng Redis. |
| s07 | Backend Engineer (Python) | Em không dùng ORM mà viết SQL thuần, vì em muốn kiểm soát từng câu truy vấn. |
| s08 | Backend Engineer (Python) | Trước khi học lập trình, em làm ở công ty vật liệu xây dựng, chuyên bán cát và đá. |
| s09 | Backend Engineer (Python) | Phần đăng nhập em làm qua OAuth, còn phân quyền theo vai trò thì em tự viết. |
| s10 | Data Engineer / Analyst | Em dùng pandas để làm sạch dữ liệu, chủ yếu là xử lý giá trị bị thiếu và loại dòng trùng. |

<div style="page-break-after: always;"></div>

### Trang 2/4 (câu s11 đến s20)

| Mã | Vai trò | Câu cần đọc |
|---|---|---|
| s11 | Data Engineer / Analyst | Phần tính toán ma trận em làm bằng NumPy, nhanh hơn vòng lặp thuần rất nhiều. |
| s12 | Data Engineer / Analyst | Em huấn luyện mô hình dự đoán khách rời bỏ bằng scikit-learn, rồi đánh giá bằng cross-validation. |
| s13 | Data Engineer / Analyst | Luồng dữ liệu của em đi từ Kafka vào Spark rồi mới ghi xuống kho dữ liệu. |
| s14 | Data Engineer / Analyst | Em viết regex để tách số điện thoại và email ra khỏi cột ghi chú. |
| s15 | Data Engineer / Analyst | Trong dự án GIS, em vẽ bản đồ nhiệt các quận ở Hà Nội, dữ liệu thì em xử lý trước bằng pandas. |
| s16 | Data Engineer / Analyst | Dữ liệu này em không chạy bằng Spark mà dùng pandas, vì nó chỉ có vài trăm nghìn dòng. |
| s17 | Data Engineer / Analyst | Dạ đúng rồi. |
| s18 | Data Engineer / Analyst | Quán cà phê nhà em là nơi em viết ứng dụng quản lý đơn hàng đầu tiên bằng Python. |
| s19 | AI Engineer (LLM) | Hệ thống hỏi đáp nội bộ của em dùng RAG, tìm đoạn tài liệu liên quan rồi mới đưa cho LLM trả lời. |
| s20 | AI Engineer (LLM) | Em dùng LangChain để nối các bước gọi mô hình, nhưng phần quan trọng thì em tự viết prompt. |

<div style="page-break-after: always;"></div>

### Trang 3/4 (câu s21 đến s30)

| Mã | Vai trò | Câu cần đọc |
|---|---|---|
| s21 | AI Engineer (LLM) | Em fine-tune một mô hình nhỏ bằng PyTorch trên bộ dữ liệu phân loại ý định của khách hàng. |
| s22 | AI Engineer (LLM) | Em lưu embedding vào một vector database rồi tìm theo độ tương đồng cosine. |
| s23 | AI Engineer (LLM) | Em chưa từng triển khai mô hình lên production, mới chỉ chạy thử trên máy cá nhân. |
| s24 | AI Engineer (LLM) | Có, em có dùng Hugging Face. |
| s25 | Frontend Developer (React) | Giao diện bên em viết bằng React và TypeScript, nhờ có kiểu dữ liệu nên ít lỗi vặt hơn. |
| s26 | Frontend Developer (React) | Em chuyển trang quản trị sang Next.js để render phía server, tốc độ tải trang nhanh hơn rõ rệt. |
| s27 | Frontend Developer (React) | Em dùng GraphQL để frontend chỉ lấy đúng những trường cần, đỡ phải gọi nhiều API. |
| s28 | Frontend Developer (React) | Em quản lý state bằng Redux, còn với biểu mẫu đơn giản thì em dùng useState cho gọn. |
| s29 | Frontend Developer (React) | Em xóa cache của trình duyệt rồi mới kiểm tra lại, vì nhiều lần lỗi chỉ là do bản cũ. |
| s30 | Frontend Developer (React) | Em không dùng thư viện giao diện có sẵn mà tự viết CSS, vì khách hàng muốn thiết kế riêng. |

<div style="page-break-after: always;"></div>

### Trang 4/4 (câu s31 đến s40)

| Mã | Vai trò | Câu cần đọc |
|---|---|---|
| s31 | Frontend Developer (React) | Dạ, em chưa làm việc với Next.js. |
| s32 | Frontend Developer (React) | Em chơi đàn piano từ nhỏ nên đọc nốt nhạc rất nhanh, em thấy nó giúp em kiên nhẫn khi làm giao diện. |
| s33 | DevOps Engineer | Em đóng gói ứng dụng bằng Docker rồi triển khai lên Kubernetes, mỗi dịch vụ có một deployment riêng. |
| s34 | DevOps Engineer | Quy trình CI/CD của em chạy trên GitHub Actions, mỗi lần merge là tự động chạy test. |
| s35 | DevOps Engineer | Em dùng Nginx làm reverse proxy và cấu hình SSL cho tên miền của công ty. |
| s36 | DevOps Engineer | Khi pod bị khởi động lại liên tục, em xem log trước rồi mới kiểm tra giới hạn bộ nhớ. |
| s37 | DevOps Engineer | Em không sửa trực tiếp trên server production, mọi thay đổi đều đi qua pull request. |
| s38 | DevOps Engineer | Dạ, bên em dùng Terraform ạ. |
| s39 | DevOps Engineer | Bố em làm đốc công ở công trường nên em quen với việc quản lý tiến độ và điều phối đội nhóm. |
| s40 | DevOps Engineer | Hôm nay em hơi rát họng nên nếu giọng em khàn thì anh chị thông cảm giúp em. |
