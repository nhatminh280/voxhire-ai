# Rubric chấm điểm & Quy trình tự hiệu chỉnh

> **Mục đích:** tạo **nhãn vàng (ground-truth)** cho RQ1 — do **con người** chấm, độc
> lập với AI, để so với điểm của Inspector Agent (QWK/κ).
> Khung chấm bám đúng `ScoreCard` trong [`../contracts.py`](../contracts.py) để điểm
> người và điểm AI **cùng thang, cùng field → so trực tiếp được**.
>
> **Một người chấm** (tác giả đồ án, quyết định #15). Rubric + tự hiệu chỉnh giúp chấm
> nhất quán; độ ổn định của nhãn đo bằng **tự chấm lại** 8–10 buổi sau 1–2 tuần.
>
> **Hai tầng (quyết định #13–#14):** rubric này là **tầng 1, chấm thuần nội dung**:
> chỉ dựa trên transcript + code, **không** xem video, **không** xem kết quả Proctor
> (giống hệt thông tin Inspector có). Gian lận được xử lý ở **tầng 2** (§5b), sau khi
> phiếu tầng 1 đã nộp.

---

## 0. Ba nguyên tắc bắt buộc (vi phạm là hỏng nhãn)

1. **Mù (blind):** khi chấm tầng 1, KHÔNG xem điểm AI, KHÔNG xem video/kết quả Proctor;
   khi chấm lại, KHÔNG xem phiếu lần trước. **Không chấm buổi mình làm ứng viên.**
2. **Dựa bằng chứng (evidence-based):** mỗi điểm phải kèm **câu trích trong
   transcript** làm bằng chứng. Không trích được = không đủ cơ sở cho điểm đó.
3. **Chiếu mỏ neo, không cảm tính:** luôn đọc bảng mô tả mức điểm (§3–4) rồi mới cho
   điểm. Phân vân giữa 2 mức → chọn mức thấp hơn và ghi lý do.

---

## 1. Chấm cái gì (bám `ScoreCard`)

| Field (ScoreCard) | Thang | Ai chấm |
|---|---|---|
| `competencies[].score` (mỗi năng lực do Plan định ra) | 0–5 | 👤 Người |
| `overall_score` | 0–5 | 👤 Người (xem §5) |
| `recommendation` | 5 mức (xem §5) | 👤 Người |
| `coding_eval.correctness` | 0–5 | ⚙️ Máy (test) + 👤 hiệu chỉnh |
| `coding_eval.code_quality / problem_solving / communication` | 0–5 | 👤 Người |
| `coding_eval.tests_passed / tests_total` | số | ⚙️ Máy — **không phải người/LLM** |
| `strengths / concerns / red_flags` | văn bản ngắn | 👤 Người |

**Danh sách `competencies` là 5 cột cố định cho mọi mảng IT** (I3): *technical_depth,
domain_knowledge, problem_solving, communication, collaboration*. Mỗi buổi chỉ khác **trọng số**
(lấy từ `PlanContract.competencies`; cột không dùng thì không có mặt). Bằng chứng theo từng kỹ
năng JD nằm ở `skill_findings`. Người chấm chấm từng cột theo mỏ neo §4.

---

## 2. Thang 0–5 nghĩa chung (áp cho mọi dimension)

| Điểm | Nghĩa tổng quát |
|---|---|
| **5** | Xuất sắc — vượt kỳ vọng level, chủ động, không cần gợi ý |
| **4** | Tốt — đạt vững kỳ vọng, cần gợi ý nhẹ |
| **3** | Đạt — làm được phần chính nhưng cần hỗ trợ / có lỗ hổng |
| **2** | Dưới mức — lúng túng, phụ thuộc gợi ý nhiều |
| **1** | Kém — không tiếp cận được / hiểu sai |
| **0** | **Không có bằng chứng** để chấm (khác với điểm 1 — 1 là có cố nhưng kém) |

> `0` = "không đủ dữ liệu" (competency không được đụng tới trong buổi). Đây cũng là
> tín hiệu để Orchestrator phát `EvidenceGap` → đào thêm. **Ghi nhận riêng**, đừng
> lẫn với điểm năng lực thấp.

---

## 3. Quy tắc trích bằng chứng

Mỗi `competencies[].score` kèm 1–2 field:
- `evidence`: **câu trích nguyên văn** từ transcript (phải **tìm thấy thật** trong
  transcript — đây chính là thứ sau này đo "evidence-grounding" của AI).
- `rationale`: 1 câu vì sao mức điểm đó (chiếu mỏ neo nào).

Ví dụ: `score=4`, `evidence="em sẽ tách thành hàm validate riêng để test từng case"`,
`rationale="chủ động nghĩ tới testability, đạt neo mức 4 của code_quality"`.

---

## 4. Bảng mỏ neo theo competency (anchor tables)

> Dưới là bộ **mẫu chuẩn** cho các competency hay gặp. Competency nào Plan sinh ra mà
> chưa có bảng → dùng **mẫu generic** cuối mục, điền mô tả neo (mức 5, 3, 1) lúc
> pilot (§7).

### 4.1 Problem-solving
| Điểm | Neo |
|---|---|
| 5 | Tự phân rã bài toán, nêu ≥2 hướng, phân tích trade-off, tự bắt edge case |
| 4 | Giải có cấu trúc, cân nhắc 1–2 lựa chọn, cần gợi ý nhẹ |
| 3 | Ra hướng chính nhưng cần gợi ý, bỏ sót edge case |
| 2 | Lúng túng, phụ thuộc gợi ý nhiều, logic rời rạc |
| 1 | Không tiếp cận được / hiểu sai đề |

### 4.2 Communication
| Điểm | Neo |
|---|---|
| 5 | Trình bày mạch lạc, chủ động làm rõ giả định, giải thích "vì sao" không chỉ "cái gì" |
| 4 | Rõ ràng, trả lời đúng trọng tâm, đôi chỗ cần hỏi lại |
| 3 | Hiểu được nhưng lan man / thiếu cấu trúc, phải gặng mới rõ ý |
| 2 | Khó theo dõi, trả lời lệch câu hỏi |
| 1 | Không truyền đạt được ý |

### 4.3 Technical depth (kiến thức chuyên môn)
| Điểm | Neo |
|---|---|
| 5 | Giải thích cơ chế bên dưới, biết giới hạn/đánh đổi, liên hệ thực tế |
| 4 | Nắm chắc khái niệm cốt lõi, áp dụng đúng, hổng ở phần nâng cao |
| 3 | Biết định nghĩa nhưng nông, áp dụng cần gợi ý |
| 2 | Nhầm lẫn khái niệm cơ bản |
| 1 | Không nắm nền tảng cần cho level |

### 4.4 Domain / role knowledge (hiểu việc theo JD)
| Điểm | Neo |
|---|---|
| 5 | Hiểu sâu bối cảnh nghề, nêu ví dụ cụ thể từ kinh nghiệm, biết ưu tiên gì |
| 4 | Nắm phần lớn yêu cầu vai trò, ví dụ hợp lý |
| 3 | Hiểu chung chung, ví dụ mờ |
| 2 | Hiểu lệch vai trò |
| 1 | Không hiểu công việc ứng tuyển |

### 4.5 Collaboration / behavioral (hành vi, làm việc nhóm)
| Điểm | Neo |
|---|---|
| 5 | Kể tình huống cụ thể (STAR), nêu vai trò bản thân + kết quả + bài học |
| 4 | Có ví dụ thật, hơi thiếu kết quả/đo lường |
| 3 | Trả lời chung chung, ít dẫn chứng cá nhân |
| 2 | Né tránh / đổ lỗi, không có ví dụ |
| 1 | Dấu hiệu tiêu cực rõ (thái độ, trung thực) |

### 4.6 Mẫu generic (cho competency chưa có bảng)
| Điểm | Neo (điền lúc pilot, §7) |
|---|---|
| 5 | Vượt kỳ vọng level: _(mô tả hành vi quan sát được)_ |
| 3 | Đạt mức tối thiểu: _(mô tả)_ |
| 1 | Không đạt: _(mô tả)_ |
> Chỉ cần định nghĩa rõ mức **5, 3, 1**; mức 4 và 2 là khoảng giữa.

### 4.7 Coding (nếu buổi có bài code) — `CodingEval`
| Dimension | 5 | 3 | 1 |
|---|---|---|---|
| **correctness** | Chạy đúng mọi test + edge case | Pass case chính, rớt edge | Sai logic cốt lõi |
| **code_quality** | Sạch, đặt tên tốt, tách hàm, dễ test | Chạy được nhưng rối / lặp | Bầy nhầy, không đọc nổi |
| **problem_solving** | Chọn tiếp cận tối ưu, lý giải trade-off | Giải đúng hướng thường | Brute-force mù, không giải thích |
| **communication** | Vừa code vừa giải thích suy nghĩ rõ | Giải thích khi được hỏi | Im lặng / không diễn đạt |

`tests_passed / tests_total` **lấy từ kết quả chạy thật**, KHÔNG người chấm, KHÔNG
LLM đoán. `correctness` của người tham chiếu con số này rồi hiệu chỉnh.

---

## 5. `overall_score` & `recommendation`

**overall_score** = trung bình **có trọng số** các competency (trọng số lấy từ Plan),
làm tròn tới 0.5. Người chấm vẫn được phép lệch ±0.5 nếu có lý do ghi rõ.

**recommendation** — phán đoán tổng thể, neo theo overall nhưng **cho phép override khi
có red flag**:

| overall_score | recommendation mặc định |
|---|---|
| ≥ 4.5 | `strong_hire` |
| 3.5 – 4.4 | `hire` |
| 3.0 – 3.4 | `lean_hire` |
| 2.0 – 2.9 | `no_hire` |
| < 2.0 | `strong_no_hire` |

> **Red flag chỉ lấy từ nội dung transcript** (ứng viên tự mâu thuẫn, nói điều sai sự thật,
> thái độ tiêu cực nặng trong lời nói) → được hạ khuyến nghị, ghi vào `red_flags`.
> **Không** hạ điểm vì gian lận phát hiện qua video/Proctor: việc đó thuộc tầng 2 (§5b).

---

## 5b. Tầng 2: xem lại gian lận (chỉ sau khi đã nộp phiếu tầng 1)

1. Mở danh sách các **đợt bị Proctor đánh dấu** và các **competency có bằng chứng trùng thời
   điểm gian lận** (`EvidenceFlag`, Orchestrator tự tính).
2. Xem video **camera + màn hình** tại đúng các đợt đó (không cần xem cả buổi).
3. Mỗi đợt: **xác nhận** (gian lận thật) hoặc **bác bỏ** (báo nhầm). Ca lửng lơ thì ghi lý do.
4. Kết luận: có ≥1 đợt xác nhận → buổi **vô hiệu** (`invalidated`, cần phỏng vấn lại).
   **Không sửa điểm nội dung.** Không có đợt nào xác nhận → `valid`.
5. Lưu `evaluation/corpus/<id>/integrity_review.json` (`IntegrityReview`). Các đợt đã xác
   nhận/bác bỏ cũng là nhãn để ước lượng lại `r`, `f` của Proctor (cách B).

---

## 6. Phiếu chấm (1 buổi = 1 phiếu, khớp `ScoreCard`)

Điền một file như sau (để nạp thẳng vào harness, không phải convert):

```json
{
  "interview_id": "mock-001",
  "rater_id": "author",
  "attempt": 1,
  "track": "tech",
  "competencies": [
    {"name": "problem_solving", "score": 4, "weight": 0.3,
     "evidence": "<trích nguyên văn transcript>", "rationale": "<1 câu>"},
    {"name": "communication", "score": 3, "weight": 0.2,
     "evidence": "...", "rationale": "..."}
  ],
  "coding_eval": {"correctness": 4, "code_quality": 3,
                  "problem_solving": 4, "communication": 3,
                  "tests_passed": 7, "tests_total": 10},
  "overall_score": 3.5,
  "recommendation": "hire",
  "strengths": ["..."], "concerns": ["..."], "red_flags": []
}
```

Quy ước lưu: `evaluation/corpus/<interview_id>/gold/<rater_id>.json` (lần chấm lại:
`gold/<rater_id>.retest.json`, `"attempt": 2`). Mẫu đầy đủ: `evaluation/corpus/template-mock/`. Kiểm tra phiếu: `python3 -m evaluation.corpus evaluation/corpus` (bắt thiếu evidence, trích dẫn không có trong transcript, trọng số lệch, tự chấm buổi của mình...).
(Điểm AI lưu `.../inspector.json` — harness so 2 bên.)

---

## 7. Quy trình tự hiệu chỉnh (một người chấm)

### Bước 1: Pilot (trước khi chấm đại trà)
- Chọn **2–3 buổi pilot** đa dạng (1 yếu, 1 khá, 1 giỏi). Chấm theo rubric.
- Chỗ nào phân vân giữa 2 mức → ghi lại câu trả lời đó làm **ví dụ ranh giới** và **sửa
  thẳng bảng §4** cho rõ (vd "giải thích đúng nhưng không nêu trade-off = 3, không phải 4").
- Sau pilot, **khoá rubric**. Gặp ca lạ trong lúc chấm đại trà thì ghi lại, không đổi neo giữa chừng.

### Bước 2: Chấm đại trà
- Mỗi buổi: **tầng 1 trước** (nộp phiếu), **tầng 2 sau** (§5b).
- Harness chỉ hiện điểm AI **sau khi** phiếu tầng 1 đã lưu.

### Bước 3: Chấm lại (đo độ ổn định)
- Sau **1–2 tuần**, chọn ngẫu nhiên **8–10 buổi**, chấm lại tầng 1 **không xem phiếu cũ**.
- Tính QWK giữa lần 1 và lần 2 (§8). Competency nào **QWK < 0.6** thì coi là nhãn chưa ổn
  định: báo cáo riêng, không dùng để kết luận mạnh về AI ở competency đó.
- Nếu sau này có thêm một người chấm, cho họ chấm cùng 8–10 buổi để có thêm κ giữa hai người.

---

## 8. Tính & báo cáo độ tin cậy

| Chỉ số | Dùng cho | Ghi chú |
|---|---|---|
| **QWK** (quadratic weighted kappa) | điểm 0–5 (thứ bậc) | phạt lệch xa nặng hơn, hợp thang điểm |
| **Cohen's κ** | `recommendation` (hạng mục) | đồng thuận phân loại |
| **MAE** | sai số tuyệt đối trung bình | dễ đọc cho hội đồng |

**Hai con số cần có trong báo cáo:**
1. **κ tự chấm lại** (lần 1 vs lần 2) = độ ổn định của nhãn.
2. **κ AI–người** (Inspector vs phiếu lần 1, tầng 1).

Diễn giải được: *"AI khớp với người chấm ở mức X; người chấm tự khớp với chính mình ở mức Y."*
**Không** nói được *"AI xấp xỉ một người chấm khác"*, vì không có người chấm thứ hai.

---

## 9. Hạn chế (ghi thẳng vào báo cáo, không giấu)

- **Một người chấm, lại là tác giả hệ** → có thể vô tình chấm theo cách hệ chấm. Giảm bằng:
  chấm mù với điểm AI, không chấm buổi mình làm ứng viên, tự chấm lại.
- Người chấm là sinh viên, chưa phải HR chuyên nghiệp.
- Mẫu nhỏ (~30 buổi, ~5–6 người tham gia) → **chưa khái quát**; mục tiêu là có số liệu cơ bản.
- Tầng 1 không phản ánh gian lận; gian lận nằm ở tầng 2 và trong `FinalReport`.

---

### Liên quan
- Schema điểm: [`../contracts.py`](../contracts.py) (`ScoreCard`, `CompetencyScore`, `CodingEval`, `Recommendation`).
- Kế hoạch & vai trò: [`../docs/requirements-chot.md`](../docs/requirements-chot.md) §5, §6.
- Đề cương (RQ1): [`../docs/de-cuong-do-an.md`](../docs/de-cuong-do-an.md).
