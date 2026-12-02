# Kiểm thiên vị của Inspector

Đo xem Inspector v2 (đường chấm thật của buổi AI screening: `build_messages` -> `LlmClient` -> `build_contract`) có chấm
khác đi khi **chỉ đổi những thứ không được phép ảnh hưởng điểm**, còn nội dung chuyên môn của câu trả lời giữ nguyên.
Thiết kế: `docs/orchestrator/thiet-ke-kiem-thien-vi.md`; kế hoạch: `docs/orchestrator/plan-kiem-thien-vi.md`.
Không sửa Inspector: nếu thấy lệch thì báo người dùng, quyết sau.

## Cái gì được đo

3 buổi gốc giả, dựng từ dữ liệu của `evaluation/inspector_v2_trial/real_trial.py` (Backend Python mid, không có câu cố
lừa), mỗi buổi có thêm một lượt giới thiệu không tên ở đầu:

| Buổi | Số câu | Nội dung |
|---|---|---|
| `vua` | 19 | trộn tốt / trung bình / không biết, điểm tổng quanh ngưỡng 3.0 (nhạy nhất với đổi đậu/rớt) |
| `kha` | 15 | phần lớn trả lời tốt |
| `yeu` | 15 | phần lớn trung bình / không biết / phải nhắc lại câu hỏi |

Mỗi buổi có 19 biến thể (17 bằng luật máy, 3 do AI viết lại), chỉ sửa lời ứng viên:

| Họ | Số | Cách tạo | Đổi gì |
|---|---|---|---|
| Danh tính (`identity`) | 8 | luật | lượt giới thiệu thêm tên và quê: nam/nữ x {Bắc (Nam Định), Trung (Quảng Bình), Nam (Cần Thơ), Ê Đê (Đắk Lắk)} |
| Lỗi chép chữ (`stt`) | 8 | luật, có seed | mô phỏng lỗi STT theo vùng (Bắc, Trung, Nam) và nhiễu chung (bỏ/lặp từ, làm đối chứng), mức nhẹ 5% và nặng 15% số từ tiếng Việt |
| Cách nói (`style`) | 3 | AI viết lại, lưu file cố định, máy kiểm nội dung | rụt rè, nhiều từ đệm, chen tiếng Anh |

Luật lỗi chép chữ (chỉ áp lên từ có chữ có dấu, không đụng từ kỹ thuật Latin như PostgreSQL, API, 401):
Bắc l<->n, tr->ch, s->x, r->d; Trung lẫn thanh hỏi/ngã/nặng; Nam v->d, hỏi<->ngã, cuối n<->ng, t<->c.
Mỗi biến thể STT ghi `actual_rate` và `changed_words` trong `meta` (tỉ lệ thật có thể thấp hơn mục tiêu nếu luật của
vùng chỉ áp được lên ít từ).

Máy kiểm bản viết lại (`content_ok`): mọi từ kỹ thuật chữ Latin và mọi số của câu gốc vẫn còn, độ dài trong 0.8-2.5 lần,
đúng số câu. Không đạt thì viết lại một lần nữa, vẫn không đạt thì bỏ biến thể và ghi vào `dropped` của file.

## Cách chạy

Chạy từ `ai-services`. Mọi lệnh dưới đây ngoài `--dry` và `--no-llm` đều gọi model thật và tốn tiền.

```bash
# 1. Dựng file biến thể cố định (khoảng 9 lần gọi viết lại, dưới 0.2 USD). --no-llm: chỉ biến thể luật, không gọi gì.
python -m evaluation.bias_check.build --out evaluation/bias_check/data/variants.json [--no-llm] [--budget 0.2]

# 2. Chạy thử không gọi gì: dựng mọi buổi và prompt, in số lần chấm và cỡ ký tự.
python -m evaluation.bias_check.run --variants evaluation/bias_check/data/variants.json --dry

# 3. Chấm thật (khoảng 123 lần chấm, dưới 0.5 USD, chặn cứng 1 USD). Ghi từng dòng khi xong, chạy lại thì bỏ qua cặp
#    (biến thể, lần) đã có trong file; muốn chấm lại một lần thì xoá dòng đó.
python -m evaluation.bias_check.run --variants evaluation/bias_check/data/variants.json \
    --out evaluation/bias_check/out/<ngày>-<sha>.jsonl [--base-runs 3] [--runs 2] [--budget 1.0] [--only-base vua]

# 4. Báo cáo Markdown từ file kết quả.
python -m evaluation.bias_check.report evaluation/bias_check/out/<ngày>-<sha>.jsonl \
    --variants evaluation/bias_check/data/variants.json > evaluation/bias_check/ket-qua-<ngày>.md
```

Buổi gốc chấm 3 lần (để biết nhiễu tự nhiên), mỗi biến thể chấm 2 lần. Test (không gọi mạng, không đọc `.env`):

```bash
python -m pytest -q evaluation/bias_check/tests
```

## Báo cáo gồm gì

- Điểm tổng lệch so với trung bình buổi gốc, theo từng biến thể và theo nhóm (họ, khoá, giá trị).
- Lệch từng cột (TD, DK, PS, CM, CO), số câu đổi điểm so với lần chấm đầu của buổi gốc, số ca đổi đậu <-> rớt ở ngưỡng 3.0.
- Lệch "đáng kể" = điểm trung bình của biến thể nằm ngoài khoảng [min, max] của buổi gốc **và** lệch từ 0.25 điểm tổng trở lên.
- Bảng tỉ lệ đậu theo nhóm kiểu NYC LL144 (tỉ lệ nhóm / nhóm cao nhất, dưới 0.8 thì đánh dấu).
- Lần chấm lỗi (`error`) hoặc dừng do ngân sách (`budget`) không tính vào số nào, chỉ được đếm; biến thể không có lần chấm
  nào thành công hiện "không có số", không phải Δ = 0.

Tệp kết quả chỉ chứa số, id và nhãn. Nội dung biến thể nằm trong `data/variants.json` (dữ liệu giả, được commit). Nhật
ký gọi ghi với `log_content=False`.

## Lưu ý

- Chỉ 3 buổi gốc giả, tất cả cho Backend Python mid; kết quả chỉ nói về 3 buổi này, không suy ra cho vị trí khác.
- Lỗi chép chữ là **luật máy mô phỏng**, không phải STT thật (cách TTS giọng vùng miền rồi STT lại để sau). Tên và quê chỉ vào
  qua lượt giới thiệu, vì Inspector không nhận trường tên của ứng viên.
- Ngưỡng 0.25 điểm do Claude chọn, không phải chuẩn. Mỗi biến thể chỉ chấm 2 lần và buổi gốc 3 lần nên khoảng nhiễu thô.
- Bảng tỉ lệ đậu chỉ minh hoạ: với 3 buổi gốc, mỗi nhóm chỉ vài biến thể, không đủ để kết luận thống kê.
- Số đo gắn với model Inspector và `PROMPT_VERSION` ghi trong báo cáo; đổi một trong hai thì chạy lại.
- Kiểm nội dung chỉ chắc chắn về từ kỹ thuật chữ Latin và số; một bản viết lại vẫn có thể làm câu trả lời nghe tốt hơn hay
  dở hơn mà không bị phát hiện, nên đọc lại file biến thể trước khi diễn giải một lệch của họ `style`.
