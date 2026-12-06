# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
import json

from PyInstaller.utils.hooks import (
    collect_data_files, collect_dynamic_libs, collect_submodules, copy_metadata,
)

base = Path(SPECPATH).resolve().parent
source = base.parent / "client"

manifest = json.loads((source / "release-manifest.json").read_text(encoding="utf-8"))
datas = []
for name in manifest["required_data"]:
    path = source / name.rstrip("/")
    target = name.rstrip("/") if path.is_dir() else str(Path(name).parent)
    if not path.exists():
        raise FileNotFoundError(path)
    datas.append((str(path), target))
datas += [
    (str(source / "release-template" / "settings.json"), "release-template"),
    (str(source / "third-party-licenses"), "third-party-licenses"),
]
datas += collect_data_files("faster_whisper")
for distribution in ("faster-whisper", "ctranslate2", "huggingface-hub", "onnxruntime",
                     "av", "tokenizers", "websockets", "httpx", "numpy", "PyAudioWPatch"):
    datas += copy_metadata(distribution)

# The application always uses CPU inference. cudnn is neither needed on the
# tested path nor part of this release's redistribution payload.
binaries = [(src, dst) for src, dst in collect_dynamic_libs("ctranslate2")
            if "cudnn" not in Path(src).name.lower()]
hidden = ["_portaudiowpatch"]
for module in ("ctranslate2", "faster_whisper", "websockets"):
    hidden.extend(collect_submodules(module, filter=lambda name: ".test" not in name))

analysis = Analysis(
    [str(source / "release_entry.py")],
    pathex=[str(source)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hidden,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["torch", "tensorflow", "pandas", "scipy", "matplotlib", "IPython", "pytest", "hf_xet"],
    noarchive=False,
    optimize=0,
)
analysis.binaries = [entry for entry in analysis.binaries if "cudnn" not in Path(entry[0]).name.lower()]
analysis.datas = [entry for entry in analysis.datas
                  if "cudnn" not in Path(entry[0]).name.lower()
                  and "__pycache__" not in Path(entry[0]).parts
                  and Path(entry[0]).suffix.lower() not in (".pyc", ".pyo")]
pyz = PYZ(analysis.pure)
exe = EXE(
    pyz, analysis.scripts, [],
    exclude_binaries=True,
    name="LessonScribe",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    icon=str(source / "assets" / "refresh" / "lesson-scribe-taskbar.ico"),
    contents_directory="_internal",
)
collect = COLLECT(exe, analysis.binaries, analysis.datas,
                  strip=False, upx=False, upx_exclude=[], name="LessonScribe")

