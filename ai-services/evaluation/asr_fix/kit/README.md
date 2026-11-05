# Bộ ghi âm đo lớp sửa lỗi ASR

Bộ đo chính cho `ai-services/__document__/asr-sua-loi/thiet-ke.md` (mục 2): 3 người trong team đọc cùng 40 câu ngắn và 10 câu trả lời dài (tổng 50 đoạn, khoảng 25 phút) tiếng Việt chen thuật ngữ IT. Nhãn thuật ngữ biết chắc vì câu do nhóm tự soạn. Thư mục này chỉ chứa **dữ liệu và hướng dẫn**, không có code sản phẩm.

## File

| File | Nội dung |
|---|---|
| `cau-ghi-am.jsonl` | 50 dòng, mỗi dòng một JSON: `id` (`s01`..`s40` câu ngắn, `l01`..`l10` câu dài), `text` (câu chuẩn, thuật ngữ viết đúng), `terms` (các cụm thuật ngữ, đúng nguyên văn trong `text`), `profile` (hồ sơ JD/CV giả định), `kind`; riêng câu dài có thêm `question` (câu hỏi phỏng vấn mà đoạn đó trả lời) |
| `profiles.json` | 5 hồ sơ giả định (`p01`..`p05`): `jd_text`, `cv_fields` (cùng dạng `summary`/`skills`/`experience`/`education` mà adapter VoxHire đọc), `vocabulary_realistic` |
| `HUONG-DAN-GHI-AM.md` | Hướng dẫn cho người ghi âm và danh sách câu để in (Phần 1: 4 trang x 10 câu ngắn; Phần 2: 2 trang x 5 câu dài) |
| `check_kit.py` | Kiểm tra nhanh: `python3 check_kit.py`. Với câu dài kiểm thêm: đủ trường kể cả `question`, 60 đến 100 chữ, 4 đến 8 thuật ngữ đúng nguyên văn, tối đa 3 chỗ ngập ngừng, 2 câu mỗi hồ sơ, đủ ca phủ định / từ bẫy / số; và độ phủ từ vựng 60 đến 75% |

`kind` (50 dòng): `term` (1 thuật ngữ, 4 câu), `multi_term` (từ 2 thuật ngữ, 20), `short` (câu trả lời ngắn, 5), `negation` (nghĩa đảo nếu mất chữ phủ định, 5), `trap` (có từ tiếng Việt thật nghe giống thuật ngữ, **không được sửa**: "bản đồ", "cát", "cà phê", "nốt", "đốc công", "rát", 6), `long` (câu trả lời dài 60 đến 100 chữ, 2 câu mỗi hồ sơ, 10).

Câu `long` (`l01`..`l10`): khoảng 30 đến 45 giây nói, 4 đến 8 thuật ngữ khác nhau, có chỗ ngập ngừng tự nhiên ("ừm", "à", "kiểu như", "thì", tối đa 3 chỗ, **tính vào câu chuẩn** nên người đọc phải đọc cả những chữ này). Trong 10 câu: 9 câu có từ phủ định ("không", "chưa") mà mất đi là đảo nghĩa, 4 câu có từ bẫy (`cát` l02, `bản đồ` l03, `nốt` l07, `rát` l10), cả 10 câu có số (phiên bản như Python 3.12, React 18, Kubernetes 1.28, hoặc số lượng) để thử việc "số không bị đổi".

`terms` dùng được với cách chấm của benchmark STT (`evaluation/stt/score.py`, `cs_stats`): chuẩn hoá bằng `normalize()` rồi tìm cụm token trong chữ máy trả. Check script kiểm đúng điều này.

## Từ vựng khi đo

`vocabulary_realistic` của mỗi hồ sơ chỉ gồm thuật ngữ có trong `jd_text` hoặc `cv_fields`, **không lấy từ đáp án**: khoảng 60 đến 75% thuật ngữ xuất hiện trong câu (cả câu ngắn lẫn câu dài) có mặt trong từ vựng (phần còn lại bị thiếu, mô phỏng JD/CV không liệt kê hết) và có ít nhất 2 thuật ngữ thừa không câu nào dùng. Hiện tại: 62 đến 68%, 2 đến 4 thuật ngữ thừa mỗi hồ sơ. `profiles.json` không cần đổi khi thêm câu dài. Từ vựng của một câu = `vocabulary_realistic` của `profile` của câu đó.

## Âm thanh

Chép file ghi âm (`<nguoi>_<id>.m4a|wav`, ví dụ `nguoi1_s01.m4a`) vào `ai-services/evaluation/asr_fix/data/`. Thư mục `data/` và `runs/` bị bỏ qua bởi `ai-services/evaluation/asr_fix/.gitignore`: **không commit âm thanh và transcript máy**. Người nói chỉ dùng mã `nguoi1`..`nguoi3`, không dùng tên thật.

## Giấy phép

Toàn bộ câu, JD và CV giả định do nhóm tự soạn (không sao chép từ bộ dữ liệu ngoài), dùng được trong đồ án và trong repo. Âm thanh là giọng của các thành viên, dùng riêng cho benchmark theo lời cam kết trong hướng dẫn.
