# Giọng người khác (`other_voice`): đo và chỉnh ngưỡng

Cảm biến nghe luồng mic của ứng viên, học giọng ứng viên từ các lượt trả lời, rồi ghi mốc `other_voice` (im lặng, giai
đoạn 1: chỉ ghi mốc) khi một đoạn nói không giống giọng đó và không giống tiếng AI / người phỏng vấn vọng lại. Thiết kế:
`docs/orchestrator/thiet-ke-giong-nguoi-khac.md`. Mọi hằng số chưa chốt đều là **tạm** (gắn `(Claude chọn)`) cho tới khi có số đo ở đây.

## Cách đo

Công cụ `ai-services/evaluation/voice_check/replay.py` chạy lại **cùng mã của worker** (`VoiceTap` + `VoiceSensor`, và
`QuietCheck` ở chế độ AI) trên bản ghi. Chỉ in **số** (giây của buổi, độ chắc, độ giống, số đếm): không chữ, không vector.

- Âm thanh ứng viên cắt thành khung 10 ms, đưa vào với giờ giả. VAD là Silero chạy trên chính âm thanh đó; vùng nói nhỏ mà
  VAD bỏ sót đi qua `QuietCheck` (thành đoạn `quiet`; chỉ ở chế độ AI, chế độ quan sát không có `QuietCheck`).
- **Chế độ AI** (mặc định, `--agent agent.wav`): VAD như worker giọng nói (`min_speech_duration` đọc từ
  `settings.orchestrator_vad_min_speech_s`, silence mặc định của Silero 0,55 s, cắt đuôi 0,55 s). Loại đoạn lấy từ `agent.wav`:
  cửa sổ 100 ms trên -45 dBFS = AI đang nói. Đoạn chồng lên lúc AI nói (hoặc bắt đầu trong 1,5 s sau đó) là `agent_speaking`,
  còn lại `answer`. 12 s đầu âm thanh AI (cắt khúc 3 s) là giọng tham chiếu. `--no-quiet` bỏ phần nói nhỏ.
  Buổi thật (đường AI) giữ các đoạn vừa dứt lại (chung một hạn chót) đến khi có một trong ba việc: AI bắt đầu nói; ứng viên
  bắt đầu nói tiếp (VAD START tiếp theo, lúc đó chưa có câu trả lời nào đang chờ); hoặc `EMBED_DEFER_S` = 8 s sau lần giữ MỚI NHẤT
  (mỗi đoạn mới giữ lại đẩy hạn chót lùi cho tất cả; 8 s chỉ là phương án dự phòng cho lượt AI không trả lời), để việc nhúng
  không rơi vào khoảng chờ trả lời; giờ của mốc vẫn là lúc đoạn bắt đầu. Replay dùng giờ giả nên không hoãn
  (`embed_defer_s=0`); chế độ quan sát cũng nhúng ngay.
- **Chế độ quan sát** (`--observe --interviewer iv.wav [--interviewer hr.wav]`, thay cho `--agent`): phát lại như
  `worker_v2` buổi `quan_sat`: hằng số VAD của chính module đó (`_VAD_MIN_SPEECH_S` 0,25 và `_VAD_MIN_SILENCE_S` 1,2, đọc từ
  mã, không chép số), cắt đuôi 1,2 s, **không** có phần nói nhỏ. "Người phỏng vấn đang nói" và giọng tham chiếu của họ lấy từ
  **các đoạn Silero của chính wav của họ** (START đến END, cùng cấu hình VAD), như `interviewer_speaking()` ở worker.
- Mô hình nhúng giọng: `--model` (file ONNX; tải lúc build image, không commit).

```bash
cd ai-services
.venv/bin/python evaluation/voice_check/replay.py \
    --candidate /tmp/v2check/<bo>/candidate.wav --agent /tmp/v2check/<bo>/agent.wav \
    --events /tmp/v2check/<bo>/events.jsonl --model "$PROCTOR_VOICE_MODEL" --offset <giây> \
    [--labels nhan.json] [--all-judged] [--sweep]
# buổi quan sát:  --observe --interviewer /tmp/v2check/<bo>/iv.wav --interviewer /tmp/v2check/<bo>/hr.wav  (không có --agent)
```

Cờ ghi đè ngưỡng (mặc định = ngưỡng trong mã): `--mark-sim 0.35`, `--strong-sim 0.2`, `--agent-sim 0.5`,
`--cluster-sim 0.5`, `--min-segment-s 1.0`, `--min-enroll-s 10.0`.

### Đọc kết quả

- Mỗi dòng `signal N: session <giây>s segment <giây>s kind=<loại> level=<cao|vua> sim=<cosine với ứng viên>`, rồi `stats: ...`
  (`judged`, `signals_<loại>`, `answer_clusters`, `candidate_flips`, `agent_refs`, `enrolled`...).
- `--all-judged`: thêm một dòng cho **mỗi** đoạn được xét (cả đoạn không thành mốc): độ giống với ứng viên, và với giọng AI
  nếu là `agent_speaking`. Đây là số để chọn ngưỡng.
- `--sweep`: xét lại cùng các vector (không nhúng lại, nhanh; kết quả đúng bằng chạy riêng từng ô) trên lưới `mark_sim` x
  `agent_sim` (đổi bằng `--sweep-mark 0.3,0.4` / `--sweep-agent 0.4,0.5`), in số mốc theo từng loại đoạn.
- `--events events.jsonl`: căn các wav theo `record_start` t0 (wav bắt đầu muộn hơn ứng viên được chèn im lặng ở đầu). Công cụ in
  `aligned: <tên> +x.xxs` hoặc `not aligned: <tên> (no record_start)` (tên `who` trong `events.jsonl` phải trùng tên file).

### Thời gian và nhãn

- Giờ buổi = giây trong `candidate.wav` + `--offset`. `--offset` = (`t0` của `candidate` trong `events.jsonl`) - (giờ bắt đầu buổi,
  epoch giây, lấy từ log worker / mốc 0 của sổ mốc). Không biết thì để `--offset 0` và **ghi nhãn theo giây trong
  `candidate.wav`** (khi đó mọi số trong kết quả cũng là giây trong wav). Nhãn và kết quả phải cùng một gốc thời gian.
- `--labels nhan.json`: danh sách `{"start_s": 120.0, "end_s": 124.5, "who": "candidate" | "other"}` viết tay khi nghe lại.
  In `hits` (cửa sổ `other` có mốc chạm vào), `misses`, `false_marks` (mốc không chạm cửa sổ `other` nào; cửa sổ `candidate`
  chỉ để tham khảo). Mốc chỉ "phủ" **6 s đầu** của đoạn nói (`MAX_EMBED_S`, phần được nhúng). **Chỉ ghi nhãn `other` các lần
  >= 1 s**: ngắn hơn thì cảm biến không xét (đếm là `short_ignored`), sẽ thành `miss` oan. Có `--sweep` thì thêm ba cột hits /
  misses / false_marks cho từng ô lưới.

### Khác với buổi thật (không mô phỏng; số đo chỉ gần đúng)

- Độ trễ STT: buổi thật START/END của VAD đến muộn hơn khi STT bận; replay thì không.
- Vùng nói nhỏ: buổi thật chặn khi còn lời đang chờ (FINAL giữ, đoạn đang gọi STT / sửa, nghe lại đang chạy); replay đưa **mọi**
  vùng vào cảm biến, nên đếm nhiều đoạn `quiet` hơn (bi quan cho bộ (a), lạc quan cho khả năng bắt trong im lặng của bộ (b)).
- Giọng AI tham chiếu: buổi thật lấy 12 s đầu từ khung TTS **sạch** (lúc sinh); replay lấy từ `agent.wav` đã qua codec / phòng,
  vector lệch vài phần trăm, bằng cỡ biên mỏng của `agent_sim`. Nên giữ biên an toàn khi chọn `agent_sim`.
- Buổi quan sát: cửa sổ người phỏng vấn theo VAD của chính wav họ (đã gần với `worker_v2`), nhưng không có độ trễ xử lý (R-a bên dưới).
- Hàng đợi nhúng: buổi thật giới hạn 4 và có thể bỏ đoạn khi CPU bận; replay chờ nhúng xong từng đoạn, không bỏ đoạn nào.

## Ghi âm bằng `rec.py`

Máy ghi âm ẩn là `/tmp/v2check/rec.py` (chỉ có trên máy này, **ngoài git**, mất khi khởi động lại máy). Nạp biến môi trường
LiveKit trước (`LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`; đừng in ra), rồi:

```bash
python rec.py <tên-phòng> <thư-mục-ra>
```

Máy ghi vào phòng ẩn, chỉ nghe. Mỗi người tham gia một file đặt theo **tiền tố identity (trước dấu `-` đầu tiên)**:
`candidate.wav`, `agent.wav` (buổi AI), `iv.wav`, `hr.wav` (buổi quan sát; hai người phỏng vấn cùng tiền tố sẽ ghi đè một file). 16 kHz
mono, chỗ mất khung được lấp im lặng theo giờ máy, cùng giờ bắt đầu; `events.jsonl` có `record_start` t0 của từng file.
Bản ghi là sinh trắc: **không vào git**, xoá sau khi đo.

## Các bộ ghi

- **(a) Một người.** Ứng viên nói giọng thường, rồi thì thầm / nói nhỏ (cả lúc AI vừa dứt), im lặng suy nghĩ, ho, đổi tư thế. Đo mốc
  **báo nhầm**. Ít nhất 10 phút. Không cần `--labels` (mọi mốc là nhầm) hoặc một cửa sổ `candidate` phủ cả buổi.
- **(b) Người thứ hai, cùng giới với ứng viên**, nói (nhắc bài) ở ba chỗ: **lúc AI đang hỏi**, **lúc im lặng**, **xen giữa các
  câu trả lời** của ứng viên. Mỗi chỗ nhiều lần, một số lần ngắn (1-2 s), một số dài. Ghi giờ từng lần để viết `--labels`. Đo tỉ lệ **bắt được**.
- **(c) Buổi quan sát** (`quan_sat`): giọng người phỏng vấn phát ra loa của ứng viên (vọng vào mic ứng viên), không có AI. Chạy với
  `--observe --interviewer iv.wav [--interviewer hr.wav]`; tiếng người phỏng vấn vọng lại **không** được thành mốc.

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

- **Mặc định `mark_sim` 0,35 bỏ sót phần lớn người nhắc cùng giới.** Thử TTS (Task 2): người nhắc cùng giới chỉ bị bắt 3-4 / 20 lần ở
  0,35 (cosine trung vị so với ứng viên 0,46). Chạy thử công cụ với mô hình thật trên giọng TTS cùng giới: ở 0,35 không mốc nào
  (người nhắc 0,374); **0,40-0,45 bắt được cả hai lần, không mốc nhầm**; **0,50 bắt được nhưng mốc luôn cả tiếng AI vọng**. Nhiều khả
  năng phải nâng `mark_sim`; đây là giọng TTS cùng một máy chứ không phải người thật, cần đo trên người thật (bộ (b)).
- **Ngưỡng có thể phải phụ thuộc độ dài đoạn.** Cùng một giọng: cosine giữa hai đoạn 3 s chỉ khoảng 0,70-0,75, còn đoạn 6 s
  khoảng 0,81-0,86. Một `mark_sim` cố định dễ nhầm đoạn ngắn hơn đoạn dài; xem `--all-judged` theo độ dài rồi quyết.
- **Loại tiếng AI vọng phụ thuộc `agent_sim`, biên mỏng.** Tiếng vọng có vang: 0,38-0,48 so với giọng AI; người nhắc cùng giới so
  với giọng TTS của AI: tới khoảng 0,41 (Task 5 đo trên vector tham chiếu của AI). Nâng `agent_sim` thì lọt tiếng vọng
  ít hơn nhưng có thể nuốt luôn người nhắc bài trong lúc AI nói.
- **Người nhắc bài nói đủ 10 s một mình trước** (trước khi ứng viên trả lời đủ dài) thì bị học làm giọng ứng viên; theo dõi
  `candidate_flips` và `answer_clusters`.
- **VAD báo START muộn khi STT chậm**: đoạn ngắn có thể bị cắt đầu (worker giữ 0,3 s đệm trước START); kiểm lại với bản ghi chậm.
- **R-a (buổi quan sát)**: cửa sổ "người phỏng vấn đang nói" theo VAD của chính họ; nếu sự kiện đó được xử lý muộn (lời của họ đang chờ
  `on_final` chậm) hơn đoạn vọng trên track ứng viên + 1,2 s, đoạn vọng thành `answer` và có thể bị học / mốc. Chỉ khi `on_final` rất chậm.
- **M5 (vào lại phòng)**: stream cũ đóng muộn có thể đóng đoạn đang mở của luồng mới; hai luồng ứng viên cùng lúc sẽ xen khung vào một
  đoạn. Chỉ làm mất khả năng phát hiện, chưa có test; theo dõi khi ứng viên rớt mạng.
- **M6 (tải mô hình dự phòng)**: nếu nạp trước (`prewarm`) thất bại, buổi chờ tới 3 s để nạp mô hình trước khi khởi động, có thể
  làm rơi một dòng chép lời đến trước bootstrap. Thực tế gần như không xảy ra.
- **Kết thúc đột ngột mất đoạn đang giữ**: ứng viên rời đi / job kết thúc trước khi AI nói lại thì các đoạn còn đang giữ bị bỏ, không
  được chấm; tối đa là đoạn cuối của một câu trả lời hoặc các vùng nói nhỏ trong ≤ 8 s cuối.
- **Buổi thật: chạy với `PROCTOR_VOICE_CHECK=false`** cho tới khi các ngưỡng được hiệu chỉnh từ các bản ghi (người dùng chốt 26/11);
  bật lại sau khi điền xong bảng hiệu chỉnh.
- **CPU trên hạn mức 1 vCPU**: nhúng giọng chạy trong một luồng riêng nhưng vẫn tranh CPU với STT/TTS; đo thời gian nhúng và
  số đoạn rớt hàng đợi (`queue_dropped` trong log cuối buổi) dưới tải.
- **+73 MB mỗi tiến trình worker** (mô hình nạp sẵn): việc của vận hành khi tính RAM cho số worker.
- **Trang HR chưa có nhãn cho `other_voice`**: hiện đang hiện nguyên chữ kind; `note` của mốc ghi "Giọng người khác" (kèm độ
  chắc). Đã báo team BE nhờ FE thêm nhãn (`docs/orchestrator/bao-team-be-v2.md`).
