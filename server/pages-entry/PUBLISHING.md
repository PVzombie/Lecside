# Lecside 网站源码与自部署

原参赛站点（历史公开展示）：<https://lecside-contest.pages.dev/>。本目录是其独立部署源码，未包含原生产账号凭据、网盘提取码、安装程序、模型、真实讲座音频、演示 MP4 或含第三方文章摘要的知乎搜索截图。原参赛站点与比赛专用模型服务可能在比赛结束后停止，开源副本不会自动获得其额度或服务授权。

## 本地预览与测试

需要 Node.js 24+。在 `server` 目录运行 `npm ci`、`npm test` 和 `npm run dry-run`。要仅预览静态页面，可进入 `pages-entry/public` 执行 `python -m http.server 8765`，随后浏览 `http://localhost:8765/`。这是站点静态预览：不提供真实 API，也不提供安装包；页面显示待配置，示例音频可直接试听。若希望编译 Pages Functions，回到 `server/pages-entry` 使用 `npx wrangler pages functions build --outdir .wrangler/pages-build`，仅本地构建。

## 在自己的 Cloudflare 账户部署

1. 本目录上级 `server/wrangler.toml` 设置新的独立 Worker 名。默认关闭两类上游服务、过期时间留空。根据 `server/README.md` 和 `server/CONTEST-AI.md` 设置你自己的参数、地区/活动截止时间；先部署处于关闭状态的 Worker。使用 Cloudflare 的 Secret 管理设置自己获得授权的 `ZHIHU_ACCESS_SECRET`、`DEEPSEEK_API_KEY`，不要添加至代码仓库。
2. 修改本目录 `wrangler.toml`：用独立的 Pages 项目名替换 `lecside-example-pages`；让 `LECSIDE_SEARCH` 的 `service` 等于实际 Worker 名；若不需要安装包，删除 R2 绑定配置即可；若需要，使用自己创建的专用 R2 bucket（例如 `lecside-example-releases`）替换 bucket_name。
3. 从 `server` 完成 `npm ci` 后，进入 `pages-entry`，运行 `npx wrangler pages project create <你的Pages项目名> --production-branch main`，继而 `npx wrangler pages deploy public --project-name <你的Pages项目名> --branch main`。注意替换命令中的示例名；所有真实部署和费用由你自己的账户控制。服务绑定 `LECSIDE_SEARCH` 需要位于同一账号；无需令 Worker 直接面向公网。三条 `/v1/` 路径通过 Pages 服务绑定调用 Worker。
4. 只在拥有相应服务权限、确认免费额度/收费限制及截止时间后再启用 Worker 的 `SEARCH_ENABLED` 或 `CONTEST_AI_ENABLED`。部署后分别检查本地公开示例、服务禁用/启用状态，验证客户端已指向你的实际 Pages 地址。建议不复用原比赛 URL。

## 独立发行安装包（可选）

`public/release.json` 默认 `status: preparing`，因此不显示下载按钮。通过客户端仓库独立构建，实际验证安装包版本、字节数及 SHA-256 后，才能配置自己的下载渠道。

R2 直链函数 `functions/download/lecside-0.8.5.exe.js` 对单个指定对象（`releases/lecside-0.8.5.exe`）和已知字节数 539386526 进行校验，仅服务 GET/HEAD。若你发布的是自己构建的不同文件，应同步修改对象键、实际文件大小、必要的路由名，并更新相应测试，再把二进制上传到自己的专用 R2 bucket；不公开整个存储桶、不提交安装包到 Git。若不采用 R2，可只使用自己授权的 HTTPS 主下载链接或合法备用链接。

确认后将 `release.json` 填入 `status: ready`、真实 `version`、`size`、`sha256`、`mirrors`（对象包含 `label` 和 `url`；不在公开仓库存放需要保密的分享口令）。主下载标签为 `官网直接下载`。重新部署 Pages 后验证直链头部、文件大小与实际下载 SHA-256；自建部署与原参赛版本的二进制可能不同。

## 资产来源与边界

- `public/brand.png`、`public/app-reference.png`、`public/demo/poster.png`：原产品展示的图标及真实软件截图，画面使用合成示例、无用户录音或私有内容。
- `public/samples/quick-lesson.*`、`full-lesson.*`：原创英文讲稿、Microsoft Zira Desktop 合成朗读 WAV，用于离线功能复现；非真实课堂录音。`samples.json` 记载生成来源、格式与大小。
- `public/demo/index.html`：保留原演示页面源码及海报，默认从原参赛网站加载预先公开的演示视频，且不预加载视频。若原站停止，请取得独立视频文件授权并修改 video source 及链接后部署，或者移除演示入口。18 MB MP4 不在此仓库。
- PHENET 公开讲座：Madhuri Paul，Intercropping in Europe，2024-11-29。原参赛站点曾提供 02:00–03:30 音轨节选及格式转换；第三方音频**不随此仓库分发**。请访问 [原讲座、元数据与许可](https://zenodo.org/records/15193947)；原参赛页标注 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)。若自行获取，遵循原页面实际许可并标明署名和修改。此仓库仅链接原来源。
- 含知乎第三方作者摘要的搜索截图不随源码分发，保留原参赛站点展示链接。第三方的商标、作品、服务条款及其素材权利不因开源许可改变。

原始网站的发布流程及原比赛服务不由该独立副本管理；赛后请按需要关闭自己的模型和知乎服务。
