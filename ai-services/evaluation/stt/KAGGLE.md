# Chạy faster-whisper trên Kaggle và Azure (hướng dẫn từng bước)

Mục tiêu: chạy thêm 6 lượt `fw-phowhisper-large` và `fw-whisper-v3` (mỗi cái 3 chế độ: `plain`, `vocab` = prompt là danh sách thuật ngữ, `vocabnat` = prompt là đoạn văn tự nhiên) trên GPU T4 miễn phí của Kaggle,
và (nếu có khoá) lượt `azure-vi`. Sau đó gộp vào báo cáo.

Mọi lệnh dưới đây chạy trong thư mục `ai-services/evaluation/stt` của repo, dùng venv của thư mục này (`.venv/bin/python`).

## Phần 1. Kaggle

### Bước 1. Đóng gói dữ liệu

```bash
.venv/bin/python pack_kaggle.py
```

Lệnh này tạo file `kaggle_bundle.zip` (khoảng 75 MB) gồm âm thanh, `manifest.jsonl` và `prompts.json` (prompt vocab và vocabnat giống hệt lượt Groq). Chạy lại `pack_kaggle.py` sau khi đổi prompt, để zip luôn có `vocabnat_prompt`.
File này chứa lời thoại gốc của dữ liệu, nên **không commit** (đã nằm trong `.gitignore`).

### Bước 2. Tạo Dataset riêng tư trên Kaggle

1. Vào kaggle.com, đăng nhập, bấm **Create** rồi **New Dataset**.
2. Kéo file `kaggle_bundle.zip` vào. Kaggle sẽ tự giải nén.
3. Đặt tên (ví dụ `voxhire-stt-bench`) và chọn **Private**. ViMedCSS có license CC-BY-4.0, nhưng vẫn để Private cho chắc.
4. Bấm **Create**.

### Bước 3. Tạo notebook và chạy

1. Trên Kaggle bấm **Create** rồi **New Notebook**.
2. Menu **File** rồi **Import Notebook**, chọn file `kaggle_faster_whisper.ipynb` trong thư mục này.
3. Bên phải, mục **Input** bấm **Add Input** rồi chọn Dataset ở Bước 2.
4. Bên phải, mục **Session options** (hoặc menu Settings):
   - **Accelerator**: chọn **GPU T4 x2** (notebook chỉ dùng một GPU).
   - **Internet**: bật **On** (cần để tải model từ Hugging Face; lần đầu Kaggle có thể bắt xác minh số điện thoại).
5. Bấm **Run All**.

Thời gian chạy (ước lượng thô, chưa đo trên Kaggle): tải hai model khoảng 5 đến 10 phút, rồi mỗi lượt 340 clip khoảng 5 đến 15 phút,
tổng cộng sáu lượt thường khoảng 45 đến 100 phút. Đây là con số ước lượng, không phải số đo.

Ô đầu tiên báo lỗi hoặc ô "Tìm dữ liệu" thấy GPU = 0 thì kiểm tra lại Accelerator và Internet ở bước 4.

Nếu Kaggle bị ngắt giữa chừng: chỉ cần **Run All** lại trong cùng phiên, notebook bỏ qua các clip đã ghi và chạy tiếp. Nếu phiên bị xoá hẳn thì file đã ghi cũng mất,
lúc đó chạy lại từ đầu.

Ô kiểm tra ở đầu sẽ in id model và mã revision trên Hugging Face; ô chạy tải model đúng revision đó (`revision=`), nên số liệu gắn với một bản model cụ thể. Hai model dùng là:
`kiendt/PhoWhisper-large-ct2` (PhoWhisper-large do bên thứ ba chuyển sang CT2) và `Systran/faster-whisper-large-v3`.

### Bước 4. Tải kết quả về

1. Chạy xong, vào tab **Output** của notebook (hoặc panel bên phải), mở thư mục `/kaggle/working/runs/`.
2. Tải về 6 file: `fw-phowhisper-large-{plain,vocab,vocabnat}.jsonl`, `fw-whisper-v3-{plain,vocab,vocabnat}.jsonl`,
   và file `fw-meta.json` (phiên bản thư viện, GPU, revision model; báo cáo sẽ trích dẫn).
3. Chép 7 file này vào `ai-services/evaluation/stt/runs/` (đừng xoá các file Groq đang có).

### Bước 5. Chấm điểm và tạo báo cáo

```bash
.venv/bin/python score.py
.venv/bin/python report.py --date 2026-11-02   # --date chỉ là ngày lập báo cáo (tên file); file nằm ở ../__document__/stt-benchmark/
```

`--date` **không** phải ngày chạy: mỗi dòng kết quả đã ghi `run_date`, và `fw-meta.json` ghi ngày chạy Kaggle; báo cáo in ngày chạy riêng cho từng nơi chạy (Groq, Kaggle, Azure).
`report.py` tự gộp mọi file trong `runs/`, cấu hình mới tự xuất hiện trong mọi bảng. Lượt nào có số câu khác manifest (ví dụ chạy thử `--limit`) bị gắn CHƯA ĐỦ và loại khỏi phần tóm tắt.

### Nếu GPU báo thiếu thư viện cuDNN

Triệu chứng: lỗi kiểu `Could not load library libcudnn...` khi tải model. Thử ở một ô mới rồi **Restart session** và Run All lại:

```
!pip install -q "nvidia-cudnn-cu12==9.*" "nvidia-cublas-cu12"
```

Ô "Tìm dữ liệu" của notebook tự nạp trước các thư viện này nếu có. Phần này chưa được thử trên Kaggle thật.

## Phần 1b. Kaggle cho hai bộ mới (FLEURS vi và vi-asr-tech-test)

Hai bộ mới (`fleurs`, `techtest`) chỉ có âm thanh sạch và có notebook riêng, `kaggle_faster_whisper_bo_moi.ipynb`. Mỗi model chạy ba lượt:
`fleurs` chế độ `plain`, `techtest` chế độ `plain`, `techtest` chế độ `it` (prompt IT cố định, giống lượt Groq `--mode it`). Notebook cũ ở Phần 1 không đổi.

1. Đóng gói (cần đã chạy `prepare.py` cho hai bộ này; thiếu thì lệnh báo tên file thiếu):

   ```bash
   .venv/bin/python pack_kaggle.py --sets fleurs,techtest --out kaggle_bundle_bo_moi.zip
   ```

   Zip gồm `manifest.fleurs.jsonl`, `manifest.techtest.jsonl`, `prompts.json` (chỉ có `it_prompt`) và `data/<bộ>/clean/*.wav`. Không commit (đã nằm trong `.gitignore`).
2. Tạo Dataset **Private** từ zip này (như Phần 1, Bước 2). `vi-asr-tech-test` là **CC BY-NC 4.0** (phi thương mại, phải ghi nguồn): không để Dataset hay zip công khai.
3. Tạo notebook, nhập `kaggle_faster_whisper_bo_moi.ipynb`, thêm Dataset ở trên, bật **GPU T4** và **Internet On**, rồi **Run All** (như Phần 1, Bước 3). Bị ngắt thì Run All lại trong cùng phiên, notebook bỏ qua id đã ghi.
4. Tải về từ `/kaggle/working/runs/`: `fleurs/fw-{phowhisper-large,whisper-v3}-plain.jsonl`, `techtest/fw-{phowhisper-large,whisper-v3}-{plain,it}.jsonl` và `fw-meta.json`
   (6 file kết quả cộng một file meta; tên thư mục con giữ nguyên). Chép vào `ai-services/evaluation/stt/runs/bo-moi/` (`fleurs/`, `techtest/` và `fw-meta.json`).

## Phần 2. Azure

Cần một tài nguyên Azure Speech (portal.azure.com, loại **Speech**). Lấy **Key** và **Region** (ví dụ `southeastasia`) ở mục Keys and Endpoint.

### Bước 1. Đặt biến môi trường trong shell

```bash
export AZURE_SPEECH_KEY='dán-khoá-vào-đây'
export AZURE_SPEECH_REGION='southeastasia'
```

Chỉ đặt trong shell đang dùng. Không ghi khoá vào file, không commit, không dán vào chat. Script không bao giờ in khoá.
Thiếu một trong hai biến, script thoát với mã 2 và báo bằng tiếng Việt, trước khi gọi mạng.

### Bước 2. Xem ước tính chi phí (không gọi API)

```bash
.venv/bin/python run_azure.py --mode plain --dry-run
.venv/bin/python run_azure.py --mode vocab --dry-run
.venv/bin/python run_azure.py --mode vocabnat --dry-run
```

Giá dùng trong script: 1,00 USD cho mỗi giờ âm thanh (Speech to Text real-time Standard, tính theo giây). Nguồn và ngày tra cứu nằm trong comment
đầu `run_azure.py`; hãy kiểm tra lại giá trên trang Azure trước khi chạy lớn. Trần chi phí là 3 USD cho một lần chạy; ước tính vượt trần thì script dừng.

### Bước 3. Chạy thật

```bash
.venv/bin/python run_azure.py --mode plain
.venv/bin/python run_azure.py --mode vocab    # Phrase List với cùng thuật ngữ oracle như prompt Groq
.venv/bin/python run_azure.py --mode vocabnat # Phrase List với đúng các thuật ngữ dùng trong đoạn văn vocabnat
```

Kết quả: `runs/azure-vi-plain.jsonl`, `runs/azure-vi-vocab.jsonl`, `runs/azure-vi-vocabnat.jsonl`. Bị ngắt thì chạy lại cùng lệnh, script chạy tiếp từ clip chưa xong.
Sau đó chạy `score.py` và `report.py` như Phần 1, Bước 5.
