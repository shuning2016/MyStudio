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

## 运行方式（方案 B2：手机提交、Mac 生成）

Compass 网关只允许公司网络内提交任务（2026-12-17 实测公网服务器一律 403），所以：

| 环节 | 在哪里 | 做什么 |
|---|---|---|
| 手机 | myvideo.fuofuo.com | 选照片、写提示词、确认费用；输入家庭口令后提交 |
| Vercel | `api/generate.py` / `job.py` | 校验口令与预算 → 照片存 Vercel Blob → 写进队列表 `MyVideoJob` |
| Mac | `server.py` 自带的取件员 `worker.py` | 每 5 秒取一次队列 → 用本机 Compass 提交、查询 → 结果写回；Veo 等内网链接转存到 Blob（7 天自动删除） |

- 队列表 `MyVideoJob` / `MyVideoWorker` 放在 Fuofuo 的 Turso 库里，代码只允许访问这两张表（`api/_mvqueue.py: check_tables`）。
- Vercel 环境变量：`TURSO_DATABASE_URL`、`TURSO_AUTH_TOKEN`、`BLOB_READ_WRITE_TOKEN`、`VIDEO_ACCESS_CODE`、`MAX_JOB_USD`。**不放 Compass 密钥。**
- Mac 的 `.env.local`：`COMPASS_BASE_URL`、`COMPASS_ENV_FILE`、`BLOB_READ_WRITE_TOKEN`、`FUOFUO_ENV_FILE`（只读其中的 TURSO_* 两项）。
- Mac 不在线时，手机仍可提交，任务排队；页面会提示。
- 测试：`python3 tests/relay_test.py`（真 SQLite + 假 Blob + 假 Compass，不连外部服务）；`python3 tests/pwa_check.py <网址>`。

## 分段接力（时长达标、照片全用上）

- 规划在 `api/_core.py`（`segments`），执行在 `pipeline.py`（Mac 取件员和本机版共用）。
- 照片按顺序两两作首尾帧：图1→图2、图2→图3……每张照片一定出现；单段放不下的时长，从上一段最后一帧接着生成；最后用 ffmpeg 拼成一条。
- 提示词里写的时长（如「二十秒」）页面会自动同步到时长设置；提交给模型的分段提示词会去掉时长字样，避免模型自己拉长（可灵曾因此出 20 秒、扣双倍）。
- 某段失败后不再提交后面的段；已完成的段留在 `outputs/`。
- **Mac 需要 ffmpeg**：`brew install ffmpeg`，或把 imageio-ffmpeg 轮子里的 `ffmpeg-macos-aarch64-*` 放到 `~/.local/bin/ffmpeg`；也可用环境变量 `FFMPEG_BIN` 指定。
- 测试：`python3 tests/pipeline_test.py`、`python3 tests/relay_test.py`（都不连外部服务）。

## 防扣费设计

- 确认框先列出每个工具的实际参数与预估费用，确认后才提交；单次预估超过上限（默认 $30）直接拒绝。
- 任务 ID 拿到即落盘；同一次点击只受理一次；失败不自动重试；服务重启会继续轮询未完成的任务，提交途中中断的标「未知」、不重提。
- 队列抢单用条件更新（仍是 queued 才改成 claimed），多台 Mac 也只会有一台接单。
