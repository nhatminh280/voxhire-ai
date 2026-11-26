"""Tải 3 mô hình MediaPipe cho bước xem lại video ở server lúc build image; không commit kết quả.

Chỉ thư viện chuẩn, không import `app` (chạy được trước khi app/ được chép vào image). Mỗi file có sha256 đã ghim; lệch
thì thoát mã 1 và không ghi gì (không để lại file cụt, ghi file tạm rồi os.replace). Thiếu một file thì dịch vụ coi như
không có mô hình và bước kiểm video tắt (một dòng log "not checked").

Mô hình (Claude chọn) và giấy phép: tất cả Apache License 2.0, dùng thương mại được; không dùng YOLO/Ultralytics.
  face_landmarker.task        3.76 MB   FaceLandmarker (FaceMesh V2 + blendshape V2): 478 điểm, 52 blendshape, ma trận biến
                                        đổi mặt. Thẻ mô hình "Model Card MediaPipe Face Mesh V2" và "Model Card Blendshape
                                        V2" ghi "LICENSED UNDER Apache License, Version 2.0"; HF litert-community ghi apache-2.0.
  blaze_face_short_range.tflite 0.23 MB BlazeFace tầm gần (mặt trong ảnh gần như chính diện, webcam); thẻ "MediaPipe
                                        BlazeFace Model Card (Short Range)" ghi Apache License, Version 2.0.
  efficientdet_lite2.tflite   12.1 MB   EfficientDet-Lite2 float16 trên COCO (có lớp "cell phone"); trang HF
                                        litert-community/MediaPipe-ObjectDetector-EfficientDet-Lite2 ghi apache-2.0 (cùng
                                        sha256 với bản trên storage.googleapis.com).

Dùng: python scripts/fetch_vision_models.py --dest <thư mục>  ->  3 file mô hình + LICENSE-vision_models.txt
"""
import argparse
import datetime
import hashlib
import os
import sys
import urllib.request
from pathlib import Path

_BASE = "https://storage.googleapis.com/mediapipe-models"
MODEL_FILES = {
    "face_landmarker.task": f"{_BASE}/face_landmarker/face_landmarker/float16/1/face_landmarker.task",
    "blaze_face_short_range.tflite": f"{_BASE}/face_detector/blaze_face_short_range/float16/1/blaze_face_short_range.tflite",
    "efficientdet_lite2.tflite": f"{_BASE}/object_detector/efficientdet_lite2/float16/1/efficientdet_lite2.tflite",
}
MODEL_SHA256 = {
    "face_landmarker.task": "64184e229b263107bc2b804c6625db1341ff2bb731874b0bcc2fe6544e0bc9ff",
    "blaze_face_short_range.tflite": "b4578f35940bf5a1a655214a1cce5cab13eba73c1297cd78e1a04c2380b0152f",
    "efficientdet_lite2.tflite": "5d4ebec1029bc9907aeadb9e7b4ac9cb1da6a19d01ad375210a9ae18ba173302",
}
MODEL_MAX_BYTES = 20_000_000  # the biggest pinned file is ~12.1 MB; refuse anything much bigger before reading it all
LICENSE_FILE = "LICENSE-vision_models.txt"
LICENSE_TEXT = (
    "Models: face_landmarker.task, blaze_face_short_range.tflite, efficientdet_lite2.tflite (MediaPipe, Google)\n"
    "License: Apache License, Version 2.0, https://www.apache.org/licenses/LICENSE-2.0\n"
    "Basis: the model cards 'MediaPipe BlazeFace Model Card (Short Range)', 'Model Card MediaPipe Face Mesh V2' and "
    "'Model Card Blendshape V2' (storage.googleapis.com/mediapipe-assets) state 'LICENSED UNDER Apache License, Version "
    "2.0'; huggingface.co/litert-community/MediaPipe-FaceLandmarker and "
    "litert-community/MediaPipe-ObjectDetector-EfficientDet-Lite2 list apache-2.0.\n"
    "Changes: none, files are used as downloaded.\n"
)
TIMEOUT = 120


def _get(url: str):
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "voxhire-fetch-vision-models"}),
                                  timeout=TIMEOUT)


def download(name: str) -> bytes:
    """Tải một mô hình về bộ nhớ, kiểm kích thước và sha256 đã ghim."""
    with _get(MODEL_FILES[name]) as resp:
        data = resp.read(MODEL_MAX_BYTES + 1)
    if len(data) > MODEL_MAX_BYTES:
        raise RuntimeError(f"{name} larger than {MODEL_MAX_BYTES} bytes; nothing written")
    got = hashlib.sha256(data).hexdigest()
    if got != MODEL_SHA256[name]:
        raise RuntimeError(f"{name} sha256 mismatch (got {got}); nothing written")
    return data


def _write_atomic(path: Path, data: bytes) -> None:
    """Ghi vào file tạm cùng thư mục rồi os.replace: lỗi giữa chừng không để lại file cụt."""
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def write_outputs(dest: Path, models: dict[str, bytes]) -> None:
    """Ghi LICENSE trước, mô hình sau (mô hình không bao giờ tồn tại mà thiếu LICENSE)."""
    dest.mkdir(parents=True, exist_ok=True)
    today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
    lines = "".join(f"  {n}  sha256 {MODEL_SHA256[n]}  {MODEL_FILES[n]}\n" for n in MODEL_FILES)
    _write_atomic(dest / LICENSE_FILE, (LICENSE_TEXT + "Files:\n" + lines + f"Downloaded: {today}\n").encode("utf-8"))
    for name, data in models.items():
        _write_atomic(dest / name, data)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dest", required=True, type=Path, help="thư mục ghi 3 file mô hình và LICENSE-vision_models.txt")
    args = ap.parse_args(argv)
    try:
        models = {name: download(name) for name in MODEL_FILES}  # all three or none
        write_outputs(args.dest, models)
    except Exception as exc:  # mạng, sha256 lệch, ghi lỗi: không để lại file cụt
        print(f"vision_models: failed ({type(exc).__name__}: {exc})", file=sys.stderr)
        return 1
    print(f"vision_models: {len(models)} files, {sum(map(len, models.values()))} bytes -> {args.dest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
