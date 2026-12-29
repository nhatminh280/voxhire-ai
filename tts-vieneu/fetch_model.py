"""Build-time download of the VieNeu weights into the image (no startup internet).

Run by the Dockerfile with HF_HOME set (``--gpu`` by the Dockerfile: the
PyTorch checkpoint and the PyTorch MOSS codec instead of the ONNX graphs).
Revisions are pinned so a rebuild gets the same model. ONNX Runtime refuses external-data files that resolve outside
the model directory, and the Hugging Face cache stores snapshot files as
symlinks into ``blobs/``, so after the download every snapshot symlink is
replaced by a real copy and ``blobs/`` is dropped. Offline, vieneu's revisionless
downloads resolve through ``refs/main``, which is pointed at the pinned commit.
"""

import os
import shutil
import sys
from pathlib import Path

from huggingface_hub import snapshot_download

MODEL_REPO = "pnnbao-ump/VieNeu-TTS-v3-Turbo"
MODEL_REV = "61b85e3d937fbbacb387714180e8182823512523"
CODEC_REPO = "OpenMOSS-Team/MOSS-Audio-Tokenizer-Nano-ONNX"
CODEC_REV = "ceff0d0749bfb3fa2d61149794ec6feef0d1e1ae"
CODEC_FILES = [
    "moss_audio_tokenizer_decode_full.onnx",
    "moss_audio_tokenizer_decode_shared.data",
    "moss_audio_tokenizer_decode_step.onnx",
    "codec_browser_onnx_meta.json",
    "moss_audio_tokenizer_encode.onnx",
    "moss_audio_tokenizer_encode.data",
]
# GPU (PyTorch): the "update" checkpoint, its tokenizer, the reference-voice
# encoders, and the PyTorch MOSS codec (its modeling code runs with
# trust_remote_code, pinned here like the weights).
GPU_MODEL_REV = "b5daee790bf7f94da74232259b4d8388dd2b80a7"
GPU_MODEL_FILES = ["config.json", "update/*", "denoiser.onnx", "speaker_encoder.onnx"]
GPU_CODEC_REPO = "OpenMOSS-Team/MOSS-Audio-Tokenizer-Nano"
GPU_CODEC_REV = "6aa02b01e445cc585582cf0ba480bc3ea6c8dd68"


def materialize(hub: Path) -> int:
    """Replace every symlink under ``snapshots/`` with a copy of its target."""
    count = 0
    for link in hub.glob("models--*/snapshots/**/*"):
        if link.is_symlink():
            target = link.resolve()
            link.unlink()
            shutil.copyfile(target, link)
            count += 1
    for blobs in hub.glob("models--*/blobs"):
        shutil.rmtree(blobs)
    return count


def pin_main(hub: Path, repo: str, revision: str) -> None:
    """Make ``refs/main`` point at the pinned commit.

    vieneu calls ``hf_hub_download(repo, file)`` with no revision, which means
    "main"; offline, the cache resolves that through ``refs/main``, and a
    download by commit hash does not write it.
    """
    refs = hub / f"models--{repo.replace('/', '--')}" / "refs"
    refs.mkdir(parents=True, exist_ok=True)
    (refs / "main").write_text(revision)


def main(gpu: bool = False) -> None:
    hub = Path(os.environ["HF_HOME"]) / "hub"
    if gpu:
        snapshot_download(MODEL_REPO, revision=GPU_MODEL_REV, allow_patterns=GPU_MODEL_FILES)
        snapshot_download(GPU_CODEC_REPO, revision=GPU_CODEC_REV)
        pin_main(hub, MODEL_REPO, GPU_MODEL_REV)
        pin_main(hub, GPU_CODEC_REPO, GPU_CODEC_REV)
    else:
        snapshot_download(
            MODEL_REPO, revision=MODEL_REV, allow_patterns=["config.json", "onnx_int8/*"]
        )
        snapshot_download(CODEC_REPO, revision=CODEC_REV, allow_patterns=CODEC_FILES)
        pin_main(hub, MODEL_REPO, MODEL_REV)
        pin_main(hub, CODEC_REPO, CODEC_REV)
    print(f"materialized {materialize(hub)} files under {hub}")


if __name__ == "__main__":
    main(gpu="--gpu" in sys.argv[1:])
