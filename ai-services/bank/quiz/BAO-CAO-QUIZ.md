# BÁO CÁO kho quiz (17/11/2026)

150 câu trắc nghiệm song ngữ (en + vi), 4 phương án, đúng một đáp án; trải 12 mảng CS + thuật toán (người dùng chốt 17/11). Nguồn:
`bank/quiz/<area>.json`. Kiểm: `bank.cli quiz-check`; xuất team: `bank.cli export-team` → `quiz.json` (2 item / câu).

| Mảng | Số câu | easy / medium / hard | id | Giải mù khớp đáp án (en + vi) |
|---|---|---|---|---|
| algorithms | 30 | 10 / 10 / 10 | q-0001–q-0030 | 60/60 |
| data-structures | 20 | 7 / 7 / 6 | q-0031–q-0050 | 40/40 |
| databases | 15 | 5 / 5 / 5 | q-0051–q-0065 | 30/30 |
| oop-design | 12 | 4 / 4 / 4 | q-0066–q-0077 | 24/24 |
| operating-systems | 12 | 4 / 4 / 4 | q-0078–q-0089 | 24/24 |
| networking | 12 | 4 / 4 / 4 | q-0090–q-0101 | 24/24 |
| web-apis | 10 | 4 / 3 / 3 | q-0102–q-0111 | 20/20 |
| software-engineering | 10 | 4 / 3 / 3 | q-0112–q-0121 | 20/20 |
| concurrency | 8 | 3 / 3 / 2 | q-0122–q-0129 | 16/16 |
| security | 8 | 3 / 3 / 2 | q-0130–q-0137 | 16/16 |
| system-design | 8 | 2 / 3 / 3 | q-0138–q-0145 | 16/16 |
| programming-languages | 5 | 2 / 2 / 1 | q-0146–q-0150 | 10/10 |
| **Tổng** | **150** | **52 / 51 / 47** | q-0001–q-0150 | **300/300** |

Phân bố đáp án: A 39 / B 37 / C 39 / D 35.

## Quy trình kiểm (spec §8) và tỉ lệ loại ở từng bước

| Bước | Cách làm | Bị loại / phải sửa |
|---|---|---|
| 1. Tác giả | Claude Opus, một agent mỗi mảng; đoạn code trong đề được tác giả chạy thật (Python 3, Node, JDK 21, SQLite) khi có output | — |
| 2. Validator | `quiz-check`: schema, 4 phương án khác nhau mỗi ngôn ngữ, đáp án A–D, level khớp độ khó, không "all/none of the above" (en + vi), khối code giống hệt en/vi, id duy nhất | 0 |
| 3. Giải mù 2 mô hình khác tầng | Sonnet giải bản en, Haiku giải bản vi, không thấy đáp án; mỗi câu còn hỏi "có phương án nào khác cũng đúng / câu có mơ hồ không" | 0 lệch / 300; 0 câu bị gắn cờ trong file trả lời. 2 nhận xét ngoài file (q-0088: "4 KiB chỉ đúng nếu không tính bảng cấp trên" — đề đã hỏi tổng; q-0100: phương án C sai đơn vị — là phương án nhiễu cố ý) → giữ nguyên |
| 4. Chống trùng | Jaccard trên phần chữ của `prompt.en` (bỏ khối code) ≥ 0,6; câu gần như chỉ có code (< 8 từ chữ) thì so code y hệt | 0 (cặp q-0001 / q-0011 từng bị báo ở 0,67 khi tính cả code mẫu — hai dạng độ phức tạp khác nhau; quy tắc đổi sang chỉ tính phần chữ) |
| 5. Người duyệt | Người dùng xem qua trang xem quiz (song ngữ, lọc theo mảng) | Chốt ngày 17/11/2026, dùng như một bộ data nhỏ; không sửa câu nào |

## Giới hạn / caveat
- Hai mô hình giải mù cùng họ Claude: khớp 100 % **không chứng minh** đáp án đúng (có thể chung điểm mù); chỉ cho thấy câu hỏi không mơ hồ
  với hai mô hình khác tầng. Người dùng đã chốt bộ này như một bộ data nhỏ (17/11/2026); chưa có người duyệt riêng từng câu.
- Tỉ lệ khớp cao cũng gợi ý một phần câu dễ với LLM; độ khó gắn nhãn theo tác giả, chưa đo trên ứng viên thật.
- Một số câu dựa vào ngữ nghĩa cụ thể đã nêu trong đề: PostgreSQL (READ COMMITTED / REPEATABLE READ), Java Memory Model (`volatile`),
  Python 3.12, ES2022.
- Câu và đáp án do Claude viết mới (không chép nguồn có bản quyền); `source.kind = "original"`.
