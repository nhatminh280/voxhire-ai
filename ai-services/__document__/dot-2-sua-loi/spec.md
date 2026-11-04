# Đợt 2 sửa lỗi agent phỏng vấn — spec

> **Bản 05/11/2026.** Rút gọn từ bản tổng hợp nguyên nhân gốc sau buổi chạy thử 04/11/2026 (buổi `bc6aa93b`) và quyết
> định của người dùng cùng ngày. Bằng chứng chi tiết (log, file:line) nằm ngoài repo, trong `.superpowers/debug-2026-11-04/`
> (`tong-hop-nguyen-nhan.md`, `i1-audio-input.md`, `i2-proctoring.md`, `i3-latency-flow.md`, `logs/`; gitignore).
> Mục ghi *(Claude chọn)* là mặc định Claude tự quyết; người dùng đổi được.

## 1. Phạm vi

Đợt này sửa tại gốc tám nguyên nhân S1–S8, chỉ trong `ai-services/`, **chỉ đường orchestrator** (worker
`_run_orchestrator_session`, server Orchestrator, lõi `interview_core`), cộng một mục yêu cầu cho team FE/BE trong
`docs/orchestrator/`.

**Ngoài phạm vi:**
- Đường phỏng vấn legacy của team (`entrypoint` → `AgentSession` có LLM, `_run_pacing`): **không đổi hành vi**. Mọi
  thay đổi ở hàm dùng chung (`_wire_proctoring`) đi qua tham số tuỳ chọn mà đường legacy không truyền.
- R4 / prompt v8 (trả lời thẳng câu hỏi về đề, "Hả?" xin nhắc lại, nới "luôn là câu hỏi"): không sửa chữ prompt
  (`interview_core/prompt_files/`).
- Độ trễ do nhà cung cấp LLM (đuôi giật, chọn model, chạy guard song song): chỉ bớt vòng sinh lại do F1 (S5).
- Race "tick đã gửi trước lời nhắc giám sát" (i2, mục E): không sửa; S5 làm nó gần như hết tác dụng (câu nhắc cố
  định trả về ngay, không qua LLM).
- Các việc tồn của Đợt 1 (`.superpowers/dot-1-followups.md`) chỉ làm hai mục chạm đúng chỗ đang sửa: mẫu số blocklist
  bỏ tiểu từ (S8) và vào lại không nghe lại tiền tố "…sang câu tiếp nhé" (S6).

## 2. Nguyên nhân gốc trong phạm vi

| Mã | Lỗi người dùng thấy | Gốc (tóm tắt) |
|---|---|---|
| S1 | Nhắc giám sát quá nhiều, không dừng | Trình duyệt báo lại cả quãng rời mỗi 6 s (tab) / ~5 s (nhìn ra ngoài); worker tính mỗi lời nhắc là một vi phạm; giãn cách 15 s tính từ lúc *bắt đầu* nhắc; một bộ đếm chung, không gộp theo quãng rời. 75 s rời = 5 vi phạm |
| S2 | Tắt micro không được nhắc | Worker không nghe `track_muted`; câu kiểm tra micro chỉ tới ở cửa sổ im lặng thứ 2 (~77 s); đã nói một lần thì tắt micro sau đó bị chuyển câu |
| S3 | "Có", "ừm" không được đáp | Khả năng cao VAD 0,4 s bỏ; không có log ở VAD/STT nên không chứng minh được |
| S4 | Một câu thành 3 lượt, agent đáp 3 lần | `START_OF_SPEECH` tới trễ đúng `min_speech` nên khoảng ngừng chịu được ~1,1 s; mỗi mảnh là một `qa_answer`, ăn hết hạn mức hỏi tiếp, nhảy câu chính |
| S5 | Đáp chậm, nhắc im lặng trễ | Guard F1 chặn nhầm nước đi nhắc/hỏi lại (7/14 lượt sinh lại, 8,7 s so với 3,2 s); câu nhắc im lặng do LLM sinh: +9–13 s sau mốc 30 s |
| S6 | Chuyển câu chưa mượt | Mọi đường chuyển câu đọc trần câu chính; sau câu chờ, im thêm là nhảy câu không báo |
| S7 | F1 sau khi vào lại | `context.py` gắn nhãn câu hỏi lại là "hỏi tiếp 1, 1/2" trong khi `policy.py` không tính nó vào hạn mức |
| S8 | Câu bịa lọt | "Nhấn đăng ký kênh của mình nhé" không khớp cụm nào trong blocklist |

## 3. Quyết định của người dùng (bắt buộc)

1. Giám sát: **1 lần rời = 1 vi phạm**; rời lâu (> ~30 s) nhắc thêm **1** lần; đủ **5** lần rời mới kết thúc.
2. Tắt micro khi đang chờ trả lời: **nhắc sau ~5 s** (nghe `track_muted` của LiveKit), **dừng đồng hồ im lặng**; bật lại
   thì **nhắc lại câu hỏi**.
3. VAD: **0,4 s → 0,25 s**, thêm log ở VAD/STT (chỉ độ dài, thời gian; không nội dung).
4. Lời nhắc im lặng: **câu cố định, 3–4 biến thể**.

Claude tự quyết (người dùng giao): câu nối khi chuyển câu; gộp mảnh của một câu; guard không chặn F1 cho nước đi
nhắc/hỏi lại; sửa nhãn câu hỏi lại sau khi vào lại; thêm họ "đăng ký kênh" vào blocklist.

## 4. Thiết kế và mặc định Claude chọn

### S1 — Giám sát theo đợt (worker, chỉ đường orchestrator)

- Chính sách nằm trong một lớp thuần `ProctorEpisodes` (không I/O, đồng hồ truyền vào). `_wire_proctoring` nhận nó
  qua tham số tuỳ chọn; đường legacy không truyền nên giữ nguyên cách đếm cũ.
- Chỉ tín hiệu `severity == "high"` có loại đã biết (có câu nhắc trong `sample-reminder.json`) mới xét.
- **Mọi loại dùng chung một đợt** *(Claude chọn)*: rời tab và nhìn ra ngoài trong cùng một quãng là một vi phạm.
- **Đợt kết thúc** khi không có tín hiệu nào trong **10 s** (`gap_s`, như #25 của Proctor phía server, lớn hơn chu kỳ
  báo lại 5–8 s). Tín hiệu tới khi đợt chưa kết thúc (kể cả khi đang nhắc) chỉ kéo dài đợt.
- **Mở đợt mới** (tín hiệu đầu sau khi đợt trước đã kết thúc): **đếm +1 ngay**, kể cả khi còn trong giãn cách
  *(người dùng chốt 05/11: rời lại trong 15 s sau lời nhắc vẫn là vi phạm mới)*. Giãn cách **15 s** tính từ lúc lời
  nhắc gần nhất **phát xong** (`proctoring_cooldown_seconds`, nay đo từ lúc phát xong) chỉ hoãn **lời nói**: đợt mở
  trong giãn cách được nhắc ở tín hiệu đầu tiên của đợt đó tới sau khi hết giãn cách; đợt kết thúc trước lúc đó thì
  không nói gì (vẫn đếm và log). Câu nhắc theo cấp như cũ (`levels[min(đếm, 3) - 1]` của loại mở đợt). Đợt thứ **5**
  dùng `final_notice` rồi kết thúc buổi như cũ; lời kết thúc **không chờ giãn cách** (chỉ chờ lời đang phát xong).
- **Nhắc thêm một lần** khi đợt đã kéo dài **≥ 30 s** (tính từ tín hiệu đầu), không đang nhắc, đã qua giãn cách, chưa
  nhắc thêm lần nào trong đợt, chưa phải đợt kết thúc. Không tăng đếm. Câu cố định (Claude chọn chữ, không kèm tiếng
  đệm đầu câu): `"Bạn vẫn chưa quay lại buổi phỏng vấn. Mình nhắc lần nữa: quay lại tập trung giúp mình nhé."`
  (bản `en`: `"You still haven't returned to the interview. One more reminder: please come back and focus now."`).
  Vì tín hiệu tới theo lưới 5–6 s, lời nhắc thêm rơi vào khoảng 30–36 s.
- **Vẫn tắt micro trong lúc nhắc** *(Claude chọn)*: lý do gốc (tiếng vọng full-duplex) vẫn còn; số lời nhắc giảm từ
  ~5 xuống ≤ 2 mỗi đợt nên thời gian mất lời còn vài giây. Lần tắt này không bị tính là ứng viên tự tắt (S2).
- Không đụng R6/R8 của Đợt 1: cờ `reminding` vẫn bật/tắt quanh mỗi lời nhắc như cũ (đồng hồ im lặng đóng băng, tick
  sau đó gửi `agent_spoke`, câu bị cắt được phát lại một lần).
- Log INFO mỗi lần mở đợt (`proctoring episode N opened (kind)`) và mỗi lần nhắc thêm; không log nội dung câu.

### S2 — Micro ứng viên tự tắt (worker + FSM)

- Worker nghe `track_muted`, `track_unmuted`, `track_published` của **ứng viên** (`candidate-…`), chỉ track nguồn
  `SOURCE_MICROPHONE`; lúc vào phòng và lúc nối lại sau rớt mạng đọc trạng thái `publication.muted` hiện có.
- **Phân biệt với lần tắt của giám sát** bằng lớp thuần `MicWatch`: `_wire_proctoring` báo khoá micro (bật trước khi
  gửi `control:mic mute`, tắt sau khi gửi `restore`). Sự kiện tắt trong lúc khoá là của worker; sự kiện bật đầu tiên
  sau một lần tắt của worker (trong hay sau lúc khoá) là `restore` của worker. Frontend giữ nguyên trạng thái micro ứng
  viên đã tự tắt khi `restore` (`useLiveKit.js handleMicControl`), nên không có sự kiện giả.
- Worker chỉ gửi **trạng thái thô** khi trạng thái tự tắt đổi: sự kiện mới `candidate_mic` `{muted: bool}` (nhóm
  worker, nhận hộp thư như `tick`). Mọi luật thời gian nằm ở FSM *(Claude chọn: giữ nguyên tắc "worker không biết luật
  FSM")*.
- FSM giữ `mic_muted_at` (lúc ứng viên tự tắt) và `mic_line_said`. **Đang chờ trả lời** = hỏi đáp chưa hết giờ
  (`not qa_time_up`) và lượt cuối của phần hỏi đáp là của agent; hoặc phần làm bài đang trong cửa sổ hỏi lời giải và câu
  hỏi lời giải đã được hỏi.
- Khi đang tắt: **không có lời nhắc im lặng nào** (đồng hồ im lặng đóng băng, cả hỏi đáp lẫn làm bài). Tắt **≥ 5 s**
  (`TimingRules.mic_muted_s = 5`) mà đang chờ trả lời → tick đó nói đúng một câu cố định (chữ người dùng):
  `"Hình như micro của bạn đang tắt, bạn bật lên giúp mình nhé."`. Một lần cho mỗi lần tắt; không ghi vào transcript
  (như `REJOIN`) *(Claude chọn)*.
- Bật lại: nếu câu trên đã nói và vẫn đang chờ → `"Micro của bạn bật lại rồi, mình nhắc lại câu hỏi nhé."` rồi hỏi lại
  câu đang mở bằng đúng đường vào lại phòng (`_resume`, ghi `move="reask"`, `trigger="mic_back"`). Không thì chỉ tính
  lại cửa sổ im lặng từ lúc bật *(Claude chọn)*.
- Phần làm bài *(Claude chọn)*: không nhắc gì khi đang code (ứng viên có thể tắt micro để gõ); chỉ nhắc trong cửa sổ hỏi
  lời giải. Nhắc im lặng phần làm bài cũng đóng băng khi đang tắt (nhắc "nghĩ thành tiếng" vô nghĩa khi micro tắt).
- Đồng hồ hỏi đáp **vẫn chạy** khi micro tắt (khác mất kết nối) *(Claude chọn)*.
- `candidate_left` xoá trạng thái micro; worker báo lại khi nối lại.
- Câu kiểm tra micro theo im lặng của Đợt 1 (`AUDIO_CHECK`) giữ nguyên cho trường hợp tắt ở mức hệ điều hành (LiveKit
  không thấy).

### S3 — VAD 0,25 s và log ở ranh giới VAD/STT

- `orchestrator_vad_min_speech_s = 0.25` (env ghi đè). Khoảng ngừng chịu được tăng từ ~1,1 s lên ~1,25 s.
- Log INFO trong `OrchestratorVoiceAgent.stt_node` (thấy được `START_OF_SPEECH`/`END_OF_SPEECH`/`FINAL_TRANSCRIPT` của
  `StreamAdapter`): độ dài đoạn VAD (từ START tới END, gồm ~0,55 s im cuối và thiếu ~0,25 s đầu), số ký tự và độ trễ STT
  (END → FINAL), và một dòng "STT rỗng" khi một đoạn không có FINAL nào (STT trả rỗng, `StreamAdapter` bỏ im lặng).
  Đoạn bị VAD bỏ (ngắn hơn ngưỡng) vẫn không có log: phân biệt được "VAD bỏ" (không có dòng nào) với "STT rỗng".
- Log thêm thời gian khứ hồi của mỗi lượt ứng viên ở driver (`candidate turn answered in X s`), để đo độ trễ khi chạy
  thử. Không bao giờ log chữ.

### S4 — Gộp mảnh của một lượt nói

- **Cửa sổ gộp** *(Claude chọn)*: từ lúc worker gửi `candidate_spoke` tới lúc nhận phản hồi của nó (cả các phản hồi gộp
  kế tiếp). Đó là lúc server đang sinh câu đáp, nên ứng viên chưa nghe gì. Không có trần thời gian.
- Lượt mới tới trong cửa sổ → worker giữ lại (nối bằng dấu cách, theo thứ tự). Phản hồi về mà có lượt giữ → worker
  **không phát** phản hồi đó, gửi ngay (vẫn giữ khoá gửi) `candidate_spoke` `{text, merge: true}`; lặp tới khi không còn
  lượt giữ.
- FSM, `merge: true`, lượt **gộp được** khi: đang `in_qa` hoặc `in_coding` (không trong cửa sổ hỏi lời giải); lượt ứng
  viên cuối cùng thuộc phần hiện tại; mọi lượt sau nó đều là lượt agent đáp nó (log `trigger` = `qa_answer` ở hỏi đáp,
  `coding_speech` ở làm bài). Khi gộp được: **rút lại** các lượt agent đó (xoá khỏi transcript và `question_log`; câu
  chính bị rút thì `qa_last_asked` về False), nối chữ vào lượt ứng viên cuối (`ts` = lúc gộp), rồi xử lý như một lượt
  mới. Không gộp được → lượt thường (cờ bị bỏ qua). FSM báo số câu đã rút; server đưa về worker trong
  `SessionView.retracted`.
- Worker bỏ đúng `retracted` câu `say` **cuối** của phản hồi đang giữ (câu đáp luôn nằm cuối; các câu trước nó, ví dụ
  câu hộp thư, được giữ), nối hành động của phản hồi mới, chạy một lần. `retracted = 0` → phát cả hai như hôm nay,
  không mất gì.
- Không huỷ được lời gọi LLM đang chạy (FSM đồng bộ trong thread); câu đáp cũ bị thay thế, tốn một lượt gọi.
- Gửi lượt đầu lỗi: đường lỗi hiện tại (APOLOGY "Bạn nói lại giúp mình nhé?" / kết thúc), phần đang giữ bị bỏ
  *(Claude chọn: APOLOGY đã xin nói lại)*. Gửi lượt gộp lỗi: phát phản hồi đang giữ như cũ rồi đi đường lỗi.
- Cổng đếm M1 của Đợt 1 (`_responses`): phản hồi ghép tính là một; câu bị bỏ không bao giờ chạy nên luật phát lại câu
  bị cắt không đổi.
- **Không đổi endpointing** (`min_delay` 1,5 s) *(Claude chọn)*: VAD 0,25 s đã nới khoảng ngừng; gộp lo phần còn lại
  (mảnh tới trong lúc sinh, đúng ca buổi 04/11); tăng `min_delay` cộng độ trễ cho mọi lượt và nằm trong
  `configs/*.yml` của team. Xem lại sau chạy thử bằng log S3.
- Áp cho mọi biến thể (V1–V3) *(Claude chọn: vệ sinh đầu vào, như "nghe chưa rõ" ở Đợt 1)*.

### S5 — Câu nhắc im lặng cố định; guard không chặn F1 cho nước đi nhắc lại

- Hỏi đáp, V2/V3: mọi chỗ trước đây `Generate(nudge)` (lần im đầu của câu chính, im ở câu cuối) nói một câu cố định,
  `move="nudge"`, `source=fixed`, không LLM. Bốn biến thể (Claude chọn chữ):
  1. `"Bạn cứ thong thả suy nghĩ nhé, nghĩ tới đâu nói tới đó cũng được."`
  2. `"Không sao đâu, bạn cứ từ từ. Bạn có thể nói hướng nghĩ của mình trước nhé."`
  3. `"Mình vẫn đang nghe đây. Chưa chắc thì bạn cứ chia sẻ phần bạn biết nhé."`
  4. `"Bạn cứ bình tĩnh, trả lời theo cách bạn hiểu là được nhé."`

  Chọn theo số dòng `nudge` đã có trong phần hỏi đáp, chia lấy dư 4: hai lần nhắc liền nhau không bao giờ trùng, không
  cần trạng thái. Nudge vẫn tính một lượt hỏi tiếp như v7 *(Claude chọn: không đổi nhịp hỏi đáp)*. V1 giữ `V1_NUDGE`.
- Phần làm bài: nhắc im lặng **vẫn do LLM** *(Claude chọn)*: bám theo code, cửa sổ 60 s nên trễ vài giây không đáng kể.
- Guard *(Claude chọn cơ chế)*: **giữ lời gọi guard, bỏ qua F1** khi nước đi thuộc
  `F1_WAIVED_MOVES = {"nudge", "rephrase", "redirect", "redirect_trick"}` và F1 là loại lỗi **duy nhất** guard trả về.
  Lý do: các nước đi này về bản chất là nhắc lại câu chưa được trả lời nên F1 luôn đúng về chữ; bỏ hẳn guard thì mất
  F5 (lộ đáp án) và F10 (đời tư); sửa chữ prompt guard thì phải benchmark lại (R4). Luật cứng `repeats_earlier` (≥ 85 %
  giống) vẫn chặn câu lặp gần nguyên văn. `reask` không bao giờ qua LLM nên không cần miễn. Áp cả phần làm bài.

### S6 — Câu nối trước câu chính khi chuyển câu

- `next_main_reply` nhận tiền tố `bridge` (mặc định rỗng). Có tiền tố "câu cuối" (`LAST`) thì bỏ câu nối (`LAST` đã
  báo chuyển). Lời từ chối kèm chuyển câu (`HINT_REFUSAL_NEXT`, `TRICK_REFUSAL_NEXT`) đã là câu nối, không thêm.
- Ba bộ câu (Claude chọn chữ), chọn theo số câu chính đã hỏi chia lấy dư (hai câu chính liền nhau không trùng):
  - Sau một câu trả lời (hết hạn mức hỏi tiếp, nước `lower`, model chọn `next`, đường an toàn khi guard chặn hai bản):
    `"Cảm ơn bạn, mình sang câu tiếp theo nhé. "`, `"Được rồi, mình chuyển sang câu khác nhé. "`,
    `"Mình ghi nhận rồi, giờ sang câu tiếp nhé. "`.
  - Sau im lặng (vẫn im sau câu hỏi chuyển / câu chờ / câu kiểm tra micro, hết hạn mức khi im):
    `"Không sao, mình sang câu tiếp theo nhé. "`, `"Mình chuyển sang câu khác nhé. "`.
  - Ứng viên vừa đồng ý chuyển sau `MOVE_ON_CHECK`: chỉ `"Được rồi. "` — agent vừa hỏi "hay mình chuyển câu nhé?" và
    ứng viên vừa nói "chuyển", nói thêm "sang câu tiếp" là lặp.
- `qa_start` (câu chính đầu) và V1 không có câu nối.
- Vào lại phòng (và câu hỏi lại sau khi bật micro, S2) hỏi lại **câu chính trần** của kế hoạch khi lượt đó là câu chính
  có tiền tố (câu nối, `LAST`, lời từ chối): khớp khi chữ đã nói kết thúc bằng chữ câu chính trong kế hoạch *(Claude
  chọn)*. Câu `reask` sau câu kiểm tra micro vẫn đi đường `_bare_main` cũ; điều kiện của nó đổi từ "`trigger` khác
  `rejoin`" thành "`trigger == "qa_answer"`" để câu hỏi lại sau khi bật micro (một câu hỏi tiếp) không bị đổi thành
  câu chính.

### S7 — Nhãn câu hỏi lại trong ngữ cảnh model

- `context.py` đếm "hỏi tiếp K: n/2" và đánh số "Agent (hỏi tiếp n)" chỉ trên các dòng **được tính** theo đúng
  `policy.UNCOUNTED_MOVES` (một nguồn). Dòng `reask` có nhãn `**Agent (nhắc lại):**` *(Claude chọn chữ)*; các dòng phụ
  khác không tính (unclear, move_on_check, wait, audio_check) có nhãn `**Agent:**`.

### S8 — Họ "đăng ký kênh" trong blocklist

- Bỏ cụm `"đăng ký kênh để"` (xoá nhầm câu thật "Em đăng ký kênh để học", 67 %). Thêm (chỉ cụm nhiều chữ):
  `"nhấn đăng ký kênh"`, `"đăng ký kênh của mình"`, `"đăng ký kênh để ủng hộ"`, `"đăng ký kênh để không bỏ lỡ"`,
  `"ủng hộ kênh của mình"`, `"like và đăng ký kênh"`, `"bật chuông thông báo"` *(Claude chọn; chỉ câu đầu chắc chắn từ
  log, còn lại là câu kết video Whisper hay bịa)*.
- Giữ ngưỡng phủ **60 %**; mẫu số bỏ tiểu từ `nhé`, `nha`, `nhá`, `ạ` và cặp `các bạn` (tử số chỉ đếm vị trí không phải
  tiểu từ) — việc tồn của Đợt 1. Tiểu từ so sau cùng phép bỏ dấu với câu (văn bản không dấu so với bản bỏ dấu).

## 5. Tiêu chí nghiệm thu

| Mã | Đạt khi |
|---|---|
| S1 | Chuỗi tín hiệu của một quãng rời 75 s (tab mỗi 6 s, nhìn ra ngoài xen kẽ) cho đúng 1 vi phạm, 1 lời nhắc mở đợt và 1 lời nhắc thêm ở 30–36 s; 5 quãng rời tách biệt thì lần thứ 5 nói `final_notice` và kết thúc; giãn cách tính từ lúc phát xong; đường legacy vẫn đếm mỗi lời nhắc như cũ; `reminding` vẫn bật quanh mỗi lời nhắc |
| S2 | Ứng viên tự tắt micro khi agent chờ trả lời: không có nhắc im lặng; ~5 s sau có câu "Hình như micro…"; bật lại thì "Micro của bạn bật lại rồi…" + câu đang mở (`reask`, `trigger="mic_back"`); lần tắt của giám sát không sinh sự kiện; phần làm bài không nhắc trừ cửa sổ hỏi lời giải |
| S3 | VAD nạp với `min_speech_duration=0.25`; log có độ dài đoạn VAD, số ký tự và độ trễ STT, dòng "STT rỗng"; không log chữ |
| S4 | Lượt thứ hai tới trước khi có phản hồi lượt đầu → một lượt ứng viên ghép trong transcript, một câu đáp được phát, câu đáp cũ không có trong transcript/`question_log`; không gộp được thì phát đủ hai phản hồi |
| S5 | Im lặng ở hỏi đáp (V2/V3) → câu nhắc cố định, không lời gọi LLM, hai lần liền nhau khác chữ; bản nháp `nudge`/`rephrase`/`redirect`/`redirect_trick` chỉ bị F1 thì qua guard; F1 kèm loại khác, hoặc F1 ở nước đi khác, vẫn chặn |
| S6 | Mọi đường chuyển câu (trừ `qa_start`, V1, `LAST`, lời từ chối) có đúng một câu nối; sau `MOVE_ON_CHECK` + "chuyển câu" chỉ "Được rồi. "; vào lại hỏi lại câu chính trần |
| S7 | Sau vào lại, ngữ cảnh ghi `**Agent (nhắc lại):**` và "hỏi tiếp K1: 0/2" |
| S8 | "Nhấn đăng ký kênh của mình nhé" và các biến thể bị chặn; câu thật có "đăng ký", "bật chuông thông báo", "Em đăng ký kênh để học" qua |

Mọi bộ test hiện có giữ xanh (trừ test **ghim chính lỗi hoặc hành vi cũ**, được sửa có chủ đích ở đúng chỗ plan chỉ
ra); kịch bản mock **20 `ĐẠT`** (19 cũ + 1 mới). Không gọi LLM/STT thật trong test.

## 6. Ràng buộc

- Chỉ sửa `ai-services/` và `docs/orchestrator/`. Không sửa code BE/FE, `docker-compose*.yml`, `configs/*.yml`, hạ
  tầng. Việc của team chỉ nằm trong tài liệu yêu cầu.
- Đường legacy giữ nguyên hành vi: không đổi `build_stt`, `AgentSession` legacy, `_build_turn_handling`, `_run_pacing`;
  `_wire_proctoring` gọi không có tham số mới thì chạy y như cũ.
- Không sửa chữ prompt (`interview_core/prompt_files/`); guard chỉ đổi đúng luật miễn F1 ở S5.
- Hợp đồng `docs/orchestrator/hop-dong-api.md` cập nhật mọi chỗ API/sự kiện đổi (`merge`, `retracted`,
  `candidate_mic`, câu hỏi lại trần); tương thích ngược (trường mới tuỳ chọn, mặc định cũ).
- Log mới không chứa lời ứng viên hay bản nháp; khoá API chỉ ở `.env`.

## 7. Rủi ro còn mở

1. VAD 0,25 s cho thêm tiếng động ngắn tới STT → nhiều câu bịa / "nghe chưa rõ" hơn. Log S3 sẽ cho số đo; chưa có số.
2. S1: quay lại rồi rời tiếp trong vòng 10 s (khoảng ngừng tín hiệu < `gap_s`) vẫn gộp vào đợt cũ; nhìn ra ngoài chập
   chờn (về < 10 s) gộp vào một đợt. Rời lại trong giãn cách được đếm nhưng có thể không được nhắc thành lời.
   Lời kết thúc vẫn có thể nói "đã nhắc nhiều lần" về một loại chưa từng bị nhắc (đợt 5 mở bằng loại khác).
3. S4: câu đáp gộp tới sau hai lượt sinh nối tiếp (chậm hơn một lượt đơn) và tốn một lượt gọi LLM; lượt tới sau khi đã
   có phản hồi nhưng trước khi phát (khoá phát đang bận) không được gộp.
4. S2: nhắc micro chỉ một lần mỗi lần tắt; đồng hồ hỏi đáp vẫn chạy khi tắt. Tắt ở mức hệ điều hành không thấy được.
5. S5: câu nhắc cố định không bám nội dung câu hỏi; số liệu benchmark v7 cho nước `nudge` hỏi đáp không còn áp dụng.
   Lời gọi guard (~1,4 s) vẫn còn cho nước đi được miễn F1.
6. S6: mỗi lần chuyển câu thêm ~1–1,5 s lời nói.
7. Hai việc của team (blur bị tính là chuyển tab; FE/BE còn gửi/ghi sự kiện giám sát sau `/end`) chưa sửa: khi chạy thử,
   bấm sang cửa sổ khác trên cùng máy vẫn là một đợt rời.

Người dùng chốt (05/11/2026): (a) đồng hồ hỏi đáp **vẫn chạy** khi micro tắt; (b) **vẫn tắt** micro khi nhắc giám sát;
(c) rời lại trong 15 s sau lời nhắc **là vi phạm mới** (S1 đã sửa theo); (d) **duyệt** chữ các câu cố định ở mục 4.
