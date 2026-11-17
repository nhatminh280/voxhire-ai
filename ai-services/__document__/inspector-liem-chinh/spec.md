# Mục "Liêm chính" trong report: phần hiển thị dựng bằng code (17/11)

## Vì sao

Người dùng (17/11): report + thông tin có gian lận hay không là bằng chứng để HR quyết định cho ứng viên đi tiếp. Hai phần **tách riêng**:
năng lực do Inspector (LLM) chấm, liêm chính do code dựng từ mốc giám sát, không trừ điểm năng lực. Đây đúng là khung `integrity` của hợp
đồng API v2 mục 8.2 (`docs/orchestrator/hop-dong-api-v2.md`), nhưng chưa ai dựng. Việc dựng report v2 thuộc đợt 3 của orchestrator
(phiên chính, `app/orchestrator/`). Người dùng chọn **cách 2**: phiên Inspector viết sẵn phần dựng + hiển thị, đợt 3 chỉ việc gọi.

## Cách đã cân nhắc

1. Để phiên chính tự làm trong đợt 3, chỉ ghi chú bàn giao: không đụng code, nhưng phải chờ.
2. **(Người dùng chọn)** Phiên Inspector viết hàm thuần (không I/O, không LLM) trong module report của Inspector, có test; không sửa
   `app/orchestrator/`.

## Mục tiêu

- `integrity_block(checkpoints, decisions)`: dựng đúng khối `integrity` của 8.2 từ danh sách `ProctorCheckpoint` và quyết định của HR.
- `integrity_markdown(block, language)`: đoạn markdown "Liêm chính" bản `vi` và `en` để nối vào `markdown` của report.

## Không làm / tuyệt đối tránh

- Không làm: nối vào report trong orchestrator (đợt 3); mục liêm chính trong PDF; đổi `ProctorCheckpoint`; đổi đường
  `build_markdown(sc, IntegritySummary, …)` cũ (route HTTP vẫn dùng).
- Tuyệt đối tránh: Inspector (LLM) thấy mốc (luật #12); mục liêm chính đổi điểm hay khuyến nghị; URL bản ghi hình (bí mật) hay chữ
  ứng viên lọt vào report/log.

## Thiết kế

**Vị trí** *(Claude chọn)*: `app/skills/inspector_report/scripts/integrity.py`, xuất qua `app/skills/inspector_report/__init__.py`.

**`integrity_block(checkpoints: list[ProctorCheckpoint], decisions: dict[str, Literal["confirmed","dismissed"]] | None = None) -> dict`**
trả đúng khung 8.2:

```json
{"review": "pending", "reviewed_by": null, "reviewed_at": null,
 "counts": {"tab_switch": 3, "gaze_away": 2},
 "checkpoints": [{"checkpoint_id": "...", "kind": "gaze_away", "start_s": 754.2, "end_s": 757.9, "note": "...", "decision": null}],
 "affects_score": false}
```

- Bỏ mốc có `superseded_by` (8.2, 6.3).
- `checkpoints` xếp theo `start_s` tăng dần.
- `counts[kind]` = tổng `n_signals` của các mốc loại đó (bảng `kind` ở 6.3: "report đếm tổng `n_signals`").
- `review` = `"done"` khi mọi mốc còn lại đều có quyết định, hoặc không có mốc nào; còn lại `"pending"`.
- `reviewed_by` / `reviewed_at` để `null`: đợt 3 điền từ `review_submitted` *(Claude chọn: hàm không biết ai duyệt)*.
- `affects_score` luôn `false`.
- Mỗi mốc thêm `n_signals` (khung 8.2 không có; bảng markdown cần số tín hiệu từng mốc) *(Claude chọn khi làm, 17/11)*.
- `decisions` có `checkpoint_id` lạ thì bỏ qua.

**`integrity_markdown(block: dict, language: str = "vi") -> str`**, ví dụ bản `vi`:

```
## Liêm chính buổi phỏng vấn

_Phần này do hệ thống ghi tự động từ giám sát âm thầm, không ảnh hưởng điểm năng lực. HR xem lại đoạn ghi hình và xác nhận từng mốc._

**Trạng thái:** Chờ HR xem lại (1/3 mốc đã quyết)
**Tổng:** 3 mốc · Chuyển tab: 5 tín hiệu · Nhìn ra ngoài màn hình: 2 tín hiệu

| # | Lúc (từ đầu buổi) | Kéo dài | Hành vi | Tín hiệu | HR quyết |
| --- | --- | --- | --- | --- | --- |
| 1 | 12:34 | 14 s | Chuyển tab | 3 | Xác nhận |
| 2 | 15:02 | 4 s | Nhìn ra ngoài màn hình | 2 | Chưa xem |
```

- Không có mốc: chỉ dòng ghi chú + "Không ghi nhận dấu hiệu bất thường."
- Giờ: `m:ss`, từ 1 giờ trở lên thì `h:mm:ss`, tính từ `start_s`. Không có link clip: URL ghi hình là bí mật, FE tự tua theo `start_s`
  (6.3) *(Claude chọn)*.
- Nhãn `kind` vi/en cho 7 loại ở 6.3 (`tab_switch`, `gaze_away`, `multiple_faces`, `phone_detected`, `secondary_monitor`,
  `device_change`, `code_paste`); loại lạ hiện nguyên tên.
- Không in `note` của mốc: worker viết `note` một ngôn ngữ, report cần cả vi và en; bảng đã dựng lại từ các trường *(Claude chọn)*.
- Quyết định: `confirmed` → Xác nhận / Confirmed, `dismissed` → Bỏ qua / Dismissed, `null` → Chưa xem / Not reviewed.

## Kiểm

Test thuần trong `test/inspector/`: bỏ mốc bị gộp; thứ tự; đếm `n_signals`; `review` pending/done (kể cả không có mốc, và quyết định
cho id lạ); `affects_score` false; markdown vi/en đúng nhãn, đúng định dạng giờ (dưới và trên 1 giờ), loại lạ, không có chữ lạ ngoài
khối; khối JSON hợp lệ theo khung 8.2.

## Bàn giao

Đợt 3 (phiên chính) gọi `integrity_block` + `integrity_markdown` khi dựng report 8.2, và dựng lại lúc `report.updated` vì `review` /
`checkpoint_late`. Phiên Inspector không sửa tài liệu của orchestrator; người dùng chuyển ghi chú này cho phiên chính *(Claude chọn)*.
