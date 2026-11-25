# Giọng người khác (`other_voice`): đo và chỉnh ngưỡng

Cảm biến nghe luồng mic của ứng viên, học giọng ứng viên từ các lượt trả lời, rồi ghi mốc `other_voice` (im lặng, giai
đoạn 1: chỉ ghi mốc) khi một đoạn nói không giống giọng đó và không giống tiếng AI vọng lại. Thiết kế: `docs/orchestrator/thiet-ke-giong-nguoi-khac.md`.
Mọi hằng số chưa chốt đều là **tạm** (gắn `(Claude chọn)`) cho tới khi có số đo ở đây.

## Cách đo

Công cụ `ai-services/evaluation/voice_check/replay.py` chạy lại **đúng mã của worker** (`VoiceTap` + `VoiceSensor`) trên bản
ghi, nên số đo khớp buổi thật. Chỉ in **số** (giây của buổi, độ chắc, độ giống, số đếm): không chữ, không vector.

- Âm thanh ứng viên cắt thành khung 10 ms, đưa vào với giờ giả. VAD (Silero, `min_speech_duration=0.25`) chạy trên chính
  âm thanh đó, như worker; vùng nói nhỏ mà VAD bỏ sót đi qua `QuietCheck` (thành đoạn `quiet`).
- Loại đoạn lấy từ wav của AI (`--agent`) hoặc của người phỏng vấn (`--interviewer`, buổi quan sát): cửa sổ 100 ms trên
  -45 dBFS = đang nói. Đoạn chồng lên lúc AI nói (hoặc bắt đầu trong 1,5 s sau đó) là `agent_speaking`, còn lại là `answer`.
  Âm thanh AI/người phỏng vấn lúc đang nói là giọng tham chiếu (12 s đầu mỗi nguồn, cắt từng khúc 3 s), như `tts_node` / `agent_frame`.
- Mô hình nhúng giọng: `--model` (file ONNX; tải lúc build image, không commit).
- Giờ buổi = giây trong wav + `--offset`. `--events <events.jsonl>` căn các wav theo `record_start` t0 của máy ghi
  (wav nào bắt đầu muộn hơn ứng viên được chèn im lặng ở đầu).

```bash
cd ai-services
.venv/bin/python evaluation/voice_check/replay.py \
    --candidate /tmp/v2check/<bo>/candidate.wav --agent /tmp/v2check/<bo>/agent.wav \
    --events /tmp/v2check/<bo>/events.jsonl --model "$PROCTOR_VOICE_MODEL" --offset <giây> \
    [--labels nhan.json] [--all-judged] [--sweep]
```

Cờ ghi đè ngưỡng (mặc định = ngưỡng trong mã): `--mark-sim 0.35`, `--strong-sim 0.2`, `--agent-sim 0.5`,
`--cluster-sim 0.5`, `--min-segment-s 1.0`, `--min-enroll-s 10.0`.

- Mỗi dòng `signal N: session <giây>s segment <giây>s kind=<loại> level=<cao|vua> sim=<cosine với ứng viên>`, rồi `stats: ...`
  (`judged`, `signals_<loại>`, `answer_clusters`, `candidate_flips`, `agent_refs`, `enrolled`...).
- `--all-judged`: thêm một dòng cho **mỗi** đoạn được xét (cả đoạn không thành mốc): độ giống với ứng viên, và với giọng AI
  nếu là `agent_speaking`. Đây là số để chọn ngưỡng.
- `--sweep`: xét lại cùng các vector (không nhúng lại, nhanh) trên lưới `mark_sim` x `agent_sim` (đổi bằng
  `--sweep-mark 0.3,0.4` / `--sweep-agent 0.4,0.5`), in số mốc theo từng loại đoạn.
- `--labels nhan.json`: danh sách `{"start_s": 120.0, "end_s": 124.5, "who": "candidate" | "other"}` (giây của buổi, viết tay khi
  nghe lại). Công cụ in `hits` (cửa sổ `other` có mốc chạm vào), `misses`, `false_marks` (mốc không chạm cửa sổ `other` nào).
  Có `--sweep` thì thêm ba cột đó cho từng ô lưới.

## Ghi âm bằng `rec.py`

Máy ghi âm ẩn `/tmp/v2check/rec.py` (vào phòng LiveKit ẩn, chỉ nghe):

```bash
python rec.py <tên-phòng> <thư-mục-ra>
```

Mỗi người tham gia một file `<identity>.wav` (16 kHz mono, chỗ mất khung được lấp im lặng theo giờ máy), cùng giờ bắt đầu;
`events.jsonl` có `record_start` t0 của từng file. Buổi AI: `candidate.wav` + `agent.wav`; buổi quan sát thêm `iv-*.wav` / `hr-*.wav`.
Bản ghi là sinh trắc: **không vào git**, xoá sau khi đo.

## Các bộ ghi

- **(a) Một người.** Ứng viên nói giọng thường, rồi thì thầm / nói nhỏ (cả lúc AI vừa dứt), im lặng suy nghĩ, ho, đổi tư thế. Đo mốc
  **báo nhầm**. Ít nhất 10 phút. Không có `--labels` (mọi mốc là nhầm) hoặc một cửa sổ `candidate` phủ cả buổi.
- **(b) Người thứ hai, cùng giới với ứng viên**, nói (nhắc bài) ở ba chỗ: **lúc AI đang hỏi**, **lúc im lặng**, **xen giữa các
  câu trả lời** của ứng viên. Mỗi chỗ nhiều lần, một số lần ngắn (1-2 s), một số dài. Ghi giờ từng lần để viết `--labels`.
  Đo tỉ lệ **bắt được**.
- **(c) Buổi quan sát** (`quan_sat`): giọng người phỏng vấn phát ra loa của ứng viên (vọng vào mic ứng viên), không có AI.
  Dùng `--interviewer iv.wav` (và `hr.wav`); tiếng người phỏng vấn vọng lại **không** được thành mốc.

## Mục tiêu khởi điểm (theo thiết kế, Claude chọn)

- Bộ (a): không quá **1 mốc nhầm / 10 phút**.
- Bộ (b): bắt được **phần lớn** các lần người thứ hai nói **>= 1 s tách riêng**.
- Bộ (c): không mốc nào do tiếng người phỏng vấn vọng lại.

## Kết quả (điền sau lượt đo; chỉ số đếm, bản ghi không vào git)

| Bộ | Ngày | Thời lượng | `mark_sim` | `agent_sim` | Mốc nhầm / 10 phút | Bắt được / số lần (>= 1 s) | `candidate_flips` | Ghi chú |
|----|------|-----------|-----------|-------------|--------------------|-----------------------------|-------------------|---------|
| (a) |      |           |           |             |                    |                             |                   |         |
| (b) |      |           |           |             |                    |                             |                   |         |
| (c) |      |           |           |             |                    |                             |                   |         |

## Cần đo / đã biết

- **Ngưỡng có thể phải phụ thuộc độ dài đoạn.** Cùng một giọng: cosine giữa hai đoạn 3 s chỉ khoảng 0,70-0,75, còn đoạn 6 s
  khoảng 0,81-0,86. Một `mark_sim` cố định dễ nhầm đoạn ngắn hơn đoạn dài; xem `--all-judged` theo độ dài rồi quyết.
- **Loại tiếng AI vọng phụ thuộc `agent_sim`.** Tiếng vọng có vang: 0,38-0,48 so với giọng AI; người nhắc bài cùng giới tới
  0,41-0,46 so với TTS. Biên rất mỏng: nâng `agent_sim` thì lọt tiếng vọng ít hơn nhưng có thể nuốt luôn người nhắc bài trong lúc AI nói.
- **Người nhắc bài nói đủ 10 s một mình trước** (trước khi ứng viên trả lời đủ dài) thì bị học làm giọng ứng viên; theo dõi
  `candidate_flips` và `answer_clusters`.
- **VAD báo START muộn khi STT chậm**: đoạn ngắn có thể bị cắt đầu (worker giữ 0,3 s đệm trước START); kiểm lại với bản ghi chậm.
- **CPU trên hạn mức 1 vCPU**: nhúng giọng chạy trong một luồng riêng nhưng vẫn tranh CPU với STT/TTS; đo thời gian nhúng và
  số đoạn rớt hàng đợi (`queue_dropped` trong log cuối buổi) dưới tải.
- **+73 MB mỗi tiến trình worker** (mô hình nạp sẵn): việc của vận hành khi tính RAM cho số worker.
- **Trang HR chưa có nhãn cho `other_voice`**: hiện đang hiện nguyên chữ kind; `note` của mốc ghi "Giọng người khác" (kèm độ
  chắc). Đã báo team BE nhờ FE thêm nhãn (`docs/orchestrator/bao-team-be-v2.md`).
