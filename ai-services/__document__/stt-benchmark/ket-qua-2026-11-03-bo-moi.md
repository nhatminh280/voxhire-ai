# Kết quả benchmark STT: FLEURS và tech-test, 4 model (2026-11-03)

Báo cáo này thêm hai bộ test mới vào lượt ViMedCSS đã có. Ngày trong tiêu đề là ngày lập báo cáo, không phải ngày chạy. Mã nguồn: `ai-services/evaluation/stt/`
(`prepare.py`, `run_bo_moi.py`, `score_sets.py`, `report_bo_moi.py`). Mọi con số do code tính từ kết quả chạy; chữ viết tay không chứa số.
Số liệu: ngày chạy Kaggle 2026-11-02

## Cách đọc

- Mỗi bảng chỉ so sánh trong cùng một bộ và cùng một chế độ. Không đặt số của bộ này cạnh số của bộ khác: hai bộ khác miền, khác độ dài câu và khác cỡ mẫu.
- Chế độ plain không có prompt. Chế độ IT gắn một prompt IT cố định vào mọi clip; so với plain, nó cho thấy prompt giúp hay hại trên bộ không có nhãn thuật ngữ.
- Một lượt chưa đủ là lượt có bản ghi lỗi hoặc có số câu khác số câu của bộ. Lượt đó vẫn hiện trong bảng, gắn nhãn CHƯA ĐỦ, nhưng bị loại khỏi xếp hạng và khỏi so sánh ghép cặp.
- Độ đúng từ ASCII chỉ là chỉ báo thô về từ tiếng Anh và thuật ngữ, vì hai bộ này không có nhãn đoạn tiếng Anh; xem phần quy tắc để biết từ nào được tính.
- Chênh lệch gọi là rõ khi khoảng tin cậy ghép cặp không chứa số không; khoảng tin cậy được bootstrap theo câu, chưa hiệu chỉnh cho so sánh nhiều lần.

## Dữ liệu từng bộ

| Bộ | Nguồn | License | Số câu | Số phút | Cách lấy mẫu | Điều kiện |
|---|---|---|---|---|---|---|
| FLEURS vi_vn (test) | HF `google/fleurs`, tách vi_vn test | CC-BY-4.0 | 300 | 62,1 | mẫu ngẫu nhiên cố định bởi seed 13 | chỉ clean |
| vi-asr-tech-test | HF `g-group-ai-lab/vi-asr-tech-test` | CC BY-NC 4.0 | 508 | 29,8 | lấy toàn bộ hàng của bộ (seed 13 không đổi kết quả) | chỉ clean |

## Kết quả theo bộ

### FLEURS vi_vn (test)

| Cấu hình / chế độ | WER thô (CI 95%) | WER sau lọc | CER | Độ đúng từ ASCII (số từ) | Rỗng | Lọc nhầm (xoá thành rỗng) | Độ trễ p50 / p95, giây (nơi chạy) | Sao chép prompt (chế độ IT) | USD / giờ âm thanh |
|---|---|---|---|---|---|---|---|---|---|
| `groq-turbo` / plain | 9,8% [8,7%-11,0%] | 9,6% | 5,3% | 46,3% (n=298) | 0,0% | 0,3% | 0,66 / 0,99 (Groq) | n/a | $0,042 |
| `groq-v3` / plain | 8,3% [7,5%-9,2%] | 8,3% | 4,3% | 47,3% (n=298) | 0,0% | 0,0% | 0,79 / 1,20 (Groq) | n/a | $0,117 |
| `fw-phowhisper-large` / plain | 8,1% [6,9%-9,2%] | 8,1% | 5,5% | 38,3% (n=298) | 0,0% | 0,0% | 1,30 / 2,13 (Kaggle T4) | n/a | $0,000 (không tính phí API) |
| `fw-whisper-v3` / plain | 8,3% [7,5%-9,2%] | 8,2% | 4,3% | 48,0% (n=298) | 0,0% | 0,0% | 1,19 / 1,82 (Kaggle T4) | n/a | $0,000 (không tính phí API) |

### vi-asr-tech-test

| Cấu hình / chế độ | WER thô (CI 95%) | WER sau lọc | CER | Độ đúng từ ASCII (số từ) | Rỗng | Lọc nhầm (xoá thành rỗng) | Độ trễ p50 / p95, giây (nơi chạy) | Sao chép prompt (chế độ IT) | USD / giờ âm thanh |
|---|---|---|---|---|---|---|---|---|---|
| `groq-turbo` / plain | 40,1% [37,8%-42,5%] | 39,5% | 27,8% | 53,6% (n=1198) | 0,0% | 2,0% | 0,50 / 0,75 (Groq) | n/a | $0,113 |
| `groq-turbo` / it | 45,2% [42,4%-47,8%] | 44,6% | 32,4% | 50,6% (n=1198) | 0,0% | 3,3% | 0,50 / 0,76 (Groq) | 9 | $0,113 |
| `groq-v3` / plain | 37,5% [35,2%-39,9%] | 37,3% | 26,7% | 60,7% (n=1198) | 0,0% | 1,0% | 0,54 / 0,73 (Groq) | n/a | $0,315 |
| `groq-v3` / it | 60,3% [56,8%-63,8%] | 59,7% | 45,4% | 46,9% (n=1198) | 0,0% | 2,4% | 0,57 / 0,86 (Groq) | 11 | $0,315 |
| `fw-phowhisper-large` / plain | 43,9% [41,9%-45,9%] | 43,9% | 27,4% | 32,6% (n=1198) | 0,0% | 0,0% | 0,74 / 0,99 (Kaggle T4) | n/a | $0,000 (không tính phí API) |
| `fw-phowhisper-large` / it | 42,4% [40,5%-44,3%] | 42,4% | 28,4% | 36,6% (n=1198) | 0,0% | 0,0% | 0,72 / 0,97 (Kaggle T4) | 0 | $0,000 (không tính phí API) |
| `fw-whisper-v3` / plain | 38,2% [35,6%-40,8%] | 36,9% | 26,7% | 58,1% (n=1198) | 0,0% | 5,3% | 0,66 / 0,86 (Kaggle T4) | n/a | $0,000 (không tính phí API) |
| `fw-whisper-v3` / it | 64,1% [57,2%-71,9%] | 54,1% | 51,4% | 44,2% (n=1198) | 0,0% | 7,1% | 0,69 / 0,96 (Kaggle T4) | 110 | $0,000 (không tính phí API) |

Độ trễ chỉ so được trong cùng một nơi chạy; mỗi nơi đo theo cách riêng:

| Nơi chạy | Cách đo độ trễ |
|---|---|
| Groq | từ Việt Nam, tuần tự một request tại một thời điểm, chỉ tính lần gọi thành công cuối |
| Kaggle T4 | GPU T4 của gói miễn phí Kaggle, float16, tuần tự, tính từ lúc gọi `transcribe` đến khi đọc hết segment, không gồm đọc file |

## So sánh ghép cặp trong cùng một bộ

Mỗi hàng so sánh hai lượt trên cùng các câu của cùng một bộ, ghép theo id câu; chỉ lượt chạy đủ mới được so sánh.

| Bộ | So sánh (WER thô, A trừ B) | Chênh lệch | CI 95% ghép cặp | Khác biệt rõ (CI không chứa 0) | Số câu ghép |
|---|---|---|---|---|---|
| FLEURS | plain: `groq-turbo` trừ `groq-v3` | +1,4 điểm | [+0,6; +2,5] | có | 300 |
| FLEURS | plain: `groq-turbo` trừ `fw-phowhisper-large` | +1,7 điểm | [+0,5; +2,9] | có | 300 |
| FLEURS | plain: `groq-turbo` trừ `fw-whisper-v3` | +1,4 điểm | [+0,6; +2,4] | có | 300 |
| FLEURS | plain: `groq-v3` trừ `fw-phowhisper-large` | +0,3 điểm | [-0,7; +1,1] | không | 300 |
| FLEURS | plain: `groq-v3` trừ `fw-whisper-v3` | -0,0 điểm | [-0,3; +0,3] | không | 300 |
| FLEURS | plain: `fw-phowhisper-large` trừ `fw-whisper-v3` | -0,3 điểm | [-1,2; +0,7] | không | 300 |
| tech-test | plain: `groq-turbo` trừ `groq-v3` | +2,6 điểm | [+0,2; +4,9] | có | 508 |
| tech-test | plain: `groq-turbo` trừ `fw-phowhisper-large` | -3,7 điểm | [-6,4; -1,1] | có | 508 |
| tech-test | plain: `groq-turbo` trừ `fw-whisper-v3` | +1,9 điểm | [-0,4; +4,3] | không | 508 |
| tech-test | plain: `groq-v3` trừ `fw-phowhisper-large` | -6,3 điểm | [-9,0; -3,7] | có | 508 |
| tech-test | plain: `groq-v3` trừ `fw-whisper-v3` | -0,7 điểm | [-2,7; +1,3] | không | 508 |
| tech-test | plain: `fw-phowhisper-large` trừ `fw-whisper-v3` | +5,7 điểm | [+2,9; +8,6] | có | 508 |
| tech-test | `groq-turbo`: it trừ plain | +5,1 điểm | [+2,9; +7,2] | có | 508 |
| tech-test | `groq-v3`: it trừ plain | +22,7 điểm | [+19,8; +26,1] | có | 508 |
| tech-test | `fw-phowhisper-large`: it trừ plain | -1,5 điểm | [-2,9; +0,0] | không | 508 |
| tech-test | `fw-whisper-v3`: it trừ plain | +25,9 điểm | [+19,4; +32,9] | có | 508 |

## Cách tính từ ASCII

| Quy tắc | Nội dung (lấy từ score_sets.py) |
|---|---|
| Chỉ gồm | chữ a-z và chữ số 0-9, sau `normalize` |
| Có chữ cái | ít nhất một chữ cái; số thuần như `2024` bị bỏ |
| Giữ nếu | có chữ số, hoặc có một trong các chữ f, j, w, z, hoặc không phải âm tiết tiếng Việt không dấu |
| Âm tiết Việt không dấu | [phụ âm đầu] + nguyên âm + [phụ âm cuối]; phụ âm đầu: ngh, gh, kh, nh, ng, ph, th, tr, ch, gi, qu, b, c, d, g, h, k, l, m, n, p, q, r, s, t, v, x; nguyên âm: ai, ao, au, ay, eo, ia, iu, oa, oe, oi, ua, ui, uy, a, e, i, o, u, y; phụ âm cuối: ch, ng, nh, c, m, n, p, t |
| Độ đúng | 1 trừ CS-WER (căn chỉnh của score.cs_stats); không có từ nào được tính thì n/a, không phải 0 hay 1 |

Giới hạn: các từ tiếng Anh trùng với âm tiết tiếng Việt như git, in, net, mac, pin, ai bị bỏ, nên số từ được giữ thấp hơn số từ tiếng Anh thật.

| Bộ | Số từ ASCII được giữ | Số từ ASCII bị bỏ | Tỉ lệ giữ |
|---|---|---|---|
| FLEURS | 298 | 1089 | 21,5% |
| tech-test | 1198 | 576 | 67,5% |

| Bộ | Nhóm | 15 từ thường gặp nhất (số lần) |
|---|---|---|
| FLEURS | giữ | sundarbans (7), greenland (6), v (6), blog (5), ph (5), hydro (4), schengen (4), h (4), berlin (4), inch (3), tcn (3), scn (3), km (3), internet (3), ion (3) |
| FLEURS | bỏ | trong (100), cho (64), khi (47), ra (39), con (33), quan (29), khu (29), sau (25), gia (22), ta (21), theo (20), trung (19), hai (19), qua (18), xe (17) |
| tech-test | giữ | code (14), data (14), test (13), link (10), user (10), ok (10), module (9), file (8), api (8), app (8), token (7), smart (7), server (7), script (7), search (6) |
| tech-test | bỏ | hai (39), cho (37), ta (35), trong (28), hay (26), ra (23), khi (22), anh (22), ba (20), sau (18), con (16), ha (12), xong (11), qua (9), em (9) |

## Chọn STT cho VoxHire

- Báo cáo không chọn thay người dùng: bảng chỉ cho thấy thứ hạng trong từng cột, độ chắc chắn của khoảng cách giữa hai hạng liền kề, chi phí và đánh đổi. Quyết định thuộc về người dùng.
- Thứ hạng chỉ có nghĩa trong một cột (một bộ, một chế độ). Không cộng hay lấy trung bình thứ hạng giữa các cột.
- Khoảng cách chưa rõ nghĩa là hai model chưa tách được trên bộ đó với cỡ mẫu hiện có, không phải hai model bằng nhau.
- Cột ViMedCSS thuộc miền y khoa và lấy từ lượt chạy cũ; cột tech-test thuộc miền kỹ thuật nhưng transcript chưa kiểm chứng; cột FLEURS có thể lạc quan (xem cảnh báo).
- Groq API: không cần dựng hạ tầng và trả tiền theo lượng âm thanh nên chi phí tăng theo số giờ phỏng vấn; có luật tối thiểu cho mỗi request nên clip ngắn đắt hơn giá niêm yết; âm thanh phỏng vấn rời hệ thống của the company sang bên thứ ba; độ trễ phụ thuộc mạng và giới hạn tốc độ của gói; nhà cung cấp có thể đổi checkpoint sau tên model mà không báo.
- Tự chạy trên GPU (faster-whisper): không tốn phí API theo lượt gọi nhưng cần máy chủ GPU, vận hành, giám sát và mở rộng khi có nhiều phỏng vấn song song; ghim được phiên bản model; âm thanh ở lại hạ tầng của mình. Số đo ở đây chạy trên GPU miễn phí của Kaggle nên độ trễ chưa phản ánh máy chủ thật.
- Cùng một model Whisper chạy ở hai nơi (qua Groq và tự chạy) có thể cho số khác nhau vì bản model, lượng tử hoá và tham số giải mã khác nhau.

### Thứ hạng trong từng bộ

Mỗi ô: WER thô, hạng trong cột trên số model chạy đủ, và khoảng cách tới hạng kế có rõ hay không theo CI ghép cặp.

| Model (WER thô; hạng trong cột) | ViMedCSS clean, plain | FLEURS, plain | tech-test, plain | tech-test, IT |
|---|---|---|---|---|
| `groq-turbo` | 24,1% (hạng 2/4; cách hạng kế: chưa rõ) | 9,8% (hạng 4/4; hạng cuối) | 40,1% (hạng 3/4; cách hạng kế: rõ) | 45,2% (hạng 2/4; cách hạng kế: rõ) |
| `groq-v3` | 22,4% (hạng 1/4; cách hạng kế: chưa rõ) | 8,3% (hạng 2/4; cách hạng kế: chưa rõ) | 37,5% (hạng 1/4; cách hạng kế: chưa rõ) | 60,3% (hạng 3/4; cách hạng kế: chưa rõ) |
| `fw-phowhisper-large` | 24,3% (hạng 3/4; cách hạng kế: chưa rõ) | 8,1% (hạng 1/4; cách hạng kế: chưa rõ) | 43,9% (hạng 4/4; hạng cuối) | 42,4% (hạng 1/4; cách hạng kế: chưa rõ) |
| `fw-whisper-v3` | 28,0% (hạng 4/4; hạng cuối) | 8,3% (hạng 3/4; cách hạng kế: rõ) | 38,2% (hạng 2/4; cách hạng kế: chưa rõ) | 64,1% (hạng 4/4; hạng cuối) |

### Khoảng cách giữa hai hạng liền kề

| Cột | Hai hạng liền kề (WER thô) | Chênh lệch | CI 95% ghép cặp | Khoảng cách | Số câu ghép |
|---|---|---|---|---|---|
| ViMedCSS clean, plain | hạng 1 `groq-v3` trừ hạng 2 `groq-turbo` | -1,6 điểm | [-5,5; +1,5] | chưa rõ | 100 |
| ViMedCSS clean, plain | hạng 2 `groq-turbo` trừ hạng 3 `fw-phowhisper-large` | -0,2 điểm | [-4,2; +4,4] | chưa rõ | 100 |
| ViMedCSS clean, plain | hạng 3 `fw-phowhisper-large` trừ hạng 4 `fw-whisper-v3` | -3,7 điểm | [-9,1; +1,7] | chưa rõ | 100 |
| FLEURS, plain | hạng 1 `fw-phowhisper-large` trừ hạng 2 `groq-v3` | -0,3 điểm | [-1,1; +0,7] | chưa rõ | 300 |
| FLEURS, plain | hạng 2 `groq-v3` trừ hạng 3 `fw-whisper-v3` | -0,0 điểm | [-0,3; +0,3] | chưa rõ | 300 |
| FLEURS, plain | hạng 3 `fw-whisper-v3` trừ hạng 4 `groq-turbo` | -1,4 điểm | [-2,4; -0,6] | rõ | 300 |
| tech-test, plain | hạng 1 `groq-v3` trừ hạng 2 `fw-whisper-v3` | -0,7 điểm | [-2,7; +1,3] | chưa rõ | 508 |
| tech-test, plain | hạng 2 `fw-whisper-v3` trừ hạng 3 `groq-turbo` | -1,9 điểm | [-4,3; +0,4] | chưa rõ | 508 |
| tech-test, plain | hạng 3 `groq-turbo` trừ hạng 4 `fw-phowhisper-large` | -3,7 điểm | [-6,4; -1,1] | rõ | 508 |
| tech-test, IT | hạng 1 `fw-phowhisper-large` trừ hạng 2 `groq-turbo` | -2,8 điểm | [-5,7; +0,2] | chưa rõ | 508 |
| tech-test, IT | hạng 2 `groq-turbo` trừ hạng 3 `groq-v3` | -15,0 điểm | [-18,6; -11,6] | rõ | 508 |
| tech-test, IT | hạng 3 `groq-v3` trừ hạng 4 `fw-whisper-v3` | -3,9 điểm | [-10,6; +2,1] | chưa rõ | 508 |

### Ảo giác trên clip không lời (ViMedCSS, lượt cũ)

Chỉ có ở lượt ViMedCSS cũ; hai bộ mới không có clip không lời.

| Model (plain) | Ảo giác trên clip không lời, sau lọc | Ảo giác trên clip không lời, trước lọc |
|---|---|---|
| `groq-turbo` | 0,0% (0/40) | 100,0% (40/40) |
| `groq-v3` | 10,0% (4/40) | 100,0% (40/40) |
| `fw-phowhisper-large` | 95,0% (38/40) | 100,0% (40/40) |
| `fw-whisper-v3` | 17,5% (7/40) | 100,0% (40/40) |

### Chi phí và cách chạy

USD thực tính của Groq cao hơn giá niêm yết khi clip ngắn, vì luật tối thiểu cho mỗi request; cột ViMedCSS tính trên cả lượt cũ (gồm điều kiện nhiễu và clip không lời).

| Model | Cách chạy | Giá niêm yết USD / giờ (Groq) | USD / giờ thực tính: ViMedCSS clean, plain | USD / giờ thực tính: FLEURS, plain | USD / giờ thực tính: tech-test, plain | USD / giờ thực tính: tech-test, IT |
|---|---|---|---|---|---|---|
| `groq-turbo` | API Groq (gọi qua mạng) | $0,040 | $0,053 | $0,042 | $0,113 | $0,113 |
| `groq-v3` | API Groq (gọi qua mạng) | $0,111 | $0,146 | $0,117 | $0,315 | $0,315 |
| `fw-phowhisper-large` | tự chạy trên GPU (faster-whisper) | không có giá API, cần máy GPU | $0,000 (không tính phí API) | $0,000 (không tính phí API) | $0,000 (không tính phí API) | $0,000 (không tính phí API) |
| `fw-whisper-v3` | tự chạy trên GPU (faster-whisper) | không có giá API, cần máy GPU | $0,000 (không tính phí API) | $0,000 (không tính phí API) | $0,000 (không tính phí API) | $0,000 (không tính phí API) |

## Cảnh báo

- **Cỡ mẫu nhỏ, khoảng tin cậy rộng**: cỡ mẫu của mỗi bộ nhỏ, nên chênh lệch nhỏ hơn khoảng tin cậy không có ý nghĩa và thứ hạng sát nhau có thể đảo khi đổi mẫu.
   Số liệu: FLEURS 300 câu; tech-test 508 câu; CI 95% của WER rộng 1,7 đến 14,6 điểm phần trăm.
- **FLEURS có thể đã nằm trong dữ liệu huấn luyện hoặc đánh giá** của Whisper hoặc PhoWhisper; điều này chưa kiểm chứng được, nên số FLEURS có thể lạc quan.
   Số liệu: FLEURS 300 câu.
- **Transcript tech-test chưa kiểm chứng**: nhãn chuẩn có thể sai. Số câu mà mọi lượt plain chạy đủ đều sai nhiều là dấu hiệu nhãn sai, không phải bằng chứng.
   Số liệu: 42/508 câu có WER lớn hơn 50% ở cả 4 lượt plain chạy đủ (ngưỡng do Claude chọn); chỉ là dấu hiệu nhãn sai.
- **License**: tech-test là BY-NC, dùng cho đồ án thì được, nhưng nếu the company dùng thương mại thì cần pháp lý xem xét trước.
   Số liệu: FLEURS: CC-BY-4.0; tech-test: CC BY-NC 4.0.
- **Chữ số và số đọc thành chữ**: Whisper có thể viết số bằng chữ trong khi bản chuẩn viết bằng chữ số (hoặc ngược lại), và chuẩn hoá giữ nguyên chữ số, nên câu có số bị tính lỗi dù đọc đúng.
   Số liệu: FLEURS: 1,1% số từ của bản chuẩn có chữ số; tech-test: 0,1% số từ của bản chuẩn có chữ số.
- **Chỉ clean, chưa đo nhiễu**: hai bộ mới chỉ clean (âm thanh sạch), không có điều kiện nhiễu; chịu nhiễu chỉ có ở lượt ViMedCSS cũ.
- **Quy tắc từ ASCII là heuristic**: từ tiếng Anh trùng với âm tiết tiếng Việt bị bỏ, và từ ASCII tiếng Việt không dấu hiếm gặp có thể bị giữ nhầm; độ đúng từ ASCII chỉ là chỉ báo thô.
- **Độ trễ** chỉ so được trong cùng nơi chạy: Groq qua mạng và Kaggle trên GPU dùng chung là hai phép đo khác bản chất.
- **So sánh nhiều lần**: các khoảng tin cậy ghép cặp chưa được hiệu chỉnh, nên một số khác biệt rõ có thể là ngẫu nhiên.
   Số liệu: 16 khoảng tin cậy ghép cặp trong phần so sánh.
