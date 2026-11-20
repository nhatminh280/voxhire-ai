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
