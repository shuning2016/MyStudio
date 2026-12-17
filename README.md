# MyAIS Studio

用照片 + 一句提示词生成 AI 视频，可同时交给多个模型对比。

| 版本 | 说明 |
|---|---|
| 简单版（默认） | 按顺序加照片 → 写提示词 → 选清晰度 / 时长 / 比例 / 数量 → 勾选 1–3 个 AI 工具 → 生成 |
| 专业版 | 分镜工作台、多模型版本对比、模型路由、成本账本 |

支持的工具：Seedance 2.5、可灵 V4、Veo 3.1（经 Compass 调用）。

## 地址

| 入口 | 网址 |
|---|---|
| Fuofuo 星球「AI 视频」 | https://myvideo.fuofuo.com （PWA，可加到主屏幕） |
| Vercel 原始网址 | 需登录 Vercel（项目开了访问保护，自定义域名除外） |

PWA：`manifest.webmanifest` + `sw.js`（页面网络优先、离线回退；接口和视频不缓存）。检查：`python3 tests/pwa_check.py <网址>`。

## 两种运行方式

| | 云端（myvideo.fuofuo.com） | 本机 |
|---|---|---|
| 看界面、预估费用 | ✅ | ✅ |
| 生成视频 | ❌ Compass 网关拒绝公网服务器提交任务（2026-12-17 实测美国、新加坡机房都是 403，只放行查询） | ✅ |
| 任务记录 | 存在手机浏览器（localStorage） | 存在 `jobs/` |
| 视频 | 厂商临时链接，需及时下载 | 下载到 `outputs/` 永久保存 |
| 启动 | 推送到 main 自动部署 | `python3 server.py` → http://127.0.0.1:8790/ |

云端生成的代码保留（`api/generate.py`、`status.py`），但 Compass 密钥已从 Vercel 删除；除非公司网关放行公网提交，否则云端只做预览。排查用 `GET /api/health?probe=1`（需口令，必败提交：400=能到 Compass，403=被网关拦）。
提交与查询逻辑在 `api/_compass.py`，本机和云端共用；Vercel 函数每次只做一次网络往返，轮询由页面负责。

本机生成需要：`cp .env.example .env.local`，填好 `COMPASS_BASE_URL` 和 `COMPASS_AUTH_TOKEN`；依赖只有 `requests`；图片裁切用 macOS 自带的 `sips`。

## 防扣费设计

- 确认框先列出每个工具的实际参数与预估费用，确认后才提交；单次预估超过上限（默认 $30）直接拒绝。
- 任务 ID 拿到即落盘；同一次点击只受理一次；失败不自动重试；服务重启会继续轮询未完成的任务。
