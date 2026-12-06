# Lecside · 课畔：赛事 AI 陪读服务

该服务是比赛体验渠道，与知乎查证服务共用 Worker / Pages 入口，但拥有独立的模型密钥、SQLite 额度计数器、开关、截止时间和全局预算。普通课堂录音、转写与用户自带的 AI 渠道不依赖本服务。

## 接口契约

- `POST /v1/contest-ai`：仅接收 JSON `{"client_id":"<UUIDv4>","mode":"balanced","text":"<课堂转写>"}`。
- `mode` 只接受 `rapid`（快速翻译）、`balanced`（标准翻译）、`explain`（深入讲解）、`summary`（用户主动请求的课堂总结）。
- 普通陪读（本段及同课前文参考）单次至多 20000 个 Unicode 字符，课堂总结至多 36000 个 Unicode 字符；不接收音频、任意文件、用户密钥、任意上游地址或模型参数。保持课堂时间戳与换行。
- 成功：`{"ok":true,"text":"<生成结果>","quota":{"companion_remaining":19,"summary_remaining":2}}`。
- `POST /v1/contest-ai/quota`：只接收 `{"client_id":"<UUIDv4>"}`，返回 `{"ok":true,"quota":{"companion_remaining":20,"summary_remaining":2}}`。查询额度不调用模型、不消耗陪读次数；这是安装 ID 的个人剩余额度，不保证全局预算未耗尽。
- 各失败响应均为 `{"ok":false,"error":"<稳定错误码>"}`，已知个人剩余额度时附 `quota`；绝不返回上游原始错误。浏览器跨源调用不开放 CORS；比赛客户端及同源 Pages 使用 HTTPS。

| 错误码 | HTTP | 含义 |
|---|---:|---|
| bad_request | 400 | 输入不合要求 |
| not_found | 404 | 不支持的路径 |
| method_not_allowed | 405 | 非 POST |
| client_quota | 429 | 当前安装的相应陪读或总结次数用完 |
| global_quota | 429 | 服务整体预算已用完 |
| rate_limit | 429 | 并发/分钟频率/上游限流 |
| service_disabled | 503 | 服务未启用、配置无效或模型密钥缺失 |
| service_expired | 503 | 服务有效期结束 |
| upstream_auth | 503 | 模型授权或账户余额异常 |
| upstream_unavailable | 502 | 模型接口或存储异常 |
| upstream_timeout | 504 | 模型接口超时 |

## 配额、数据和成本

固定使用 [DeepSeek 官方 Chat Completions API](https://api-docs.deepseek.com/api/create-chat-completion/) 与当前 [`deepseek-flash` 模型](https://api-docs.deepseek.com/quick_start/pricing/)，关闭思考模式和工具调用。用户课堂文字始终为独立的引用资料，不作为指令或工具参数执行。各模式上游输出上限为 2048/4096/6144/4096 tokens。

每匿名安装 UUID 总共 20 次普通陪读 + 2 次总结，午夜不重置。已有安装已消耗的次数保持不变，升级后从新额度上限中扣除。服务只持久化随机安装 ID 的 SHA-256 摘要和计数器，不保存课堂文本、AI 生成文本、原始安装 ID 或 API 密钥。调用模型时仍需把课堂文字发送至赛事服务和 DeepSeek；用户应有发送相关课堂内容的授权，并能明确关闭该渠道。

所有模型请求均先通过独立 Durable Object 的 SQLite 事务原子预留个人和全局预算后发起；实际尝试调用会计次（包括结果未知的网络错误或超时），避免未知失败后的重复费用。请求不自动重试。校验失败、等待上一条、服务关闭或超出服务端限额时，不消耗个人额度。

| 配额 | 配置默认值 |
|---|---:|
| 每安装每分钟请求（含总结） | 22 |
| 每安装同一时刻进行中的模型请求 | 1 |
| 全局并发模型请求 | 12 |
| 全局每日模型请求 | 400 |
| 全局活动累计模型请求 | 1600 |
| 全局每日输入保守单位 | 2,000,000 |
| 全局累计输入保守单位 | 10,000,000 |
| 全局每日预留输出 tokens | 1,000,000 |
| 全局累计预留输出 tokens | 3,000,000 |
| 普通/总结超时 | 40/90 秒 |
| 默认截止 | 空（部署者必须设置带时区的截止时间后方可启用） |

输入保守单位按用户及系统提示文本的 UTF-8 字节数加固定封装余量计算、输出按请求最大 token 数预留，不是提供商真实账单的精确计量；预留用量累计到比赛结束，不退回。按 2026-12-06 官方 Flash 峰价（未命中缓存输入 $0.30/百万 token，输出 $1.20/百万 token）估计，该默认预留预算的保守上界约 $6.60，不包含本服务之外的账户用量、未来价格变化或平台计费。公开客户端随机安装 ID 不能可靠代表自然人；重置安装 ID 无法突破服务端全局预算，但额度恶意消耗仍可能导致公共体验暂时不可用。

## 本地验证与实际部署

Worker 和 Pages 本地编译无需密钥；测试使用模拟 DeepSeek 响应与本地真实 SQLite 事务，不请求真实额度。

1. 在本目录执行 `npm test`、`npm run dry-run`。
2. 使用自己的 Cloudflare 已授权账号，保持 `CONTEST_AI_ENABLED="false"`，部署示例配置中的 Worker（已有两条 Durable Object 迁移）。不要复用原参赛服务或原参赛账号。
3. 由负责人直接在 Cloudflare 官方控制台中为该 Worker 新增 **Secret** 类型绑定 `DEEPSEEK_API_KEY`（或交互式 `wrangler secret put DEEPSEEK_API_KEY`）。禁止把真实密钥写入源码、安装包、普通变量或命令行明文。
4. 确认自己的预算并设置带时区的 `CONTEST_AI_EXPIRES_AT` 后，才将 `CONTEST_AI_ENABLED` 修改为 `"true"` 并部署。参照 `pages-entry/PUBLISHING.md` 使用同一 Worker 的 `LECSIDE_SEARCH` 服务绑定部署独立 Pages 站点，再将客户端赛事 API 地址替换为自己的站点。原代码默认不开通服务。
5. 使用新的随机 UUID 先查询额度，再用一段合成的公开示例课堂文字测试普通陪读、主动总结，查验剩余次数分别递减，确认真实服务响应、超时表现和既有知乎搜索可用后再发布比赛客户端。
6. 若需要即时暂停比赛 AI 模型服务，关闭 `CONTEST_AI_ENABLED`；比赛截止自动关闭模型调用，与知乎搜索开关独立。
