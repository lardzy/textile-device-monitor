"""Prepare the pinned OCR files once. Existing verified files also work offline."""

import argparse
from hashlib import sha256
import json
import logging
import os
from pathlib import Path
import shutil
import struct
import tempfile
import time
from urllib.request import urlopen

GGUF = "PaddleOCR-VL-1.6-GGUF"
LAYOUT = "PP-DocLayoutV3"
MODELS = {
    GGUF: ("511b09642bb324401f15f97cc23bc67e8f0a291d", {
        f"{GGUF}.gguf": "f3ae46ec885050acf4b3d31944431e1fd90d50664fb09126af4a3c050ba14ee8",
        f"{GGUF}-mmproj.gguf": "204d757d7610d9b3faab10d506d69e5b244e32bf765e2bab2d0167e65e0a058a",
    }),
    LAYOUT: ("241f8bdfc77a7c7bee915a5057aaee58c235a8d3", {
        "inference.json": "2b68367c5b312a03de5a6e1642c597c8f95165a7e40cd59c6700cf4a5042f4fd",
        "inference.pdiparams": "70bd316b0582769ec968829fd1feb1a6a58b7c941b938327e551b6b12b45c137",
        "inference.yml": "506fcfac13b3b546ae40d7886b44126420f392adb694e3f8bb6a6286a1f90fdc",
    }),
    "PP-LCNet_x1_0_doc_ori": ("d3b95a6dff5fe8a94f2748e12b61cb26818a0df8", {
        "inference.json": "3580978602f309c3554508dd85d4fe09b73a7e0d80d7f9e63258f5b72c390c69",
        "inference.pdiparams": "e8d6e7c5d264507e40e58a655779059d616b20d7441ea22047d829eb3931989c",
        "inference.yml": "9e195eb729a8173588cd0e8a852c8b373aa606e79e77b4ac7d8346f5426caf26",
    }),
    "UVDoc": ("16c3f0ea9c2f0c6a57e24160f7eeaa7574613fa3", {
        "inference.json": "2c2bc3e0f15e782cf8f2ad411b5033d99ca504fe88648f8054a5e925ba2336e0",
        "inference.pdiparams": "810488899520e0da843b9bd9769ba4949f1c81e357f0eceb12d4a7da459c3eca",
        "inference.yml": "be83d537b358f3ff87740e77e14a83ee9e9a7bb215c33d091b69e8bd5904fe39",
    }),
}

SPOTTING_DIGEST = "8e011479092c5e82c8c1c2d85d52b9ac48df12183c5c7bc3190190732259db09"


def prepare_spotting_projection(source, target):
    """Patch one GGUF uint32 metadata value in a copy and verify the entire derived file."""
    if target.is_file() and file_digest(target) == SPOTTING_DIGEST:
        return
    key = b"clip.vision.image_max_pixels"
    original = struct.pack("<Q", len(key)) + key + struct.pack("<II", 4, 1003520)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as output:
        temporary = Path(output.name)
        try:
            with source.open("rb") as inp:
                header = inp.read(4096)
                if not header.startswith(b"GGUF") or header.count(original) != 1:
                    raise ValueError("Incompatible vision projector header")
                output.write(header.replace(original, original[:-4] + struct.pack("<I", 1605632)))
                shutil.copyfileobj(inp, output, length=1024 * 1024)
            output.close()
            if file_digest(temporary) != SPOTTING_DIGEST:
                raise ValueError("Spotting projector checksum mismatch")
            temporary.chmod(0o644)
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)


def file_digest(path):
    digest = sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def prepare_file(url, destination, expected):
    if destination.is_file() and file_digest(destination) == expected:
        return
    for attempt in range(3):
        try:
            with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as output:
                temporary = Path(output.name)
                try:
                    with urlopen(url, timeout=90) as response:
                        shutil.copyfileobj(response, output, length=1024 * 1024)
                    output.close()
                    if file_digest(temporary) != expected:
                        raise ValueError(f"Checksum mismatch for {destination.name}")
                    temporary.chmod(0o644)
                    temporary.replace(destination)
                finally:
                    temporary.unlink(missing_ok=True)
            return
        except (OSError, ValueError) as exc:
            logging.warning("%s download failed (%s/3): %s", destination.name, attempt + 1, exc)
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)


def write_status(root, status, message, optional_errors=None):
    path = root / "preparation.json"
    with tempfile.NamedTemporaryFile(dir=root, mode="w", delete=False) as output:
        json.dump({"status": status, "message": message, "optional_errors": optional_errors or {}},
                  output, ensure_ascii=False)
        temporary = Path(output.name)
    temporary.chmod(0o644)
    temporary.replace(path)


def prepare(root):
    root.mkdir(exist_ok=True, parents=True)
    endpoint = os.environ.get("HF_ENDPOINT", "https://huggingface.co").rstrip("/")
    def download(model):
        revision, files = MODELS[model]
        model_dir = root / model
        model_dir.mkdir(exist_ok=True)
        for name, digest in files.items():
            write_status(root, "loading", f"正在准备 {model}/{name}")
            prepare_file(f"{endpoint}/PaddlePaddle/{model}/resolve/{revision}/{name}",
                         model_dir / name, digest)

    try:
        download(GGUF)
        download(LAYOUT)
    except Exception as exc:
        write_status(root, "error", f"模型准备失败: {exc}")
        raise
    optional_errors = {}
    for feature, model in [("orientation", "PP-LCNet_x1_0_doc_ori"), ("unwarp", "UVDoc")]:
        try:
            download(model)
        except (OSError, ValueError) as exc:
            optional_errors[feature] = str(exc)
    try:
        prepare_spotting_projection(root / GGUF / f"{GGUF}-mmproj.gguf", root / "spotting-mmproj.gguf")
    except (OSError, ValueError) as exc:
        optional_errors["spotting"] = str(exc)
    if optional_errors:
        logging.warning("Unavailable optional OCR resources: %s", optional_errors)
    write_status(root, "ready", "文档模型已校验", optional_errors)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", nargs="?", type=Path, default=Path("/models"))
    prepare(parser.parse_args().directory)
