# Báo cáo kiểm định kho đề

Sinh bởi `bank/cli.py report` từ `report.json` của từng bài (không sửa tay). Chỉ có số đếm và mã bài / mã lời giải / mã test; không có code hay dữ liệu test.

- Số bài: 3 (pass 2, fail 1, báo cáo cũ 0, chưa kiểm định 0); đã duyệt 0.
- Judge: 1.0.0 (build 81178b69d6ed6547). Lần kiểm định mới nhất: 2026-11-17T01:14:31Z.

## Tổng quan từng bài

| Mã | Cấp / độ khó | Chủ đề | Test sample/basic/edge/large | Test có mục tiêu | TL python / js (ms) | Ngôn ngữ | Trạng thái | Lý do (khi fail) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| p-0001 | junior / medium | hash-table | 4/9/17/4 | 0 | 1000 / 1000 | python, javascript | fail | step6: 6 of 40 correct solutions are falsely rejected (15.0% > 1%; the tests, the checker or the time limit may be wrong): solutions/correct/008.py on edge/016, solutions/correct/010.py on edge/016, solutions/correct/012.java on edge/016, solutions/correct/017.py on edge/016, solutions/correct/031.… |
| p-0002 | mid / medium | greedy, sorting-binary-search | 6/9/15/5 | 0 | 1000 / 1000 | python, javascript | pass | — |
| p-0003 | senior / hard | dynamic-programming | 4/9/14/4 | 0 | 1000 / 1000 | python, javascript | pass | — |
| **Tổng** | — | — | 14/27/46/13 | 0 | — | — | pass 2, fail 1, báo cáo cũ 0 | — |

## Kill rate (lời giải sai)

| Mã | W chạy được | Kill rate vòng 0 (trước test có mục tiêu) | Baseline gốc (public+private) | Baseline gốc+generated | Kill rate cuối (lạc quan) | Tương đương (có thể) | Unverified | Vòng (test có mục tiêu) | original_killers_unresolved |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| p-0001 | 28 | 100.0% (27/27) | 11.1% (3/27) | 63.0% (17/27) | 100.0% (27/27) | 1 | 0 | 0 | 0 |
| p-0002 | 30 | 100.0% (30/30) | 26.7% (8/30) | 46.7% (14/30) | 100.0% (30/30) | 0 | 0 | 0 | 0 |
| p-0003 | 28 | 100.0% (28/28) | 71.4% (20/28) | 89.3% (25/28) | 100.0% (28/28) | 0 | 0 | 0 | 0 |
| **Tổng** | 86 | 100.0% (85/85) | 36.5% (31/85) | 65.9% (56/85) | 100.0% (85/85) | 1 | 0 | 0 | 0 |

## Loại nhầm lời giải đúng (false rejection)

| Mã | Loại nhầm của mình | Loại nhầm baseline (test gốc, bước 1) | slow_only | truly_wrong (nhãn) | step6_exclusions |
| --- | --- | --- | --- | --- | --- |
| p-0001 | 15.0% (6/40) | 0.0% (0/40) | 0 | 0 | 0 |
| p-0002 | 0.0% (0/36) | 10.0% (4/40) | 0 | 0 | 0 |
| p-0003 | 0.0% (0/36) | 10.0% (4/40) | 0 | 0 | 0 |
| **Tổng** | 5.4% (6/112) | 6.7% (8/120) | 0 | 0 | 0 |

## Sức chứa của judge và chấm xấu nhất (bộ thi đầy đủ)

| Mã | Số test | Thân request (MiB, json.dumps mặc định) | Số giá trị JSON của thân | Số giá trị JSON của expected | Chấm xấu nhất python (ms) | Chấm xấu nhất javascript (ms) |
| --- | --- | --- | --- | --- | --- | --- |
| p-0001 | 34 | 9.27 | 1022614 | 0 | 37400 | 37400 |
| p-0002 | 35 | 6.28 | 1003674 | 0 | 38500 | 38500 |
| p-0003 | 31 | 7.25 | 2009940 | 0 | 34100 | 34100 |
| **Lớn nhất** | 35 | 9.27 | 2009940 | 0 | 38500 | 38500 |
Trần chấm xấu nhất của một lần thi: 90 000 ms (Inspector chờ 2' sau closed_at  hợp đồng 8.1); bộ test vượt trần thì bài hỏng.


## Mục chờ người duyệt (mã lời giải)

### p-0001
- Có thể tương đương (loại khỏi mẫu số, chờ người duyệt): `solutions/incorrect/009.cpp`
- Loại nhầm của mình (false rejection): `solutions/correct/008.py`, `solutions/correct/010.py`, `solutions/correct/012.java`, `solutions/correct/017.py`, `solutions/correct/031.py`, `solutions/correct/037.cpp`

## Cách đo

- **Nguồn số liệu.** `report.json` do `verify` ghi cho từng bài; báo cáo này chỉ tổng hợp lại, không đo thêm. Dòng **Tổng** gộp số đếm (Σ tử số / Σ mẫu số) trên các bài có khối số liệu đó,
  không phải trung bình các tỉ lệ. `—` nghĩa là bước đó chưa chạy cho bài này (không phải 0).
- **Kill rate** = số lời giải sai bị bộ test diệt / mẫu số. W = lời giải sai của nguồn (CodeContests, biên dịch được) và `wrong/*` do Claude viết (trừ `slow`). Mẫu số = W chạy được trừ các lời giải
  "có thể tương đương": còn sống sau bộ test, giống `brute` ở mọi input nhỏ, giống `ref_a` ở mọi input lớn, qua mọi test và mọi ca gốc đã chuyển, không thiếu bằng chứng nào. "Bị diệt" = có một test mà
  kết quả không `ok` (quá hạn, lỗi chạy, quá bộ nhớ, sai kiểu) hoặc `ok` nhưng sai theo checker của bài.
- **Kill rate vòng 0** = chỉ bộ test ban đầu (ví dụ của đề + generator), trước mọi test có mục tiêu. **Kill rate cuối** = sau tối đa 3 vòng thêm test có mục tiêu (input phân biệt lời giải còn sống với
  `brute` / `ref_a` / ca gốc). Đây là số lạc quan (xem caveat); so sánh với baseline nên dùng vòng 0.
- **Baseline gốc (public+private)** = cùng W, cùng loại trừ "tương đương", cùng mẫu số, nhưng chỉ chạy test gốc của nguồn (đã chuyển thành lời gọi hàm), mỗi ca gốc một lời gọi. **Baseline gốc+generated**
  thêm các test `generated` hợp lệ của nguồn.
- **Loại nhầm (false rejection) của mình** = lời giải đúng của nguồn bị bộ test của mình loại / số lời giải đã xét (trừ `slow_only`: chỉ quá hạn ở nhóm `large`, và các `step6_exclusions` đã được người
  duyệt, kèm lý do). **Baseline** = lời giải đúng của nguồn bị chính test gốc loại ở bước 1 (mọi lý do) / cả kho lời giải đúng trước khi lọc. `truly_wrong` là NHÃN cho lời giải bị loại nhầm mà có bằng
  chứng thật sự sai (khớp `brute` hoặc đa số kho trên test đó); nó không đổi việc lời giải vẫn tính là loại nhầm.
- **Giới hạn thời gian (TL)** = max(1000, ceil(3 × ref)) ms, `ref` = trung vị 3 lần đo của `ref_a` trên từng test nhóm `large` (và input stress lớn), lấy max; python và javascript riêng; đo trên máy kiểm định.
  Không bao giờ kẹp ở 20 000 ms: vượt thì bài (hoặc ngôn ngữ) bị loại. Gói kho phải chạy `calibrate` trên máy chấm thật để đặt lại.
- **Số test** theo nhóm sample / basic / edge / large, và số test có mục tiêu (nằm trong edge / large, sinh thêm cho lời giải còn sống).
- **Sức chứa của judge** = bộ test ĐẦY ĐỦ (mọi nhóm, kể cả test có mục tiêu) gửi được trong MỘT `/run` của BE: <= 300 test, thân request <= 12 MiB và <= 3 triệu giá trị JSON, Σ giá trị JSON của `expected`
  <= 3 triệu. Thân đo bằng `json.dumps` mặc định (ensure_ascii, dấu phân cách mặc định) như BE Python gửi. **Chấm xấu nhất** của một lần thi = Σ over mọi test (`time_limit_ms` + 100 ms) cho từng ngôn ngữ còn mở:
  lời giải chậm hết giờ ở MỌI test; phải <= 90 000 ms vì Inspector chỉ chờ 2' sau `closed_at` (hợp đồng 8.1). Vượt thì bài hỏng ("chấm xấu nhất vượt 90 s (Inspector chờ 2')").

## Giới hạn / caveat

1. **Tính độc lập yếu.** `ref_a`, `brute`, generator, lời giải sai và lời giải đúng bổ sung đều do cùng một họ model viết (các subagent ngữ cảnh sạch, nhưng vẫn cùng họ model, dễ cùng kiểu sai)
   nên "`ref_a` ≡ `brute`" không phải bằng chứng độc lập hoàn toàn (spec mục 12c.2). Chỉ lời giải và test gốc của nguồn do người viết là độc lập thật.
2. **Lời giải sai của nguồn chủ yếu là C++.** Lỗi tràn số (`int` 32 bit) của C++ không đại diện cho ứng viên Python (số nguyên Python không tràn), nên kill rate trên các lỗi này không nói gì về Python.
   `wrong/*` do Claude viết bù một phần.
3. **Lời giải "có thể tương đương" chờ người duyệt.** Đó là "chưa có input nào phân biệt được", không phải chứng minh. Các lời giải này bị loại khỏi mẫu số: nếu người duyệt thấy chúng thật sự sai thì kill rate
   đang bị thổi phồng. Số `unverified` cũng chờ người duyệt.
4. **Thời gian đo trên một máy** (máy kiểm định); TL ở đây chỉ để so sánh và để BE có giá trị ban đầu. Máy chấm thật phải chạy `calibrate`.
5. **Baseline chạy từng ca gốc riêng (t = 1).** Test gốc nhiều ca (t > 1 trong một file) được tách thành các lời gọi hàm độc lập, nên lỗi chỉ lộ khi nhiều ca chạy nối tiếp (trạng thái dính giữa các ca)
   biến mất ở cả hai phía (baseline và bộ test của mình).
6. **Kill rate cuối là số lạc quan.** Test có mục tiêu được xây từ chính các lời giải sai trong W (input diệt được chính chúng), nên không phải ước lượng trên lời giải sai mới; so sánh với baseline nên
   dựa trên vòng 0.
7. **`truly_wrong` là nhãn yếu.** Nó chỉ là bằng chứng gợi ý cho người duyệt (khớp `brute` hoặc đa số kho), không loại ai khỏi tỉ lệ loại nhầm; chỉ `step6_exclusions` (duyệt tay, có lý do) mới loại.
8. **Mẫu nhỏ.** Mỗi bài chỉ có một W nhỏ; tỉ lệ từng bài rất thô, dòng Tổng gộp đáng tin hơn.
9. **Tỉ lệ loại nhầm của mình đo trên lời giải đã qua test gốc (survivorship).** Bước 1 đã loại các lời giải đúng của nguồn trượt test public / private gốc TRƯỚC khi bước 6 đo tỉ lệ loại nhầm của bộ test của mình;
   còn baseline chính là tỉ lệ bị loại ở bước 1 (trên cả kho). Hai con số khác tập và khác mẫu số: "của mình" là xác suất một lời giải ĐÃ qua test gốc mà vẫn bị bộ test của mình loại, "baseline" là xác suất bị test gốc
   loại. Vì vậy "của mình so với baseline" không so ngang hàng (like-for-like); dùng cả hai như hai con số riêng, không như hai cách đo cùng một đại lượng.
10. **`calibrate` đo tập hẹp hơn lúc kiểm định.** `verify` đo `ref_a` trên nhóm `large` CỘNG mọi input `stress_large` (siêu tập, vì test có mục tiêu sinh từ stress lớn vào nhóm `large`); `calibrate` chỉ có nhóm `large` cuối cùng
    trong gói (input stress không nằm trong gói). Trên cùng một máy giới hạn đã calibrate ≤ giới hạn đã kiểm định: chênh lệch đến từ tập đo, không từ máy. Giới hạn của gói là cận trên cho máy kiểm định.
