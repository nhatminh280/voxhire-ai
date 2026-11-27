"""Đếm số giá trị JSON của một văn bản MÀ KHÔNG parse nó. Chỉ stdlib (Task 6 và harness có thể import mà không cần gì thêm).

`count_json_values(data) = data.count(",") + data.count("[") + data.count("{")` (data là bytes hoặc str): mỗi phần tử của list / dict đứng sau một `[`, `{` hoặc `,`
nên đây là cận trên theo số phần tử, không phụ thuộc hình dạng. Lý do tồn tại: bộ nhớ khi parse tỉ lệ với SỐ GIÁ TRỊ chứ không với số byte (`[],` là 3 byte cho 2 giá trị
tốn ~140 byte; một list số nguyên 1 chữ số là 2 byte cho 1 giá trị tốn 8 byte), nên một trần byte đơn thuần không giữ được bộ nhớ.

Hai ngân sách dùng cùng một quy tắc, đo trên toàn đường /run (đỉnh RSS ~72 byte mỗi giá trị trong trường hợp xấu nhất; xem README, "Bộ nhớ của API"):
  MAX_BODY_VALUES    body của một request `/run` (đếm TRƯỚC khi parse)
  MAX_OUTPUT_VALUES  tổng các giá trị trong mọi `{"value": ...}` ứng viên trả về cho MỘT request (đếm TRƯỚC khi giải mã từng test)
Bộ chia lô của Task 6 phải giữ mỗi lô dưới MAX_BODY_VALUES bằng chính hàm này (không tự đếm theo byte).
"""

MAX_BODY_VALUES = 4_000_000
MAX_OUTPUT_VALUES = 4_000_000


def count_json_values(data: "bytes | str") -> int:
    if isinstance(data, str):
        return data.count(",") + data.count("[") + data.count("{")
    return data.count(b",") + data.count(b"[") + data.count(b"{")
