"""Historical R2 release staging, adapted to the public repository layout."""
import base64
import csv
import hashlib
import shutil

from pathlib import Path

HERE = Path(__file__).resolve().parent
BASE = HERE.parent
NOTICES = BASE.parent / "licenses" / "packaging"

import pefile

OLD = BASE / "build/dist/LessonScribe"
TARGET = HERE / "payload/LessonScribe"
INTERNAL = TARGET / "_internal"
FF_SRC = HERE / "audio-build/ffmpeg-7.1.1"
NAMES = ("avutil-59", "swresample-5", "swscale-8", "avcodec-61",
         "avformat-61", "avfilter-10", "avdevice-61")
VC_ALIAS = "msvcp140-23ebcc0b37c8e3d074511f362feac48b.dll"


def ignore_old(folder, names):
    rel = Path(folder).relative_to(OLD).as_posix()
    if rel == "_internal":
        return [n for n in names if n.lower().startswith("api-ms-win-")
                or n.lower() in {"ucrtbase.dll", "msvcp140.dll", "msvcp140_1.dll",
                                  "vcruntime140.dll", "vcruntime140_1.dll", "av.libs"}]
    if rel == "_internal/numpy.libs":
        return [VC_ALIAS]
    if rel == "_internal/third-party-licenses":
        return ["FFmpeg-7.1.1"]
    return []


def change_imports(path, mapping):
    data = bytearray(path.read_bytes())
    changed = set()
    with pefile.PE(data=bytes(data), fast_load=True) as pe:
        pe.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY[k] for k in
                                  ("IMAGE_DIRECTORY_ENTRY_IMPORT", "IMAGE_DIRECTORY_ENTRY_DELAY_IMPORT")])
        for table in ("DIRECTORY_ENTRY_IMPORT", "DIRECTORY_ENTRY_DELAY_IMPORT"):
            for entry in getattr(pe, table, []):
                old = entry.dll.decode("ascii").lower()
                if old not in mapping:
                    continue
                new = mapping[old].encode("ascii")
                rva = entry.struct.Name if table == "DIRECTORY_ENTRY_IMPORT" else entry.struct.szName
                offset = pe.get_offset_from_rva(rva)
                if len(new) > len(old) or bytes(data[offset:offset+len(old)]).lower() != old.encode():
                    raise ValueError("Unexpected import table in " + str(path))
                data[offset:offset+len(old)] = new.ljust(len(old), b"\0")
                changed.add(old)
    if changed:
        path.write_bytes(data)
    return changed


def update_record(dist, changed, removed):
    record = next(INTERNAL.glob(dist + "-*.dist-info/RECORD"))
    with record.open(encoding="utf-8", newline="") as f:
        rows = list(csv.reader(f))
    rows = [row for row in rows if row[0] not in removed | changed]
    for name in sorted(changed):
        data = (INTERNAL / name).read_bytes()
        digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip("=")
        rows.append([name, "sha256=" + digest, str(len(data))])
    with record.open("w", encoding="utf-8", newline="") as f:
        csv.writer(f, lineterminator="\n").writerows(rows)


def stage():
    if TARGET.exists():
        raise FileExistsError("Select a fresh staging directory. Original and existing stages are preserved.")
    # These are intentionally absent from the source-only repository. Do not
    # start making a release payload until corresponding source and notices
    # have been prepared locally, as described in packaging/README.md.
    certifi_source = NOTICES / "verification/notices/certifi-2026.10.23-source"
    required = [
        BASE / "opensource-source-archives/ffmpeg-7.1.1.tar.xz",
        FF_SRC / "config.h",
        FF_SRC / "LICENSE.md",
        FF_SRC / "COPYING.LGPLv2.1",
        *[certifi_source / name for name in
          ("LICENSE", "__init__.py", "__main__.py", "cacert.pem", "core.py", "py.typed")],
    ]
    missing = [str(path) for path in required if not path.is_file()]
    if missing:
        raise FileNotFoundError("Prepare release inputs first; see packaging/README.md:\n" + "\n".join(missing))
    old_av = OLD / "_internal/av.libs"
    av_map = {}
    for name in NAMES:
        original, = old_av.glob(name + "-*.dll")
        av_map[original.name.lower()] = name + ".dll"
    binaries = [next(FF_SRC.glob("lib*/" + name + ".dll")) for name in NAMES]
    if '#define FFMPEG_LICENSE "LGPL version 2.1 or later"' not in (FF_SRC / "config.h").read_text():
        raise RuntimeError("Unexpected FFmpeg configuration")
    shutil.copytree(OLD, TARGET, ignore=ignore_old)
    dest_av = INTERNAL / "av.libs"
    dest_av.mkdir()
    for binary in binaries:
        shutil.copyfile(binary, dest_av / binary.name)
    (dest_av / ".load-order-av-15.1.0").write_text("\n".join(n + ".dll" for n in NAMES) + "\n")
    av_seen, av_changed, np_changed = set(), set(), set()
    for pyd in (INTERNAL / "av").rglob("*.pyd"):
        old_names = change_imports(pyd, av_map)
        if old_names:
            av_seen.update(old_names)
            av_changed.add(pyd.relative_to(INTERNAL).as_posix())
    if av_seen != set(av_map):
        raise RuntimeError("Unexpected PyAV imports: " + repr(av_seen))
    for pyd in (INTERNAL / "numpy").rglob("*.pyd"):
        if change_imports(pyd, {VC_ALIAS: "msvcp140.dll"}):
            np_changed.add(pyd.relative_to(INTERNAL).as_posix())
    if len(np_changed) != 2:
        raise RuntimeError("Unexpected NumPy import count")
    load_order = INTERNAL / "numpy.libs/.load-order-numpy-2.0.2"
    load_order.write_text("\n".join(n for n in load_order.read_text().splitlines() if n != VC_ALIAS) + "\n")
    np_changed.add(load_order.relative_to(INTERNAL).as_posix())
    update_record("numpy", np_changed, {"numpy.libs/" + VC_ALIAS})
    av_changed.update(p.relative_to(INTERNAL).as_posix() for p in dest_av.iterdir())
    update_record("av", av_changed, {"av.libs/" + p.name for p in old_av.iterdir()})

    notices = INTERNAL / "third-party-licenses"
    ff = notices / "FFmpeg-7.1.1"
    ff.mkdir()
    for name in ("LICENSE.md", "COPYING.LGPLv2.1"):
        shutil.copyfile(FF_SRC / name, ff / name)
    shutil.copyfile(BASE / "opensource-source-archives/ffmpeg-7.1.1.tar.xz", ff / "ffmpeg-7.1.1.tar.xz")
    shutil.copyfile(HERE / "audio-build/build-audio.sh", ff / "build-audio.sh")
    shutil.copyfile(NOTICES / "toolchain/w64devkit/COPYING.MinGW-w64-runtime.txt", ff / "COPYING.MinGW-w64-runtime.txt")
    for name in ("组件说明.txt", "COPYING.RUNTIME", "COPYING3"):
        shutil.copyfile(NOTICES / "audio-build" / name, ff / name)
    main = notices / "THIRD_PARTY_NOTICES.txt"
    text = main.read_text(encoding="utf-8-sig")
    start, end = text.index("FFmpeg 与解码库"), text.index("Intel OpenMP", text.index("FFmpeg 与解码库"))
    main.write_text(text[:start] + (ff / "组件说明.txt").read_text(encoding="utf-8") + "\n\n" + text[end:], encoding="utf-8")
    shutil.copytree(NOTICES / "verification/notices", notices / "录音与运行依赖")
    for item in (NOTICES / "runtime/notices").iterdir():
        if item.is_dir():
            shutil.copytree(item, notices / item.name)
        else:
            shutil.copyfile(item, notices / item.name)
    with main.open("a", encoding="utf-8") as f:
        f.write("\n" + (NOTICES / "发行组件补记.txt").read_text(encoding="utf-8"))
    note = "本版使用 FFmpeg 7.1.1 音频共享库，遵循 LGPL 2.1 或更高版本。随安装包附有完整对应源码、构建命令和替换方法。"
    prerequisite = "在 Windows 10 或 11 上运行。若安装时提示缺少运行库，请按提示安装微软官方 x64 运行库，再点重试。"
    help_text = INTERNAL / "使用说明.txt"
    with help_text.open("a", encoding="utf-8") as f:
        f.write("\n发行组件说明\n" + prerequisite + "\n" + note + "\n见安装目录 _internal/third-party-licenses/FFmpeg-7.1.1。\n")
    html = INTERNAL / "使用说明.html"
    original = html.read_text(encoding="utf-8")
    if original.count("</main>") != 1:
        raise ValueError("Unexpected manual markup")
    more = '<section><h2>发行组件说明</h2><p>' + prerequisite + '</p><p>' + note + ' <a href="third-party-licenses/FFmpeg-7.1.1/组件说明.txt">构建与替换说明</a> · <a href="third-party-licenses/FFmpeg-7.1.1/ffmpeg-7.1.1.tar.xz">对应源码</a></p></section>'
    html.write_text(original.replace("</main>", more + "</main>"), encoding="utf-8")


if __name__ == "__main__":
    stage()
