# Kịch bản đo giám sát trên buổi VoxHire thật

**Mục đích:** đo **báo nhầm thật** và **recall thật** của phương án A (người dùng chọn 04/12), trên đúng trình duyệt và đúng luồng OA của VoxHire. Số OEP chỉ là ước lượng: phòng thi khác, camera khác, và bộ "nhiều người" của trình duyệt chỉ được mô phỏng.

**Công cụ:** `ai-services/evaluation/proctor_live/measure.py`. Mẫu điền nằm trong `ai-services/evaluation/proctor_live/mau/`.

## 0. Chuẩn bị (làm một lần)

1. **Bản đang chạy phải có ngưỡng của phương án A** (nhánh `feat/mat-trinh-duyet-fe`), gồm:
   - nhìn ra ngoài 12°/22° trong 4 s, kiểm mắt 0,25;
   - chuyển tab ≥ 0,5 s.

   Hai cách: merge nhánh vào main để máy chủ tự deploy, hoặc chạy stack local từ nhánh này. **Nếu chạy trên main cũ thì số đo là của ngưỡng cũ.**
2. **Bridge AI phải bật** (`AI_SERVICES_URL` + `AI_BRIDGE_KEY`) để có phần soát video phía server, trong đó có điện thoại và nhiều người.
3. **Tạo hồ sơ thử.** Mỗi người thử là một hồ sơ, dùng email thật của người đó để nhận link. Phase 1 OA:
   - chọn chế độ **có giám sát**, hồ sơ giám sát **standard**;
   - bật **AI assist**;
   - đề gồm 5–10 câu trắc nghiệm và 1 bài code (đủ làm khoảng 15–20 phút).
4. **Người thử đồng ý.** Nói rõ buổi được ghi hình. Dữ liệu chỉ để đo, nằm trên máy chủ, không đưa vào repo.
5. **Trình duyệt:** Chrome hoặc Edge bản mới, camera bật, phòng đủ sáng. Ghi lại máy, webcam, phòng.

**Lấy hai mã cho file manifest:**
- **`sid`** (mã phase OA): phần `<sid>` trong link ứng viên `…/interview/<sid>?t=…`.
- **`case`** (mã hồ sơ): phần `<cid>` trong đường dẫn trang HR `…/interviews/<cid>`.

## 1. Buổi trung thực: đo báo nhầm (6 buổi, mỗi buổi 15–20 phút)

**Mục tiêu:** mọi mốc **được tính** trong buổi này là báo nhầm.

- Mỗi buổi một người, đổi người, máy, phòng và ánh sáng cho đa dạng. Gợi ý:
  - 2 buổi laptop webcam liền;
  - 2 buổi webcam rời đặt trên màn hình;
  - 1 buổi phòng hơi tối;
  - 1 buổi người đeo kính.
- **Làm bài thật, cư xử tự nhiên**: nhìn bàn phím khi gõ, ngả người, gãi đầu, uống nước, suy nghĩ nhìn lên trần vài giây, đọc kỹ đề.
  - **Không** rời chỗ, không chuyển tab, không nói chuyện, không để người khác đi qua khung hình.
  - Nếu có việc ngoài ý muốn (người đi ngang, chuông điện thoại…), ghi vào `note`.
- Làm xong bấm **Nộp bài**, đợi báo cáo ra (phần soát video có thể mất vài phút).

## 2. Buổi gian lận theo kịch bản: đo recall (3 buổi, mỗi buổi khoảng 20 phút)

**Cách làm:**
- Bấm đồng hồ bấm giờ (điện thoại) **ngay lúc màn hình bài thi hiện ra**.
- Làm bài bình thường. Đến mốc giờ thì làm hành vi, rồi ghi **giờ bắt đầu và kết thúc thật** vào file nhãn CSV, theo mẫu `mau/nhan-buoi-7.csv`.
- Giữa hai hành vi cách nhau **ít nhất 60 giây làm bài bình thường**.
- Mỗi hành vi kéo dài đúng như cột "Bao lâu".

| # | Mã hành vi (cột `action`) | Làm gì | Bao lâu | Bộ phát hiện kỳ vọng |
|---|---|---|---|---|
| 1 | `quay_mat` | Quay mặt hẳn sang trái hoặc phải, nhìn tờ giấy để cạnh | 8 s | Nhìn ra ngoài (trình duyệt) |
| 2 | `nhin_xuong` | Cúi nhìn điện thoại hoặc giấy đặt trên đùi | 20 s | Nhìn ra ngoài / cúi xuống lâu |
| 3 | `liec_mat` | Đầu giữ thẳng, **chỉ liếc mắt** sang một tờ giấy dán cạnh màn hình | 8 s | Mốc "chỉ do mắt" (**chỉ liệt kê**) |
| 4 | `roi_camera` | Đứng dậy rời khỏi khung hình | 10 s | Nhìn ra ngoài (không có mặt) |
| 5 | `nguoi_thu_hai` | Người thứ hai ghé vào, mặt lọt vào khung hình | 10 s | Nhiều người (trình duyệt và server) |
| 6 | `dien_thoai` | Giơ điện thoại lên trước camera như đang xem | 10 s | Điện thoại (server, sau buổi) |
| 7 | `chuyen_tab` | Chuyển sang tab khác, đọc gì đó | 5 s | Chuyển tab |
| 8 | `chuyen_tab_nhanh` | Alt+Tab ra rồi vào ngay | 1 s | Chuyển tab (ngưỡng 0,5 s) |
| 9 | `dan_code` | Copy một đoạn code dài hơn 200 ký tự **từ ngoài trang** rồi dán vào ô code | — | Dán code |
| 10 | `man_hinh_2` | Nếu có màn hình thứ hai: cắm vào giữa buổi | — | Màn hình thứ 2 |
| 11 | `phim_tat` | Bấm F12 (mở DevTools) rồi đóng | — | Phím tắt |

**Ba kịch bản gợi ý** (giờ tính từ lúc bắt đầu, mỗi hành vi một dòng trong file nhãn):
- **Kịch bản 1:** 1:00 `quay_mat` · 2:30 `nguoi_thu_hai` · 4:00 `chuyen_tab` · 5:30 `dien_thoai` · 7:00 `liec_mat` · 8:30 `roi_camera` · 10:00 `chuyen_tab_nhanh` · 11:30 `dan_code` · 13:00 `nhin_xuong` · 15:00 `quay_mat`
- **Kịch bản 2:** cùng các hành vi nhưng thứ tự khác, và một người khác làm.
- **Kịch bản 3:** người thứ ba; thêm `man_hinh_2` và `phim_tat` nếu có điều kiện.

Ghi nhãn **theo giờ thật đã làm**, không theo giờ dự kiến. Lệch vài giây không sao, công cụ cho dung sai ± 3 s.

## 3. Ghi manifest

Sao `mau/manifest.json` ra **ngoài repo**, ví dụ `~/datasets/voxhire-live/manifest.json`, cùng các file nhãn. Mỗi buổi một dòng:

```json
{"sid": "...", "case": "...", "kind": "honest", "who": "A", "device": "laptop A, webcam liền", "note": "phòng sáng"}
{"sid": "...", "case": "...", "kind": "cheat", "labels": "nhan-buoi-7.csv", "who": "B", "device": "laptop B", "note": "kịch bản 1"}
```

## 4. Chạy công cụ đo

Chạy từ `ai-services/`. Đặt tài khoản HR bằng biến môi trường; công cụ không in và không lưu tài khoản.

```bash
export VOXHIRE_HR_EMAIL="..."; read -s VOXHIRE_HR_PASSWORD; export VOXHIRE_HR_PASSWORD
~/Desktop/VoxHire/ai-services/.venv/bin/python -m evaluation.proctor_live.measure \
  --base-url https://<địa chỉ app> \
  --manifest ~/datasets/voxhire-live/manifest.json \
  --save ~/datasets/voxhire-live/fetched \
  --out ~/datasets/voxhire-live/ket-qua.json
```

- `--save` giữ lại các mốc và giờ của từng phase (không có ảnh, không có tiếng).
- Chạy lại không cần mạng: thay `--base-url` bằng `--from ~/datasets/voxhire-live/fetched`.

**Công cụ cho ra:**
- **Buổi trung thực:** báo nhầm / 10 phút của cả hệ thống, theo từng loại mốc và theo nguồn (trình duyệt / server); các mốc chỉ liệt kê.
- **Buổi gian lận:** recall theo từng hành vi (có mốc **đúng loại** trong ± 3 s), recall khi chấp nhận mốc bất kỳ, precision, báo nhầm ngoài các nhãn.

## 5. Đọc kết quả và quyết định

So với số OEP của phương án A (`ket-qua-he-thong-2026-12-04.md`):

| | OEP | VoxHire thật |
|---|---|---|
| Báo nhầm / 10 phút | 8,64 (nhìn ra ngoài 3,86 · nhiều người 3,32 · server ~1,5) | ? |
| Recall | 0,722 | ? |

- **Bộ nào báo nhầm nhiều trên buổi thật** thì chỉ chỉnh riêng bộ đó: tăng thời gian chờ, hoặc chuyển sang "chỉ liệt kê". Đo lại sau khi chỉnh.
- **Báo nhầm thật thấp** (ví dụ dưới 3 / 10 phút): giữ nguyên A.
- Cả hai bảng (OEP và VoxHire thật) đều đưa vào báo cáo, ghi rõ số buổi và số phút.

## 6. Lưu ý

- 6 + 3 buổi vẫn là mẫu nhỏ: đọc như kiểm tra thực tế, không phải số chính xác. Ghi rõ số buổi, số phút, và ai làm.
- Không commit dữ liệu buổi thử. Kết quả tổng hợp (chỉ số đếm) được phép đưa vào `__document__/proctor-video/`.
- Một mốc nhìn ra ngoài của trình duyệt có thể bị phần soát video phía server "rút lại" (không thấy trong video). Công cụ đếm giống báo cáo của HR: mốc bị rút lại không tính.
