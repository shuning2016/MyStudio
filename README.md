# MyAIS Studio

用照片 + 一句提示词生成 AI 视频，可同时交给多个模型对比。

| 版本 | 说明 |
|---|---|
| 简单版（默认） | 按顺序加照片 → 写提示词 → 选清晰度 / 时长 / 比例 / 数量 → 勾选 1–3 个 AI 工具 → 生成 |
| 动画故事（`anime.html`） | 写一句故事 → 从素材库自动挑角色和衣服、写分镜 → 画分镜图（可单张重画）→ 选模型生成 → 成片带字幕和配乐 |
| 专业版 | 分镜工作台、多模型版本对比、模型路由、成本账本 |

支持的工具：Seedance 2.5、可灵 V4、Veo 3.1、Muse Video 2（经 Compass 调用）。

**电影级制作（2026-12-19 起所有成片，花费不变）**：①导演提示词总带 `skills/mystudio-cinematography`（景别递进、每段一个有理由的运动、写明焦段且不变焦、三分法与前中后景），lint 拦 zoom、要求写 mm；②发布前 `finishing.py` 在 Mac 上做后期：横版且比例选“自适应”的裁成 2.39:1 宽银幕（裁切框随时间移动、保住山顶/人头和下方主体），统一调色、放大到长边 1920、细颗粒、高码率；后期失败就发原片；③Muse 白送的环境声压到 -30 LUFS 垫在配乐（-16 LUFS）下面；④复核也查构图、景别、运镜、调色。一段的视频先另存原片 `_seg1.mp4` 再做后期，重做 / 重拼都用没做过后期的片段。

Muse Video 2（2026-12-19 加入，要自己选，「自动」不会推荐它）：每段 4–30 秒、只有 720p、$0.04/秒（五折到 2027-01-01，之后 $0.08，报价自动切换）。接口只收首帧，所以同一处连拍的照片（看图时标同一个 scene）合成一个连续镜头，换了地方才切（2026-12-19 富士山渔港：6 张连拍各开一段，满屏跳切）；重做中间某一段时，和后一段的接缝可能跳一下。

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
| Vercel | `api/generate.py` / `job.py` | 校验口令与预算 → 照片存 Cloudflare R2 → 写进队列表 `MyVideoJob` |
| Mac | `server.py` 自带的取件员 `worker.py` | 每 5 秒取一次队列 → 用本机 Compass 提交、查询 → 结果写回；成片、分镜图转存到 R2 的 `out/<任务号>/`（长期保留） |

- 队列表 `MyVideoJob` / `MyVideoWorker` 放在 Fuofuo 的 Turso 库里，代码只允许访问这两张表（`api/_mvqueue.py: check_tables`）。
- Vercel 环境变量：`TURSO_DATABASE_URL`、`TURSO_AUTH_TOKEN`、`R2_ACCOUNT_ID`、`R2_ACCESS_KEY_ID`、`R2_SECRET_ACCESS_KEY`、`R2_BUCKET`、`R2_PUBLIC_URL`、`VIDEO_ACCESS_CODE`、`MAX_JOB_USD`。**不放 Compass 密钥。**
- Mac 的 `.env.local`：`COMPASS_BASE_URL`、`COMPASS_ENV_FILE`、`R2_*`（同上五项）、`FUOFUO_ENV_FILE`（只读其中的 TURSO_* 两项）。
- Mac 不在线时，手机仍可提交，任务排队；页面会提示。
- 测试：`python3 tests/relay_test.py`（真 SQLite + 假存储 + 假 Compass；R2 签名与目录结构见 `tests/r2_test.py`，不连外部服务）；`python3 tests/pwa_check.py <网址>`。

## 简单版流程（2026-12-18：看图 → 分镜确认 → 生成 → 配乐）

1. 手机 `POST /api/plan`：照片进 R2 的 `req/`，状态 `plan_queued`（这一步约 $0.05）。
2. Mac `worker.py` → `planner.py`：Claude 看图（描述、有无人物、横竖）→ 推荐工具（有人物=可灵，风景=Veo）→ 按分段写每段分镜。状态 `planned`。

   每步的模型（`planner.STEP_MODELS`，2026-12-18 定）：

   | 步骤 | 模型 | 出错时换 |
   |---|---|---|
   | 看图 | claude-sonnet-5-5（between_tools，不长思考） | claude-opus-5-5 |
   | 写中文分镜 | claude-fable-5-2 | claude-opus-5-5（不降到 Sonnet） |
   | 英文导演提示词 + 修正轮 | claude-opus-5-5，skill 原文放第一段打缓存标记 | — |

   这三步走**个人 Anthropic 密钥**，直连 `api.anthropic.com`（与学堂 `genibook/ai_tutor.py` 同一做法）；密钥由 `.env.local` 的 `CLAUDE_ENV_FILE` 指向本机文件，不进仓库、不上 Vercel。
   个人账号出错就报错，不转回 Compass；限流和 5xx 自动重试 2 次。导演提示词写不出来时不提交视频，不扣视频费。
   生成视频和配乐仍走 Compass。
3. 手机展示分镜卡，可改每段文字和配乐描述；`POST /api/confirm`（条件更新，只受理一次）→ `queued`。
4. Mac 按段无声生成、拼接，全部出片后用 Lyria 3 Pro 生成一首配乐统一混入（失败就发布无声版并说明）。
- 「跳过分镜」= `auto=true`：写完分镜直接生成，提交时按推荐范围最高价查预算。
- 高级设置里可多选工具 = 对比模式；分镜按「哪两张照片之间」对应，不同工具都能用。
- 本机版（server.py）用同一套代码，存储换成 `jobs/local.db` + 本地文件。
- 测试：`tests/storyboard_test.py`（流程）、`tests/ui_flow_test.py`（真浏览器走一遍）。

## 导演 skill（skills/）

- `skills/` 放的是 Higgsfield 系列导演 skill 原文（Seedance 提示词写法、人物表演、参考图用法、打斗编排、生物造型），**运行时直接读取**，改了文件下次生成就生效。
- `skillbook.py`：按这一单的内容挑 skill（总用写法；有人物加表演；有照片加参考图用法；提到打斗/怪物再加对应的），并用 HOUSE_RULES 覆盖和我们管线不同的地方（没有 @ 标签、每段独立、无声、真实家庭照片不加人）。
- 流程里用在两处：写中文分镜时带上写法和表演要点；确认分镜后由 `Planner.compile` 把每段写成英文结构化提示词（每个工具一次），`lint` 按 skill 硬规则检查（英文、正面说法、FOV 档位、首尾帧、时长、长度上限），不合格自动改一次，结果存在每段 `prompt_en`。写不出来就退回简单提示词并在结果上说明。
- `higgsfield-acting-skill` 是表演方法的旧版，不重复加载。测试：`tests/skills_test.py`。

## 分段接力（时长达标、照片全用上）

- 规划在 `api/_core.py`（`segments`），执行在 `pipeline.py`（Mac 取件员和本机版共用）。
- 照片按顺序两两作首尾帧：图1→图2、图2→图3……每张照片一定出现；单段放不下的时长，从上一段最后一帧接着生成；最后用 ffmpeg 拼成一条。
- 提示词里写的时长（如「二十秒」）页面会自动同步到时长设置；提交给模型的分段提示词会去掉时长字样，避免模型自己拉长（可灵曾因此出 20 秒、扣双倍）。
- 某段失败后不再提交后面的段；已完成的段留在 `outputs/`。
- **Mac 需要 ffmpeg**：`brew install ffmpeg`，或把 imageio-ffmpeg 轮子里的 `ffmpeg-macos-aarch64-*` 放到 `~/.local/bin/ffmpeg`；也可用环境变量 `FFMPEG_BIN` 指定。
- 测试：`python3 tests/pipeline_test.py`、`python3 tests/relay_test.py`（都不连外部服务）。

## 裁照片不切人（2026-12-18）

- 首尾帧是锁死的：以前居中裁，横图裁成竖版就把边上的人裁没了，提示词怎么改都救不回来。
- 看图时顺带记下每个人头的位置（`heads`）和主体外框（`main`）。`api/_framing.py` 据此决定裁哪里、自适应时选哪种画幅（先不切人，再少损失画面）；自己选的画幅会切到人就在价格说明里提醒。
- 交给导演 AI 看的也是裁好的图，不是原图。
- 重做：整条都重做时，会切人的画幅自动换掉；只重做其中几段时画幅不动，只提醒。旧任务没有位置信息，第一次重做时补看一次（约 $0.006）。
- 测试：`tests/revise_test.py`。

## 转场：分镜之间接得上（2026-12-18）

- 病根（实测逐帧运动量）：每段被写成“封闭文档”、分镜写“最后停在什么画面”，模型就在段尾减速停住，甚至停住几帧再猛跳到锁定的末帧；下一段又从静止起步，接缝处一停一冲，亮度也会差 5–10。
- `skills/mystudio-transitions/SKILL.md`：自己写的转场 skill（来源见文末）。核心是「在动作中间切」：前一段到最后一秒还在动，后一段一开始就已经在动，同一种运镜、同方向、同速度、同色温。
- 写分镜时（`write_beats`）多写一行 `seams`：每个接缝用哪种衔接（镜头连续运动 / 动作接动作 / 形状匹配 / 前景遮挡 / 甩镜头 / 光晕），分镜卡上显示「↪ 怎么接上一段」。
- 写英文提示词时（`compile`）多段就带上转场 skill；有上一段的要写 `HANDOFF IN`、有下一段的要写 `HANDOFF OUT`，`lint` 检查块是否齐全、`HANDOFF OUT` 里不许出现 settle / stop / hold 之类停住的词，不合格自动改一次。单段重做时把前后两段现在的 HANDOFF 写法交给导演，让新的这段接得上。
- AI 复核逐对比较接缝前后两帧：亮度色温、景别机位、人物位置朝向、运镜方向。
- 拼接（`pipeline.stitch`，成片、重做后重拼、变清晰都用它）先 `seam_plan` 量每段：段尾最后 0.5 秒里的“停住 + 猛跳”剪掉，段首和上一段重复的静止帧最多剪 3 帧，后一段亮度差在开头 1 秒内渐变补齐，接缝做 0.25 秒极短溶接；量不出来就退回直接拼。所以多段成片会比各段相加略短（每个接缝约 0.25 秒）。
- 测试：`tests/transitions_test.py`。

## 防扣费设计

- 确认框先列出每个工具的实际参数与预估费用，确认后才提交；单次预估超过上限（默认 $30）直接拒绝。
- 任务 ID 拿到即落盘；同一次点击只受理一次；失败不自动重试；服务重启会继续轮询未完成的任务，提交途中中断的标「未知」、不重提。
- 队列抢单用条件更新（仍是 queued 才改成 claimed），多台 Mac 也只会有一台接单。

## 成片 AI 复核

每条成片生成后，Mac 抽帧（每秒 4 帧、最多 90 帧 + 每个接缝前后各 1 帧 + 原照片；重做后的复核也带原照片）交给 **Claude Opus 5.5**（个人 Anthropic 密钥），
挑出人物变样、肢体畸形、接缝跳变、画风突变、分镜没演出来等问题，写在结果卡上。只挑问题，不会自动重做。
每条问题要写明依据是哪几帧，指不出帧的不收；和原照片一样的地方不算问题。5 秒约 $0.16、20 秒约 $0.27（估算）。抽帧看不出动作是否流畅。

分段文件（`outputs/*_segN.mp4`）和配乐（`*_music.*`）在 Mac 上保留 30 天，为以后只重做其中一段做准备。

## 动画故事

| 环节 | 在哪里 | 做什么 |
|---|---|---|
| 核对、报价、改状态 | `api/_anime.py`（Vercel 和本机共用） | `planned`（等看分镜）、`drawn`（等看画面）两处停下来等人确认，确认后才花下一步的钱 |
| 写分镜、画图、写动作提示词 | `animator.py`（Mac） | 每镜都拿素材库的定稿图当参考；画完 AI 对着定稿查一次，有硬伤自动重画一次；没查成会标出来 |
| 生成和拼接 | 沿用 `pipeline.py` / `segredo.py` / `hires.py` | 每镜独立、硬切；某一镜失败先用分镜图静止代替，可单独重做 |
| 后期 | `finishing.finish_plain` | 不调色不裁切，放大到长边 1920，烧字幕 |

角色按名字认：素材库固定分区「角色」里，`角色_C_正面`（C 手绘、A 精致 3D）就是一个角色，`角色_C_校服` 是一套衣服，`…合照_C` 定身高比例，文字素材「角色说明」写固定特征。

场景：素材库固定分区「场景」里的图片，做动画时可以在「在哪里」直接选（最多 3 个），分镜里编号 S1–S3，这些场景不用 AI 画、不花钱；画分镜图时 AI 画出来的满意场景，点大图里的「存为场景」就会存进去。
分镜图在 Mac 的 `outputs/anime/<任务>/`，做完 30 天后清掉；页面看的副本 7 天过期。测试：`tests/anime_test.py`、`tests/anime_ui_test.py`。

## 素材库固定分区（2026-12-20）

每个人的素材库最外层固定有：**角色**（做视频、动画时挑人物）、**场景**（做动画时直接选地点）、**成品 › 照片视频 / 动画**（做好的成品，存库时默认放这里）。分区不能改名、移动、删除（程序靠名字找它们），里面的文件夹和文件随便增删改。第一次打开素材库时自动补齐；旧的「卡通人物」会直接改名成「角色」。照片视频页有「选角色」「选场景」两个按钮，直接从对应分区挑参考图。

## 云端存储：Cloudflare R2（2026-12-19 起，不再用 Vercel Blob）

Vercel Blob 免费额度 1 GB，成片一多就被停用（上传、下载都 403）。现在所有云端文件放 Cloudflare R2 的 `mystudio` 桶（只给这个桶开的密钥），公开链接带随机后缀：

| 目录 | 放什么 | 保留 |
|---|---|---|
| `out/<任务号>/` | 成片、分镜图 | 长期 |
| `lib/<用户>/` | 素材库原件副本（地址带密钥派生指纹） | 长期；原件换了或彻底删除时一起删 |
| `req/` `parts/` `ref/` | 照片请求、上传分块、参考视频 | Mac 用完即删；桶规则 1 天自动删兜底 |

R2 免费 10 GB 存储、下载流量不收钱；超出 $0.015/GB/月。

## AI 账号（2026-12-19 起，不再花个人 API 的钱）

| 步骤 | 用什么 | 怎么调用 |
|---|---|---|
| 看图、写分镜、查分镜图 | Claude（Sonnet 5.5 / Opus 5.5）| 本机 `claude -p`，订阅账号 PC_16 → CC 依次用（PC_26 暂停，`MYSTUDIO_CLAUDE_ACCOUNTS=pro,pro2,work` 可加回），满了换下一个 |
| 写动作提示词、成片复核 | 个人 Codex（PX）的 GPT-6.3 Astra，出错或用满换 Claude Opus 5.5 | 本机 `codex exec`（`/Applications/ChatGPT.app/.../codex`，CODEX_HOME=~/.codex-personal）|
| 画图、配音、配乐、生成视频 | Compass | — |

`.env.local`：`MYSTUDIO_CLAUDE=api` 改回个人 API 密钥；`MYSTUDIO_CODEX=off` 关掉 PX。都满了只报错，不回退付费 API。

## 素材库

简单版、专业版、手机、本机共用一个素材库（`library.html`，组件 `lib.js` / `lib.css`）。

| 放在哪 | 内容 |
|---|---|
| Turso `MyVideoFolder` / `MyVideoAsset` | 文件夹、名字、备注、提示词和 skill 的文字、小缩略图 |
| Mac `library/<id>.<ext>`（不进仓库） | 图片、视频、音频原文件 |
| Cloudflare R2 | 上传分块 `parts/`（Mac 取走即删）、素材原件副本 `lib/<用户>/`（长期保留） |

- 支持文件夹增删改（可嵌套、可移动）、文件增删改（改名、备注、换文件、移动）、搜索、回收站（30 天）。
- 上传的照片在浏览器里重新存一遍，去掉拍摄地点等信息。
- 生成视频时可以直接选素材：图片当首尾帧，视频取开头或结尾画面，音频当配乐（不再买 AI 配乐），skill 交给 AI 导演参考。
- Mac 端处理在 `maclib.py`，由 `server.py` 启动。测试：`tests/library_test.py`、`tests/library_ui_test.py`。

## 登录与每人一套数据（2026-12-18）

- 用 fuofuo.com 的账号，不再用家庭口令。fuofuo 的登录 cookie 设在 `.fuofuo.com`，`myvideo.fuofuo.com` 收得到；
  `api/_auth.py` 拿它去问 `https://fuofuo.com/api/auth/session`（同 FamilyBalance 网关的做法，不需要 Fuofuo 的密钥），结果缓存 60 秒。
- 只有家人（admin / member）能用；没登录的页面由 `pwa.js` 跳到 `fuofuo.com/login?callbackUrl=…`，登录完回来。
- **只能用 myvideo.fuofuo.com 打开**：fuofuo 的登录只发给 `*.fuofuo.com`，旧网址 `mystudio-taupe.vercel.app` 永远是没登录（2026-12-19 查明：Shuning 手机桌面图标装的是旧网址，所以每次都要登录）。`vercel.json` 把旧网址的页面转到新网址，并提示换图标。
- **MyStudio 自己记住登录**（`api/_login.py`，2026-12-19）：fuofuo 认出本人后另发一份只给本站的登录（`__Host-mystudio-login`，HttpOnly，每次打开续 400 天，库里 `MyVideoLogin` 只存哈希）。之后 fuofuo 的 cookie 丢了、或 fuofuo 连不上都照样能进。
  打开页面（`/api/tools`）以 fuofuo 为准：换了账号就跟着换；在 fuofuo 点「退出」会留下 `fuofuo_out` 记号，这里一起退出；不是家人就拒绝。其他接口先认自己的登录，不必每次去问 fuofuo。
  要让某人立刻退出：删掉 `MyVideoLogin` 里他的行。有人说「又要登录」时查 `MyVideoLoginLog`（缺了哪份登录、什么浏览器，留 60 天）。
- 核对登录出错（fuofuo.com 超时 / 5xx）不算没登录：`_auth._ask` 重试 3 次，还不行 `/api/tools` 回 503，页面自己重试，不送去输密码。
  已登录的人被送到 `fuofuo.com/login` 时，fuofuo 会直接跳回来，不显示密码框。
- 没登录时 `pwa.js` 先盖「请先登录」卡片再跳转，任何情况都不会停在空白的新视频页；每次打开顺便请求一次 fuofuo 的 session 接口，把登录续 30 天。
- 任务、文件夹、素材按 `owner`（fuofuo 用户 id）分开：Vercel 接口一律用 `api/_owner.Owned(db, 用户id)`，自动加 owner 条件；Mac 取件员和素材库处理用原始 db，处理所有人的。
- 本机页面（127.0.0.1）只有 Mac 主人用，素材库按 `.env.local` 的 `LOCAL_OWNER` 读写。
- 「我的视频」来自云端（`/api/jobs`，可删除），换手机也在。测试：`tests/auth_test.py`。

## 制作流程

每条视频下面有一个流程区：① 生成 → ② 检查修改（可以多轮）→ ③ 定稿 → ④ 变清晰 → ⑤ 保存，只给当前这一步的按钮。

- 检查修改：AI 复核 + 自己加的问题 → 勾选 → 改提示词（看标出的改动）→ 生成新片段 → **自动拼回完整视频并重新检查**，进入下一轮（`t['round']`、`t['rounds']`）。
- 定稿（`op=finalize`）后修改区收起、不能再重做；「继续修改」（`op=reopen`）可以撤回。
- 默认清晰度 480p。没有真人时 480p 推荐 Seedance（便宜，之后能用同一草稿出高清），有真人仍推荐可灵。

## 单段重做 + 多版本

成片结果卡的「分段与版本」里，每段可以「重做这段」，也可以在已有版本之间切换（免费，Mac 重新拼接）。

| 做法 | 适合 | 接缝 |
|---|---|---|
| 可灵 V4 重新生成 | 有家人出镜 | 首帧 = 上一段结尾，末帧 = 下一段开头，前后段不动 |
| Veo 3.1 重新生成 | 风景、空镜、插画（每段 4/6/8 秒） | 同上 |
| Seedance 2.5 重新生成 | 没有真人的画面 | 同上 |
| Muse Video 2 重新生成 | 想便宜多试几版（只有 720p） | 首帧同上；末帧锁不住 |
| Seedance 2.5 只改几秒（试验，Compass 上未实测） | 没有真人、只坏了几秒 | 原片交给模型，输出与原片等长 |

- 共用逻辑 `api/_redo.py`（报价、排队、换版本，`/api/redo`）；Mac 端 `segredo.py`（生成、重新拼接、配乐、再复核）。
- 版本 1 是原片，每段最多 6 个版本；新版本生成好自动选用，旧版本留着可换回。
- 防扣费规则与生成相同；分段文件不在了（超过 30 天）就直接说明，不提交。测试：`tests/redo_test.py`。

### 按复核问题改提示词

复核框里勾选要改的问题（可跨段）→ Opus 逐条判断原因、只给出「原句 → 新句」（`op=prompts`，每段约 $0.28，不提交视频）→ 页面上看、可直接改 → `op=redo_fix` 原样用这份提示词重做。
- 用户自己看出的问题记在 `t['my_issues']`（`op=issue_add` / `issue_del`，不花钱），和 AI 的问题一起勾选、一起交给改写。
- `Planner.revise` + `skills/mystudio-prompt-revision`：给它看裁好的首尾帧、原照片、有问题那段的抽帧（每秒 4 帧）。每条问题先定原因：`prompt` 写法问题、`too_much` 动作太多、`image` 首尾图锁死了（改文字没用）、`not_real` 复核看错了；只有前两种一定要改句子。
- 替换由程序做（`skillbook.apply_edits`），没点名的句子一字不动。`check_revision` 检查每条问题都有判断和依据、该改的都有改动、用户写的问题不许判成看错、新句子符合写法规则；不合格带着原因返工，最多 2 次。
- 只有没有旧提示词、或旧提示词超过目标模型字数上限时，才退回整段重写（`compile(revise=…)`）。
- 直接重做时，选中的问题如果都不是改文字能解决的，就不提交、不花视频钱，并说明该怎么办。
- 意见送到对的段：`op=issue_route` 按「第几幕 / 第几张 / 几个场景」猜该记到哪段，页面让用户确认后再记。
- 页面上显示的 skill（`skills_used`）是真正交给模型的那几份和字数，不是计划用的。

也可以跳过预览直接重做（`op=redo` + `issues`）。页面只传问题编号，内容以任务里存的为准；`expect` 和实际价格对不上就不提交。

## 480p 试片 + 变清晰

| 步骤 | 做法 | 2026-12-18 经 Compass 实测 |
|---|---|---|
| 试片 | Seedance 480p，一律带 `draft: true`（和普通 480p 同价） | 4 秒 $0.416 |
| 放大到 1080p | `byteplus-video-quality-enhancement`，`tool_version` standard / professional，原片经 R2 `ref/` 临时给链接、用完删 | 标准 4 秒 $0.028，专业 2 秒 $0.138（约 3 分钟） |
| 正式出 1080p / 4K | `content:[{type: draft_task}]` + `resolution`，其余参数不能再传 | 1080p 4 秒 $2.298；4K 未实测 |

- 草稿编号 14 天有效；成片里有一段不是草稿（换了别的模型）就只能放大。正式版和草稿构图、动作基本一致，但不是逐帧相同，多段时接缝可能轻微跳动。
- 高清版记在 `t['hd']`，原成片不动；之后换段会把它标为旧的。Mac 端在 `hires.py`，接口同 `/api/redo`（`hd_quote` / `hd`）。测试：`tests/hires_test.py`。
- Seedance 1080p 返回的是 10 位 HEVC，手机浏览器常放不了，所以一律转成 H.264。

## 看完图之后随时改设置

分镜写好（`planned`）后，页面上的设置和文字是唯一依据，改任何一项都会立刻重新报价，生成时也用最新的，不重新看图：

- `/api/confirm` 的 `op=quote`（报价，不改任务）和 `op=confirm` 共用 `_core.resolve_plan`，所以显示的价格就是提交的价格；`expect` 对不上就不提交。
- 时长 / 工具变了多出来的段：可以自己写，留空则生成前由 Fable 按上下文补写（`planner.fill_beats`，约 $0.06）。少掉的段页面会列出来，改回去就恢复。
- 想法改了：`op=rewrite` 按新想法重写分镜，沿用原来的看图结果；失败时保留原分镜。
- 只有照片增删、换顺序才需要重新看图。测试：`tests/live_settings_test.py`。
