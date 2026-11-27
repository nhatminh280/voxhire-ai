# Báo cáo kiểm định kho đề

Sinh bởi `bank/cli.py report` từ `report.json` của từng bài (không sửa tay). Chỉ có số đếm và mã bài / mã lời giải / mã test; không có code hay dữ liệu test.

- Số bài: 30 (pass 30, fail 0, báo cáo cũ 0, chưa kiểm định 0); đã duyệt 0.
- Judge: 1.0.0 (build 81178b69d6ed6547). Lần kiểm định mới nhất: 2026-11-17T11:28:48Z.

## Tổng quan từng bài

| Mã | Cấp / độ khó | Chủ đề | Test sample/basic/edge/large | Test có mục tiêu | TL python / js (ms) | Ngôn ngữ | Trạng thái | Lý do (khi fail) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| p-0001 | junior / easy | hash-table | 4/9/17/4 | 0 | 1000 / 1000 | python, javascript | pass | — |
| p-0002 | mid / medium | greedy, sorting-binary-search | 3/9/15/5 | 0 | 1000 / 1000 | python, javascript | pass | — |
| p-0003 | senior / hard | dynamic-programming | 3/9/14/4 | 0 | 1000 / 1000 | python, javascript | pass | — |
| p-0004 | junior / easy | hash-table, greedy, array-string | 4/9/16/5 | 0 | 1000 / 1000 | python, javascript | pass | — |
| p-0005 | mid / medium | array-string | 4/10/18/5 | 0 | 1000 / 1000 | python, javascript | pass | — |
| p-0006 | senior / hard | stack-queue, array-string | 4/9/20/6 | 0 | 1000 / 1000 | python, javascript | pass | — |
| p-0007 | junior / easy | hash-table, array-string | 4/9/15/5 | 0 | 1000 / 1000 | python, javascript | pass | — |
| p-0008 | mid / medium | dynamic-programming, array-string | 3/8/14/4 | 0 | 1000 / 1000 | python, javascript | pass | — |
| p-0009 | senior / hard | greedy, stack-queue | 3/9/15/5 | 0 | 1000 / 1000 | python, javascript | pass | — |
| p-0010 | junior / easy | graph-bfs-dfs, array-string | 3/9/17/5 | 0 | 1000 / 1000 | python, javascript | pass | — |
| p-0011 | mid / medium | greedy, sorting-binary-search | 3/9/16/5 | 0 | 1000 / 1000 | python, javascript | pass | — |
| p-0012 | senior / hard | greedy, stack-queue | 3/9/14/4 | 0 | 1188 / 1000 | python, javascript | pass | — |
| p-0013 | junior / easy | sorting-binary-search | 4/9/17/5 | 0 | 1000 / — | python (bỏ javascript: test edge/002 has an integer beyond ±(2^53 − 1) in its inputs: JavaScript cannot represent it (the judge answers 422 unsafe_integer)) | pass | — |
| p-0014 | mid / medium | greedy, sorting-binary-search | 4/11/18/6 | 0 | 1000 / 1000 | python, javascript | pass | — |
| p-0015 | senior / hard | graph-bfs-dfs | 3/9/14/5 | 0 | 1323 / 1000 | python, javascript | pass | — |
| p-0016 | junior / easy | two-pointers-sliding-window, array-string | 4/9/17/6 | 0 | 1000 / 1000 | python, javascript | pass | — |
| p-0017 | mid / medium | graph-bfs-dfs, hash-table | 2/9/14/6 | 0 | 1000 / 1000 | python, javascript | pass | — |
| p-0018 | senior / hard | graph-bfs-dfs | 3/9/16/5 | 0 | 1173 / 1000 | python, javascript | pass | — |
| p-0019 | junior / easy | sorting-binary-search, hash-table, greedy | 3/10/19/6 | 0 | 1000 / 1000 | python, javascript | pass | — |
| p-0020 | mid / medium | two-pointers-sliding-window, greedy, array-string | 3/10/18/5 | 0 | 1000 / 1000 | python, javascript | pass | — |
| p-0021 | senior / hard | sorting-binary-search, greedy | 3/8/16/7 | 0 | 1000 / 1000 | python, javascript | pass | — |
| p-0022 | junior / easy | array-string, greedy | 3/8/15/6 | 0 | 1000 / 1000 | python, javascript | pass | — |
| p-0023 | mid / medium | array-string, greedy | 3/9/19/7 | 0 | 1000 / 1000 | python, javascript | pass | — |
| p-0024 | senior / hard | sorting-binary-search, two-pointers-sliding-window | 2/10/15/4 | 0 | 1431 / 1000 | python, javascript | pass | — |
| p-0025 | junior / easy | greedy, array-string | 3/8/16/6 | 0 | 1000 / 1000 | python, javascript | pass | — |
| p-0026 | mid / medium | dynamic-programming, array-string | 3/10/16/5 | 0 | 1671 / 1000 | python, javascript | pass | — |
| p-0027 | senior / hard | hash-table, array-string | 3/9/16/6 | 0 | 1000 / 1000 | python, javascript | pass | — |
| p-0028 | junior / easy | sorting-binary-search, array-string | 4/10/16/6 | 0 | 1000 / 1000 | python, javascript | pass | — |
| p-0029 | mid / medium | greedy, sorting-binary-search | 3/8/19/6 | 0 | 1000 / 1000 | python, javascript | pass | — |
| p-0030 | senior / hard | hash-table, array-string | 3/9/14/4 | 0 | 1000 / 1000 | python, javascript | pass | — |
| **Tổng** | — | — | 97/273/486/158 | 0 | — | — | pass 30, fail 0, báo cáo cũ 0 | — |

## Kill rate (lời giải sai)

| Mã | W chạy được | Kill rate vòng 0 (trước test có mục tiêu) | Baseline gốc (public+private) | Baseline gốc+generated | Kill rate cuối (lạc quan) | Tương đương (có thể) | Unverified | Vòng (test có mục tiêu) | original_killers_unresolved |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| p-0001 | — | — | — | — | — | — | — | — | — |
| p-0002 | — | — | — | — | — | — | — | — | — |
| p-0003 | — | — | — | — | — | — | — | — | — |
| p-0004 | — | — | — | — | — | — | — | — | — |
| p-0005 | — | — | — | — | — | — | — | — | — |
| p-0006 | — | — | — | — | — | — | — | — | — |
| p-0007 | — | — | — | — | — | — | — | — | — |
| p-0008 | — | — | — | — | — | — | — | — | — |
| p-0009 | — | — | — | — | — | — | — | — | — |
| p-0010 | — | — | — | — | — | — | — | — | — |
| p-0011 | — | — | — | — | — | — | — | — | — |
| p-0012 | — | — | — | — | — | — | — | — | — |
| p-0013 | — | — | — | — | — | — | — | — | — |
| p-0014 | — | — | — | — | — | — | — | — | — |
| p-0015 | — | — | — | — | — | — | — | — | — |
| p-0016 | — | — | — | — | — | — | — | — | — |
| p-0017 | — | — | — | — | — | — | — | — | — |
| p-0018 | — | — | — | — | — | — | — | — | — |
| p-0019 | — | — | — | — | — | — | — | — | — |
| p-0020 | — | — | — | — | — | — | — | — | — |
| p-0021 | — | — | — | — | — | — | — | — | — |
| p-0022 | — | — | — | — | — | — | — | — | — |
| p-0023 | — | — | — | — | — | — | — | — | — |
| p-0024 | — | — | — | — | — | — | — | — | — |
| p-0025 | — | — | — | — | — | — | — | — | — |
| p-0026 | — | — | — | — | — | — | — | — | — |
| p-0027 | — | — | — | — | — | — | — | — | — |
| p-0028 | — | — | — | — | — | — | — | — | — |
| p-0029 | — | — | — | — | — | — | — | — | — |
| p-0030 | — | — | — | — | — | — | — | — | — |
| **Tổng** | — | — | — | — | — | — | — | — | — |

Không đo kill rate (bước 5 rút gọn `--no-kill`: chỉ kiểm lời giải chậm bị loại ở large; người dùng chọn cách B, 17/11/2026): p-0001, p-0002, p-0003, p-0004, p-0005, p-0006, p-0007, p-0008, p-0009, p-0010, p-0011, p-0012, p-0013, p-0014, p-0015, p-0016, p-0017, p-0018, p-0019, p-0020, p-0021, p-0022, p-0023, p-0024, p-0025, p-0026, p-0027, p-0028, p-0029, p-0030.

## Loại nhầm lời giải đúng (false rejection)

| Mã | Loại nhầm của mình | Loại nhầm baseline (test gốc, bước 1) | slow_only | truly_wrong (nhãn) | step6_exclusions |
| --- | --- | --- | --- | --- | --- |
| p-0001 | 0.0% (0/34) | 0.0% (0/40) | 0 | 0 | 6 |
| p-0002 | 0.0% (0/36) | 10.0% (4/40) | 0 | 0 | 0 |
| p-0003 | 0.0% (0/36) | 10.0% (4/40) | 0 | 0 | 0 |
| p-0004 | 0.0% (0/38) | 5.0% (2/40) | 0 | 0 | 0 |
| p-0005 | 0.0% (0/36) | 5.0% (2/40) | 1 | 0 | 1 |
| p-0006 | 0.0% (0/38) | 5.0% (2/40) | 0 | 0 | 0 |
| p-0007 | 0.0% (0/40) | 0.0% (0/40) | 0 | 0 | 0 |
| p-0008 | 0.0% (0/40) | 0.0% (0/40) | 0 | 0 | 0 |
| p-0009 | 0.0% (0/38) | 5.0% (2/40) | 0 | 0 | 0 |
| p-0010 | 0.0% (0/38) | 5.0% (2/40) | 0 | 0 | 0 |
| p-0011 | 0.0% (0/39) | 2.5% (1/40) | 0 | 0 | 0 |
| p-0012 | 0.0% (0/40) | 0.0% (0/40) | 0 | 0 | 0 |
| p-0013 | 0.0% (0/37) | 7.5% (3/40) | 0 | 0 | 0 |
| p-0014 | 0.0% (0/40) | 0.0% (0/40) | 0 | 0 | 0 |
| p-0015 | 0.0% (0/39) | 0.0% (0/40) | 0 | 0 | 1 |
| p-0016 | 0.0% (0/40) | 0.0% (0/40) | 0 | 0 | 0 |
| p-0017 | 0.0% (0/39) | 2.5% (1/40) | 0 | 0 | 0 |
| p-0018 | 0.0% (0/37) | 2.5% (1/40) | 2 | 0 | 0 |
| p-0019 | 0.0% (0/39) | 2.5% (1/40) | 0 | 0 | 0 |
| p-0020 | 0.0% (0/40) | 0.0% (0/40) | 0 | 0 | 0 |
| p-0021 | 0.0% (0/40) | 0.0% (0/40) | 0 | 0 | 0 |
| p-0022 | 0.0% (0/38) | 2.5% (1/40) | 0 | 0 | 1 |
| p-0023 | 0.0% (0/39) | 0.0% (0/40) | 0 | 0 | 1 |
| p-0024 | 0.0% (0/38) | 5.0% (2/40) | 0 | 0 | 0 |
| p-0025 | 0.0% (0/39) | 2.5% (1/40) | 0 | 0 | 0 |
| p-0026 | 0.0% (0/38) | 5.0% (2/40) | 0 | 0 | 0 |
| p-0027 | 0.0% (0/39) | 2.5% (1/40) | 0 | 0 | 0 |
| p-0028 | 0.0% (0/40) | 0.0% (0/40) | 0 | 0 | 0 |
| p-0029 | 0.0% (0/40) | 0.0% (0/40) | 0 | 0 | 0 |
| p-0030 | 0.0% (0/36) | 7.5% (3/40) | 1 | 0 | 0 |
| **Tổng** | 0.0% (0/1151) | 2.9% (35/1200) | 4 | 0 | 10 |

## Sức chứa của judge và chấm xấu nhất (bộ thi đầy đủ)

| Mã | Số test | Thân request (MiB, json.dumps mặc định) | Số giá trị JSON của thân | Số giá trị JSON của expected | Chấm xấu nhất python (ms) | Chấm xấu nhất javascript (ms) |
| --- | --- | --- | --- | --- | --- | --- |
| p-0001 | 34 | 9.27 | 1022611 | 0 | 37400 | 37400 |
| p-0002 | 32 | 6.28 | 1003645 | 0 | 35200 | 35200 |
| p-0003 | 30 | 7.25 | 2009930 | 0 | 33000 | 33000 |
| p-0004 | 34 | 0.07 | 222 | 0 | 37400 | 37400 |
| p-0005 | 37 | 0.07 | 280 | 0 | 40700 | 40700 |
| p-0006 | 39 | 0.12 | 7696 | 0 | 42900 | 42900 |
| p-0007 | 33 | 0.07 | 252 | 0 | 36300 | 36300 |
| p-0008 | 29 | 4.46 | 808534 | 0 | 31900 | 31900 |
| p-0009 | 32 | 10.35 | 1445382 | 722601 | 35200 | 35200 |
| p-0010 | 34 | 0.07 | 259 | 0 | 37400 | 37400 |
| p-0011 | 33 | 5.85 | 754766 | 0 | 36300 | 36300 |
| p-0012 | 30 | 7.38 | 897634 | 0 | 38640 | 33000 |
| p-0013 | 35 | 0.08 | 1720 | 0 | 38500 | — |
| p-0014 | 39 | 8.85 | 982962 | 0 | 42900 | 42900 |
| p-0015 | 31 | 10.83 | 2036635 | 0 | 44113 | 34100 |
| p-0016 | 36 | 0.64 | 234 | 0 | 39600 | 39600 |
| p-0017 | 31 | 11.37 | 2349684 | 204895 | 34100 | 34100 |
| p-0018 | 33 | 6.07 | 14650 | 7216 | 42009 | 36300 |
| p-0019 | 38 | 6.03 | 604792 | 0 | 41800 | 41800 |
| p-0020 | 36 | 1.09 | 273 | 0 | 39600 | 39600 |
| p-0021 | 34 | 7.42 | 791355 | 0 | 37400 | 37400 |
| p-0022 | 32 | 9.70 | 1294603 | 0 | 35200 | 35200 |
| p-0023 | 38 | 0.07 | 510 | 0 | 41800 | 41800 |
| p-0024 | 31 | 10.83 | 1809401 | 0 | 47461 | 34100 |
| p-0025 | 33 | 0.17 | 12732 | 6257 | 36300 | 36300 |
| p-0026 | 34 | 8.50 | 1270094 | 317458 | 60214 | 37400 |
| p-0027 | 34 | 10.70 | 2000255 | 0 | 37400 | 37400 |
| p-0028 | 36 | 0.07 | 234 | 0 | 39600 | 39600 |
| p-0029 | 36 | 8.93 | 977522 | 0 | 39600 | 39600 |
| p-0030 | 30 | 10.31 | 2793137 | 318514 | 33000 | 33000 |
| **Lớn nhất** | 39 | 11.37 | 2793137 | 722601 | 60214 | 42900 |
Trần chấm xấu nhất của một lần thi: 90 000 ms (Inspector chờ 2' sau closed_at  hợp đồng 8.1); bộ test vượt trần thì bài hỏng.


## Mục chờ người duyệt (mã lời giải)

Không có mục nào chờ duyệt.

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
