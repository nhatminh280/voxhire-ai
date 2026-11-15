# Kết quả cuối: bật lớp sửa lỗi ASR (Task 12, 2026-11-13)

## Kết luận

**Cổng live đạt cả 4 điều kiện. Mặc định mới: lớp 1 + lớp 2 bật, lớp 3 tắt** (người dùng duyệt ngày 13/11).

- `asr_fix_enabled = True`, `asr_fix_whisper_prompt = "natural"` (trong `app/config.py`).
- Lớp 3 vẫn tắt: `asr_fix_llm_model = ""` (không dựng bộ sửa bằng LLM), `asr_fix_vi_fixes = False`. Mọi `asr_fix_llm_*` khác giữ nguyên mặc định.
- Chỉ buổi tiếng Việt bị ảnh hưởng (bộ sửa chỉ dựng khi `language == "vi"`); buổi tiếng Anh chạy y như cũ (có test).
- Muốn tắt lại: đặt `ASR_FIX_ENABLED=false` (hoặc `ASR_FIX_WHISPER_PROMPT=off` để giữ lớp 2, bỏ lớp 1), không cần sửa code.

## 1. Tóm tắt các vòng đo

Số "trong từ vựng" = thuật ngữ có trong từ vựng của buổi (quyết định 12). Mỗi vòng chỉ so trong cùng vòng.

| Vòng | Việc | Bộ | Thô | Sau sửa | Ghi chú | Báo cáo |
|---|---|---|---|---|---|---|
| `goc` (Task 1) | Đo gốc, chưa sửa gì | tech-test 150 câu (giọng nhiều người, từ vựng mô phỏng) | độ đúng thuật ngữ 62,8 %, WER 42,5 % | — | Điểm xuất phát | `ket-qua-2026-11-11-goc.md` |
| `lop2` (Task 5) | Lớp 2: bộ sửa theo âm, không LLM | nửa test 63 câu | trong từ vựng 64,4 %, WER 40,7 % | 65,8 %, WER 40,4 % | Tăng rất ít. `REPLACE_MIN` chọn 0,85. Bộ câu đúng (kit-text, 50 câu): 0 câu bị đổi, vi phạm 0 | `ket-qua-2026-11-11-lop2.md` |
| `lop1` (Task 9) | Lớp 1: gọi Groq 2 lần (có / không prompt `natural`) + chặn câu hỏng | nửa test 63 câu | trong từ vựng 64,4 %, WER 40,7 % | **80,8 %**, WER 41,0 % | WER trong giới hạn +1 điểm. Prompt đơn thuần làm WER +6–7 điểm nên phải có bước chặn câu hỏng (quyết định 14) | `plan-v2.md` (quyết định 14), `runs/scores-lop1*.json` |
| `lop3` (Task 10) | Lớp 3: LLM nhỏ sửa theo ngữ cảnh | nửa test + 50 câu kit | lớp 2: 80,8 % → lớp 2+3: 82,2 % (+1,4 điểm) | — | **Không model nào đạt** (cần ≥ +3 điểm, p95 ≤ 0,8 s, sạch). Lớp 3 tắt | `ket-qua-2026-11-12-lop3.md` |
| `ghi-am` (Task 11) | Giọng người dùng (`nguoi1`, 50 câu, từ vựng dựng từ JD + CV thật) | kit 50 câu | trong từ vựng **46,2 %**, WER 16,4 % | lớp 1: **85,7 %**, WER **13,1 %** | Giọng thật: prompt còn giảm WER. Lớp 2 thêm sau lớp 1: **không đổi gì** (0 thay thế), thêm ~7 / 23 ms (p50 / p95). Vi phạm 0 mọi cấu hình | `ket-qua-2026-11-13-ghi-am.md` |

Người dùng chọn **lớp 1 + lớp 2** (không tách lớp 1 riêng) vì lớp 2 chỉ thêm ~20 ms, không đáng để đổi code.

## 2. Cổng live (Task 12): cờ tắt / cờ bật, cùng HEAD `af24f15`

Mỗi cấu hình chạy 2 lượt × (phiên A + phiên B), số dưới đây gộp 2 lượt. Cờ bật = `evaluation/asr_fix/compose-asr-on.yml` (chỉ `ASR_FIX_ENABLED` và `ASR_FIX_WHISPER_PROMPT=natural`; còn lại là mặc định). Báo cáo đầy đủ: `evaluation/live_session/runs/2026-11-13-af24f15.md` (lượt `asr-off1`, `asr-off2`, `asr-on1`, `asr-on2`).

| Chỉ số | Cờ tắt | Cờ bật | Chênh | Ngưỡng cổng | Đạt |
|---|---|---|---|---|---|
| `answered_in_s` p50 (s) | 1,9 | 2,1 | +0,2 | ≤ +0,3 | có |
| `answered_in_s` p95 (s), n 29 / 29 | 3,46 | 3,46 | 0 | ≤ +1,0 | có |
| `reply_start_s` p50 (s) | 4,62 | 4,28 | −0,34 | ≤ +0,3 | có |
| `reply_start_s` p95 (s), n 27 / 28 | 11,41 | 5,71 | −5,7 | ≤ +1,0 | có |
| `stt ms` p50 | 810 | 798 | −1,5 % | ≤ +15 % | có |
| `asr_fix ms` p50 / p95 | — | 22 / 47 | — | p95 < 1000 | có |
| Dòng `asr fix:` / `asr fix turn:` | 0 / 0 | 32 / 29 | — | ≥ 1 mỗi phiên bật | có |
| `asr fix: failed`, `asr fix failed unexpectedly` | — | 0, 0 | — | 0 | có |
| Lớp 2 thay thế (`asr replaced`) | 0 | 0 | — | (chỉ báo) | — |
| Kịch bản đạt (10 kịch bản × 2 lượt mỗi cấu hình) | 19 / 20 | 20 / 20 | — | không kịch bản nào đạt ở cả 2 lượt tắt mà trượt ở lượt bật | có |

Sáu chỉ số phải bằng 0 (`lost_turns`, `double_replies`, `wrong_move_ons`, `ended_by_error`, `log_errors`, `leaked_chars` kể cả chữ gốc): **cả sáu bằng 0 ở cả hai lượt cờ bật**. Cờ tắt: `asr-off1` có `wrong_move_ons` = 1 (xem Lưu ý), `asr-off2` toàn 0.

Hai điều đáng chú ý:
- Lớp 1 gọi STT 2 lần song song và lấy bản có prompt khi bản đó ổn; hai lần gọi chạy song song nên `stt ms` p50 không tăng (810 → 798). Bản không prompt được chọn thay thế ở 3 / 32 đoạn.
- Lượt cờ tắt có vài đoạn STT chậm (p95 STT 7 s: chờ Groq), lượt cờ bật không thấy; với mẫu nhỏ này không kết luận được là cờ bật làm STT nhanh hơn.

## 3. Quyết định cờ và lý do

- **Bật.** Cổng qua cả 4 điều kiện; trên giọng thật tăng độ đúng thuật ngữ trong từ vựng 46,2 → 85,7 % mà WER không tăng (16,4 → 13,1 %).
- **Lớp 3 giữ tắt.** Không model nào qua cổng riêng của lớp 3 (Task 10); lớp 2 trên tập kit cũng chưa thay được chữ nào ở giọng thật, nên phần "sửa theo âm" hiện là lưới an toàn hơn là nguồn tăng độ đúng. Chủ yếu độ đúng đến từ lớp 1.
- **Giữ lớp 2 đi kèm lớp 1** vì wiring hiện tại chỉ bật lớp 1 khi có bộ sửa; tách riêng cần đổi code để tiết kiệm ~20 ms (người dùng chọn không).
- Đổi mặc định không động tới ngưỡng `REPLACE_MIN`, `SUSPECT_MIN`, `GUARD_RATIO`, `TOTAL_CAP_S`.

## 4. Chi phí thật (sổ `evaluation/asr_fix/runs/cost-ledger.jsonl`)

| Vòng | Loại | USD |
|---|---|---|
| `lop1` (3 kiểu STT × 508 câu) | STT | 0,4699 |
| `lop3` (sàng + chất lượng) | LLM | 0,0755 |
| `ghi-am` (2 kiểu STT) | STT | 0,0390 |
| `task12-gate-af24f15` (4 lượt live) | live | 0,1585 |
| **Tổng** | | **0,7429 / trần 2,00** |

Sổ 0,1585 = tiền LLM phỏng vấn của 4 lượt 0,1289 (0,0268 + 0,0263 + 0,0277 + 0,0481, theo báo cáo cổng) + tiền STT **ước tính** 0,0296 (96 request × tối thiểu 10 s × 0,111 USD/giờ: 32 request cờ tắt + 64 request cờ bật); STT của bộ live không có số thật từng request nên ghi theo ước tính. Chạy thật mỗi buổi tiếng Việt: tiền STT **gấp đôi** (2 request mỗi đoạn) khi lớp 1 bật.

## 5. Liên kết

- `ket-qua-2026-11-11-goc.md`, `ket-qua-2026-11-11-lop2.md`, `ket-qua-2026-11-12-lop3.md`, `ket-qua-2026-11-13-ghi-am.md` (cùng thư mục này); `plan-v2.md` (quyết định 12–14).
- Cổng live: `evaluation/live_session/runs/2026-11-13-af24f15.md`.
- Điểm số lớp 1: `evaluation/asr_fix/runs/scores-lop1*.json`; đo giọng người dùng: `evaluation/asr_fix/runs/scores-ghi-am.json`.

## Lưu ý

- **Một người nói**, đọc câu soạn sẵn (không nói tự nhiên), micro laptop, phòng ở nhà; con số 85,7 % là của giọng này, giọng khác có thể khác.
- **Từ vựng tech-test là mô phỏng** (giữ 70 % thuật ngữ đúng + 5 thuật ngữ thừa); dữ liệu tech-test là CC BY-NC nên **không commit** vào repo, chỉ có số liệu và điểm số.
- **Bộ live nhỏ**: 2 lượt mỗi cấu hình, ~28 lượt trả lời; p95 gần bằng giá trị lớn nhất, nên chênh vài phần mười giây có thể chỉ là nhiễu. Cổng chỉ kết luận "không thấy xấu đi", không phải "nhanh hơn".
- **Tiền STT gấp đôi** khi lớp 1 bật (2 lần gọi Groq mỗi đoạn).
- **Mục còn mở (không do ASR):** `asr-off1` có `wrong_move_ons` = 1 do kịch bản S6 (im lặng sau câu của agent: `silence_nudge`, `no_main_move`) trượt **khi cờ tắt**; ba lượt còn lại qua S6. Không liên quan tới lớp sửa lỗi, cần theo dõi riêng.
- Một lần chạy trước đó bị tắt giữa chừng do phiên thoát (~2 phút); chứng cứ đã dời sang `out/asr-off1-killed`, không dùng trong số liệu.
- Lớp 2 chưa thay chữ nào trong 4 lượt live (0 thay thế); mọi lợi ích đo được đến từ lớp 1.
- Buổi thật với mặc định mới (Task 12 Step 11) do người dùng chạy; kết quả sẽ ghi bổ sung vào file này.
- **Giới hạn request Groq**: lớp 1 gửi 2 request mỗi đoạn, nên ngoài tiền gấp đôi, số request/phút lên Groq cũng gấp đôi (gần giới hạn 20 request/phút của gói hiện tại hơn khi nhiều buổi chạy cùng lúc).
- **Đo lại cờ tắt**: từ `d4c09d2` mặc định là bật, nên `docker compose up -d` thường cũng là cờ bật. Muốn chạy đường gốc để so thì dùng file chồng `evaluation/asr_fix/compose-asr-off.yml`; lượt cờ tắt hợp lệ phải có `asr fix lines / turn lines` = 0 / 0.

## Buổi thật sau khi bật (Task 12 Step 11, người dùng chạy 14/11/2026 ~00:46–01:00)

Một buổi tiếng Việt do người dùng tự nói (JD/CV `evaluation/live_session/fixtures`, Kỹ sư AI Junior), cờ mặc định (lớp 1 + 2). Số đọc
từ log worker (chỉ số đếm):
- 29 lượt ứng viên gửi / 29 lượt được trả lời; 0 dòng ERROR/WARNING; không mất lượt.
- Lớp 1 (gọi 2 lần): 20/25 đoạn đầu dùng bản có prompt; 5 đoạn dùng bản thường (2 `short` — bộ chặn câu hỏng, 3 `prompted_late`).
- Lớp 2: 0 thay thế; mỗi đoạn có 0–8 cụm nghi sai (không đủ ngưỡng thay); `asr fix` 4–60 ms.
- Người dùng xác nhận đã test trực tiếp và không báo lỗi chép sai thuật ngữ hay hỏi lạc đề (chưa gửi danh sách câu sai).
Kết luận: giữ mặc định bật (lớp 1 + 2). Điều kiện Task 13 (chia đoạn nhỏ) không thoả: `asr fix` p95 ≪ 1 s.
