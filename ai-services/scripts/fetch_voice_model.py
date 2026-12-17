"""Tải mô hình nhúng giọng nói (speaker embedding) cho cảm biến other_voice lúc build image; không commit kết quả.

Chỉ thư viện chuẩn, không import `app` (chạy được trước khi app/ được chép vào image). Kiểm sha256 đã ghim; lệch thì thoát
mã 1 và không ghi gì. Giấy phép được xác nhận trên trang nguồn lúc tải (như fetch_vi_words.py); khác bảng thì cũng thoát
mã 1 và không ghi gì.

Mô hình (Claude chọn, sau khi so các ứng viên trong bản phát hành sherpa-onnx "speaker-recongition-models" [sic]):
  Tên      : wespeaker_en_voxceleb_resnet34.onnx (WeSpeaker ResNet34, huấn luyện trên VoxCeleb, 16 kHz, vector 256 chiều,
             fbank 80 chiều, ~25,3 MiB, chạy CPU). Lấy bản thường, không phải bản "_LM" (large-margin cho đoạn dài).
  URL      : https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/
             wespeaker_en_voxceleb_resnet34.onnx
  sha256   : 6928c40c3b5c695352998c261cb6f2250c4e52a991e324c0f63c2e10fe7c31f8 (khớp digest GitHub của asset). Asset được
             upload lại ngày 07/12/2026 (26.534.404 byte, trước là 26.534.365 byte, sha256 5ef208a9…57fe94): đã so trên cùng
             3 đoạn tiếng, vector của bản mới và bản cũ trùng nhau (cosine 1,0), nên chỉ đổi hash ghim.
  Giấy phép: CC BY 4.0 (Creative Commons Attribution 4.0 International). Tài liệu docs/pretrained.md của WeSpeaker nói mô
             hình huấn luyện trên VoxCeleb theo giấy phép của bộ dữ liệu, tức CC BY 4.0; cho phép dùng thương mại với điều
             kiện ghi công, dẫn giấy phép và nêu chỗ đã sửa. Apache-2.0 chỉ là giấy phép MÃ NGUỒN của WeSpeaker (thẻ mô hình
             trên Hugging Face cũng ghi apache-2.0, nhưng không phải giấy phép của trọng số). Ghi công: WeSpeaker (wenet-e2e),
             dữ liệu VoxCeleb (Nagrani, Chung, Zisserman và cộng sự); bản ONNX do k2-fsa/sherpa-onnx chuyển đổi. Trang nguồn
             được ghim theo commit (không dùng nhánh master) và được kiểm lúc tải.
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
MODEL_SHA256 = "6928c40c3b5c695352998c261cb6f2250c4e52a991e324c0f63c2e10fe7c31f8"
MODEL_MAX_BYTES = 30_000_000  # the pinned file is ~26.5 MB; refuse anything much bigger before reading it all
WESPEAKER_COMMIT = "9fecd6cb4f47475d01761d87c826298dff4ef18c"  # wenet-e2e/wespeaker master on 2026-11-26 (ghim, không dùng master)
LICENSE_URL = f"https://raw.githubusercontent.com/wenet-e2e/wespeaker/{WESPEAKER_COMMIT}/docs/pretrained.md"
LICENSE_NAME = "Creative Commons Attribution 4.0 International (CC BY 4.0)"
LICENSE_CREDIT_URL = "https://creativecommons.org/licenses/by/4.0/"
CODE_LICENSE_URL = f"https://raw.githubusercontent.com/wenet-e2e/wespeaker/{WESPEAKER_COMMIT}/LICENSE"
TIMEOUT = 120


def _get(url: str):
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "voxhire-fetch-voice-model"}),
                                  timeout=TIMEOUT)


def check_license() -> str:
    """Trả về đoạn giấy phép trong docs/pretrained.md; ném RuntimeError nếu không còn nói mô hình VoxCeleb theo CC BY 4.0."""
    with _get(LICENSE_URL) as resp:
        text = resp.read(500_000).decode("utf-8", errors="replace")
    flat = " ".join(text.split())
    if "VoxCeleb" not in flat or "Creative Commons Attribution 4.0" not in flat or "license of" not in flat:
        raise RuntimeError("WeSpeaker pretrained-model license text differs from CC BY 4.0 for VoxCeleb; nothing written")
    start = flat.index("The pretrained model")
    return flat[start:start + 400].split(" ## ")[0].strip()  # stop before the next heading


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
    header = (f"Model: wespeaker_en_voxceleb_resnet34.onnx (WeSpeaker ResNet34 trained on VoxCeleb), saved as voice_embed.onnx\n"
              f"Source: {MODEL_URL}\n"
              f"Model sha256: {MODEL_SHA256}\n"
              f"License: {LICENSE_NAME}, {LICENSE_CREDIT_URL}\n"
              "Credit: WeSpeaker (https://github.com/wenet-e2e/wespeaker) pretrained model; training data VoxCeleb "
              "(A. Nagrani, J. S. Chung, A. Zisserman et al., https://www.robots.ox.ac.uk/~vgg/data/voxceleb/).\n"
              "Changes: converted to ONNX by k2-fsa/sherpa-onnx (https://github.com/k2-fsa/sherpa-onnx); "
              "saved here under the name voice_embed.onnx, otherwise unmodified.\n"
              f"License basis (WeSpeaker docs/pretrained.md at commit {WESPEAKER_COMMIT}): {LICENSE_URL}\n"
              f"Note: Apache-2.0 ({CODE_LICENSE_URL}) is the license of WeSpeaker's source code, not of these weights.\n"
              f"Downloaded: {today}\n\n")
    license_text = "Excerpt from WeSpeaker docs/pretrained.md:\n" + license_text + "\n"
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
