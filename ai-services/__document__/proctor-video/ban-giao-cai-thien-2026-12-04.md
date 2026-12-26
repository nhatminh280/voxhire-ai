# Bàn giao: cải thiện metric phát hiện gian lận trên OEP (cách 1 + 2)

Viết ngày 04/12/2026 cho một phiên làm việc riêng. Đọc hết file này trước khi làm.

## Mục tiêu

Đo xem hai cách sau có **cải thiện thật** metric phát hiện gian lận trên bộ OEP hay không. Số báo cáo phải đo trên người chưa thấy (kiểm chéo theo người) và so với mốc hiện tại.

1. **Chỉnh lại ngưỡng bằng kiểm chéo** cho:
   - bộ đếm khuôn mặt của trình duyệt (`browser_faces`);
   - các luật server: nhìn ra ngoài, nhiều người, điện thoại.
   Có giới hạn báo nhầm, tối đa phần trúng vượt mức ngẫu nhiên.
2. **Thêm âm thanh:** phát hiện tiếng nói / giọng người khác trong lúc làm bài, đo trên file `.wav` của OEP. Đo riêng phần âm thanh, rồi đo xem nó làm cả hệ thống tốt lên bao nhiêu.

**Chỉ đo và đề xuất.** Không đổi ngưỡng hay chính sách "tính / chỉ liệt kê" trong code sản phẩm (`proctor.js`, `VideoRules`, backend) khi người dùng chưa duyệt.

## Mốc hiện tại (commit b9b1aa6f, `ket-qua-he-thong-2026-12-04.md`)

| Bộ phát hiện | Precision | Recall | F1 | Báo nhầm / 10 phút |
|---|---|---|---|---|
| browser_gaze (12°/22°, 4 s, mắt 0,25; chọn bằng kiểm chéo) | 0,655 | 0,603 | 0,628 | 3,86 |
| browser_faces (≥ 2 mặt trong 2 s) | 0,480 | 0,266 | 0,342 | 3,32 |
| server_gaze | 0,500 | 0,016 | 0,031 | 0,29 |
| server_faces | 0,595 | 0,053 | 0,098 | 0,54 |
| server_phone | 0,322 | 0,046 | 0,081 | 1,43 |
| **system** (gộp, bỏ mốc server trùng trình duyệt) | **0,562** | **0,722** | **0,632** | **8,64** |

Thêm cho cả hệ thống:
- Theo frame: P 0,279, R 0,489, F1 0,356.
- Trúng 407/564 khoảng, mức ngẫu nhiên 313, p = 0,005.
- Recall theo loại: loại 1: 90%, loại 2: 67%, loại 3: 29%, loại 5: 80%, loại 6: 85%.

Kiểm chéo của browser_gaze (đo trên người chưa thấy): P 0,643, R 0,571, F1 0,605.

## Dữ liệu (ngoài repo, không bao giờ copy hay commit)

| Thứ | Ở đâu | Ghi chú |
|---|---|---|
| OEP | `~/datasets/oep/subjectN/` | 24 người. Mỗi người có `gt.txt`, webcam `*1.avi` (640×480, 25 fps), **âm thanh `*.wav`**, camera kính `*2.avi` (chưa dùng). Diễn viên: 1–9, 17, 20–24; sinh viên thật: 10–16, 18, 19 (`oep.py`) |
| Đặc trưng video đã trích | `~/datasets/oep-cache/subjectN.json.gz` | 4 frame/giây, `phone_every = 4` (giống sản phẩm). **Không phải** cache "dày" (`phone_every = 1`) mà `cv_tune.py` và `brain_eval.load_dense` đòi. Muốn chỉnh luật điện thoại thật kỹ thì phải trích lại với điện thoại chạy mọi frame (~2 giờ, chạy nền) |
| Model thị giác | `~/datasets/vision-models/` | `face_landmarker.task`, BlazeFace, EfficientDet-Lite2 |
| Thống kê bộ dữ liệu | `~/datasets/oep-cache/stats.json` | |

Không lưu thứ gì quan trọng trong thư mục scratchpad của phiên: nó đã bị xoá một lần.

## Code có sẵn (worktree `~/Desktop/VoxHire-wt/mat-trinh-duyet-fe`, nhánh `feat/mat-trinh-duyet-fe`, tách từ main)

Công cụ đo trong `ai-services/evaluation/proctor_video/`:

| File | Làm gì |
|---|---|
| `oep.py` | Đọc nhãn và tìm video |
| `metrics.py` | `score`, `honest_spans`, `chance` (dời ngẫu nhiên), `_near` (dung sai ± 2 s) |
| `baseline.py` | Luật trình duyệt cũ chép sang Python, `detect_old` (có cả nhiều mặt) |
| `browser_eye.py` | Luật trình duyệt có kiểm mắt, `detect_browser`, `load_videos` |
| `browser_cv.py` | Kiểm chéo theo người, 4 nhóm phân tầng. **Mẫu để làm theo cho cách 1**: lưới cấu hình, `choose()` với giới hạn báo nhầm, mục tiêu là trúng vượt ngẫu nhiên, đo trên nhóm chưa thấy |
| `system_eval.py` | P/R/F1 theo khoảng và theo frame cho từng bộ và cả hệ thống, `dedupe` như backend. **Dùng để báo số trước và sau** |
| `cv_tune.py` | Kiểm chéo cho luật server, cần cache dày |
| `replay.py` | Trích đặc trưng |
| `dataset_stats.py` | Thống kê bộ dữ liệu |

Code sản phẩm liên quan:

| File | Ghi chú |
|---|---|
| `ai-services/app/proctor/video/rules.py` | `VideoRules` (mọi ngưỡng server) và `detect()` |
| `ai-services/app/proctor/video/audio.py` | Silero VAD → `speech_during_oa`; giọng người khác qua `app/proctor/voice.py` (WeSpeaker). Hiện **chỉ liệt kê, không tính** (`count_speech_during_oa = False`; `PROCTOR_VOICE_CHECK=false`) |
| `frontend/src/lib/proctor.js` | Luật trình duyệt thật. Nhiều mặt: FaceLandmarker `numFaces: 3`, ≥ 2 mặt trong 2 s. Bản đo dùng BlazeFace của server (điểm ≥ 0,5) để mô phỏng, nên **mô phỏng không khớp hẳn**: 21% frame có ≥ 2 mặt theo BlazeFace |

Tài liệu đã có trong `ai-services/__document__/proctor-video/`:
- `README.md`: các vòng đo trước, luật được chỉnh theo OEP, hạn chế.
- `ket-qua-mat-trinh-duyet-2026-12-04.md`
- `ket-qua-he-thong-2026-12-04.md`

## Việc cần làm

### Cách 1: chỉnh ngưỡng bằng kiểm chéo

- **browser_faces.** Lưới gợi ý: điểm tối thiểu (0,5 / 0,6 / 0,7), chiều cao mặt tối thiểu (0 / 5% / 8% khung), thời gian (1,5 / 2 / 3 / 5 s), có hoặc không bỏ mặt đứng yên.
  - Cái gì làm được trên trình duyệt thật (kích thước mặt, điểm số) thì ghi rõ để sau này chép sang JS.
  - Cái gì chỉ server làm được thì ghi riêng.
- **Server.** Thử nới `gaze_baseline_s`, `gaze_enter_s`, `eye_*_thresh`, `multi_face_min_s`, `phone_k` / `phone_n` / `phone_min_score`.
  - Điện thoại: chạy được trên cache hiện có (điểm điện thoại có ở 1/4 số frame). Cần kỹ hơn thì trích cache dày.
- **Tiêu chí:** trúng vượt ngẫu nhiên (≥ 50 lần dời) nhiều nhất, trong giới hạn báo nhầm.
  - Đề xuất giới hạn của **cả hệ thống** ≤ mức hiện tại (8,64 / 10 phút), lý tưởng là ≤ 5.
  - Báo cả đường cong: báo nhầm từ 3 đến 10 thì recall được bao nhiêu.
- **Chia nhóm:** theo người, phân tầng diễn viên và sinh viên thật (dùng lại `make_folds`).
- **Báo cáo:**
  - số kiểm chéo cho từng bộ và cả hệ thống, trước và sau;
  - recall theo loại;
  - metric theo frame;
  - cấu hình cuối chọn trên 24 người (ghi rõ đây là số trong mẫu).

### Cách 2: âm thanh

1. **Căn thời gian.** So độ dài `.wav` với video. Xem có lệch đầu không, có cần offset không, và ghi lại cách kiểm.
2. **Chạy VAD.** Silero (như `audio.py`, 16 kHz mono) trên từng file. Sinh mốc "có tiếng nói" theo luật: tối thiểu X giây, gộp các đoạn gần nhau.
   - Lưới gợi ý: `speech_min_s` 1 / 2 / 3, `speech_merge_s` 1 / 3, ngưỡng VAD.
3. **Giọng người khác.** Nếu kịp, thử `VoiceSensor` (học giọng ứng viên rồi so cosine).
   - Mô hình WeSpeaker có thể đã có trong image hoặc qua `scripts/fetch_voice_model.py`.
   - Đây là phần khó; nếu không kịp thì ghi lại.
4. **Đo:**
   - riêng âm thanh: P/R/F1 theo khoảng, recall theo loại. Kỳ vọng tăng ở loại 2 và 3 nếu chúng là nói chuyện;
   - **thêm vào cả hệ thống**: trước và sau, kiểm chéo cho ngưỡng âm thanh.
5. **Lưu ý về sản phẩm.** Trong phỏng vấn (Phase 2/3), ứng viên **phải nói**. Âm thanh chỉ có ý nghĩa ở OA, khi bài làm im lặng. Ứng viên nghĩ thành tiếng cũng là tiếng nói, nên dù số tốt vẫn có thể chỉ nên liệt kê. Đề xuất "tính" hay "chỉ liệt kê" phải để người dùng quyết.

### Kết quả cần giao

- `ket-qua-cai-thien-<ngày>.md` trong `__document__/proctor-video/`, gồm:
  - bảng trước và sau (kiểm chéo) cho từng bộ và cả hệ thống;
  - đường cong recall theo báo nhầm;
  - recall theo loại;
  - kết luận "cải thiện thật hay không" có khoảng tin cậy (bootstrap theo người, khoảng 2.000 lần);
  - các cấu hình đề xuất cho sản phẩm.
- JSON số liệu trong `runs/`, công cụ mới kèm test (không gọi mạng).
- Commit trên `feat/mat-trinh-duyet-fe`, **không push**.

## Ràng buộc

- Không đọc hay in `.env`. Dữ liệu OEP không copy, không commit. Log chỉ có số đếm.
- Test chạy theo thư mục:
  `cd ai-services && ulimit -v 8000000; nice ~/Desktop/VoxHire/ai-services/.venv/bin/python -m pytest -q evaluation/proctor_video/tests`
- Việc nặng chạy với `nice`; việc dài chạy nền, ghi kết quả ra `~/datasets/oep-cache/`.
- Commit bằng:
  `git -c user.name="<author-name>" -c user.email=<author-email> commit`
  Nội dung kết thúc bằng dòng `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Chỉ stage đúng các file đã sửa.
- Người dùng quyết mọi thay đổi trong sản phẩm. Báo cáo bằng tiếng Việt, dễ hiểu, có bảng.
- Nguyên tắc sản phẩm: AI không tự loại ứng viên; mốc gian lận chỉ để cảnh báo và HR duyệt; Phase 2 không tính các mốc nhìn ra ngoài.
- Tên các loại gian lận (1, 2, 3, 5, 6) **chưa biết**: README không ghi, bài báo chưa đọc được. Đừng tự đoán.
