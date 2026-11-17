# Mục Liêm chính dựng bằng code — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Hai hàm thuần dựng khối `integrity` (hợp đồng v2 mục 8.2) và đoạn markdown "Liêm chính" vi/en từ `ProctorCheckpoint`.

**Architecture:** Một file mới trong skill report của Inspector, không I/O, không LLM; orchestrator đợt 3 gọi sau.

**Tech Stack:** Python 3, Pydantic (`app.contracts.ProctorCheckpoint`), pytest.

**Spec:** `ai-services/__document__/inspector-liem-chinh/spec.md`

## Global Constraints

- Không sửa `app/orchestrator/`, `ProctorCheckpoint`, hay đường `build_markdown(sc, IntegritySummary, …)` cũ.
- Inspector (LLM) không thấy mốc (luật #12); khối không đổi điểm; `affects_score` luôn `false`.
- Không URL ghi hình, không `note` của mốc trong markdown.
- Khung 8.2: `review`, `reviewed_by`, `reviewed_at`, `counts`, `checkpoints[{checkpoint_id, kind, start_s, end_s, note, decision}]`, `affects_score`.
- PEP 8, dòng ≤ 88.

## Review Focus

- `start_s` lẻ (59.6): giờ hiển thị làm tròn xuống (`0:59`), không nhảy phút.
- `decisions` chứa id của mốc bị gộp (`superseded_by`): không tính vào "đã quyết", không làm `review` thành `done` sai.
- Tên `kind` lạ chứa `|`: phải thoát để không vỡ bảng markdown.
- `language` không phải `vi`/`en` (vd `vi-VN`, `None`): theo quy ước `_norm_lang` của report (bắt đầu bằng `vi` → vi, còn lại en).
- Mọi mốc đều bị gộp: coi như không có mốc (`done`, dòng "không ghi nhận").

---

### Task 1: `integrity_block` + `integrity_markdown`

**Files:**
- Create: `ai-services/app/skills/inspector_report/scripts/integrity.py`
- Modify: `ai-services/app/skills/inspector_report/__init__.py` (xuất hai hàm)
- Test: `ai-services/test/inspector/test_integrity_section.py`

**Interfaces:**
- Produces: `integrity_block(checkpoints: list[ProctorCheckpoint], decisions: dict[str, str] | None = None) -> dict`;
  `integrity_markdown(block: dict, language: str = "vi") -> str`.

- [ ] **Step 1: Viết test (đỏ)** — dùng helper `_cp(kind, start_s, end_s, n=1, superseded_by=None)` tạo `ProctorCheckpoint`
  (`checkpoint_id=f"s1:{kind}:{start_s}"`, `start_ts=1e9+start_s`, `end_ts=1e9+end_s`).
  - `test_block_skips_superseded_and_sorts`: mốc 900 s, mốc 100 s, mốc 50 s bị gộp → `[c["start_s"] for c in checkpoints] == [100, 900]`.
  - `test_block_counts_sum_n_signals`: hai `tab_switch` n=3, n=2 + một `gaze_away` n=2 → `counts == {"tab_switch": 5, "gaze_away": 2}`.
  - `test_block_review_pending_until_all_decided`: 2 mốc, quyết 1 → `pending`; quyết cả 2 → `done`; id lạ trong `decisions` bỏ qua
    (không lỗi, không xuất hiện); quyết cho mốc bị gộp không làm `done`.
  - `test_block_no_checkpoints_is_done`: `[]` và "toàn mốc bị gộp" → `review == "done"`, `counts == {}`, `checkpoints == []`.
  - `test_block_shape_matches_8_2`: đúng bộ khoá, `reviewed_by is None`, `reviewed_at is None`, `affects_score is False`,
    `decision` là `None`/`"confirmed"`/`"dismissed"`; `json.dumps(block)` không lỗi.
  - `test_markdown_vi_table`: có `"## Liêm chính buổi phỏng vấn"`, `"không ảnh hưởng điểm năng lực"`, `"Chờ HR xem lại (1/2 mốc đã quyết)"`,
    dòng `"| 1 | 12:34 | 14 s | Chuyển tab | 3 | Xác nhận |"` (start_s=754.0, end_s=768.0) và `"Chưa xem"`.
  - `test_markdown_en_labels`: `"## Interview Integrity"`, `"Tab switch"`, `"Not reviewed"`, `"Pending HR review"`.
  - `test_markdown_time_format`: `start_s=59.6` → `"0:59"`; `start_s=3725` → `"1:02:05"`.
  - `test_markdown_unknown_kind_escaped`: `kind="weird|kind"` hiện `"weird\|kind"`, bảng vẫn đúng số cột.
  - `test_markdown_empty`: vi có `"Không ghi nhận dấu hiệu bất thường."`, không có bảng; `language="vi-VN"` → vi, `None` → en.
  - `test_markdown_omits_note`: mốc có `note="bí mật"` → không có trong markdown.

- [ ] **Step 2: Chạy, xác nhận đỏ** — `cd ai-services && .venv/bin/python -m pytest -q test/inspector/test_integrity_section.py` → lỗi import.

- [ ] **Step 3: Viết `integrity.py`** — nhãn `kind` vi/en cho 7 loại ở spec; nhãn quyết định; giờ `floor` rồi `m:ss` / `h:mm:ss`;
  "Kéo dài" = `round(end_s - start_s)` giây; markdown dựng từ `block` (không từ mốc gốc), nên hàm chạy được với khối đọc lại từ JSON.
  Dòng trạng thái: `done` → "Đã xem lại xong" / "Review complete"; `pending` → "Chờ HR xem lại (k/n mốc đã quyết)" /
  "Pending HR review (k/n checkpoints decided)". Dòng tổng: "**Tổng:** n mốc · <nhãn>: x tín hiệu · …".

- [ ] **Step 4: Chạy xanh + bộ test Inspector** — `.venv/bin/python -m pytest -q test/inspector test/inspector_bench` → tất cả qua.

- [ ] **Step 5: Commit** (chỉ 3 file trên, danh tính + trailer của dự án), `codegraph sync ~/Desktop/VoxHire`.
