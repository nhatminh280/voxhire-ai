# Giám sát âm thầm — ghi mốc gian lận, AI không tự huỷ buổi (phần B của lộ trình)

Ngày 13/11/2026. Lộ trình: `docs/orchestrator/lo-trinh-tinh-nang.md` (phần B). Người dùng chốt trong hội thoại 12–13/11.

## Vì sao

HR là người quyết. AI chỉ ghi nhận. Hiện tại worker **nói nhắc** ứng viên mỗi khi có tín hiệu gian lận, **tắt mic** ứng viên
lúc nhắc, **hiện bộ đếm** trên màn hình ứng viên, và **kết thúc buổi** khi đủ `proctoring_max_violations` đợt
(`agent.py` `_wire_proctoring` → `_act(... ending=True)` → `backend.end_interview`). Lời nhắc làm ứng viên biết mình bị phát hiện, hay
chen vào lúc họ đang nói (chuỗi lỗi G2/G2-C), và AI tự huỷ buổi là quyết định lẽ ra thuộc về HR.

## Người dùng đã quyết

1. **AI không bao giờ kết thúc / huỷ buổi** vì gian lận.
2. **Âm thầm**: ứng viên không nghe, không thấy gì (không lời nhắc, không tắt mic, không bộ đếm trên màn hình).
3. Mỗi đợt nghi gian lận thành **một mốc (checkpoint)**: thời điểm, loại hành vi, ghi chú.
4. **Chỉ HR thấy**: khi đang xem trực tiếp và khi review sau buổi.
5. Danh sách mốc **gửi sang backend để backend lưu** (không bắt backend phải hỏi orchestrator).
6. (13/11, sau kiểm tra builder) **Worker gửi** mốc sang backend dần dần (cách a); worker **chưa** gửi tín hiệu sang orchestrator
   (giữ hợp đồng B2); trạng thái `awaiting_review` khi có mốc **để sang phần C**.

## Mục tiêu / không làm / tuyệt đối tránh

- Mục tiêu: hành vi ở trên đúng trên **mọi đường** của worker — đường orchestrator (tiếng Việt) và đường cũ (tiếng Anh, và dự phòng
  khi không gọi được orchestrator) *(Claude chọn: luật "AI không tự huỷ buổi" phải đúng ở mọi nơi)*.
- Không làm: trang review kèm video (phần C); ghi hình; sửa code backend/frontend của nhóm (chỉ viết hợp đồng + đề xuất);
  đổi cách trình duyệt phát hiện tín hiệu; Proctor thật (vẫn MockProctor).
- Tuyệt đối tránh: một lời nhắc / tắt mic / kết thúc buổi còn sót ở bất kỳ đường nào; chữ ứng viên nói lọt vào mốc hoặc log;
  mất mốc khi worker khởi động lại giữa buổi (đường orchestrator).

## Thiết kế

### Luồng hiện có (giữ)
Trình duyệt → `POST /interviews/{id}/proctor-event` (backend lưu activity log, phát `proctor:violation` vào phòng) → worker nhận.
Backend vẫn đưa tín hiệu thô cho Inspector của nhóm như cũ.

### 1. Worker: bỏ mọi phản ứng với ứng viên
- Không `session.say` lời nhắc, không mute mic, không `end_interview` vì gian lận, không `ui:proctor_count` cho cả phòng.
- `ProctorEpisodes` (gom tín hiệu thành đợt, có `tab_return`) vẫn dùng để đếm đợt cho HR; phần "nói" và "kết thúc" bỏ.
  Code chờ-lượt của G2-C (`_wait_for_turn`, `reminder_due`) không còn đường gọi: gỡ hoặc để lại không dùng — *người build chọn*,
  nhưng không để lại đường nào có thể phát âm thanh vì gian lận.
- `proctoring_max_violations` không còn kết thúc buổi (giữ setting cho tương thích config của nhóm, hoặc bỏ — *người build chọn*,
  ghi rõ trong báo cáo).

### 2. HR xem trực tiếp
- Worker gửi **chỉ tới HR** (`_ui_publish_to(room, payload, [_hr_identity(id)])`, cách `ui:hr_questions` đang làm):
  - `ui:proctor_count` như hiện tại (`count`, `kind`), bỏ `max`/`ending` hoặc để `ending=false` luôn — *người build chọn, giữ
    tương thích `ObserveRoom.jsx`*;
  - tin mới `ui:proctor_checkpoint` mỗi khi một đợt mở: `{type, kind, at_s, count}` (không chữ ứng viên).
- HR vào muộn / tải lại trang: gửi lại bộ đếm (như `_on_joined` hiện tại) chỉ cho HR.

### 3. Mốc: worker gom và gửi sang backend (cả hai đường) — người dùng chọn 13/11 (cách a)
- **Worker** giữ danh sách tín hiệu mức `high` của buổi (trong bộ nhớ) và gom thành mốc bằng **một định nghĩa đợt duy nhất**:
  `app/proctor/episodes.merge_signals` (theo từng `kind`, theo `ts` của trình duyệt, khoảng nghỉ `episode_gap_s`) *(Claude chọn:
  số HR thấy trực tiếp và danh sách mốc phải khớp, cùng `checkpoint_id`)*. `ProctorEpisodes` không còn dùng để đếm cho HR (nó gom
  mọi loại vào một đợt, không có giờ bắt đầu/kết thúc từng đợt); người build bỏ hoặc thu gọn nó.
- Chỉ tín hiệu `severity == high` thành mốc *(Claude chọn)*; tín hiệu `info` (ví dụ `detection_unsupported`) bỏ qua.
  `ts` của trình duyệt bị thiếu (`null`) thì dùng giờ worker nhận *(Claude chọn)*.
- **Gửi sang backend dần dần**: mỗi khi có mốc mới hoặc mốc dài thêm (`end_ts`/`n_signals` đổi), worker gửi mốc đó; khi job của
  worker thoát (buổi đóng, ứng viên tải lại trang, worker dừng) gửi lại toàn bộ danh sách một lần. Backend **ghi đè theo
  `checkpoint_id`** nên gửi lại không trùng. Gửi lỗi (backend chưa có B14 → 404, mạng lỗi): log đếm, không vỡ buổi, lần gửi sau
  mang theo mốc chưa gửi được. Worker chết đúng lúc cuối thì mất lần cập nhật cuối — người dùng chấp nhận.
- Tải lại trang = job mới: danh sách trong bộ nhớ mất, nhưng backend đã lưu các mốc trước; `checkpoint_id` ổn định nên phần gộp ở
  backend đúng. Chấp nhận việc một đợt kéo dài qua lần tải lại có thể thành hai mốc.
- **Orchestrator không đổi** ở việc này: worker **không** gửi `signal_received` (hợp đồng nhóm đã giao việc đó cho backend, mục B2 —
  `hop-dong-api.md`, `de-xuat-be-fe.md`; hai bên cùng gửi thì đếm đôi). Bỏ `WarnCandidate` khỏi FSM `_episodes` *(Claude chọn;
  hiện nó chỉ ghi log, nhưng để lại thì sai ý "ứng viên không thấy gì" khi B2 có)*.
- Khi nhóm làm B2 (backend chuyển tín hiệu cho orchestrator), buổi có mốc sẽ kết thúc ở `awaiting_review` chờ HR xác nhận — **để sang
  phần C** (người dùng chọn 13/11), ghi vào lộ trình.

### 4. Mốc 0 giây
`start_s`/`end_s` = `start_ts`/`end_ts` trừ thời điểm ứng viên vào buổi theo đồng hồ worker *(Claude chọn: backend không có giờ
`in_progress`, orchestrator `joined_at` không tới worker ở đường cũ)*. Giữ `start_ts`/`end_ts` (giờ trình duyệt) để phần C tính lại
theo giờ bắt đầu ghi hình. Lệch đồng hồ trình duyệt/máy chủ chấp nhận được ở bản này.

### 5. Định dạng mốc + hợp đồng với backend
Một mốc *(Claude đề xuất; tên trường người build có thể chỉnh, ghi vào hợp đồng)*:
```json
{"checkpoint_id": "<interview_id>:<kind>:<start_ts>", "kind": "tab_switch", "start_ts": 1763000000.1, "end_ts": 1763000013.9,
 "start_s": 754.2, "end_s": 768.0, "n_signals": 3, "note": "Chuyển tab (3 tín hiệu trong khoảng 14 giây)"}
```
- `note`: câu dựng từ mẫu cố định theo `kind` (không LLM, không chữ ứng viên), đúng cả khi `n_signals == 1` (một `tab_switch` mỗi lần
  rời tab; `tab_return` hiện không tới được — backend trả 422 cho loại đó).
- Backend (đề xuất **B14**, nhóm làm): `POST /api/v1/interviews/{id}/proctor-checkpoints` (khoá dịch vụ như các route nội bộ worker
  đang gọi), body `{"checkpoints": [...]}`, **upsert theo `checkpoint_id`**; và route đọc cho FE.
- HR xem trực tiếp: `ui:proctor_checkpoint` gửi chỉ HR mỗi khi mốc mới mở; HR vào muộn / tải lại trang nhận lại **toàn bộ danh sách**
  và bộ đếm *(Claude chọn)*.
- Frontend (đề xuất **F14**): `ObserveRoom` hiện danh sách mốc trực tiếp; màn review HR hiện mốc từ backend. **F15**: `InterviewRoom`
  bỏ `ProctorBadge`.
- Ghi vào `docs/orchestrator/hop-dong-api.md` (mục mới) và `docs/orchestrator/de-xuat-be-fe.md` (B14, F14, F15). Không sửa
  `backend/` và `frontend/`.

### 6. Kiểm chứng
- Test đơn vị/tích hợp worker: tín hiệu cao → không `say`, không mute, không `end_interview`, không publish cho cả phòng; HR nhận
  `ui:proctor_count` và `ui:proctor_checkpoint`; đủ N đợt (N = giá trị cũ) buổi vẫn chạy. Cả hai đường.
- Gom mốc: nhiều loại xen nhau, tín hiệu `info` bị bỏ, `ts` thiếu, một tín hiệu; gửi dần + gửi lại toàn bộ khi thoát; lỗi 404 không
  vỡ buổi và mốc chưa gửi được đi theo lần sau. Orchestrator: FSM `_episodes` không còn `warn_candidate`.
- Kịch bản orchestrator (28 ĐẠT) cập nhật chỗ đang mong `warn_candidate`.
- Bộ live: các kịch bản S2/S3/S4 hiện kiểm "có lời nhắc" (`ai-services/evaluation/live_session/scoring.py`) — đổi thành kiểm **không có lời
  nhắc, không cắt câu, không mất lượt** khi có tín hiệu; thêm kiểm tra buổi không kết thúc sau ≥ N tín hiệu. Chạy 1 lượt live
  sau khi xong (tốn tiền, hỏi người dùng trước).
- Log chỉ có số đếm, loại, thời gian; không chữ ứng viên.

## Để lại cho người build
Tên trường cuối cùng, gỡ hay để lại code G2-C / `ProctorEpisodes` / setting cũ, cách gom lần gửi — trong giới hạn "không trùng,
không lộ chữ, không còn đường nào nói/tắt mic/kết thúc vì gian lận". Kiểm tra builder: `.superpowers/sdd/giam-sat-builder-check.md`.
Ngoài phạm vi (ghi nhận): khi `orchestrator_fallback_legacy` tắt, worker vẫn gọi `end_interview` lúc không gọi được orchestrator lúc
đầu buổi — không liên quan gian lận, giữ nguyên.
