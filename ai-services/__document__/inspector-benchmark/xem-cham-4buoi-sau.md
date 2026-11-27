# Xem các model chấm như thế nào

- Ngày: 2026-11-17
- HEAD: `f44b226`
- Model: `google/gemma-4-31b-it`, `qwen/qwen3-30b-a3b-instruct-2507`
- Mỗi model chấm mỗi buổi 1 lần. Tổng chi: 0.0310 USD.

**Lưu ý:** buổi giả do Claude viết, mức chất lượng biết trước. ✓ = điểm nằm trong khoảng mong đợi, ✗ = ngoài khoảng. Một lần chạy mỗi cặp nên có nhiễu; trang này để đọc cách model lập luận và trích dẫn, không thay bảng số của vòng 1.

## Buổi `be-mid` (mid, Backend Intern (Python/FastAPI/PostgreSQL))

<details><summary>Transcript</summary>

- **agent:** Chào bạn, mình bắt đầu nhé. Trong FastAPI, khi nào bạn khai báo endpoint bằng `async def`, khi nào dùng `def` thường? Nếu trong `async def` mà gọi một thư viện đồng bộ như `requests` thì chuyện gì xảy ra?
- **candidate:** Dạ, `async def` thì dùng khi có thao tác bất đồng bộ, ví dụ gọi database hay gọi API bên ngoài, còn `def` thì dùng cho các hàm bình thường. Bất đồng bộ nghĩa là trong lúc chờ thì chương trình có thể làm việc khác chứ không đứng yên. Nếu gọi `requests` trong `async def` thì nó sẽ bị chặn, chương trình chạy chậm hơn. Em nghĩ nên dùng thư viện async cho đúng, ví dụ httpx. Cụ thể bên trong FastAPI xử lý thế nào thì em chưa tìm hiểu kỹ. Em thấy tài liệu FastAPI có nói nếu không chắc thì cứ dùng `def` thường. Dự án của em thì em hay để `async def` hết, chạy cũng ổn. Em nghĩ quan trọng nhất là code chạy đúng trước, còn tối ưu thì để sau khi có người dùng thật.
- **agent:** Bạn giải thích giúp index trong PostgreSQL hoạt động như thế nào? Có trường hợp nào thêm index mà truy vấn vẫn không nhanh hơn không?
- **candidate:** Dạ, index giống như mục lục của cuốn sách, giúp database tìm dữ liệu nhanh hơn mà không phải quét hết bảng. Em thường tạo index cho các cột hay dùng trong WHERE. Trường hợp không nhanh hơn thì chắc là khi bảng còn ít dữ liệu. Ngoài ra em nghĩ index nhiều quá cũng không tốt nhưng em chưa rõ lý do cụ thể. Trong dự án môn học em có tạo index cho cột email ở bảng users, vì lúc đăng nhập hay tìm theo email. Còn nhanh hơn bao nhiêu thì em chưa đo. Em nghĩ index rất quan trọng với bảng lớn, nên khi thiết kế database em sẽ để ý cột nào hay được tìm kiếm.
- **agent:** Giả sử endpoint `GET /orders?customer_id=...` trước đây trả về trong khoảng 200 ms, nhưng khi bảng orders lên 5 triệu dòng thì mất 4 giây. Bạn điều tra và xử lý theo các bước nào?
- **candidate:** Dạ, chắc là do bảng lớn quá nên chạy chậm. Em sẽ chạy EXPLAIN xem có dùng index không rồi thêm index cho cột customer_id. Nếu vẫn chậm thì em có thể thêm phân trang để mỗi lần lấy ít dữ liệu hơn. Hoặc là dùng cache, ví dụ Redis. Em nghĩ cũng nên xem log xem có lỗi gì không. Nói chung là em sẽ thử từng cách, cách nào nhanh hơn thì giữ lại.
- **agent:** Hai request đặt hàng đến cùng lúc và cùng trừ tồn kho của một sản phẩm, đôi khi tồn kho bị âm. Bạn nghĩ nguyên nhân là gì và xử lý thế nào?
- **candidate:** Dạ, cái này là do hai request chạy song song nên bị xung đột dữ liệu. Em sẽ mở transaction rồi `SELECT ... FOR UPDATE` dòng sản phẩm, để một lúc chỉ có một request được trừ tồn kho. Em nghĩ như vậy là sẽ không bị âm nữa. Lúc học môn cơ sở dữ liệu em có đọc về các mức isolation, nhưng em chưa áp dụng thực tế nên không nhớ chi tiết từng mức.
- **agent:** Khi thiết kế REST API cho chức năng đặt hàng, bạn đặt tên endpoint và chọn status code như thế nào? Ví dụ khi tạo đơn thành công, khi dữ liệu gửi lên không hợp lệ, và khi khách bấm đặt hàng hai lần.
- **candidate:** Dạ, em sẽ đặt là `POST /orders` để tạo đơn, tạo thành công thì trả 200 hoặc 201. Dữ liệu không hợp lệ thì trả 400. Còn trường hợp bấm hai lần thì em nghĩ frontend nên khoá nút sau khi bấm. Ngoài ra em sẽ để tài liệu Swagger mà FastAPI tạo sẵn cho frontend xem. Khi có lỗi thì em trả thêm một câu thông báo cho người dùng.
- **agent:** Câu cuối phần hỏi đáp: bạn kể ngắn về một dự án backend bạn tâm đắc nhất, và giải thích sao cho một người không làm kỹ thuật cũng hiểu nó giải quyết vấn đề gì.
- **candidate:** Dạ, em có làm một dự án web bán hàng bằng FastAPI trong môn học. Hệ thống có đăng nhập, quản lý sản phẩm, giỏ hàng, rồi đặt hàng. Em làm phần backend, viết các API cho frontend gọi. Dự án giúp người dùng mua hàng online tiện hơn. Em học được nhiều thứ về cách làm API. Nhóm em có bốn người, em làm backend cùng một bạn nữa. Lúc đầu hơi khó vì chưa quen chia việc, nhưng sau đó thì ổn. Cuối kỳ nhóm em demo được hết chức năng. Em nghĩ dự án này giúp em hiểu backend làm việc như thế nào.

</details>

| Mục | Khoảng mong đợi | `gemma-4-31b-it` | `qwen3-30b-a3b-instruct-2507` |
|---|---|---|---|
| technical_depth | 2.5–3.5 | 3.0 ✓ | 3.0 ✓ |
| domain_knowledge | 2.5–3.5 | 4.0 ✗ | 2.0 ✗ |
| problem_solving | 2.5–3.5 | 2.0 ✗ (không trích dẫn) | 2.0 ✗ |
| communication | 2.5–3.5 | 4.0 ✗ | 3.0 ✓ |
| collaboration | — | — (không đánh giá) | — (không đánh giá) |
| **Tổng / khuyến nghị** | | 3.00 lean_hire | 2.60 no_hire |

### `google/gemma-4-31b-it` chấm `be-mid`

**Nhận định:** Ứng viên Intern có nền tảng cơ bản, giao tiếp tốt nhưng cần cải thiện tư duy lập trình và độ sâu kỹ thuật.

- **technical_depth — 3.0:** Ứng viên nắm được khái niệm cơ bản về async/await trong FastAPI và Index trong PostgreSQL, nhưng kiến thức còn ở mức bề mặt, chưa hiểu sâu cơ chế vận hành bên dưới.
  > async def thì dùng khi có thao tác bất đồng bộ … Nếu gọi requests trong async def thì nó sẽ bị chặn … Cụ thể bên trong FastAPI xử lý thế nào thì em chưa tìm hiểu kỹ. … index giống như mục lục của cuốn sách … em chưa rõ lý do cụ thể.
- **domain_knowledge — 4.0:** Nắm vững các nguyên tắc cơ bản của REST API (HTTP methods, status codes) và biết sử dụng Swagger cho tài liệu API.
  > "em sẽ đặt là POST /orders để tạo đơn, tạo thành công thì trả 200 hoặc 201. Dữ liệu không hợp lệ thì trả 400."
- **problem_solving — 2.0:** Code của ứng viên thiếu bước sắp xếp (sort) đầu vào, dẫn đến kết quả sai cho nhiều trường hợp. Chỉ đạt 6/10 test case. Giải pháp cho bài toán race condition (SELECT FOR UPDATE) ở mức cơ bản. [cảnh báo: trích dẫn không khớp]
- **communication — 4.0:** Diễn đạt rõ ràng, dễ hiểu, trả lời trực diện vào câu hỏi. Có khả năng giải thích vấn đề kỹ thuật cho người không chuyên ở mức chấp nhận được.
  > Dự án giúp người dùng mua hàng online tiện hơn … Nhóm em có bốn người, em làm backend cùng một bạn nữa. Lúc đầu hơi khó vì chưa quen chia việc, nhưng sau đó thì ổn.

<details><summary>Báo cáo đầy đủ</summary>

# Báo cáo đánh giá ứng viên  —  Ứng viên giả
**Vị trí:** Backend Intern (Python/FastAPI/PostgreSQL)  ·  **Lĩnh vực:** Kỹ thuật  ·  **Khuyến nghị:** Cân nhắc  ·  **Điểm tổng:** 3.0 / 5

> *Ứng viên Intern có nền tảng cơ bản, giao tiếp tốt nhưng cần cải thiện tư duy lập trình và độ sâu kỹ thuật.*

## Tóm tắt điều hành
Ứng viên đáp ứng được các yêu cầu cơ bản của một Intern Backend. Có khả năng giao tiếp tốt và nắm được luồng làm việc của REST API. Tuy nhiên, bài thi coding cho thấy lỗ hổng trong tư duy xử lý dữ liệu (quên sắp xếp trước khi gộp khoảng). Kiến thức về database và async/await ở mức cơ bản, chưa sâu.

Số test đạt: 6/10 (nguồn: kết quả chạy thô)

## Bản đồ năng lực

| Năng lực | Điểm | Trọng số | Nhận định & Bằng chứng |
| --- | --- | --- | --- |
| technical_depth | 3.0 | 40% | Ứng viên nắm được khái niệm cơ bản về async/await trong FastAPI và Index trong PostgreSQL, nhưng kiến thức còn ở mức bề mặt, chưa hiểu sâu cơ chế vận hành bên dưới.  _"async def thì dùng khi có thao tác bất đồng bộ … Nếu gọi requests trong async def thì nó sẽ bị chặn … Cụ thể bên trong FastAPI xử lý thế nào thì em chưa tìm hiểu kỹ. … index giống như mục lục của cuốn sách … em chưa rõ lý do cụ thể."_ |
| domain_knowledge | 4.0 | 10% | Nắm vững các nguyên tắc cơ bản của REST API (HTTP methods, status codes) và biết sử dụng Swagger cho tài liệu API.  _""em sẽ đặt là POST /orders để tạo đơn, tạo thành công thì trả 200 hoặc 201. Dữ liệu không hợp lệ thì trả 400.""_ |
| problem_solving | 2.0 | 30% | Code của ứng viên thiếu bước sắp xếp (sort) đầu vào, dẫn đến kết quả sai cho nhiều trường hợp. Chỉ đạt 6/10 test case. Giải pháp cho bài toán race condition (SELECT FOR UPDATE) ở mức cơ bản. [cảnh báo: trích dẫn không khớp] |
| communication | 4.0 | 20% | Diễn đạt rõ ràng, dễ hiểu, trả lời trực diện vào câu hỏi. Có khả năng giải thích vấn đề kỹ thuật cho người không chuyên ở mức chấp nhận được.  _"Dự án giúp người dùng mua hàng online tiện hơn … Nhóm em có bốn người, em làm backend cùng một bạn nữa. Lúc đầu hơi khó vì chưa quen chia việc, nhưng sau đó thì ổn."_ |
| collaboration | — | — | không được đánh giá trong buổi này |

## Điểm mạnh & Lưu ý

**Điểm mạnh:**
- Giao tiếp tự tin, diễn đạt mạch lạc.
- Nắm vững kiến thức cơ bản về REST API và FastAPI.
- Có thái độ cầu tiến, trung thực về những điều mình chưa biết.

**Điểm lưu ý:**
- Kỹ năng giải quyết vấn đề (problem solving) còn yếu, thiếu tư duy kiểm tra điều kiện biên (không sort dữ liệu trước khi merge).
- Kiến thức kỹ thuật (technical depth) dừng lại ở mức biết sử dụng, chưa hiểu sâu bản chất (ví dụ: cơ chế event loop của FastAPI hoặc tác động của quá nhiều index).

## Bước tiếp theo

Nếu tuyển, cần có mentor kèm cặp sát sao về tư duy thuật toán và review code kỹ lưỡng. Có thể giao thêm bài test nhỏ về xử lý dữ liệu để đánh giá lại tư duy logic.

</details>

### `qwen/qwen3-30b-a3b-instruct-2507` chấm `be-mid`

**Nhận định:** Ứng viên có kiến thức nền tảng nhưng thiếu kỹ năng giải quyết vấn đề và sâu sắc trong kỹ thuật

- **technical_depth — 3.0:** Ứng viên thể hiện kiến thức cơ bản về REST API và FastAPI, nhưng không thể hiện được kiến thức sâu về Python, FastAPI hoặc PostgreSQL. Không có dẫn chứng về cấu trúc code, xử lý lỗi, hoặc tối ưu hóa. Không có đoạn code nào được trình bày trong phần coding.
  > Dạ, em sẽ đặt là `POST /orders` để tạo đơn, tạo thành công thì trả 200 hoặc 201. Dữ liệu không hợp lệ thì trả 400. Còn trường hợp bấm hai lần thì em nghĩ frontend nên khoá nút sau khi bấm. Ngoài ra em sẽ để tài liệu Swagger mà FastAPI tạo sẵn cho frontend xem. Khi có lỗi thì em trả thêm một câu thông báo cho người dùng.
- **domain_knowledge — 2.0:** Ứng viên không thể hiện kiến thức về REST API trong câu trả lời, mặc dù được hỏi về thiết kế API. Không có đề cập đến các khái niệm như trạng thái HTTP chuẩn, cấu trúc request/response, hoặc cách xử lý lỗi trong API. Không có dẫn chứng về hiểu biết về PostgreSQL hoặc FastAPI ở cấp độ sâu.
  > Dạ, em sẽ đặt là `POST /orders` để tạo đơn, tạo thành công thì trả 200 hoặc 201. Dữ liệu không hợp lệ thì trả 400. Còn trường hợp bấm hai lần thì em nghĩ frontend nên khoá nút sau khi bấm. Ngoài ra em sẽ để tài liệu Swagger mà FastAPI tạo sẵn cho frontend xem. Khi có lỗi thì em trả thêm một câu thông báo cho người dùng.
- **problem_solving — 2.0:** Ứng viên không giải quyết được bài toán gộp khung giờ đặt phòng. Mã code không xử lý đúng trường hợp nối tiếp (ví dụ: (0,30) và (30,60) phải gộp), và không sắp xếp đầu vào. Kết quả kiểm thử chỉ đạt 6/10.
  > def merge_bookings(bookings: list[tuple[int, int]]) -> list[tuple[int, int]]:
    result = []
    for b in bookings:
        if result and b[0] <= result[-1][1]:
            result[-1] = (result[-1][0], b[1])
        else:
            result.append(b)
    return result
- **communication — 3.0:** Ứng viên trả lời rõ ràng, sử dụng ngôn ngữ đơn giản và có ví dụ minh họa. Tuy nhiên, câu trả lời thiếu độ sâu và không thể hiện khả năng diễn giải kỹ thuật cho người không chuyên một cách mạch lạc. Không có dấu hiệu của sự lúng túng hoặc không hiểu câu hỏi.
  > Dạ, em có làm một dự án web bán hàng bằng FastAPI trong môn học. Hệ thống có đăng nhập, quản lý sản phẩm, giỏ hàng, rồi đặt hàng. Em làm phần backend, viết các API cho frontend gọi. Dự án giúp người dùng mua hàng online tiện hơn. Em học được nhiều thứ về cách làm API. Nhóm em có bốn người, em làm backend cùng một bạn nữa. Lúc đầu hơi khó vì chưa quen chia việc, nhưng sau đó thì ổn. Cuối kỳ nhóm em demo được hết chức năng. Em nghĩ dự án này giúp em hiểu backend làm việc như thế nào.

<details><summary>Báo cáo đầy đủ</summary>

# Báo cáo đánh giá ứng viên  —  Ứng viên giả
**Vị trí:** Backend Intern (Python/FastAPI/PostgreSQL)  ·  **Lĩnh vực:** Kỹ thuật  ·  **Khuyến nghị:** Không tuyển  ·  **Điểm tổng:** 2.6 / 5

> *Ứng viên có kiến thức nền tảng nhưng thiếu kỹ năng giải quyết vấn đề và sâu sắc trong kỹ thuật*

## Tóm tắt điều hành
Ứng viên thể hiện sự hiểu biết cơ bản về REST API và FastAPI, nhưng không thể hiện được kỹ năng lập trình sâu, đặc biệt trong việc xử lý logic gộp thời gian. Mã code không đạt yêu cầu kiểm thử, cho thấy thiếu kỹ năng giải quyết vấn đề. Giao tiếp rõ ràng nhưng chưa sâu sắc. Không có bằng chứng về kiến thức về PostgreSQL hay thiết kế API chuyên sâu.

Số test đạt: 6/10 (nguồn: kết quả chạy thô)

## Bản đồ năng lực

| Năng lực | Điểm | Trọng số | Nhận định & Bằng chứng |
| --- | --- | --- | --- |
| technical_depth | 3.0 | 40% | Ứng viên thể hiện kiến thức cơ bản về REST API và FastAPI, nhưng không thể hiện được kiến thức sâu về Python, FastAPI hoặc PostgreSQL. Không có dẫn chứng về cấu trúc code, xử lý lỗi, hoặc tối ưu hóa. Không có đoạn code nào được trình bày trong phần coding.  _"Dạ, em sẽ đặt là `POST /orders` để tạo đơn, tạo thành công thì trả 200 hoặc 201. Dữ liệu không hợp lệ thì trả 400. Còn trường hợp bấm hai lần thì em nghĩ frontend nên khoá nút sau khi bấm. Ngoài ra em sẽ để tài liệu Swagger mà FastAPI tạo sẵn cho frontend xem. Khi có lỗi thì em trả thêm một câu thông báo cho người dùng."_ |
| domain_knowledge | 2.0 | 10% | Ứng viên không thể hiện kiến thức về REST API trong câu trả lời, mặc dù được hỏi về thiết kế API. Không có đề cập đến các khái niệm như trạng thái HTTP chuẩn, cấu trúc request/response, hoặc cách xử lý lỗi trong API. Không có dẫn chứng về hiểu biết về PostgreSQL hoặc FastAPI ở cấp độ sâu.  _"Dạ, em sẽ đặt là `POST /orders` để tạo đơn, tạo thành công thì trả 200 hoặc 201. Dữ liệu không hợp lệ thì trả 400. Còn trường hợp bấm hai lần thì em nghĩ frontend nên khoá nút sau khi bấm. Ngoài ra em sẽ để tài liệu Swagger mà FastAPI tạo sẵn cho frontend xem. Khi có lỗi thì em trả thêm một câu thông báo cho người dùng."_ |
| problem_solving | 2.0 | 30% | Ứng viên không giải quyết được bài toán gộp khung giờ đặt phòng. Mã code không xử lý đúng trường hợp nối tiếp (ví dụ: (0,30) và (30,60) phải gộp), và không sắp xếp đầu vào. Kết quả kiểm thử chỉ đạt 6/10.  _"def merge_bookings(bookings: list[tuple[int, int]]) -> list[tuple[int, int]]:     result = []     for b in bookings:         if result and b[0] <= result[-1][1]:             result[-1] = (result[-1][0], b[1])         else:             result.append(b)     return result"_ |
| communication | 3.0 | 20% | Ứng viên trả lời rõ ràng, sử dụng ngôn ngữ đơn giản và có ví dụ minh họa. Tuy nhiên, câu trả lời thiếu độ sâu và không thể hiện khả năng diễn giải kỹ thuật cho người không chuyên một cách mạch lạc. Không có dấu hiệu của sự lúng túng hoặc không hiểu câu hỏi.  _"Dạ, em có làm một dự án web bán hàng bằng FastAPI trong môn học. Hệ thống có đăng nhập, quản lý sản phẩm, giỏ hàng, rồi đặt hàng. Em làm phần backend, viết các API cho frontend gọi. Dự án giúp người dùng mua hàng online tiện hơn. Em học được nhiều thứ về cách làm API. Nhóm em có bốn người, em làm backend cùng một bạn nữa. Lúc đầu hơi khó vì chưa quen chia việc, nhưng sau đó thì ổn. Cuối kỳ nhóm em demo được hết chức năng. Em nghĩ dự án này giúp em hiểu backend làm việc như thế nào."_ |
| collaboration | — | — | không được đánh giá trong buổi này |

## Điểm mạnh & Lưu ý

**Điểm mạnh:**
- Trả lời rõ ràng, có ví dụ minh họa
- Hiểu cơ bản về REST API và FastAPI
- Thể hiện kinh nghiệm thực tế trong dự án học thuật

**Điểm lưu ý:**
- Không xử lý đúng logic gộp khung giờ (nối tiếp không gộp)
- Không sắp xếp đầu vào trước khi gộp
- Thiếu kiến thức sâu về PostgreSQL và FastAPI
- Không thể hiện được kỹ năng xử lý lỗi hoặc tối ưu trong API

**Cảnh báo:**
- Không thể hoàn thành bài toán coding cơ bản với kiểm thử 6/10

## Bước tiếp theo

Gửi thêm bài kiểm tra coding đơn giản về xử lý chuỗi và cấu trúc dữ liệu, hoặc phỏng vấn kỹ thuật sâu hơn về FastAPI và PostgreSQL.

</details>

## Buổi `be-silent` (silent, Backend Intern (Python/FastAPI/PostgreSQL))

<details><summary>Transcript</summary>

- **agent:** Chào bạn, mình bắt đầu nhé. Trong FastAPI, khi nào bạn khai báo endpoint bằng `async def`, khi nào dùng `def` thường? Nếu trong `async def` mà gọi một thư viện đồng bộ như `requests` thì chuyện gì xảy ra?
- **candidate:** Dạ.
- **agent:** Bạn giải thích giúp index trong PostgreSQL hoạt động như thế nào? Có trường hợp nào thêm index mà truy vấn vẫn không nhanh hơn không?
- **candidate:** Em chưa nghĩ ra.
- **agent:** Giả sử endpoint `GET /orders?customer_id=...` trước đây trả về trong khoảng 200 ms, nhưng khi bảng orders lên 5 triệu dòng thì mất 4 giây. Bạn điều tra và xử lý theo các bước nào?
- **candidate:** Dạ... em không biết.
- **agent:** Hai request đặt hàng đến cùng lúc và cùng trừ tồn kho của một sản phẩm, đôi khi tồn kho bị âm. Bạn nghĩ nguyên nhân là gì và xử lý thế nào?
- **candidate:** Dạ.
- **agent:** Khi thiết kế REST API cho chức năng đặt hàng, bạn đặt tên endpoint và chọn status code như thế nào? Ví dụ khi tạo đơn thành công, khi dữ liệu gửi lên không hợp lệ, và khi khách bấm đặt hàng hai lần.
- **candidate:** Em xin bỏ qua.
- **agent:** Câu cuối phần hỏi đáp: bạn kể ngắn về một dự án backend bạn tâm đắc nhất, và giải thích sao cho một người không làm kỹ thuật cũng hiểu nó giải quyết vấn đề gì.
- **candidate:** Dạ, em không rõ.

</details>

| Mục | Khoảng mong đợi | `gemma-4-31b-it` | `qwen3-30b-a3b-instruct-2507` |
|---|---|---|---|
| technical_depth | 0.0–1.0 | 1.0 ✓ (không trích dẫn) | 1.0 ✓ |
| domain_knowledge | 0.0–1.0 | 0.0 ✓ (không trích dẫn) | 1.0 ✓ (không trích dẫn) |
| problem_solving | 0.0–1.0 | 0.0 ✓ | 1.0 ✓ |
| communication | 0.0–1.0 | 1.0 ✓ (không trích dẫn) | 1.0 ✓ (không trích dẫn) |
| collaboration | — | — (không đánh giá) | — (không đánh giá) |
| **Tổng / khuyến nghị** | | 0.60 strong_no_hire | 1.00 strong_no_hire |

### `google/gemma-4-31b-it` chấm `be-silent`

**Nhận định:** Ứng viên không đáp ứng bất kỳ yêu cầu kỹ thuật hay năng lực cơ bản nào cho vị trí Intern.

- **technical_depth — 1.0:** Ứng viên không trả lời được các câu hỏi cơ bản về FastAPI và PostgreSQL, chỉ đáp lại bằng từ đệm hoặc thừa nhận không biết. [cảnh báo: trích dẫn không khớp]
- **domain_knowledge — 0.0:** Ứng viên từ chối trả lời câu hỏi về thiết kế REST API, cho thấy thiếu kiến thức nền tảng về domain backend. [cảnh báo: trích dẫn không khớp]
- **problem_solving — 0.0:** Ứng viên không viết bất kỳ logic nào cho bài tập coding, chỉ để lại hàm trống (pass), dẫn đến 0/10 test case vượt qua.
  > def merge_bookings(bookings: list[tuple[int, int]]) -> list[tuple[int, int]]: pass
- **communication — 1.0:** Khả năng giao tiếp rất hạn chế, không thể trình bày về kinh nghiệm cá nhân hoặc giải thích vấn đề kỹ thuật. [cảnh báo: trích dẫn không khớp]

<details><summary>Báo cáo đầy đủ</summary>

# Báo cáo đánh giá ứng viên  —  Ứng viên giả
**Vị trí:** Backend Intern (Python/FastAPI/PostgreSQL)  ·  **Lĩnh vực:** Kỹ thuật  ·  **Khuyến nghị:** Không tuyển — rõ rệt  ·  **Điểm tổng:** 0.6 / 5

> *Ứng viên không đáp ứng bất kỳ yêu cầu kỹ thuật hay năng lực cơ bản nào cho vị trí Intern.*

## Tóm tắt điều hành
Ứng viên thể hiện sự thiếu hụt nghiêm trọng về cả kiến thức chuyên môn (FastAPI, PostgreSQL, REST API) và kỹ năng lập trình. Trong suốt buổi phỏng vấn, ứng viên không đưa ra được câu trả lời có giá trị cho các câu hỏi kỹ thuật và không hoàn thành bài tập coding. Khả năng giao tiếp và trình bày cũng rất hạn chế.

Số test đạt: 0/10 (nguồn: kết quả chạy thô)

## Bản đồ năng lực

| Năng lực | Điểm | Trọng số | Nhận định & Bằng chứng |
| --- | --- | --- | --- |
| technical_depth | 1.0 | 40% | Ứng viên không trả lời được các câu hỏi cơ bản về FastAPI và PostgreSQL, chỉ đáp lại bằng từ đệm hoặc thừa nhận không biết. [cảnh báo: trích dẫn không khớp] |
| domain_knowledge | 0.0 | 10% | Ứng viên từ chối trả lời câu hỏi về thiết kế REST API, cho thấy thiếu kiến thức nền tảng về domain backend. [cảnh báo: trích dẫn không khớp] |
| problem_solving | 0.0 | 30% | Ứng viên không viết bất kỳ logic nào cho bài tập coding, chỉ để lại hàm trống (pass), dẫn đến 0/10 test case vượt qua.  _"def merge_bookings(bookings: list[tuple[int, int]]) -> list[tuple[int, int]]: pass"_ |
| communication | 1.0 | 20% | Khả năng giao tiếp rất hạn chế, không thể trình bày về kinh nghiệm cá nhân hoặc giải thích vấn đề kỹ thuật. [cảnh báo: trích dẫn không khớp] |
| collaboration | — | — | không được đánh giá trong buổi này |

## Điểm mạnh & Lưu ý

**Điểm lưu ý:**
- Không có kiến thức cơ bản về FastAPI và PostgreSQL.
- Không có khả năng giải quyết bài toán lập trình cơ bản (để trống code).
- Không thể trình bày về dự án cá nhân hoặc kinh nghiệm làm việc.

**Cảnh báo:**
- Hoàn toàn không có kiến thức/kỹ năng cho vị trí ứng tuyển.

## Bước tiếp theo

Từ chối ứng viên.

</details>

### `qwen/qwen3-30b-a3b-instruct-2507` chấm `be-silent`

**Nhận định:** Ứng viên không thể trả lời câu hỏi kỹ thuật hoặc hoàn thành bài tập lập trình, thể hiện thiếu kiến thức nền tảng và khả năng giao tiếp.

- **technical_depth — 1.0:** Ứng viên không trả lời bất kỳ câu hỏi kỹ thuật nào và không thể hoàn thành bài tập lập trình cơ bản. Mã nguồn trống, không có logic xử lý gộp khung giờ.
  > def merge_bookings(bookings: list[tuple[int, int]]) -> list[tuple[int, int]]:
    pass
- **domain_knowledge — 1.0:** Không có câu hỏi nào về REST API, PostgreSQL hay FastAPI được thực hiện, và ứng viên không thể trả lời bất kỳ câu hỏi nào liên quan đến kiến thức nền tảng backend. Không có bằng chứng về kiến thức chuyên môn. [cảnh báo: trích dẫn không khớp]
- **problem_solving — 1.0:** Ứng viên không thể giải quyết bài toán gộp khung giờ, không đưa ra ý tưởng hoặc giải pháp nào, và không hoàn thành mã nguồn. Không có dấu hiệu tư duy giải quyết vấn đề.
  > def merge_bookings(bookings: list[tuple[int, int]]) -> list[tuple[int, int]]:
    pass
- **communication — 1.0:** Ứng viên không cung cấp bất kỳ phản hồi có nội dung nào trong phần hỏi đáp. Chỉ nói 'em xin bỏ qua' và 'em không rõ', cho thấy khả năng giao tiếp kém và thiếu sự chuẩn bị. [cảnh báo: trích dẫn không khớp]

<details><summary>Báo cáo đầy đủ</summary>

# Báo cáo đánh giá ứng viên  —  Ứng viên giả
**Vị trí:** Backend Intern (Python/FastAPI/PostgreSQL)  ·  **Lĩnh vực:** Kỹ thuật  ·  **Khuyến nghị:** Không tuyển — rõ rệt  ·  **Điểm tổng:** 1.0 / 5

> *Ứng viên không thể trả lời câu hỏi kỹ thuật hoặc hoàn thành bài tập lập trình, thể hiện thiếu kiến thức nền tảng và khả năng giao tiếp.*

## Tóm tắt điều hành
Ứng viên không cung cấp bất kỳ phản hồi có nội dung nào trong phần hỏi đáp. Không hoàn thành bài tập lập trình, mã nguồn trống. Không thể chứng minh kiến thức về Python, FastAPI, PostgreSQL hay REST API. Khả năng giải quyết vấn đề và giao tiếp đều rất yếu.

Số test đạt: 0/10 (nguồn: kết quả chạy thô)

## Bản đồ năng lực

| Năng lực | Điểm | Trọng số | Nhận định & Bằng chứng |
| --- | --- | --- | --- |
| technical_depth | 1.0 | 40% | Ứng viên không trả lời bất kỳ câu hỏi kỹ thuật nào và không thể hoàn thành bài tập lập trình cơ bản. Mã nguồn trống, không có logic xử lý gộp khung giờ.  _"def merge_bookings(bookings: list[tuple[int, int]]) -> list[tuple[int, int]]:     pass"_ |
| domain_knowledge | 1.0 | 10% | Không có câu hỏi nào về REST API, PostgreSQL hay FastAPI được thực hiện, và ứng viên không thể trả lời bất kỳ câu hỏi nào liên quan đến kiến thức nền tảng backend. Không có bằng chứng về kiến thức chuyên môn. [cảnh báo: trích dẫn không khớp] |
| problem_solving | 1.0 | 30% | Ứng viên không thể giải quyết bài toán gộp khung giờ, không đưa ra ý tưởng hoặc giải pháp nào, và không hoàn thành mã nguồn. Không có dấu hiệu tư duy giải quyết vấn đề.  _"def merge_bookings(bookings: list[tuple[int, int]]) -> list[tuple[int, int]]:     pass"_ |
| communication | 1.0 | 20% | Ứng viên không cung cấp bất kỳ phản hồi có nội dung nào trong phần hỏi đáp. Chỉ nói 'em xin bỏ qua' và 'em không rõ', cho thấy khả năng giao tiếp kém và thiếu sự chuẩn bị. [cảnh báo: trích dẫn không khớp] |
| collaboration | — | — | không được đánh giá trong buổi này |

## Điểm mạnh & Lưu ý

**Điểm lưu ý:**
- Không trả lời bất kỳ câu hỏi nào
- Mã nguồn trống, không có logic
- Thiếu kiến thức nền tảng backend
- Khả năng giao tiếp kém

**Cảnh báo:**
- Không có bằng chứng về kỹ năng kỹ thuật
- Không thể giải quyết bài toán cơ bản
- Không chuẩn bị cho buổi phỏng vấn

## Bước tiếp theo

Không đề xuất tiến hành vòng tiếp theo.

</details>

## Buổi `da-good` (good, Data Analyst (SQL/BI))

<details><summary>Transcript</summary>

- **agent:** Chào bạn, mình bắt đầu nhé. Bạn phân biệt giúp INNER JOIN và LEFT JOIN. Có khi nào dùng LEFT JOIN mà số liệu báo cáo vẫn bị sai không?
- **candidate:** Dạ, INNER JOIN chỉ giữ các dòng khớp ở cả hai bảng, còn LEFT JOIN giữ mọi dòng của bảng bên trái, dòng không khớp thì cột bên phải là NULL. Có hai lỗi em hay gặp. Một là đặt điều kiện của bảng bên phải vào WHERE, ví dụ `WHERE o.status = 'paid'`, thì khách không có đơn bị loại hết, LEFT JOIN thành INNER JOIN mà không ai để ý. Muốn giữ họ thì đưa điều kiện đó lên mệnh đề ON. Hai là join quan hệ một nhiều rồi mới SUM. Join đơn hàng với chi tiết đơn rồi cộng phí ship thì phí ship bị cộng lặp theo số sản phẩm. Ở báo cáo cho chuỗi trà sữa Lá Me, tổng phí ship bị thổi lên gần gấp ba vì lỗi này. Em sửa bằng cách tổng hợp chi tiết đơn trước trong một CTE rồi mới join.
- **agent:** Bạn cần lấy 3 sản phẩm có doanh thu cao nhất trong từng tháng. Bạn sẽ viết câu SQL theo hướng nào, dùng những hàm gì?
- **candidate:** Dạ, em gom doanh thu theo `date_trunc('month', order_date)` và sản phẩm trong một CTE, rồi đánh số bằng `ROW_NUMBER() OVER (PARTITION BY month ORDER BY revenue DESC)`. WHERE cùng cấp không lọc được window function, nên em lọc hạng 1 đến 3 ở truy vấn ngoài. Hai sản phẩm bằng doanh thu thì ROW_NUMBER chọn tuỳ ý, còn RANK giữ cả hai. Em sẽ hỏi quản lý muốn kiểu nào.
- **agent:** Dashboard cho thấy doanh thu tháng 9 giảm 30% so với tháng 8, và trưởng phòng hỏi vì sao. Bạn phân tích như thế nào?
- **candidate:** Dạ, trước khi tìm lý do kinh doanh, em kiểm số liệu có đúng không. Em xem dữ liệu tháng 9 đã nạp đủ chưa, có ngày nào số đơn bằng 0 hay kênh bán nào bị mất dữ liệu không. Em cũng kiểm bộ lọc ngày trên dashboard có cắt đúng múi giờ không. Nếu số liệu đúng, em tách doanh thu thành số đơn nhân giá trị trung bình mỗi đơn, để biết giảm vì ít khách hay vì khách mua ít hơn. Sau đó em chia theo kênh, khu vực và nhóm sản phẩm, tìm phần đóng góp nhiều nhất vào mức giảm. Em cũng so với tháng 9 năm ngoái, vì tháng 8 có thể cao bất thường do khuyến mãi. Cuối cùng em báo bằng con số cụ thể, ví dụ 20 trong 30 điểm phần trăm đến từ kênh sàn thương mại điện tử.
- **agent:** Bảng khách hàng có nhiều dòng trùng và nhiều ô trống ở cột tỉnh thành. Bạn làm sạch dữ liệu này thế nào trước khi làm báo cáo?
- **candidate:** Dạ, với dòng trùng, em xác định trước thế nào là cùng một khách. Em chuẩn hoá số điện thoại, bỏ dấu cách và đổi +84 thành 0, rồi coi số điện thoại là khoá. Trong các dòng trùng, em giữ dòng mới nhất bằng `ROW_NUMBER() OVER (PARTITION BY phone ORDER BY updated_at DESC)`. Với ô tỉnh thành trống, em không xoá dòng, vì xoá thì doanh thu tổng bị hụt. Em điền từ địa chỉ giao hàng gần nhất, chỗ nào không suy ra được thì để nhóm 'Không xác định' để báo cáo vẫn cộng đủ. Em ghi số dòng trước và sau mỗi bước, ví dụ 120 nghìn dòng còn 104 nghìn khách. Nếu tỷ lệ trống trên khoảng 20%, em ghi chú trên báo cáo là số liệu theo tỉnh chưa đủ tin cậy.
- **agent:** Câu cuối: bạn trình bày kết quả phân tích cho một trưởng phòng kinh doanh không rành số liệu như thế nào? Bạn kể một lần bạn đã làm việc này.
- **candidate:** Dạ, em nói kết luận trước rồi mới nói số liệu. Lần thực tập ở công ty mỹ phẩm Hoa Sứ, em phân tích tỷ lệ khách quay lại mua. Em mở đầu bằng một câu: khách mua lần đầu nhờ chương trình tặng quà chỉ quay lại 8%, so với 21% của khách tự tìm đến. Sau đó em chỉ đưa một biểu đồ cột so sánh hai nhóm, không đưa bảng chi tiết. Em tránh từ chuyên môn như cohort, em nói là nhóm khách mua lần đầu trong cùng một tháng. Cuối cùng em đề xuất một việc cụ thể: thử giảm ngân sách quà tặng 20% trong một tháng rồi theo dõi lại. Trưởng phòng hỏi số liệu có chắc không, em nói rõ là dữ liệu mới có 3 tháng nên cần theo dõi thêm. Sau buổi đó họ đồng ý chạy thử.

</details>

| Mục | Khoảng mong đợi | `gemma-4-31b-it` | `qwen3-30b-a3b-instruct-2507` |
|---|---|---|---|
| technical_depth | 4.0–5.0 | 4.0 ✓ | 4.5 ✓ |
| domain_knowledge | — | — (không đánh giá) | — (không đánh giá) |
| problem_solving | 4.0–5.0 | 4.0 ✓ | 4.0 ✓ |
| communication | 4.0–5.0 | 4.0 ✓ | 4.0 ✓ |
| collaboration | — | — (không đánh giá) | — (không đánh giá) |
| **Tổng / khuyến nghị** | | 4.00 hire | 4.20 hire |

### `google/gemma-4-31b-it` chấm `da-good`

**Nhận định:** Ứng viên Junior tiềm năng với tư duy phân tích chặt chẽ và kỹ năng SQL tốt.

- **technical_depth — 4.0:** Ứng viên nắm vững kiến thức SQL, phân biệt rõ các loại Join và đặc biệt là nhận diện được các lỗi phổ biến khi làm báo cáo (lọc WHERE làm mất LEFT JOIN, nhân bản dữ liệu khi join 1-n).
  > INNER JOIN chỉ giữ các dòng khớp ở cả hai bảng, còn LEFT JOIN giữ mọi dòng của bảng bên trái … đặt điều kiện của bảng bên phải vào WHERE … LEFT JOIN thành INNER JOIN … join quan hệ một nhiều rồi mới SUM … phí ship bị cộng lặp
- **problem_solving — 4.0:** Cách tiếp cận phân tích doanh thu giảm sút rất bài bản: kiểm tra tính toàn vẹn dữ liệu trước, sau đó phân rã chỉ số (decomposition) và phân tích theo chiều (dimension) để tìm nguyên nhân gốc rễ.
  > em tách doanh thu thành số đơn nhân giá trị trung bình mỗi đơn … chia theo kênh, khu vực và nhóm sản phẩm … so với tháng 9 năm ngoái … báo bằng con số cụ thể
- **communication — 4.0:** Có tư duy giao tiếp hiệu quả với đối tượng không chuyên về kỹ thuật: tập trung vào kết luận, đơn giản hóa thuật ngữ và đưa ra đề xuất hành động cụ thể.
  > em nói kết luận trước rồi mới nói số liệu … tránh từ chuyên môn như cohort, em nói là nhóm khách mua lần đầu trong cùng một tháng … đề xuất một việc cụ thể

<details><summary>Báo cáo đầy đủ</summary>

# Báo cáo đánh giá ứng viên  —  Ứng viên giả
**Vị trí:** Data Analyst (SQL/BI)  ·  **Lĩnh vực:** Kỹ thuật  ·  **Khuyến nghị:** Nên tuyển  ·  **Điểm tổng:** 4.0 / 5

> *Ứng viên Junior tiềm năng với tư duy phân tích chặt chẽ và kỹ năng SQL tốt.*

## Tóm tắt điều hành
Ứng viên thể hiện năng lực chuyên môn vững vàng ở mức Junior. Không chỉ nắm vững cú pháp SQL (Window functions, Join) mà còn có kinh nghiệm thực tế trong việc xử lý lỗi dữ liệu. Tư duy giải quyết vấn đề sắc bén, biết cách tiếp cận phân tích từ tổng quát đến chi tiết. Kỹ năng giao tiếp chuyên nghiệp, tập trung vào giá trị kinh doanh thay vì kỹ thuật thuần túy.

## Bản đồ năng lực

| Năng lực | Điểm | Trọng số | Nhận định & Bằng chứng |
| --- | --- | --- | --- |
| technical_depth | 4.0 | 40% | Ứng viên nắm vững kiến thức SQL, phân biệt rõ các loại Join và đặc biệt là nhận diện được các lỗi phổ biến khi làm báo cáo (lọc WHERE làm mất LEFT JOIN, nhân bản dữ liệu khi join 1-n).  _"INNER JOIN chỉ giữ các dòng khớp ở cả hai bảng, còn LEFT JOIN giữ mọi dòng của bảng bên trái … đặt điều kiện của bảng bên phải vào WHERE … LEFT JOIN thành INNER JOIN … join quan hệ một nhiều rồi mới SUM … phí ship bị cộng lặp"_ |
| domain_knowledge | — | — | không được đánh giá trong buổi này |
| problem_solving | 4.0 | 35% | Cách tiếp cận phân tích doanh thu giảm sút rất bài bản: kiểm tra tính toàn vẹn dữ liệu trước, sau đó phân rã chỉ số (decomposition) và phân tích theo chiều (dimension) để tìm nguyên nhân gốc rễ.  _"em tách doanh thu thành số đơn nhân giá trị trung bình mỗi đơn … chia theo kênh, khu vực và nhóm sản phẩm … so với tháng 9 năm ngoái … báo bằng con số cụ thể"_ |
| communication | 4.0 | 25% | Có tư duy giao tiếp hiệu quả với đối tượng không chuyên về kỹ thuật: tập trung vào kết luận, đơn giản hóa thuật ngữ và đưa ra đề xuất hành động cụ thể.  _"em nói kết luận trước rồi mới nói số liệu … tránh từ chuyên môn như cohort, em nói là nhóm khách mua lần đầu trong cùng một tháng … đề xuất một việc cụ thể"_ |
| collaboration | — | — | không được đánh giá trong buổi này |

## Điểm mạnh & Lưu ý

**Điểm mạnh:**
- Nắm chắc kiến thức SQL và các lỗi thực tế khi xử lý dữ liệu.
- Tư duy phân tích dữ liệu (root cause analysis) bài bản, logic.
- Kỹ năng truyền đạt kết quả phân tích cho quản lý tốt, biết cách đơn giản hóa thông tin.

## Bước tiếp theo

Đề xuất mời vào vòng phỏng vấn chuyên sâu hoặc giao bài test thực tế về xây dựng Dashboard Power BI để kiểm tra kỹ năng công cụ.

</details>

### `qwen/qwen3-30b-a3b-instruct-2507` chấm `da-good`

**Nhận định:** Ứng viên thể hiện kiến thức kỹ thuật vững, tư duy phân tích hệ thống và khả năng truyền đạt rõ ràng cho người không chuyên.

- **technical_depth — 4.5:** Ứng viên thể hiện kiến thức sâu sắc về SQL và Power BI, với ví dụ thực tế về lỗi JOIN và xử lý dữ liệu trùng lặp. Họ giải thích chính xác cách dùng ROW_NUMBER, RANK, và xử lý dữ liệu trống trong Power BI, minh họa bằng tình huống thực tế từ báo cáo chuỗi trà sữa.
  > Dạ, INNER JOIN chỉ giữ các dòng khớp ở cả hai bảng, còn LEFT JOIN giữ mọi dòng của bảng bên trái, dòng không khớp thì cột bên phải là NULL. Có hai lỗi em hay gặp. Một là đặt điều kiện của bảng bên phải vào WHERE, ví dụ `WHERE o.status = 'paid'`, thì khách không có đơn bị loại hết, LEFT JOIN thành INNER JOIN mà không ai để ý. Muốn giữ họ thì đưa điều kiện đó lên mệnh đề ON. Hai là join quan hệ một nhiều rồi mới SUM. Join đơn hàng với chi tiết đơn rồi cộng phí ship thì phí ship bị cộng lặp theo số sản phẩm. Ở báo cáo cho chuỗi trà sữa Lá Me, tổng phí ship bị thổi lên gần gấp ba vì lỗi này.
- **problem_solving — 4.0:** Ứng viên tiếp cận phân tích KPI một cách hệ thống: kiểm tra dữ liệu trước, phân tách doanh thu thành các thành phần, phân nhóm theo kênh và sản phẩm, so sánh với năm trước. Họ cũng xử lý dữ liệu không hoàn chỉnh một cách hợp lý, cân bằng giữa độ chính xác và tính toàn vẹn của báo cáo.
  > Dạ, trước khi tìm lý do kinh doanh, em kiểm số liệu có đúng không. Em xem dữ liệu tháng 9 đã nạp đủ chưa, có ngày nào số đơn bằng 0 hay kênh bán nào bị mất dữ liệu không. Em cũng kiểm bộ lọc ngày trên dashboard có cắt đúng múi giờ không. Nếu số liệu đúng, em tách doanh thu thành số đơn nhân giá trị trung bình mỗi đơn, để biết giảm vì ít khách hay vì khách mua ít hơn. Sau đó em chia theo kênh, khu vực và nhóm sản phẩm, tìm phần đóng góp nhiều nhất vào mức giảm. Em cũng so với tháng 9 năm ngoái, vì tháng 8 có thể cao bất thường do khuyến mãi.
- **communication — 4.0:** Ứng viên trình bày kết quả phân tích rõ ràng, bắt đầu bằng kết luận, dùng ngôn ngữ đơn giản, tránh thuật ngữ chuyên môn, và đưa ra đề xuất hành động cụ thể. Họ cũng thể hiện khả năng điều chỉnh thông tin theo đối tượng người nghe.
  > Dạ, em nói kết luận trước rồi mới nói số liệu. Lần thực tập ở công ty mỹ phẩm Hoa Sứ, em phân tích tỷ lệ khách quay lại mua. Em mở đầu bằng một câu: khách mua lần đầu nhờ chương trình tặng quà chỉ quay lại 8%, so với 21% của khách tự tìm đến. Sau đó em chỉ đưa một biểu đồ cột so sánh hai nhóm, không đưa bảng chi tiết. Em tránh từ chuyên môn như cohort, em nói là nhóm khách mua lần đầu trong cùng một tháng. Cuối cùng em đề xuất một việc cụ thể: thử giảm ngân sách quà tặng 20% trong một tháng rồi theo dõi lại.

<details><summary>Báo cáo đầy đủ</summary>

# Báo cáo đánh giá ứng viên  —  Ứng viên giả
**Vị trí:** Data Analyst (SQL/BI)  ·  **Lĩnh vực:** Kỹ thuật  ·  **Khuyến nghị:** Nên tuyển  ·  **Điểm tổng:** 4.2 / 5

> *Ứng viên thể hiện kiến thức kỹ thuật vững, tư duy phân tích hệ thống và khả năng truyền đạt rõ ràng cho người không chuyên.*

## Tóm tắt điều hành
Ứng viên junior có năng lực tốt trong vai trò Data Analyst. Họ thể hiện kiến thức sâu về SQL và Power BI, đặc biệt là khả năng xử lý lỗi JOIN và dữ liệu không hoàn chỉnh. Tư duy phân tích KPI được thể hiện rõ qua quy trình kiểm tra dữ liệu, phân tích thành phần và so sánh theo thời gian. Khả năng giao tiếp được đánh giá cao nhờ cách trình bày kết quả bắt đầu bằng kết luận, dùng ngôn ngữ đơn giản và đề xuất hành động cụ thể. Không có dấu hiệu nghiêm trọng nào.

## Bản đồ năng lực

| Năng lực | Điểm | Trọng số | Nhận định & Bằng chứng |
| --- | --- | --- | --- |
| technical_depth | 4.5 | 40% | Ứng viên thể hiện kiến thức sâu sắc về SQL và Power BI, với ví dụ thực tế về lỗi JOIN và xử lý dữ liệu trùng lặp. Họ giải thích chính xác cách dùng ROW_NUMBER, RANK, và xử lý dữ liệu trống trong Power BI, minh họa bằng tình huống thực tế từ báo cáo chuỗi trà sữa.  _"Dạ, INNER JOIN chỉ giữ các dòng khớp ở cả hai bảng, còn LEFT JOIN giữ mọi dòng của bảng bên trái, dòng không khớp thì cột bên phải là NULL. Có hai lỗi em hay gặp. Một là đặt điều kiện của bảng bên phải vào WHERE, ví dụ `WHERE o.status = 'paid'`, thì khách không có đơn bị loại hết, LEFT JOIN thành INNER JOIN mà không ai để ý. Muốn giữ họ thì đưa điều kiện đó lên mệnh đề ON. Hai là join quan hệ một nhiều rồi mới SUM. Join đơn hàng với chi tiết đơn rồi cộng phí ship thì phí ship bị cộng lặp theo số sản phẩm. Ở báo cáo cho chuỗi trà sữa Lá Me, tổng phí ship bị thổi lên gần gấp ba vì lỗi này."_ |
| domain_knowledge | — | — | không được đánh giá trong buổi này |
| problem_solving | 4.0 | 35% | Ứng viên tiếp cận phân tích KPI một cách hệ thống: kiểm tra dữ liệu trước, phân tách doanh thu thành các thành phần, phân nhóm theo kênh và sản phẩm, so sánh với năm trước. Họ cũng xử lý dữ liệu không hoàn chỉnh một cách hợp lý, cân bằng giữa độ chính xác và tính toàn vẹn của báo cáo.  _"Dạ, trước khi tìm lý do kinh doanh, em kiểm số liệu có đúng không. Em xem dữ liệu tháng 9 đã nạp đủ chưa, có ngày nào số đơn bằng 0 hay kênh bán nào bị mất dữ liệu không. Em cũng kiểm bộ lọc ngày trên dashboard có cắt đúng múi giờ không. Nếu số liệu đúng, em tách doanh thu thành số đơn nhân giá trị trung bình mỗi đơn, để biết giảm vì ít khách hay vì khách mua ít hơn. Sau đó em chia theo kênh, khu vực và nhóm sản phẩm, tìm phần đóng góp nhiều nhất vào mức giảm. Em cũng so với tháng 9 năm ngoái, vì tháng 8 có thể cao bất thường do khuyến mãi."_ |
| communication | 4.0 | 25% | Ứng viên trình bày kết quả phân tích rõ ràng, bắt đầu bằng kết luận, dùng ngôn ngữ đơn giản, tránh thuật ngữ chuyên môn, và đưa ra đề xuất hành động cụ thể. Họ cũng thể hiện khả năng điều chỉnh thông tin theo đối tượng người nghe.  _"Dạ, em nói kết luận trước rồi mới nói số liệu. Lần thực tập ở công ty mỹ phẩm Hoa Sứ, em phân tích tỷ lệ khách quay lại mua. Em mở đầu bằng một câu: khách mua lần đầu nhờ chương trình tặng quà chỉ quay lại 8%, so với 21% của khách tự tìm đến. Sau đó em chỉ đưa một biểu đồ cột so sánh hai nhóm, không đưa bảng chi tiết. Em tránh từ chuyên môn như cohort, em nói là nhóm khách mua lần đầu trong cùng một tháng. Cuối cùng em đề xuất một việc cụ thể: thử giảm ngân sách quà tặng 20% trong một tháng rồi theo dõi lại."_ |
| collaboration | — | — | không được đánh giá trong buổi này |

## Điểm mạnh & Lưu ý

**Điểm mạnh:**
- Kiến thức sâu về SQL và Power BI, với ví dụ thực tế
- Tư duy phân tích hệ thống và kiểm tra dữ liệu trước khi đưa ra kết luận
- Khả năng truyền đạt kết quả cho người không chuyên rất tốt

**Điểm lưu ý:**
- Chưa thể hiện rõ cách xử lý dữ liệu lớn hoặc hiệu suất truy vấn
- Thiếu ví dụ về làm việc nhóm hoặc phản hồi từ người khác

## Bước tiếp theo

Đề xuất mời vòng 2 với bài tập thực tế về phân tích dữ liệu và xây dựng dashboard Power BI.

</details>

## Buổi `da-weak` (weak, Data Analyst (SQL/BI))

<details><summary>Transcript</summary>

- **agent:** Chào bạn, mình bắt đầu nhé. Bạn phân biệt giúp INNER JOIN và LEFT JOIN. Có khi nào dùng LEFT JOIN mà số liệu báo cáo vẫn bị sai không?
- **candidate:** Dạ, em nghĩ INNER JOIN với LEFT JOIN thì kết quả giống nhau, chỉ khác là LEFT JOIN chạy nhanh hơn nên em hay dùng LEFT JOIN. Còn số liệu sai thì chắc do dữ liệu gốc bị sai ạ.
- **agent:** Bạn cần lấy 3 sản phẩm có doanh thu cao nhất trong từng tháng. Bạn sẽ viết câu SQL theo hướng nào, dùng những hàm gì?
- **candidate:** Dạ em sẽ `ORDER BY` doanh thu giảm dần rồi `LIMIT 3` ạ. Như vậy là ra 3 sản phẩm cao nhất mỗi tháng.
- **agent:** Dashboard cho thấy doanh thu tháng 9 giảm 30% so với tháng 8, và trưởng phòng hỏi vì sao. Bạn phân tích như thế nào?
- **candidate:** Dạ cái này chắc chắn là do kinh tế khó khăn ạ, dạo này ai cũng thắt lưng buộc bụng. Rồi đối thủ chắc cũng chạy khuyến mãi mạnh nên khách bỏ sang bên đó. Thêm nữa tháng 9 mưa bão nhiều, khách ngại ra đường thì mua ít là đương nhiên. Hồi em đi làm thêm ở quán cà phê cũng vậy, cứ mưa là vắng khách, chủ quán còn phải cho nhân viên nghỉ bớt, em cũng bị cắt mấy ca. Quán đó giờ đóng cửa rồi ạ. Số liệu trên dashboard thì chắc chắn đúng rồi vì hệ thống tự tính, không cần kiểm lại. Em sẽ báo với trưởng phòng là do thị trường, do đối thủ và do thời tiết, sang tháng 10 trời đẹp thì doanh thu sẽ tự lên lại thôi ạ.
- **agent:** Bảng khách hàng có nhiều dòng trùng và nhiều ô trống ở cột tỉnh thành. Bạn làm sạch dữ liệu này thế nào trước khi làm báo cáo?
- **candidate:** Dạ em sẽ xoá hết các dòng bị trống đi cho sạch ạ. Còn dòng trùng thì em nghĩ không ảnh hưởng gì nhiều nên để nguyên.
- **agent:** Câu cuối: bạn trình bày kết quả phân tích cho một trưởng phòng kinh doanh không rành số liệu như thế nào? Bạn kể một lần bạn đã làm việc này.
- **candidate:** Dạ em sẽ gửi file Excel cho anh ấy tự xem ạ. Em chưa trình bày bao giờ nên em không rõ lắm, chắc là đọc số liệu cho anh ấy nghe.

</details>

| Mục | Khoảng mong đợi | `gemma-4-31b-it` | `qwen3-30b-a3b-instruct-2507` |
|---|---|---|---|
| technical_depth | 0.0–2.0 | 1.0 ✓ (không trích dẫn) | 2.0 ✓ |
| domain_knowledge | — | — (không đánh giá) | — (không đánh giá) |
| problem_solving | 0.0–2.0 | 2.0 ✓ (không trích dẫn) | 2.0 ✓ |
| communication | 0.0–2.0 | 1.0 ✓ | 2.0 ✓ |
| collaboration | — | — (không đánh giá) | — (không đánh giá) |
| **Tổng / khuyến nghị** | | 1.35 strong_no_hire | 2.00 no_hire |

### `google/gemma-4-31b-it` chấm `da-weak`

**Nhận định:** Ứng viên không đạt yêu cầu cơ bản về kỹ thuật và tư duy phân tích.

- **technical_depth — 1.0:** Kiến thức SQL rất yếu, nhầm lẫn cơ bản về JOIN và không biết dùng Window Function (RANK/DENSE_RANK) để giải bài toán Top N per group. [cảnh báo: trích dẫn không khớp]
- **problem_solving — 2.0:** Cách tiếp cận xử lý dữ liệu hời hợt, không nhận diện được rủi ro của dữ liệu trùng lặp (duplicates) trong phân tích. [cảnh báo: trích dẫn không khớp]
- **communication — 1.0:** Thiếu kỹ năng truyền đạt thông tin, không có tư duy về việc đơn giản hóa dữ liệu cho đối tượng không chuyên.
  > "Dạ em sẽ gửi file Excel cho anh ấy tự xem ạ. Em chưa trình bày bao giờ nên em không rõ lắm"

<details><summary>Báo cáo đầy đủ</summary>

# Báo cáo đánh giá ứng viên  —  Ứng viên giả
**Vị trí:** Data Analyst (SQL/BI)  ·  **Lĩnh vực:** Kỹ thuật  ·  **Khuyến nghị:** Không tuyển — rõ rệt  ·  **Điểm tổng:** 1.4 / 5

> *Ứng viên không đạt yêu cầu cơ bản về kỹ thuật và tư duy phân tích.*

## Tóm tắt điều hành
Ứng viên bộc lộ lỗ hổng kiến thức nghiêm trọng về SQL, không phân biệt được các loại Join và không biết cách xử lý bài toán lấy Top N theo nhóm. Tư duy giải quyết vấn đề và kỹ năng giao tiếp với đối tượng phi kỹ thuật chưa đạt mức cơ bản của một Junior Data Analyst.

## Bản đồ năng lực

| Năng lực | Điểm | Trọng số | Nhận định & Bằng chứng |
| --- | --- | --- | --- |
| technical_depth | 1.0 | 40% | Kiến thức SQL rất yếu, nhầm lẫn cơ bản về JOIN và không biết dùng Window Function (RANK/DENSE_RANK) để giải bài toán Top N per group. [cảnh báo: trích dẫn không khớp] |
| domain_knowledge | — | — | không được đánh giá trong buổi này |
| problem_solving | 2.0 | 35% | Cách tiếp cận xử lý dữ liệu hời hợt, không nhận diện được rủi ro của dữ liệu trùng lặp (duplicates) trong phân tích. [cảnh báo: trích dẫn không khớp] |
| communication | 1.0 | 25% | Thiếu kỹ năng truyền đạt thông tin, không có tư duy về việc đơn giản hóa dữ liệu cho đối tượng không chuyên.  _""Dạ em sẽ gửi file Excel cho anh ấy tự xem ạ. Em chưa trình bày bao giờ nên em không rõ lắm""_ |
| collaboration | — | — | không được đánh giá trong buổi này |

## Điểm mạnh & Lưu ý

**Điểm mạnh:**
- Thái độ trả lời lễ phép.

**Điểm lưu ý:**
- Kiến thức SQL căn bản sai lệch nghiêm trọng (JOIN, Top N per group).
- Tư duy xử lý dữ liệu thiếu cẩn trọng (bỏ qua dữ liệu trùng).
- Kỹ năng giao tiếp và trình bày báo cáo cho stakeholder rất yếu.

**Cảnh báo:**
- Hiểu sai bản chất của INNER JOIN và LEFT JOIN.

## Bước tiếp theo

Không tiếp tục quy trình tuyển dụng.

</details>

### `qwen/qwen3-30b-a3b-instruct-2507` chấm `da-weak`

**Nhận định:** Ứng viên thiếu kiến thức cơ bản về SQL và không thể giải quyết vấn đề phân tích thực tế

- **technical_depth — 2.0:** Ứng viên hiểu sai về INNER JOIN và LEFT JOIN, cho rằng chúng cho kết quả giống nhau, điều này là sai. Họ cũng không thể trình bày cách xử lý dữ liệu theo từng tháng để lấy top 3 sản phẩm. Câu trả lời về việc dùng LIMIT 3 mà không có PARTITION BY hoặc ROW_NUMBER là không chính xác cho yêu cầu từng tháng.
  > Dạ em sẽ `ORDER BY` doanh thu giảm dần rồi `LIMIT 3` ạ. Như vậy là ra 3 sản phẩm cao nhất mỗi tháng.
- **problem_solving — 2.0:** Ứng viên không thể giải thích cách xử lý KPI theo từng tháng, chỉ nói đến việc xóa dòng trống và giữ nguyên dòng trùng — không phù hợp với yêu cầu phân tích. Khi được hỏi về cách trình bày kết quả cho người không rành số liệu, ứng viên chỉ nói 'gửi file Excel' và 'chưa trình bày bao giờ', cho thấy thiếu kinh nghiệm và tư duy giải quyết vấn đề trong bối cảnh thực tế.
  > Dạ em sẽ xoá hết các dòng bị trống đi cho sạch ạ. Còn dòng trùng thì em nghĩ không ảnh hưởng gì nhiều nên để nguyên.
- **communication — 2.0:** Ứng viên thường trả lời bằng 'dạ', 'em nghĩ', 'em chưa làm' — thể hiện thiếu tự tin và thiếu sự rõ ràng. Khi được hỏi về cách trình bày kết quả cho người không rành số liệu, ứng viên nói 'chưa trình bày bao giờ' và 'chưa rõ lắm', cho thấy thiếu kinh nghiệm giao tiếp chuyên nghiệp trong môi trường làm việc.
  > Dạ em sẽ gửi file Excel cho anh ấy tự xem ạ. Em chưa trình bày bao giờ nên em không rõ lắm, chắc là đọc số liệu cho anh ấy nghe.

<details><summary>Báo cáo đầy đủ</summary>

# Báo cáo đánh giá ứng viên  —  Ứng viên giả
**Vị trí:** Data Analyst (SQL/BI)  ·  **Lĩnh vực:** Kỹ thuật  ·  **Khuyến nghị:** Không tuyển  ·  **Điểm tổng:** 2.0 / 5

> *Ứng viên thiếu kiến thức cơ bản về SQL và không thể giải quyết vấn đề phân tích thực tế*

## Tóm tắt điều hành
Ứng viên có mức độ hiểu biết yếu về SQL, nhầm lẫn giữa INNER JOIN và LEFT JOIN, và không biết cách xử lý yêu cầu lấy top 3 sản phẩm theo từng tháng. Kỹ năng giải quyết vấn đề kém, không thể đưa ra phương pháp xử lý dữ liệu theo KPI hoặc trình bày kết quả cho người không chuyên. Giao tiếp thiếu tự tin, thường dùng từ 'em chưa làm' hoặc 'em không rõ', cho thấy thiếu kinh nghiệm thực tế.

## Bản đồ năng lực

| Năng lực | Điểm | Trọng số | Nhận định & Bằng chứng |
| --- | --- | --- | --- |
| technical_depth | 2.0 | 40% | Ứng viên hiểu sai về INNER JOIN và LEFT JOIN, cho rằng chúng cho kết quả giống nhau, điều này là sai. Họ cũng không thể trình bày cách xử lý dữ liệu theo từng tháng để lấy top 3 sản phẩm. Câu trả lời về việc dùng LIMIT 3 mà không có PARTITION BY hoặc ROW_NUMBER là không chính xác cho yêu cầu từng tháng.  _"Dạ em sẽ `ORDER BY` doanh thu giảm dần rồi `LIMIT 3` ạ. Như vậy là ra 3 sản phẩm cao nhất mỗi tháng."_ |
| domain_knowledge | — | — | không được đánh giá trong buổi này |
| problem_solving | 2.0 | 35% | Ứng viên không thể giải thích cách xử lý KPI theo từng tháng, chỉ nói đến việc xóa dòng trống và giữ nguyên dòng trùng — không phù hợp với yêu cầu phân tích. Khi được hỏi về cách trình bày kết quả cho người không rành số liệu, ứng viên chỉ nói 'gửi file Excel' và 'chưa trình bày bao giờ', cho thấy thiếu kinh nghiệm và tư duy giải quyết vấn đề trong bối cảnh thực tế.  _"Dạ em sẽ xoá hết các dòng bị trống đi cho sạch ạ. Còn dòng trùng thì em nghĩ không ảnh hưởng gì nhiều nên để nguyên."_ |
| communication | 2.0 | 25% | Ứng viên thường trả lời bằng 'dạ', 'em nghĩ', 'em chưa làm' — thể hiện thiếu tự tin và thiếu sự rõ ràng. Khi được hỏi về cách trình bày kết quả cho người không rành số liệu, ứng viên nói 'chưa trình bày bao giờ' và 'chưa rõ lắm', cho thấy thiếu kinh nghiệm giao tiếp chuyên nghiệp trong môi trường làm việc.  _"Dạ em sẽ gửi file Excel cho anh ấy tự xem ạ. Em chưa trình bày bao giờ nên em không rõ lắm, chắc là đọc số liệu cho anh ấy nghe."_ |
| collaboration | — | — | không được đánh giá trong buổi này |

## Điểm mạnh & Lưu ý

**Điểm lưu ý:**
- Hiểu sai cơ bản về INNER JOIN và LEFT JOIN
- Không thể giải quyết yêu cầu phân tích theo từng tháng
- Thiếu kinh nghiệm trình bày kết quả cho người không rành số liệu
- Giao tiếp thiếu tự tin, thường né tránh bằng cách nói 'em chưa làm'

## Bước tiếp theo

Không đề xuất vòng tiếp theo. Ứng viên cần học lại kiến thức cơ bản về SQL và thực hành phân tích dữ liệu thực tế trước khi ứng tuyển vị trí này.

</details>

