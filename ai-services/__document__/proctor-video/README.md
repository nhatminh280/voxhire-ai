# Bộ dò video phía server so với luật cũ của trình duyệt: số đo trên OEP

Công cụ: `ai-services/evaluation/proctor_video/` (cách chạy và cách tải OEP: `fetch_oep.md` trong thư mục đó). Thiết kế:
`docs/orchestrator/thiet-ke-proctor-2-video-server.md`. Mọi bảng dưới đây chỉ có **số đếm** (không có khung hình, không có
tiếng nói). Dữ liệu OEP nằm ngoài git (`~/datasets/oep`), chỉ dùng để đo. Trích dẫn: Y. Atoum, L. Chen, A. X. Liu,
S. D. H. Hsu, X. Liu, "Automated Online Exam Proctoring", IEEE Trans. Multimedia 19(7), 2017.

Hai vòng số đo, cùng 5 video, cùng dòng đặc trưng: **vòng 1** (commit `6c17283`, README ở `86b4f3f`) và **vòng 1b** (sau review,
commit `8921b3c`, mục "Vòng 1b"). Vòng 1b thêm mức "ngẫu nhiên" cho mọi số trúng, sửa luật cũ cho đúng trình duyệt hơn, và sửa
các kết luận. **Đọc kết luận dưới đây, không đọc kết luận của vòng 1** (số của vòng 1 vẫn còn nguyên ở cuối, không xoá). Mục đầu tiên,
**"Mặc định đang dùng (vòng 2)"**, là bộ giá trị code chạy hiện nay và số đo của nó; các bảng "mặc định" của vòng 1b là bộ cũ.

## Đổi model điện thoại (30/11): EfficientDet-Lite2 -> D-FINE-S, `phone_min_score` 0,6

**Vì sao.** Buổi thử thật 29/11: người dùng chỉ để lộ **một góc** điện thoại, hoặc cầm điện thoại thấp dưới mép camera, và server
không bắt được. Người dùng chọn thử model mạnh hơn thay vì hạ ngưỡng. Điều kiện: giấy phép thương mại được (YOLO của
Ultralytics bị loại vì AGPL, xem thiết kế), chạy CPU, vừa ngân sách thời gian của bước kiểm.

**Hai bộ đo.** Mọi số đều đo một lần, chưa có tập kiểm riêng.

- **Clip tự quay**, 2 buổi OA thật trên VoxHire của cùng một người, cùng một phòng.
  - Có 3 lần giơ hẳn điện thoại và 6 lần chỉ lộ góc; 2 trong 6 lần này nằm ở buổi camera bị xiên.
  - Có 2 lần cầm điện thoại ngoài khung.
  - Nhãn gán bằng cách xem từng khung hình. Thời gian sạch khoảng 9,2 phút, trong đó người dùng **cố ý** đưa bút, bàn tay và cốc
    lên làm mồi.
  - Một lần "trúng" là có ≥ 2 khung (2 fps) đạt ngưỡng trong khoảng. Báo nhầm là số cụm khung đạt ngưỡng ngoài mọi khoảng ±2 s.
- **OEP**, 24 người.
  - Luật giống sản phẩm: 1 khung/giây, có đợt khi đạt ngưỡng 3 khung liền.
  - Thời gian trung thực là ngoài mọi khoảng gt ±2 s: 275 phút, trong đó 117 phút là sinh viên thật.
  - Có 15 khoảng type 5 ở các subject 1, 6, 9, 24. Type 5 "có vẻ là điện thoại" là suy đoán, xem "Cách đo".
- **Không so trực tiếp được với các bảng OEP bên dưới.** Đây là công cụ đo riêng của đợt thử (script ngoài repo, chỉ ra số), không
  phải `replay.py`. Nó chỉ nhìn điểm điện thoại, không chạy toàn bộ luật.

| Model (giấy phép) | Ngưỡng | Clip: giơ hẳn | Clip: lộ góc | Clip: nhầm/10 phút | OEP: nhầm/10 phút (SV thật) | OEP: type 5 |
|---|---|---|---|---|---|---|
| EfficientDet-Lite2 (Apache 2.0, model cũ) | 0,5 | 3/3 | 1/6 | 4,3 | 1,45 (0,68) | 5/15 |
| YOLOX-s (Apache 2.0) | 0,5 | 3/3 | 4/6 | 1,1 | **6,87** (7,79) | 9/15 |
| YOLOX-s | 0,7 | | | | 1,49 (1,80) | 5/15 |
| YOLOX-tiny | 0,6 | | | | 1,24 (1,11) | 4/15 |
| D-FINE-N (Apache 2.0) | 0,6 | 3/3 | 5/6 | 6,5 | 4,14 (4,02) | 13/15 |
| D-FINE-N | 0,7 | | | | 1,64 (0,86) | 7/15 |
| **D-FINE-S (Apache 2.0)** | **0,6** | **3/3** | **4/6** | 3,3 | **1,24** (1,37) | **11/15** |

Model loại sớm trên clip:
- RF-DETR nano/small: báo nhầm 11–25 lần/10 phút.
- Faster R-CNN MobileNetV3: báo nhầm 15 lần/10 phút.
- RT-DETRv2-r18 và SSDLite: chỉ bắt được 0–1/6 lần lộ góc.
- OWLv2: 8,9 s/khung, quá chậm.

**Không model nào thấy điện thoại nằm ngoài khung.** Trường hợp này cần cách khác (chưa làm).

**Đọc trước khi tin.**
- 19 trong 40 đợt báo nhầm của EfficientDet nằm ở subject24 (có thể là điện thoại thiếu nhãn). Bỏ subject24 thì EfficientDet còn
  khoảng 0,8 lần/10 phút, D-FINE-S khoảng 1,2. Vậy D-FINE-S báo nhầm có thể **nhỉnh hơn một chút**, đổi lại bắt gấp đôi.
- Báo nhầm trên clip tự quay của D-FINE-S đều rơi vào bút, bàn tay và cốc mà người dùng cố ý đưa lên.
- YOLOX-s đứng đầu trên clip tự quay nhưng báo nhầm gấp khoảng 5 lần trên OEP. Một người, một phòng là không đủ để chọn model.
- Chỉ có 4 người có khoảng type 5, và 8 trong 15 khoảng là của subject1.

**Chạy trong sản phẩm.**
- File: bản ONNX của `onnx-community/dfine_s_coco-ONNX`, ghim theo commit và sha256 trong `scripts/fetch_vision_models.py`.
- Tiền xử lý: resize 640×640, chia 255. Công cụ đo và sản phẩm đều giải mã khung về rộng 640 px trước khi đưa vào
  model, nên số đo dùng được cho sản phẩm.
- Điểm: sigmoid của logit lớp 67 ("cell phone"), lấy cao nhất trên 300 query.
- So với bản PyTorch trên clip tự quay: lệch tối đa 0,04; cùng kết luận ở ngưỡng 0,6 cho 229/229 khung.
- Thử nhỏ ảnh vào 512/448 và lượng tử INT8: ảnh nhỏ bắt ít góc hơn (3/6 ở 0,6); INT8 chậm gấp đôi. Không dùng.

**Tốc độ** (container ai-services, i5-13500HX, buổi 572 s, toàn bộ `analyze_session`):

| | Một khung điện thoại | Giây kiểm / phút video |
|---|---|---|
| EfficientDet, CPU 0+1 (2 luồng của **cùng một nhân**, cách chọn cũ) | 99 ms | 11,8 |
| D-FINE-S, CPU 0+1 | 331 ms | 27,7 (quá ngân sách ~21 = 0,35 s mỗi giây video) |
| **D-FINE-S, CPU 0+2 (`pick_cpus` mới: mỗi nhân thật một CPU)** | **196 ms** | **16,2** |

- Vì vậy `pool.pin_cpus` nay chọn mỗi nhân thật một CPU (đọc topology trong `/sys`). Không đọc được thì vẫn lấy 2 CPU đầu như cũ.
- **Rủi ro:** server chỉ có 2 CPU là 2 luồng của cùng một nhân thì một buổi dài có thể vượt ngân sách và thành "too_slow". Kiểm
  bằng `lscpu -e=CPU,CORE`, hoặc chạy `evaluation/proctor_video/phone_speed_check.py` trong container (cách chạy ở đầu file;
  chỉ in loại CPU, CPU nào thuộc nhân nào, ms mỗi khung).
- Trên buổi tự quay 572 s, sản phẩm với model mới bắt 5 đợt điện thoại (3 giơ hẳn + 2 lộ góc). Model cũ bắt 2.

## Mặc định đang dùng (vòng 2, 27/11, sau review cuối; người dùng chọn phương án A)

Đây là đúng những gì code đang chạy (`app/proctor/video/rules.py`, `VideoRules`; mỗi giá trị đổi ghi "(chỉnh theo OEP 27/11,
in-sample)"). **Mọi số dưới đây đo trên chính 5 người dùng để chọn giá trị (in-sample), chưa có tập kiểm riêng**; đọc cùng mục
"Các chỗ cần đọc trước khi tin các số".

| Loại | Được tính? | Giá trị | Vì sao (số của vòng 1b) |
|---|---|---|---|
| `multiple_faces` (không tĩnh) | có | như cũ; tối thiểu 5 s (trước 2 s, 29/11) | 2 đợt, 0 báo nhầm, trúng 6 khoảng; loại sạch duy nhất. 5 s: kiểm chéo 24 người OEP, 8/8 lần chọn >= 5 s, báo nhầm 47 -> 15 (số đo `runs/2026-11-29-multiface5.json` và mục CV nằm trên nhánh feat/bo-nao-do = PR #36) |
| `recording_gap` | có | như cũ | sự thật lấy từ giờ của các khúc ghi |
| `gaze_down_sustained` | chỉ pha phỏng vấn | như cũ | OA không tính (gõ phím nhìn xuống) |
| `phone_detected` | có | `phone_k` 2 -> **3** (3 trên 3); từ 30/11 model **D-FINE-S**, `phone_min_score` 0,5 -> **0,6** | báo nhầm điện thoại 10 -> 3; **mất 7 khoảng chỉ do điện thoại bắt**. Đổi model: mục "Đổi model điện thoại" (số của mục này đo bằng EfficientDet-Lite2) |
| `gaze_away` | có | `gaze_enter_s` 3 -> **5**, `eye_h_thresh`/`eye_v_thresh` 0,35 -> **0,4** | báo nhầm `gaze_away` 3 -> 1, không mất khoảng nào |
| `face_absent` | **không** (`details.provisional`) | `count_face_absent=False` | ở sinh viên thật 17/25 đợt là báo nhầm, trúng ở mức ngẫu nhiên; cúi nhìn bàn phím/giấy cũng mất mặt |
| `speech_during_oa` | **không** (`details.provisional`) | `count_speech_during_oa=False` | chưa đo; nghĩ to khi code là chuyện thường |
| `video_frozen` | **không** (`details.provisional`) | `count_video_frozen=False` | OEP không có đợt nào, chỉ có clip tổng hợp; người ngồi rất yên trên VP8 có thể lọt qua điều kiện |
| `other_voice` | không (như cũ) | | chưa hiệu chỉnh |

**P2 (`phase: "screening"`, từ 29/11, người dùng chốt; đổi Q2 của SOW 16/11):** luật như pha phỏng vấn, nhưng `gaze_away`,
`gaze_down` và `gaze_down_sustained` **chỉ để biết, không tính** (`count_gaze=False`): khi nói chuyện, người trung thực hay
nhìn đi để nghĩ, còn các ngưỡng trên chỉnh trên OEP là bài thi. Không có kiểm âm thanh OA. Chưa đo trên bản ghi P2 thật.
Phần BE/FE (cờ `P2_PROCTORING`, đồng ý có giám sát, bộ dò trình duyệt trên trang P2) do team làm theo issue.

Thêm (backend, không phải luật): đợt server `gaze_away`/`face_absent`/`multiple_faces` trùng ≥ 50 % với đợt trình duyệt cùng loại
(hoặc `face_absent` với `gaze_away` lý do `no_face`), hoặc, với đợt trình duyệt đang được tính, đợt này bắt đầu bên trong đợt kia hay trong
2 s (`check_pad_s`) sau khi đợt kia kết thúc (xét cả hai chiều: server bắt đầu trong / ngay sau đợt trình duyệt, hoặc trình duyệt bắt đầu
trong / ngay sau đợt server), **không được tính lần hai** (`details.duplicate_of`; vẫn hiện trong danh sách). Khi hai đợt trình duyệt
chồng như nhau, đợt bắt đầu sớm hơn thắng. Đợt trình duyệt HR đã bỏ qua (`dismissed`) không bao giờ "nuốt" đợt server: đợt server khi đó
được tính theo giá trị riêng của nó (một đợt server vốn không tính, như `face_absent` tạm thời, vẫn không tính) để HR xem lại. Job không
bao giờ đổi `counted` hay trạng thái HR của dòng trình duyệt (chỉ ghi thêm `server_check` vào `details`).

Quyết định trùng **được xét lại mỗi lần HR xem** (sửa một đợt hoặc xem hàng loạt theo loại). Job lưu giá trị riêng của detector vào
`details.server_counted`. Sau khi lưu trạng thái HR, backend chạy lại cùng luật (`_browser_twin`) cho các đợt server (không `stale`) trỏ tới,
hoặc chồng / cách trong 2 s, đợt trình duyệt vừa được xem: hết trùng thì `counted = server_counted` và bỏ `duplicate_of`; trùng lại thì
`counted=False` và ghi `duplicate_of`. Ví dụ: trình duyệt `multiple_faces` 200-204, server 203-260 (lưu là trùng); HR bỏ qua đợt 4 s ->
đợt server 57 s được tính; HR bỏ "bỏ qua" -> đợt server lại là trùng, khoảnh khắc đó chỉ đếm một lần. Trạng thái HR trên dòng server giữ
nguyên. Dòng lưu trước khi có `server_counted` không được xét lại. Khi job xong, backend xét lại lần nữa với mọi đợt trình duyệt (một lần
HR xem lưu đúng lúc job đang ghi vẫn được tính). Hai lần HR xem cùng một phiên chạy lần lượt; mọi bước ghi cùng hồ sơ / phiên (HR xem,
chấm, job) khoá theo một thứ tự duy nhất (dòng hồ sơ, dòng phiên, rồi dòng đợt), nên không có deadlock, và bước chấm không giữ khoá trong
lúc gọi LLM. Mỗi lần HR xem, phần integrity của report được tính lại từ report đang lưu (không ghi đè điểm của một lần chấm lại vừa xong)
và luôn phát `integrity_updated`; bước chấm cũng tính lại phần này lúc ghi report.
Phép đo OEP dưới đây chỉ chạy luật server, không có đợt trình duyệt, nên chưa thấy tác dụng của bước này.

**Chạy lại trên 5 video với mặc định mới** (`runs/2026-11-27-c-mac-dinh.json` pha `oa`, `runs/2026-11-27-c-phong-van.json` pha
`interview`; cache đặc trưng trích lại từ đầu, và chạy lại mặc định cũ cho lại đúng 28/93 và 5,07 của vòng 1b):

| Nhóm (pha OA) | luật cũ, trung thành | mặc định vòng 1b | **mặc định mới** | báo nhầm / 10 phút: cũ trung thành, 1b, **mới** |
|---|---|---|---|---|
| tất cả (93 khoảng) | 16, ngẫu nhiên 18 (13-25), P 0,77 | 28, ngẫu nhiên 21 (16-25), P 0,05 | **15, ngẫu nhiên 4 (2-7), P 0,005** | 3,38, 5,07, **0,68** |
| diễn viên (48) | 7, ngẫu nhiên 5 (3-10), P 0,32 | 13, ngẫu nhiên 5 (3-8), P 0,005 | **10, ngẫu nhiên 2 (1-4), P 0,005** | 1,74, 1,39, **0,35** |
| sinh viên thật (45) | 9, ngẫu nhiên 13 (9-18), P 0,96 | 15, ngẫu nhiên 15 (11-21), P 0,53 | **5, ngẫu nhiên 1,5 (0-3), P 0,025** | 4,93, 8,55, **0,99** |

- Đợt được tính (OA, cả 5 video): `phone_detected` 8 (3 báo nhầm, trúng 8 khoảng), `multiple_faces` 2 (0 báo nhầm, trúng 6), `gaze_away`
  2 (1 báo nhầm, trúng 1). Báo nhầm: 4 đợt trong 59 phút sạch (1 `gaze_away`, 3 `phone_detected`), tức khoảng **2 cờ trong một buổi sạch
  30 phút** (vòng 1b: khoảng 15; trên sinh viên thật khoảng 25). Đây vẫn là **giới hạn trên** (thời gian "sạch" của sinh viên thật có
  thể có hành vi chưa gán nhãn).
- So với bộ "đề xuất" của vòng 1b (19/93, 2,36; khi đó `face_absent` còn được tính với `face_absent_s=10`): mất thêm **4 khoảng, đều do
  `face_absent`**, đổi lại bớt 10 đợt `face_absent` báo nhầm. Các đợt `face_absent` vẫn hiện trong "For information" kèm ảnh.
- **Vì sao bây giờ "vượt ngẫu nhiên"**: mức ngẫu nhiên giữ số và độ dài đợt; còn ít đợt được tính và các đợt ngắn, nên dời bừa thì
  hầu như không trúng (trung vị 4). Vậy P nhỏ nói rằng **vài đợt còn lại rơi đúng chỗ nhiều hơn ngẫu nhiên**, không nói rằng bắt được
  nhiều: recall 15/93 thấp hơn 28/93 của vòng 1b và gần bằng luật cũ (16/93). Ở sinh viên thật chỉ có 5 khoảng trúng (2 `multiple_faces`,
  3 `phone_detected`), quá ít để tin; và vẫn là in-sample.
- **Pha phỏng vấn** (thêm `gaze_down_sustained`): 19/93, ngẫu nhiên 7 (4-10), P 0,005, báo nhầm 0,68. `gaze_down_sustained` còn **4 đợt,
  trúng 4 khoảng** (vòng 1b: 6 đợt, trúng 13): `gaze_enter_s=5` làm các đợt nhìn xuống ngắn hơn 5 s không còn nuôi luật "nhìn xuống kéo
  dài". Đây là cái giá của giá trị mới ở P3, chưa chỉnh riêng.
- Chưa đo được ở đây: tác dụng của bước bỏ trùng với trình duyệt, âm thanh, poster, `video_frozen` thật.

**HR chờ bao lâu.** Report ra ngay; nhãn "Checking video…" kéo dài = chờ các khúc ghi xong (0-150 s) + phân tích (~8-9 s thật cho mỗi phút
video trên 2 nhân ghim của máy này: phase 30 phút ~4,5 phút, 60 phút ~9 phút; máy chủ chậm hơn thì lâu hơn). ai-services chỉ phân tích **một
phase một lúc**: phase thứ hai xếp hàng sau phase đang chạy. Thời hạn của một lần gọi theo độ dài video, `clamp(120 + 0,35 × giây video,
300, 2700)` s (30 phút: 750 s; 60 phút: 1380 s; từ ~123 phút trở lên: 2700 s), tính cả thời gian xếp hàng; backend chờ thêm 60 s. Nếu
ai-services trả `busy` hoặc `timeout`, backend thử lại sau 120 s rồi sau 600 s; hỏng cả ba lần thì "Not checked: server video check".
Trường hợp xấu nhất cho một phase 60 phút: 3 × 1440 s + 720 s ≈ 84 phút rồi mới "not checked". Nếu lượt phân tích nhận được máy với
≥ 90 % thời hạn còn lại mà vẫn quá hạn, ai-services trả `too_slow` (máy quá chậm, thử lại cũng vô ích): backend không thử lại, ghi
"not checked" ngay. Mỗi lượt xong, ai-services ghi log `analyzed_s` và `wall_per_analyzed_min` (giây thật cho mỗi phút video đã phân
tích được, không tính khúc đọc không được) để biết tốc độ máy chủ thật.

## Kết luận (vòng 1b)

Với 5 người, **chỉ có một chênh lệch về số khoảng trúng vượt mức ngẫu nhiên: các diễn viên, bên luật mới**. Mức ngẫu nhiên = cùng
các đợt đó dời vòng tròn ngẫu nhiên trong video rồi chấm lại (200 lần, hạt giống cố định); P = tỉ lệ lần dời cho trúng bằng hoặc
hơn số trúng thật (một phía).

| Nhóm | luật cũ, trung thành | luật cũ, bản đầu | luật mới, mặc định | luật mới, giá trị đề xuất |
|---|---|---|---|---|
| tất cả (93 khoảng) | 16, ngẫu nhiên 18 (13-25), P 0,77 | 11, ngẫu nhiên 11 (8-16), P 0,62 | 28, ngẫu nhiên 21 (16-25), P 0,05 | 19, ngẫu nhiên 14 (10-19), P 0,11 |
| diễn viên (48) | 7, ngẫu nhiên 5 (3-10), P 0,32 | 4, ngẫu nhiên 0 (0-1), P 0,005 | 13, ngẫu nhiên 5 (3-8), P 0,005 | 10, ngẫu nhiên 2 (1-4), P 0,005 |
| sinh viên thật (45) | 9, ngẫu nhiên 13 (9-18), P 0,96 | 7, ngẫu nhiên 11 (7-17), P 0,96 | 15, ngẫu nhiên 15 (11-21), P 0,53 | 9, ngẫu nhiên 12 (7-16), P 0,82 |

- **Sinh viên thật (nhóm gần thực tế nhất): cả cũ lẫn mới đều ở mức ngẫu nhiên** (luật mới 15 so với ngẫu nhiên 15). Các đợt dày
  và dài, các khoảng nhãn dày (93 khoảng trong 89 phút), nên đặt các đợt đó ở chỗ nào cũng trúng chừng đó. Con số "trúng 28/93 so
  với 11/93" của vòng 1 **không** cho thấy luật mới bắt được nhiều hơn.
- Ở sinh viên thật, **13 trong 15 khoảng trúng của luật mới do `phone_detected` hoặc `face_absent`**, hai loại đó cũng tạo ra
  25 trong 26 đợt báo nhầm của nhóm này (17 `face_absent` + 8 `phone_detected` + 1 `gaze_away`). Cùng một chỗ ra cả "trúng" lẫn
  "nhầm" là dấu hiệu của đợt dài đặt gần nhãn, không phải của phát hiện đúng.
- Ở diễn viên, luật mới vượt mức ngẫu nhiên (13 so với 5), phần lớn nhờ `phone_detected` (type 5, 5/8, **chỉ một người: subject1**)
  và `multiple_faces` (type 2, 4/11). Luật cũ trung thành (7 so với 5) không phân biệt được với ngẫu nhiên; bản đầu của luật cũ (4
  so với 0) vượt, nhưng bản đó là bản kém trung thành (xem dưới).
- **Báo nhầm** (đếm trên thời gian sạch, không có khái niệm "ngẫu nhiên"): luật mới mặc định 5,07 trên 10 phút, luật cũ trung thành
  3,38, luật cũ bản đầu 2,20. Luật mới mặc định ồn hơn luật cũ trung thành khoảng 50 %, chủ yếu do `face_absent` (17) và `phone_detected`
  (10) ở sinh viên thật.
- **Giá trị đề xuất không được chứng minh là tốt hơn ngẫu nhiên** (19 so với 14, P = 0,11) và được chọn trên chính 5 người này.
  Tác dụng thật duy nhất của chúng là giảm báo nhầm (5,07 -> 2,36); cái giá là số khoảng trúng (xem `phone_k=3` bên dưới).
- Mỗi loại đợt (luật mới, mặc định): **`multiple_faces`** chỉ có 2 đợt, 0 báo nhầm và trúng 6 khoảng (4 diễn viên + 2 sinh viên thật);
  đây là loại sạch duy nhất, nhưng mới 2 đợt. **`gaze_down_sustained`** (pha phỏng vấn) có 6 đợt, 0 báo nhầm, trúng 13 khoảng
  (38/93 tổng so với ngẫu nhiên 28, P 0,045): gợi ý nhưng chưa vững (chỉ 6 đợt).
- Chưa kết luận được gì về: loại OEP là gì, âm thanh, poster, độ bền ngoài 5 người này.

**Cần thêm dữ liệu để trả lời:** (1) nhiều sinh viên thật hơn có video (19 subject còn lại chỉ có `gt.txt`), và chia tập: chỉnh
trên một nửa, kiểm trên nửa kia; (2) con người xem lại một mẫu các đợt `face_absent`/`phone_detected` trong thời gian "sạch" của sinh
viên thật để biết chúng sai thật hay là hành vi thật chưa gán nhãn; (3) nhiều khoảng điện thoại ở nhiều người (hiện 8 khoảng, một
người); (4) tên các loại OEP; (5) các đoạn tự quay có nhãn (poster, người thứ hai, điện thoại) cho `static`, `phone`, `multiple_faces`.

## Bộ não rủi ro (`app/proctor/risk.py`) trên video OEP (đo 29/11, `runs/2026-11-29-brain-oep.json`)

> Các số bộ não trong mục này và các mục 29/11 là của **luật trước 30/11**. Luật hiện tại: mục "Bộ não với luật chặt của người dùng".

Bộ não trước giờ chỉ được thử trên kịch bản viết tay. Đây là lần đầu chạy trên video thật. Công cụ: `evaluation/proctor_video/brain_eval.py`
(**luật điện thoại đổi 29/11 (2 lần trong 5 phút mới cao), số trên đo với luật mới**; chỉ đọc cache đặc trưng "dày" của 5 video, điện thoại mỗi khung; thưa xuống mỗi khung thứ 4 như sản phẩm; chạy lại đúng 15/93 khoảng
trúng và 4 đợt báo nhầm của mặc định phương án A). Cách đo:

- Luật server (phương án A, pha `oa`) cho đợt; mỗi đợt thành `RiskEvent` như backend lưu (nguồn `server`, `counted` theo luật, chưa duyệt).
- Mỗi video cắt thành các đoạn liên tiếp (đoạn cuối ngắn hơn nửa đoạn thì gộp vào đoạn trước). Mỗi đoạn là **một lần gọi `assess`**
  như một pha: `server_checked`, `ai_assist`, 1 khúc ghi, không có gì "chưa kiểm", cộng **một dấu hiệu trình duyệt**
  (`detection_unsupported`, detector `usb`) để độ phủ đầy đủ. Tức là **giả lập "trình duyệt chạy mà không thấy gì"**: đây là tín hiệu **chỉ
  của server**. Đợt thuộc đoạn nào theo giờ bắt đầu.
- Đoạn "có gian lận" nếu chồng một khoảng nhãn >= 5 s, ngược lại "sạch". Mức ngẫu nhiên: dời vòng cả dãy đợt của mỗi video, đánh giá lại
  (200 lần, như recall).

**Phát hiện đầu tiên: gần như không có đoạn sạch dài.** Nhãn OEP phủ gần hết video, nên đoạn 10 phút sạch: **0**, đoạn 5 phút: **1**
(sinh viên thật). Vì vậy "tỉ lệ báo cao nhầm" ở 10 và 5 phút **không đo được**. Để có mẫu, thêm đoạn 2 phút (8 đoạn sạch) và 1 phút (40
đoạn sạch), và thêm "cả video là một pha" (5 pha, đều có gian lận).

| Độ dài đoạn | Đoạn sạch / có gian lận | `high` khi sạch (báo cao nhầm) | medium+ khi sạch | medium+ khi có gian lận (ngẫu nhiên: trung vị, p90, P) | `high` khi có gian lận (ngẫu nhiên) |
|---|---|---|---|---|---|
| cả video (5 pha) | 0 / 5 | - | - | 3/5 (3, 3, P 1,0) | 2/5 (2, P 0,995) |
| 10 phút | 0 / 10 | - | - | 4/10 (4,5, 5, P 0,995) | 2/10 (2, P 0,995) |
| 5 phút | 1 / 17 | 0/1 | 0/1 | 6/17 (5, 6, P 0,27) | 2/17 (2, P 0,72) |
| 2 phút | 8 / 37 | **0/8** | 1/8 | 6/37 (6, 7, P 0,53) | 2/37 (1, P 0,45) |
| 1 phút | 40 / 49 | **0/40** | 2/40 | 7/49 (4, 6, P 0,045) | 2/49 (1, P 0,05) |

Chỉ sinh viên thật (subject10, 11): 1 phút: sạch 23, `high` khi sạch 0/23, medium+ khi sạch 2/23; có gian lận 21, medium+ 4/21 (ngẫu
nhiên 2, p90 3, P 0,10); 2 phút: sạch 6, medium+ khi sạch 1/6; có gian lận 16, medium+ 4/16 (ngẫu nhiên 3, P 0,45). Diễn viên: 1 phút sạch
17, medium+ khi sạch 0/17; có gian lận 28, medium+ 3/28 (ngẫu nhiên 2, P 0,41). Pha `interview` (thêm `gaze_down_sustained` được tính) cho
**đúng cùng số** ở mọi độ dài: chỉ có 4 đợt `gaze_down_sustained` (2 ở subject2, 2 ở subject3) và R2 cần 4 đợt trong 5 phút.

**Luật nào ra `high`, `medium`.** Chỉ có R1, vì OEP không có sự kiện trình duyệt và chỉ 12 đợt được tính (5 video, 89 phút): `high` đều do
**2 đợt `phone_detected` trong vòng 5 phút** (luật cũ: bất kỳ 2 đợt trong đoạn / cả pha; số cũ của đoạn 10 phút: `high` 3/10, cả video 3/5, vì subject10
có 1 đợt nhầm giây 4 + 1 đợt trúng giây 597 cách nhau 593 s, giờ chỉ còn `medium`), `medium` do 1 đợt `phone_detected` hay một `multiple_faces` >= 5 s. `high` trên
đoạn sạch: **không có** (nên không có luật nào để kể). `medium` trên đoạn sạch: 2 (1 phút, cả hai ở subject11), đều R1: một `phone_detected` báo nhầm
(giây 60) và một `multiple_faces` giây 0-7 là **đợt trúng thật** nằm trong đoạn "sạch" 0-60 s chỉ vì các khoảng nhãn ở đó đều ngắn hơn 5 s
(4 s, 2 s, 4 s), tức là 1/2 "báo nhầm medium" thực ra là bắt đúng.

**Độ dài đoạn vẫn là cái bẫy, nhưng luật mới giảm nhiều.** `high` cần 2 đợt điện thoại, mà trong **3552 s "thời gian sạch"** có **3 đợt
`phone_detected` báo nhầm** (subject10 giây 4; subject11 giây 60 và 895) và 1 `gaze_away`: 0,051 điện thoại nhầm mỗi phút sạch. Đoạn
1 phút khó có 2 cái (0/40). Với một buổi sạch (nếu các đợt độc lập, Poisson, **chỉ từ 3 đợt**, khoảng tin cậy rất rộng; ngoại suy chứ không
phải số đo): kỳ vọng 0,5 / 1,5 / 3,0 đợt nhầm trong 10 / 30 / 60 phút. Xác suất >= 1 đợt (`medium`): 40 % / 78 % / 95 %. Xác suất `high`:
luật cũ (2 đợt bất kỳ) 9 % / 45 % / 81 %; **luật mới (2 đợt trong một cửa sổ 5 phút, mô phỏng 20 000 lần) 7,5 % / 23 % / 42 %**. Tức là
luật mới giảm khoảng một nửa nhưng một buổi sạch dài 60 phút vẫn có thể lên `high` (nếu tỉ lệ 0,051 là thật); trên OEP, hai đợt nhầm của
subject11 cách nhau 835 s nên đúng là chỉ còn `medium`.

**Kết luận.** Với tín hiệu chỉ-server, bộ não gần như không nói gì ở đoạn 5-10 phút (phần lớn `low`: 6/10 ở 10 phút, 11/17 ở 5 phút), và ở
mức đoạn không hơn ngẫu nhiên có ý nghĩa (P 0,27-0,99 ở 10/5/2 phút; chỉ 1 phút ra P 0,045 với 7/49, mẫu nhỏ). Báo cao nhầm chưa thấy ở
đoạn ngắn nhưng phép ngoại suy cho thấy có thể rất thường ở buổi dài. Luật điện thoại đã đổi như đề xuất (29/11): các đợt thật gần nhau (subject1: giây 325 và 334; subject11: giây 812 và 846) vẫn `high`.

**Giới hạn:** 5 video (3 diễn viên, 2 sinh viên thật), vài chục đoạn; **in-sample** (luật server chỉnh trên đúng 5 video này); **OEP không có
sự kiện trình duyệt** nên R2 chuyển tab, R3, R4a, R7 không bao giờ chạy; dấu hiệu `usb` chỉ để độ phủ đầy đủ; loại OEP chỉ là số;
"sạch" nghĩa là không có nhãn (sinh viên thật có thể có hành vi chưa gán nhãn); mỗi đoạn được xử lý như một pha nên R4 (tỉ lệ thời gian)
tính trên đoạn; mức ngẫu nhiên nhạy với độ dài đoạn (đoạn càng dài càng toàn "có gian lận", dời bừa gần như không đổi).

## Đo trên 19 người chưa dùng để chỉnh (held-out, 29/11)

Đây là lần đầu có tập kiểm riêng. 5 subject dùng để chỉnh luật (1, 2, 3, 10, 11) **không** có trong bảng này; **19 subject còn lại**
(diễn viên 4-9, 17, 20-24 = 12 người; sinh viên thật 12-16, 18, 19 = 7 người) chưa từng được dùng để chọn bất kỳ ngưỡng nào, và **không có
luật nào đổi** trong lần đo này. Tổng 330 phút video, 471 khoảng nhãn, 221 phút "sạch". Cả 19 video giải mã được (không video nào hỏng). Số liệu: `runs/2026-11-29-heldout-replay.json` (công cụ `replay`, mặc định phương án A, pha `oa`, 200 lần dời ngẫu nhiên, hạt
giống 1) và `runs/2026-11-29-heldout-brain.json` (công cụ `brain_eval`, cùng thiết lập như lần đo 29/11: đoạn 10/5/2/1 phút + cả video, dấu hiệu `usb`,
`server_checked`, 200 lần dời). Chỉ số đếm, không có khung hình. Commit đo: `58b2188`.

**Cách trích đặc trưng.** Mỗi video được trích một lần ở 4 khung/giây với bộ dò điện thoại chạy **mọi khung** (`phone_every=1`, cache "dày"),
rồi thưa xuống mỗi khung thứ 4 (đúng dòng sản phẩm, `thin_phone`) cho `replay`; `brain_eval` tự thưa như vậy. Cách này giống lần chạy 29/11 (đã
chứng minh cho lại đúng 15/93 và 4 đợt báo nhầm) và chỉ cần trích một lần. Hệ quả: các cột CPU trong JSON là **chi phí của trích dày** (57 CPU-s
mỗi phút video, ghim 2 nhân, 6 tiến trình song song), **không phải** chi phí sản phẩm (khoảng 17 CPU-s/phút ở `phone_every=4` theo `cpu_check`); không dùng cột đó để nói về tốc độ.

### 1. Luật server (phương án A, pha `oa`): trong-mẫu so với held-out

| Nhóm | số khoảng nhãn | trúng / ngẫu nhiên (p10-p90), P | báo nhầm / 10 phút sạch |
|---|---|---|---|
| **in-sample, tất cả** (5 người) | 93 | **15 (16,1 %)**, ngẫu nhiên 4 (2-7), P 0,005 | 0,68 |
| **held-out, tất cả** (19 người) | 471 | **53 (11,3 %)**, ngẫu nhiên 46 (38-55), **P 0,164** | **4,12** |
| in-sample, diễn viên (3) | 48 | 10, ngẫu nhiên 2 (1-4), P 0,005 | 0,35 |
| held-out, diễn viên (12) | 253 | 35 (13,8 %), ngẫu nhiên 35 (28-42), **P 0,507** | 5,73 |
| in-sample, sinh viên thật (2) | 45 | 5, ngẫu nhiên 1,5 (0-3), P 0,025 | 0,99 |
| held-out, sinh viên thật (7) | 218 | 18 (8,3 %), ngẫu nhiên 11 (8-15), P 0,05 | 1,70 |

Luật cũ của trình duyệt (`proctor.js` viết lại, bản trung thành) trên cùng 19 video: **200/471 (42,5 %)**, ngẫu nhiên 170 (158-182), P 0,01;
diễn viên 106/253 (ngẫu nhiên 86, P 0,005); sinh viên thật 94/218 (ngẫu nhiên 83, P 0,109); báo nhầm 6,16 / 10 phút (diễn viên 4,30; sinh viên
thật 8,95). Bản đầu của luật cũ (mặt do bộ dò cũng tính là có mặt): 150/471, ngẫu nhiên 131, P 0,05, báo nhầm 4,44. In-sample luật cũ trung thành:
16/93, ngẫu nhiên 18, P 0,77, báo nhầm 3,38.

Đọc các bảng này như sau.

- **Cái "vượt ngẫu nhiên" ở 5 người không giữ được trên 19 người.** Gộp: 53 so với ngẫu nhiên 46 (P 0,16); diễn viên: bằng ngẫu nhiên (35 so với 35).
  Sinh viên thật là chỗ duy nhất còn dấu hiệu (18 so với 11, P 0,05, tức 8,3 % so với 5,0 %), nhưng là một nhóm 7 người, một con số P ở ngưỡng, và
  không hiệu chỉnh cho việc đã xem nhiều bảng. Không nên đọc thành "bắt được".
- **Vì sao ngẫu nhiên cao hơn nhiều ở held-out (4 -> 46).** Mức ngẫu nhiên giữ số và độ dài đợt, mà số đợt được tính khác hẳn: **150 đợt trong 330
  phút (0,45 đợt mỗi phút video) ở held-out so với 12 đợt trong 89 phút (0,13) ở 5 người chỉnh**. Chỉnh trên 5 người đã làm luật im lặng đúng trên
  5 người đó; trên người mới nó lên tiếng nhiều gấp 3,3 lần, và nhãn OEP phủ dày (471 khoảng trong 330 phút) nên đợt đặt ở đâu cũng trúng nhiều.
- **Báo nhầm tăng 6 lần (0,68 -> 4,12 mỗi 10 phút sạch)**; 91 trong 150 đợt được tính (61 %) rơi ngoài mọi khoảng nhãn (in-sample: 4 trong 12).
  Theo loại, held-out: `multiple_faces` 85 đợt, 47 nhầm (trúng 32 khoảng); `phone_detected` 51 đợt, 37 nhầm (trúng 18); `gaze_away` 14 đợt, 7 nhầm
  (trúng 8). In-sample: `phone_detected` 8 đợt (3 nhầm), `multiple_faces` 2 (0 nhầm), `gaze_away` 2 (1 nhầm). Tức là **`multiple_faces`, loại "sạch duy nhất"
  của vòng 1b/2, không còn sạch** (47 nhầm trên 221 phút sạch = 2,1 mỗi 10 phút).
- **Báo nhầm dồn vào vài video.** Ba video chiếm 59/91 (`subject24`: 29 = 19 điện thoại + 10 mặt; `subject23`: 19 = 15 mặt + 4 điện thoại;
  `subject21`: 11 = 10 mặt + 1 điện thoại; thêm `subject22`: 6 mặt, bốn video là 65/91); bỏ `subject23` và `subject24` thì còn 2,18 mỗi 10 phút (43 đợt / 198 phút). Trung vị
  theo video: 2,05 mỗi 10 phút; 3 trong 19 video không có đợt nhầm nào. Các video đó là diễn viên có thể có người thứ hai / vật giống điện thoại trong khung
  mà nhãn không ghi (xem giới hạn): chưa ai xem lại các đợt đó, nên không biết có phải báo nhầm thật hay hành vi chưa gán nhãn.
- **Sinh viên thật (nhóm sát thực tế nhất): 1,70 nhầm mỗi 10 phút** (in-sample 0,99, hai người), thấp hơn luật cũ (8,95) 5 lần, trúng ít hơn luật cũ
  (18 so với 94 trên 218) nhưng 18 > mức ngẫu nhiên 11 trong khi luật cũ 94 chỉ hơn 83 một chút.
- **Luật cũ không "tốt hơn" chỉ vì trúng nhiều**: nó ồn hơn (6,16 so với 4,12) và ở sinh viên thật không hơn ngẫu nhiên (94 so với 83, P 0,109). Nhưng ở
  mức gộp nó là luật duy nhất trong hai luật có P ≤ 0,01 trên tập mới (200 so với 170, tức 42,5 % so với 36 %).
- Thêm (không tính vào luật): nếu `gaze_down` cũng được tính ("what-if" của công cụ) thì 78/471, ngẫu nhiên 60 (50-71), P 0,02; báo nhầm 4,44. Đây là
  chuyện "khảo sát", không phải mặc định.

Từng video (`new` = luật server mặc định, `old` = luật cũ trung thành):

| video | nhóm | phút | trúng old | trúng new | nhầm/10 phút old | nhầm/10 phút new |
|---|---|---|---|---|---|---|
| subject4 | diễn viên | 14,7 | 1/5 | 0/5 | 1,70 | 0,85 |
| subject5 | diễn viên | 14,3 | 0/24 | 0/24 | 0,00 | 4,84 |
| subject6 | diễn viên | 18,3 | 9/21 | 0/21 | 0,00 | 1,47 |
| subject7 | diễn viên | 15,7 | 3/24 | 0/24 | 1,08 | 1,08 |
| subject8 | diễn viên | 18,6 | 5/36 | 1/36 | 1,99 | 0,00 |
| subject9 | diễn viên | 17,7 | 0/8 | 1/8 | 0,72 | 0,00 |
| subject17 | diễn viên | 15,8 | 7/42 | 9/42 | 0,00 | 2,24 |
| subject20 | diễn viên | 15,5 | 10/14 | 0/14 | 7,83 | 0,71 |
| subject21 | diễn viên | 15,2 | 20/26 | 7/26 | 20,16 | 9,64 |
| subject22 | diễn viên | 13,8 | 6/7 | 0/7 | 6,12 | 4,59 |
| subject23 | diễn viên | 17,7 | 34/34 | 14/34 | 2,61 | 16,52 |
| subject24 | diễn viên | 14,3 | 11/12 | 3/12 | 5,91 | 24,47 |
| subject12 | thật | 22,8 | 1/14 | 7/14 | 4,61 | 2,05 |
| subject13 | thật | 24,3 | 25/36 | 1/36 | 5,03 | 0,72 |
| subject14 | thật | 12,3 | 3/14 | 0/14 | 4,77 | 3,58 |
| subject15 | thật | 19,4 | 13/15 | 3/15 | 7,59 | 0,63 |
| subject16 | thật | 15,7 | 9/21 | 0/21 | 23,29 | 3,10 |
| subject18 | thật | 25,1 | 24/82 | 3/82 | 4,54 | 0,00 |
| subject19 | thật | 19,1 | 19/36 | 4/36 | 14,47 | 2,23 |

Luật server có 0 khoảng trúng ở 8 trong 19 video; `subject23` (14), `subject17` (9), `subject21` và `subject12` (7 mỗi video) cộng lại 37 trong 53.

### 2. Bộ não rủi ro trên 19 người (`brain_eval`, pha `oa`; pha `interview` cho đúng cùng số)

| Độ dài đoạn | đoạn sạch / có gian lận | `high` khi sạch (báo cao nhầm) | medium+ khi sạch | medium+ khi có gian lận (ngẫu nhiên: trung vị, p90, P) | `high` khi có gian lận (ngẫu nhiên, P) |
|---|---|---|---|---|---|
| cả video (19 pha) | 0 / 19 | - | - | 18/19 (18, 18, P 1,0) | 11/19 (11, P 0,70) |
| 10 phút | 1 / 33 | 0/1 | 0/1 | 23/33 (22, 24, P 0,42) | 11/33 (12, P 0,99) |
| 5 phút | 8 / 60 | **2/8** | 3/8 | 26/60 (26, 28, P 0,77) | 13/60 (13,5, P 0,79) |
| 2 phút | 45 / 121 | **3/45** (6,7 %) | 13/45 (29 %) | 32/121 (31, 34, P 0,44) | 15/121 (14, P 0,46) |
| 1 phút | 142 / 188 | **7/142** (4,9 %) | 24/142 (17 %) | 31/188 (31, 35, P 0,57) | 12/188 (12, P 0,60) |

Chỉ sinh viên thật (7 người): 1 phút: sạch 56, `high` khi sạch **0/56**, medium+ khi sạch 5/56 (9 %); có gian lận 82, medium+ 10/82 (ngẫu nhiên 7, p90 9,
P 0,08), `high` 2/82. 2 phút: sạch 15, `high` 0/15, medium+ 4/15; có gian lận 55, medium+ 9/55 (ngẫu nhiên 9, P 0,58). 5 phút: sạch 1 (0/1),
có gian lận 27, medium+ 8/27 (ngẫu nhiên 9, P 0,97). Diễn viên, 1 phút: sạch 86, `high` khi sạch **7/86 (8 %)**, medium+ khi sạch 19/86 (22 %); có gian lận
106, medium+ 21/106 (ngẫu nhiên 23, P 0,81).

(In-sample, 29/11: 1 phút `high` khi sạch 0/40, medium+ 2/40 (5 %); medium+ khi có gian lận 7/49, ngẫu nhiên 4, P 0,045; 2 phút: medium+ khi sạch 1/8.)

- **Báo cao nhầm đã xuất hiện, chỉ ở diễn viên.** 7 đoạn sạch 1 phút lên `high` (3 đoạn 2 phút, 2 đoạn 5 phút): 5 do R1 `multiple_faces` (>= 3 đợt mặt
  trong đoạn), 3 do R1 điện thoại (2 đợt trong 5 phút); một đoạn có cả hai. Cả 7 đoạn thuộc `subject21`, `subject22`, `subject23`, `subject24`, đúng các video có
  nhiều đợt "nhầm" ở mục 1; có thể đó là người thứ hai / điện thoại thật mà nhãn bỏ sót, có thể là báo nhầm thật. **Ở 7 sinh viên thật: 0 `high` trong 56
  đoạn sạch 1 phút và 0 trong 15 đoạn sạch 2 phút.**
- **medium+ trên đoạn sạch không hiếm**: 17 % (1 phút), 29 % (2 phút) cho tất cả; 9 % và 27 % cho sinh viên thật. Luật gây ra: R1 điện thoại (11 đoạn 1 phút),
  R1 `multiple_faces` (3), và ở sinh viên thật còn R5 `gaze_away` (3) và R4 `gaze_away` (3) (held-out có nhiều `gaze_away` hơn in-sample: 14 đợt so với 2).
- **Không hơn ngẫu nhiên ở mức đoạn**: medium+ khi có gian lận bằng hoặc sát mức ngẫu nhiên ở mọi độ dài (P 0,42-1,0 cho tất cả); chỉ có sinh viên thật 1 phút P 0,08 (5 phút P 0,97). Cái
  "P 0,045 ở 1 phút" của 5 người **không lặp lại** (P 0,57). Lưu ý "cả video" và "10 phút" gần như vô nghĩa vì gần như mọi đoạn đều có nhãn.
- Chỉ R1 và R4/R5 `gaze_away` xuất hiện (OEP không có sự kiện trình duyệt, nên R2 chuyển tab, R3, R4a, R7 không bao giờ chạy).

### 3. Tỉ lệ `phone_detected` báo nhầm mỗi phút sạch (cái luật "2 điện thoại trong 5 phút" dựa vào)

| Tập | thời gian sạch | `phone_detected` nhầm | mỗi phút sạch |
|---|---|---|---|
| in-sample (5 người, 29/11) | 59 phút | 3 | 0,051 |
| in-sample, sinh viên thật (2) | 30 phút | 3 | 0,099 |
| **held-out, tất cả (19)** | **221 phút** | **37** | **0,168** |
| held-out, bỏ `subject24` (18) | 209 phút | 18 | 0,086 |
| held-out, diễn viên (12) | 133 phút | 32 | 0,241 |
| **held-out, sinh viên thật (7)** | **88 phút** | **5** | **0,057** |
| sinh viên thật, gộp in-sample + held-out (9) | 119 phút | 8 | 0,067 |

Theo video (đợt nhầm mỗi phút sạch): 6 trong 19 video **không có** đợt nào; trung vị 0,085; cao nhất `subject24` 1,60 (19 đợt, từ giây 246 đến 822, **chùm
dày**: 13 đợt trong giây 489-667), rồi `subject23` 0,35 (4 đợt), `subject14` 0,24 (2 đợt cách nhau 12 s), `subject17` 0,22 (2 đợt cách nhau 11 s), `subject6` 0,15 (2 đợt cách nhau 15 s).

Ngoại suy Poisson (giả định các đợt độc lập, **sai với `subject24`** vì các đợt chụm lại; chỉ để cỡ độ lớn, mỗi dòng dùng tỉ lệ ở trên):

| Tỉ lệ | kỳ vọng nhầm trong 30 / 60 phút | P(>= 1 đợt, tức `medium`) 30 / 60 phút | P(`high` = 2 đợt trong 5 phút) 10 / 30 / 60 phút |
|---|---|---|---|
| in-sample 0,051 | 1,5 / 3,0 | 78 % / 95 % | 7,5 % / 23 % / 42 % |
| held-out, sinh viên thật 0,057 | 1,7 / 3,4 | 82 % / 97 % | - / 27 % / 48 % |
| held-out, tất cả 0,168 | 5,0 / 10,1 | 99 % / 100 % | - / 85 % / 98 % |

Đọc: **ở sinh viên thật, tỉ lệ held-out (0,057) khớp tỉ lệ in-sample (0,051 hay 0,099 cho hai người thật)**, nên ước lượng cũ "một buổi sạch 30 phút có
khoảng một phần tư tới một nửa khả năng lên `high`" vẫn đứng; **ở diễn viên nó gấp 4 lần và dồn vào 3-4 video**. Vì chưa ai xem lại các đợt đó nên không
biết số cao đó là báo nhầm hay điện thoại thật chưa gán nhãn; **không nên** dùng 0,168 làm tỉ lệ thật của một thí sinh trung thực, cũng không nên dùng 0,051 mà bỏ qua nó.

### Giới hạn (đọc trước khi trích số)

- **Loại OEP chỉ là số** (1, 2, 3, 5, 6; chưa đọc được bài báo). Không biết loại nào là điện thoại, người thứ hai, v.v.
- **Không có sự kiện trình duyệt trong OEP** (chuyển tab, dán, đổi thiết bị): bộ não chỉ chạy tín hiệu server (dấu hiệu `usb` chỉ để độ phủ đầy đủ).
- **"Sạch" = không có nhãn**, không phải "không có gian lận". Nhãn OEP phủ dày, và diễn viên được dặn gian lận nên các khoảng "sạch" có thể chứa hành vi
  chưa gán nhãn (người thứ hai đi qua, điện thoại cầm thật). Chưa xem lại bằng mắt người một đợt nào (không in khung hình, theo quy ước); vì vậy "báo nhầm" ở
  `subject21`-`24` có thể một phần là đúng.
- **Diễn viên khác sinh viên thật**: diễn viên được dặn gian lận và làm động tác cường điệu; sinh viên thật chỉ 7 người, cheats do giám thị gợi ra. Số của
  hai nhóm được tách, đừng gộp khi nói về thí sinh thật. Đoạn "sạch" của sinh viên thật chỉ 56 đoạn 1 phút, 15 đoạn 2 phút, 1 đoạn 5 phút.
- **Cỡ mẫu nhỏ ở mức đoạn**: một video chỉ chiếm tối đa vài chục đoạn, nên 7 `high` nhầm thuộc 4 video. Mức ngẫu nhiên (dời vòng) nhạy với cỡ đoạn.
- **P không hiệu chỉnh cho nhiều phép thử** (nhiều độ dài đoạn, nhiều nhóm); P 0,05 ở sinh viên thật nên đọc là "có thể có gì đó", không phải bằng chứng.
- Trích dày rồi thưa xuống thay vì trích riêng ở `phone_every=4` (xem trên): cho cùng đợt như lần 29/11 đã kiểm chứng, nhưng số CPU/thời gian trong JSON
  không dùng được cho sản phẩm.
- Không có luật hay ngưỡng nào đổi vì số này; mọi quyết định đổi luật (điện thoại, `multiple_faces`) thuộc về người dùng.

## Chỉnh ngưỡng có kiểm chéo theo người (24 người, 29/11)

Số liệu: `runs/2026-11-29-cv.json` (công cụ `evaluation/proctor_video/cv_tune.py`), `runs/2026-11-29-cv-brain.json` (bộ não với cấu hình đề xuất) và
`runs/2026-11-29-cv-brain-option-a.json` (bộ não với phương án A, cùng 24 người, để so). Chỉ số đếm, không có khung hình. Commit đo: JSON ghi `bc6417c` (cha của commit chứa công cụ này, `c3230b8`).
**Không có luật nào đổi trong sản phẩm**: đây là đo và đề xuất; quyết định đổi thuộc về người dùng.

**Tóm tắt.** Ngưỡng chọn theo kiểm chéo (chọn trên 3 phần, đo trên phần thứ 4, gộp 4 phần) **không vượt ngẫu nhiên trên người chưa từng thấy**: 28/564 trúng, ngẫu nhiên 25
(20-32), P 0,32, báo nhầm 1,71 mỗi 10 phút sạch. Diễn viên 12/301 (ngẫu nhiên 16, P 0,88); sinh viên thật 16/263 (ngẫu nhiên 9, P 0,065, báo nhầm 0,76).
Phương án A hiện tại trên cùng 24 người: 68/564 (ngẫu nhiên 51, P 0,015, báo nhầm 3,39) nhưng 11 trong 17 lần "vượt ngẫu nhiên" của nó nằm ở 5 người đã dùng để chỉnh nó.
Luật cũ của trình duyệt: 216/564 (ngẫu nhiên 187, P 0,005, báo nhầm 5,57); ở sinh viên thật 103/263 (ngẫu nhiên 98,5, P 0,33, báo nhầm 7,92).
Kiểm chéo **giảm báo nhầm một nửa** (3,39 xuống 1,71; sinh viên thật 1,52 xuống 0,76) **bằng cách bỏ gần hết số trúng** (68 xuống 28; sinh viên thật 23 xuống 16): nó không tìm được ngưỡng nào vừa
im vừa bắt được. Bỏ `subject21`-`24` (nhãn nghi thiếu) thì ước lượng ngoài-phần là 38/485, ngẫu nhiên 21, P 0,015, báo nhầm 0,95, **nhưng phương án A trên 20 người đó cũng 44/485, ngẫu nhiên 26,5,
P 0,015, báo nhầm 1,29**: chỉnh theo người không thêm khả năng bắt, chỉ bớt vài báo nhầm.

### Cách làm

- **Kiểm chéo 4 phần theo người**, hạt giống 20261129 (`make_folds`), phân tầng để mỗi phần có cả diễn viên lẫn sinh viên thật (diễn viên: 1-9, 17, 20-24; sinh viên thật: 10-16, 18, 19):

  | phần | người (6 mỗi phần) | diễn viên / thật |
  |---|---|---|
  | 0 | 9, 13, 16, 20, 22, 23 | 4 / 2 |
  | 1 | 2, 7, 8, 11, 19, 24 | 4 / 2 |
  | 2 | 1, 3, 4, 6, 10, 18 | 4 / 2 |
  | 3 | 5, 12, 14, 15, 17, 21 | 3 / 3 |

  5 người từng dùng để chỉnh phương án A (1, 2, 3, 10, 11) nay chỉ là 5 người trong 24; khi họ nằm trong phần kiểm thì cấu hình chọn không thấy họ.
- **Mục tiêu (Claude chọn).** Trên các phần học: cực đại **số trúng thừa = số trúng - trung vị mức ngẫu nhiên** (dời vòng, đúng phương pháp của `metrics.chance`; cùng 200 lần dời cho mọi cấu hình),
  với ràng buộc **đợt được tính nhầm <= 1,0 mỗi 10 phút sạch**, gộp trên các phần học. Hoà: ít đợt nhầm hơn; rồi ít núm đổi so với A hơn; rồi thứ tự lưới.
- **Lưới** (55 062 cấu hình = 46 x 21 x 19 x 3; mỗi loại đợt là một thành phần độc lập nên mỗi lựa chọn chỉ cần chạy luật một lần, `decomposition_check` xác nhận ghép lại đúng bằng `detect`: 12 cấu hình x 24 video, 0 lệch; dòng điện thoại thưa mỗi khung thứ 4, pha `oa`):

  | thành phần | núm quét | số lựa chọn |
  |---|---|---|
  | `gaze_away` | `gaze_enter_s` 3/5/8 x `eye_h_thresh`+`eye_v_thresh` (đổi cùng nhau) 0,35/0,4/0,5/0,6/9 x `gaze_yaw_deg` 28/35/45, thêm "tắt" | 45 + 1 |
  | `phone_detected` | (`phone_k`, `phone_n`) = (2,3)/(3,3)/(3,4)/(4,4) x `phone_min_score` 0,5/0,6/0,7/0,8/0,9, thêm "tắt" | 20 + 1 |
  | `multiple_faces` | `multi_face_min_s` 2/5/10 x `static_face_move_rel` 0,05/0,1/0,2 x `static_face_s` 15/30, thêm "tắt" | 18 + 1 |
  | `face_absent` | không tính (A) / tính với `face_absent_s` 5 / 15 | 3 |

  Mặc định A có mặt trong mọi thành phần. "Tắt" là phép đo (loại đợt đó có đáng giữ không), không phải cờ sản phẩm; không phần nào chọn "tắt". Không quét: `gaze_pitch_deg`, `face_min_h/score`, `gaze_baseline_s`, `static_max_moves` v.v.
- Kiểm tra lại công cụ: phương án A cho đúng 15/93 và 0,68 nhầm (5 người) và 53/471 và 4,12 nhầm (19 người) như `replay` 29/11; mức ngẫu nhiên 47 so với 46 do cách rút dời khác nhau (cùng phân phối, khác thứ tự rút);
  luật cũ 200/471, 6,16 nhầm đúng như cũ. (Cả hai lần đo dùng cache đặc trưng "dày" thưa xuống như `brain_eval`.)

### Ước lượng ngoài-phần (gộp 4 phần), 24 người

| cấu hình | nhóm | trúng / tổng | ngẫu nhiên (p10-p90) | trúng thừa | P | nhầm (đợt) | nhầm / 10 phút sạch |
|---|---|---|---|---|---|---|---|
| **chỉnh theo kiểm chéo** (ngoài-phần) | tất cả | **28/564** | 25 (20-32) | **+3** | **0,32** | 48 | **1,71** |
| | diễn viên | 12/301 | 16 (11-20) | -4 | 0,88 | 39 | 2,42 |
| | sinh viên thật | 16/263 | 9 (6-14) | +7 | 0,065 | 9 | 0,76 |
| phương án A hiện tại | tất cả | 68/564 | 51 (42-59) | +17 | 0,015 | 95 | 3,39 |
| | diễn viên | 45/301 | 37 (30-44) | +8 | 0,095 | 77 | 4,77 |
| | sinh viên thật | 23/263 | 13 (9-18) | +10 | 0,04 | 18 | 1,52 |
| luật cũ trình duyệt (bản trung thành) | tất cả | 216/564 | 187 (175-204) | +29 | 0,005 | 156 | 5,57 |
| | diễn viên | 113/301 | 90 (82-97) | +23 | 0,005 | 62 | 3,84 |
| | sinh viên thật | 103/263 | 98,5 (86-110) | +4,5 | 0,33 | 94 | 7,92 |

Phương án A và luật cũ không có tham số học nên số "gộp 4 phần" của chúng bằng số trên cả 24 người. **Phần của phương án A không phải ngoài-mẫu**: trên 5 người đã dùng để chỉnh nó, +11
(15 so với 4); trên 19 người còn lại, +6 (53 so với 47, P 0,17). Luật cũ: 16/93 trên 5 người, 200/471 trên 19 người (+31,5, P 0,005, báo nhầm 6,16).

Từng phần (cấu hình chọn trên 3 phần kia; "học" = số trúng thừa và báo nhầm / 10 phút ngay trên phần học, "kiểm" = trên phần giữ lại):

| phần | cấu hình chọn (cái khác mặc định) | học: trúng thừa, nhầm/10 phút | kiểm: trúng / ngẫu nhiên | kiểm: nhầm/10 phút | A trên phần này: trúng / ngẫu nhiên, nhầm/10 phút |
|---|---|---|---|---|---|
| 0 | gaze vào 3 s, mắt 0,5; phone (2,3) điểm 0,7; multi min 5 s, move 0,1 | +15, 0,95 | 2/120 / 3 | 1,39 | 16 / 16, 3,91 |
| 1 | gaze mắt 0,5; phone (3,4); multi min 10 s | +17, 0,96 | 10/129 / 10 | 4,55 | 12 / 11, 5,69 |
| 2 | gaze vào 3 s, mắt 0,5, yaw 35; phone (2,3) điểm 0,7; multi min 10 s | +13, 0,89 | 4/180 / 3 | 0,45 | 14 / 6, 0,60 |
| 3 | gaze vào 8 s; phone (3,3) điểm 0,8; multi min 5 s, static 15 s | +7, 0,53 | 12/135 / 8 | 0,83 | 26 / 18, 3,46 |

Đọc bảng này.

- **Trúng thừa trên phần học là +7 đến +17, trên phần kiểm là -1 đến +4 (tổng +3).** Ngưỡng tìm trên 18 người "học" thuộc về 18 người đó: đó là lý do ở 5 người trước đây cũng thế (+11 in-sample, +6 held-out với A).
- **Cấu hình chọn không ổn định giữa các phần**: bốn phần chọn bốn bộ gaze khác nhau, ba bộ điện thoại khác nhau, ba bộ `multiple_faces` khác nhau. Điều **chung** cho cả 8 lần chọn (4 chính + 4 bỏ 21-24): `multi_face_min_s` >= 5 s (không phải 2 s) và
  không tính `face_absent` (8/8); 6/8 giữ `gaze_yaw_deg` 28; 6/8 đưa ngưỡng mắt lên 0,5-0,6. `gaze_enter_s` và bộ điện thoại không đồng nhất.
- **Ràng buộc "nhầm <= 1,0" trên phần học không chuyển sang phần kiểm**: học 0,53-0,96, kiểm 0,45-4,55 (gộp 1,71). Phần 1 có `subject24`; 25 trong 28 đợt nhầm của phần đó thuộc diễn viên.
  Nghĩa là 1,0 chỉ đúng cho người đã thấy.
- **Cấu hình chọn trên cả 24 người** (dùng để đề xuất; nhớ ước lượng ngoài-phần ở trên là của **quy trình** này, không phải của chính cấu hình):

  | núm | đề xuất | A hiện tại |
  |---|---|---|
  | `multi_face_min_s` | **5,0** | 2,0 |
  | `static_face_s` | **15,0** | 30,0 |
  | `static_face_move_rel` | **0,1** | 0,05 |
  | `phone_k`, `phone_n` | **4, 4** | 3, 3 |
  | `eye_h_thresh`, `eye_v_thresh` | **0,5** | 0,4 |

  còn lại như A (`gaze_enter_s` 5, `gaze_yaw_deg` 28, `phone_min_score` 0,5, không tính `face_absent`). Trên chính 24 người dùng để chọn: 36/564, ngẫu nhiên 20 (14-27), +16, P 0,015, nhầm 0,96 (diễn viên 20/301, +8, 1,36; thật 16/263, +8, 0,42):
  **lạc quan**, so với +3 ngoài-phần. Chỉ 1/4 phần chọn cùng bộ `gaze` với nó và 0/4 cùng bộ điện thoại hay `multiple_faces`.

### Nhạy cảm: bỏ `subject21`-`24` (nhãn nghi thiếu), 20 người

Cùng quy trình, cùng 4 phần (bỏ 4 người đó), chọn lại từ đầu trên các người còn lại.

| cấu hình | nhóm | trúng / tổng | ngẫu nhiên (p10-p90) | trúng thừa | P | nhầm / 10 phút sạch |
|---|---|---|---|---|---|---|
| **chỉnh theo kiểm chéo** (ngoài-phần) | tất cả | **38/485** | 21 (14-27) | **+17** | **0,015** | **0,95** |
| | diễn viên | 17/222 | 10 (6-14) | +7 | 0,015 | 0,79 |
| | sinh viên thật | 21/263 | 11 (7-16) | +10 | 0,035 | 1,10 |
| phương án A hiện tại | tất cả | 44/485 | 26,5 (20-34) | +17,5 | 0,015 | 1,29 |
| | diễn viên | 21/222 | 13 (8-17) | +8 | 0,025 | 1,06 |
| | sinh viên thật | 23/263 | 13 (9-18) | +10 | 0,04 | 1,52 |
| luật cũ trình duyệt | tất cả | 145/485 | 124 (111-139) | +21 | 0,03 | 4,95 |
| | diễn viên | 42/222 | 26 (20-33) | +16 | 0,005 | 1,85 |
| | sinh viên thật | 103/263 | 98,5 (86-110) | +4,5 | 0,33 | 7,92 |

- **Bỏ 4 video đó thì có tín hiệu**: +17 (P 0,015) ngoài-phần, ở cả diễn viên và sinh viên thật. Nhưng **phương án A cũng +17,5 trên cùng 20 người** (và báo nhầm cao hơn: 1,29 so với 0,95). Chỉnh theo kiểm chéo
  không bắt thêm khoảng nào; chỉ bớt 8 đợt nhầm (30 xuống 22). Phần của A chịu ảnh hưởng của 5 người đã chỉnh nó (11 trong 17,5), nên so sánh này nghiêng có lợi cho A; dù vậy trên phần 2 (có `subject1`, `3`, `10`) cả hai cấu hình
  cho đúng 14/180, tức tín hiệu dựa nhiều vào vài người.
- **Cấu hình chọn trên 20 người**: `multi_face_min_s` 5,0; `phone_k`/`phone_n` 4/4; `eye_h_thresh`/`eye_v_thresh` 0,6; `gaze_enter_s` 3,0; còn lại như A. Trên 20 người dùng để chọn: 37/485, ngẫu nhiên 16, +21, P 0,01, nhầm 0,52. Ổn định hơn: 2/4 phần cùng bộ `gaze` và cùng bộ điện thoại, 4/4 cùng bộ `multiple_faces`.
- So hai bảng: sự khác biệt giữa "không vượt ngẫu nhiên" (24 người) và "vượt ngẫu nhiên" (20 người) **nằm hết ở 4 video nhãn nghi thiếu**: chúng chiếm 79 khoảng nhãn, 48 trong 280 phút sạch, và 65 trong 95 đợt nhầm của A (13,6 mỗi 10 phút sạch ở 4 video đó). Chưa ai xem lại các đợt đó, nên không biết đó là báo nhầm hay hành vi thật chưa gán nhãn.

### Bộ não rủi ro với cấu hình đề xuất (cả 24 người, `brain_eval`, pha `oa`, đoạn 1 và 5 phút)

**Cấu hình đề xuất được chọn trên chính 24 video này, nên phần này là trong-mẫu, không phải ngoài-phần.** Lấy cùng 24 video chạy với phương án A để so.

| đoạn | nhóm | `high` khi sạch: đề xuất / A | medium+ khi sạch: đề xuất / A | medium+ khi có gian lận (ngẫu nhiên p90, P): đề xuất | A |
|---|---|---|---|---|---|
| 1 phút | tất cả (sạch 182, gian lận 237) | **2/182** / 7/182 | 10/182 / 26/182 | 23/237 (19, p90 22, **P 0,10**) | 38/237 (34, p90 39, P 0,21) |
| 1 phút | diễn viên (103 / 134) | 2/103 / 7/103 | 8/103 / 19/103 | 12/134 (12, p90 15, P 0,60) | 24/134 (25, p90 29, P 0,74) |
| 1 phút | sinh viên thật (79 / 103) | 0/79 / 0/79 | 2/79 / 7/79 | 11/103 (7, p90 9, **P 0,03**) | 14/103 (10, p90 12, P 0,015) |
| 5 phút | tất cả (sạch 9, gian lận 77) | 1/9 / 2/9 | 1/9 / 3/9 | 20/77 (19, p90 20, P 0,26) | 32/77 (31, p90 33, P 0,49) |

(5 phút: chỉ 9 đoạn sạch, 2 của sinh viên thật: các tỉ lệ ở dòng này gần như không mang thông tin.)

- Cấu hình chỉnh làm bộ não **yên hơn** (`high` khi sạch 7 xuống 2; medium+ khi sạch 26 xuống 10) nhưng **không bắt thêm**: medium+ khi có gian lận 23/237 ngẫu nhiên 19 (P 0,10); chỉ sinh viên thật còn dấu hiệu (11 so với 7, P 0,03).
  Hai `high` nhầm còn lại đều là R1 điện thoại ở diễn viên.
- **`phone_detected` nhầm mỗi phút sạch** (đúng định nghĩa mục 3 ở trên, 24 người, 280 phút sạch): cấu hình đề xuất **0,089** (25 đợt; diễn viên 0,130 = 21 đợt trong 161 phút; sinh viên thật **0,034** = 4 đợt trong 119 phút);
  phương án A 0,143 (40 đợt; diễn viên 0,198; sinh viên thật 0,067). Ngoại suy Poisson cho buổi sạch 30 phút (luật "2 điện thoại trong 5 phút"): P(`high`) sinh viên thật **12 %** (A 35 %), diễn viên 72 % (A 91 %).
  Diễn viên vẫn cao vì `subject24`: 15 trong 25 đợt điện thoại nhầm của cấu hình đề xuất (A: 19 trong 40), rồi `subject23` 2.

### Tác dụng riêng của `multi_face_min_s` 2 s thành 5 s (đo 29/11, `runs/2026-11-29-multiface5.json`, `-multiface5-brain.json`; công cụ `multiface_effect.py`)

Người dùng chốt chỉ đổi núm này (cái duy nhất cả 8 lần chọn của kiểm chéo cùng chọn: >= 5 s trong 8/8, đúng 5 s trong 6/8, 10 s trong 2/8). Đây là phương án A so với phương án A chỉ đổi
`multi_face_min_s` 5,0, cùng đặc trưng, cùng bộ dời ngẫu nhiên, pha `oa`. **Trong-mẫu cho núm này** (giá trị chọn khi đã nhìn cả 24 người).

| tập | cấu hình | trúng / tổng | ngẫu nhiên (p90) | trúng thừa | P | nhầm / 10 phút sạch | trong đó `multiple_faces` nhầm |
|---|---|---|---|---|---|---|---|
| 24 người | A | 68/564 | 51 (59) | +17 | 0,015 | 3,39 | 47 |
| | A + 5 s | 61/564 | 42 (50) | +19 | 0,010 | 2,25 | 15 |
| bỏ 21-24 (20 người) | A | 44/485 | 26,5 (34) | +17,5 | 0,015 | 1,29 | 6 |
| | A + 5 s | 42/485 | 23 (29) | +19 | 0,010 | 1,08 | 1 |
| sinh viên thật (9) | A | 23/263 | 13 (18) | +10 | 0,04 | 1,52 | 6 |
| | A + 5 s | 22/263 | 11 (15) | +11 | 0,010 | 1,10 | 1 |
| diễn viên (15) | A | 45/301 | 37 (44) | +8 | 0,095 | 4,77 | 41 |
| | A + 5 s | 39/301 | 31 (38) | +8 | 0,095 | 3,10 | 14 |
| diễn viên, bỏ 21-24 (11) | A | 21/222 | 13 (17) | +8 | 0,025 | 1,06 | 0 |
| | A + 5 s | 20/222 | 12 (17) | +8 | 0,025 | 1,06 | 0 |

Bộ não, đoạn 1 phút, 24 người (A: `runs/2026-11-29-cv-brain-option-a.json`; A + 5 s: `runs/2026-11-29-multiface5-brain.json`):

| nhóm | `high` khi sạch A / A + 5 s | medium+ khi sạch | medium+ khi có gian lận (ngẫu nhiên, p90, P): A | A + 5 s |
|---|---|---|---|---|
| tất cả (182 sạch, 237 gian lận) | 7/182 / **3/182** | 26 / 25 | 38 (34, 39, 0,21) | 37 (33, 38, 0,22) |
| diễn viên | 7/103 / 3/103 | 19 / 18 | 24 (25, 29, 0,74) | 23 (24, 28, 0,74) |
| sinh viên thật | 0/79 / 0/79 | 7 / 7 | 14 (10, 12, 0,015) | 14 (10, 12, 0,015) |

Đọc: **5 s cắt báo nhầm `multiple_faces` từ 47 xuống 15 (24 người; sinh viên thật 6 xuống 1)**, tổng nhầm 3,39 xuống 2,25 mỗi 10 phút, `high` nhầm của bộ não 7 xuống 3 (4 `high` do `multiple_faces` biến mất, còn 1),
**mất 7 trong 68 lần trúng** (6 ở diễn viên, 1 ở sinh viên thật; bỏ 21-24 chỉ mất 2), trúng thừa không giảm (+19 so với +17) vì mức ngẫu nhiên cũng giảm. Ở đoạn 1 phút, medium+ khi có gian lận không đổi (37 so với 38).
Còn tồn tại: 15 đợt `multiple_faces` nhầm (14 ở diễn viên) và `phone_detected` không đổi. Giới hạn: giá trị chọn trên chính các video này; tác dụng ở sinh viên thật dựa trên 6 so với 1 đợt nhầm.

### Giới hạn

- **Loại OEP chỉ là số**, chưa biết loại nào là điện thoại hay người thứ hai; **không có sự kiện trình duyệt** (chuyển tab, dán, đổi thiết bị) nên các luật đọc chúng không chạy.
- **Cỡ mẫu nhỏ ở mỗi phần**: 6 người, 120-180 khoảng nhãn mỗi phần; trúng ở mỗi phần chỉ là vài đến vài chục. P của từng phần không dùng để quyết định; chỉ số gộp 4 phần có ý nghĩa hơn nhưng cũng chỉ là 564 khoảng của 24 người (9 sinh viên thật).
- **Chất lượng nhãn `subject21`-`24`**: nghi thiếu nhãn (chiếm phần lớn đợt nhầm); kết quả đổi hẳn khi bỏ chúng (+3 so với +17). Chưa xem lại bằng mắt người.
- **Chọn từ 55 062 cấu hình**: trúng thừa trên phần học là cực đại của một số lớn phép thử, nên lạc quan; chính phần kiểm chéo là số chống lại điều đó. Cấu hình cuối chọn trên cả 24 người chưa được kiểm trên ai: ước lượng ngoài-phần là của quy trình chọn, không phải của chính cấu hình.
- **Ràng buộc 1,0 nhầm/10 phút** (Claude chọn) quyết định hầu hết kết quả: nó ép chọn ngưỡng chặt, nên mất số trúng. Chưa thử mức ràng buộc khác (2,0, 3,0) hay mục tiêu khác (F1, hay đếm đợt trong bài thi dài).
- **Phương án A một phần là trong-mẫu** (5 trong 24 người), nên so với A trên cả 24 người nghiêng có lợi cho A; con số công bằng cho A là 53/471 trên 19 người held-out (+6, P 0,17).
- **Mức ngẫu nhiên**: 200 lần dời, cùng bộ dời cho mọi cấu hình, riêng cho từng video (không bằng từng bit với lần rút của `replay`; cùng phân phối). P không hiệu chỉnh cho nhiều bảng.
- Pha `oa`; các pha khác (`interview`, `screening`) không đo ở đây. Đợt `gaze_down_sustained` không tính ở `oa`.
- Không đo độ trễ, CPU hay ảnh hưởng của hạ tần số; tất cả đọc từ cache đặc trưng đã có.

**Kết luận một dòng.** Trên người chưa thấy, ngưỡng chỉnh theo kiểm chéo không bắt được gian lận hơn ngẫu nhiên (+3/564, P 0,32), chỉ làm yên hơn phương án A (nhầm 1,71 so với 3,39 mỗi 10 phút);
phần có tín hiệu (+17, P 0,015 khi bỏ 4 video nhãn nghi thiếu) thì phương án A hiện tại cũng đã có (+17,5), nên **không có lý do số liệu để đổi ngưỡng ngoài mục đích bớt báo nhầm**. Điều duy nhất ổn định ở cả 8 lần chọn là `multi_face_min_s` >= 5 s (và
`face_absent` luôn được giữ không tính, như A); tác dụng riêng của `multi_face_min_s` chưa được tách ra đo.

## Bộ não với luật chặt của người dùng (30/11 và 01/12), đo 01/12

**Luật mới:** ở phase 1 và 3, 1 lần chuyển tab là `high`; ở mọi phase, 1 đợt nhiều khuôn mặt hoặc 1 đợt màn hình phụ là `high`
(trước: `multiple_faces` >= 5 s là `medium`, 3 đợt mới `high`; chuyển tab theo cụm 3/6 trong 5 phút).

**Đo gì được trên OEP:** OEP không có sự kiện trình duyệt, nên **chuyển tab và màn hình phụ không đo được ở đây**. Phép đo chỉ cho
thấy tác dụng của luật nhiều khuôn mặt mới trên đợt `multiple_faces` của server (phương án A, `multi_face_min_s` 5 s như sản phẩm).
Luật "đợt phải dài ≥ 3 s mới `high`" (người dùng, 01/12, sau lần đo này) **không đổi các số dưới đây**: đợt của server luôn dài ≥ 5 s.
Luật đó chỉ hạ các đợt ngắn mà chỉ trình duyệt thấy, thứ OEP không có.

**Thiết lập:** công cụ `brain_eval`, 24 người, pha `oa`, đoạn 1 và 5 phút, 200 lần dời ngẫu nhiên (hạt giống 1), cùng cache đặc trưng
"dày" như các lần 29/11. Luật cũ chạy lại trên đúng thiết lập này để so (commit `4395afc` = main trước PR #41); luật mới ở `7c0492e`.
Số liệu: `runs/2026-12-01-brain-old-same-setup.json`, `runs/2026-12-01-brain-strict.json`. Chỉ số đếm. Pha `interview` cho đúng cùng số.

| đoạn | nhóm | `high` khi sạch: cũ → mới | medium+ khi sạch | `high` khi có gian lận: cũ → mới | medium+ khi có gian lận (ngẫu nhiên, P): cũ → mới |
|---|---|---|---|---|---|
| 1 phút | tất cả (sạch 182, gian lận 237) | 3 → **10** | 25 → 25 | 11 → **22** | 37 (33, 0,22) → 38 (34, 0,20) |
| 1 phút | diễn viên (103 / 134) | 3 → 8 | 18 → 18 | 8 → 15 | 23 → 23 |
| 1 phút | sinh viên thật (79 / 103) | 0 → **2** | 7 → 7 | 3 → **7** | 14 (10, 0,015) → 15 (10, **0,01**) |
| 5 phút | tất cả (sạch 9, gian lận 77) | 1 → 2 | 3 → 3 | 10 → 21 | 32 → 33 |

Đọc:

- **medium+ gần như không đổi** (đợt nhiều khuôn mặt >= 5 s đã là `medium` từ trước); luật mới chỉ **đẩy các đợt đó lên `high`**.
  Vì vậy `high` tăng gấp đôi ở cả đoạn gian lận (11 → 22) lẫn đoạn sạch (3 → 10). Tỉ lệ `high`: gian lận 9,3 %, sạch 5,5 %.
  Sinh viên thật: gian lận 6,8 % (7/103), sạch 2,5 % (2/79). Chưa có mức ngẫu nhiên cho riêng `high` (công cụ chỉ tính cho medium+).
- **8 trong 10 đoạn `high` nhầm (1 phút) có `multiple_faces`, 6 trong số đó ở diễn viên `subject21`-`23`** (nhãn nghi thiếu, xem mục
  kiểm chéo); 3 đoạn có `phone_detected` (`subject23`, `subject24`), một đoạn có cả hai. Ở sinh viên
  thật: `subject11` giây 0-60 là **đợt trúng thật** nằm trong đoạn "sạch" vì các khoảng nhãn ở đó ngắn hơn 5 s (đã ghi ở mục 29/11);
  `subject14` giây 420-480 là 1 nhầm thật.
- **Ngoại suy cho một buổi trung thực** (Poisson, từ số đợt `multiple_faces` nhầm trên thời gian sạch, chỉ là ước lượng thô): sinh viên thật
  1 đợt nhầm trong 119 phút sạch → xác suất ít nhất 1 đợt (tức `high` theo luật mới) **8 % / 22 % / 40 %** cho buổi 10 / 30 / 60 phút;
  bỏ `subject21`-`24`: 1 đợt trong 232 phút → 4 % / 12 % / 23 %; cả 24 người (15 đợt, chủ yếu `subject21`-`24`): 41 % / 80 % / 96 %.
  Cả hai số đầu chỉ dựa trên **1 đợt nhầm**, khoảng tin cậy rất rộng.

**Giới hạn:** chỉ tín hiệu server; trong sản phẩm, đợt nhiều khuôn mặt **của trình duyệt** (mở sau 2 s) cũng làm `high` và chưa đo được ở
đây, nên số `high` nhầm thật có thể cao hơn. Server bỏ được ảnh/poster tĩnh (`server_static`) sau buổi; giữa buổi thì chưa (câu cảnh báo có
ghi chú). Mỗi đoạn được tính như một pha. Các giới hạn chung của OEP ở trên vẫn áp dụng.

## Cách đo

- **Cùng một dòng đặc trưng cho cả hai bên.** Video được giải mã và đo một lần ở 4 khung/giây (điện thoại 1 khung/giây) bằng
  đúng mô hình của server (`features.py`; vòng 1b trích đặc trưng lại từ đầu bằng mô hình ở thư mục `vision_model` và cho kết
  quả như cũ ở mức 1e-5 độ). **Luật cũ** (`baseline.py`: `proctor.js` viết lại bằng Python, mỗi số có dẫn dòng) và **luật mới**
  (`rules.py`, mặc định) cùng đọc dòng đó, nên số đo so **luật**, không so mô hình.
- **Hai bản luật cũ.** Trong `proctor.js`, "không có mặt" là `n === 0` với `n` là số mặt của FaceLandmarker (dòng 219, 227).
  **Bản trung thành** (mặc định từ vòng 1b): không có mặt = bộ mốc không ra tư thế; hai mặt đếm bằng bộ dò mặt BlazeFace điểm >= 0,5.
  **Bản đầu** (vòng 1): mặt do bộ dò HOẶC bộ mốc thấy đều tính là có mặt; bản này làm luật cũ **yên hơn** (ít `gaze_away`) vì khung hình
  mà bộ dò thấy mặt còn bộ mốc thì không (347 khung ở subject1, 225 ở subject11) bị coi là "có mặt". Bản trung thành đúng hơn nhưng cũng không
  chính xác tuyệt đối: bộ mốc phía server chạy trên ảnh đơn, còn ở trình duyệt chạy theo video có bám mặt, có lẽ ít mất mặt hơn. Công
  thức góc cúi cũng khác (xem đầu `baseline.py`).
- **Trúng** = có ít nhất một đợt **được tính** (`counted`) chạm khoảng gian lận trong vòng +-2 s. Đợt không tính (`gaze_down`,
  `low_light`, mặt tĩnh, độ chắc < 0,5) không bao giờ là trúng và không bao giờ là báo nhầm.
- **Mức ngẫu nhiên**: mỗi video, mọi đợt dời cùng một số giây ngẫu nhiên (dời vòng tròn, từ 60 s đến độ dài video - 60 s), chấm lại;
  lặp 200 lần (hạt giống 1); tổng trúng theo nhóm. P = (1 + số lần dời cho trúng >= thật) / 201, nên không bao giờ bằng 0 (nhỏ nhất
  0,005). Không hiệu chỉnh cho việc thử nhiều giá trị trong bảng quét.
- **Báo nhầm** = đợt được tính không chạm khoảng nào của `gt.txt` (mở rộng 2 s), trên **thời gian "sạch"** = phần video ngoài các
  khoảng gian lận (cũng mở rộng 2 s). Tỉ lệ = số đợt / 10 phút sạch.
- **Độ trễ** (vòng 1b) = giờ bắt đầu của đợt sớm nhất chạm khoảng trừ giờ bắt đầu khoảng, **chặn dưới ở 0** (đợt đã chạy sẵn từ
  trước khoảng tính là 0); lấy số giữa. Vòng 1 báo độ lệch **có dấu** và giá trị tuyệt đối trong ngoặc; hai cách không so được.
- Pha đo: `oa` (nhìn xuống kéo dài **không** tính, vì gõ phím cũng nhìn xuống). Dòng "what-if" tính thêm `gaze_down` và
  `gaze_down_sustained`. Pha `interview` như hiện tại chỉ tính `gaze_down_sustained`.
- Tên loại OEP: `READ_ME.txt` không nêu ý nghĩa các số 1, 2, 3, 5, 6 và không đọc được bài báo từ máy này, nên bảng ghi **"type N"**.
  Suy đoán từ dữ liệu (chưa xác nhận): type 5 hợp với điện thoại / thiết bị (chỉ `phone_detected` thấy, 5/8, một người), type 1 hợp với
  nhìn xuống sách / giấy (10/16 khoảng có `gaze_down`).

## Các chỗ cần đọc trước khi tin các số

1. **Chỉ có 5 người** (3 diễn viên: subject 1, 2, 3; 2 sinh viên thật: subject 10, 11), 89 phút video, 59 phút "sạch". Số khoảng mỗi
   loại rất ít (type 5: 8 khoảng, **cả 8 đều của subject1**; type 6: 5). Các con số là chỉ dấu.
2. **Diễn viên không phải ứng viên thật.** Ở sinh viên thật, `gt.txt` chỉ có những lần giám thị **gợi ra** gian lận, nên thời gian "sạch"
   có thể chứa hành vi đáng nghi chưa gán nhãn (cầm điện thoại, rời khung hình): "báo nhầm" ở đó là **giới hạn trên**. Không xem khung hình để kiểm.
3. **Chỉ có webcam** (`*1.avi`), không có camera đeo mắt kính, không có poster trong OEP, không có `recording_gap` thật. Âm thanh chưa đo.
4. **Các giá trị đề xuất được chọn trên chính 5 người này** (in-sample), chưa có tập kiểm riêng.
5. Mức ngẫu nhiên giữ nguyên số và độ dài đợt; nó trả lời "đặt các đợt này bừa thì trúng bao nhiêu khoảng", không trả lời đợt nào đúng.

## Vòng 1b (27/11/2026, commit `8921b3c`): cùng 5 video, có mức ngẫu nhiên

Subject 1, 2, 3 (diễn viên), 10, 11 (sinh viên thật). Pha `oa`, hồ sơ `standard`, dung sai 2 s. Kết quả đầy đủ (JSON, chỉ số):
`runs/2026-11-27-b-mac-dinh.json` (mặc định, có quét), `runs/2026-11-27-b-de-xuat.json`, `runs/2026-11-27-b-phone-k3.json`,
`runs/2026-11-27-b-phong-van.json`, `runs/2026-11-27-cpu.json`.

```bash
(ulimit -v 8000000; .venv/bin/python -m evaluation.proctor_video.replay --oep ~/datasets/oep --subjects 1,2,3,10,11 \
   --models <vision_model> --cache <cache> --scratch <scratch> --out runs/2026-11-27-b-mac-dinh.json --sweep ...)
```

### Bảng chính: cũ so với mới (mặc định), kèm mức ngẫu nhiên và nguồn của từng lần trúng

```text
## all: subject1, subject2, subject3, subject10, subject11
gt intervals per type: {'1': 16, '2': 53, '3': 11, '5': 8, '6': 5}; honest time 3553 s
|  | all | type 1 | type 2 | type 3 | type 5 | type 6 | all >=5 s | false/10 min | median delay s |
|---|---|---|---|---|---|---|---|---|---|
| old (proctor.js port, faithful: landmarker presence) | 16/93 | 3/16 | 13/53 | 0/11 | 0/8 | 0/5 | 11/67 | 3.38 | 1.88 |
| old (first port: detector face counts as present) | 11/93 | 0/16 | 11/53 | 0/11 | 0/8 | 0/5 | 7/67 | 2.20 | 1.76 |
| new (server rules) | 28/93 | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 19/67 | 5.07 | 0.00 |
| what-if: new + gaze_down counted | 43/93 | 11/16 | 19/53 | 4/11 | 5/8 | 4/5 | 33/67 | 5.91 | 0.28 |
false events by kind: old {'gaze_away': 20}; old first port {'gaze_away': 13}; new {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10}
chance level of the recall: events shifted at random (200 draws per variant)
| variant | real hits | chance median (p10-p90) | P(chance >= real) |
|---|---|---|---|
| old (faithful) | 16/93 | 18 (13-25) | 0.771 |
| old (first port) | 11/93 | 11 (8-16) | 0.622 |
| new | 28/93 | 21 (16-25) | 0.05 |
| what-if new + gaze_down | 43/93 | 33 (27-41) | 0.05 |
new, per kind: face_absent: 25 counted events, 17 false, hits 6 intervals; gaze_away: 5 counted events, 3 false, hits 1 intervals; multiple_faces: 2 counted events, 0 false, hits 6 intervals; phone_detected: 25 counted events, 10 false, hits 16 intervals
hits by the kinds that produced them, old: type 1: {'gaze_away': 3}; type 2: {'gaze_away': 7, 'multiple_faces': 6}
hits by the kinds that produced them, new: type 1: {'phone_detected': 3}; type 2: {'face_absent': 5, 'face_absent+phone_detected': 1, 'multiple_faces': 6, 'phone_detected': 6}; type 3: {'phone_detected': 1}; type 5: {'phone_detected': 5}; type 6: {'gaze_away': 1}

## actor: subject1, subject2, subject3
gt intervals per type: {'1': 13, '2': 11, '3': 11, '5': 8, '6': 5}; honest time 1729 s
|  | all | type 1 | type 2 | type 3 | type 5 | type 6 | all >=5 s | false/10 min | median delay s |
|---|---|---|---|---|---|---|---|---|---|
| old (proctor.js port, faithful: landmarker presence) | 7/48 | 3/13 | 4/11 | 0/11 | 0/8 | 0/5 | 4/34 | 1.74 | 0.00 |
| old (first port: detector face counts as present) | 4/48 | 0/13 | 4/11 | 0/11 | 0/8 | 0/5 | 2/34 | 0.00 | 0.00 |
| new (server rules) | 13/48 | 2/13 | 4/11 | 1/11 | 5/8 | 1/5 | 7/34 | 1.39 | 0.00 |
| what-if: new + gaze_down counted | 27/48 | 10/13 | 4/11 | 4/11 | 5/8 | 4/5 | 20/34 | 2.43 | 0.00 |
false events by kind: old {'gaze_away': 5}; old first port {}; new {'gaze_away': 2, 'phone_detected': 2}
chance level of the recall: events shifted at random (200 draws per variant)
| variant | real hits | chance median (p10-p90) | P(chance >= real) |
|---|---|---|---|
| old (faithful) | 7/48 | 5 (3-10) | 0.318 |
| old (first port) | 4/48 | 0 (0-1) | 0.005 |
| new | 13/48 | 5 (3-8) | 0.005 |
| what-if new + gaze_down | 27/48 | 18 (12-23) | 0.03 |
new, per kind: gaze_away: 4 counted events, 2 false, hits 1 intervals; multiple_faces: 1 counted events, 0 false, hits 4 intervals; phone_detected: 7 counted events, 2 false, hits 8 intervals
hits by the kinds that produced them, old: type 1: {'gaze_away': 3}; type 2: {'multiple_faces': 4}
hits by the kinds that produced them, new: type 1: {'phone_detected': 2}; type 2: {'multiple_faces': 4}; type 3: {'phone_detected': 1}; type 5: {'phone_detected': 5}; type 6: {'gaze_away': 1}

## real: subject10, subject11
gt intervals per type: {'1': 3, '2': 42, '3': 0, '5': 0, '6': 0}; honest time 1824 s
|  | all | type 1 | type 2 | type 3 | type 5 | type 6 | all >=5 s | false/10 min | median delay s |
|---|---|---|---|---|---|---|---|---|---|
| old (proctor.js port, faithful: landmarker presence) | 9/45 | 0/3 | 9/42 | - | - | - | 7/33 | 4.93 | 9.28 |
| old (first port: detector face counts as present) | 7/45 | 0/3 | 7/42 | - | - | - | 5/33 | 4.28 | 9.28 |
| new (server rules) | 15/45 | 1/3 | 14/42 | - | - | - | 12/33 | 8.55 | 3.00 |
| what-if: new + gaze_down counted | 16/45 | 1/3 | 15/42 | - | - | - | 13/33 | 9.21 | 1.76 |
false events by kind: old {'gaze_away': 15}; old first port {'gaze_away': 13}; new {'face_absent': 17, 'gaze_away': 1, 'phone_detected': 8}
chance level of the recall: events shifted at random (200 draws per variant)
| variant | real hits | chance median (p10-p90) | P(chance >= real) |
|---|---|---|---|
| old (faithful) | 9/45 | 13 (9-18) | 0.96 |
| old (first port) | 7/45 | 11 (7-17) | 0.96 |
| new | 15/45 | 15 (11-21) | 0.527 |
| what-if new + gaze_down | 16/45 | 15 (12-22) | 0.493 |
new, per kind: face_absent: 25 counted events, 17 false, hits 6 intervals; gaze_away: 1 counted events, 1 false, hits 0 intervals; multiple_faces: 1 counted events, 0 false, hits 2 intervals; phone_detected: 18 counted events, 8 false, hits 8 intervals
hits by the kinds that produced them, old: type 2: {'gaze_away': 7, 'multiple_faces': 2}
hits by the kinds that produced them, new: type 1: {'phone_detected': 1}; type 2: {'face_absent': 5, 'face_absent+phone_detected': 1, 'multiple_faces': 2, 'phone_detected': 6}
```

```text
## per video: recall (all intervals) and false events per 10 min, old (faithful) | new
| video | group | min | recall old | recall new | false/10 min old | false/10 min new |
|---|---|---|---|---|---|---|
| subject1 | actor | 14.4 | 5/22 | 10/22 | 5.85 | 2.34 |
| subject2 | actor | 16.0 | 0/7 | 0/7 | 0.00 | 1.76 |
| subject3 | actor | 15.3 | 2/19 | 3/19 | 0.00 | 0.00 |
| subject10 | real | 25.6 | 6/31 | 9/31 | 3.26 | 5.22 |
| subject11 | real | 17.6 | 3/14 | 6/14 | 6.64 | 11.95 |
```

### Đợt nào thấy khoảng nào (kể cả đợt không tính)

```text
## intervals seen by detector kind (counted or not; intervals with an event of that kind within the tolerance)
kinds_old: type 1: {'gaze_away': 3}; type 2: {'gaze_away': 7, 'multiple_faces': 6}
kinds_new: type 1: {'gaze_away': 4, 'gaze_down': 10, 'gaze_down_sustained': 8, 'phone_detected': 3}; type 2: {'face_absent': 6, 'gaze_away': 1, 'gaze_down': 2, 'multiple_faces': 6, 'phone_detected': 7}; type 3: {'gaze_down': 3, 'gaze_down_sustained': 2, 'phone_detected': 1}; type 5: {'phone_detected': 5}; type 6: {'gaze_away': 1, 'gaze_down': 3, 'gaze_down_sustained': 3}
```

`gaze_down` thấy **10/16** khoảng type 1 và `gaze_down_sustained` thấy 8/16, trong khi đợt được tính chỉ trúng 3/16. Tính cả hai
(what-if): 43/93, ngẫu nhiên 33 (27-41), P 0,05; báo nhầm 5,07 -> 5,91. Tức là có tín hiệu, nhưng không mạnh hơn mức ngẫu nhiên nhiều.

### Pha phỏng vấn (chỉ `gaze_down_sustained` được tính, đúng như đã làm)

```text
## all: subject1, subject2, subject3, subject10, subject11
gt intervals per type: {'1': 16, '2': 53, '3': 11, '5': 8, '6': 5}; honest time 3553 s
|  | all | type 1 | type 2 | type 3 | type 5 | type 6 | all >=5 s | false/10 min | median delay s |
|---|---|---|---|---|---|---|---|---|---|
| old (proctor.js port, faithful: landmarker presence) | 16/93 | 3/16 | 13/53 | 0/11 | 0/8 | 0/5 | 11/67 | 3.38 | 1.88 |
| old (first port: detector face counts as present) | 11/93 | 0/16 | 11/53 | 0/11 | 0/8 | 0/5 | 7/67 | 2.20 | 1.76 |
| new (server rules) | 38/93 | 9/16 | 18/53 | 3/11 | 5/8 | 3/5 | 28/67 | 5.07 | 0.00 |
| what-if: new + gaze_down counted | 43/93 | 11/16 | 19/53 | 4/11 | 5/8 | 4/5 | 33/67 | 5.91 | 0.28 |
false events by kind: old {'gaze_away': 20}; old first port {'gaze_away': 13}; new {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10}
chance level of the recall: events shifted at random (200 draws per variant)
| variant | real hits | chance median (p10-p90) | P(chance >= real) |
|---|---|---|---|
| old (faithful) | 16/93 | 18 (13-25) | 0.771 |
| old (first port) | 11/93 | 11 (8-16) | 0.622 |
| new | 38/93 | 28 (22-35) | 0.045 |
| what-if new + gaze_down | 43/93 | 33 (27-41) | 0.05 |
new, per kind: face_absent: 25 counted events, 17 false, hits 6 intervals; gaze_away: 5 counted events, 3 false, hits 1 intervals; gaze_down_sustained: 6 counted events, 0 false, hits 13 intervals; multiple_faces: 2 counted events, 0 false, hits 6 intervals; phone_detected: 25 counted events, 10 false, hits 16 intervals
hits by the kinds that produced them, old: type 1: {'gaze_away': 3}; type 2: {'gaze_away': 7, 'multiple_faces': 6}
hits by the kinds that produced them, new: type 1: {'gaze_down_sustained': 6, 'gaze_down_sustained+phone_detected': 2, 'phone_detected': 1}; type 2: {'face_absent': 5, 'face_absent+phone_detected': 1, 'multiple_faces': 6, 'phone_detected': 6}; type 3: {'gaze_down_sustained': 2, 'phone_detected': 1}; type 5: {'phone_detected': 5}; type 6: {'gaze_away+gaze_down_sustained': 1, 'gaze_down_sustained': 2}
```

Khuyến nghị (nếu có) cho P3 là **chỉ `gaze_down_sustained`** (38/93, +10 so với 28, vẫn 5,07 báo nhầm), không phải cả `gaze_down`
(43/93, +15, 5,91 báo nhầm). Cả hai đều chỉ vượt mức ngẫu nhiên sát (P 0,045 và 0,05). **Không** suy sang OA: người thi OEP không
gõ code còn OA gõ phím nhìn xuống.

### Giá trị đề xuất (in-sample) và cái giá của `phone_k=3`

Lệnh: `--set phone_k=3 --set gaze_enter_s=5 --set eye_h_thresh+eye_v_thresh=0.4 --set face_absent_s=10` (`runs/2026-11-27-b-de-xuat.json`):

```text
## all: subject1, subject2, subject3, subject10, subject11
gt intervals per type: {'1': 16, '2': 53, '3': 11, '5': 8, '6': 5}; honest time 3553 s
|  | all | type 1 | type 2 | type 3 | type 5 | type 6 | all >=5 s | false/10 min | median delay s |
|---|---|---|---|---|---|---|---|---|---|
| old (proctor.js port, faithful: landmarker presence) | 16/93 | 3/16 | 13/53 | 0/11 | 0/8 | 0/5 | 11/67 | 3.38 | 1.88 |
| old (first port: detector face counts as present) | 11/93 | 0/16 | 11/53 | 0/11 | 0/8 | 0/5 | 7/67 | 2.20 | 1.76 |
| new (server rules) | 19/93 | 0/16 | 13/53 | 0/11 | 5/8 | 1/5 | 11/67 | 2.36 | 0.00 |
| what-if: new + gaze_down counted | 28/93 | 6/16 | 13/53 | 1/11 | 5/8 | 3/5 | 20/67 | 2.36 | 1.02 |
false events by kind: old {'gaze_away': 20}; old first port {'gaze_away': 13}; new {'face_absent': 10, 'gaze_away': 1, 'phone_detected': 3}
chance level of the recall: events shifted at random (200 draws per variant)
| variant | real hits | chance median (p10-p90) | P(chance >= real) |
|---|---|---|---|
| old (faithful) | 16/93 | 18 (13-25) | 0.771 |
| old (first port) | 11/93 | 11 (8-16) | 0.622 |
| new | 19/93 | 14 (10-19) | 0.114 |
| what-if new + gaze_down | 28/93 | 20 (15-25) | 0.04 |
new, per kind: face_absent: 14 counted events, 10 false, hits 4 intervals; gaze_away: 2 counted events, 1 false, hits 1 intervals; multiple_faces: 2 counted events, 0 false, hits 6 intervals; phone_detected: 8 counted events, 3 false, hits 8 intervals
hits by the kinds that produced them, old: type 1: {'gaze_away': 3}; type 2: {'gaze_away': 7, 'multiple_faces': 6}
hits by the kinds that produced them, new: type 2: {'face_absent': 4, 'multiple_faces': 6, 'phone_detected': 3}; type 5: {'phone_detected': 5}; type 6: {'gaze_away': 1}

## actor: subject1, subject2, subject3
gt intervals per type: {'1': 13, '2': 11, '3': 11, '5': 8, '6': 5}; honest time 1729 s
|  | all | type 1 | type 2 | type 3 | type 5 | type 6 | all >=5 s | false/10 min | median delay s |
|---|---|---|---|---|---|---|---|---|---|
| old (proctor.js port, faithful: landmarker presence) | 7/48 | 3/13 | 4/11 | 0/11 | 0/8 | 0/5 | 4/34 | 1.74 | 0.00 |
| old (first port: detector face counts as present) | 4/48 | 0/13 | 4/11 | 0/11 | 0/8 | 0/5 | 2/34 | 0.00 | 0.00 |
| new (server rules) | 10/48 | 0/13 | 4/11 | 0/11 | 5/8 | 1/5 | 4/34 | 0.35 | 0.00 |
| what-if: new + gaze_down counted | 19/48 | 6/13 | 4/11 | 1/11 | 5/8 | 3/5 | 13/34 | 0.35 | 0.00 |
false events by kind: old {'gaze_away': 5}; old first port {}; new {'gaze_away': 1}
chance level of the recall: events shifted at random (200 draws per variant)
| variant | real hits | chance median (p10-p90) | P(chance >= real) |
|---|---|---|---|
| old (faithful) | 7/48 | 5 (3-10) | 0.318 |
| old (first port) | 4/48 | 0 (0-1) | 0.005 |
| new | 10/48 | 2 (1-4) | 0.005 |
| what-if new + gaze_down | 19/48 | 8 (5-12) | 0.005 |
new, per kind: gaze_away: 2 counted events, 1 false, hits 1 intervals; multiple_faces: 1 counted events, 0 false, hits 4 intervals; phone_detected: 2 counted events, 0 false, hits 5 intervals
hits by the kinds that produced them, old: type 1: {'gaze_away': 3}; type 2: {'multiple_faces': 4}
hits by the kinds that produced them, new: type 2: {'multiple_faces': 4}; type 5: {'phone_detected': 5}; type 6: {'gaze_away': 1}

## real: subject10, subject11
gt intervals per type: {'1': 3, '2': 42, '3': 0, '5': 0, '6': 0}; honest time 1824 s
|  | all | type 1 | type 2 | type 3 | type 5 | type 6 | all >=5 s | false/10 min | median delay s |
|---|---|---|---|---|---|---|---|---|---|
| old (proctor.js port, faithful: landmarker presence) | 9/45 | 0/3 | 9/42 | - | - | - | 7/33 | 4.93 | 9.28 |
| old (first port: detector face counts as present) | 7/45 | 0/3 | 7/42 | - | - | - | 5/33 | 4.28 | 9.28 |
| new (server rules) | 9/45 | 0/3 | 9/42 | - | - | - | 7/33 | 4.28 | 5.00 |
| what-if: new + gaze_down counted | 9/45 | 0/3 | 9/42 | - | - | - | 7/33 | 4.28 | 5.00 |
false events by kind: old {'gaze_away': 15}; old first port {'gaze_away': 13}; new {'face_absent': 10, 'phone_detected': 3}
chance level of the recall: events shifted at random (200 draws per variant)
| variant | real hits | chance median (p10-p90) | P(chance >= real) |
|---|---|---|---|
| old (faithful) | 9/45 | 13 (9-18) | 0.96 |
| old (first port) | 7/45 | 11 (7-17) | 0.96 |
| new | 9/45 | 12 (7-16) | 0.821 |
| what-if new + gaze_down | 9/45 | 12 (8-16) | 0.871 |
new, per kind: face_absent: 14 counted events, 10 false, hits 4 intervals; multiple_faces: 1 counted events, 0 false, hits 2 intervals; phone_detected: 6 counted events, 3 false, hits 3 intervals
hits by the kinds that produced them, old: type 2: {'gaze_away': 7, 'multiple_faces': 2}
hits by the kinds that produced them, new: type 2: {'face_absent': 4, 'multiple_faces': 2, 'phone_detected': 3}
```

**`phone_k=3` một mình** (`runs/2026-11-27-b-phone-k3.json`): số khoảng trúng giảm **28 -> 21/93**, báo nhầm điện thoại 10 -> 3 (tổng
5,07 -> 3,88). **Cả 7 khoảng mất đều là khoảng chỉ do `phone_detected` bắt được**: type 1 (3), type 3 (1), type 2 (3). `type 5` vẫn 5/8,
nhưng chỉ ở subject1 (một người). Các khoảng mất có thể là trùng hợp (xem phần ngẫu nhiên), nhưng chúng là cái giá, không phải miễn phí.
Phần lớn mức giảm từ 28 xuống 19 của bộ giá trị đề xuất là do `phone_k`, không phải do `face_absent_s`.

```text
## hits lost / gained against the default rules (by interval type: kinds that hit)
subject1: lost {'3:phone_detected': 1}; gained {}
subject2: lost {}; gained {}
subject3: lost {'1:phone_detected': 2}; gained {}
subject10: lost {'1:phone_detected': 1, '2:phone_detected': 1}; gained {}
subject11: lost {'2:phone_detected': 2}; gained {}
```

| Trường | Mặc định | Đề xuất | Bằng chứng (nhớ: in-sample, chưa vượt ngẫu nhiên khi gộp: 19 so với 14, P 0,11) |
|---|---|---|---|
| `phone_k` | 2 | 3 | báo nhầm điện thoại 10 -> 3; **mất 7 khoảng, đều chỉ do điện thoại**; type 5 giữ 5/8 (một người) |
| `gaze_enter_s` | 3,0 | 5,0 | `gaze_away` báo nhầm 3 -> 1, không mất khoảng nào |
| `eye_h_thresh`, `eye_v_thresh` | 0,35 | 0,40 | `gaze_away` báo nhầm 3 -> 1, không mất khoảng nào; 5-10 % khung sạch vượt 0,35 |
| `face_absent_s` | 5,0 | 10,0 | `face_absent` báo nhầm 17 -> 10, mất 2 khoảng; **cần người xem trước vì chưa biết "mất mặt" là thật hay do cúi** |
| tính `gaze_down_sustained` ở P3 | (đã tính) | giữ | xem trên |

Tóm tắt: báo nhầm 5,07 -> 2,36 trên 10 phút (cũ trung thành 3,38; cũ bản đầu 2,20); khoảng trúng 19/93 (ngẫu nhiên 14), riêng sinh viên thật
9/45 (ngẫu nhiên 12). Giá trị đề xuất là cách **giảm ồn**, không phải cách tăng phát hiện đã được chứng minh.

## Quét ngưỡng (luật mới, gộp 5 video; `*` là mặc định; cột "chance" = trung vị ngẫu nhiên và P của tổng trúng)

Các số trúng / báo nhầm giống hệt vòng 1; vòng 1b chỉ thêm cột ngẫu nhiên. P không hiệu chỉnh cho việc thử nhiều giá trị.

```text
## sweep eye_h_thresh+eye_v_thresh=0.25,0.3,0.35,0.4,0.5,0.6,9 (new rules; pooled over all videos)
| value | all | chance median (P) | type 1 | type 2 | type 3 | type 5 | type 6 | false/10 min | false by kind |
|---|---|---|---|---|---|---|---|---|---|
| 0.25 | 33/93 | 30 (0.299) | 6/16 | 20/53 | 1/11 | 5/8 | 1/5 | 8.11 | {'face_absent': 17, 'gaze_away': 21, 'phone_detected': 10} |
| 0.3 | 29/93 | 25 (0.169) | 4/16 | 18/53 | 1/11 | 5/8 | 1/5 | 6.42 | {'face_absent': 17, 'gaze_away': 11, 'phone_detected': 10} |
| 0.35 * | 28/93 | 21 (0.05) | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |
| 0.4 | 28/93 | 20 (0.045) | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 4.73 | {'face_absent': 17, 'gaze_away': 1, 'phone_detected': 10} |
| 0.5 | 28/93 | 20 (0.04) | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 4.73 | {'face_absent': 17, 'gaze_away': 1, 'phone_detected': 10} |
| 0.6 | 28/93 | 20 (0.04) | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 4.73 | {'face_absent': 17, 'gaze_away': 1, 'phone_detected': 10} |
| 9.0 | 27/93 | 19 (0.03) | 3/16 | 18/53 | 1/11 | 5/8 | 0/5 | 4.56 | {'face_absent': 17, 'phone_detected': 10} |

## sweep eye_h_thresh=0.25,0.35,0.5,9 (new rules; pooled over all videos)
| value | all | chance median (P) | type 1 | type 2 | type 3 | type 5 | type 6 | false/10 min | false by kind |
|---|---|---|---|---|---|---|---|---|---|
| 0.25 | 33/93 | 27 (0.109) | 8/16 | 18/53 | 1/11 | 5/8 | 1/5 | 6.25 | {'face_absent': 17, 'gaze_away': 10, 'phone_detected': 10} |
| 0.35 * | 28/93 | 21 (0.05) | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |
| 0.5 | 28/93 | 20 (0.04) | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 4.73 | {'face_absent': 17, 'gaze_away': 1, 'phone_detected': 10} |
| 9.0 | 27/93 | 19 (0.03) | 3/16 | 18/53 | 1/11 | 5/8 | 0/5 | 4.56 | {'face_absent': 17, 'phone_detected': 10} |

## sweep eye_v_thresh=0.25,0.35,0.5,9 (new rules; pooled over all videos)
| value | all | chance median (P) | type 1 | type 2 | type 3 | type 5 | type 6 | false/10 min | false by kind |
|---|---|---|---|---|---|---|---|---|---|
| 0.25 | 29/93 | 25 (0.189) | 4/16 | 18/53 | 1/11 | 5/8 | 1/5 | 6.92 | {'face_absent': 17, 'gaze_away': 14, 'phone_detected': 10} |
| 0.35 * | 28/93 | 21 (0.05) | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |
| 0.5 | 30/93 | 22 (0.04) | 5/16 | 18/53 | 1/11 | 5/8 | 1/5 | 4.90 | {'face_absent': 17, 'gaze_away': 2, 'phone_detected': 10} |
| 9.0 | 29/93 | 21 (0.04) | 4/16 | 18/53 | 1/11 | 5/8 | 1/5 | 4.73 | {'face_absent': 17, 'gaze_away': 1, 'phone_detected': 10} |

## sweep gaze_yaw_deg=15,20,28,35 (new rules; pooled over all videos)
| value | all | chance median (P) | type 1 | type 2 | type 3 | type 5 | type 6 | false/10 min | false by kind |
|---|---|---|---|---|---|---|---|---|---|
| 15.0 | 33/93 | 23 (0.005) | 4/16 | 21/53 | 2/11 | 5/8 | 1/5 | 5.24 | {'face_absent': 17, 'gaze_away': 4, 'phone_detected': 10} |
| 20.0 | 29/93 | 21 (0.03) | 3/16 | 19/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |
| 28.0 * | 28/93 | 21 (0.05) | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |
| 35.0 | 28/93 | 21 (0.05) | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |

## sweep gaze_pitch_deg=12,15,22,30 (new rules; pooled over all videos)
| value | all | chance median (P) | type 1 | type 2 | type 3 | type 5 | type 6 | false/10 min | false by kind |
|---|---|---|---|---|---|---|---|---|---|
| 12.0 | 29/93 | 22 (0.05) | 3/16 | 19/53 | 1/11 | 5/8 | 1/5 | 5.40 | {'face_absent': 17, 'gaze_away': 5, 'phone_detected': 10} |
| 15.0 | 28/93 | 21 (0.065) | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.40 | {'face_absent': 17, 'gaze_away': 5, 'phone_detected': 10} |
| 22.0 * | 28/93 | 21 (0.05) | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |
| 30.0 | 28/93 | 21 (0.05) | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |

## sweep gaze_enter_s=2,3,5,8 (new rules; pooled over all videos)
| value | all | chance median (P) | type 1 | type 2 | type 3 | type 5 | type 6 | false/10 min | false by kind |
|---|---|---|---|---|---|---|---|---|---|
| 2.0 | 32/93 | 26 (0.1) | 4/16 | 20/53 | 1/11 | 5/8 | 2/5 | 6.76 | {'face_absent': 17, 'gaze_away': 13, 'phone_detected': 10} |
| 3.0 * | 28/93 | 21 (0.05) | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |
| 5.0 | 28/93 | 20 (0.04) | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 4.73 | {'face_absent': 17, 'gaze_away': 1, 'phone_detected': 10} |
| 8.0 | 28/93 | 19 (0.03) | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 4.56 | {'face_absent': 17, 'phone_detected': 10} |

## sweep gaze_baseline_s=10,30,60,120 (new rules; pooled over all videos)
| value | all | chance median (P) | type 1 | type 2 | type 3 | type 5 | type 6 | false/10 min | false by kind |
|---|---|---|---|---|---|---|---|---|---|
| 10.0 | 28/93 | 21 (0.075) | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |
| 30.0 | 30/93 | 21 (0.025) | 3/16 | 20/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |
| 60.0 * | 28/93 | 21 (0.05) | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |
| 120.0 | 30/93 | 25 (0.109) | 3/16 | 18/53 | 2/11 | 5/8 | 2/5 | 6.08 | {'face_absent': 17, 'gaze_away': 9, 'phone_detected': 10} |

## sweep face_absent_s=5,8,10,15,30 (new rules; pooled over all videos)
| value | all | chance median (P) | type 1 | type 2 | type 3 | type 5 | type 6 | false/10 min | false by kind |
|---|---|---|---|---|---|---|---|---|---|
| 5.0 * | 28/93 | 21 (0.05) | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |
| 8.0 | 27/93 | 19 (0.02) | 3/16 | 17/53 | 1/11 | 5/8 | 1/5 | 3.88 | {'face_absent': 10, 'gaze_away': 3, 'phone_detected': 10} |
| 10.0 | 26/93 | 18 (0.03) | 3/16 | 16/53 | 1/11 | 5/8 | 1/5 | 3.88 | {'face_absent': 10, 'gaze_away': 3, 'phone_detected': 10} |
| 15.0 | 24/93 | 17.5 (0.04) | 3/16 | 14/53 | 1/11 | 5/8 | 1/5 | 3.88 | {'face_absent': 10, 'gaze_away': 3, 'phone_detected': 10} |
| 30.0 | 24/93 | 15 (0.01) | 3/16 | 14/53 | 1/11 | 5/8 | 1/5 | 3.04 | {'face_absent': 5, 'gaze_away': 3, 'phone_detected': 10} |

## sweep phone_min_score=0.5,0.55,0.6,0.65,0.7,0.8 (new rules; pooled over all videos)
| value | all | chance median (P) | type 1 | type 2 | type 3 | type 5 | type 6 | false/10 min | false by kind |
|---|---|---|---|---|---|---|---|---|---|
| 0.5 * | 28/93 | 21 (0.05) | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |
| 0.55 | 26/93 | 19 (0.045) | 2/16 | 18/53 | 1/11 | 4/8 | 1/5 | 3.88 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 3} |
| 0.6 | 20/93 | 17 (0.244) | 2/16 | 16/53 | 0/11 | 1/8 | 1/5 | 3.72 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 2} |
| 0.65 | 16/93 | 16 (0.547) | 1/16 | 14/53 | 0/11 | 0/8 | 1/5 | 3.72 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 2} |
| 0.7 | 14/93 | 15 (0.662) | 0/16 | 13/53 | 0/11 | 0/8 | 1/5 | 3.55 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 1} |
| 0.8 | 13/93 | 15 (0.751) | 0/16 | 12/53 | 0/11 | 0/8 | 1/5 | 3.38 | {'face_absent': 17, 'gaze_away': 3} |

## sweep phone_k=1,2,3 (new rules; pooled over all videos)
| value | all | chance median (P) | type 1 | type 2 | type 3 | type 5 | type 6 | false/10 min | false by kind |
|---|---|---|---|---|---|---|---|---|---|
| 1 | 42/93 | 28 (0.005) | 5/16 | 25/53 | 2/11 | 8/8 | 2/5 | 10.13 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 40} |
| 2 * | 28/93 | 21 (0.05) | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |
| 3 | 21/93 | 17 (0.199) | 0/16 | 15/53 | 0/11 | 5/8 | 1/5 | 3.88 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 3} |

## sweep phone_n=3,4,5 (new rules; pooled over all videos)
| value | all | chance median (P) | type 1 | type 2 | type 3 | type 5 | type 6 | false/10 min | false by kind |
|---|---|---|---|---|---|---|---|---|---|
| 3 * | 28/93 | 21 (0.05) | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |
| 4 | 29/93 | 21 (0.04) | 3/16 | 19/53 | 1/11 | 5/8 | 1/5 | 5.57 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 13} |
| 5 | 30/93 | 21 (0.025) | 3/16 | 19/53 | 1/11 | 6/8 | 1/5 | 5.40 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 12} |

## sweep face_min_h=0.04,0.08,0.15 (new rules; pooled over all videos)
| value | all | chance median (P) | type 1 | type 2 | type 3 | type 5 | type 6 | false/10 min | false by kind |
|---|---|---|---|---|---|---|---|---|---|
| 0.04 | 28/93 | 21 (0.05) | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |
| 0.08 * | 28/93 | 21 (0.05) | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |
| 0.15 | 28/93 | 21 (0.05) | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |

## sweep face_min_score=0.5,0.6,0.7,0.8 (new rules; pooled over all videos)
| value | all | chance median (P) | type 1 | type 2 | type 3 | type 5 | type 6 | false/10 min | false by kind |
|---|---|---|---|---|---|---|---|---|---|
| 0.5 | 27/93 | 20 (0.05) | 3/16 | 17/53 | 1/11 | 5/8 | 1/5 | 4.90 | {'face_absent': 16, 'gaze_away': 3, 'phone_detected': 10} |
| 0.6 * | 28/93 | 21 (0.05) | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |
| 0.7 | 28/93 | 21 (0.065) | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.24 | {'face_absent': 18, 'gaze_away': 3, 'phone_detected': 10} |
| 0.8 | 24/93 | 23 (0.453) | 3/16 | 14/53 | 1/11 | 5/8 | 1/5 | 6.25 | {'face_absent': 24, 'gaze_away': 3, 'phone_detected': 10} |

## sweep multi_face_min_s=2,3,5 (new rules; pooled over all videos)
| value | all | chance median (P) | type 1 | type 2 | type 3 | type 5 | type 6 | false/10 min | false by kind |
|---|---|---|---|---|---|---|---|---|---|
| 2.0 * | 28/93 | 21 (0.05) | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |
| 3.0 | 28/93 | 21 (0.05) | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |
| 5.0 | 28/93 | 21 (0.05) | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |

## sweep low_light_mean=20,40,60 (new rules; pooled over all videos)
| value | all | chance median (P) | type 1 | type 2 | type 3 | type 5 | type 6 | false/10 min | false by kind |
|---|---|---|---|---|---|---|---|---|---|
| 20.0 | 28/93 | 21 (0.05) | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |
| 40.0 * | 28/93 | 21 (0.05) | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |
| 60.0 | 28/93 | 21 (0.05) | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |
```

Điểm chính (các câu về "trúng" chỉ đáng tin khi cột chance cho thấy khác ngẫu nhiên; ở nhiều dòng chênh lệch rất nhỏ):

- **Mắt**: nâng 0,35 -> 0,4 mất 0 khoảng, `gaze_away` báo nhầm 3 -> 1; hạ xuống 0,25 thêm 5 khoảng nhưng `gaze_away` báo nhầm 21, và P của tổng trúng chỉ 0,30
  (không phân biệt được với ngẫu nhiên). Tắt mắt (9) mất 1 khoảng và hết báo nhầm. 5-10 % khung sạch vượt 0,35 (bảng chẩn đoán).
- **Đường cơ sở mắt rất cần**: `eye_v` cơ sở của 5 người từ 0,02 đến 0,49 (subject2: 0,49 đã vượt 0,35 ngay từ đầu), `eye_h` từ -0,01 đến 0,18.
  `gaze_baseline_s` 30 và 60 như nhau; 120 s kéo cơ sở vào đoạn gian lận (báo nhầm `gaze_away` 3 -> 9).
- **Đầu**: trong thời gian sạch hầu như không ai quay đầu quá 28/22 độ (p99 lệch yaw 13-20, pitch 7-18 độ), nên ngưỡng 28/22 gần như không
  báo nhầm; hạ yaw 15 thêm 5 khoảng, thêm 1 báo nhầm.
- **`gaze_enter_s` 5**: `gaze_away` báo nhầm 3 -> 1, không mất khoảng nào (bằng luật cũ); 2 s: thêm 4 khoảng, báo nhầm 13.
- **`face_absent_s`**: 10 s: 17 -> 10 báo nhầm, mất 2 khoảng; 30 s: 5 báo nhầm, mất 4 khoảng.
- **Điện thoại**: `phone_k=3`: xem bảng trên (mất 7 khoảng). `phone_min_score` 0,55: 4/8 type 5; 0,6: 1/8, và từ 0,6 trở lên tổng trúng chỉ ở mức ngẫu nhiên
  (P 0,24 đến 0,75). `phone_k=1`: 42/93 nhưng 40 đợt điện thoại báo nhầm. `phone_n` 4-5 không giúp.
- **`face_min_h`, `multi_face_min_s`, `low_light_mean`**: không đổi gì trên 5 video này. `face_min_score` 0,8: tệ hơn (24 báo nhầm `face_absent`, P 0,45).

## Chẩn đoán

```text
## diagnostics per video
subject1: phone {'results': 522, 'max': 0.684, 'at_least': {'0.2': 197, '0.3': 100, '0.4': 50, '0.5': 14, '0.6': 3, '0.7': 0}}; presence {'frames': 2061, 'no_face_no_pose': 12, 'face_but_pose_lost': 347, 'two_plus_faces': 0}
  eye baseline {'yaw': 6.47, 'pitch': -15.718, 'eye_h': 0.179, 'eye_v': 0.243, 'face_s': 60.0}; eye_h {'p10': 0.026, 'p50': 0.132, 'p90': 0.337, 'p99': 0.553, 'share_over': {'0.25': 0.2121, '0.35': 0.0893, '0.5': 0.0176, '0.65': 0.0018}}; eye_v {'p10': 0.032, 'p50': 0.156, 'p90': 0.338, 'p99': 0.584, 'share_over': {'0.25': 0.2685, '0.35': 0.087, '0.5': 0.0194, '0.65': 0.0065}}; yaw {'p10': 0.402, 'p50': 3.63, 'p90': 10.02, 'p99': 18.58, 'share_over_limit': 0.0}; pitch {'p10': 0.673, 'p50': 3.406, 'p90': 10.142, 'p99': 17.534, 'share_over_limit': 0.0}
subject2: phone {'results': 687, 'max': 0.409, 'at_least': {'0.2': 18, '0.3': 4, '0.4': 1, '0.5': 0, '0.6': 0, '0.7': 0}}; presence {'frames': 2727, 'no_face_no_pose': 0, 'face_but_pose_lost': 0, 'two_plus_faces': 3}
  eye baseline {'yaw': 7.362, 'pitch': -13.835, 'eye_h': 0.174, 'eye_v': 0.485, 'face_s': 60.0}; eye_h {'p10': 0.021, 'p50': 0.111, 'p90': 0.282, 'p99': 0.688, 'share_over': {'0.25': 0.1412, '0.35': 0.0539, '0.5': 0.0194, '0.65': 0.0143}}; eye_v {'p10': 0.013, 'p50': 0.072, 'p90': 0.276, 'p99': 1.006, 'share_over': {'0.25': 0.1104, '0.35': 0.0708, '0.5': 0.0389, '0.65': 0.0323}}; yaw {'p10': 0.328, 'p50': 1.57, 'p90': 7.716, 'p99': 13.163, 'share_over_limit': 0.0}; pitch {'p10': 0.546, 'p50': 2.143, 'p90': 5.273, 'p99': 9.987, 'share_over_limit': 0.0}
subject3: phone {'results': 547, 'max': 0.578, 'at_least': {'0.2': 29, '0.3': 10, '0.4': 4, '0.5': 2, '0.6': 0, '0.7': 0}}; presence {'frames': 2152, 'no_face_no_pose': 0, 'face_but_pose_lost': 4, 'two_plus_faces': 0}
  eye baseline {'yaw': 6.377, 'pitch': -10.215, 'eye_h': 0.145, 'eye_v': 0.341, 'face_s': 60.0}; eye_h {'p10': 0.021, 'p50': 0.102, 'p90': 0.265, 'p99': 0.596, 'share_over': {'0.25': 0.1164, '0.35': 0.0507, '0.5': 0.02, '0.65': 0.0074}}; eye_v {'p10': 0.014, 'p50': 0.076, 'p90': 0.22, 'p99': 0.537, 'share_over': {'0.25': 0.0796, '0.35': 0.0349, '0.5': 0.013, '0.65': 0.0056}}; yaw {'p10': 0.391, 'p50': 1.95, 'p90': 11.33, 'p99': 20.473, 'share_over_limit': 0.0005}; pitch {'p10': 0.341, 'p50': 1.839, 'p90': 5.116, 'p99': 7.343, 'share_over_limit': 0.0005}
subject10: phone {'results': 933, 'max': 0.786, 'at_least': {'0.2': 132, '0.3': 62, '0.4': 20, '0.5': 7, '0.6': 5, '0.7': 3}}; presence {'frames': 3693, 'no_face_no_pose': 916, 'face_but_pose_lost': 10, 'two_plus_faces': 0}
  eye baseline {'yaw': 5.963, 'pitch': -10.465, 'eye_h': 0.091, 'eye_v': 0.201, 'face_s': 60.0}; eye_h {'p10': 0.018, 'p50': 0.101, 'p90': 0.277, 'p99': 0.6, 'share_over': {'0.25': 0.1287, '0.35': 0.0531, '0.5': 0.0177, '0.65': 0.008}}; eye_v {'p10': 0.033, 'p50': 0.154, 'p90': 0.357, 'p99': 0.874, 'share_over': {'0.25': 0.2154, '0.35': 0.1034, '0.5': 0.0499, '0.65': 0.034}}; yaw {'p10': 0.331, 'p50': 1.791, 'p90': 8.0, 'p99': 15.878, 'share_over_limit': 0.0}; pitch {'p10': 0.656, 'p50': 3.376, 'p90': 9.934, 'p99': 13.477, 'share_over_limit': 0.0}
subject11: phone {'results': 912, 'max': 0.721, 'at_least': {'0.2': 275, '0.3': 184, '0.4': 111, '0.5': 45, '0.6': 8, '0.7': 2}}; presence {'frames': 3624, 'no_face_no_pose': 1224, 'face_but_pose_lost': 225, 'two_plus_faces': 0}
  eye baseline {'yaw': 5.29, 'pitch': -11.295, 'eye_h': -0.009, 'eye_v': 0.024, 'face_s': 60.0}; eye_h {'p10': 0.019, 'p50': 0.107, 'p90': 0.336, 'p99': 0.574, 'share_over': {'0.25': 0.1853, '0.35': 0.0901, '0.5': 0.028, '0.65': 0.0055}}; eye_v {'p10': 0.044, 'p50': 0.173, 'p90': 0.354, 'p99': 0.753, 'share_over': {'0.25': 0.2855, '0.35': 0.1057, '0.5': 0.0331, '0.65': 0.0161}}; yaw {'p10': 0.62, 'p50': 3.758, 'p90': 9.272, 'p99': 15.536, 'share_over_limit': 0.0}; pitch {'p10': 0.96, 'p50': 4.56, 'p90': 12.204, 'p99': 18.142, 'share_over_limit': 0.0}
```

- **Điện thoại trên khoảng sạch**: số kết quả của bộ dò điện thoại đạt từ 0,5 trở lên là 14, 0, 2, 7, 45 (subject 1, 2, 3, 10, 11; trên 522, 687,
  547, 933, 912 kết quả); điểm tối đa 0,72 ở subject 11, 0,79 ở subject 10. Không biết đó là điện thoại thật chưa gán nhãn, vật khác hay nhiễu.
- **Mất mặt**: ở hai sinh viên thật, 916 và 1224 khung hình sạch (229 và 306 s) không có mặt và không có tư thế, gồm nhiều đoạn liền từ 20 đến
  66 s, ảnh sáng bình thường (độ sáng trung bình 115-137, không phải `low_light`). Có thể là cúi hoặc ra khỏi khung; không phân biệt được nếu
  không xem khung hình. Đây là nguồn báo nhầm lớn nhất của luật mới và của luật cũ trung thành (15 đợt `gaze_away` ở sinh viên thật; đầu quay
  không bao giờ vượt ngưỡng ở khoảng sạch nên gần như chắc là "không thấy mặt"). Cần người xem một mẫu.
- **Mất tư thế** (có mặt, bộ mốc không ra tư thế; đợt `gaze_away` hướng "unknown", không tính): 347 khung của subject1, 225 của subject11.

### Mặt tĩnh: giới hạn "người thật ngồi rất yên"

```text
## still-face drift (per 30 s window, the static rule's measure; the rule calls < 0.05 static)
all: {'windows': 61, 'p10': 0.042, 'p50': 0.122, 'p90': 0.306, 'p99': 0.469, 'below': {'0.02': 2, '0.03': 5, '0.05': 11, '0.075': 21, '0.1': 28}}
actor: {'windows': 39, 'p10': 0.028, 'p50': 0.076, 'p90': 0.442, 'p99': 0.469, 'below': {'0.02': 2, '0.03': 5, '0.05': 11, '0.075': 19, '0.1': 26}}
real: {'windows': 22, 'p10': 0.119, 'p50': 0.182, 'p90': 0.263, 'p99': 0.277, 'below': {'0.02': 0, '0.03': 0, '0.05': 0, '0.075': 2, '0.1': 2}}
```

Độ trôi p90 của tâm mặt trong 30 s chia cho chiều cao mặt (phép đo của luật tĩnh, ngưỡng 0,05), cho cửa sổ chỉ có một mặt trong thời gian sạch.
**Diễn viên: 11/39 cửa sổ dưới 0,05** (2 dưới 0,02); **sinh viên thật: 0/22** (2 cửa sổ trong 0,05-0,075). Chỉ có 3 khung hai mặt trong thời gian
sạch của cả 5 video nên không đo được tỉ lệ báo nhầm "mặt tĩnh" thật; không đề xuất đổi `static_*`. **Chưa đo**: poster bị đẩy >= 3 lần (cần clip tự
quay), gõ phím lắc, N3-N6 (lỗi mã nhỏ, không có tín hiệu OEP).

## CPU (mỗi phút video, 120 s đầu)

| Video | Cách ghim | CPU (s) / phút video | Thời gian thật (s) / phút video | Số nhân dùng |
|---|---|---|---|---|
| subject10 | taskset (2 nhân) | 16.15 | 8.11 | 1.99 |
| subject1 | in-process (không giới hạn BLAS) (2 nhân) | 67.25 | 35.89 | 1.87 |
| subject1 | taskset (2 nhân) | 17.55 | 8.83 | 1.99 |
| subject1 | none (20 nhân) | 218.44 | 13.81 | 15.82 |
| subject1 | in-process + BLAS cap 2 (2 nhân) | 17.43 | 8.77 | 1.99 |

- Không ghim nhân, MediaPipe dùng khoảng **16 nhân** (222 CPU s trong cả 89 phút ở vòng 1, 218 ở lần đo này), nhưng không nhanh hơn. Ghim bằng `taskset -c 0,1`:
  ~17 CPU s và ~8-9 s thật cho mỗi phút video (một buổi 30 phút ~4,4 phút), 1,99 nhân. **Ghim từ bên trong Python (`os.sched_setaffinity` lên mọi luồng) mà không giới hạn luồng BLAS thì chậm gấp ~4 lần**
  (67 CPU s và 36 s thật mỗi phút): nguyên nhân là nhóm luồng OpenBLAS của numpy được dựng cho 20 nhân lúc `import numpy`, rồi bị dồn vào 2 nhân và quay chờ. **Với
  `OPENBLAS_NUM_THREADS`, `OMP_NUM_THREADS`, `MKL_NUM_THREADS` = 2 đặt trước khi import numpy, ghim trong tiến trình = `taskset`**: 17,4 CPU s và 8,8 s thật mỗi phút, 1,99 nhân
  (dòng cuối của bảng; `--in-process` của `cpu_check` tự đặt ba biến này). Task 4 (tiến trình con của job) làm đúng cách này: giới hạn BLAS 2, rồi ghim mọi luồng trước khi nạp mô hình.
  Cho nên giới hạn "tối đa 2 nhân mỗi buổi" làm được bằng `taskset`/cpuset (`cpuset: "0,1"` trong compose, chưa thử) hoặc bằng ghim trong tiến trình **kèm giới hạn BLAS**;
  chưa chắc `cpus: 2` (hạn mức, không ghim) đủ.
- Luật chạy sau gần như miễn phí (0,03 s cho 15 phút video). Luật cũ chạy trong trình duyệt, không đo ở đây. Chưa đo lúc video và âm thanh (OA) chạy song song.

## Chưa đo được, cần làm sau

- Âm thanh (`speech_during_oa`, `other_voice`) trên `.wav` của OEP; 19 subject còn lại của OEP (chỉ có `gt.txt`).
- Clip tự quay: poster, poster bị đẩy nhiều lần, `video_frozen` và `recording_gap` thật (hiện chỉ có clip tổng hợp trong test), điện thoại thật.
- Tên các loại 1, 2, 3, 5, 6 của OEP.

---

# Vòng 1 (27/11/2026, commit `6c17283`, README ở `86b4f3f`): số đã công bố, giữ nguyên

**Kết luận của vòng 1 ("luật mới bắt được nhiều hơn gấp hơn 2 lần", giá trị đề xuất "giảm báo nhầm mà giữ 5/8 type 5") bị thay bởi mục "Kết luận (vòng 1b)".**
Ở vòng 1, "luật cũ" là **bản đầu** (mặt do bộ dò hoặc bộ mốc đều tính là có mặt) và độ lệch giờ có dấu (số giữa, giá trị tuyệt đối trong ngoặc). Số của luật mới
giống hệt vòng 1b. `runs/2026-11-27-mac-dinh.json`, `-de-xuat.json`, `-phong-van.json`: JSON của vòng 1.

Vòng 1, bảng chính (cũ = bản đầu):

```text
## all: subject1, subject2, subject3, subject10, subject11
gt intervals per type: {'1': 16, '2': 53, '3': 11, '5': 8, '6': 5}; honest time 3553 s
|  | all | type 1 | type 2 | type 3 | type 5 | type 6 | all >=5 s | false/10 min | median offset s (abs) |
|---|---|---|---|---|---|---|---|---|---|
| old (proctor.js port) | 11/93 | 0/16 | 11/53 | 0/11 | 0/8 | 0/5 | 7/67 | 2.20 | 1.76 (9.24) |
| new (server rules) | 28/93 | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 19/67 | 5.07 | 0.00 (5.00) |
| what-if: new + gaze_down counted | 43/93 | 11/16 | 19/53 | 4/11 | 5/8 | 4/5 | 33/67 | 5.91 | 0.28 (4.00) |
false events by kind: old {'gaze_away': 13}; new {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10}

## actor: subject1, subject2, subject3
gt intervals per type: {'1': 13, '2': 11, '3': 11, '5': 8, '6': 5}; honest time 1729 s
|  | all | type 1 | type 2 | type 3 | type 5 | type 6 | all >=5 s | false/10 min | median offset s (abs) |
|---|---|---|---|---|---|---|---|---|---|
| old (proctor.js port) | 4/48 | 0/13 | 4/11 | 0/11 | 0/8 | 0/5 | 2/34 | 0.00 | -1.24 (2.00) |
| new (server rules) | 13/48 | 2/13 | 4/11 | 1/11 | 5/8 | 1/5 | 7/34 | 1.39 | -0.24 (3.00) |
| what-if: new + gaze_down counted | 27/48 | 10/13 | 4/11 | 4/11 | 5/8 | 4/5 | 20/34 | 2.43 | 0.00 (3.00) |
false events by kind: old {}; new {'gaze_away': 2, 'phone_detected': 2}

## real: subject10, subject11
gt intervals per type: {'1': 3, '2': 42, '3': 0, '5': 0, '6': 0}; honest time 1824 s
|  | all | type 1 | type 2 | type 3 | type 5 | type 6 | all >=5 s | false/10 min | median offset s (abs) |
|---|---|---|---|---|---|---|---|---|---|
| old (proctor.js port) | 7/45 | 0/3 | 7/42 | - | - | - | 5/33 | 4.28 | 9.28 (11.72) |
| new (server rules) | 15/45 | 1/3 | 14/42 | - | - | - | 12/33 | 8.55 | 3.00 (5.00) |
| what-if: new + gaze_down counted | 16/45 | 1/3 | 15/42 | - | - | - | 13/33 | 9.21 | 1.76 (5.00) |
false events by kind: old {'gaze_away': 13}; new {'face_absent': 17, 'gaze_away': 1, 'phone_detected': 8}
```

```text
## per video: recall (all intervals) and false events per 10 min, old | new
| video | group | min | recall old | recall new | false/10 min old | false/10 min new |
|---|---|---|---|---|---|---|
| subject1 | actor | 14.4 | 4/22 | 10/22 | 0.00 | 2.34 |
| subject2 | actor | 16.0 | 0/7 | 0/7 | 0.00 | 1.76 |
| subject3 | actor | 15.3 | 0/19 | 3/19 | 0.00 | 0.00 |
| subject10 | real | 25.6 | 5/31 | 9/31 | 3.26 | 5.22 |
| subject11 | real | 17.6 | 2/14 | 6/14 | 5.31 | 11.95 |
```

Vòng 1, CPU: máy 20 nhân không ghim: 221,9 CPU s và 14,1 s thật mỗi phút video, 15,7 nhân (cả 5 video, 89 phút); `taskset` 2 nhân, 120 s đầu: 18,1 (subject1) và
16,5 (subject10) CPU s, 9,2 và 8,4 s thật mỗi phút video, 1,96 nhân (lệnh chạy khi đó không được ghi lại; vòng 1b ghi lại ở `runs/2026-11-27-cpu.json`).
Vòng 1, giá trị đề xuất: báo nhầm 5,07 -> 2,36, 19/93 trúng (cũ bản đầu 11/93), sinh viên thật 9/45 (cũ 7/45), `phone_k=3` "vẫn 5/8 type 5" (không nói 7 khoảng bị mất).

## Vòng 04/12 (cải thiện): chỉnh ngưỡng bằng kiểm chéo và âm thanh

Xem `ket-qua-cai-thien-2026-12-04.md`. Tóm tắt: kiểm chéo cả 5 bộ cùng lúc không làm F1 hệ thống tốt hơn mốc 0,632 (giới hạn báo nhầm ≤ 6: F1 0,633, báo nhầm 8,64 -> 5,39, recall 0,722 -> 0,644, chỉ là đổi-chác). Âm thanh: chỉ 5/24 người có `.wav` (8-bit, 8 kHz), precision 1,00 và 0 báo nhầm nhưng gần như chỉ có một người có tiếng nói. Chưa đổi gì trong sản phẩm.
