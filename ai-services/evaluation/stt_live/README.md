# STT trong buổi live: tìm nguyên nhân chép sai (20/11/2026)

Lần kiểm tay v2 (`docs/orchestrator/kiem-tay-worker-v2.md`) cho bản chép rất sai ở `quan_sat` và `ai`. Vòng này đo **cùng câu, cùng
giọng, cùng micro laptop**: người dùng đọc trong một buổi `ai` thật (LiveKit Cloud, worker v2, `STT_AUDIO_DUMP_DIR` bật, commit
1653ae9) đúng các câu đã ghi bằng trang Gradio ngày 13/11 (`evaluation/asr_fix/data/nguoi1/`: s01+s02, s05, l01). Sau đó gửi lại
cho Groq `whisper-large-v3` (temperature 0, không prompt trừ khi ghi) ba dạng âm thanh. Mã: `diag.py` (mức âm, ba dạng),
`prompt_ab.py` (từng mẩu có / không prompt từ vựng của buổi). Âm thanh không commit (giọng người dùng, nằm ở `/tmp/v2check/audio`).

## Âm thanh qua LiveKit không phải thủ phạm

- Mẩu live: 24 kHz, đỉnh −2,5 … −8,9 dBFS, RMS −18 … −25 dBFS, sàn nhiễu −48 … −70 dBFS (SNR 29–45 dB), không rè. Bản Gradio:
  16 kHz, RMS −25 … −27 dBFS, SNR 27–33 dB. Live **to và sạch hơn**.
- Năng lượng trên 4 kHz ở live thấp hơn (0,03–1,5 % so với 1,3–5,5 %): băng tần bị cắt bớt (Opus / xử lý của trình duyệt). Theo số
  dưới, không làm tăng lỗi.

## WER theo dạng âm thanh (không prompt)

| Câu | Gradio, cả câu | Live, các mẩu ghép lại | Live, từng mẩu (như hệ thống) |
|---|---|---|---|
| A1 = s01 + s02 (39 từ, 4 mẩu: 3,7 / 7,5 / 2,5 / 3,6 s) | 10,3 % | 10,3 % | 15,4 % |
| A2 = s05 (14 từ, 2 mẩu) | 28,6 % | 35,7 % | 28,6 % |
| A3 = l01 (84 từ, 3 mẩu 7–10 s) | 14,3 % | 14,3 % | 17,9 % |

## Prompt từ vựng trên từng mẩu (đúng prompt buổi đã dùng)

Prompt: "Trong buổi phỏng vấn, ứng viên nói về Sinh vien, biet Python, FastAPI, PostgreSQL, Redis, cuoi, Python, Swagger và API."

| Câu | Không prompt | Có prompt |
|---|---|---|
| A1 | 15,4 % | **51,3 %** (mẩu 2,5 s thành "Hãy đăng ký kênh để ủng hộ mình nhé!"; "em có tạo index" thành "Các bạn có thể tạo index") |
| A2 | 28,6 % | 21,4 % |
| A3 | 17,9 % | 20,2 % (đúng thuật ngữ hơn: PostgreSQL, Redis, 200 ms; nhưng bỏ chữ: 11 từ bị xoá) |

Trong buổi, `DualPromptSTT` chọn bản có prompt ở 7/10 mẩu (log `stt dual: chose prompted (ok)`); bộ chặn độ dài (0,8–1,5 lần) để
lọt các câu viết lại.

## Kết luận (nguyên nhân, theo bằng chứng)

1. **Cắt câu theo khoảng lặng ngắn:** VAD (silero, `min_silence_duration` mặc định 0,55 s) cắt ở mỗi lần ngừng hơi; mỗi mẩu gửi STT
   riêng, mất ngữ cảnh: +4 … +5 điểm WER, và mẩu ngắn dễ thành câu bịa. Ghép lại thì bằng bản ghi sạch.
2. **Prompt từ vựng hại mẩu ngắn:** gây câu bịa kiểu YouTube và viết lại / bỏ chữ; chỉ có lợi cho thuật ngữ ở mẩu dài. Vòng 13/11
   đo trên câu nguyên vẹn nên không thấy.
3. **Từ vựng của buổi lẫn chữ tiếng Việt không dấu** ("Sinh vien", "biet Python", "cuoi") từ CV không dấu của buổi thử: bị coi là
   thuật ngữ tiếng Anh. Lỗi của bước dựng từ vựng (CV thật cũng có thể không dấu).
4. **`quan_sat`** không có lớp nào (không prompt, không lọc câu bịa, không sửa lỗi, VAD `min_speech` 0,05 s): thêm mẩu "à", "ừ".
5. Còn lại là giới hạn của chính model trên thuật ngữ, cả với âm thanh sạch: "FastAPI" thành "API" / "FAT API", "Redis" thành
   "Reddit", "200 mili giây" thành "200ml": 10–14 % WER.

**Lưu ý:** một người nói, đọc câu soạn sẵn (không nói tự nhiên), 3 câu / 10 mẩu: cỡ mẫu rất nhỏ, chỉ dùng để chỉ hướng; buổi kiểm
tay trước nói tự nhiên và tệ hơn nhiều. Groq không tất định tuyệt đối dù temperature 0. Tiền STT vòng này < 0,01 USD.

## So ba bên, gửi file (`paid_bench.py`, 20/11)

Cùng âm thanh: 50 câu kit của `nguoi1` (Gradio 13/11) và ba câu live ở trên (ghép / từng mẩu). Mỗi bên chạy không từ vựng và có
từ vựng của buổi (`manifests.vocab_for`, bộ dựng từ vựng thật từ JD + CV hồ sơ kit): Groq qua prompt Whisper (lớp 1, natural),
Deepgram qua `keyterm`, AssemblyAI qua `keyterms_prompt`. WER sau ghép mảnh thuật ngữ (`metrics.scored_wer`), thuật ngữ đúng =
`term_counts`. Kết quả thô: `runs/2026-11-20-1604-paid-bench.json`.

| Bên (model chạy thật) | Kit 50 câu: WER / thuật ngữ, không từ vựng | Kit: có từ vựng | Live ghép (3): không / có | Live từng mẩu (3): không / có |
|---|---|---|---|---|
| Groq `whisper-large-v3` | 16,4 % / 51 % | 13,1 % / 83 % | 15,3 % / 12,4 % | 18,2 % / 26,3 % |
| Deepgram `nova-3` (`general-nova-3`, vi) | 15,9 % / 39 % | **27,0 %** / 64 % | 19,0 % / 29,9 % | 18,2 % / 38,7 % |
| AssemblyAI `assemblyai-stt-3-7` (vi) | 15,3 % / 58 % | **10,0 % / 86 %** | 12,4 % / 12,4 % | 21,9 % / 21,2 % |

- Groq lặp lại đúng số vòng 13/11 (16,4 % / 13,1 %): bộ đo ổn định.
- AssemblyAI STT-3.7 + keyterms tốt nhất trên câu nguyên vẹn, hơn Groq + prompt ~3 điểm WER; Deepgram + keyterm làm hỏng WER
  (một phần do `smart_format` đổi số thành chữ, "110" thành "một trăm mười": chưa tách riêng ảnh hưởng này).
- Gửi từng mẩu thì cả ba đều tệ: **cắt mẩu là vấn đề chính, không tự hết khi đổi nhà cung cấp gửi file.**

**Lưu ý:** một người nói, câu đọc sẵn, mic laptop; 50 câu, chưa tính khoảng tin cậy. Giá (theo trang hãng, 20/11): Groq ~0,11 USD/giờ,
AssemblyAI STT-3.7 gửi file 0,21 USD/giờ, nghe trực tiếp 0,30–0,45 USD/giờ.

## AssemblyAI nghe trực tiếp (`aai_stream_bench.py`, 20/11)

v3 websocket như `livekit-plugins-assemblyai` 1.6.9 (`speech_model=universal-3-5-pro`, `language_codes=["vi"]`,
`format_turns`), âm thanh gửi theo tốc độ thật (50 ms), rồi 2,5 s im. Tài khoản dùng thử từ chối nhiều luồng ("Too many concurrent
sessions", kể cả khi chạy lần lượt), nên chỉ 22 câu (không từ vựng) / 20 câu (có từ vựng) chạy được; so trên **đúng các câu đó**:

| Cùng câu | Không từ vựng (22) | Có từ vựng (20) |
|---|---|---|
| AssemblyAI nghe trực tiếp | 22,2 % | 15,8 % |
| AssemblyAI gửi file (STT-3.7) | 15,5 % | 11,4 % |
| Groq gửi file (cả câu) | 16,9 % | 14,5 % |

Bản chép cuối tới sau lời nói cuối: p50 0,56 s, p90 ~1,7 s (từ Việt Nam). 17/22 câu ra một lượt, có câu bị tách 2–5 lượt.

**Kết luận chung của vòng 20/11:** chính xác nhất là gửi **cả lượt** cho model gửi file (AssemblyAI STT-3.7 + keyterms, rồi Groq +
prompt). Nghe trực tiếp nhanh nhưng kém hơn; Deepgram + keyterm kém nhất. Lỗi lớn nhất của hệ thống hiện tại là cắt mẩu + prompt trên
mẩu ngắn, không phải nhà cung cấp. Lưu ý như trên: một người, câu đọc sẵn, cỡ mẫu nhỏ, chưa tính khoảng tin cậy.

## Thời gian chép lại cả lượt (`latency_bench.py`, `latency_warm.py`, `whole_turn_replay.py`, 20/11)

Buổi m-stt3 (sau Task 1–4): cả hai lượt dài `turn stt: fallback (late)`. Ngân sách thật không phải 1,5 s: LiveKit lùi mốc
"ngừng nói" về trước đúng khoảng im lặng của VAD (silero 0,55 s, `audio_recognition.py:1425`) rồi chốt lượt 1,5 s sau mốc
đó; lượt chép lại bắt đầu ở END của VAD nên chỉ còn **~0,95 s**. 23 mục (13 câu ≥ 10 s: kit dài, 3 câu trả lời 20/11,
2 lượt m-stt3; 10 câu kit 4–10 s), Groq whisper-large-v3, có prompt; tỉ lệ xong trong 0,95 s (tất cả / câu ≥ 10 s):

| Cách gửi | Kịp 0,95 s | Câu ≥ 10 s p90 | WER | Thuật ngữ |
|---|---|---|---|---|
| DualPromptSTT, 2 yêu cầu wav (trước Task 5) | 36% / 3% | 1,46 s | 13,6% | 82/96 |
| 1 yêu cầu wav | 45–52% / 7–15% | 1,33–1,75 s | 13,6% | 82/96 |
| 1 yêu cầu flac | 58% / 30% | 1,27 s | 13,6% | 82/96 |
| 1 yêu cầu opus 32 kbit/s (ffmpeg) | 80–95% / 69–92% | 0,95–1,05 s | 13,2% | 81/96 |
| opus complexity 0, nén lúc END | 84% / 73% | 1,06 s | 14,1% | 78/96 |
| **Task 5: `OpusTurnAudio` + `WholeTurnClient`** (phát theo thời gian thật) | **97% / 96%** | **0,86 s** (max 1,13) | **13,2%** | **81/96** |

Task 5: END → chữ p50 0,63 s; `ogg_bytes()` p90 5,8 ms; nén trong `push` p99 ≤ 1,8 ms mỗi khung 20 ms. Kết nối giữ sẵn
không nhanh hơn rõ (thời gian nằm ở tải lên + Groq xử lý). Lưu ý: chưa tính bước sửa chữ (5–50 ms, LLM tắt) chạy sau STT
trong cùng lượt nền; khoá Groq hiện ~20 yêu cầu/phút (429 khi đo dồn), cần nâng gói trước khi chạy nhiều buổi.
Caveat: một người nói (nguoi1), mic laptop; số trong một vòng đo, so trong cùng vòng.
