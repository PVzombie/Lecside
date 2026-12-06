# Lecside · 课畔

面向英文授课场景的 Windows 桌面学习工具。课畔在本机持续分段转写课堂声音，保留英文原文、时间戳和原音。用户可以按需接入自己常用的、受支持的网页 AI 聊天或 AI Agent 客户端，也可以配置兼容 API 或本机翻译；配合知乎术语查证、原音回听和课堂回顾，帮助理解英文专业课。参赛体验安装包另提供免填密钥的免费 AI 陪读入口，方便直接体验同卡翻译、讲解与课堂总结。

**当前版本：v0.8.5** · Windows 10 / 11 x64

- [项目官网与 Windows 安装包](https://lecside-contest.pages.dev/)
- [1 分 36 秒产品演示](https://lecside-contest.pages.dev/demo/)
- [示例音频与真实公开讲座](https://lecside-contest.pages.dev/#samples)

## 功能

- **离线英文转写**：麦克风、电脑声音、录音文件导入；按时间分段并结合停顿换行。
- **连接常用 AI**：可选择受支持的网页 AI 或 AI Agent 客户端，在正式课堂录制时按段发送英文转写并在原聊天中继续翻译、讲解和回顾；可另配兼容 API 或本机离线翻译，在应用内查看译文。不同渠道的输出位置和总结能力有所不同。
- **赛事免费体验**：提供独立的同卡 AI 中文翻译与讲解，支持快速、标准、深入三种风格和手动课堂总结；每台安装累计 20 次分段陪读、2 次主动总结，受共享额度及有效期限制。
- **原音核对**：记录时间戳、课堂标记、漏段试听补转；保存后可回听对应片段。
- **知乎知识查证**：选中课堂术语，确认搜索词后通过知乎官方站内内容搜索接口查看相关内容及原文链接。
- **本地记录**：录音保留周期可配置，原始转写独立保存；应用内 AI 输出及受支持的阶段笔记按功能保存。

AI 由用户按需选择；外部聊天功能受相应平台的使用规则、可用性与上下文限制。在线 AI 及搜索服务不影响本地离线录音与转写独立运行。

## 代码结构

| 目录 | 内容 |
| --- | --- |
| `client/lesson_scribe/` | Windows 客户端界面、录音、转写、原音回听、AI 陪读、课堂总结 |
| `client/extensions/` | 可选网页及桌面陪读扩展的源代码 |
| `client/tests/` | 客户端 Python 与 JavaScript 测试 |
| `client/models/small.en/` | 离线识别模型的配置、许可证及下载位置 |
| `client/third-party-licenses/` | 第三方依赖的许可证与来源说明 |
| `server/` | Cloudflare Workers 服务、额度计数、知乎检索、网站及测试 |
| `packaging/` | 发行构建参考脚本和说明 |
| `licenses/` | 第三方原生包装组件的许可资料 |

## 从源码运行

需要 Windows 10/11 x64、Python 3.9 x64（安装时包含 Tkinter）。如需运行扩展的 JavaScript 测试，请安装 Node.js 20 或更新版本。

```powershell
git clone https://github.com/PVzombie/Lecside.git
cd Lecside/client
py -3.9 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-lock.txt
.\.venv\Scripts\python.exe fetch_small_model.py
$env:LESSONSCRIBE_DATA_DIR = Join-Path $env:LOCALAPPDATA 'LecsideSource'
.\.venv\Scripts\python.exe run.py
```

首次运行时选择离线模型、音源与设备即可使用基本功能。模型权重未提交到仓库，下载脚本固定模型版本并校验文件完整性。使用源码版时，在线服务默认不自动启用；可以连接受支持的网页 AI 聊天或 AI Agent 客户端、配置自己的兼容 API 或本机翻译，也可以按服务端说明部署自己的接口。

图文使用说明见 [client/使用说明.html](client/使用说明.html)；文字说明见 [client/使用说明.txt](client/使用说明.txt)。

## AI 和知乎服务

桌面端的录音及离线语音识别在本机完成。

- **自选 AI**：受支持的外部网页 AI 或 AI Agent 客户端 在用户已登录或配对的原聊天中接收正式课堂录制的英文片段；需要自行配置的兼容 API 与本机离线翻译用于应用内译文。外部聊天的功能和可用性取决于所选服务、相关平台规则及上下文能力。
- **免费赛事体验**：为无需先配置个人 AI 的用户额外提供独立通道，用有限课堂前文生成同卡翻译、讲解和按需总结，有单台安装与全局限额，非产品唯一 AI 接入方式。
- **知乎查证**：用户主动确认查询关键词，再通过官方搜索接口获取来源内容。

服务端 API 密钥应放在自己的服务器密钥管理中，不放入客户端或 GitHub。

请参阅 [服务端部署说明](server/README.md)；已上线参赛体验额度属于赛事部署，不是本仓库提供的无限免费服务。

## 测试

在 `client` 目录安装依赖后：

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -q
node --test tests/web_delivery.test.cjs extensions/harness-desktop/tests/bridge.test.js
```

服务端测试由 `server/` 下的 npm 脚本运行，见其 README。测试使用合成样例或模拟服务，不需要真实课堂记录、个人账号或生产 API 密钥。

## 隐私与来源

仅在获得必要授权时录制、上传课堂内容。云端识别和 AI 陪读按用户选择启用；网页、模型及 API 的使用应遵循各提供方的规则。重要专业术语可回听原音或通过知识来源核对。

本仓库不包含 API 密钥、私人课堂录音、个人设置、模型权重及已编译的安装包。官网提供的演示视频和第三方公开讲座独立于源码发布，授权见相应页面。

## 开源许可

本仓库原创源码采用 **GNU General Public License v3.0 only（GPL-3.0-only）**，详见 [LICENSE](LICENSE)。原创代码的版权仍归原作者所有。

第三方依赖、模型及其资源继续适用各自原始许可证；详见 [第三方许可说明](THIRD_PARTY_NOTICES.md)。本次提供源代码发布；现有预编译安装包、原生工具链和第三方组件不因本仓库的许可证而自动获得 GPL 授权。

此项目参与知乎黑客松 S3 · AI × 知识与探索。
