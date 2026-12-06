# Lecside · 课畔 知乎查证服务端

此目录包含知乎查证与赛事 AI 陪读 Worker、下载站 Pages、相关本地测试。独立部署的示例配置**默认关闭**，不会影响原参赛服务。AI 接入说明见 [CONTEST-AI.md](CONTEST-AI.md)，网站自部署与资产说明见 [pages-entry/PUBLISHING.md](pages-entry/PUBLISHING.md)。发布复刻站点时仅使用自己的 Cloudflare 账号、密钥、项目名和存储，不使用原参赛方凭据或额度。

## 功能与边界

Windows 客户端仅在用户确认了知识查询词后，将单行查询及本地随机安装 ID POST 给本服务。服务通过开发者本人授权的知乎官方公开搜索接口获取结果，在响应中只保留最多 5 条标题、作者、简短摘要及原文链接。没有 OAuth、发帖、直答、个人数据或任意上游代理功能。

- 知乎查证支持 `POST /v1/zhihu-search`，固定使用官方 `zhihu_search` 以及内部、免费的官方额度查询。
- 客户端发送：`{"query":"Transformer 中的 LayerNorm 原理","client_id":"12345678-1234-4234-8234-123456789abc"}`。
- 成功响应结构：`{"ok":true,"results":[{"title":"…","author":"…","summary":"…","url":"https://www.zhihu.com/question/123"}]}`。此处仅为结构示例，不代表真实知乎搜索结果。
- 失败响应：`{"ok":false,"error":"稳定的错误码"}`，不回传上游原始错误、密钥或查询。
- 单行查询最多 120 个 Unicode 字符；不接受其他输入字段、不接收音频、完整课文或文件。结果链接严格允许知乎官方 HTTPS 内容链接，并保留合法、唯一的 `utm_medium` / `utm_source` 归因参数。
- 不持久化查询、音频、结果或原始安装 ID，无请求/响应文本日志；SQLite 仅保存安装 ID 的 SHA-256 摘要与用量计数、全局计数。安装 ID 的每日记录在下一自然日首次请求时清除。
- 一个全局 SQLite Durable Object 原子预扣并持久化次数，串行执行官方额度查询和搜索；网络失败等模糊情况也保守扣一次，不重试上游。
- 启用后，每次实际搜索前先检查知乎账号当日免费的 `zhihu_search` 剩余额度；缺少额度项、鉴权失败、数据格式不符或余量不高于保留缓冲时停止，而不是继续付费调用。
- 知乎额度为同一开发者账号共享；其他客户端同时使用该账号仍可能产生竞争。建议为赛事独立管理已授权额度，并在官方后台关闭非预期付费或不额外充值。匿名安装 ID 不能可靠识别自然人，重新安装可能更换 ID，所以总预算是最终保护。

## 默认限额

| 规则 | 默认 | 硬上限 |
| --- | ---: | ---: |
| 每安装 ID、每北京时间自然日 | 20 次 | 30 次 |
| 每安装 ID、每分钟 | 3 次 | 5 次 |
| 全部安装、每北京时间自然日 | 300 次 | 1000 次 |
| 赛事累计 | 3000 次 | 10000 次 |
| 官方免费额度保留缓冲 | 5 次 | 100 次 |
| 整体上游/排队等待时间 | 6000 毫秒 | 9000 毫秒 |

**所有额度均独立于模型陪读 20 次 + 总结 2 次。** 每日按 UTC+8 零点更新，累计次数不随进程重启或重新部署清零。默认关闭；开启必须拥有一个带时区的绝对过期时间及合法 Secret，过期自动停止。硬上限外的配置拒绝工作。若官方额度有变化，先按官方实际剩余量调整。

## 本地验证（不请求真实额度）

需要 Node.js 24+；在本目录运行：

```powershell
npm ci
npm test
npm run dry-run
```

npm test 使用模拟官方接口和真实本地 SQLite 的事务模拟 Cloudflare 存储接口。测试不需要授权账号或密钥，不调用真实知乎接口。dry-run 只构建 Worker，不部署，不申请资源。

## 上线前需要负责人完成的事项

1. 登录 [知乎开放平台个人中心](https://developer.zhihu.com/profile)，创建具备知乎搜索权限的 Access Secret，并在用量统计确认可用的免费额度。不要把真实 Secret 发到聊天、共享截图、普通配置或客户端。
2. 使用自己的 Cloudflare 账户，确认 Workers/Durable Objects 可用。将本目录 wrangler.toml 的 name 改成独立服务名，Pages 配置的 service 值也同步修改。应用没有 Node.js 服务器租金，实际平台限制/计费以账户为准。
3. 本目录执行 `npx wrangler login`，由负责人在官方登录页完成授权。执行 `npm run deploy` 先部署处于关闭状态的 Worker；先不要发布客户端链接。默认 Worker 禁用 workers.dev 及预览 URL，客户端使用 Pages 同源 HTTPS 入口，不需要向公网单独暴露 Worker。
4. 运行 `npx wrangler secret put ZHIHU_ACCESS_SECRET`，只在该官方工具的交互式密钥提示中粘贴，或通过 Cloudflare 控制台的 **Secret** 类型变量设置。不要把密钥写入 `wrangler.toml`。
5. 在 `wrangler.toml` 的 `[vars]` 调整 `SEARCH_EXPIRES_AT` 为确认的赛事结束时间，例如 `YYYY-MM-DDTHH:mm:ss+08:00`（格式示例，不能照填），确认限额后将 `SEARCH_ENABLED` 改成 `"true"`，再部署。
6. 用一条无私人数据的查询实际验收：仅通过自建 Pages 的公开 HTTPS URL 调用一次搜索，确认为真实返回、官方来源链接正确、免费额度预扣未超过，再将自建 Pages URL 配进客户端。若失败，关闭 Worker 保留网页搜索回退。

一次实际验收示例（确认服务上线后，替换 URL 后再执行；不含密钥）：

```powershell
$body = @{ query = 'LayerNorm 原理'; client_id = ([guid]::NewGuid().ToString()) } | ConvertTo-Json -Compress
Invoke-RestMethod -Method Post -Uri 'https://<负责人确认的Pages地址>/v1/zhihu-search' -ContentType 'application/json' -Body $body
```

赛后可将 `SEARCH_ENABLED` 改回 `"false"` 并重新部署，撤销专用 Access Secret。自动过期即便忘记手动关闭也不会继续消耗额度。若长期不再使用，请在负责人确认后通过 Cloudflare 控制台删除服务和存储，不会涉及客户端数据。

## 稳定错误码

| Code | HTTP | Meaning |
| --- | ---: | --- |
| bad_request | 400 | 查询 / 安装 ID / 请求不合要求 |
| not_found | 404 | 非官方服务自身定义的入口 |
| method_not_allowed | 405 | 非 POST |
| client_daily_quota | 429 | 本安装达到每日次数 |
| daily_quota | 429 | 本服务全局每日次数用完 |
| quota_exhausted | 429 | 本服务累计或官方免费余量不够 |
| rate_limit | 429 | 用户分钟限流、队列过忙或官方限流 |
| service_disabled | 503 | 未开启、配置或 Secret 缺失 |
| service_expired | 503 | 服务已过有效期 |
| upstream_auth | 503 | 官方鉴权失败 |
| upstream_unavailable | 502 | 官方接口失败或结果格式异常 |
| upstream_timeout | 504 | 请求超时 |

## 原参赛版采用的官方接口参考（自部署须按现行文档核对）

- [知乎搜索 API](https://developer.zhihu.com/docs?key=zhihu_search)：`GET https://developer.zhihu.com/api/v1/content/zhihu_search`；Query、Count（最大 10，本项目请求 5）、返回 `Code` / `Data.Items` 中的 Title、ContentText、AuthorName、Url。
- [知乎额度查询 API](https://developer.zhihu.com/docs?key=quota)：`GET https://developer.zhihu.com/api/v1/quota?APIIDs=zhihu_search`；该查询不消耗业务额度；`Code` / `Data[]` 中的 APIID、TotalQuota、TotalUsed、RemainingQuota。
- [知乎开放平台](https://developer.zhihu.com/)：两类请求都使用 `Authorization: Bearer <服务器Secret>` 和秒级 Unix `X-Request-Timestamp`。
- [知乎 OAuth 说明](https://developer.zhihu.com/docs?key=zhihu_oauth_integrated)：仅使用通用接口无需 OAuth。
- [知乎开放平台计费](https://developer.zhihu.com/docs?key=billing_price)：超免费额度可收费，同一账号 Secret 共享额度；故服务强制先查询免费余量。
- [Cloudflare SQLite Durable Object](https://developers.cloudflare.com/durable-objects/best-practices/access-durable-objects-storage/) / [Wrangler 配置](https://developers.cloudflare.com/workers/wrangler/configuration/) / [Workers 价格](https://developers.cloudflare.com/workers/platform/pricing/)：使用 SQLite 而不是付费计划专属的旧 KV 后端。


