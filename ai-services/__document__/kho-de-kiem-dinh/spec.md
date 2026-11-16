# Spec — Kho đề có kiểm định (Assignment Agent vai mới)

> Ngày 16/11/2026, nhánh `feat/ai-orchestrator`. Theo luồng refactor phase 1 (15/11): HR **chọn đề trong kho**, kho do "ae mình gen".
> Người dùng chốt 16/11: giữ Assignment Agent với vai mới là **xây kho đề offline**; bài code phải có **nhiều bài và bộ test chuẩn,
> bao mọi trường hợp, không phải test dỏm dễ qua**; theo đề xuất của Claude (nguồn mở + viết lại biến thể, ~60 bài + ~200 câu quiz).
> Các chỗ ghi *(Claude chọn)* là quyết định của Claude, người dùng rà lại.

## 1. Mục đích (lý do)

- Phase 1 (OA, giống Codility) và phase 3 (phỏng vấn người, phần code) đều cần **đề lấy từ kho**. Điểm bài code là **con số tính bằng
  code** và đưa thẳng vào report của Inspector. Test yếu thì điểm sai, HR mất niềm tin vào cả hệ thống.
- Hiện trạng tệ: `app/skills/interview_planning/scripts/planning_tools.py` có khoảng 7 bài viết tay, 3–4 test mỗi bài, chỉ Python.
  - Ví dụ Two Sum: lời giải O(n²) vẫn qua hết; `return [0, 1]` qua được 2/3 test.
  - Lỗi C2 trong buổi test tay 13/11 (test case hỏng) cũng từ đây.
- Bộ đề lớn trên mạng cũng có test yếu hoặc sai (báo cáo về CodeContests: nhiều test sinh tự động không hợp lệ, nhiều bài chấm sai
  cả lời giải đúng). Nên **mọi bài phải qua dây chuyền kiểm định của mình**, không tin test có sẵn.
- Luận văn: dây chuyền cho ra **con số đo được** về độ mạnh của test (mục 9), dùng làm bằng chứng cho phần chấm điểm (RQ1).

## 2. Mục tiêu / Không phải mục tiêu / Phản mục tiêu

**Mục tiêu**
1. Kho v1: **60 bài code** dạng hàm và **200 câu quiz**, mỗi mục có nhãn (cấp, độ khó, chủ đề, kỹ năng), song ngữ vi/en.
2. Mỗi bài code qua đủ 6 bước kiểm định (mục 5) và có **báo cáo kiểm định** lưu kèm.
3. Một **judge** chạy code cô lập, dùng chung cho dây chuyền kiểm định và cho chấm lúc thi (cùng kết quả ở cả hai nơi).
4. Định dạng **gói kho** có phiên bản để backend mới (team viết lại) nhập vào DB và phục vụ HR chọn đề.
5. Thêm bài mới vào kho bằng một lệnh, chạy lại kiểm định được bất cứ lúc nào.

**Không phải mục tiêu (v1)**
- Bài kiểu project (nhiều file, có trợ lý AI): để sau.
- Ngôn ngữ Java / C++: chưa làm, nhưng định dạng chữ ký hàm phải đủ để thêm sau mà không sửa lại bài (mục 4.2).
- Giao diện HR chọn đề, giao diện làm bài: việc của team (BE/FE làm lại).
- Planning Agent vai "gợi ý câu hỏi": spec riêng.
- Phát hiện gian lận trong editor (dán code…): thuộc phần giám sát.

**Phản mục tiêu** (có chạy cũng là hỏng)
- Test **loại nhầm lời giải đúng**: so output quá cứng, giới hạn thời gian quá chặt, bài có nhiều đáp án đúng mà chấm một đáp án.
- Ứng viên thấy được test ẩn, hoặc đề **giống y bản gốc** trên mạng đến mức tra ra lời giải ngay.
- Chạy code ứng viên **không cô lập** (hiện backend chạy `subprocess` ngay trong container backend: lỗ hổng bảo mật).
- Bài dùng nguồn có license không rõ.

## 3. Ràng buộc

- Code nằm trong `ai-services/` (ai-services **không có DB**: kho là gói file; backend sở hữu bản lưu trong DB — đúng
  `__document__/architecture.md` mục cuối).
- Không sửa `docker-compose.yml` / `configs/` của team; judge là container riêng, file compose riêng của mình (overlay) cho tới khi
  chốt với team.
- Chạy LLM tốn tiền: ước tính (dry-run) và người dùng duyệt trước khi chạy cả kho.
- Mỗi bài ghi rõ nguồn, mã gốc, license, ghi công (CC BY 4.0 yêu cầu ghi công).
- Log chỉ số đếm; không đưa code của ứng viên thật vào kho hay vào test.

## 4. Định dạng bài code

### 4.1 Dạng bài: viết hàm *(Claude chọn — người dùng để Claude quyết)*
- Giống Codility: ứng viên viết `solution(...)` theo chữ ký cho sẵn, không tự đọc stdin. Hợp với giao diện hiện tại
  (`function_name`, `starter_code`) và dễ cho người mới.
- Lý do không chọn stdin/stdout: chạy được mọi ngôn ngữ nhưng ứng viên phải tự xử lý input, khác trải nghiệm Codility mà luồng mới muốn.

### 4.2 Chữ ký có kiểu (để sinh khung cho nhiều ngôn ngữ)
- Kiểu cho phép: `int`, `float`, `bool`, `string`, `list[T]`, `list[list[T]]` (tối đa 2 tầng). Không dùng dict / object tự do ở v1.
- Từ chữ ký sinh ra: code khởi đầu và khung chạy (harness) cho **Python và JavaScript** ở v1 *(Claude chọn)*; Java/C++ thêm sau.
- Bài nào không biểu diễn được bằng các kiểu này thì không đưa vào v1 (ví dụ cây nhị phân, danh sách liên kết) *(Claude chọn: tránh
  khung chạy riêng từng bài)*.

### 4.3 Gói một bài (thư mục `bank/problems/<id>/`)
| File | Nội dung |
|---|---|
| `problem.json` | `id`, `version`, `title`/`statement` vi + en (markdown), `level` (junior/mid/senior), `difficulty`, `topics`, `signature`, `constraints` (ràng buộc có số), `examples`, `time_limit_ms` theo ngôn ngữ, `memory_mb`, `checker`, `source` {dataset, original_id, license, attribution}, `interviewer_notes` (lời giải tóm tắt, độ phức tạp, gợi ý — chỉ người phỏng vấn thấy, dùng ở phase 3) |
| `refs/` | `ref_a.py`, `ref_b.py` (2 lời giải đúng độc lập), `brute.py` (chậm nhưng chắc đúng, cho input nhỏ); bản JS của ít nhất một lời giải |
| `gen/` | `generator.py` (có seed, sinh input theo nhóm), `validator.py` (kiểm input đúng `constraints`) |
| `tests/<nhóm>/NNN.json` | `{"inputs": [...], "expected": ...}` |
| `wrong/` | lời giải sai, mỗi file ghi loại lỗi (mục 5 bước 5) |
| `report.json` | kết quả kiểm định (mục 5), ngày chạy, phiên bản judge |

### 4.4 Bộ so kết quả (`checker`)
- `exact`; `float` (sai số tương đối/tuyệt đối 1e-6); `unordered` (danh sách không quan tâm thứ tự);
  `custom` (một hàm Python kiểm đáp án có hợp lệ không — cho bài có nhiều đáp án đúng, ví dụ trả về chỉ số bất kỳ thoả điều kiện).
- Bài có nhiều đáp án đúng **bắt buộc** `custom` hoặc `unordered`. Đây là chỗ hay loại nhầm lời giải đúng nhất.

### 4.5 Nhóm test và điểm *(Claude chọn số)*
| Nhóm | Ứng viên thấy? | Tối thiểu | Trọng số điểm |
|---|---|---|---|
| `sample` | Có | 2 | 0 |
| `basic` | Không | 5 | 40 % |
| `edge` | Không | 8 | 35 % |
| `large` | Không | 3 | 25 % |
- Điểm bài = tổng theo nhóm (tỉ lệ test qua × trọng số), làm tròn tới số nguyên 0–100. Tính bằng code, không dùng LLM.
- `edge`: rỗng / 1 phần tử / giá trị cực tiểu, cực đại / âm / trùng lặp / đã sắp xếp / sắp ngược… tuỳ bài; generator phải ghi test nào
  phủ ca nào.
- `large`: dữ liệu ở giới hạn ràng buộc, đủ để lời giải chậm hơn một bậc độ phức tạp bị quá giờ.

## 5. Dây chuyền kiểm định (mỗi bài, mọi bước phải đạt)

1. **Lấy và chuyển đề**
   - Lấy bài từ nguồn (mục 6), chuyển sang dạng hàm.
   - Bài gốc dạng stdin: chạy lời giải gốc trên test gốc **và** lời giải đã chuyển trên test đã chuyển; hai bên phải khớp 100 %.
2. **Lời giải mẫu**
   - `ref_a` lấy từ nguồn (lời giải đúng có sẵn) hoặc LLM viết; `ref_b` viết **độc lập** (LLM khác hoặc lần gọi khác không thấy
     `ref_a`); `brute` viết đơn giản nhất có thể.
   - Trên mọi test và mọi input stress: `ref_a == ref_b` (theo `checker`); trên input nhỏ: cả hai `== brute`.
3. **Sinh test**: generator sinh đủ số test từng nhóm (mục 4.5); `validator` kiểm **mọi** input; `expected` lấy từ `ref_a` (đã được
   bước 2 xác nhận).
4. **Stress test**: ít nhất **2 000** input nhỏ ngẫu nhiên, `ref_a`, `ref_b`, `brute` không lệch lần nào *(Claude chọn số)*.
5. **Đo độ khó qua (kill rate)**
   - Gom ít nhất **10 lời giải sai** mỗi bài:
     - lời giải sai thật có sẵn trong nguồn (CodeContests có trường lời giải sai);
     - LLM viết sai có chủ đích theo các kiểu: lệch 1, quên ca biên, tràn số, sai khi trùng lặp, đọc sai đề;
     - ít nhất 1 lời giải **đúng nhưng chậm** (một bậc độ phức tạp).
   - Lời giải "sai" nào qua hết test **và** qua stress so với `brute` thì có thể thực ra là đúng: đánh dấu "có thể tương đương", loại
     khỏi phép tính, ghi vào báo cáo để người duyệt.
   - Điều kiện đạt: bộ test loại được **≥ 95 %** số lời giải sai còn lại, và lời giải chậm **phải** bị loại ở nhóm `large`.
     Chưa đạt thì sinh thêm test có mục tiêu (từ input mà stress tìm được để phân biệt), tối đa 3 vòng; vẫn chưa đạt thì bỏ bài.
6. **Không loại nhầm lời giải đúng**
   - Chạy **mọi** lời giải đúng có sẵn trong nguồn (thường nhiều) qua bộ test mới: **≥ 99 %** phải đạt.
   - Không đạt → nghi test sai, checker quá cứng hoặc giới hạn thời gian quá chặt → sửa rồi chạy lại.
   - Giới hạn thời gian = max(1 000 ms, 3 × thời gian lâu nhất của `ref_a` trên nhóm `large`), đo trên judge, theo từng ngôn ngữ
     *(Claude chọn)*.

Sau 6 bước: **viết lại biến thể** (mục 6.2), **gắn nhãn**, rồi team **duyệt tay** (đề đọc hiểu được, nhãn đúng, ghi chú người phỏng vấn
đúng). Chỉ bài được duyệt mới vào gói kho phát hành.

## 6. Nguồn đề

### 6.1 Nguồn *(Claude chọn, người dùng đồng ý hướng "nguồn mở + viết lại")*
- **TACO** (BAAI, Apache 2.0, có lời giải và nhiều test): chỉ lấy các nguồn con có license rõ; **bỏ** phần ghi license không rõ
  (thẻ dataset ghi HackerRank không rõ license).
- **CodeContests** (DeepMind, CC BY 4.0): có lời giải đúng **và sai**, quý cho bước 5–6.
- **EvalPlus** (HumanEval+ / MBPP+): bài cấp hàm, dễ, hợp junior.
- Trước khi nhập, kiểm lại license **từng nguồn con** từ file LICENSE và thẻ dataset gốc; ghi vào `source` của từng bài.
- Không lấy đề từ LeetCode / Codility / HackerRank (bản quyền).

### 6.2 Viết lại biến thể (chống tra Google)
- LLM viết lại đề: đổi bối cảnh câu chuyện, tên, đơn vị; **giữ nguyên ý nghĩa vào/ra** → bộ test từ bước 3 vẫn dùng được.
- Kiểm: một LLM khác đọc đề **mới** (không thấy đề gốc), viết lời giải; lời giải đó phải qua bộ test. Không qua → đề mới mơ hồ hoặc
  sai nghĩa → viết lại (tối đa 2 lần) hoặc người duyệt sửa.
- Việc đổi ràng buộc / định dạng (khó hơn) để sau v1.

### 6.3 Phân bổ v1 *(Claude chọn)*
- 60 bài = 3 cấp × 20. Chủ đề: mảng / chuỗi, bảng băm, hai con trỏ / cửa sổ trượt, sắp xếp / tìm kiếm nhị phân, ngăn xếp / hàng đợi,
  đồ thị BFS / DFS (biểu diễn bằng danh sách cạnh), quy hoạch động, tham lam.
- Junior thiên về EvalPlus + bài dễ; senior thiên về CodeContests.

## 7. Judge (chạy code cô lập)
- Một service riêng (container riêng), API nội bộ: `POST /run` {language, code, signature, tests, checker, time_limit_ms, memory_mb}
  → kết quả từng test (đạt / sai / quá giờ / lỗi chạy / quá bộ nhớ, thời gian chạy). Không trả `expected` của test ẩn ra ngoài
  (người gọi tự lọc theo quyền).
- Cô lập: không mạng, không root, file hệ thống chỉ đọc (trừ thư mục tạm), giới hạn CPU / bộ nhớ / số tiến trình / thời gian.
  Công cụ cô lập: builder chọn (ví dụ nsjail, gVisor, container dùng một lần), miễn đạt các giới hạn trên và có test chứng minh
  (code cố mở mạng, fork bomb, ghi file ngoài thư mục tạm, chạy vô hạn → đều bị chặn).
- Dây chuyền kiểm định và chấm lúc thi **dùng cùng judge** → giới hạn thời gian đo ở đâu thì chấm ở đó.
- Ai vận hành judge khi lên sản phẩm (AI hay BE): **chốt với team**. Đề xuất: phía AI làm và giao container, BE chỉ gọi.

## 8. Kho quiz
- Mỗi câu: `prompt`, 4 phương án, `answer` (A–D), `explanation`, `skill`, `level`, `difficulty`, vi + en, `source` — mở rộng từ
  `QuizQuestion` hiện có trong `app/contracts.py`.
- v1: 200 câu chia theo nhóm kỹ năng (backend, frontend, data, devops, AI/ML) × 3 cấp *(Claude chọn)*.
- Kiểm định:
  1. **2 mô hình khác nhau** trả lời độc lập, không thấy đáp án; cả hai phải ra đúng `answer`.
     Lệch → câu có thể sai đáp án hoặc mơ hồ → sửa / bỏ.
  2. Kiểm "đúng một đáp án": hỏi mô hình xem có phương án nào khác cũng đúng không.
  3. Chống trùng: câu quá giống câu đã có (so độ tương đồng) thì bỏ.
  4. Team duyệt tay.

## 9. Đo chất lượng (cho luận văn)
Mỗi bài và toàn kho, ghi trong `report.json` và một bảng tổng `bank/BAO-CAO.md`:
- **Kill rate** (bước 5) — so với **bộ test gốc của nguồn** chạy trên cùng các lời giải sai (baseline): cho thấy test của mình mạnh
  hơn bao nhiêu.
- **Tỉ lệ loại nhầm** lời giải đúng (bước 6), cũng so với baseline.
- Số input stress, số vòng sinh thêm test, số bài bị bỏ và lý do.
- Quiz: tỉ lệ câu bị loại ở từng bước kiểm.
Ghi chú cách đo và giới hạn (theo quy ước số liệu của dự án: mỗi lần đo lưu trong repo, kèm caveat).

## 10. Đầu ra cho backend mới
- **Gói kho** có phiên bản: `bank/dist/bank-<version>.json` (hoặc thư mục) gồm đề, chữ ký, code khởi đầu, nhóm test, checker, giới hạn,
  nhãn, ghi chú người phỏng vấn, nguồn / ghi công. Test ẩn nằm trong gói nhưng backend **không bao giờ** gửi cho phía ứng viên.
- Hợp đồng nhập gói + API judge ghi vào tài liệu hợp đồng phía AI (đang chuẩn bị cho team).
- Bài được sửa → `version` tăng; buổi đã thi giữ phiên bản lúc thi (để chấm lại được).

## 11. Assignment Agent làm gì trong dây chuyền
- Phần dùng LLM: chuyển đề sang dạng hàm, viết `ref_b` / `brute` / generator / validator, viết lời giải sai có chủ đích, viết lại
  biến thể, dịch vi/en, gợi ý nhãn, viết `interviewer_notes`, sinh và kiểm quiz.
- Phần **không** dùng LLM: chạy judge, so kết quả, tính kill rate, quyết định đạt / không đạt. LLM không bao giờ tự quyết bài đạt.
- Model: cấu hình qua `get_chat_client` hiện có; dùng model mạnh cho viết code và lời giải (chạy offline, chất lượng hơn tốc độ);
  ref_b và bước kiểm biến thể dùng **model khác** với bước sinh để tránh cùng một lỗi *(Claude chọn)*.

## 12. Để builder quyết
Công cụ cô lập của judge; cách tổ chức thư mục code dây chuyền; định dạng chính xác của gói kho (miễn đủ trường mục 10); cách chọn bài
từ nguồn trong mỗi chủ đề; ngưỡng độ tương đồng chống trùng quiz.

## 12b. Làm rõ sau builder check (16/11) — thay thế các mục trên khi mâu thuẫn

1. **Phạm vi: chỉ offline.** Việc này giao: dây chuyền kiểm định, judge (container), gói kho, tài liệu hợp đồng. **Không** đổi luồng
   phỏng vấn hiện tại (`AssignmentContract`, `run_code` subprocess) — `main` giữ nguyên để demo, BE/FE sẽ được team làm lại (người
   dùng 16/11). `qa_questions` sau này do Planning vai "gợi ý câu hỏi" lo (spec riêng).
2. **Chạy lời giải và test gốc của nguồn** *(Claude chọn)*:
   - Judge có **hai chế độ**: `function` (Python 3, JavaScript — chế độ thi) và `stdin` (**chỉ dùng trong kiểm định**: Python 3, C++17,
     Java 17). Không hỗ trợ Python 2: lời giải Python 2 bị bỏ qua.
   - Mỗi bài thêm `adapter.py` trong gói (mục 4.3): `to_stdin(inputs) -> str` và `from_stdout(text) -> value`. LLM viết adapter;
     bước 1 kiểm adapter (lời giải gốc qua stdin và lời giải dạng hàm phải khớp 100 % trên test gốc).
   - Lời giải đúng của nguồn mà **chỉ** bị quá giờ ở nhóm `large` (không sai kết quả nào) → xếp loại "đúng nhưng chậm": không tính vào
     ngưỡng ≥ 99 % của bước 6, ghi số lượng vào báo cáo. Sai kết quả ở bất kỳ test nào → tính là loại nhầm.
   - Bài nào không gom đủ 10 lời giải sai (kể cả LLM viết thêm) hoặc ít hơn **5** lời giải đúng chạy được để làm bước 6 → LLM viết thêm
     lời giải đúng (model khác) cho đủ 5, đã qua stress với `brute`; ghi rõ trong báo cáo là "lời giải đúng do LLM viết".
3. **JavaScript** *(Claude chọn)*: kill rate và ngưỡng ≥ 99 % chỉ tính trên Python và lời giải `stdin` của nguồn. Với JS chỉ cần:
   `ref` bản JS qua mọi test; giới hạn thời gian đo riêng cho JS; **một lời giải JS chậm** phải bị loại ở `large`.
   Không loại được → tăng cỡ nhóm `large` (dùng chung mọi ngôn ngữ); vẫn không được → bài đó không mở cho JS.
4. **Bài EvalPlus** (không có lời giải sai, một lời giải chuẩn) *(Claude chọn)*: lời giải sai do LLM viết theo các kiểu ở bước 5; bước 6
   dùng ≥ 5 lời giải đúng do LLM viết (model khác, đã qua stress). Baseline ở mục 9 = **test gốc HumanEval/MBPP** (cách so của chính
   bài báo EvalPlus). Báo cáo tách số liệu nhóm EvalPlus khỏi nhóm CodeContests/TACO.
5. **Giới hạn thời gian theo máy** *(Claude chọn)*: gói kho lưu `ref_time_ms` (đo lúc kiểm định) chứ không chốt cứng. Khi nhập kho
   vào máy chấm thật, chạy lệnh `calibrate`: đo lại `ref_a` trên nhóm `large` **ngay trên máy đó** rồi đặt giới hạn theo công thức
   mục 5 bước 6. Kiểm định chạy trên máy nào cũng được, miễn là cùng image judge.
6. **Đặc quyền của judge**: công cụ cô lập do builder chọn, nhưng **ưu tiên cách không cần container privileged** (mục 13: máy chạy
   thật là của team). Ghi rõ yêu cầu của host trong README judge.
7. **Nhãn quiz** *(Claude chọn)*: hai tầng — `area` (backend / frontend / data / devops / ai) và `skill` lấy từ **danh sách kỹ năng
   chuẩn** dùng chung với `match_skills` của Planning (mở rộng danh sách đó nếu thiếu, tên viết thường, gạch nối, ví dụ `sql`,
   `rest-api`, `docker`). Bài code dùng cùng danh sách cho `topics` kỹ năng (ngoài chủ đề thuật toán).

## 12c. Người dùng chốt 16/11 (lần 2) — thay thế các mục trên khi mâu thuẫn

1. **LLM = Claude trong một phiên Claude Code riêng ("phiên kho đề")**, không gọi API tính tiền theo token. Người dùng: "tại sao không
   dùng claude viết lại đề, tạo 1 session viết lại đề từ một pool data đề nào đó". Mọi chỗ "LLM viết" ở mục 5, 6.2, 11, 12b là phiên
   này (hoặc subagent của nó) viết ra file; dây chuyền kiểm định vẫn là script chạy judge, **không** để LLM tự quyết bài đạt (mục 11).
   Không dùng `get_chat_client` cho dây chuyền v1. Mục 3 "dry-run + duyệt trước khi chạy cả kho" đổi thành: chạy thử 3 bài, báo số liệu
   + lượng dùng của phiên, người dùng duyệt rồi mới làm tiếp cả mốc.
2. **Độc lập giữa các lời giải** *(Claude chọn)*: vì cùng một họ model, độ đúng **neo vào lời giải của người** trong nguồn
   (CodeContests / TACO: nhiều lời giải đúng và sai do người viết), không neo vào Claude. Chỗ spec ghi "model khác" → **subagent mới,
   không thấy file của bước trước** (ngữ cảnh sạch), ưu tiên khác tầng model (ví dụ Sonnet viết `ref_b`, Opus viết `brute`). Báo cáo ghi
   rõ đây là độc lập yếu hơn so với hai hãng model (caveat cho luận văn).
3. **Làm bài code thuật toán trước**, quiz sau.
4. **Mốc 1: 30 bài code + 150 câu quiz** (người dùng chọn mốc lớn hơn). Thay phân bổ 6.3 cho mốc này *(Claude chọn)*: 30 bài = 3 cấp ×
   10, lấy từ **CodeContests trước** (có lời giải sai thật cho bước 5), TACO bù chủ đề thiếu; EvalPlus để sau mốc 1. Đủ 8 chủ đề ở 6.3,
   mỗi chủ đề ≥ 2 bài. Quiz 150 câu = 5 nhóm × 3 cấp × 10. Kiểm quiz (mục 8 bước 1): 2 subagent ngữ cảnh sạch khác tầng model trả lời
   độc lập; caveat như ý 2.
5. **Người duyệt tay**: chưa chốt — mặc định người dùng; phiên kho đề hỏi lại trước khi phát hành gói.

6. **Viết lại nhẹ, dựa vào nguồn** (người dùng: "dựa vào pool data đề bài xong mình viết lại một tí kiểu biến tấu cái đề thôi chứ
   không cần thay đổi gì quá nhiều"). Chỉ đổi câu chuyện / tên / đơn vị (mục 6.2), giữ nguyên vào / ra / ràng buộc. Giảm việc Claude viết
   *(Claude chọn, theo ý người dùng)*:
   - `ref_a`, `ref_b` = **hai lời giải đúng khác nhau do người viết** trong nguồn (không để Claude viết `ref_b`); chỉ khi nguồn thiếu mới
     theo 12b ý 2.
   - Lời giải sai cho bước 5 = lời giải sai thật trong nguồn; Claude chỉ viết thêm khi thiếu (vẫn cần ≥ 10 và 1 lời giải đúng nhưng chậm).
   - Claude viết: đề biến thể, `adapter.py` (chuyển sang dạng hàm), generator, validator, `brute`. Giữ bước kiểm 6.2 (subagent ngữ cảnh
     sạch giải từ đề mới).
   - **Không bỏ** sinh thêm test + kill rate: test gốc CodeContests thường yếu — đúng loại "testcase dỏm" người dùng muốn tránh.
   - Dạng bài vẫn là **viết hàm** (mục 4.1) — người dùng chọn lại 16/11.

## 13. Việc cần chốt với team (không chặn việc xây)
- Ai vận hành judge khi lên sản phẩm.
- Backend mới nhập gói kho thế nào, và bỏ đường chạy code `subprocess` hiện tại.
