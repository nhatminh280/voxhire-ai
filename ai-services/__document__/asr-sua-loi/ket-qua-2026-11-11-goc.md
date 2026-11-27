# Kết quả lớp sửa lỗi ASR, vòng `goc` (2026-11-11)

## Tổng hợp

| run | n | term_acc thô | term_acc sau sửa | WER thô | WER sau sửa | vi phạm (neg/số/bẫy/hỏng đúng) | added_ms p50 / p95 | llm |
|---|---|---|---|---|---|---|---|---|
| techtest-none | 150 | 62.8% | 62.8% | 42.5% | 42.5% | 0 / 0 / 0 / 0 | 0 / 0 | none=150 |

## Lưu ý

- `techtest-none`: bộ `techtest`, 150 câu, trong đó 150 câu có nhãn thuật ngữ; 0 câu thiếu chữ thô trong nguồn nên không được chấm; dòng được dùng: chỉ câu có nhãn; nhiều người nói (bộ ngoài, không do nhóm ghi). Model STT thật: whisper-large-v3 (STT chạy ngày 2026-11-03; chữ thô lấy từ `groq-v3-plain.techtest.jsonl`). Từ vựng: mô phỏng từ nhãn tay: giữ 70 % thuật ngữ đúng, thêm 5 thuật ngữ thừa (sim_vocab). Lớp sửa: `none`.
- Cỡ bộ nhỏ: chênh vài điểm phần trăm có thể chỉ là nhiễu; chỉ so số trong cùng một vòng.
- `term_acc` đếm trên chữ đã ghép mảnh thuật ngữ (`fast api` = `fastapi`), không theo vị trí, nên không so thẳng với con số của benchmark STT (`cs_stats`).
- Vi phạm = tổng số chỗ đổi nghĩa so với chữ thô: phủ định / số / từ bẫy / chữ đang đúng bị làm sai.
- STT thật (`techtest-none`): whisper-large-v3, không prompt, mode plain; chữ thô từ `groq-v3-plain.techtest.jsonl`.
- `techtest-none`: 19/150 chữ thô có chữ số; chuẩn hoá không đổi số thành chữ, nên chỗ câu đúng viết số bằng chữ (hoặc ngược lại) tính là lỗi WER.
- `techtest-none`: chỉ 150 câu có chữ Anh (ứng viên ASCII) được chọn và gắn nhãn tay, không phải toàn bộ tech-test, nên không đại diện cho cả bộ.
- `techtest-none`: khác cách đếm với 60,7 % của benchmark STT (`cs_stats`, theo vị trí, trên toàn bộ tech-test); `term_acc` ở đây đếm trên chữ đã ghép mảnh, không theo vị trí. Không so hai số này.
- STT thật trong sản phẩm: groq whisper-large-v3, không prompt (build_stt không truyền prompt), xác nhận 10/11 ở Task 0; bản plain của benchmark STT đúng với đường chạy thật.
- Nhãn thuật ngữ do Claude gắn từng câu; 20 dòng ngẫu nhiên (random.Random(7)) chờ người dùng soát, chưa soát.
- Ngày dựng báo cáo: 2026-11-11. Giá STT đọc ngày 2026-11-02.

## Chi phí (từ sổ)

- Đã chi tổng cộng: 0.0000 USD / trần 2.00 USD (0 dòng sổ).
- Số trên lấy từ sổ `runs/cost-ledger.jsonl`; `apply_fix` lớp `none` không gọi STT hay LLM.
