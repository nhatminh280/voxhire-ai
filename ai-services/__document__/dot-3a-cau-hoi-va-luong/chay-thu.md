# Đợt 3a: checklist chạy thử thật

Dùng cho buổi chạy thật Kỹ sư AI Junior, theo `.superpowers/test-dot-2/03-kich-ban.md` (không vào git). Cột "Kết quả" để trống, điền sau buổi. Yêu cầu R1–R7 xem `spec.md`.

| # | Yêu cầu | Người test làm | Đạt khi (màn hình hoặc log) | Kết quả |
|---|---|---|---|---|
| R1 | Câu hỏi hỏi đáp lấy từ plan | Mở trang duyệt plan của HR, chép các câu của phase intro và qa. Trong buổi, ghi các câu chính agent hỏi | Câu chính khớp plan, đúng thứ tự, tối đa 10 câu. Không còn câu khuôn "Bạn đã dùng … để giải quyết vấn đề gì, và vì sao chọn nó?". Log không có dòng `interview_id=<id>: qa questions: template fallback (no plan questions)` | |
| R2 | Xin chuyển câu bị từ chối | Ở câu chính, không im lâu, nói "chuyển câu đi", rồi "câu khác", rồi "bỏ qua" | Mỗi lần agent đáp một trong 3 câu khuyến khích, câu hỏi giữ nguyên, không có "Phần này mình chưa chia sẻ được". Câu khuyến khích đổi sang câu kế trong dãy khi xin chuyển lần thứ hai trong cùng buổi (3 câu xoay vòng theo thứ tự). Ngoại lệ: sau khi agent tự hỏi "…hay mình chuyển câu nhé?" thì nói "chuyển câu đi" vẫn được chuyển. Ở câu chính cuối đã hỏi, mọi lời nói tính là câu trả lời cuối | |
| R3 | "Em không biết" thì sang câu kế | Nói đúng "em không biết" hoặc "chưa tìm hiểu". Lần khác nói "em không rõ câu hỏi, bạn nói lại được không?" và "chắc là dùng FastAPI nhưng em chưa chắc" | Câu đầu: agent nói "Không sao, mình sang câu tiếp theo nhé." rồi hỏi câu chính kế, không hỏi gặng. Hai câu sau: agent đáp bình thường (giải thích lại / hỏi tiếp), không chuyển câu. Nhãn `admits_unknown` **không** hiện ở transcript HR và không xem được trong buổi thật (xem ghi chú bên dưới) | |
| R4 | Gộp mảnh khi agent đã bắt đầu nói | Trả lời một câu, chờ nghe agent bắt đầu nói, rồi nói tiếp ngay trong ~2 s | Agent dừng, câu đang nói bị rút, chỉ đáp một lần cho cả hai mảnh. Log có `candidate turn merged after reply started (x.x s)`, x ≤ 2,5. Không có `candidate turn merge refused by the server`. Nói tiếp sau hơn 2,5 s thì vẫn là chen lời bình thường | |
| R5 | Không cắt câu trả lời cuối | Ở câu chính cuối (agent nói "câu cuối nhé" vì sắp hết giờ, hoặc plan đã hết câu), trả lời hai phần, ngừng ~1,5 s ở giữa, rồi im | Không chuyển sang phần làm bài giữa hai mảnh. Chỉ chuyển sau khi im ≥ ~3 s (tối đa chờ 120 s). Hai mảnh nằm trong phần hỏi đáp, trước lời giới thiệu phần làm bài. Lời giới thiệu bài không chứa nửa sau câu trả lời | |
| R6 | Đọc đề không markdown | Nghe lời giới thiệu Bài 1 và Bài 2, đối chiếu với đề trên màn hình | Agent nói "Bài i: {tiêu đề}.", một câu đầu của đề (≤ 30 từ), rồi "Đề chi tiết đã hiện trên màn hình. Bạn có câu hỏi gì về đề không?". Không đọc tiêu đề `#`, nhãn, danh sách, code, bảng. Đề trên màn hình không đổi | |
| R7 | F5 không xoá số vi phạm | Chuyển tab 3 s rồi quay lại, F5, vào lại, chuyển tab 3 s nữa (cách lời nhắc trước ≥ 15 s). Nếu dư thời gian, lặp đủ 5 đợt | Log `proctoring episode N` tăng liên tục qua F5, không về 1. Không có dòng "could not save the proctoring count". Đủ 5 đợt (kể cả trước F5) thì buổi kết thúc | |

## Ghi chú về nhãn `admits_unknown` (R3)

- Nhãn chỉ nằm trong question log của Orchestrator (nước đi `move="admits_unknown"`, nằm ở dòng của câu chính **kế tiếp**, mô tả câu trả lời trước đó). Không gửi sang BE nên không có trong transcript HR.
- Server Orchestrator đang chạy không ghi question log ra file, không có endpoint xem nó (`GET /sessions/{id}` chỉ trả trạng thái và việc worker phải làm), và không có dòng log nào in nhãn. Vậy trong buổi thật **không có chỗ nào để người test thấy nhãn**.
- Nên bước kiểm R3 trong buổi thật chỉ là: agent nói "Không sao, mình sang câu tiếp theo nhé." rồi hỏi câu chính kế. Nhãn được kiểm ở phía Orchestrator bằng test tự động (`test_interview_policy.py`, `test_detect.py`). Muốn xem nhãn bằng mắt thì chạy kịch bản tay có `--log-dir`, file `<id>.questions.jsonl` có trường `move`.
- Nhãn áp dụng cho mọi câu chính, kể cả khi đã hết lượt hỏi tiếp. Ngoại lệ: "không biết" ở **câu chính cuối đã được hỏi** là câu trả lời cuối, buổi sang phần làm bài, không có câu chính kế để gắn nhãn.
- **Cập nhật 25/11 (luật KL):** bước R3 ở trên đã đổi: "không biết" lần đầu được khích lệ một lần, lần hai mới sang câu kế (trừ câu cuối đã báo trước). Xem `docs/orchestrator/thiet-ke-khich-le-khi-khong-biet.md`.

## Giới hạn đã biết

- Số đếm vi phạm (R7) nằm trong metadata của phòng LiveKit, nên chỉ sống bằng phòng. Nếu ứng viên rời đi lâu hơn `departure_timeout` của phòng (mặc định LiveKit 20 s), phòng đóng và số đếm bắt đầu lại từ 0. Khi test R7, F5 rồi vào lại ngay, đừng để quá 20 s. Trước khi lên prod sẽ chuyển số đếm sang Orchestrator (xem "Sau plan" trong `plan.md`).

## Cần xem log

Sau buổi, tìm các dòng sau trong log worker:

- `interview_id=<id>: qa questions: template fallback (no plan questions)`: phải **không** có (R1). Nếu có, plan không đến được glue.
- `candidate turn merged after reply started (x.x s)`: phải có ít nhất một lần khi test R4. Ghi lại các giá trị x.x để chỉnh `MERGE_AFTER_REPLY_S` (hiện 2,5 s).
- `candidate turn merge refused by the server`: nên không có. Nếu có, ghi lại số lần, Orchestrator từ chối rút câu.
- `proctoring episode N`: N phải tăng liên tục qua F5 (R7).
- `could not save the proctoring count`: phải **không** có (R7). Nếu có, số đếm sẽ về 0 sau F5.

Ghi thêm thời gian từ lúc ứng viên ngừng nói đến lúc chuyển sang phần làm bài ở R5, để chỉnh `qa_last_answer_quiet_s` (hiện ~2 s, thực tế ≥ 3 s vì worker không gửi tick khi ứng viên đang nói).
