# Windows 发行构建参考

本目录保留 Lecside 0.8.5 正式 Windows 发行曾使用的原创打包配置、安装器、兼容性测试及音频库构建参考，便于审阅工程。客户端位于仓库根目录的 `client/`，本目录的构建产物只写入 `packaging/` 内的本地生成目录。生产配置、模型大文件、预编译 DLL/EXE、工具链、缓存、历史测试日志及个人资料未纳入仓库。

**这些是适配当前仓库目录后的发布流程参考，不是已经在新机器上验证的一键发行脚本。** 源码运行与开发冻结可以单独验证；完整安装包还需相应原生库准备、兼容性与许可证复核。参见 [第三方组件、源码许可与构建边界](../docs/licensing-audit.md)。

## 文件职责

| 文件 | 用途 |
| --- | --- |
| `build/LessonScribe.spec` | PyInstaller onedir 冻结配置；从 `client/release-manifest.json` 中取得发行资源清单 |
| `installer/Build-Installer.ps1` | 从已准备的冻结目录生成 NSIS 构建配置、精确安装/卸载文件清单并调用编译器 |
| `installer/LessonScribe.nsi` | 0.8.5 安装、升级、快捷方式和卸载逻辑 |
| `installer/Prerequisite-r2.nsh` | Windows x64 运行库先决条件的提示与检查 |
| `installer/legacy-0.8.2-dlls.txt` | 历史发行组件路径清单，用于检测旧版兼容性冲突，不包含个人文件 |
| `installer/Test-R2-Installer.py` | 仅针对专门构建的小型安装测试夹具的隔离桌面回归测试 |
| `closure/stage_payload.py` | R2 原生依赖整理参考；只读旧冻结目录并创建新阶段，目标已存在时停止 |
| `closure/audio-build/build-audio.sh` | FFmpeg 7.1.1 LGPL 动态音频库的完整构建配置 |

归档的第三方版本、原始许可和发行说明见 `client/third-party-licenses/` 与 `licenses/packaging/`。原始第三方许可保留，不由根 GPL-3.0-only 覆盖。

## 1. 准备开发环境及发行资源

使用 Windows 10/11 x64、Python 3.9 x64（包含 Tkinter）与 Node.js；先按根 README 的说明安装 `client/requirements-lock.txt`，运行 `client/fetch_small_model.py` 准备并校验 small.en。PyInstaller 固定为 6.22.3，PE 检查工具用 pefile 2024.8.26。请从官方来源安装，而不是提交第三方工具缓存。

在仓库根目录，在已准备的客户端虚拟环境中：

```powershell
.\client\.venv\Scripts\python.exe -m pip install PyInstaller==6.22.3 pefile==2024.8.26
.\client\.venv\Scripts\python.exe .\client\fetch_small_model.py --check
```

正式发行清单需要桥接插件压缩包。请以仓库中的插件源重新打包（遵循它自身版权声明与许可；若将发布该包，确保原许可证文本也包含在包内），而不是复用旧二进制归档。将生成的包文件放到 `client/extensions/harness-desktop/lessonscribe-harness-bridge.tgz`，文件名与发行资源清单一致。此文件为生成产物，不应提交到 Git。

可使用 Node.js 的 `npm pack --ignore-scripts` 从 `client/extensions/harness-desktop/` 生成包，检查包内容后为发行资源使用上述文件名。运行前确保插件明确授权且不含个人运行时配置。

## 2. 开发冻结参考

从仓库根目录切换到 `packaging/`，在 Windows 与已准备的客户端虚拟环境中运行：

```powershell
Set-Location packaging
..\client\.venv\Scripts\python.exe -m PyInstaller --noconfirm --distpath build/dist --workpath build/work build/LessonScribe.spec
```

预计开发冻结结果为 `packaging/build/dist/LessonScribe/`。这一步使用开发环境中安装的依赖，不等同于经过发行运行库整理的安装包。请先在独立资料目录验证基本功能，切勿直接把未经审核的冻结目录作为正式发布物。

## 3. 历史 R2 原生运行库整理参考

原发行包的 PyAV 15.1.0 使用单独构建的 FFmpeg 7.1.1 音频共享库。需要从 [FFmpeg 官方源码](https://ffmpeg.org/releases/ffmpeg-7.1.1.tar.xz) 下载归档（SHA-256 `733984395e0dbbe5c046abda2dc49a5544e7e0e1e2366bba849222ae9e3a03b1`），本地保存到 `packaging/opensource-source-archives/ffmpeg-7.1.1.tar.xz`，校验后解压到 `packaging/closure/audio-build/ffmpeg-7.1.1/`。工具链为 [w64devkit 2.11.0](https://github.com/skeeto/w64devkit/releases/tag/v2.11.0)；进入源码根目录后使用相邻的 `build-audio.sh` 构建。对应 DLL、配置与许可证文件必须准备完整。

历史发行还附有 certifi 2026.10.23 对应源文件。若复现该发行流程，从官方 [certifi 固定版本](https://pypi.org/project/certifi/2026.10.23/) 取得相同版本源码，按照原发行补充声明，将 `__init__.py`、`__main__.py`、`cacert.pem`、`core.py`、`py.typed` 原文件补齐到仓库根目录 `licenses/packaging/verification/notices/certifi-2026.10.23-source/`（该目录已保留原 LICENSE）。不要用其他版本替代。原生运行库许可另见 [构建补充资料](../licenses/packaging/)。

前置资源缺失时，适配后的脚本会立即报错，不会生成不完整的发行阶段；历史构建要求精确指定先前冻结目录和 DLL 导入关系，任何依赖版本、编译选项变化均须另行验证。准备妥当后可从 `packaging/` 审阅或在隔离构建环境中执行相应阶段：

```powershell
..\client\.venv\Scripts\python.exe closure/stage_payload.py
```

该阶段预期输出 `packaging/closure/payload/LessonScribe/`，不会覆盖已存在的目录。

## 4. NSIS 安装器参考

从 [NSIS 官方项目](https://nsis.sourceforge.io/) 自行取得 3.13，将完整工具目录放入 `packaging/installer-tools/nsis-3.13/`（需包含 `makensis.exe` 及其 include/plugin 资源）。**确认完整许可证与全部原生依赖的兼容性、已验证发行阶段、安装/升级/卸载和干净环境运行，再进行正式构建。** 对以 GPL 发布的新完整二进制尤其应先完成 [原生库许可复核](../docs/licensing-audit.md)。

历史发行的命令（从 `packaging/` 执行，仅在上述前提已满足时使用）：

```powershell
.\installer\Build-Installer.ps1 -Payload ".\closure\payload\LessonScribe" -ReleaseRevision2 -OutputFile ".\output\Lecside-课畔安装包.exe"
```

脚本的输入输出都限制在构建目录内。`Test-R2-Installer.py` 是独立小型夹具的测试参考，要求事先准备 `build/installer-fixture/` 与不超过 2 MB 的 `build/installer-test/Lecside-课畔-r2-安装测试.exe`；夹具与测试 EXE 未发布。它不是对正式安装包或个人安装环境直接运行的测试命令。

当前公开源码发布未在新布局重新构建 EXE，也未声称字节级可复现；本目录不含已编译的产品、运行库、第三方工具链或历史生成文件。
