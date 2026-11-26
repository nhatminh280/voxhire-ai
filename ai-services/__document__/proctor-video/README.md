# Bộ dò video phía server so với luật cũ của trình duyệt: số đo trên OEP

Công cụ: `ai-services/evaluation/proctor_video/` (cách chạy và cách tải OEP: `fetch_oep.md` trong thư mục đó). Thiết kế:
`docs/orchestrator/thiet-ke-proctor-2-video-server.md`. Mọi bảng dưới đây chỉ có **số đếm** (không có khung hình, không có
tiếng nói). Dữ liệu OEP nằm ngoài git (`~/datasets/oep`), chỉ dùng để đo. Trích dẫn: Y. Atoum, L. Chen, A. X. Liu,
S. D. H. Hsu, X. Liu, "Automated Online Exam Proctoring", IEEE Trans. Multimedia 19(7), 2017.

## Cách đo (một lần, để so sánh được)

- **Cùng một dòng đặc trưng cho cả hai bên.** Video được giải mã và đo một lần ở 4 khung/giây (điện thoại 1 khung/giây) bằng
  đúng mô hình của server (`features.py`). Rồi **luật cũ** (`baseline.py`: `proctor.js` viết lại bằng Python, mỗi số có dẫn
  dòng) và **luật mới** (`rules.py`, mặc định) cùng đọc dòng đó. Vậy số đo so **luật**, không so mô hình. Luật cũ trong trình
  duyệt dùng FaceLandmarker để đếm mặt (nhiều nhất 3 mặt); bản viết lại đếm bằng bộ dò mặt BlazeFace với điểm >= 0,5 (xem
  đầu `baseline.py`): đây là xấp xỉ, không phải bản sao.
- **Trúng** = có ít nhất một đợt **được tính** (`counted`) chạm khoảng gian lận trong vòng +-2 s. Đợt không tính (`gaze_down`,
  `low_light`, mặt tĩnh, độ chắc < 0,5) không bao giờ là trúng và không bao giờ là báo nhầm (HR không thấy chúng trong số đếm).
- **Báo nhầm** = đợt được tính không chạm khoảng nào của `gt.txt` (mở rộng 2 s), đếm trên **thời gian "sạch"** = phần video
  ngoài các khoảng gian lận (cũng mở rộng 2 s). Tỉ lệ = số đợt / 10 phút sạch.
- **Độ lệch giờ** = giờ bắt đầu đợt sớm nhất chạm khoảng - giờ bắt đầu khoảng (dương = trễ); số giữa (median), và median của
  giá trị tuyệt đối trong ngoặc.
- Pha đo: `oa` (nhìn xuống kéo dài **không** tính, vì gõ phím cũng nhìn xuống). Cột "what-if" là cùng đợt nhưng `gaze_down` và
  `gaze_down_sustained` được tính thêm: để biết nếu tính thì thu được gì và mất gì.
- Tên loại OEP: `READ_ME.txt` không nêu ý nghĩa các số 1, 2, 3, 5, 6 và không đọc được bài báo từ máy này, nên bảng ghi
  **"type N"**. Suy đoán từ dữ liệu (không phải sự thật đã xác nhận): type 5 hợp với điện thoại / thiết bị (5/8 khoảng được
  `phone_detected` thấy, và không loại nào khác thấy), type 1 hợp với nhìn xuống sách / giấy (10/16 khoảng có `gaze_down`).

## Các chỗ cần đọc trước khi tin các số

1. **Chỉ có 5 người** (3 diễn viên: subject 1, 2, 3; 2 sinh viên thật: subject 10, 11), tổng 89 phút video, 59 phút "sạch". Số
   khoảng mỗi loại rất ít (type 5: 8 khoảng, **cả 8 đều của subject1**; type 6: 5). Các con số là chỉ dấu, không phải ước
   lượng chính xác.
2. **Diễn viên không phải ứng viên thật** và hành vi có thể giả. Nhóm "sinh viên thật" mới là nhóm gần thực tế, nhưng ở đó
   `gt.txt` chỉ có những lần giám thị **gợi ra** gian lận. **Thời gian "sạch" của sinh viên thật có thể chứa hành vi đáng
   nghi không được gán nhãn** (ví dụ cầm điện thoại, rời khung hình). Vì thế "báo nhầm" ở đó là **giới hạn trên**. Không
   xem khung hình để kiểm (luật: không in khung hình).
3. **Chỉ có webcam** (`*1.avi`), không có camera đeo mắt kính, không có poster/ảnh tĩnh trong OEP, không có `recording_gap` thật.
   Âm thanh (`.wav`) chưa được đo (`speech_during_oa`, `other_voice` chưa có số).
4. **Các ngưỡng đề xuất ở cuối được chọn trên chính 5 người này** (in-sample): chưa có tập kiểm riêng. Đừng coi số "đề xuất" là
   số kỳ vọng ngoài thực tế.
5. Hai nhóm không so được trực tiếp với nhau (khác người, khác phòng, khác cách "diễn").

## Vòng 1 (27/11/2026): mặc định hiện tại

Commit của công cụ: `6c17283` (mã `app/proctor/video/` lúc đo = `3e752f1`, không đổi). Ngày 27/11/2026. Subject 1, 2, 3 (diễn
viên), 10, 11 (sinh viên thật). Pha `oa`, hồ sơ `standard`, dung sai 2 s. Kết quả đầy đủ (JSON, chỉ số): `runs/2026-11-27-mac-dinh.json`.

Lệnh:

```bash
(ulimit -v 8000000; .venv/bin/python -m evaluation.proctor_video.replay --oep ~/datasets/oep --subjects 1,2,3,10,11 \
   --models <vision_model> --cache <cache> --scratch <scratch> --out runs/2026-11-27-mac-dinh.json --sweep ...)
```

### Bảng chính: cũ so với mới (mặc định)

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

Đọc nhanh: luật mới bắt được nhiều khoảng hơn gấp hơn 2 lần (28/93 so với 11/93), nhưng cũng báo nhầm nhiều hơn gấp đôi
(5,07 so với 2,20 trên 10 phút). Phần lớn báo nhầm của luật mới là **`face_absent` ở hai sinh viên thật** (17 trong tổng 30
đợt báo nhầm) và **`phone_detected`** (10); xem phần chẩn đoán. 65 trên 93 khoảng vẫn không được bắt; riêng type 2 (53 khoảng, nhiều khoảng chỉ vài giây) trúng 18.
Chưa biết type 2 là gì (suy đoán, chưa kiểm: tiếng nói hoặc người ngoài khung hình thì không có tín hiệu hình).

### Detector nào thấy khoảng nào (kể cả đợt không tính)

```text
## intervals seen by detector kind (counted or not; intervals with an event of that kind within the tolerance)
kinds_old: type 2: {'gaze_away': 5, 'multiple_faces': 6}
kinds_new: type 1: {'gaze_away': 4, 'gaze_down': 10, 'gaze_down_sustained': 8, 'phone_detected': 3}; type 2: {'face_absent': 6, 'gaze_away': 1, 'gaze_down': 2, 'multiple_faces': 6, 'phone_detected': 7}; type 3: {'gaze_down': 3, 'gaze_down_sustained': 2, 'phone_detected': 1}; type 5: {'phone_detected': 5}; type 6: {'gaze_away': 1, 'gaze_down': 3, 'gaze_down_sustained': 3}
```

- **`gaze_down` và type 1** (câu hỏi của review vòng 2): `gaze_down` thấy **10/16** khoảng type 1 và `gaze_down_sustained` thấy
  8/16, trong khi đợt được tính chỉ trúng 3/16. Cột what-if (tính cả hai): tổng 28 -> **43/93**, type 1 3 -> 11/16, type 6 1 -> 4/5,
  type 3 1 -> 4/11, và báo nhầm chỉ tăng 5,07 -> 5,91 (nhìn xuống đáng ra gần như không có trong thời gian sạch: 7 đợt
  `gaze_down` không tính và 1 `gaze_down_sustained` ở 59 phút).
- Ở **pha phỏng vấn** (đếm `gaze_down_sustained`), mặc định đạt 38/93 với cùng 5,07 báo nhầm (`runs/2026-11-27-phong-van.json`).
  **Không** suy ra là nên đếm ở OA: người thi OEP không gõ code, còn OA gõ phím nhìn xuống.

### Luật cũ so với luật mới trong thời gian sạch (số đợt, được tính / không tính)

```text
## events in honest time, per video (counted/uncounted)
subject1 new: {'gaze_away': {'counted': 0, 'uncounted': 6}, 'phone_detected': {'counted': 3, 'uncounted': 0}}  old: {}
subject2 new: {'gaze_away': {'counted': 2, 'uncounted': 0}, 'gaze_down': {'counted': 0, 'uncounted': 2}}  old: {}
subject3 new: {'gaze_away': {'counted': 1, 'uncounted': 0}, 'gaze_down': {'counted': 0, 'uncounted': 2}, 'gaze_down_sustained': {'counted': 0, 'uncounted': 1}}  old: {}
subject10 new: {'face_absent': {'counted': 7, 'uncounted': 0}, 'gaze_away': {'counted': 1, 'uncounted': 0}, 'gaze_down': {'counted': 0, 'uncounted': 1}, 'phone_detected': {'counted': 1, 'uncounted': 0}}  old: {'gaze_away': {'counted': 6, 'uncounted': 0}}
subject11 new: {'face_absent': {'counted': 11, 'uncounted': 0}, 'gaze_away': {'counted': 0, 'uncounted': 4}, 'gaze_down': {'counted': 0, 'uncounted': 2}, 'phone_detected': {'counted': 8, 'uncounted': 0}}  old: {'gaze_away': {'counted': 8, 'uncounted': 0}}
```

## Quét ngưỡng (luật mới, gộp 5 video; `*` là mặc định)

```text
## sweep eye_h_thresh+eye_v_thresh=0.25,0.3,0.35,0.4,0.5,0.6,9 (new rules; pooled over all videos)
| value | all | type 1 | type 2 | type 3 | type 5 | type 6 | false/10 min | false by kind |
|---|---|---|---|---|---|---|---|---|
| 0.25 | 33/93 | 6/16 | 20/53 | 1/11 | 5/8 | 1/5 | 8.11 | {'face_absent': 17, 'gaze_away': 21, 'phone_detected': 10} |
| 0.3 | 29/93 | 4/16 | 18/53 | 1/11 | 5/8 | 1/5 | 6.42 | {'face_absent': 17, 'gaze_away': 11, 'phone_detected': 10} |
| 0.35 * | 28/93 | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |
| 0.4 | 28/93 | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 4.73 | {'face_absent': 17, 'gaze_away': 1, 'phone_detected': 10} |
| 0.5 | 28/93 | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 4.73 | {'face_absent': 17, 'gaze_away': 1, 'phone_detected': 10} |
| 0.6 | 28/93 | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 4.73 | {'face_absent': 17, 'gaze_away': 1, 'phone_detected': 10} |
| 9.0 | 27/93 | 3/16 | 18/53 | 1/11 | 5/8 | 0/5 | 4.56 | {'face_absent': 17, 'phone_detected': 10} |

## sweep eye_h_thresh=0.25,0.35,0.5,9 (new rules; pooled over all videos)
| value | all | type 1 | type 2 | type 3 | type 5 | type 6 | false/10 min | false by kind |
|---|---|---|---|---|---|---|---|---|
| 0.25 | 33/93 | 8/16 | 18/53 | 1/11 | 5/8 | 1/5 | 6.25 | {'face_absent': 17, 'gaze_away': 10, 'phone_detected': 10} |
| 0.35 * | 28/93 | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |
| 0.5 | 28/93 | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 4.73 | {'face_absent': 17, 'gaze_away': 1, 'phone_detected': 10} |
| 9.0 | 27/93 | 3/16 | 18/53 | 1/11 | 5/8 | 0/5 | 4.56 | {'face_absent': 17, 'phone_detected': 10} |

## sweep eye_v_thresh=0.25,0.35,0.5,9 (new rules; pooled over all videos)
| value | all | type 1 | type 2 | type 3 | type 5 | type 6 | false/10 min | false by kind |
|---|---|---|---|---|---|---|---|---|
| 0.25 | 29/93 | 4/16 | 18/53 | 1/11 | 5/8 | 1/5 | 6.92 | {'face_absent': 17, 'gaze_away': 14, 'phone_detected': 10} |
| 0.35 * | 28/93 | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |
| 0.5 | 30/93 | 5/16 | 18/53 | 1/11 | 5/8 | 1/5 | 4.90 | {'face_absent': 17, 'gaze_away': 2, 'phone_detected': 10} |
| 9.0 | 29/93 | 4/16 | 18/53 | 1/11 | 5/8 | 1/5 | 4.73 | {'face_absent': 17, 'gaze_away': 1, 'phone_detected': 10} |

## sweep gaze_yaw_deg=15,20,28,35 (new rules; pooled over all videos)
| value | all | type 1 | type 2 | type 3 | type 5 | type 6 | false/10 min | false by kind |
|---|---|---|---|---|---|---|---|---|
| 15.0 | 33/93 | 4/16 | 21/53 | 2/11 | 5/8 | 1/5 | 5.24 | {'face_absent': 17, 'gaze_away': 4, 'phone_detected': 10} |
| 20.0 | 29/93 | 3/16 | 19/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |
| 28.0 * | 28/93 | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |
| 35.0 | 28/93 | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |

## sweep gaze_pitch_deg=12,15,22,30 (new rules; pooled over all videos)
| value | all | type 1 | type 2 | type 3 | type 5 | type 6 | false/10 min | false by kind |
|---|---|---|---|---|---|---|---|---|
| 12.0 | 29/93 | 3/16 | 19/53 | 1/11 | 5/8 | 1/5 | 5.40 | {'face_absent': 17, 'gaze_away': 5, 'phone_detected': 10} |
| 15.0 | 28/93 | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.40 | {'face_absent': 17, 'gaze_away': 5, 'phone_detected': 10} |
| 22.0 * | 28/93 | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |
| 30.0 | 28/93 | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |

## sweep gaze_enter_s=2,3,5,8 (new rules; pooled over all videos)
| value | all | type 1 | type 2 | type 3 | type 5 | type 6 | false/10 min | false by kind |
|---|---|---|---|---|---|---|---|---|
| 2.0 | 32/93 | 4/16 | 20/53 | 1/11 | 5/8 | 2/5 | 6.76 | {'face_absent': 17, 'gaze_away': 13, 'phone_detected': 10} |
| 3.0 * | 28/93 | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |
| 5.0 | 28/93 | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 4.73 | {'face_absent': 17, 'gaze_away': 1, 'phone_detected': 10} |
| 8.0 | 28/93 | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 4.56 | {'face_absent': 17, 'phone_detected': 10} |

## sweep gaze_baseline_s=10,30,60,120 (new rules; pooled over all videos)
| value | all | type 1 | type 2 | type 3 | type 5 | type 6 | false/10 min | false by kind |
|---|---|---|---|---|---|---|---|---|
| 10.0 | 28/93 | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |
| 30.0 | 30/93 | 3/16 | 20/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |
| 60.0 * | 28/93 | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |
| 120.0 | 30/93 | 3/16 | 18/53 | 2/11 | 5/8 | 2/5 | 6.08 | {'face_absent': 17, 'gaze_away': 9, 'phone_detected': 10} |

## sweep face_absent_s=5,8,10,15,30 (new rules; pooled over all videos)
| value | all | type 1 | type 2 | type 3 | type 5 | type 6 | false/10 min | false by kind |
|---|---|---|---|---|---|---|---|---|
| 5.0 * | 28/93 | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |
| 8.0 | 27/93 | 3/16 | 17/53 | 1/11 | 5/8 | 1/5 | 3.88 | {'face_absent': 10, 'gaze_away': 3, 'phone_detected': 10} |
| 10.0 | 26/93 | 3/16 | 16/53 | 1/11 | 5/8 | 1/5 | 3.88 | {'face_absent': 10, 'gaze_away': 3, 'phone_detected': 10} |
| 15.0 | 24/93 | 3/16 | 14/53 | 1/11 | 5/8 | 1/5 | 3.88 | {'face_absent': 10, 'gaze_away': 3, 'phone_detected': 10} |
| 30.0 | 24/93 | 3/16 | 14/53 | 1/11 | 5/8 | 1/5 | 3.04 | {'face_absent': 5, 'gaze_away': 3, 'phone_detected': 10} |

## sweep phone_min_score=0.5,0.55,0.6,0.65,0.7,0.8 (new rules; pooled over all videos)
| value | all | type 1 | type 2 | type 3 | type 5 | type 6 | false/10 min | false by kind |
|---|---|---|---|---|---|---|---|---|
| 0.5 * | 28/93 | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |
| 0.55 | 26/93 | 2/16 | 18/53 | 1/11 | 4/8 | 1/5 | 3.88 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 3} |
| 0.6 | 20/93 | 2/16 | 16/53 | 0/11 | 1/8 | 1/5 | 3.72 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 2} |
| 0.65 | 16/93 | 1/16 | 14/53 | 0/11 | 0/8 | 1/5 | 3.72 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 2} |
| 0.7 | 14/93 | 0/16 | 13/53 | 0/11 | 0/8 | 1/5 | 3.55 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 1} |
| 0.8 | 13/93 | 0/16 | 12/53 | 0/11 | 0/8 | 1/5 | 3.38 | {'face_absent': 17, 'gaze_away': 3} |

## sweep phone_k=1,2,3 (new rules; pooled over all videos)
| value | all | type 1 | type 2 | type 3 | type 5 | type 6 | false/10 min | false by kind |
|---|---|---|---|---|---|---|---|---|
| 1 | 42/93 | 5/16 | 25/53 | 2/11 | 8/8 | 2/5 | 10.13 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 40} |
| 2 * | 28/93 | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |
| 3 | 21/93 | 0/16 | 15/53 | 0/11 | 5/8 | 1/5 | 3.88 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 3} |

## sweep phone_n=3,4,5 (new rules; pooled over all videos)
| value | all | type 1 | type 2 | type 3 | type 5 | type 6 | false/10 min | false by kind |
|---|---|---|---|---|---|---|---|---|
| 3 * | 28/93 | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |
| 4 | 29/93 | 3/16 | 19/53 | 1/11 | 5/8 | 1/5 | 5.57 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 13} |
| 5 | 30/93 | 3/16 | 19/53 | 1/11 | 6/8 | 1/5 | 5.40 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 12} |

## sweep face_min_h=0.04,0.08,0.15 (new rules; pooled over all videos)
| value | all | type 1 | type 2 | type 3 | type 5 | type 6 | false/10 min | false by kind |
|---|---|---|---|---|---|---|---|---|
| 0.04 | 28/93 | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |
| 0.08 * | 28/93 | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |
| 0.15 | 28/93 | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |

## sweep face_min_score=0.5,0.6,0.7,0.8 (new rules; pooled over all videos)
| value | all | type 1 | type 2 | type 3 | type 5 | type 6 | false/10 min | false by kind |
|---|---|---|---|---|---|---|---|---|
| 0.5 | 27/93 | 3/16 | 17/53 | 1/11 | 5/8 | 1/5 | 4.90 | {'face_absent': 16, 'gaze_away': 3, 'phone_detected': 10} |
| 0.6 * | 28/93 | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |
| 0.7 | 28/93 | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.24 | {'face_absent': 18, 'gaze_away': 3, 'phone_detected': 10} |
| 0.8 | 24/93 | 3/16 | 14/53 | 1/11 | 5/8 | 1/5 | 6.25 | {'face_absent': 24, 'gaze_away': 3, 'phone_detected': 10} |

## sweep multi_face_min_s=2,3,5 (new rules; pooled over all videos)
| value | all | type 1 | type 2 | type 3 | type 5 | type 6 | false/10 min | false by kind |
|---|---|---|---|---|---|---|---|---|
| 2.0 * | 28/93 | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |
| 3.0 | 28/93 | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |
| 5.0 | 28/93 | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |

## sweep low_light_mean=20,40,60 (new rules; pooled over all videos)
| value | all | type 1 | type 2 | type 3 | type 5 | type 6 | false/10 min | false by kind |
|---|---|---|---|---|---|---|---|---|
| 20.0 | 28/93 | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |
| 40.0 * | 28/93 | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |
| 60.0 | 28/93 | 3/16 | 18/53 | 1/11 | 5/8 | 1/5 | 5.07 | {'face_absent': 17, 'gaze_away': 3, 'phone_detected': 10} |
```

Điểm chính:

- **Mắt (`eye_h_thresh`, `eye_v_thresh`)**: hạ xuống 0,25 thêm 5 khoảng trúng (type 1 8/16 khi chỉ hạ `eye_h`) nhưng báo nhầm
  `gaze_away` 3 -> 21; nâng lên 0,4 mất 0 khoảng và `gaze_away` báo nhầm 3 -> 1; tắt hẳn mắt (9) mất đúng 1 khoảng (type 6)
  và hết báo nhầm. Ở khoảng sạch, 5-10 % khung hình có lệch mắt > 0,35 (bảng chẩn đoán), nên 0,35 nằm sát nhiễu.
- **Đường cơ sở mắt rất cần**: `eye_v` cơ sở của 5 người là 0,02 đến 0,49, `eye_h` cơ sở -0,01 đến 0,18. Không trừ cơ sở thì
  `eye_v` của subject2 (0,49) đã vượt 0,35 ngay từ đầu. `gaze_baseline_s` 30, 60: như nhau; 120 s: báo nhầm `gaze_away` 3 -> 9 (cơ
  sở lẫn cả đoạn gian lận).
- **Đầu (`gaze_yaw_deg`, `gaze_pitch_deg`)**: trong thời gian sạch hầu như không ai quay đầu quá 28/22 độ (p99 lệch yaw 13-20,
  pitch 7-18 độ), nên ngưỡng 28/22 gần như không báo nhầm. Hạ yaw 15 thêm 5 khoảng với thêm 1 báo nhầm.
- **`gaze_enter_s`**: 5 s (bằng luật cũ) giảm báo nhầm `gaze_away` 3 -> 1 mà không mất khoảng nào; 2 s thêm 4 khoảng nhưng báo nhầm 13.
- **`face_absent_s`**: 10 s: báo nhầm `face_absent` 17 -> 10, mất 2 khoảng; 30 s: 5 báo nhầm, mất 4 khoảng.
- **Điện thoại**: `phone_k=3` (3 trên 3 kết quả liên tiếp) giảm `phone_detected` báo nhầm 10 -> 3 và **giữ nguyên 5/8 type 5**; tăng
  `phone_min_score` 0,55 giữ 4/8 nhưng 0,6 chỉ còn 1/8. `phone_n`=4-5 không giúp. (Cẩn thận: type 5 chỉ có ở subject1.)
- **`face_min_h`, `multi_face_min_s`, `low_light_mean`**: không đổi gì trên 5 video này (một người ngồi gần camera, không có
  người thứ hai nhỏ, không có tối). `face_min_score` 0,8: báo nhầm `face_absent` 24 và mất 4 khoảng.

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

- **Điện thoại trên khoảng sạch**: số kết quả của bộ dò điện thoại đạt từ 0,5 trở lên trong thời gian sạch là 14, 0, 2, 7 và 45
  (subject 1, 2, 3, 10, 11; trên 522, 687, 547, 933, 912 kết quả), tức là điểm "cell phone" vượt 0,5 khá thường xuyên khi không có
  nhãn gian lận, nhất là ở subject 11 (điểm tối đa 0,72; subject 10 tối đa 0,79). Không biết đó là điện thoại thật chưa gán nhãn, vật khác hay nhiễu; k=3 trên 3 cắt phần lớn.
- **Mất mặt**: ở hai sinh viên thật, 916 và 1224 khung hình sạch (229 và 306 s) không có mặt và không có tư thế, gồm nhiều đoạn
  liền từ 20 đến 66 s, ảnh sáng bình thường (độ sáng trung bình 115-137, không phải `low_light`). Có thể là họ ngồi cúi hoặc ra
  khỏi khung; **không phân biệt được** nếu không xem khung hình. Đây là nguồn báo nhầm lớn nhất của luật mới **và** của luật cũ
  (13 đợt `gaze_away` báo nhầm; đầu quay không bao giờ vượt ngưỡng ở khoảng sạch nên gần như chắc là "không thấy mặt"). Cần HR xem thử vài đoạn trước khi đổi ngưỡng.
- **Mất tư thế** (có mặt nhưng bộ mốc không ra tư thế, đợt `gaze_away` hướng "unknown", không tính): 347 khung của subject1 và
  225 của subject11 (10 đợt không tính trong thời gian sạch). Nếu sau này đếm loại này thì cần xem lại.

### Mặt tĩnh: giới hạn "người thật ngồi rất yên" (L1 của review)

```text
## still-face drift (per 30 s window, the static rule's measure; the rule calls < 0.05 static)
all: {'windows': 61, 'p10': 0.042, 'p50': 0.122, 'p90': 0.306, 'p99': 0.469, 'below': {'0.02': 2, '0.03': 5, '0.05': 11, '0.075': 21, '0.1': 28}}
actor: {'windows': 39, 'p10': 0.028, 'p50': 0.076, 'p90': 0.442, 'p99': 0.469, 'below': {'0.02': 2, '0.03': 5, '0.05': 11, '0.075': 19, '0.1': 26}}
real: {'windows': 22, 'p10': 0.119, 'p50': 0.182, 'p90': 0.263, 'p99': 0.277, 'below': {'0.02': 0, '0.03': 0, '0.05': 0, '0.075': 2, '0.1': 2}}
```

Đây là độ trôi p90 của tâm mặt trong 30 s, chia cho chiều cao mặt, cho các cửa sổ chỉ có một mặt trong thời gian sạch (đúng
phép đo của luật tĩnh, ngưỡng `static_face_move_rel` = 0,05). **Diễn viên: 11/39 cửa sổ dưới 0,05** (có cửa sổ dưới 0,02: 2),
**sinh viên thật: 0/22** (2 cửa sổ nằm trong 0,05-0,075, còn lại từ 0,1 trở lên). Tức là người ngồi yên thật sự có thể rơi dưới 0,05 và bị coi là poster **nếu**
họ là một trong hai mặt trong một đợt hai mặt; ở sinh viên thật (thực tế hơn) chưa thấy lần nào. Chỉ có 3 khung hai mặt trong
thời gian sạch của cả 5 video nên không đo được tỉ lệ báo nhầm "mặt tĩnh" thật. Không đủ dữ liệu để đổi `static_face_s` hay `static_max_moves`.
**Chưa đo**: poster bị đẩy 3 lần trở lên (L2) cần clip tự quay; gõ phím lắc ±0,075 h; N3-N6 (lỗi mã nhỏ, không có tín hiệu OEP).

## CPU

Cùng một video, lấy mô hình + giải mã; luật chạy sau gần như miễn phí (0,03 s cho 15 phút video).

| Cách chạy | CPU (s) / phút video | Thời gian thật (s) / phút video | Số nhân dùng |
|---|---|---|---|
| máy 20 nhân, không giới hạn (cả 5 video, 89 phút) | 221,9 | 14,1 | 15,7 |
| `taskset -c` 2 nhân, 120 s đầu subject1 | 18,1 | 9,2 | 1,96 |
| `taskset -c` 2 nhân, 120 s đầu subject10 | 16,5 | 8,4 | 1,96 |

- Không giới hạn nhân, MediaPipe/XNNPACK **dùng khoảng 16 nhân** (chạy chờ bận), tốn 222 giây CPU cho mỗi phút video (có thể là các luồng chờ bận) nhưng
  không nhanh hơn (14 s/phút). Giới hạn 2 nhân thì mỗi phút video tốn ~17 giây CPU và ~9 giây thật: một buổi 30 phút ~4,5 phút.
  Con số 222 **không** đại diện cho chi phí thật; con số 17-18 mới đúng nếu vùng chứa bị giới hạn 2 nhân. **Nên ép giới hạn**
  (`cpus: 2` trong compose, hoặc `os.sched_setaffinity`) khi chạy job, nếu không một buổi sẽ chiếm cả máy (ràng buộc "tối đa 2
  nhân mỗi buổi" hiện chưa được mã đảm bảo).
- Luật cũ chạy trong trình duyệt của ứng viên (mô hình chạy ở đó), không đo được ở đây.
- Chưa đo lúc video và âm thanh (OA) chạy song song: video đã dùng hết 2 nhân.

## Đề xuất đổi ngưỡng (chưa áp dụng; người điều phối quyết)

Chạy lại với `--set phone_k=3 --set gaze_enter_s=5 --set eye_h_thresh+eye_v_thresh=0.4 --set face_absent_s=10`
(`runs/2026-11-27-de-xuat.json`; **in-sample**, xem lưu ý 4):

```text
## all: subject1, subject2, subject3, subject10, subject11
gt intervals per type: {'1': 16, '2': 53, '3': 11, '5': 8, '6': 5}; honest time 3553 s
|  | all | type 1 | type 2 | type 3 | type 5 | type 6 | all >=5 s | false/10 min | median offset s (abs) |
|---|---|---|---|---|---|---|---|---|---|
| old (proctor.js port) | 11/93 | 0/16 | 11/53 | 0/11 | 0/8 | 0/5 | 7/67 | 2.20 | 1.76 (9.24) |
| new (server rules) | 19/93 | 0/16 | 13/53 | 0/11 | 5/8 | 1/5 | 11/67 | 2.36 | -0.24 (5.00) |
| what-if: new + gaze_down counted | 28/93 | 6/16 | 13/53 | 1/11 | 5/8 | 3/5 | 20/67 | 2.36 | 1.02 (4.00) |
false events by kind: old {'gaze_away': 13}; new {'face_absent': 10, 'gaze_away': 1, 'phone_detected': 3}

## actor: subject1, subject2, subject3
gt intervals per type: {'1': 13, '2': 11, '3': 11, '5': 8, '6': 5}; honest time 1729 s
|  | all | type 1 | type 2 | type 3 | type 5 | type 6 | all >=5 s | false/10 min | median offset s (abs) |
|---|---|---|---|---|---|---|---|---|---|
| old (proctor.js port) | 4/48 | 0/13 | 4/11 | 0/11 | 0/8 | 0/5 | 2/34 | 0.00 | -1.24 (2.00) |
| new (server rules) | 10/48 | 0/13 | 4/11 | 0/11 | 5/8 | 1/5 | 4/34 | 0.35 | -1.62 (2.24) |
| what-if: new + gaze_down counted | 19/48 | 6/13 | 4/11 | 1/11 | 5/8 | 3/5 | 13/34 | 0.35 | 0.00 (2.24) |
false events by kind: old {}; new {'gaze_away': 1}

## real: subject10, subject11
gt intervals per type: {'1': 3, '2': 42, '3': 0, '5': 0, '6': 0}; honest time 1824 s
|  | all | type 1 | type 2 | type 3 | type 5 | type 6 | all >=5 s | false/10 min | median offset s (abs) |
|---|---|---|---|---|---|---|---|---|---|
| old (proctor.js port) | 7/45 | 0/3 | 7/42 | - | - | - | 5/33 | 4.28 | 9.28 (11.72) |
| new (server rules) | 9/45 | 0/3 | 9/42 | - | - | - | 7/33 | 4.28 | 5.00 (9.28) |
| what-if: new + gaze_down counted | 9/45 | 0/3 | 9/42 | - | - | - | 7/33 | 4.28 | 5.00 (9.28) |
false events by kind: old {'gaze_away': 13}; new {'face_absent': 10, 'phone_detected': 3}
```

Tóm tắt: báo nhầm 5,07 -> 2,36 trên 10 phút (cũ: 2,20), còn 19/93 khoảng trúng (cũ 11/93); nếu tính thêm `gaze_down`: 28/93 với 2,36.
Riêng sinh viên thật: báo nhầm 8,55 -> 4,28 (bằng luật cũ 4,28), trúng 9/45 (cũ 7/45).

| Trường | Mặc định | Đề xuất | Bằng chứng |
|---|---|---|---|
| `phone_k` | 2 | 3 | báo nhầm điện thoại 10 -> 3, vẫn 5/8 type 5 |
| `gaze_enter_s` | 3,0 | 5,0 | báo nhầm `gaze_away` 3 -> 1, không mất khoảng nào (như luật cũ) |
| `eye_h_thresh`, `eye_v_thresh` | 0,35 | 0,40 | báo nhầm `gaze_away` 3 -> 1, không mất khoảng nào; 5-10 % khung sạch vượt 0,35 |
| `face_absent_s` | 5,0 | 10,0 | báo nhầm `face_absent` 17 -> 10, mất 2 khoảng; **cần xem tay trước vì chưa biết "mất mặt" là thật hay do cúi** |
| tính `gaze_down` ở P3 | không | **cân nhắc** | ở cấu hình mặc định: +15 khoảng (type 1 3 -> 11/16) với +0,8 báo nhầm/10 phút; ở cấu hình đề xuất +9 khoảng, +0,0; ở OA giữ không tính |

Không đề xuất đổi: `gaze_yaw_deg`, `gaze_pitch_deg`, `gaze_baseline_s`, `face_min_h`, `face_min_score`, `multi_face_min_s`,
`low_light_mean`, `static_*` (không có tín hiệu hay không đủ dữ liệu).

## Chưa đo được, cần làm sau

- Âm thanh (`speech_during_oa`, `other_voice`) trên `.wav` của OEP.
- 19 subject còn lại của OEP (chỉ có `gt.txt`); thêm sinh viên thật để có tập kiểm riêng.
- Clip tự quay: poster/ảnh tĩnh, poster bị đẩy nhiều lần (L2), `video_frozen` và `recording_gap` thật (hiện chỉ kiểm bằng clip tổng
  hợp trong test), điện thoại thật.
- Giải nghĩa các loại 1, 2, 3, 5, 6 của OEP (bài báo; xem `fetch_oep.md`).
