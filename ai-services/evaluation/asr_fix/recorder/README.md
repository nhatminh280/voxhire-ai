# Trang thu âm bộ câu đo ASR

Trang web nhỏ (Gradio) để 3 thành viên ghi âm 50 đoạn của bộ đo ngay trong trình duyệt. Bản ghi lưu **trên máy chạy trang này**, không qua dịch vụ ngoài nào ngoài đường hầm `gradio.live` của Gradio. Yêu cầu: Python 3.10+ và `ffmpeg` (`/usr/bin/ffmpeg`).

## Cài đặt (một lần)

```bash
cd ai-services/evaluation/asr_fix/recorder
python3 -m venv .venv            # .venv đã được gitignore
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m pytest -q    # tuỳ chọn: chạy test
```

## Chạy

```bash
.venv/bin/python app.py --share --code <MA-TRUY-CAP>
```

- `--share` tạo link `https://....gradio.live` (hết hạn sau khoảng 1 tuần, mỗi lần chạy lại link mới). Micro trình duyệt cần https, link này đã có.
- `--code` bắt người vào nhập mã ở màn hình đầu, để người lạ có link cũng không dùng được. Bỏ `--code` thì không hỏi mã.
- Chạy cục bộ không chia sẻ: `.venv/bin/python app.py` rồi mở `http://127.0.0.1:7860` (`--port` để đổi cổng).

## Gửi cho đồng đội

1. Link `gradio.live` in ra trong terminal.
2. Mã truy cập (gửi riêng, không dán cùng chỗ với link nếu kênh có người ngoài nhóm).
3. File `kit/HUONG-DAN-GHI-AM.md` và mã người nói của từng người (`nguoi1`, `nguoi2`, `nguoi3`). Máy của người chủ đồ án phải mở và đang chạy lệnh trên suốt lúc mọi người ghi.

Mỗi người chọn đúng mã của mình, tick cam kết, thử micro, rồi đọc lần lượt. Đóng trình duyệt giữa chừng cũng được: lần sau vào lại với cùng mã người nói, trang tự nhảy tới câu chưa ghi đầu tiên.

## File nằm ở đâu

```
ai-services/evaluation/asr_fix/data/<nguoi>/<nguoi>_<id>.wav   (16 kHz, mono, 16-bit)
ai-services/evaluation/asr_fix/data/<nguoi>/meta.jsonl         (id, file, duration_s, peak_dbfs, rms_dbfs, recorded_at, user_agent)
```

`data/` bị git bỏ qua. Ghi lại một câu sẽ ghi đè file và dòng `meta.jsonl` của câu đó. Ai xin xoá thì xoá thư mục `data/<nguoi>/`.

## Dừng

Bấm `Ctrl+C` trong terminal đang chạy `app.py`. Link `gradio.live` hết tác dụng ngay.
