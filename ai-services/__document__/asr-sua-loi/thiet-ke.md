# Lớp sửa lỗi nhận dạng giọng nói (ASR Error Correction) — thiết kế

Bản 05/11/2026. Người quyết định: người dùng (chủ đồ án). Chỗ ghi *(Claude chọn)* là mặc định Claude đặt, người dùng
có thể đổi.

## 1. Vì sao

Ứng viên nói tiếng Việt chen thuật ngữ tiếng Anh, phát âm tiếng Anh không chuẩn. STT (Groq `whisper-large-v3`) chép
thuật ngữ thành chữ Việt nghe gần giống ("pandas" → "bản đồ") và đôi khi chép méo cả câu tiếng Việt ("sinh tác",
"giết các hàm" ở buổi 04/11). Agent bám chữ sai nên **hỏi lạc đề ngay trong buổi**, transcript và báo cáo chấm điểm
cũng sai theo. Prompt v7 đã dặn LLM "hiểu theo ngữ cảnh" nhưng chữ sai vẫn đi vào ngữ cảnh và transcript.

Số hiện có (benchmark `vi-asr-tech-test`, 508 câu, `ai-services/__document__/stt-benchmark/ket-qua-2026-11-03-bo-moi.md`):
v3 WER 37,5 %, **độ đúng từ tiếng Anh 60,7 %**; prompt IT cố định làm v3 **tệ đi 22,7 điểm**.

## 2. Mục tiêu, không làm, không được xảy ra

**Mục tiêu:** chữ agent nhận được có thuật ngữ tiếng Anh viết đúng dù phát âm lệch; câu tiếng Việt bị chép méo được
sửa khi chắc chắn.

**Bộ đo (người dùng chốt 05/11):** ứng viên có nhiều giọng, không chỉ người dùng, nên đo trên nhiều người nói:
- **Bộ tự ghi:** 3 người trong team, mỗi người đọc cùng ~40 câu Claude soạn (tiếng Việt chen thuật ngữ IT, kèm JD/CV
  giả định của từng câu). Nhãn thuật ngữ biết chắc vì câu do mình soạn. Đây là thước đo chính cho độ đúng thuật ngữ.
  Âm thanh và transcript không commit (như các bộ benchmark khác).
- **`vi-asr-tech-test` (nhiều người nói):** thước đo phụ, kiểm WER không tệ đi. Thêm một tập con ~150 câu được gắn
  nhãn thuật ngữ bằng tay *(Claude chọn)* để có số thuật ngữ tin hơn chỉ số "từ ASCII".
- **Từ vựng khi đo phải giống thật:** lấy từ JD/CV giả định, thiếu một phần thuật ngữ và có thuật ngữ thừa, không lấy
  từ đáp án *(Claude chọn; chế độ `vocab` cũ của benchmark lấy từ đáp án nên quá lạc quan)*.

**Thành công khi** (cùng một lượt chạy, trên cả bộ tự ghi lẫn tech-test):
- Độ đúng từ tiếng Anh tăng rõ so với v3 thô (60,7 %) *(Claude chọn mốc: ≥ 75 %)*.
- WER phần còn lại không tăng *(Claude chọn: ≤ +1 điểm)*.
- Thời gian thêm vào mỗi lượt, đo từ lúc STT trả chữ tới lúc gửi chữ cho Orchestrator: **p95 < 1 s** (người dùng chốt
  "< 1 s"); trung vị càng gần 0 càng tốt.
- Buổi thật: không còn ca agent hỏi lạc đề vì thuật ngữ bị chép sai.

**Không làm:** sửa ngữ pháp, làm câu "hay hơn", dịch, tóm tắt; đổi model STT (việc của benchmark STT); streaming STT.

**Không được xảy ra (người dùng chốt):** **đổi nghĩa câu trả lời của ứng viên.** Ứng viên nói sai kiến thức thì giữ
nguyên sai. Không chắc thì giữ chữ gốc. Không thêm ý, không bớt ý.

## 3. Thiết kế (ba lớp, rẻ trước đắt sau)

```
âm thanh ─▶ VAD ─▶ STT (+ từ vựng của buổi, lớp 1) ─▶ chữ thô
          ─▶ lớp 2: dò chữ gần âm trong từ vựng (ms)
          ─▶ lớp 3: LLM nhỏ, chỉ khi còn chỗ đáng ngờ, có hạn giờ (< 1 s)
          ─▶ chữ đã sửa ─▶ bộ lọc câu bịa / "ừm" hiện có ─▶ Orchestrator
```

### Lớp 1 — Bơm từ vựng động (Dynamic Custom Vocabulary)
- Mỗi buổi dựng một **từ vựng của buổi**: thuật ngữ trong JD, CV (`cv_fields`), kế hoạch phỏng vấn (câu hỏi chính,
  kỹ năng) và đề bài code (tên hàm, thư viện). Giữ bản gốc viết đúng (`FastAPI`, `PostgreSQL`, `pandas`).
- Truyền cho Whisper qua tham số `prompt` (plugin `livekit.plugins.openai.STT` có `prompt`). Dạng prompt (danh sách
  hay câu tự nhiên) và độ dài **chọn bằng benchmark**: bộ công cụ đã có chế độ `vocab` / `vocabnat`; prompt IT cố định
  đã bị loại vì làm v3 tệ đi.
- Nếu benchmark cho thấy prompt làm hại: bỏ lớp 1, từ vựng vẫn dùng cho lớp 2 và 3.

### Lớp 2 — Dò chữ gần âm (không LLM)
- So các cụm 1–3 chữ của câu với từ vựng của buổi theo **độ gần âm** (bỏ dấu, chuẩn hoá cách đọc tiếng Việt của từ
  tiếng Anh; có thể dùng `sea_g2p` sẵn trong repo cho chiều ngược lại) và độ gần chữ.
- Chỉ thay khi khớp **rất chắc** (ngưỡng chọn bằng benchmark) và chữ thô **không phải** một từ tiếng Việt hợp lệ có
  nghĩa trong ngữ cảnh *(Claude chọn: danh sách từ thông dụng để chặn, ví dụ "bản đồ" là từ thật nên lớp 2 không tự
  thay; ca đó để lớp 3)*. Khớp vừa phải thì **đánh dấu đáng ngờ** cho lớp 3.
- Chạy vài mili giây, luôn chạy.

### Lớp 3 — Sửa theo ngữ cảnh bằng LLM (Contextual Post-Processing)
- Chỉ gọi khi câu còn **chỗ đáng ngờ** (lớp 2 đánh dấu, hoặc có chữ không khớp từ điển trong câu nói về kỹ thuật).
  Câu ngắn kiểu "Có", "Dạ đúng rồi" không gọi.
- Đầu vào: câu thô, chỗ đáng ngờ, từ vựng của buổi, câu hỏi agent vừa hỏi. Đầu ra **có cấu trúc**: danh sách
  `{từ gốc, từ sửa, lý do}` chỉ gồm thay thế từng cụm; code áp dụng, **không nhận câu viết lại**. Thay thế nào làm đổi
  số chữ quá giới hạn hoặc thêm/bỏ phủ định ("không", "chưa"…) thì bị bỏ.
- Model **nhỏ, nhanh**: chọn theo đo thật p95 < 0,8 s (ứng viên: model nhỏ trên Groq vì key Groq đã có; gemma-4-31b
  qua OpenRouter ~1,9 s là quá chậm). Hết hạn giờ → dùng chữ của lớp 2, không chờ.

### Lớp 3b — Chia nhỏ audio xử lý cuốn chiếu (Chunking)
- Mục đích duy nhất: **giấu thời gian của lớp 1–3 với câu dài**. Trong lúc ứng viên còn nói, cắt đoạn ở các chỗ ngừng
  ngắn (ví dụ ≥ 0,4 s), gửi STT và sửa từng đoạn ngay; đoạn sau nhận chữ đoạn trước làm ngữ cảnh. Khi hết lượt (ngừng
  1,5 s như cũ) chỉ còn đoạn cuối phải làm.
- Không đổi luật hết lượt (1,5 s) và luật gộp mảnh của Đợt 2.
- **Làm sau cùng và chỉ khi đo thấy cần** *(Claude chọn)*: STT hiện chỉ ~0,5–1 s; chia nhỏ có rủi ro cắt giữa từ làm
  STT sai thêm. Bật khi log cho thấy câu dài vượt ngân sách 1 s.

### Áp dụng và lưu vết
- Chỉ trên **đường orchestrator**, buổi tiếng Việt *(Claude chọn: buổi tiếng Anh để sau)*. Đường legacy không đổi.
- Chữ **đã sửa** đi vào Orchestrator (agent, guard, transcript gửi BE). **Chữ gốc và danh sách thay thế lưu phía AI**,
  trong dữ liệu buổi của Orchestrator (trường tuỳ chọn, tương thích ngược với checkpoint), để Claude và người dùng đối
  chiếu (người dùng chốt 05/11). Không sửa BE: viết thêm một yêu cầu cho team BE (trường phụ trong transcript để HR và
  Inspector xem chữ gốc) vào `docs/orchestrator/de-xuat-be-fe.md`. Tới khi BE làm, HR chỉ thấy bản đã sửa.
- Sửa **theo từng đoạn** STT trả về (mỗi `FINAL_TRANSCRIPT`); không sửa lại đoạn đã gửi. Ngân sách < 1 s áp cho đoạn
  cuối của lượt (lúc ứng viên đang chờ) *(Claude chọn)*. Ngữ cảnh lớp 3: câu agent vừa hỏi + các đoạn trước cùng lượt.
- Từ vựng của buổi: JD + CV có sẵn ở worker; kế hoạch phỏng vấn và đề bài lấy qua hợp đồng Orchestrator (mở rộng
  trong `ai-services`, ghi vào `docs/orchestrator/hop-dong-api.md`); làm mới khi sang phần làm bài *(Claude chọn)*.
- STT tiếng Việt thật là Groq `whisper-large-v3` (giới hạn `prompt` ~224 token: cắt từ vựng theo độ ưu tiên); endpoint
  không nhận `prompt` thì lớp 1 không làm gì *(Claude chọn)*.
- Chỉ bật khi ngôn ngữ buổi đúng là `vi` *(Claude chọn)*.
- Lớp 3 lỗi / quá giờ / hết lượt gọi → dùng chữ lớp 2, log số đếm. Được dùng model nhỏ ngoài Groq (OpenRouter) nếu
  Groq không đạt chất lượng tiếng Việt *(Claude chọn)*. Chi phí benchmark ≤ 2 USD, in ước tính trước *(Claude chọn)*.
- Luật chống đổi nghĩa *(Claude chọn, cố định và có test)*: mỗi thay thế đổi tối đa 3 chữ; bỏ mọi thay thế thêm/bớt
  chữ phủ định hoặc cấm đoán (`không`, `chưa`, `chẳng`, `chả`, `đâu`, `đừng`, `không phải`, `chưa từng`, `không hề`,
  `chưa bao giờ`) hoặc đổi số; danh sách từ thông dụng để chặn lớp 2 lấy từ nguồn có license mở (builder chọn, ghi
  license).
- Log container chỉ ghi số đếm và thời gian (`asr fix: 2 replaced, 1 suspect, llm 420 ms`), **không ghi chữ** (quy
  ước sẵn có). Muốn xem chữ gốc/đã sửa khi chạy thử thì xem transcript, hoặc bật một cờ chỉ dành cho máy dev
  *(Claude chọn: tắt mặc định)*.
- Nằm cạnh các bộ lọc sẵn có trong `OrchestratorVoiceAgent.stt_node` (`app/agents/interview/agent.py`), **trước** bộ
  lọc câu bịa và `is_unclear`.

## 4. Ràng buộc

- Chỉ sửa `ai-services/` và `docs/orchestrator/`; không sửa BE/FE, `docker-compose*.yml`, `configs/*.yml`.
- Một session khác làm `ai-services/evaluation/stt/` và `__document__/stt-benchmark/`: phần đo của lớp này dùng thư mục
  riêng hoặc phối hợp, không ghi đè số cũ; mọi số trong báo cáo do code sinh, so trong cùng một lượt chạy.
- Không gọi LLM/STT thật trong test; benchmark ghi rõ chi phí ước tính trước khi chạy.
- Khoá chỉ ở `.env`; không log lời ứng viên.

## 5. Để builder quyết

Thuật toán gần âm cụ thể và ngưỡng; cách tách từ vựng từ JD/CV/kế hoạch/đề; model và prompt lớp 3 (theo đo); cấu trúc
lưu chữ gốc + thay thế; cách đo thời gian thêm vào mỗi lượt; cờ bật/tắt (mặc định bật sau khi đạt mốc đo); thứ tự làm
(đề xuất: bộ đo + kịch bản ghi âm → lớp 2 → đo → lớp 1 → đo → lớp 3 → đo → chunking nếu cần).

Ca "pandas" → "bản đồ": "bản đồ" là từ thật nên lớp 2 không tự thay; ca này dựa vào lớp 3 (và lớp 1 nếu prompt giúp
Whisper chép đúng ngay). Lớp 3 trượt hoặc quá giờ thì chữ gốc đi tiếp, như hôm nay.

## 6. Rủi ro

1. Lớp 2/3 sửa nhầm một từ thật thành thuật ngữ (đổi nghĩa) — chặn bằng: chỉ thay khi rất chắc, chặn từ thông dụng,
   không đổi phủ định, lưu chữ gốc.
2. Prompt từ vựng làm Whisper tệ đi (đã thấy với prompt cố định) — benchmark trước khi bật.
3. Model nhỏ tiếng Việt kém — đo trên bộ có nhãn trước khi dùng thật.
4. Bộ `vi-asr-tech-test` là CC BY-NC, transcript chưa kiểm chứng; dùng cho đồ án, không cho thương mại.
