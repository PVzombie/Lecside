"""Build the optional local desktop companion plugin from its checked-in source."""
from pathlib import Path
import json
import tarfile
import tempfile


def main():
    root = Path(__file__).resolve().parent
    source = root / "extensions" / "harness-desktop"
    metadata = json.loads((source / "package.json").read_text(encoding="utf-8"))
    files = ["package.json", *metadata["files"]]
    if any(Path(name).name != name for name in files):
        raise ValueError("Unexpected package file path")
    target = source / "lessonscribe-harness-bridge.tgz"
    license_path = root.parent / "LICENSE"
    with tempfile.NamedTemporaryFile(dir=source, suffix=".part", delete=False) as stream:
        temp = Path(stream.name)
    try:
        with tarfile.open(temp, "w:gz") as archive:
            for name in files:
                archive.add(source / name, arcname="package/" + name, recursive=False)
            if license_path.is_file():
                archive.add(license_path, arcname="package/LICENSE", recursive=False)
        temp.replace(target)
    finally:
        temp.unlink(missing_ok=True)
    print("Desktop companion source package prepared.")


if __name__ == "__main__":
    main()
