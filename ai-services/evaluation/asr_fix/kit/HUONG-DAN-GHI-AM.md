# Hướng dẫn ghi âm bộ câu đo (cho thành viên team)

Bạn sẽ đọc to **50 đoạn** tiếng Việt chen thuật ngữ IT, mỗi đoạn một file ghi âm: **Phần 1** gồm 40 câu ngắn (khoảng 15 phút), **Phần 2** gồm 10 câu trả lời dài (khoảng 10 phút). Tổng cộng khoảng **25 phút**. Bộ ghi âm này dùng để đo lớp sửa lỗi nhận dạng giọng nói trong đồ án VoxHire. Cần giọng của nhiều người nên **đọc bằng giọng tự nhiên của chính bạn**.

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
nguoi1_l01.m4a
...
nguoi1_l10.m4a
```

Dùng đúng định dạng điện thoại cho ra (`.m4a`, `.wav` hay `.mp3` đều nhận). **Không cần đổi đuôi, không cần cắt ghép.** Mã câu ngắn là `s01`...`s40`, mã câu dài là `l01`...`l10`, ghi ở danh sách bên dưới.

## Gửi file

1. Gom 50 file (40 câu ngắn + 10 câu dài) vào **một thư mục** tên `ghi-am-<mã người>` (ví dụ `ghi-am-nguoi1`), không chia thư mục con.
2. Thêm một file văn bản `thong-tin.txt` (không bắt buộc) ghi 3 dòng: thiết bị ghi (điện thoại gì hoặc laptop gì), giọng vùng nào (Bắc / Trung / Nam / khác), phòng yên tĩnh hay hơi ồn. Không ghi tên.
3. Nén thư mục thành `ghi-am-<mã người>.zip` và gửi cho người nhận (người dùng chủ đồ án) qua kênh nội bộ của nhóm. Không đăng lên kênh chung, không đưa lên git.
4. Người nhận sẽ chép file vào thư mục local `ai-services/evaluation/asr_fix/data/` (thư mục này bị git bỏ qua).

## Phần 1 — 40 câu ngắn (in ra 4 trang, mỗi trang 10 câu)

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

<div style="page-break-after: always;"></div>

## Phần 2 — 10 câu trả lời dài

Mỗi đoạn dài khoảng 70 đến 85 chữ, đọc mất khoảng 30 đến 45 giây, là câu trả lời cho một câu hỏi phỏng vấn thật. Ghi 10 file riêng, tên `nguoi1_l01.m4a` ... `nguoi1_l10.m4a` (đổi `nguoi1` thành mã của bạn). Phần 1 và Phần 2 ghi cùng cách, các quy tắc ở mục "Cách ghi âm" vẫn áp dụng. Riêng Phần 2 có thêm:

1. **Đọc như đang trả lời thật** cho người phỏng vấn, không cần đọc nhanh. Cứ nói với tốc độ và nhịp ngắt hơi tự nhiên của bạn.
2. **Đọc cả "à", "ừm", "kiểu như", "thì" như đã viết.** Đây là chỗ ngập ngừng được tính vào câu chuẩn, đừng bỏ và đừng thêm chỗ mới.
3. **Câu hỏi ở đầu mỗi đoạn chỉ để bạn hình dung bối cảnh**, không đọc to. Đọc câu hỏi thầm trong đầu, dừng một nhịp, rồi mới đọc đoạn trả lời.
4. **Số đọc theo cách bạn vẫn nói**, ví dụ `3.12` đọc là "ba chấm mười hai", `2 triệu dòng` đọc là "hai triệu dòng". Đừng đổi số, đừng làm tròn.
5. **Vẫn giữ nguyên các chữ "không", "chưa"** và những từ đời thường nghe giống thuật ngữ (như "cát", "bản đồ", "nốt", "rát"). Đừng nhấn mạnh hay đọc kiểu tiếng Anh.
6. **Nếu vấp hoặc đọc sai chữ, đọc lại cả đoạn từ đầu**, không đọc nối từ chỗ vấp, rồi giữ lại bản đúng. Đoạn nào cũng ngắn nên ghi lại nhanh.
7. Bấm ghi, chờ khoảng 1 giây, đọc cả đoạn, chờ khoảng 1 giây, bấm dừng.

### Trang 1/2 (đoạn l01 đến l05)

**l01** — Backend Engineer (Python)

*Câu hỏi của người phỏng vấn (không đọc to):* Anh/chị kể về một lần hệ thống bị chậm và cách anh/chị xử lý.

> Ừm, có lần API đặt lịch của em chậm hẳn vào giờ cao điểm, có lúc mất hơn 3 giây mới trả về. Em không đoán mò mà mở log lên xem trước, thì thấy một câu SQL quét cả bảng trong PostgreSQL vì chưa có index. Em thêm index, thời gian giảm còn khoảng 200 mili giây. Sau đó em cache danh sách bác sĩ bằng Redis, nhưng em không cache dữ liệu thanh toán, vì sai một lần là rất nguy hiểm.

**l02** — Backend Engineer (Python)

*Câu hỏi của người phỏng vấn (không đọc to):* Anh/chị giới thiệu về bản thân và lý do chuyển sang làm backend.

> Trước khi làm backend, em phụ gia đình bán cát xây dựng gần 4 năm, nên em quen với việc tính tồn kho và đối soát từng đơn. À, sang lập trình em dùng chính tư duy đó: em viết dịch vụ bằng Python 3.12 và FastAPI, đóng gói bằng Docker, đặt cache cho những dữ liệu ít đổi. Em chưa làm Kafka, kiểu như nhiều dịch vụ gửi tin cho nhau thì em mới đọc tài liệu chứ chưa chạy thật.

**l03** — Data Engineer / Analyst

*Câu hỏi của người phỏng vấn (không đọc to):* Kể về một dự án phân tích dữ liệu mà anh/chị tự hào nhất.

> Dự án em thích nhất là phân tích doanh số theo khu vực cho một chuỗi bán lẻ. Ừm, em xử lý khoảng 2 triệu dòng bằng pandas, rồi vẽ bản đồ nhiệt theo từng quận để quản lý nhìn ra chỗ nào bán yếu. Phần dữ liệu GIS thì em đọc bằng GeoPandas, vẽ biểu đồ bằng matplotlib, còn báo cáo cuối cùng em gửi quản lý mỗi tuần. Em dùng Jupyter để thử trước, rồi mới chuyển thành chương trình chạy định kỳ.

**l04** — Data Engineer / Analyst

*Câu hỏi của người phỏng vấn (không đọc to):* Khi nào anh/chị chọn Spark thay vì pandas?

> Cái này em cân nhắc theo kích thước dữ liệu. Dưới vài triệu dòng em không dùng Spark, vì dựng cluster tốn thời gian hơn lợi ích, pandas chạy trên một máy là đủ. À, nhưng khi dữ liệu đến liên tục từ Kafka và vượt 50 gigabyte một ngày thì em chuyển sang Spark. Còn luồng nào quan trọng, em chưa bao giờ để chạy bằng tay.

**l05** — AI Engineer (LLM)

*Câu hỏi của người phỏng vấn (không đọc to):* Làm sao anh/chị đánh giá một hệ thống RAG mà mình đã xây?

> Với hệ thống RAG, em chia việc đánh giá ra hai phần. Phần tìm kiếm, em đo xem đoạn tài liệu đúng có nằm trong năm kết quả đầu không, dùng embedding và FAISS. Phần trả lời của LLM thì em kiểm bằng bộ 100 câu hỏi do người thật viết. Em không tin hoàn toàn vào điểm tự động, vì có câu nghe rất trôi chảy nhưng lại bịa, kiểu như hallucination ấy. Ừm, nên mỗi tuần em vẫn đọc tay 20 câu.

<div style="page-break-after: always;"></div>

### Trang 2/2 (đoạn l06 đến l10)

**l06** — AI Engineer (LLM)

*Câu hỏi của người phỏng vấn (không đọc to):* Anh/chị đã fine-tune mô hình như thế nào và gặp khó khăn gì?

> Em fine-tune một mô hình nhỏ bằng PyTorch 2.1 với chưa tới 500 mẫu dữ liệu. Ban đầu mô hình học thuộc cả tập huấn luyện, nên điểm trên dữ liệu mới rất thấp. Em giải quyết bằng LoRA, chỉ huấn luyện một phần nhỏ tham số, và theo dõi các lần chạy bằng MLflow. À, em chưa dùng quantization khi triển khai, vì chất lượng câu trả lời bị giảm thấy rõ.

**l07** — Frontend Developer (React)

*Câu hỏi của người phỏng vấn (không đọc to):* Anh/chị giới thiệu về bản thân và cách làm việc của mình.

> Em chơi guitar từ nhỏ nên quen tập từng nốt cho thật chuẩn, và em làm giao diện cũng vậy, chỉnh từng chi tiết một. Hiện em viết frontend bằng React 18 và TypeScript, đóng gói bằng Vite. Ừm, em dùng Node.js chủ yếu để chạy công cụ đóng gói, còn phần server thì em chưa tự viết bao giờ. Em thích ngồi với đội backend, kiểu như thống nhất API trước khi bắt tay vào viết.

**l08** — Frontend Developer (React)

*Câu hỏi của người phỏng vấn (không đọc to):* Anh/chị đã tối ưu tốc độ tải trang như thế nào?

> Trang quản trị đơn hàng của em lúc đầu tải mất gần 6 giây. Em đo trước, thì thấy bundle quá nặng. Em chuyển sang Next.js để render từ phía máy chủ, và tách các bảng lớn ra tải sau. Ừm, em không bỏ Redux, mà chỉ chia nhỏ phần quản lý trạng thái cho gọn. Sau cùng thời gian tải còn khoảng 2 giây, nhờ GraphQL chỉ lấy đúng trường cần.

**l09** — DevOps Engineer

*Câu hỏi của người phỏng vấn (không đọc to):* Kể về một sự cố production mà anh/chị đã xử lý.

> Có lần sau khi deploy lên production, các pod trong Kubernetes bị khởi động lại liên tục. Em không quay lại bản cũ ngay, mà mở Grafana xem trước, thì thấy bộ nhớ tăng đều rồi bị cắt. Ừm, nguyên nhân là một đoạn cấu hình giới hạn bộ nhớ quá thấp. Em sửa trong Helm, và thêm cảnh báo bằng Prometheus, kiểu như báo ngay khi pod khởi động lại quá 3 lần trong 10 phút.

**l10** — DevOps Engineer

*Câu hỏi của người phỏng vấn (không đọc to):* Anh/chị giới thiệu về bản thân và định hướng công việc tiếp theo.

> Em làm DevOps được 4 năm, chủ yếu với Terraform và Kubernetes 1.28. Ừm, em đang tập viết công cụ CLI nội bộ bằng Rust, vì nó nhanh và ít lỗi bộ nhớ. Hồi mới học Rust, em đọc lỗi biên dịch suốt mấy tiếng, nói với đồng đội đến rát cả họng mà vẫn chưa hiểu. À, em chưa đưa công cụ nào lên chạy thật, chỉ thử trên máy cá nhân, nhưng em sẵn sàng học thêm.
