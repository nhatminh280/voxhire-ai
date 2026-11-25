"""Tải mô hình nhúng giọng nói (speaker embedding) cho cảm biến other_voice lúc build image; không commit kết quả.

Chỉ thư viện chuẩn, không import `app` (chạy được trước khi app/ được chép vào image). Kiểm sha256 đã ghim; lệch thì thoát
mã 1 và không ghi gì. Giấy phép được xác nhận trên trang nguồn lúc tải (như fetch_vi_words.py); khác bảng thì cũng thoát
mã 1 và không ghi gì.

Mô hình (Claude chọn, sau khi so các ứng viên trong bản phát hành sherpa-onnx "speaker-recongition-models" [sic]):
  Tên      : wespeaker_en_voxceleb_resnet34.onnx (WeSpeaker ResNet34, huấn luyện trên VoxCeleb, 16 kHz, vector 256 chiều,
             fbank 80 chiều, ~25,3 MiB, chạy CPU). Lấy bản thường, không phải bản "_LM" (large-margin cho đoạn dài).
  URL      : https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/
             wespeaker_en_voxceleb_resnet34.onnx
  sha256   : 5ef208a9da1453335308a6b6f4e6dfbd7e183a38b604de0a57664f45d257fe94 (khớp digest GitHub của asset)
  Giấy phép: Apache License 2.0 (kho wenet-e2e/wespeaker: LICENSE; thẻ mô hình Wespeaker/wespeaker-voxceleb-resnet34 trên
             Hugging Face ghi apache-2.0). Dữ liệu huấn luyện VoxCeleb: CC BY 4.0, cho phép dùng thương mại (tài liệu
             pretrained của WeSpeaker nêu giấy phép của bộ dữ liệu). Cả hai đều cho phép dùng thương mại.
  Loại     : NeMo TitaNet-small (40 MB, vượt giới hạn 30 MB); 3D-Speaker CAM++ en-voxceleb (29,6 MB, sát giới hạn, bản
             sherpa-onnx không có digest giấy phép riêng).

Dùng: python scripts/fetch_voice_model.py --out <thư mục>   ->  <thư mục>/voice_embed.onnx, <thư mục>/LICENSE-voice_embed.txt
"""
import argparse
import datetime
import hashlib
import os
import sys
import urllib.request
from pathlib import Path

MODEL_URL = ("https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/"
             "wespeaker_en_voxceleb_resnet34.onnx")
MODEL_SHA256 = "5ef208a9da1453335308a6b6f4e6dfbd7e183a38b604de0a57664f45d257fe94"
MODEL_MAX_BYTES = 30_000_000  # the pinned file is ~26.5 MB; refuse anything much bigger before reading it all
LICENSE_URL = "https://raw.githubusercontent.com/wenet-e2e/wespeaker/master/LICENSE"
LICENSE_NAME = "Apache License 2.0"
DATA_LICENSE_PAGE = "https://github.com/wenet-e2e/wespeaker/blob/master/docs/pretrained.md"
TIMEOUT = 120


def _get(url: str):
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "voxhire-fetch-voice-model"}),
                                  timeout=TIMEOUT)


def check_license() -> str:
    """Trả về văn bản giấy phép đã xác nhận là Apache 2.0; ném RuntimeError nếu khác bảng."""
    with _get(LICENSE_URL) as resp:
        text = resp.read(200_000).decode("utf-8", errors="replace")
    if "Apache License" not in text or "Version 2.0" not in text:
        raise RuntimeError("license text at the source differs from Apache 2.0; nothing written")
    return text


def download() -> bytes:
    """Tải mô hình về bộ nhớ (~26 MB), kiểm kích thước và sha256 đã ghim."""
    with _get(MODEL_URL) as resp:
        data = resp.read(MODEL_MAX_BYTES + 1)
    if len(data) > MODEL_MAX_BYTES:
        raise RuntimeError(f"model larger than {MODEL_MAX_BYTES} bytes; nothing written")
    got = hashlib.sha256(data).hexdigest()
    if got != MODEL_SHA256:
        raise RuntimeError(f"sha256 mismatch (got {got}); nothing written")
    return data


def _write_atomic(path: Path, data: bytes) -> None:
    """Ghi vào file tạm cùng thư mục rồi os.replace: lỗi giữa chừng không để lại file cụt."""
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def write_outputs(out: Path, model: bytes, license_text: str) -> None:
    """Ghi LICENSE trước, mô hình sau cùng (mô hình không bao giờ tồn tại mà thiếu LICENSE)."""
    out.mkdir(parents=True, exist_ok=True)
    today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
    header = (f"Model: wespeaker_en_voxceleb_resnet34.onnx (WeSpeaker ResNet34, VoxCeleb), saved as voice_embed.onnx\n"
              f"Source: {MODEL_URL}\n"
              f"Model sha256: {MODEL_SHA256}\n"
              f"License: {LICENSE_NAME} (wenet-e2e/wespeaker; Hugging Face model card Wespeaker/wespeaker-voxceleb-resnet34)\n"
              f"License text source: {LICENSE_URL}\n"
              f"Training data: VoxCeleb, CC BY 4.0 (see {DATA_LICENSE_PAGE})\n"
              f"Downloaded: {today}\n\n")
    _write_atomic(out / "LICENSE-voice_embed.txt", (header + license_text).encode("utf-8"))
    _write_atomic(out / "voice_embed.onnx", model)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", required=True, type=Path, help="thư mục ghi voice_embed.onnx và LICENSE-voice_embed.txt")
    args = ap.parse_args(argv)
    try:
        license_text = check_license()
        model = download()
        write_outputs(args.out, model, license_text)
    except Exception as exc:  # mạng, giấy phép, sha256 lệch, ghi lỗi: không để lại file cụt
        print(f"voice_model: failed ({type(exc).__name__}: {exc})", file=sys.stderr)
        return 1
    print(f"voice_model: {len(model)} bytes -> {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
