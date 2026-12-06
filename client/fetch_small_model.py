"""Prepare the same upstream small.en model data used by Lecside 0.8.5."""
import argparse
import hashlib
import os
from pathlib import Path
import tempfile
from urllib.request import Request, urlopen

REVISION = "d1d751a5f8271d482d14ca55d9e2deeebbae577f"
URL = f"https://huggingface.co/Systran/faster-whisper-small.en/resolve/{REVISION}/model.bin"
SIZE = 483545366
SHA256 = "62b2a45b05ee59acb4a5341b33ee35e041395d378d418a18acfe4c9e768ee37a"
MODEL = Path(__file__).resolve().parent / "models" / "small.en" / "model.bin"
CHUNK = 1024 * 1024


def verified(path):
    if not path.is_file() or path.stat().st_size != SIZE:
        return False
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(CHUNK), b""):
            digest.update(block)
    return digest.hexdigest() == SHA256


def install_model(source_file=None):
    MODEL.parent.mkdir(parents=True, exist_ok=True)
    if verified(MODEL):
        print("small.en 模型已存在并通过校验。")
        return
    if source_file is not None:
        stream = source_file.open("rb")
    else:
        print("正在从 Hugging Face 官方仓库下载约 461 MiB 的模型……", flush=True)
        stream = urlopen(Request(URL, headers={"User-Agent": "Lecside-source/0.8.5"}), timeout=60)
    temporary = None
    try:
        with stream, tempfile.NamedTemporaryFile(
            mode="wb", dir=MODEL.parent, prefix="small.en-", suffix=".part", delete=False
        ) as output:
            temporary = Path(output.name)
            digest = hashlib.sha256()
            size = 0
            previous = -1
            for block in iter(lambda: stream.read(CHUNK), b""):
                size += len(block)
                if size > SIZE:
                    raise ValueError("模型文件超过预期大小。")
                digest.update(block)
                output.write(block)
                progress = 100 * size // SIZE
                if progress // 10 > previous:
                    print(f"模型准备进度：{progress}%", flush=True)
                    previous = progress // 10
        if size != SIZE or digest.hexdigest() != SHA256:
            raise ValueError("模型 SHA-256 或文件大小不匹配，未安装。")
        os.replace(temporary, MODEL)
        temporary = None
        print("small.en 模型校验通过，准备完成。")
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description="Prepare the pinned Lecside small.en model.")
    parser.add_argument("--from-file", type=Path, help="Use a previously downloaded or installed model.bin.")
    parser.add_argument("--check", action="store_true", help="Verify only; do not download or copy.")
    args = parser.parse_args()
    if args.check:
        if verified(MODEL):
            print("small.en model: SHA-256 OK")
            return
        raise SystemExit("small.en model missing or checksum mismatch")
    try:
        install_model(args.from_file)
    except Exception as exc:
        raise SystemExit(f"模型准备失败：{exc}。也可用 --from-file 指定已下载的原始 model.bin。")


if __name__ == "__main__":
    main()
