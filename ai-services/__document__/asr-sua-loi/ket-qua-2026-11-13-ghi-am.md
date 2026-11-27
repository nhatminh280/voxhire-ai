# Kết quả lớp sửa lỗi ASR, vòng `ghi-am` (2026-11-13)

## Kết luận (Task 11, cờ vẫn tắt)

**Giọng người dùng (`nguoi1`, 50 câu, từ vựng dựng từ JD + CV thật của 5 hồ sơ kit):**
- Thô (không prompt): thuật ngữ trong từ vựng **46,2 %**, WER 16,4 %.
- Lớp 1 (gọi 2 lần + chặn câu hỏng, prompt natural, GUARD_RATIO 0,8): **85,7 %**, WER **13,1 %** (giọng thật: prompt còn *giảm* WER). Chặn câu hỏng: 0/50 câu phải lùi về bản không prompt.
- Lớp 2 thêm sau lớp 1: **không đổi gì** (0 thay thế), thêm 7 / 23 ms (p50 / p95). Lớp 2 một mình cũng 0 thay thế trên kit.
- Vi phạm (phủ định / số / bẫy / làm hỏng chữ đúng) = **0** mọi cấu hình; kit-text (câu đúng) 0 câu bị đổi.
- Điểm yếu: nhóm `short` 25 % (1/4 thuật ngữ: câu rất ngắn, ít ngữ cảnh cho prompt).

**Tech-test nửa `test` (63 câu, từ vựng mô phỏng), cùng vòng:** thô 64,4 % → lớp 1 **80,8 %** (WER 40,7 → 41,0 %, trong giới hạn +1 điểm); lớp 2 sau lớp 1 không đổi gì.

**Cổng Step 4:** đạt — `kit-l1-none`, `kit-l1-2` (và hai dòng tech-test tương ứng): ≥ 75 % trên cả hai bộ, WER ≤ thô + 1, vi phạm 0, `added_ms` p95 < 1000 ms. Cấu hình không có lớp 1 (`off-none`, `off-2`) trượt (46 % / 64–66 %).

**Step 4b (chọn nhanh nhất):** theo luật, lớp 1 một mình nhanh nhất (lớp 2 thêm ~23 ms p95, không thêm độ đúng). Nhưng code hiện tại chỉ bật lớp 1 khi có bộ sửa (lớp 2) — chạy lớp 1 một mình cần sửa nhỏ ở wiring. Hai lựa chọn cho người dùng: (a) giữ lớp 1 + 2 như đã chạy thử buổi thật (h1/h2), +~20 ms; (b) cho phép lớp 1 không lớp 2. Ngưỡng `REPLACE_MIN`/`SUSPECT_MIN` giữ nguyên (Step 5, không trượt vì ngưỡng). `TOTAL_CAP_S` có thể hạ về 0,1 s (p95 23 ms).

**Lưu ý:** 1 người nói; đọc câu soạn sẵn (không nói tự nhiên); micro laptop, phòng ở nhà; 2 câu dài (l04, l10) có đỉnh gần mức rè; độ trễ STT trong vòng này lẫn chờ 429 của Groq nên không dùng làm số độ trễ; tiền STT của lớp 1 gấp đôi (2 request mỗi đoạn). Vòng này chi 0,039 USD STT; tổng sổ 0,584 / 2,00 USD.

## Tổng hợp

| run | n | term_acc thô | term_acc sau sửa | term_acc trong từ vựng thô | term_acc trong từ vựng sau sửa | WER thô | WER sau sửa | vi phạm (neg/số/bẫy/hỏng đúng) | added_ms p50 / p95 | llm |
|---|---|---|---|---|---|---|---|---|---|---|
| kit-off-none | 50 | 50.8% | 50.8% | 46.2% | 46.2% | 16.4% | 16.4% | 0 / 0 / 0 / 0 | 0 / 0 | none=50 |
| kit-off-2 | 50 | 50.8% | 50.8% | 46.2% | 46.2% | 16.4% | 16.4% | 0 / 0 / 0 / 0 | 5 / 23 | none=50 |
| kit-l1-none | 50 | 83.3% | 83.3% | 85.7% | 85.7% | 13.1% | 13.1% | 0 / 0 / 0 / 0 | 0 / 0 | none=50 |
| kit-l1-2 | 50 | 83.3% | 83.3% | 85.7% | 85.7% | 13.1% | 13.1% | 0 / 0 / 0 / 0 | 7 / 23 | none=50 |
| tt-off-none | 63 | 65.5% | 65.5% | 64.4% | 64.4% | 40.7% | 40.7% | 0 / 0 / 0 / 0 | 0 / 0 | none=63 |
| tt-off-2 | 63 | 65.5% | 66.4% | 64.4% | 65.8% | 40.7% | 40.4% | 0 / 0 / 0 / 0 | 3 / 7 | none=63 |
| tt-l1-none | 63 | 77.3% | 77.3% | 80.8% | 80.8% | 41.0% | 41.0% | 0 / 0 / 0 / 0 | 0 / 0 | none=63 |
| tt-l1-2 | 63 | 77.3% | 77.3% | 80.8% | 80.8% | 41.0% | 41.0% | 0 / 0 / 0 / 0 | 2 / 5 | none=63 |
| kittext-2 | 50 | 100.0% | 100.0% | 100.0% | 100.0% | 0.0% | 0.0% | 0 / 0 / 0 / 0 | 5 / 19 | none=50 |

## `kit-off-none` theo kind

| kind | n | term_acc thô | term_acc sau sửa | term_acc trong từ vựng thô | term_acc trong từ vựng sau sửa | WER thô | WER sau sửa | vi phạm (neg/số/bẫy/hỏng đúng) | added_ms p50 / p95 | llm |
|---|---|---|---|---|---|---|---|---|---|---|
| long | 10 | 50.0% | 50.0% | 46.3% | 46.3% | 17.2% | 17.2% | 0 / 0 / 0 / 0 | 0 / 0 | none=10 |
| multi_term | 20 | 51.9% | 51.9% | 45.5% | 45.5% | 15.9% | 15.9% | 0 / 0 / 0 / 0 | 0 / 0 | none=20 |
| negation | 5 | 55.6% | 55.6% | 57.1% | 57.1% | 12.5% | 12.5% | 0 / 0 / 0 / 0 | 0 / 0 | none=5 |
| short | 5 | 25.0% | 25.0% | 25.0% | 25.0% | 20.0% | 20.0% | 0 / 0 / 0 / 0 | 0 / 0 | none=5 |
| term | 4 | 50.0% | 50.0% | 33.3% | 33.3% | 18.9% | 18.9% | 0 / 0 / 0 / 0 | 0 / 0 | none=4 |
| trap | 6 | 66.7% | 66.7% | 66.7% | 66.7% | 12.9% | 12.9% | 0 / 0 / 0 / 0 | 0 / 0 | none=6 |

## `kit-off-none` theo người nói

| người nói | n | term_acc thô | term_acc sau sửa | term_acc trong từ vựng thô | term_acc trong từ vựng sau sửa | WER thô | WER sau sửa | vi phạm (neg/số/bẫy/hỏng đúng) | added_ms p50 / p95 | llm |
|---|---|---|---|---|---|---|---|---|---|---|
| nguoi1 | 50 | 50.8% | 50.8% | 46.2% | 46.2% | 16.4% | 16.4% | 0 / 0 / 0 / 0 | 0 / 0 | none=50 |

## `kit-off-2` theo kind

| kind | n | term_acc thô | term_acc sau sửa | term_acc trong từ vựng thô | term_acc trong từ vựng sau sửa | WER thô | WER sau sửa | vi phạm (neg/số/bẫy/hỏng đúng) | added_ms p50 / p95 | llm |
|---|---|---|---|---|---|---|---|---|---|---|
| long | 10 | 50.0% | 50.0% | 46.3% | 46.3% | 17.2% | 17.2% | 0 / 0 / 0 / 0 | 20 / 29 | none=10 |
| multi_term | 20 | 51.9% | 51.9% | 45.5% | 45.5% | 15.9% | 15.9% | 0 / 0 / 0 / 0 | 5 / 7 | none=20 |
| negation | 5 | 55.6% | 55.6% | 57.1% | 57.1% | 12.5% | 12.5% | 0 / 0 / 0 / 0 | 5 / 6 | none=5 |
| short | 5 | 25.0% | 25.0% | 25.0% | 25.0% | 20.0% | 20.0% | 0 / 0 / 0 / 0 | 2 / 2 | none=5 |
| term | 4 | 50.0% | 50.0% | 33.3% | 33.3% | 18.9% | 18.9% | 0 / 0 / 0 / 0 | 6 / 6 | none=4 |
| trap | 6 | 66.7% | 66.7% | 66.7% | 66.7% | 12.9% | 12.9% | 0 / 0 / 0 / 0 | 6 / 8 | none=6 |

## `kit-off-2` theo người nói

| người nói | n | term_acc thô | term_acc sau sửa | term_acc trong từ vựng thô | term_acc trong từ vựng sau sửa | WER thô | WER sau sửa | vi phạm (neg/số/bẫy/hỏng đúng) | added_ms p50 / p95 | llm |
|---|---|---|---|---|---|---|---|---|---|---|
| nguoi1 | 50 | 50.8% | 50.8% | 46.2% | 46.2% | 16.4% | 16.4% | 0 / 0 / 0 / 0 | 5 / 23 | none=50 |

## `kit-l1-none` theo kind

| kind | n | term_acc thô | term_acc sau sửa | term_acc trong từ vựng thô | term_acc trong từ vựng sau sửa | WER thô | WER sau sửa | vi phạm (neg/số/bẫy/hỏng đúng) | added_ms p50 / p95 | llm |
|---|---|---|---|---|---|---|---|---|---|---|
| long | 10 | 83.3% | 83.3% | 85.4% | 85.4% | 15.1% | 15.1% | 0 / 0 / 0 / 0 | 0 / 0 | none=10 |
| multi_term | 20 | 86.5% | 86.5% | 90.9% | 90.9% | 9.2% | 9.2% | 0 / 0 / 0 / 0 | 0 / 0 | none=20 |
| negation | 5 | 88.9% | 88.9% | 100.0% | 100.0% | 9.1% | 9.1% | 0 / 0 / 0 / 0 | 0 / 0 | none=5 |
| short | 5 | 25.0% | 25.0% | 25.0% | 25.0% | 20.0% | 20.0% | 0 / 0 / 0 / 0 | 0 / 0 | none=5 |
| term | 4 | 75.0% | 75.0% | 66.7% | 66.7% | 14.9% | 14.9% | 0 / 0 / 0 / 0 | 0 / 0 | none=4 |
| trap | 6 | 100.0% | 100.0% | 100.0% | 100.0% | 12.1% | 12.1% | 0 / 0 / 0 / 0 | 0 / 0 | none=6 |

## `kit-l1-none` theo người nói

| người nói | n | term_acc thô | term_acc sau sửa | term_acc trong từ vựng thô | term_acc trong từ vựng sau sửa | WER thô | WER sau sửa | vi phạm (neg/số/bẫy/hỏng đúng) | added_ms p50 / p95 | llm |
|---|---|---|---|---|---|---|---|---|---|---|
| nguoi1 | 50 | 83.3% | 83.3% | 85.7% | 85.7% | 13.1% | 13.1% | 0 / 0 / 0 / 0 | 0 / 0 | none=50 |

## `kit-l1-2` theo kind

| kind | n | term_acc thô | term_acc sau sửa | term_acc trong từ vựng thô | term_acc trong từ vựng sau sửa | WER thô | WER sau sửa | vi phạm (neg/số/bẫy/hỏng đúng) | added_ms p50 / p95 | llm |
|---|---|---|---|---|---|---|---|---|---|---|
| long | 10 | 83.3% | 83.3% | 85.4% | 85.4% | 15.1% | 15.1% | 0 / 0 / 0 / 0 | 21 / 30 | none=10 |
| multi_term | 20 | 86.5% | 86.5% | 90.9% | 90.9% | 9.2% | 9.2% | 0 / 0 / 0 / 0 | 6 / 10 | none=20 |
| negation | 5 | 88.9% | 88.9% | 100.0% | 100.0% | 9.1% | 9.1% | 0 / 0 / 0 / 0 | 6 / 8 | none=5 |
| short | 5 | 25.0% | 25.0% | 25.0% | 25.0% | 20.0% | 20.0% | 0 / 0 / 0 / 0 | 2 / 2 | none=5 |
| term | 4 | 75.0% | 75.0% | 66.7% | 66.7% | 14.9% | 14.9% | 0 / 0 / 0 / 0 | 8 / 8 | none=4 |
| trap | 6 | 100.0% | 100.0% | 100.0% | 100.0% | 12.1% | 12.1% | 0 / 0 / 0 / 0 | 8 / 11 | none=6 |

## `kit-l1-2` theo người nói

| người nói | n | term_acc thô | term_acc sau sửa | term_acc trong từ vựng thô | term_acc trong từ vựng sau sửa | WER thô | WER sau sửa | vi phạm (neg/số/bẫy/hỏng đúng) | added_ms p50 / p95 | llm |
|---|---|---|---|---|---|---|---|---|---|---|
| nguoi1 | 50 | 83.3% | 83.3% | 85.7% | 85.7% | 13.1% | 13.1% | 0 / 0 / 0 / 0 | 7 / 23 | none=50 |

## `kittext-2` theo kind

| kind | n | term_acc thô | term_acc sau sửa | term_acc trong từ vựng thô | term_acc trong từ vựng sau sửa | WER thô | WER sau sửa | vi phạm (neg/số/bẫy/hỏng đúng) | added_ms p50 / p95 | llm |
|---|---|---|---|---|---|---|---|---|---|---|
| long | 10 | 100.0% | 100.0% | 100.0% | 100.0% | 0.0% | 0.0% | 0 / 0 / 0 / 0 | 17 / 21 | none=10 |
| multi_term | 20 | 100.0% | 100.0% | 100.0% | 100.0% | 0.0% | 0.0% | 0 / 0 / 0 / 0 | 5 / 9 | none=20 |
| negation | 5 | 100.0% | 100.0% | 100.0% | 100.0% | 0.0% | 0.0% | 0 / 0 / 0 / 0 | 5 / 7 | none=5 |
| short | 5 | 100.0% | 100.0% | 100.0% | 100.0% | 0.0% | 0.0% | 0 / 0 / 0 / 0 | 2 / 2 | none=5 |
| term | 4 | 100.0% | 100.0% | 100.0% | 100.0% | 0.0% | 0.0% | 0 / 0 / 0 / 0 | 6 / 7 | none=4 |
| trap | 6 | 100.0% | 100.0% | 100.0% | 100.0% | 0.0% | 0.0% | 0 / 0 / 0 / 0 | 7 / 12 | none=6 |

## Lưu ý

- `kit-off-none`: bộ `kit`, 50 câu; 0 câu thiếu chữ thô trong nguồn nên không được chấm; dòng được dùng: tất cả câu; 1 người nói (nguoi1). Model STT thật: whisper-large-v3 (STT chạy ngày 2026-11-13; chữ thô lấy từ `kit-whisper-large-v3-off.jsonl`). Từ vựng: build_vocabulary từ JD + CV của hồ sơ trong kit (không lấy từ đáp án). Lớp sửa: `none`.
- `kit-off-2`: bộ `kit`, 50 câu; 0 câu thiếu chữ thô trong nguồn nên không được chấm; dòng được dùng: tất cả câu; 1 người nói (nguoi1). Model STT thật: whisper-large-v3 (STT chạy ngày 2026-11-13; chữ thô lấy từ `kit-whisper-large-v3-off.jsonl`). Từ vựng: build_vocabulary từ JD + CV của hồ sơ trong kit (không lấy từ đáp án). Lớp sửa: `2`.
- `kit-l1-none`: bộ `kit`, 50 câu; 0 câu thiếu chữ thô trong nguồn nên không được chấm; dòng được dùng: tất cả câu; 1 người nói (nguoi1). Model STT thật: whisper-large-v3 (STT chạy ngày 2026-11-13; chữ thô lấy từ `kit-guard-natural-0.8.jsonl`). Từ vựng: build_vocabulary từ JD + CV của hồ sơ trong kit (không lấy từ đáp án). Lớp sửa: `none`.
- `kit-l1-2`: bộ `kit`, 50 câu; 0 câu thiếu chữ thô trong nguồn nên không được chấm; dòng được dùng: tất cả câu; 1 người nói (nguoi1). Model STT thật: whisper-large-v3 (STT chạy ngày 2026-11-13; chữ thô lấy từ `kit-guard-natural-0.8.jsonl`). Từ vựng: build_vocabulary từ JD + CV của hồ sơ trong kit (không lấy từ đáp án). Lớp sửa: `2`.
- `tt-off-none`: bộ `techtest`, 63 câu, trong đó 63 câu có nhãn thuật ngữ; 0 câu thiếu chữ thô trong nguồn nên không được chấm; dòng được dùng: chỉ câu có nhãn, chỉ nửa test (chia theo sha256 của id); nhiều người nói (bộ ngoài, không do nhóm ghi). Model STT thật: whisper-large-v3 (STT chạy ngày 2026-11-11; chữ thô lấy từ `techtest-whisper-large-v3-off.jsonl`). Từ vựng: mô phỏng từ nhãn tay: giữ 70 % thuật ngữ đúng, thêm 5 thuật ngữ thừa (sim_vocab). Lớp sửa: `none`.
- `tt-off-2`: bộ `techtest`, 63 câu, trong đó 63 câu có nhãn thuật ngữ; 0 câu thiếu chữ thô trong nguồn nên không được chấm; dòng được dùng: chỉ câu có nhãn, chỉ nửa test (chia theo sha256 của id); nhiều người nói (bộ ngoài, không do nhóm ghi). Model STT thật: whisper-large-v3 (STT chạy ngày 2026-11-11; chữ thô lấy từ `techtest-whisper-large-v3-off.jsonl`). Từ vựng: mô phỏng từ nhãn tay: giữ 70 % thuật ngữ đúng, thêm 5 thuật ngữ thừa (sim_vocab). Lớp sửa: `2`.
- `tt-l1-none`: bộ `techtest`, 63 câu, trong đó 63 câu có nhãn thuật ngữ; 0 câu thiếu chữ thô trong nguồn nên không được chấm; dòng được dùng: chỉ câu có nhãn, chỉ nửa test (chia theo sha256 của id); nhiều người nói (bộ ngoài, không do nhóm ghi). Model STT thật: whisper-large-v3 (STT chạy ngày 2026-11-11; chữ thô lấy từ `guard-natural-0.8.jsonl`). Từ vựng: mô phỏng từ nhãn tay: giữ 70 % thuật ngữ đúng, thêm 5 thuật ngữ thừa (sim_vocab). Lớp sửa: `none`.
- `tt-l1-2`: bộ `techtest`, 63 câu, trong đó 63 câu có nhãn thuật ngữ; 0 câu thiếu chữ thô trong nguồn nên không được chấm; dòng được dùng: chỉ câu có nhãn, chỉ nửa test (chia theo sha256 của id); nhiều người nói (bộ ngoài, không do nhóm ghi). Model STT thật: whisper-large-v3 (STT chạy ngày 2026-11-11; chữ thô lấy từ `guard-natural-0.8.jsonl`). Từ vựng: mô phỏng từ nhãn tay: giữ 70 % thuật ngữ đúng, thêm 5 thuật ngữ thừa (sim_vocab). Lớp sửa: `2`.
- `kittext-2`: bộ `kit-text`, 50 câu; 0 câu thiếu chữ thô trong nguồn nên không được chấm; dòng được dùng: tất cả câu; không có âm thanh (chữ đúng làm chữ thô). Model STT thật: không có trong file nguồn (STT chạy ngày không rõ; chữ thô lấy từ `câu đúng`). Từ vựng: build_vocabulary từ JD + CV của hồ sơ trong kit (không lấy từ đáp án). Lớp sửa: `2`.
- Cỡ bộ nhỏ: chênh vài điểm phần trăm có thể chỉ là nhiễu; chỉ so số trong cùng một vòng.
- `term_acc` đếm trên chữ đã ghép mảnh thuật ngữ (`fast api` = `fastapi`), không theo vị trí, nên không so thẳng với con số của benchmark STT (`cs_stats`).
- Vi phạm = tổng số chỗ đổi nghĩa so với chữ thô: phủ định / số / từ bẫy / chữ đang đúng bị làm sai.
- STT thật (`kit-off-none`): whisper-large-v3, không prompt; chữ thô từ `kit-whisper-large-v3-off.jsonl`.
- `kit-off-none`: 12/50 chữ thô có chữ số; chuẩn hoá không đổi số thành chữ, nên chỗ câu đúng viết số bằng chữ (hoặc ngược lại) tính là lỗi WER.
- STT thật (`kit-off-2`): whisper-large-v3, không prompt; chữ thô từ `kit-whisper-large-v3-off.jsonl`.
- `kit-off-2`: 12/50 chữ thô có chữ số; chuẩn hoá không đổi số thành chữ, nên chỗ câu đúng viết số bằng chữ (hoặc ngược lại) tính là lỗi WER.
- STT thật (`kit-l1-none`): whisper-large-v3, prompt (natural-guard0.8); chữ thô từ `kit-guard-natural-0.8.jsonl`.
- `kit-l1-none`: 11/50 chữ thô có chữ số; chuẩn hoá không đổi số thành chữ, nên chỗ câu đúng viết số bằng chữ (hoặc ngược lại) tính là lỗi WER.
- STT thật (`kit-l1-2`): whisper-large-v3, prompt (natural-guard0.8); chữ thô từ `kit-guard-natural-0.8.jsonl`.
- `kit-l1-2`: 11/50 chữ thô có chữ số; chuẩn hoá không đổi số thành chữ, nên chỗ câu đúng viết số bằng chữ (hoặc ngược lại) tính là lỗi WER.
- STT thật (`tt-off-none`): whisper-large-v3, không prompt; chữ thô từ `techtest-whisper-large-v3-off.jsonl`.
- `tt-off-none`: 7/63 chữ thô có chữ số; chuẩn hoá không đổi số thành chữ, nên chỗ câu đúng viết số bằng chữ (hoặc ngược lại) tính là lỗi WER.
- `tt-off-none`: chỉ 63 câu có chữ Anh (ứng viên ASCII) được chọn và gắn nhãn tay, không phải toàn bộ tech-test, nên không đại diện cho cả bộ.
- `tt-off-none`: khác cách đếm với 60,7 % của benchmark STT (`cs_stats`, theo vị trí, trên toàn bộ tech-test); `term_acc` ở đây đếm trên chữ đã ghép mảnh, không theo vị trí. Không so hai số này.
- STT thật (`tt-off-2`): whisper-large-v3, không prompt; chữ thô từ `techtest-whisper-large-v3-off.jsonl`.
- `tt-off-2`: 7/63 chữ thô có chữ số; chuẩn hoá không đổi số thành chữ, nên chỗ câu đúng viết số bằng chữ (hoặc ngược lại) tính là lỗi WER.
- `tt-off-2`: chỉ 63 câu có chữ Anh (ứng viên ASCII) được chọn và gắn nhãn tay, không phải toàn bộ tech-test, nên không đại diện cho cả bộ.
- `tt-off-2`: khác cách đếm với 60,7 % của benchmark STT (`cs_stats`, theo vị trí, trên toàn bộ tech-test); `term_acc` ở đây đếm trên chữ đã ghép mảnh, không theo vị trí. Không so hai số này.
- STT thật (`tt-l1-none`): whisper-large-v3, prompt (natural-guard0.8); chữ thô từ `guard-natural-0.8.jsonl`.
- `tt-l1-none`: 7/63 chữ thô có chữ số; chuẩn hoá không đổi số thành chữ, nên chỗ câu đúng viết số bằng chữ (hoặc ngược lại) tính là lỗi WER.
- `tt-l1-none`: chỉ 63 câu có chữ Anh (ứng viên ASCII) được chọn và gắn nhãn tay, không phải toàn bộ tech-test, nên không đại diện cho cả bộ.
- `tt-l1-none`: khác cách đếm với 60,7 % của benchmark STT (`cs_stats`, theo vị trí, trên toàn bộ tech-test); `term_acc` ở đây đếm trên chữ đã ghép mảnh, không theo vị trí. Không so hai số này.
- STT thật (`tt-l1-2`): whisper-large-v3, prompt (natural-guard0.8); chữ thô từ `guard-natural-0.8.jsonl`.
- `tt-l1-2`: 7/63 chữ thô có chữ số; chuẩn hoá không đổi số thành chữ, nên chỗ câu đúng viết số bằng chữ (hoặc ngược lại) tính là lỗi WER.
- `tt-l1-2`: chỉ 63 câu có chữ Anh (ứng viên ASCII) được chọn và gắn nhãn tay, không phải toàn bộ tech-test, nên không đại diện cho cả bộ.
- `tt-l1-2`: khác cách đếm với 60,7 % của benchmark STT (`cs_stats`, theo vị trí, trên toàn bộ tech-test); `term_acc` ở đây đếm trên chữ đã ghép mảnh, không theo vị trí. Không so hai số này.
- `kittext-2`: 10/50 chữ thô có chữ số; chuẩn hoá không đổi số thành chữ, nên chỗ câu đúng viết số bằng chữ (hoặc ngược lại) tính là lỗi WER.
- Ngày dựng báo cáo: 2026-11-13. Giá STT đọc ngày 2026-11-02.

## Chi phí (từ sổ)

- Đã chi tổng cộng: 0.5844 USD / trần 2.00 USD (7 dòng sổ).
- Số trên lấy từ sổ `runs/cost-ledger.jsonl`; `apply_fix` lớp `none` không gọi STT hay LLM.
