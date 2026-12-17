"""Tải 3 mô hình cho bước xem lại video ở server lúc build image (2 của MediaPipe, 1 D-FINE-S); không commit kết quả.

Chỉ thư viện chuẩn, không import `app` (chạy được trước khi app/ được chép vào image). Mỗi file có sha256 đã ghim; lệch
thì thoát mã 1 và không ghi gì (không để lại file cụt, ghi file tạm rồi os.replace). Thiếu một file thì dịch vụ coi như
không có mô hình và bước kiểm video tắt (một dòng log "not checked").

Mô hình (Claude chọn) và giấy phép: tất cả Apache License 2.0, dùng thương mại được; không dùng YOLO/Ultralytics.
  face_landmarker.task        3.76 MB   FaceLandmarker (FaceMesh V2 + blendshape V2): 478 điểm, 52 blendshape, ma trận biến
                                        đổi mặt. Thẻ mô hình "Model Card MediaPipe Face Mesh V2" và "Model Card Blendshape
                                        V2" ghi "LICENSED UNDER Apache License, Version 2.0"; HF litert-community ghi apache-2.0.
  blaze_face_short_range.tflite 0.23 MB BlazeFace tầm gần (mặt trong ảnh gần như chính diện, webcam); thẻ "MediaPipe
                                        BlazeFace Model Card (Short Range)" ghi Apache License, Version 2.0.
  dfine_s_coco.onnx           41.5 MB   D-FINE-S trên COCO (có lớp "cell phone"), bản ONNX của
                                        onnx-community/dfine_s_coco-ONNX (base_model ustc-community/dfine_s_coco, nay
                                        là ustc-community/dfine-small-coco: HF ghi apache-2.0; mã gốc Peterande/D-FINE:
                                        Apache 2.0). Ghim theo commit của repo ONNX.
                                        Thay EfficientDet-Lite2 từ 30/11: bắt điện thoại lộ góc và trên OEP tốt hơn hẳn
                                        (__document__/proctor-video/README.md, "Đổi model điện thoại").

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
    "dfine_s_coco.onnx": "https://huggingface.co/onnx-community/dfine_s_coco-ONNX/resolve/"
                         "a3cf03147a9b86c78475139115c8ac142577352d/onnx/model.onnx",
}
MODEL_SHA256 = {
    "face_landmarker.task": "64184e229b263107bc2b804c6625db1341ff2bb731874b0bcc2fe6544e0bc9ff",
    "blaze_face_short_range.tflite": "b4578f35940bf5a1a655214a1cce5cab13eba73c1297cd78e1a04c2380b0152f",
    "dfine_s_coco.onnx": "cd8a49a945feda6d28c6304ae8ae85c2759ba1d78a5a83a22c5ce8db82ef7238",
}
MODEL_MAX_BYTES = 50_000_000  # the biggest pinned file is ~41.5 MB; refuse anything much bigger before reading it all
LICENSE_FILE = "LICENSE-vision_models.txt"
LICENSE_TEXT = (
    "Models: face_landmarker.task, blaze_face_short_range.tflite (MediaPipe, Google); dfine_s_coco.onnx (D-FINE-S, "
    "COCO weights by ustc-community, ONNX export by onnx-community)\n"
    "License: Apache License, Version 2.0, https://www.apache.org/licenses/LICENSE-2.0\n"
    "Basis: the model cards 'MediaPipe BlazeFace Model Card (Short Range)', 'Model Card MediaPipe Face Mesh V2' and "
    "'Model Card Blendshape V2' (storage.googleapis.com/mediapipe-assets) state 'LICENSED UNDER Apache License, Version "
    "2.0'; huggingface.co/litert-community/MediaPipe-FaceLandmarker lists apache-2.0. "
    "D-FINE: github.com/Peterande/D-FINE (Apache-2.0); huggingface.co/ustc-community/dfine-small-coco lists apache-2.0; "
    "huggingface.co/onnx-community/dfine_s_coco-ONNX is its ONNX export (base_model ustc-community/dfine_s_coco).\n"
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
