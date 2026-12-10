# Kết quả cải thiện metric phát hiện gian lận trên OEP (cách 1 + cách 2)

Ngày 04/12/2026. Theo file bàn giao `ban-giao-cai-thien-2026-12-04.md`. **Chỉ đo và đề xuất.** Chưa đổi ngưỡng hay chính sách "tính / chỉ liệt kê" trong `proctor.js`, `VideoRules` hay backend.

Số kiểm chéo là số đo trên **người mà ngưỡng chưa từng thấy** (4 nhóm chia theo người, phân tầng diễn viên và sinh viên thật). Mọi con số trong file này do code sinh ra từ các file JSON trong `runs/`.

## Tóm tắt (đọc phần này là đủ)

| Câu hỏi | Trả lời |
|---|---|
| **Cách 1.** Chỉnh lại ngưỡng bằng kiểm chéo có làm F1 của cả hệ thống tốt hơn không? | **Không.** Ngoài mẫu, F1 chỉ bằng hoặc thấp hơn mốc hiện tại (0,632). Tốt nhất là giới hạn báo nhầm ≤ 6: F1 0,633 (chênh +0,001, khoảng tin cậy 95% [−0,055; 0,056], tức không khác mốc). |
| Nhưng có đổi được thứ gì không? | **Có một đổi-chác:** báo nhầm giảm từ 8,64 xuống 5,39 mỗi 10 phút (giảm 3,2, khoảng tin cậy [−5,7; −1,0]), đổi lại recall giảm 7,8 điểm (0,722 → 0,644, khoảng tin cậy [−15,8; −1,3]). Recall loại 2 giảm 67% → 54%, loại 5 giảm 80% → 47%. Cái này không phải "cải thiện", chỉ là chọn điểm khác trên đường cong. |
| Bộ nào nên chỉnh, bộ nào không? | Chỉnh từng bộ riêng cũng **không** vượt cấu hình hiện tại của `browser_faces`, `server_gaze`, `server_faces`, `server_phone`. `browser_faces` (≥ 2 mặt) bị kiểm chéo tắt ở 3 trong 4 nhóm khi giới hạn là 6. Chỉ `browser_gaze` có ứng viên tốt hơn một chút: 15°/26°, 2 s, mắt 0,25 (được chọn ở 3/4 nhóm và ở bản chọn cuối). |
| **Cách 2.** Âm thanh có giúp không? | **Có, nhưng bằng chứng mỏng.** Chỉ **5 trong 24 người có file `.wav`** (8-bit, 8 kHz, rất nhỏ). Riêng âm thanh: precision 1,00 và **0 báo nhầm**, recall 0,30 (khuếch đại) hoặc 0,16 (không khuếch đại). Thêm vào hệ thống (5 người): F1 0,651 → 0,732 (ngưỡng sản phẩm) hoặc 0,780 (ngưỡng chọn bỏ-một-người), báo nhầm không đổi (4,56). |
| Giới hạn lớn của cách 2 | Gần như toàn bộ phần tăng đến từ **một người** (subject 10, loại 2 nói chuyện). Subject 1, 2, 3, 11 gần như im lặng trong `.wav`. Chưa thử giọng người khác (xem mục 2.6). |

**Đề nghị cho bạn quyết:** (1) giữ ngưỡng như hiện tại (không có bằng chứng cải thiện F1); (2) nếu bạn ưu tiên ít báo nhầm hơn là recall, xem cấu hình ở mục 1.6 làm phương án; (3) âm thanh ở OA: xem mục 2.7.

## 1. Cách 1: chỉnh ngưỡng bằng kiểm chéo

### 1.1 Cách làm

- Công cụ mới: `evaluation/proctor_video/improve_cv.py` (kèm test). Dùng lại `cv_tune.Table` (bit set + chance), `cv_tune.make_folds` (4 nhóm theo người, phân tầng, seed cố định), `system_eval` (P/R/F1 theo khoảng và theo frame, bỏ mốc server trùng trình duyệt như backend).
- **Năm bộ cùng chỉnh một lúc**, vì giới hạn báo nhầm tính cho cả hệ thống:

| Bộ | Lưới | Số cấu hình | Làm được trên trình duyệt thật? |
|---|---|---|---|
| browser_gaze | góc đầu ngang {10, 12, 15, 20, 25}° × góc dọc {12, 15, 18, 22, 26}° × thời gian {2, 3, 4, 5} s × kiểm mắt {không, 0,2, 0,25, 0,3, 0,4} | 500 + tắt | Có, mọi tham số |
| browser_faces | điểm ≥ {0,5; 0,6; 0,7} × cao mặt ≥ {0, 5%, 8%} × {1,5; 2; 3; 5} s | 36 + tắt | Có: điểm, kích thước mặt, thời gian. Bản đo dùng BlazeFace của server để mô phỏng, nên không khớp hẳn FaceLandmarker (`numFaces: 3`) thật |
| server_gaze | nền {30, 60, 120} s × mở {3, 4, 5, 8} s × đầu {20°/15°, 28°/22°, 35°/28°} × mắt {0,3; 0,4; 0,5; không} | 144 + tắt | Không (chạy ở server) |
| server_faces | ≥ {2, 3, 5, 8} s × điểm {0,5; 0,6; 0,7} × cao ≥ {5%, 8%, 12%} × {bỏ / không bỏ mặt đứng yên} | 72 + tắt | **Bỏ mặt đứng yên chỉ server làm được** (cần theo dõi mặt qua thời gian). Điểm, kích thước, thời gian thì trình duyệt làm được |
| server_phone | k/n {1/1, 2/2, 2/3, 3/3, 3/4} × điểm ≥ {0,4; 0,5; 0,6; 0,7; 0,8} | 25 + tắt | Không |

- **Tiêu chí:** nhiều "trúng vượt mức ngẫu nhiên" nhất (trúng trừ trung vị trúng sau khi dời vòng ngẫu nhiên, cùng 50 lần dời cho mọi cấu hình), với báo nhầm **của cả hệ thống** ≤ giới hạn. Chạy 8 giới hạn: 3, 4, 5, 6, 7, 8, 8,64, 10 mỗi 10 phút.
- Mỗi nhóm kiểm chéo: chọn trên 3 nhóm còn lại, áp cho nhóm bỏ ra. Gom mốc của 4 nhóm bỏ ra lại rồi tính (đây là số ngoài mẫu). Số cuối báo với 200 lần dời ngẫu nhiên, khoảng tin cậy bootstrap theo người 2.000 lần (lấy lại mẫu người trong từng nhóm diễn viên / sinh viên thật).
- Cache dùng: `~/datasets/oep-cache` (4 frame/giây, điện thoại chạy 1/4 frame). Không trích lại cache dày (2 giờ), vì ở cache hiện có luật điện thoại đã thử hết lưới mà không thắng được hiện tại (xem 1.5).
- Tái hiện mốc: công cụ cho ra đúng mốc của `ket-qua-he-thong-2026-12-04.md` (P 0,562, R 0,722, F1 0,632, báo nhầm 8,64, trúng 407/564).

### 1.2 Đường cong: báo nhầm và recall (kiểm chéo, cả hệ thống)

| Giới hạn đặt | Báo nhầm /10 phút đo được | Precision | Recall | F1 | Trúng | Vượt ngẫu nhiên | Δ F1 so với mốc [khoảng tin cậy 95%] | Δ recall | Δ báo nhầm |
|---|---|---|---|---|---|---|---|---|---|
| **mốc hiện tại** | 8,64 | 0,562 | 0,722 | 0,632 | 407/564 | +94 | – | – | – |
| ≤ 3 | 5,21 | 0,568 | 0,555 | 0,561 | 313/564 | +65 | -0,070 [-0,125; -0,012] | -0,167 [-0,248; -0,084] | -3,427 [-5,227; -1,783] |
| ≤ 4 | 4,53 | 0,615 | 0,566 | 0,589 | 319/564 | +68 | -0,042 [-0,100; 0,016] | -0,156 [-0,236; -0,081] | -4,105 [-6,678; -1,932] |
| ≤ 5 | 5,46 | 0,610 | 0,621 | 0,615 | 350/564 | +85 | -0,017 [-0,068; 0,037] | -0,101 [-0,172; -0,034] | -3,177 [-5,586; -1,005] |
| ≤ 6 | 5,39 | 0,623 | 0,644 | 0,633 | 363/564 | +87 | 0,001 [-0,055; 0,056] | -0,078 [-0,158; -0,013] | -3,249 [-5,745; -0,980] |
| ≤ 7 | 6,35 | 0,586 | 0,644 | 0,613 | 363/564 | +84 | -0,018 [-0,074; 0,036] | -0,078 [-0,158; -0,013] | -2,285 [-4,402; -0,305] |
| ≤ 8 | 8,10 | 0,536 | 0,638 | 0,583 | 360/564 | +73 | -0,049 [-0,113; 0,013] | -0,083 [-0,163; -0,014] | -0,535 [-2,768; 1,752] |
| ≤ 8,64 | 8,10 | 0,536 | 0,638 | 0,583 | 360/564 | +73 | -0,049 [-0,113; 0,013] | -0,083 [-0,163; -0,014] | -0,535 [-2,768; 1,752] |
| ≤ 10 | 8,10 | 0,536 | 0,638 | 0,583 | 360/564 | +73 | -0,049 [-0,113; 0,013] | -0,083 [-0,163; -0,014] | -0,535 [-2,768; 1,752] |

Cách đọc:
- "Giới hạn đặt" là giới hạn dùng để **chọn** ngưỡng trên 3 nhóm luyện. "Báo nhầm đo được" là số thật trên nhóm bỏ ra. Hai số không bằng nhau (ví dụ đặt ≤ 3, đo được 5,21): ngưỡng chọn trên một nhóm người không giữ nguyên mức báo nhầm trên người khác.
- Từ giới hạn ≥ 8 trở lên cho ra cùng một kết quả: khi giới hạn không còn chặt, cấu hình nhiều "vượt ngẫu nhiên" nhất không đổi, và nó có recall thấp hơn mốc. Mốc hiện tại cao hơn (+94 so với +65 đến +87) một phần vì **mốc đã được chọn một phần trên chính 24 người** này (`browser_gaze` chọn bằng kiểm chéo trên 24 người; `multi_face_min_s` = 5 s cũng vậy), còn các dòng ≤ N là số ngoài mẫu. Số kiểm chéo riêng của `browser_gaze` trong bàn giao (F1 0,605) so với trong mẫu (0,628) cho thấy độ lệch khoảng 0,02 F1 cho một bộ.
- Kết luận khoảng tin cậy: Δ F1 có khoảng tin cậy chứa 0 ở mọi giới hạn từ 4 trở lên. Chỉ giới hạn 3 là thấp hơn rõ rệt. Δ recall luôn âm rõ (khoảng tin cậy không chứa 0). Δ báo nhầm âm rõ từ giới hạn 3 đến 7, không rõ từ 8.

### 1.3 Từng bộ: trước và sau (kiểm chéo)

| Bộ phát hiện | Bản | Precision | Recall | F1 | Báo nhầm /10 phút | Số mốc |
|---|---|---|---|---|---|---|
| browser_gaze | mốc hiện tại | 0,655 | 0,603 | 0,628 | 3,86 | 313 |
| browser_gaze | giới hạn 5 | 0,630 | 0,615 | 0,623 | 4,86 | 368 |
| browser_gaze | giới hạn 6 | 0,642 | 0,642 | 0,642 | 4,75 | 371 |
| browser_gaze | giới hạn 8,64 | 0,631 | 0,599 | 0,615 | 4,61 | 350 |
| browser_faces | mốc hiện tại | 0,480 | 0,266 | 0,342 | 3,32 | 179 |
| browser_faces | giới hạn 5 | 0,000 | 0,000 | – | 0,14 | 4 |
| browser_faces | giới hạn 6 | 0,000 | 0,000 | – | 0,14 | 4 |
| browser_faces | giới hạn 8,64 | 0,333 | 0,009 | 0,017 | 0,14 | 6 |
| server_gaze | mốc hiện tại | 0,500 | 0,016 | 0,031 | 0,29 | 16 |
| server_gaze | giới hạn 5 | 0,294 | 0,011 | 0,021 | 0,43 | 17 |
| server_gaze | giới hạn 6 | 0,667 | 0,004 | 0,007 | 0,04 | 3 |
| server_gaze | giới hạn 8,64 | 0,571 | 0,007 | 0,014 | 0,11 | 7 |
| server_faces | mốc hiện tại | 0,595 | 0,053 | 0,098 | 0,54 | 37 |
| server_faces | giới hạn 5 | 0,250 | 0,009 | 0,017 | 0,21 | 8 |
| server_faces | giới hạn 6 | 0,182 | 0,009 | 0,017 | 0,32 | 11 |
| server_faces | giới hạn 8,64 | 0,317 | 0,051 | 0,088 | 2,00 | 82 |
| server_phone | mốc hiện tại | 0,322 | 0,046 | 0,081 | 1,43 | 59 |
| server_phone | giới hạn 5 | 0,400 | 0,007 | 0,014 | 0,21 | 10 |
| server_phone | giới hạn 6 | 0,529 | 0,012 | 0,024 | 0,29 | 17 |
| server_phone | giới hạn 8,64 | 0,291 | 0,035 | 0,063 | 1,39 | 55 |
| **system** | mốc hiện tại | 0,562 | 0,722 | 0,632 | 8,64 | 552 |
| **system** | giới hạn 5 | 0,610 | 0,621 | 0,615 | 5,46 | 392 |
| **system** | giới hạn 6 | 0,623 | 0,644 | 0,633 | 5,39 | 400 |
| **system** | giới hạn 8,64 | 0,536 | 0,638 | 0,583 | 8,10 | 489 |

(Số của từng bộ là sau khi mỗi nhóm dùng cấu hình chọn cho cả hệ thống. `server_faces` ở giới hạn 8,64 có 82 mốc vì cấu hình chọn là "≥ 5 s, điểm ≥ 0,7" nhẹ tay hơn.)

### 1.4 Recall theo loại và metric theo frame

Tên các loại gian lận (1, 2, 3, 5, 6) vẫn **chưa biết**, README của OEP không ghi. Không đoán.

| Bản | loại 1 | loại 2 | loại 3 | loại 5 | loại 6 |
|---|---|---|---|---|---|
| mốc hiện tại | 172/192 (90%) | 191/285 (67%) | 15/52 (29%) | 12/15 (80%) | 17/20 (85%) |
| giới hạn 5 | 164/192 (85%) | 147/285 (52%) | 15/52 (29%) | 7/15 (47%) | 17/20 (85%) |
| giới hạn 6 | 167/192 (87%) | 155/285 (54%) | 16/52 (31%) | 7/15 (47%) | 18/20 (90%) |
| giới hạn 8,64 | 164/192 (85%) | 155/285 (54%) | 16/52 (31%) | 7/15 (47%) | 18/20 (90%) |

Theo frame (mỗi frame lấy mẫu là "cờ" nếu có mốc tính phủ nó, "gian lận" nếu nằm trong khoảng nhãn):

| Bản | Frame P | Frame R | Frame F1 | Độ chính xác |
|---|---|---|---|---|
| mốc hiện tại | 0,279 | 0,489 | 0,356 | 0,517 |
| giới hạn 5 | 0,337 | 0,436 | 0,380 | 0,613 |
| giới hạn 6 | 0,338 | 0,455 | 0,388 | 0,610 |
| giới hạn 8,64 | 0,315 | 0,454 | 0,372 | 0,582 |

Theo frame, các cấu hình kiểm chéo có F1 cao hơn mốc (0,372 đến 0,388 so với 0,356) vì ít báo nhầm hơn nhiều (precision frame 0,279 → 0,338). Theo khoảng, F1 không khác.

Theo nhóm người (giới hạn 6):

| Nhóm | Bản | Precision | Recall | F1 | Báo nhầm /10 phút |
|---|---|---|---|---|---|
| diễn viên | mốc hiện tại | 0,580 | 0,728 | 0,645 | 8,30 |
| diễn viên | giới hạn 6 | 0,625 | 0,605 | 0,615 | 5,20 |
| sinh viên thật | mốc hiện tại | 0,536 | 0,715 | 0,613 | 9,10 |
| sinh viên thật | giới hạn 6 | 0,619 | 0,688 | 0,652 | 5,64 |

Sinh viên thật được lợi (F1 0,613 → 0,652, báo nhầm 9,10 → 5,64), diễn viên thì kém đi (0,645 → 0,615). Chỉ 9 sinh viên thật nên đây là gợi ý, chưa phải kết luận.

### 1.5 Chỉnh từng bộ riêng (kiểm chéo, giới hạn báo nhầm của riêng bộ đó)

| Bộ | Giới hạn báo nhầm của riêng bộ | Hiện tại: P / R / F1 / báo nhầm | Kiểm chéo: P / R / F1 / báo nhầm | Cấu hình chọn ở 4 nhóm |
|---|---|---|---|---|
| bf | 1,00 | 0,480 / 0,266 / 0,342 / 3,32 | 0,444 / 0,037 / 0,069 / 0,54 | điểm ≥ 0.7, cao ≥ 0, 2 s; điểm ≥ 0.7, cao ≥ 0, 5 s; điểm ≥ 0.7, cao ≥ 0, 2 s; điểm ≥ 0.7, cao ≥ 0, 5 s |
| bf | 2,00 | 0,480 / 0,266 / 0,342 / 3,32 | 0,380 / 0,128 / 0,191 / 1,75 | điểm ≥ 0.5, cao ≥ 0, 3 s; điểm ≥ 0.6, cao ≥ 0, 1.5 s; điểm ≥ 0.7, cao ≥ 0, 2 s; điểm ≥ 0.7, cao ≥ 0, 5 s |
| bf | 3,32 | 0,480 / 0,266 / 0,342 / 3,32 | 0,440 / 0,222 / 0,295 / 3,32 | điểm ≥ 0.5, cao ≥ 0, 2 s; điểm ≥ 0.6, cao ≥ 0, 1.5 s; điểm ≥ 0.7, cao ≥ 0, 2 s; điểm ≥ 0.5, cao ≥ 0, 2 s |
| bf | 5,00 | 0,480 / 0,266 / 0,342 / 3,32 | 0,481 / 0,273 / 0,348 / 3,50 | điểm ≥ 0.5, cao ≥ 0, 2 s; điểm ≥ 0.5, cao ≥ 0, 1.5 s; điểm ≥ 0.5, cao ≥ 0, 1.5 s; điểm ≥ 0.5, cao ≥ 0, 1.5 s |
| sg | 0,29 | 0,500 / 0,016 / 0,031 / 0,29 | 0,361 / 0,025 / 0,046 / 0,82 | nền 120 s, mở 3 s, đầu 28°/22°, mắt không; nền 60 s, mở 5 s, đầu 28°/22°, mắt 0.5; nền 120 s, mở 8 s, đầu 35°/28°, mắt 0.5; nền 60 s, mở 4 s, đầu 28°/22°, mắt 0.4 |
| sg | 1,00 | 0,500 / 0,016 / 0,031 / 0,29 | 0,358 / 0,041 / 0,073 / 1,21 | nền 120 s, mở 4 s, đầu 20°/15°, mắt 0.4; nền 60 s, mở 4 s, đầu 20°/15°, mắt 0.4; nền 120 s, mở 5 s, đầu 35°/28°, mắt 0.4; nền 60 s, mở 4 s, đầu 28°/22°, mắt 0.4 |
| sg | 2,00 | 0,500 / 0,016 / 0,031 / 0,29 | 0,352 / 0,055 / 0,095 / 1,64 | nền 120 s, mở 3 s, đầu 20°/15°, mắt 0.4; nền 120 s, mở 3 s, đầu 28°/22°, mắt 0.4; nền 120 s, mở 3 s, đầu 28°/22°, mắt 0.4; nền 60 s, mở 4 s, đầu 28°/22°, mắt 0.4 |
| sf | 0,54 | 0,595 / 0,053 / 0,098 / 0,54 | 0,417 / 0,021 / 0,040 / 0,25 | ≥ 2 s, điểm ≥ 0.7, cao ≥ 0.05, bỏ mặt đứng yên; ≥ 8 s, điểm ≥ 0.6, cao ≥ 0.05, bỏ mặt đứng yên; ≥ 5 s, điểm ≥ 0.7, cao ≥ 0.05, bỏ mặt đứng yên; ≥ 8 s, điểm ≥ 0.6, cao ≥ 0.05, bỏ mặt đứng yên |
| sf | 1,00 | 0,595 / 0,053 / 0,098 / 0,54 | 0,417 / 0,021 / 0,040 / 0,25 | ≥ 2 s, điểm ≥ 0.7, cao ≥ 0.05, bỏ mặt đứng yên; ≥ 8 s, điểm ≥ 0.6, cao ≥ 0.05, bỏ mặt đứng yên; ≥ 5 s, điểm ≥ 0.7, cao ≥ 0.05, không bỏ mặt đứng yên; ≥ 8 s, điểm ≥ 0.6, cao ≥ 0.05, bỏ mặt đứng yên |
| sf | 2,00 | 0,595 / 0,053 / 0,098 / 0,54 | 0,417 / 0,021 / 0,040 / 0,25 | ≥ 2 s, điểm ≥ 0.7, cao ≥ 0.05, bỏ mặt đứng yên; ≥ 8 s, điểm ≥ 0.6, cao ≥ 0.05, bỏ mặt đứng yên; ≥ 5 s, điểm ≥ 0.7, cao ≥ 0.05, không bỏ mặt đứng yên; ≥ 8 s, điểm ≥ 0.6, cao ≥ 0.05, bỏ mặt đứng yên |
| sp | 0,50 | 0,322 / 0,046 / 0,081 / 1,43 | 0,500 / 0,007 / 0,014 / 0,29 | 2/2 kết quả ≥ 0.7; 2/2 kết quả ≥ 0.7; 2/2 kết quả ≥ 0.7; 2/2 kết quả ≥ 0.8 |
| sp | 1,00 | 0,322 / 0,046 / 0,081 / 1,43 | 0,275 / 0,025 / 0,046 / 1,32 | 3/4 kết quả ≥ 0.6; 3/3 kết quả ≥ 0.5; 2/2 kết quả ≥ 0.7; 1/1 kết quả ≥ 0.7 |
| sp | 1,43 | 0,322 / 0,046 / 0,081 / 1,43 | 0,286 / 0,025 / 0,046 / 1,43 | 1/1 kết quả ≥ 0.7; 3/3 kết quả ≥ 0.5; 2/2 kết quả ≥ 0.7; 1/1 kết quả ≥ 0.7 |
| sp | 2,50 | 0,322 / 0,046 / 0,081 / 1,43 | 0,295 / 0,062 / 0,103 / 2,39 | 3/4 kết quả ≥ 0.5; 2/2 kết quả ≥ 0.5; 3/3 kết quả ≥ 0.5; 3/3 kết quả ≥ 0.5 |

- `browser_faces`: không có ngưỡng nào ngoài mẫu tốt hơn hiện tại. Cho phép báo nhầm 5/10 phút thì được F1 0,348 so với 0,342 (bằng nhau); siết xuống 1 thì recall rơi từ 0,266 xuống 0,037. Điểm ≥ 0,7 giảm báo nhầm nhưng mất gần hết recall.
- `server_gaze`, `server_faces`, `server_phone`: không bộ nào vượt rõ cấu hình hiện tại ở mức báo nhầm tương đương (`server_faces` còn thấp hơn: F1 0,040 so với 0,098). Cho phép báo nhầm nhiều hơn thì F1 riêng của bộ chỉ nhích lên ít (tối đa 0,095 ở `server_gaze`, 0,103 ở `server_phone`) vì recall của mỗi bộ vẫn chỉ 2% đến 6%, nên chỉnh ngưỡng không đổi được gì nhiều. Lưu ý các cấu hình chọn ở 4 nhóm khác nhau nhiều (cột cuối).

### 1.6 Cấu hình chọn trên 24 người (số trong mẫu, không phải ước lượng ngoài mẫu) và độ ổn định

| Bộ | Hiện tại | Chọn trên 24 người, giới hạn 5 | Chọn trên 24 người, giới hạn 6 | Chọn trên 24 người, giới hạn 8,64 |
|---|---|---|---|---|
| browser_gaze | 12°/22°, 4 s, mắt 0.25 | 15°/26°, 2 s, mắt 0.25 | 15°/26°, 2 s, mắt 0.25 | 15°/26°, 2 s, mắt 0.25 |
| browser_faces | điểm ≥ 0.5, cao ≥ 0, 2 s | **tắt** | **tắt** | **tắt** |
| server_gaze | nền 60 s, mở 5 s, đầu 28°/22°, mắt 0.4 | nền 120 s, mở 8 s, đầu 35°/28°, mắt 0.5 | **tắt** | **tắt** |
| server_faces | ≥ 5 s, điểm ≥ 0.6, cao ≥ 0.08, bỏ mặt đứng yên | ≥ 8 s, điểm ≥ 0.7, cao ≥ 0.05, bỏ mặt đứng yên | ≥ 8 s, điểm ≥ 0.6, cao ≥ 0.05, bỏ mặt đứng yên | ≥ 5 s, điểm ≥ 0.7, cao ≥ 0.05, bỏ mặt đứng yên |
| server_phone | 3/3 kết quả ≥ 0.5 | 2/2 kết quả ≥ 0.8 | 2/2 kết quả ≥ 0.7 | 3/4 kết quả ≥ 0.5 |
| *trong mẫu 24 người* | P 0,562 / R 0,722 / F1 0,632 / báo nhầm 8,64 | P 0,629 / R 0,672 / F1 0,650 / báo nhầm 5,25 | P 0,629 / R 0,677 / F1 0,652 / báo nhầm 5,71 | P 0,586 / R 0,693 / F1 0,635 / báo nhầm 7,00 |

Hàng cuối là số **trong mẫu**, nên lạc quan hơn số kiểm chéo ở 1.2 (ví dụ giới hạn 6: F1 trong mẫu 0,652, kiểm chéo 0,633).

Độ ổn định của lựa chọn giữa 4 nhóm (giới hạn 6). Chỗ nào 4 nhóm chọn khác nhau thì ngưỡng đó không có tín hiệu rõ:

| Bộ | Nhóm 0 | Nhóm 1 | Nhóm 2 | Nhóm 3 |
|---|---|---|---|---|
| browser_gaze | 20°/26°, 2 s, mắt 0.25 | 15°/26°, 2 s, mắt 0.25 | 15°/26°, 2 s, mắt 0.25 | 15°/26°, 2 s, mắt 0.25 |
| browser_faces | **tắt** | điểm ≥ 0.7, cao ≥ 0, 5 s | **tắt** | **tắt** |
| server_gaze | nền 60 s, mở 5 s, đầu 28°/22°, mắt 0.4 | nền 60 s, mở 5 s, đầu 28°/22°, mắt 0.5 | nền 120 s, mở 8 s, đầu 35°/28°, mắt 0.5 | nền 30 s, mở 3 s, đầu 28°/22°, mắt không |
| server_faces | ≥ 2 s, điểm ≥ 0.7, cao ≥ 0.05, bỏ mặt đứng yên | ≥ 8 s, điểm ≥ 0.7, cao ≥ 0.05, không bỏ mặt đứng yên | **tắt** | ≥ 8 s, điểm ≥ 0.7, cao ≥ 0.05, bỏ mặt đứng yên |
| server_phone | 3/3 kết quả ≥ 0.5 | 2/2 kết quả ≥ 0.7 | 2/2 kết quả ≥ 0.8 | 2/2 kết quả ≥ 0.8 |

Có hai điểm nhất quán: `browser_gaze` luôn chọn góc rộng hơn và thời gian ngắn hơn (15° hoặc 20° / 26°, 2 s), và `browser_faces` bị tắt ở 3/4 nhóm. Các bộ server thì mỗi nhóm một kiểu, tức dữ liệu không đủ để chọn.

### 1.7 Đề xuất cho sản phẩm (bạn quyết)

| Phương án | Nội dung | Kỳ vọng ngoài mẫu |
|---|---|---|
| **A. Giữ nguyên** | Không đổi gì | F1 0,632, recall 0,722, báo nhầm 8,64 (mốc, hơi lạc quan vì chọn trên 24 người) |
| **B. Ít báo nhầm hơn** | `browser_gaze` 15°/26°, 2 s, mắt 0,25 (làm được trong `proctor.js`). `browser_faces` tắt (liệt kê, không tính). `server_gaze` tắt. `server_faces` ≥ 8 s, điểm ≥ 0,6, cao ≥ 0,05. `server_phone` 2/2 kết quả ≥ 0,7 | F1 0,633, recall 0,644, báo nhầm 5,39, precision 0,623 |

Phương án B là đổi-chác (recall thấp hơn 7,8 điểm để có ít hơn 3,2 báo nhầm mỗi 10 phút), **không phải một cải thiện F1**. Nguyên tắc sản phẩm vẫn giữ: mốc chỉ để cảnh báo, HR duyệt, AI không tự loại ứng viên. Nếu HR chịu được 8,6 báo nhầm mỗi 10 phút để đổi lấy recall cao hơn, phương án A hợp lý hơn. Mình không đổi gì trong code sản phẩm.

## 2. Cách 2: âm thanh

### 2.1 Dữ liệu

Chỉ **5 trong 24 người có `.wav`**: subject 1, 2, 3 (diễn viên) và 10, 11 (sinh viên thật), tổng 93 khoảng nhãn (loại 1: 16, loại 2: 53, loại 3: 11, loại 5: 8, loại 6: 5). 19 người còn lại chỉ có video và `gt.txt`. Các file là **8-bit, 8 kHz, mono và rất nhỏ** (RMS khoảng 1,2 trên thang 128, chỉ 22 đến 76 mức giá trị khác nhau). Vì vậy kết quả âm thanh chỉ nói được "có ích hay không", **không** cho ước lượng chặt.

### 2.2 Căn thời gian (đã kiểm)

Cách kiểm, ghi để làm lại được (công cụ `audio_eval.align_report`):
1. So độ dài `.wav` với độ dài video của cache: lệch tối đa 0,2 s ở cả 5 người; pts của frame âm thanh đầu tiên là 0,000 s, nên **không cần offset**.
2. Dời vòng các mốc tiếng nói đi ±10 / 30 / 60 / 120 / 300 s rồi đo phần tiếng nói còn nằm trong khoảng nhãn. Nếu hai đồng hồ khớp thì đỉnh ở 0 và giảm dần khi dời.

| Người | Độ dài wav (s) | Độ dài video (s) | Lệch (s) | Mốc tiếng nói | Tiếng nói trong khoảng nhãn khi không dời | khi dời 10 s | khi dời 30 s | khi dời 120 s |
|---|---|---|---|---|---|---|---|---|
| subject1 | 864.1 | 864.2 | -0.1 | 1 (6.8 s) | 1,000 | 1,000 | 0,681 | 0,000 |
| subject2 | 960.2 | 960.2 | 0.0 | 0 (0 s) | – | – | – | – |
| subject3 | 920.2 | 920.2 | 0.0 | 0 (0 s) | – | – | – | – |
| subject10 | 1537.5 | 1537.5 | -0.0 | 19 (369.9 s) | 1,000 | 0,885 | 0,728 | 0,532 |
| subject11 | 1054.6 | 1054.8 | -0.1 | 2 (20.7 s) | 1,000 | 0,669 | 0,621 | 0,000 |

Subject 10 (nhiều tiếng nói nhất): 100% khi không dời, 88,5% khi dời 10 s, 72,8% khi dời 30 s, 53,2% khi dời 120 s. Đỉnh ở 0 nên đồng hồ khớp. Với subject 1, 2, 3, 11 gần như không có tiếng nói nên phép kiểm này không nói được gì thêm, nhưng độ dài và pts khớp.

### 2.3 Chạy VAD

Cách làm giống `app/proctor/video/audio.py`: PyAV giải mã và đổi về 16 kHz mono, Silero VAD (file onnx của plugin livekit) chấm mỗi cửa sổ 32 ms, `segments_from_scores` (trễ 0,15 giữa ngưỡng bật và tắt, im lặng tối thiểu 0,55 s, tiếng nói tối thiểu 0,25 s), `group_speech` gộp đoạn gần nhau, một nhóm có ≥ X giây tiếng nói là một mốc `speech_during_oa`. Lưới: ngưỡng VAD {0,3; 0,4; 0,5; 0,6; 0,7} × `speech_min_s` {1, 2, 3} × `speech_merge_s` {1, 3} = 30 cấu hình (đủ bảng trong JSON).

**Hai chế độ.** Chạy thẳng (không khuếch đại) thì Silero gần như không nghe thấy gì: chỉ subject 10 có tiếng nói (15 mốc). Vì file rất nhỏ nên mình chạy thêm **chế độ khuếch đại**: bỏ lệch DC, nhân sao cho phân vị 99,9 của |mẫu| bằng 25% thang đủ (tối đa 300 lần). Đây là chỉnh riêng cho OEP: bản ghi Opus của trình duyệt không nhỏ như vậy, nên sản phẩm không cần bước này.

### 2.4 Riêng phần âm thanh (5 người)

Chế độ khuếch đại:

| Cấu hình (ngưỡng VAD, tối thiểu, gộp) | Số mốc | Precision | Recall | F1 | Báo nhầm /10 phút | Vượt ngẫu nhiên | Recall loại 1 | loại 2 | loại 3 | loại 5 | loại 6 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 0.3 / 1 s / 1 s | 56 | 1,000 | 0,409 | 0,580 | 0,00 | +24 (p = 0,005) | 2/16 | 30/53 | 0/11 | 6/8 | 0/5 |
| 0.5 / 1 s / 1 s | 51 | 1,000 | 0,323 | 0,488 | 0,00 | +18 (p = 0,005) | 2/16 | 26/53 | 0/11 | 2/8 | 0/5 |
| 0.5 / 2 s / 3 s **(sản phẩm)** | 22 | 1,000 | 0,301 | 0,463 | 0,00 | +17 (p = 0,005) | 2/16 | 24/53 | 0/11 | 2/8 | 0/5 |
| 0.5 / 3 s / 3 s | 20 | 1,000 | 0,290 | 0,450 | 0,00 | +16.5 (p = 0,005) | 2/16 | 23/53 | 0/11 | 2/8 | 0/5 |
| 0.7 / 3 s / 3 s | 17 | 1,000 | 0,226 | 0,368 | 0,00 | +13 (p = 0,005) | 2/16 | 19/53 | 0/11 | 0/8 | 0/5 |

Không khuếch đại (thẳng từ file):

| Cấu hình (ngưỡng VAD, tối thiểu, gộp) | Số mốc | Precision | Recall | F1 | Báo nhầm /10 phút | Vượt ngẫu nhiên | Recall loại 1 | loại 2 | loại 3 | loại 5 | loại 6 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 0.3 / 1 s / 1 s | 31 | 1,000 | 0,194 | 0,324 | 0,00 | +10 (p = 0,005) | 2/16 | 16/53 | 0/11 | 0/8 | 0/5 |
| 0.5 / 1 s / 1 s | 26 | 1,000 | 0,172 | 0,294 | 0,00 | +10 (p = 0,005) | 2/16 | 14/53 | 0/11 | 0/8 | 0/5 |
| 0.5 / 2 s / 3 s **(sản phẩm)** | 15 | 1,000 | 0,161 | 0,278 | 0,00 | +9 (p = 0,005) | 2/16 | 13/53 | 0/11 | 0/8 | 0/5 |
| 0.5 / 3 s / 3 s | 11 | 1,000 | 0,140 | 0,245 | 0,00 | +8 (p = 0,005) | 2/16 | 11/53 | 0/11 | 0/8 | 0/5 |
| 0.7 / 3 s / 3 s | 9 | 1,000 | 0,118 | 0,212 | 0,00 | +7 (p = 0,015) | 2/16 | 9/53 | 0/11 | 0/8 | 0/5 |

- **Precision 1,00 ở mọi cấu hình, 0 báo nhầm**: trong cả 5 video, mọi mốc tiếng nói đều nằm trong (hoặc sát) một khoảng nhãn. Phòng thi OEP im lặng ngoài lúc gian lận.
- Recall tối đa 0,41 (ngưỡng 0,3, 1 s, 1 s), cấu hình sản phẩm 0,30. **Tăng ở loại 2 (30/53 hay 24/53) và loại 5 (6/8 hay 2/8), không tăng ở loại 3 và loại 6** (0). Loại 3 mình kỳ vọng tăng nhưng không: chưa biết loại 3 là gì nên không giải thích.
- Vượt ngẫu nhiên +13 đến +24 khoảng khi khuếch đại (+7 đến +10 khi không), p từ 0,005 đến 0,015, nhưng chỉ dựa vào 1 đến 3 người.

### 2.5 Thêm vào cả hệ thống (5 người, chọn ngưỡng âm thanh bỏ-một-người)

Ngưỡng âm thanh chọn trên 4 người còn lại: nhiều "vượt ngẫu nhiên" nhất của hệ thống gộp, với báo nhầm tổng không cao hơn báo nhầm của hệ thống video trên chính 4 người đó cộng 1 mỗi 10 phút. "Luật hiện tại" là mốc 04/12; "cấu hình cách 1" là phương án B ở 1.7.

Chế độ khuếch đại:

| Hệ thống video | Bản | Precision | Recall | F1 | Báo nhầm /10 phút | Trúng | Δ F1 [khoảng tin cậy 95%] | Δ recall |
|---|---|---|---|---|---|---|---|---|
| luật hiện tại | không âm thanh | 0,609 | 0,699 | 0,651 | 4,56 | 65/93 | – | – |
| luật hiện tại | thêm âm thanh (ngưỡng sản phẩm 0,5 / 2 s / 3 s) | 0,703 | 0,763 | 0,732 | 4,56 | 71/93 | – | – |
| luật hiện tại | thêm âm thanh, chọn ngưỡng bỏ-một-người | 0,775 | 0,785 | 0,780 | 4,56 | 73/93 | 0,129 [0,077; 0,154] | 0,086 [0,050; 0,127] |
| cấu hình cách 1 (giới hạn 6) | không âm thanh | 0,556 | 0,624 | 0,588 | 4,73 | 58/93 | – | – |
| cấu hình cách 1 (giới hạn 6) | thêm âm thanh (ngưỡng sản phẩm 0,5 / 2 s / 3 s) | 0,671 | 0,720 | 0,695 | 4,73 | 67/93 | – | – |
| cấu hình cách 1 (giới hạn 6) | thêm âm thanh, chọn ngưỡng bỏ-một-người | 0,752 | 0,731 | 0,742 | 4,73 | 68/93 | 0,154 [0,076; 0,205] | 0,108 [0,055; 0,143] |

Recall theo loại, hệ thống luật hiện tại (5 người):

| Bản | loại 1 | loại 2 | loại 3 | loại 5 | loại 6 |
|---|---|---|---|---|---|
| không âm thanh | 16/16 | 36/53 | 4/11 | 5/8 | 4/5 |
| thêm âm thanh (bỏ-một-người) | 16/16 | 42/53 | 4/11 | 7/8 | 4/5 |

Không khuếch đại:

| Hệ thống video | Bản | Precision | Recall | F1 | Báo nhầm /10 phút | Trúng | Δ F1 [khoảng tin cậy 95%] | Δ recall |
|---|---|---|---|---|---|---|---|---|
| luật hiện tại | không âm thanh | 0,609 | 0,699 | 0,651 | 4,56 | 65/93 | – | – |
| luật hiện tại | thêm âm thanh (ngưỡng sản phẩm 0,5 / 2 s / 3 s) | 0,679 | 0,731 | 0,704 | 4,56 | 68/93 | – | – |
| luật hiện tại | thêm âm thanh, chọn ngưỡng bỏ-một-người | 0,679 | 0,731 | 0,704 | 4,56 | 68/93 | 0,053 [0,000; 0,086] | 0,032 [0,000; 0,063] |
| cấu hình cách 1 (giới hạn 6) | không âm thanh | 0,556 | 0,624 | 0,588 | 4,73 | 58/93 | – | – |
| cấu hình cách 1 (giới hạn 6) | thêm âm thanh (ngưỡng sản phẩm 0,5 / 2 s / 3 s) | 0,641 | 0,677 | 0,659 | 4,73 | 63/93 | – | – |
| cấu hình cách 1 (giới hạn 6) | thêm âm thanh, chọn ngưỡng bỏ-một-người | 0,641 | 0,677 | 0,659 | 4,73 | 63/93 | 0,071 [0,000; 0,124] | 0,054 [0,000; 0,105] |

- Báo nhầm tổng **không đổi** (4,56): mốc âm thanh không thêm báo nhầm nào trên OEP.
- Khoảng tin cậy bootstrap theo 5 người (khuếch đại) không chứa 0, nhưng chỉ vì mọi lần lấy mẫu đều có người có tiếng nói. Đừng đọc nó như độ chắc chắn cho ứng viên thật.
- Phần tăng chủ yếu từ loại 2 (36/53 → 42/53) và loại 5 (5/8 → 7/8). Phần lớn do subject 10.
- Trên 5 người này, phương án B (cách 1) thấp hơn luật hiện tại cả khi có âm thanh (F1 0,742 so với 0,780), phù hợp với kết luận ở 1.2.

### 2.6 Giọng người khác (`VoiceSensor` / WeSpeaker): chưa làm, và lý do

- Máy này chưa có model WeSpeaker. Tải từ GitHub bằng `scripts/fetch_voice_model.py` (có sha256 ghim) là làm được, nhưng mình không tải khi bạn chưa duyệt.
- Quan trọng hơn: `VoiceSensor` cần ≥ 10 s tiếng nói để học giọng ứng viên (`enroll_min_s`), mà chỉ subject 10 có nhiều tiếng nói (subject 1 và 11 chỉ vài giây, subject 2 và 3 không có). `gt.txt` không ghi ai đang nói, nên **không có nhãn để đo "giọng người khác" đúng hay sai**. Đo trên 1 người không có nhãn thì không ra kết luận. Mình ghi lại là chưa làm được trên OEP, cần dữ liệu có nhãn người nói (ví dụ bản ghi OA thật).

### 2.7 Lưu ý sản phẩm và đề xuất (bạn quyết)

- Trong phỏng vấn (Phase 2/3) ứng viên **phải nói**, nên âm thanh chỉ có nghĩa ở OA (bài làm im lặng). Ứng viên nghĩ thành tiếng khi làm bài cũng là tiếng nói. OEP là phòng thi không ai nghĩ thành tiếng, nên **0 báo nhầm ở đây không chuyển sang OA thật được**.
- Hiện: `count_speech_during_oa = False` (chỉ liệt kê).

| Phương án | Ưu | Nhược |
|---|---|---|
| **A. Giữ "chỉ liệt kê"** (mình đề nghị lúc này) | An toàn: HR vẫn thấy mốc tiếng nói ở OA | Không tăng recall tính |
| **B. Tính ở OA với ngưỡng sản phẩm hiện có** (0,5 / 2 s / 3 s) | Trên OEP: F1 hệ thống 0,651 → 0,732, báo nhầm không đổi | Dựa chủ yếu vào 1 người, file đã khuếch đại, chưa đo báo nhầm khi ứng viên nghĩ thành tiếng, TV hay người trong phòng |

Mình đề nghị **A** cho đến khi đo được vài bản ghi OA thật (có cả ứng viên nghĩ thành tiếng). Nếu bạn muốn thử B, nên bật cho OA và để mốc có `provisional` cho HR xem trước.

## 3. Hạn chế (cần nhớ khi dùng số)

1. **Mốc hiện tại hơi lạc quan** (chọn một phần trên chính 24 người), còn số "sau" là ngoài mẫu. So sánh này bất lợi cho bản "sau".
2. **Tìm kiếm không duyệt hết tích lưới**: mỗi bộ rút còn tối đa 10 lựa chọn tốt nhất (theo "vượt ngẫu nhiên" so với báo nhầm), cộng cấu hình hiện tại và "tắt"; rồi duyệt tích của các danh sách rút gọn và chấm lại 40 ứng viên tốt nhất bằng cách bỏ trùng đúng như backend. Báo nhầm lúc tìm là tổng báo nhầm của các bộ (cận trên), rồi kiểm lại chính xác.
3. Bỏ-trùng-với-trình-duyệt chỉ là xấp xỉ của `services._browser_twin` (như `system_eval`).
4. `browser_faces` đo bằng BlazeFace của server, không phải FaceLandmarker của trình duyệt; số của nó chỉ là gợi ý.
5. Cache 4 fps, điện thoại chạy 1/4 frame: luật điện thoại chưa chỉnh kỹ được (cần cache dày, mất ~2 giờ). Vì `server_phone` chỉ bắt 5% khoảng nhãn và chưa thắng hiện tại ở mọi giới hạn, mình không đề xuất trích lại.
6. Khoảng tin cậy bootstrap chỉ cho biết dao động khi lấy lại mẫu người; **không** gồm dao động do việc chọn ngưỡng (các nhóm chọn khác nhau, xem 1.6).
7. Âm thanh: 5 người, file 8-bit 8 kHz, một người cho hầu hết tiếng nói; khuếch đại là chỉnh riêng cho OEP; chưa thử giọng người khác.
8. Tên các loại 1, 2, 3, 5, 6 vẫn chưa biết.

## 4. Giao gì, chạy lại thế nào

| Thứ | Ở đâu |
|---|---|
| Công cụ cách 1 | `evaluation/proctor_video/improve_cv.py` (test: `tests/test_improve_cv.py`) |
| Công cụ cách 2 | `evaluation/proctor_video/audio_eval.py` (test: `tests/test_audio_eval.py`) |
| Dựng bảng từ JSON | `evaluation/proctor_video/render_improve.py` |
| Số liệu | `runs/2026-12-04-cai-thien-cv.json`, `runs/2026-12-04-cai-thien-tung-bo.json`, `runs/2026-12-04-am-thanh-khuech-dai.json`, `runs/2026-12-04-am-thanh-goc.json` |
| Điểm VAD (ngoài repo, không commit) | `~/datasets/oep-cache/audio`, `~/datasets/oep-cache/audio-gain` |

```
cd ai-services
nice .venv/bin/python -m evaluation.proctor_video.improve_cv --oep ~/datasets/oep --cache ~/datasets/oep-cache --workers 10 --out runs/...json
nice .venv/bin/python -m evaluation.proctor_video.improve_cv --oep ~/datasets/oep --cache ~/datasets/oep-cache --single --out runs/...json
nice .venv/bin/python -m evaluation.proctor_video.audio_eval --gain --oep ~/datasets/oep --cache ~/datasets/oep-cache --scores ~/datasets/oep-cache/audio-gain --system-config <cv json> --cap 6 --out runs/...json
```

Tổng thời gian chạy: bảng cho 782 lựa chọn mất 40 s (10 tiến trình), mỗi giới hạn kiểm chéo 30 đến 40 s; Silero chấm 5 file mất khoảng 25 s mỗi chế độ.

## 5. Quyết định của người dùng (04/12)

Chọn **phương án A, giữ nguyên ngưỡng hiện tại** (nhìn ra ngoài trên trình duyệt 12°/22°, 4 s, mắt 0,25; các bộ khác giữ như cũ). Âm thanh ở OA giữ "chỉ liệt kê".

Lý do:
- Phương án B tắt bộ "nhiều người" của trình duyệt, nhưng số đo của bộ này đến từ bản mô phỏng bằng BlazeFace.
- Bỏ sót một lần gian lận thì mất hẳn, còn báo nhầm thì HR lọc được.
- So với ngưỡng ban đầu (28°/22°, 5 s), A tăng recall cả hệ thống từ 0,417 lên 0,722 và precision từ 0,484 lên 0,562, đổi lại báo nhầm tăng 19% (7,28 lên 8,64 mỗi 10 phút).

Bước tiếp theo: đo báo nhầm và recall **thật** trên VoxHire theo `kich-ban-do-that.md`, bằng công cụ `ai-services/evaluation/proctor_live/`. Có số thật rồi mới chỉnh riêng bộ nào báo nhầm nhiều.
