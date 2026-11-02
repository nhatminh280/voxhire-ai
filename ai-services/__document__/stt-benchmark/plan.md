# Benchmark STT tiếng Việt (dataset công khai): Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Đo và so sánh các cấu hình STT tiếng Việt trên dataset công khai (không thu âm), để chọn STT cho VoxHire.

**Architecture:** Bộ công cụ độc lập trong `ai-services/evaluation/stt/`, có venv riêng và không đụng code dịch vụ. Gồm 4 bước:
(1) chuẩn bị dữ liệu: tải, chọn mẫu, đưa về 16 kHz mono, tạo bản làm méo, tạo clip không lời;
(2) chạy từng cấu hình STT, lưu kết quả thô dạng JSONL;
(3) chấm điểm;
(4) xuất báo cáo Markdown kèm cảnh báo.
Phần chạy model tự host được đóng gói thành notebook Kaggle để người dùng tự chạy (GPU miễn phí).

**Tech Stack:** Python 3.12, `datasets`/`huggingface_hub`, `soundfile`, `numpy`, `ffmpeg` (CLI), `jiwer`, `httpx` (Groq OpenAI-compatible), `faster-whisper` (chỉ trên Kaggle), `azure-cognitiveservices-speech` (khi có khoá).

**Spec:** quyết định của người dùng ngày 02/11/2026 (chat) + `docs/orchestrator/nghien-cuu-stt-tieng-viet.md` (mục 3 quick wins, mục 4 giao thức) + `docs/orchestrator/tong-hop-loi-va-huong-giai-quyet.md` (A1–A7).

## Global Constraints

- Không sửa code dịch vụ (`app/`, `backend/`, `frontend/`, `tts-vi/`). Chỉ thêm file dưới `ai-services/evaluation/stt/` và `ai-services/__document__/stt-benchmark/`.
- Venv riêng: `ai-services/evaluation/stt/.venv` (gitignore), `requirements.txt` riêng. Không thêm dependency vào `ai-services/requirements*.txt`.
- Dữ liệu âm thanh và kết quả thô **không commit**: `ai-services/evaluation/stt/data/`, `runs/` vào `.gitignore` của thư mục này. Chỉ commit code, `manifest` (id mẫu + nguồn), báo cáo kết quả.
- Khoá API chỉ đọc từ `.env` gốc repo (`STT_VI_API_KEY` = Groq) hoặc biến môi trường (`AZURE_SPEECH_KEY`, `AZURE_SPEECH_REGION`, `HF_TOKEN`). Không bao giờ in khoá, không ghi khoá vào file.
- Trần chi phí: tổng gọi API trả phí cho một lần chạy đầy đủ ≤ 3 USD; script in ước tính (giây âm thanh × giá) trước khi chạy và có `--dry-run`.
- Dataset: ưu tiên **GigaSpeech 2 (vi, test)** và **ViMedCSS (test)**; tiếng ồn **MUSAN** (hoặc tương đương mở). Ghi rõ license từng nguồn trong báo cáo. Không dùng VIVOS/Common Voice/FLEURS làm số chính (rủi ro đã nằm trong dữ liệu huấn luyện); nếu dùng thì chỉ làm tham khảo, ghi rõ.
- Cỡ mẫu: khoảng 100 câu mỗi bộ (seed cố định), cộng khoảng 40 clip không lời.
- Chuẩn hoá chấm điểm dùng một hàm duy nhất cho mọi hệ thống: chữ thường, bỏ dấu câu, **giữ dấu thanh**, chuẩn Unicode NFC, tách theo khoảng trắng (âm tiết).
- Báo cáo kết quả theo quy ước benchmark của dự án: ghi ngày, phiên bản model, cỡ mẫu, cảnh báo, và chỉ so sánh trong cùng một lượt chạy.
- Chú thích ngắn như code xung quanh; `(Claude chọn)` cạnh lựa chọn của Claude.

## Cấu hình STT

| id | Model | Nơi chạy | Ghi chú |
|---|---|---|---|
| `groq-turbo` | `whisper-large-v3-turbo` | Groq | Mốc so sánh (đang dùng) |
| `groq-v3` | `whisper-large-v3` | Groq | |
| `fw-phowhisper-large` | PhoWhisper-large (CT2) | Kaggle (faster-whisper) | |
| `fw-whisper-v3` | Whisper large-v3 (CT2) | Kaggle (faster-whisper) | Để tách ảnh hưởng của model với ảnh hưởng của nhà cung cấp |
| `azure-vi` | Azure Speech vi-VN | Azure | Chỉ chạy khi có khoá |

Mỗi cấu hình chạy hai chế độ: `plain` và `vocab` (Whisper: `prompt` / `initial_prompt` là đoạn tiếng Việt tự nhiên chứa thuật ngữ; Azure: Phrase List). Với ViMedCSS, danh sách thuật ngữ lấy từ chính các đoạn tiếng Anh trong bộ test (ghi rõ là "oracle vocab" trong báo cáo). Với GigaSpeech 2, chế độ `vocab` dùng một danh sách IT cố định (kiểm tra prompt có làm hại câu không liên quan không).

## Số đo

- WER, CER (jiwer) theo từng bộ và từng điều kiện (`clean`, `noisy`, `badmic`).
- CS-WER: lỗi chỉ tính trên các đoạn tiếng Anh của ViMedCSS (nếu bộ có nhãn đoạn; nếu không thì tính độ đúng của các từ ASCII trong bản chuẩn, ghi rõ cách tính).
- Tỉ lệ bịa: trên clip không lời, tỉ lệ clip ra chữ khác rỗng, trước và sau bộ lọc.
- Cắt nhầm: tỉ lệ câu có lời bị bộ lọc xoá thành rỗng.
- Độ trễ: thời gian gọi trung vị và p95 (chỉ so trong cùng nơi chạy).
- Chi phí ước tính USD/giờ âm thanh.

Bộ lọc (áp như hậu xử lý, đo riêng): bỏ segment khi `no_speech_prob > 0.6` **và** `avg_logprob < -1.0`, hoặc `compression_ratio > 2.4`; blocklist cụm bịa đã chuẩn hoá ("hãy subscribe cho kênh", "cảm ơn các bạn đã theo dõi", "đăng ký kênh", "hẹn gặp lại các bạn trong video", "cảm ơn các bạn đã xem video"); bỏ kết quả chỉ có 1 âm tiết khi âm thanh < 0,6 s *(Claude chọn các ngưỡng; ghi trong báo cáo là ngưỡng khởi điểm)*.

## Review Focus

1. Chuẩn hoá sai (mất dấu thanh, Unicode NFD vs NFC) làm WER sai lệch: test `test_normalize_keeps_tones_and_nfc`.
2. Ghép nhầm id mẫu giữa bản gốc và bản làm méo: test `test_degraded_ids_map_to_reference`.
3. Bộ lọc xoá lời thật: đo "cắt nhầm" trên cả ba điều kiện.
4. Lộ khoá trong log hoặc file kết quả: test `test_runs_contain_no_secrets`.
5. Groq tính tối thiểu 10 giây mỗi request: ước tính chi phí phải tính theo luật này.

---

### Task 1: Chuẩn bị dữ liệu và kiểm quyền truy cập

**Files:** Create `ai-services/evaluation/stt/{README.md, requirements.txt, .gitignore, prepare.py, normalize.py, tests/test_prepare.py}`

- [ ] Xác minh cách tải (repo Hugging Face hay URL), điều kiện truy cập (gated/không) và license của GigaSpeech 2 (vi test), ViMedCSS (test) và MUSAN (noise). Ghi vào `README.md`. Nguồn nào gated mà chưa có `HF_TOKEN` thì dừng nguồn đó và ghi rõ trong report; vẫn làm tiếp với nguồn tải được.
- [ ] `prepare.py`:
  - Chọn khoảng 100 câu mỗi bộ (seed 13), ghi `manifest.jsonl` (`id`, `set`, `source_id`, `text`, `duration_s`, `en_spans` nếu có).
  - Xuất wav 16 kHz mono.
  - Tạo bản `noisy`: trộn tiếng ồn MUSAN ở SNR 5 dB và 10 dB, mỗi câu một mức xen kẽ, cố định theo seed.
  - Tạo bản `badmic`: lọc thông dải 300–3400 Hz, nén mp3 32 kbps rồi giải nén.
  - Tạo khoảng 40 clip không lời (5–20 s): im lặng, tiếng ồn MUSAN, gõ phím nếu có trong MUSAN.
- [ ] `normalize.py`: `normalize(text) -> str` theo Global Constraints.
- [ ] Tests: `test_normalize_keeps_tones_and_nfc`, `test_degraded_ids_map_to_reference`, `test_manifest_is_deterministic` (cùng seed thì cùng id).
- [ ] Commit `feat(stt-bench): chuan bi du lieu va chuan hoa`.

### Task 2: Chạy Groq và chấm điểm

**Files:** Create `ai-services/evaluation/stt/{run_groq.py, score.py, report.py, tests/test_score.py}`

- [ ] `run_groq.py --config groq-turbo|groq-v3 --mode plain|vocab [--dry-run] [--limit N]`: gọi `POST {STT_VI_BASE_URL}/audio/transcriptions` với `language=vi`, `temperature=0`, `response_format=verbose_json`, `prompt` khi `vocab`. Lưu mỗi câu một dòng vào `runs/<config>-<mode>.jsonl` (`id`, `text`, `segments` gồm `no_speech_prob`, `avg_logprob`, `compression_ratio`, `latency_s`). Tôn trọng rate limit (retry có backoff khi 429). In ước tính chi phí theo luật tối thiểu 10 giây/request trước khi chạy.
- [ ] `score.py`: tính mọi số đo ở mục "Số đo", trước và sau bộ lọc.
- [ ] `report.py`: xuất `ai-services/__document__/stt-benchmark/ket-qua-<ngày>.md` gồm bảng theo bộ × điều kiện × cấu hình × chế độ, các cảnh báo (cỡ mẫu, rủi ro đã học, oracle vocab, độ trễ chỉ so trong cùng nơi chạy) và license các nguồn.
- [ ] Tests: `test_wer_on_known_pair`, `test_filter_drops_blocklisted`, `test_filter_keeps_normal_speech`, `test_runs_contain_no_secrets`.
- [ ] Chạy thật `groq-turbo` và `groq-v3`, mỗi cái 2 chế độ, trên toàn bộ dữ liệu; xuất báo cáo.
- [ ] Commit `feat(stt-bench): chay Groq, cham diem, bao cao` (không commit `data/`, `runs/`).

### Task 3: Notebook Kaggle cho faster-whisper và runner Azure

**Files:** Create `ai-services/evaluation/stt/{kaggle_faster_whisper.ipynb, run_azure.py, KAGGLE.md}`

- [ ] Notebook:
  - Cài `faster-whisper`, đọc thư mục dữ liệu (người dùng tải lên làm Kaggle Dataset dạng zip `data/` + `manifest.jsonl`).
  - Chạy `fw-phowhisper-large` và `fw-whisper-v3` (2 chế độ, `vad_filter=False` để công bằng, `beam_size=5`, `temperature=0`, `language="vi"`).
  - Ghi `runs/*.jsonl` cùng định dạng với Task 2 (các trường segment theo faster-whisper).
  - Model id: tìm bản CT2 phù hợp (ứng viên `kiendt/PhoWhisper-large-ct2`, `Systran/faster-whisper-large-v3`); kiểm tra id có thật trước khi ghi.
- [ ] `KAGGLE.md`: hướng dẫn từng bước bằng tiếng Việt (bật GPU T4, tải dữ liệu lên, chạy, tải `runs/` về và đặt vào `evaluation/stt/runs/`).
- [ ] `run_azure.py --mode plain|vocab`: Azure Speech SDK, `vi-VN`, Phrase List khi `vocab`, cùng định dạng kết quả. Thiếu `AZURE_SPEECH_KEY` thì thoát với thông báo rõ ràng.
- [ ] `report.py` tự gộp mọi file trong `runs/`.
- [ ] Commit `feat(stt-bench): notebook Kaggle va runner Azure`.
