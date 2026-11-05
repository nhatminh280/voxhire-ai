# Bộ ghi âm đo lớp sửa lỗi ASR

Bộ đo chính cho `ai-services/__document__/asr-sua-loi/thiet-ke.md` (mục 2): 3 người trong team đọc cùng 40 câu tiếng Việt chen thuật ngữ IT. Nhãn thuật ngữ biết chắc vì câu do nhóm tự soạn. Thư mục này chỉ chứa **dữ liệu và hướng dẫn**, không có code sản phẩm.

## File

| File | Nội dung |
|---|---|
| `cau-ghi-am.jsonl` | 40 câu, mỗi dòng một JSON: `id` (`s01`..`s40`), `text` (câu chuẩn, thuật ngữ viết đúng), `terms` (các cụm thuật ngữ, đúng nguyên văn trong `text`), `profile` (hồ sơ JD/CV giả định), `kind` |
| `profiles.json` | 5 hồ sơ giả định (`p01`..`p05`): `jd_text`, `cv_fields` (cùng dạng `summary`/`skills`/`experience`/`education` mà adapter VoxHire đọc), `vocabulary_realistic` |
| `HUONG-DAN-GHI-AM.md` | Hướng dẫn cho người ghi âm và danh sách câu để in (4 trang x 10 câu) |
| `check_kit.py` | Kiểm tra nhanh: `python3 check_kit.py` |

`kind`: `term` (1 thuật ngữ, 4 câu), `multi_term` (từ 2 thuật ngữ, 20), `short` (câu trả lời ngắn, 5), `negation` (nghĩa đảo nếu mất chữ phủ định, 5), `trap` (có từ tiếng Việt thật nghe giống thuật ngữ, **không được sửa**: "bản đồ", "cát", "cà phê", "nốt", "đốc công", "rát", 6).

`terms` dùng được với cách chấm của benchmark STT (`evaluation/stt/score.py`, `cs_stats`): chuẩn hoá bằng `normalize()` rồi tìm cụm token trong chữ máy trả. Check script kiểm đúng điều này.

## Từ vựng khi đo

`vocabulary_realistic` của mỗi hồ sơ chỉ gồm thuật ngữ có trong `jd_text` hoặc `cv_fields`, **không lấy từ đáp án**: khoảng 70% thuật ngữ xuất hiện trong câu có mặt trong từ vựng (30% bị thiếu, mô phỏng JD/CV không liệt kê hết) và có 4 đến 6 thuật ngữ thừa không câu nào dùng. Từ vựng của một câu = `vocabulary_realistic` của `profile` của câu đó.

## Âm thanh

Chép file ghi âm (`<nguoi>_<id>.m4a|wav`, ví dụ `nguoi1_s01.m4a`) vào `ai-services/evaluation/asr_fix/data/`. Thư mục `data/` và `runs/` bị bỏ qua bởi `ai-services/evaluation/asr_fix/.gitignore`: **không commit âm thanh và transcript máy**. Người nói chỉ dùng mã `nguoi1`..`nguoi3`, không dùng tên thật.

## Giấy phép

Toàn bộ câu, JD và CV giả định do nhóm tự soạn (không sao chép từ bộ dữ liệu ngoài), dùng được trong đồ án và trong repo. Âm thanh là giọng của các thành viên, dùng riêng cho benchmark theo lời cam kết trong hướng dẫn.
