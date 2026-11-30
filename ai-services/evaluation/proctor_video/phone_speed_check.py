"""Đo nhanh tốc độ model điện thoại D-FINE-S trên server VoxHire. Chỉ in số, không đọc dữ liệu ứng viên.

Chạy trong thư mục VoxHire trên server (container ai-services đang chạy, có sẵn onnxruntime), không cần đổi nhánh:
    git fetch origin feat/phone-dfine
    git show origin/feat/phone-dfine:ai-services/evaluation/proctor_video/phone_speed_check.py \
        | docker compose exec -T ai-services python -
Tải 41,5 MB model từ Hugging Face (ghim sha256) vào /tmp của container, mất 1–2 phút. Không đổi gì trong stack đang chạy.
"""
import hashlib, os, platform, time, urllib.request
import numpy as np, onnxruntime as ort

URL = ("https://huggingface.co/onnx-community/dfine_s_coco-ONNX/resolve/"
       "a3cf03147a9b86c78475139115c8ac142577352d/onnx/model.onnx")
SHA = "cd8a49a945feda6d28c6304ae8ae85c2759ba1d78a5a83a22c5ce8db82ef7238"
PATH = "/tmp/dfine_s_coco.onnx"


def core_of(c):
    b = f"/sys/devices/system/cpu/cpu{c}/topology/"
    try:
        return open(b + "physical_package_id").read().strip(), open(b + "core_id").read().strip()
    except OSError:
        return None


cpus = sorted(os.sched_getaffinity(0))
cores = {c: core_of(c) for c in cpus}
model = next((l.split(":", 1)[1].strip() for l in open("/proc/cpuinfo") if l.startswith("model name")), platform.processor())
print("CPU:", model)
print("CPU dùng được:", len(cpus), "| nhân thật:", len({k for k in cores.values() if k}) or "không đọc được")
print("CPU -> nhân:", {c: cores[c][1] if cores[c] else "?" for c in cpus})

if not (os.path.exists(PATH) and hashlib.sha256(open(PATH, "rb").read()).hexdigest() == SHA):
    data = urllib.request.urlopen(URL, timeout=300).read()
    assert hashlib.sha256(data).hexdigest() == SHA, "sha256 lệch"
    open(PATH, "wb").write(data)

seen, two_cores = set(), []
for c in cpus:
    if cores[c] and cores[c] not in seen:
        seen.add(cores[c]); two_cores.append(c)
pairs = {"2 CPU đầu (cách cũ)": set(cpus[:2]), "2 nhân thật (cách mới)": set((two_cores + cpus)[:2])}
x = np.random.rand(1, 3, 640, 640).astype(np.float32)
for name, mask in pairs.items():
    for t in os.listdir("/proc/self/task"):
        os.sched_setaffinity(int(t), mask)
    so = ort.SessionOptions(); so.intra_op_num_threads = 2; so.inter_op_num_threads = 1
    so.add_session_config_entry("session.intra_op.allow_spinning", "0")
    s = ort.InferenceSession(PATH, so, providers=["CPUExecutionProvider"])
    for _ in range(3):
        s.run(["logits"], {"pixel_values": x})
    a = time.perf_counter()
    for _ in range(30):
        s.run(["logits"], {"pixel_values": x})
    ms = (time.perf_counter() - a) / 30 * 1000
    print(f"{name} {sorted(mask)}: {ms:.0f} ms/khung")
print("So với máy dev i5-13500HX: 307 ms (cùng nhân), 189 ms (2 nhân thật). Cách đọc số của \"cách mới\": dưới 200 ms là ổn; 200-280 ms là sát; trên 280 ms là quá ngân sách")
