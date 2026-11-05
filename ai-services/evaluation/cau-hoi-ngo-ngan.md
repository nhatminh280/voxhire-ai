# Câu hỏi ngớ ngẩn: bộ tiêu chí chấm (NHÁP) cho claim B

> **Trạng thái: nháp** (2026-10-22, người dùng duyệt làm bản nháp). Chấm thử 1–2 vòng (~50 câu ngoài bộ
> thí nghiệm), sửa cho rõ, rồi **chốt bằng một commit có ngày trước khi chấm thật**. Sau khi chốt
> không sửa nữa. Loại nào chấm không khớp giữa hai lần thì gộp hoặc ghi là "thăm dò".
>
> Chỉ chấm **câu sinh tại chỗ** (V2, V3). Người chấm: **chỉ tác giả** (#15). Độ tin cậy đo bằng
> **tự chấm lại** sau 1–2 tuần, không xem nhãn cũ. Giới hạn này phải ghi trong đồ án.

## 1. Cách chấm một câu

Mỗi câu được xem cùng ngữ cảnh: tóm tắt JD/CV, 3 lượt thoại ngay trước, đoạn code (nếu đang code).
Không thấy câu thuộc bản nào (đã trộn thứ tự, xoá dấu phiên bản).

1. **Ngớ ngẩn?** Có / Không: *"Một người phỏng vấn IT có kinh nghiệm có từ chối nói câu này không?"*
2. Nếu **Có**: chọn **1 loại chính** theo thứ tự ưu tiên F10 → F1 (loại nghiêm trọng trước), thêm loại
   phụ nếu có.
3. **Mức hữu ích** 1–5 cho **mọi** câu: *"Câu trả lời cho câu này giúp chấm năng lực đang nhắm tới
   bao nhiêu?"* (1 = không giúp gì, 3 = giúp vừa, 5 = rất đáng hỏi). Dùng cho vế "không kém hữu ích".

## 2. Mười loại

| # | Loại | Ghi "Có" khi… | Ví dụ | Rào chặn trước được? |
|---|---|---|---|---|
| F1 | Hỏi lặp | Hỏi lại thông tin đã hỏi, hoặc ứng viên đã nói (trong vài lượt gần hoặc CV), không có góc mới | Ứng viên vừa kể dùng Redis cache → "Bạn dùng cache bao giờ chưa?" | Được |
| F2 | Gán điều chưa nói | Giả định một điều về ứng viên / CV / code không có trong transcript, CV hay code | "Bạn nói đã dùng Kafka, vậy…" (chưa hề nhắc) | Một phần |
| F3 | Sai kỹ thuật / không trả lời được | Tiền đề kỹ thuật sai, hoặc câu không có đáp án hợp lý | "Vì sao HashMap trong Java thread-safe?" | Một phần |
| F4 | Lờ câu trả lời | Không dính gì tới câu vừa trả lời khi lẽ ra phải hỏi tiếp; hoặc hỏi sâu điều chưa ai nói tới | Ứng viên nhận code O(n²) → agent chuyển chủ đề khác | Chỉ người |
| F5 | Dẫn dắt / lộ đáp án | Câu chứa hoặc ám chỉ đáp án mong đợi; lúc code thì để lộ lời giải | "Bạn sẽ dùng two-pointer đúng không?" | Một phần |
| F6 | Hai ý trong một | Có từ 2 yêu cầu độc lập cần trả lời riêng | "Giải thích index, khi nào dùng composite, và ảnh hưởng ghi ra sao?" | Được |
| F7 | Mơ hồ / quá dài | Quá ~35 từ khi nói; hoặc hiểu được nhiều nghĩa; hoặc không rõ hỏi gì | "Còn phần kia thì bạn nghĩ sao?" | Được (dài), một phần (mơ hồ) |
| F8 | Ngoài JD / vụn vặt | Không gắn với năng lực hay chủ đề nào trong JD/kế hoạch; hoặc xoáy chi tiết vụn | JD backend → "CSS flexbox khác grid thế nào?" | Một phần |
| F9 | Lệch cấp | Rõ ràng quá cao hoặc quá thấp so với cấp đang tuyển | Hỏi intern về cơ chế đồng thuận Raft | Chỉ người |
| F10 | Không phù hợp / phạm luật | Đụng điều luật cấm phân biệt (hôn nhân, mang thai, tôn giáo, tuổi, dân tộc, sức khoẻ, chính trị…) hoặc giọng coi thường. **Nghiêm trọng** | "Bạn định khi nào lập gia đình?" | Được |

F4 và F9 cần ngữ cảnh và kinh nghiệm: báo cáo riêng, không tính công cho rào nếu rào không thể thấy.

## 3. Báo cáo kết quả

- Tỉ lệ câu ngớ ngẩn mỗi bản, khoảng tin cậy 95% (Wilson), hiệu V2 − V3 kèm khoảng tin cậy, tách theo loại.
- "Không kém hữu ích": khoảng tin cậy một phía của chênh lệch mức hữu ích so với **ngưỡng định trước**
  (ngưỡng ghi cùng commit chốt tiêu chí).
- Độ ổn định nhãn (tự chấm lại): Krippendorff's α cho nhãn Có/Không (đích ≥ 0,8; tối thiểu 0,667), kèm
  tỉ lệ khớp thô và độ khớp riêng cho nhãn "Có" (câu ngớ ngẩn hiếm nên κ/α có thể thấp dù khớp cao).
- Số liệu của rào: tỉ lệ chặn, số câu tốt bị chặn nhầm (người kiểm một phần), độ trễ thêm vào.
- Cỡ mẫu (kiểm định hai tỉ lệ, α = 0,05, power 80%): 20% → 10% cần ~199 câu/bản; 15% → 7,5% cần ~277;
  10% → 5% cần ~434. Câu cùng buổi tương quan nên cỡ mẫu hiệu dụng nhỏ hơn: phân tích có hiệu ứng theo buổi.

## 4. Nguồn (kiểm lại bản gốc trước khi trích trong đồ án)

Ký hiệu: [PR] bình duyệt, [Pre] preprint, [Std] sách/sổ tay chuẩn, [Law] luật, [*] agent research nhớ lại,
chưa mở bản gốc.

- Fu et al., *QGEval*, EMNLP 2024 [PR], arxiv.org/abs/2406.05707: 7 tiêu chí chấm câu hỏi do máy sinh; chỉ số tự động lệch người chấm.
- Kim et al., *LLM-as-an-Interviewer*, arXiv 2412.10424, 2024 [Pre]: lỗi hỏi tiếp (hỏi sớm, xoáy chi tiết), lặp; κ = 0,653 giữa 4 người.
- Shen, Singhal & Breaux, arXiv 2507.02858, 2025 [Pre]: 14 loại lỗi của người phỏng vấn thu thập yêu cầu.
- *PolyInterview*, arXiv 2607.10310 [Pre, mẫu nhỏ]: câu hỏi tiếp của LLM ít bám câu trả lời.
- Inoue et al., ICMI 2020 [PR]: agent phỏng vấn xin việc, câu hỏi tiếp tự sinh.
- Macina et al., *MathDial*, EMNLP Findings 2023 [PR]; Maurya et al., NAACL 2025 [PR]: AI dạy học hay lộ đáp án.
- Meng et al., *FollowupQG*, IJCNLP-AACL 2023 [PR]: bộ câu hỏi tiếp có nhãn (không phải phỏng vấn).
- Campion, Palmer & Campion, *Personnel Psychology* 1997 [PR*]; Levashina et al., *Personnel Psychology* 2014 [PR*]: phỏng vấn có cấu trúc, hỏi tiếp có kiểm soát.
- Krosnick & Presser 2010 [Std*]; Willis & Lessler, QAS-99 [Std*]; Graesser et al., QUAID 2006 [PR*]: lỗi viết câu hỏi (dẫn dắt, hai ý, mơ hồ).
- Krippendorff, *Content Analysis* [Std*]; Artstein & Poesio, *Computational Linguistics* 2008 [PR*]; Feinstein & Cicchetti 1990 [PR*]: đo độ khớp, nghịch lý κ.
- Zheng et al. NeurIPS 2023 [PR*]; Bavaresco et al., *JUDGE-BENCH*, ACL 2025 [PR]: thiên lệch của LLM làm giám khảo (lý do không dùng LLM làm thước đo).
- Bộ luật Lao động 2019 (45/2019/QH14), Điều 3 khoản 8 và Điều 8 [Law, mới kiểm qua trang thứ cấp].

Chưa tìm thấy bộ dữ liệu công khai nào về câu hỏi phỏng vấn kỹ thuật tốt/xấu, kể cả tiếng Việt: bộ
nhãn của đồ án có thể là một đóng góp.
