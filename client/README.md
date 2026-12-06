# 课畔 Lecside 0.8.5 客户端

这是 Windows 10/11 x64 赛事版本的客户端源码。Python 3.9.13 及其 Tkinter 用于原发布版。原始安装包包含 small.en 权重；本仓库不提交权重、凭证、运行记录、个人配置、冻结二进制或缓存。

## 从源码运行

在本目录打开 PowerShell：

```powershell
py -3.9 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-lock.txt
.\.venv\Scripts\python.exe fetch_small_model.py
.\.venv\Scripts\python.exe run.py
```

也可用 `fetch_small_model.py --from-file PATH` 从已经合法下载的同版本权重准备模型；脚本验证固定字节数、SHA-256。模型文件来自 [Systran/faster-whisper-small.en](https://huggingface.co/Systran/faster-whisper-small.en)，许可为 MIT，配置和词表原许可可见 `models/small.en/`。可选更大本地模型在软件中按需下载。安装包与源码可独立运行。

源码 `run.py` 默认使用 `%LOCALAPPDATA%\LecsideSource`，不读取正式安装的记录；开发者可显式设置绝对路径 `LESSONSCRIBE_DATA_DIR` 做隔离测试。用户运行后生成的数据永远不应提交仓库。

## 网络功能

首次启动 AI 陪读关闭，不会自动发送录音/转写。赛事免费服务在源码版默认未配置。自行部署兼容的服务后，显式设置两个 HTTPS origin，再启动客户端：

```powershell
$env:LECSIDE_CONTEST_BASE_URL = "https://your-service.example"
$env:LECSIDE_ZHIHU_SEARCH_BASE_URL = "https://your-service.example"
.\.venv\Scripts\python.exe run.py
```

不要将 API 密钥写入仓库；其他云端模型与用户自带 API 可通过软件界面配置。第三方网络服务会受其地区、协议、费用、配额及有效期限制。请勿未经允许发送课堂原音或文字。

## 可选扩展

- Edge 网页陪读的源文件位于 `extensions/web-companion/`，由用户主动配对、选择聊天页；必须遵守相关服务规则。
- 桌面伴读插件源码位于 `extensions/harness-desktop/`。需要安装它时先运行 `python build_bridge_bundle.py` 生成实际程序识别的本地源代码包。无需提交生成的 `.tgz`。

## 测试

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py"
node --test tests/web_delivery.test.cjs
node --test extensions/harness-desktop/tests/bridge.test.js
```

可选桥接包未准备时，相应安装包验证会跳过；其余测试使用隔离的临时数据和模拟服务，不需要真实 API 密钥。含短时英文测试 WAV 的 fixture 由 Windows 本机 TTS 合成（非用户录音）。

## 许可

本项目原创源码按根目录 LICENSE（GPL-3.0-only）执行。第三方模型、库及依赖许可证原文保存在 `third-party-licenses/` 与 `models/small.en/`，不改变第三方许可。`使用说明.txt` / `使用说明.html` 含使用说明与早期版本匿名教学示图；以 v0.8.5 实际运行界面为准。
