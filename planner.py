"""看图 + 分镜 + 配乐（只在 Mac 上运行）。

账号（Shuning 2026-12-19 改）：看图、分镜、导演提示词、复核默认走 Shuning 自己的 Claude 订阅（PC_16，满了换 PC_26，再满了换公司的 CC），
做法和 MyAIS 一样：在这台 Mac 上启动官方 claude 程序（claude -p），只给 Shuning 本人用。订阅都满了就报错，不自动改用付费 API。
配了 accounts=() 才走个人 Anthropic API 密钥（测试、或以后要换回去时）。配乐和生成视频走 Compass。

流程（专业版的结论搬到简单版）：
1. 看图：每张照片一句描述、有没有人物、横竖；全片统一的画面风格；配乐的情绪。
2. 选工具：有真人 → 可灵；没有真人 → 480p 试片用 Seedance，高清用 Veo（_core.recommend_tool）。
3. 写分镜：按选定工具的分段，每段一句“这一段演什么”，用户可在手机上改。
4. 成片后配乐：视频一律无声生成，最后整条配一首音乐（分段视频各自的原生声音在接缝处会跳）。

规则：只用每家最好的模型；AI 不编造照片和用户描述里没有的家庭经历。
"""
import base64, io, json, os, re, subprocess, tempfile, time
from pathlib import Path
import requests

from _compass import balance_msg
import _framing
import _hero
import skillbook
from _core import TOOLS, segments, seg_keys, recommend_tool, strip_duration_words

# 每一步用哪个模型（Shuning 2026-12-18 定：只有写分镜这一步用旗舰，其他按任务难度选）
STEP_MODELS = {
    '看图': ['claude-sonnet-5-5', 'claude-opus-5-5'],        # 感知类，Sonnet 视觉够用；失败时升到 Opus
    '写分镜': ['claude-opus-5-5'],                           # Shuning 2026-12-19 定：分镜用 Opus 5.5（原来是 Fable 5.2 优先）
    # Shuning 2026-12-19 定：写动作提示词（含修正、按问题改）先用个人 Codex 账号（PX）的 GPT-6.3 Astra，出错或用满再换 Opus 5.5
    # 2026-12-22 质检闭环：成片复核改成 Opus 5.5 优先、PX 后备——不能和写提示词同一个首选（自己检查自己）
    '成片复核': ['claude-opus-5-5', 'px:gpt-6.3-astra'],
    '导演提示词': ['px:gpt-6.3-astra', 'claude-opus-5-5'],
}
CHAT_MODEL = STEP_MODELS['写分镜'][0]   # 兼容旧引用
ANTHROPIC_URL = 'https://api.anthropic.com/v1/messages'
# 订阅账号：Claude Code 的配置目录 → 页面上的名字（和 MyAIS 一致）。CC 是公司 Enterprise 席位，Shuning 2026-12-19 已和公司确认可用，排在两个个人账号之后。
ACCOUNTS = {'pro': 'PC_16', 'pro2': 'PC_26', 'work': 'CC'}
CLAUDE_BIN = os.path.expanduser('~/.local/bin/claude')
CODEX_BIN = '/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex'   # /usr/local/bin/codex 那份是坏的（2026-12-19），MyAIS 用的也是这一份
CODEX_HOME = os.path.expanduser('~/.codex-personal')                              # PX：Shuning 个人 ChatGPT 登录（MyAIS 的 codexp）
LIMIT_WORDS = re.compile(r'hit your (session|weekly|usage|daily)? ?limit|usage limit|rate limit|limit reached|resets? ', re.I)
SAFE_WORDS = re.compile(r'safeguards flagged|usage policy|refus', re.I)
LOGIN_WORDS = re.compile(r'/login|not logged in|invalid api key|authentication|oauth', re.I)
MUSIC_MODELS = ('lyria-3-pro-preview', 'lyria-002')   # 先试 Lyria 3 Pro（2026-12-18 经 Compass 仍报参数错误）；实际由 Lyria 2 出（30 秒一段，循环）


class PlanError(Exception):
    pass


REVIEW_FRAMES = 90   # 成片复核最多看几帧（每秒 4 帧，22 秒以内不会放稀）


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def friendly_http(status, text):
    if status == 402 or '40200' in text or 'balance not enough' in text:
        return balance_msg(text)
    if status in (401, 403):
        return f'Compass 拒绝访问（HTTP {status}）：请确认 Mac 连着公司网络、密钥有效'
    return f'Compass 出错（HTTP {status}）：{text[:200]}'


ACCOUNT_BAD = re.compile('余额不足|密钥无效|密钥（|用量上限')   # 账号本身的问题：换模型、重试都没用


def _jline(l):
    try:
        return json.loads(l)
    except ValueError:
        return {}


def friendly_claude(status, text):
    low = text.lower()
    if 'credit balance' in low or status == 402:
        return '个人 Anthropic 账号余额不足，请到 console.anthropic.com 充值（没有改用 Compass）'
    if 'usage limits' in low:   # 用户自己在 Console 设的每月上限
        m = re.search(r'on (\d{4}-\d\d-\d\d)', text)
        return '个人 Anthropic 账号到了每月用量上限' + (f'，{m.group(1)} 自动恢复' if m else '') + '；要现在用，请到 console.anthropic.com 的 Limits 调高'
    if status in (401, 403):
        return f'个人 Anthropic 密钥无效或没有权限（HTTP {status}）'
    if status in (429, 529):
        return f'个人 Anthropic 账号限流或官方繁忙（HTTP {status}），请稍后再试'
    return f'Anthropic 出错（HTTP {status}）：{text[:200]}'


# 美元 / 百万 token（Anthropic 标价 2026-11）：输入、输出、缓存读取；缓存写入按输入 ×1.25（5 分钟缓存）
PRICES = {'claude-fable-5-2': (8.0, 40.0, 0.20), 'claude-opus-5-5': (4.0, 20.0, 0.20), 'claude-sonnet-5-5': (2.0, 10.0, 0.10)}
LYRIA2_USD = 0.06   # 每次 30 秒（Vertex 标价）


def _shrink(data, edge=1024):
    """发给看图模型的照片缩到最长边 edge，省 token（Claude 按像素计：1600px 约 1600 token/张，1024px 约 790）。
    先用 Pillow；本机 Pillow 装的是 x86 版、在 M 芯片上加载不了（2026-12-18 发现），退到 ffmpeg。
    同一张图同一尺寸只缩一次：复核、写提示词每一轮都发同一批分镜图，以前每张每轮开一个 ffmpeg（2026-12-22）。"""
    import hashlib
    key = (hashlib.sha1(data).hexdigest(), edge)
    if key in _SHRUNK:
        return _SHRUNK[key]
    out = _shrink_raw(data, edge)
    if len(_SHRUNK) > 300:
        _SHRUNK.clear()
    _SHRUNK[key] = out
    return out


_SHRUNK = {}


def _shrink_raw(data, edge):
    try:
        return _shrink_pil(data, edge)
    except Exception:
        pass
    try:
        import subprocess, tempfile
        from pathlib import Path
        from pipeline import ffmpeg_bin
        with tempfile.TemporaryDirectory() as td:
            a, b = Path(td) / 'a.jpg', Path(td) / 'b.jpg'
            a.write_bytes(data)
            subprocess.run([ffmpeg_bin(), '-v', 'error', '-y', '-i', str(a), '-vf',
                            f"scale='if(gt(iw,ih),min({edge},iw),-2)':'if(gt(iw,ih),-2,min({edge},ih))'", '-q:v', '3', str(b)],
                           check=True, timeout=60)
            return b.read_bytes()
    except Exception:
        return data


def _shrink_pil(data, edge):
    if True:
        from PIL import Image
        im = Image.open(io.BytesIO(data)); im = im.convert('RGB')
        k = edge / max(im.size)
        if k < 1:
            im = im.resize((round(im.width * k), round(im.height * k)))
        buf = io.BytesIO(); im.save(buf, 'JPEG', quality=85)
        return buf.getvalue()


def _size(data):
    try:
        from _compass import image_size   # 本机 Pillow 用不了时会退到 sips
        return image_size(data)
    except Exception:
        return None


BOX_RULE = ('heads 是画面里每个人的头（含头发；画中的佛菩萨、卡通、动物主角也算，背景里的小人不算），main 是主体连同手里拿的东西的外框；'
            '坐标是 0–1000 的整数，左上角是 [0,0]、右下角是 [1000,1000]。裁画面时靠它避免切掉人，要贴着实际位置写；没有人就给 []。')


def parse_json(text):
    """从模型回复里取出第一个完整的 JSON 对象（容忍 ```json 包裹、前后说明文字、后面又跟一段 JSON 或文字）。
    2026-12-19：GPT-6.3 Astra 写完提示词 JSON 后又跟了一段，原来「第一个 { 到最后一个 }」整段解析就报格式错。"""
    text = text or ''
    m = re.search(r'\{.*\}', text, re.S)
    if m:
        try:
            return json.loads(m.group(0))
        except ValueError:
            pass
    dec = json.JSONDecoder()
    for i in (k for k, ch in enumerate(text) if ch == '{'):
        try:
            d, _ = dec.raw_decode(text, i)
        except ValueError:
            continue
        if isinstance(d, dict) and d:
            return d
    raise PlanError('AI 返回的分镜格式不对，请重试')


def own_skills(extra):
    """用户从素材库选的 skill：放在内置 skill 之后、系统规则之前（系统规则优先）。"""
    return ''.join(f'\n\n<user_skill name="{n}">\n{t[:30000]}\n</user_skill>' for n, t in extra or [])


def key_desc(k, n=1):
    """段落键 → 给人看的说明。n：照片张数；两张以上还出现「只有开头」的段，就是不能锁结尾的 Muse。"""
    if k.startswith('tail'):
        return '紧接上一段的最后一个画面，继续往下演'
    if 'to' in k:
        a, b = (int(x) for x in k.split('to'))
        return f'一个连续镜头：从图片{a + 1}的画面开始，依次走到图片{b + 1}的内容，中间不切换'
    a, b = k.split('-')
    if a == 'None':
        return '开场（没有照片，纯文字生成）'
    if b == 'None' and n > 1:
        return f'Muse 版：从图片{int(a) + 1}的画面开始，结尾不锁定' + (f'，然后直接切到图片{int(a) + 2}' if int(a) + 1 < n else '')
    return f'从图片{int(a) + 1}的画面' + ('开始' if b == 'None' else f'过渡到图片{int(b) + 1}的画面')


def scenes_of(photos, n):
    return [p.get('scene') for p in photos] if photos and len(photos) == n else None


def layout(main, chosen, n, duration, scenes=None):
    """分段，以及所有选中工具的段落键并集（不同工具续接段数不同）。"""
    keys, secs = [], {}
    for t in [main] + [x for x in chosen if x != main]:
        ss = segments(t, n, duration, scenes)
        for k, x in zip(seg_keys(ss), ss):
            if k not in keys:
                keys.append(k); secs[k] = x['duration']
    # 写上秒数：分镜按秒数安排动作量（每 3 秒约一个主要动作），塞太多会糊、跳帧
    return segments(main, n, duration, scenes), keys, {k: key_desc(k, n) + (f'（这段约 {secs[k]} 秒）' if secs.get(k) else '') for k in keys}


HERO_RULE = '''另外列出 heroes：想法里的主角级角色、动物或关键道具中，上面任何一张照片的说明里都没有的那些，最多 3 个，没有就给空数组。
视频模型只看得到照片，这些东西得先画出来定下样子，否则每一段都长得不一样。look 用一句中文写清它长什么样，数量和结构要写死
（例如「一只白天鹅身形的鸟，一个身子上并排长出两条细长脖子、两个头，羽毛珍珠白，翅膀金边，长尾」），画风跟照片一致，想法里没说的细节由你定。
不要列：照片里已经有的；真人（家人、朋友、名人）；天气、光效、水波、花瓣、云雾；只出现一下的路人和小物件。
'''


class Planner:
    def __init__(self, base, token, post=requests.post, log=print, claude_key='', retry_s=5, accounts=(), run=subprocess.run, codex=''):
        """accounts：按顺序试的订阅账号（配置目录名，见 ACCOUNTS）；空就用 claude_key（个人 API 密钥）。"""
        self.claude_key, self.retry_s = claude_key, retry_s   # 个人 Anthropic 密钥；base/token 只用于配乐
        self.accounts, self.run, self.codex = tuple(accounts), run, codex   # codex：PX 的 CODEX_HOME；空 = 不用 PX（测试、或关掉时）
        self.base, self.token, self.post, self.log = base, token, post, log
        self.usage = []   # 每次调用的真实用量：{step, model, in, out, usd}

    def _record(self, step, model, tin, tout, usd=None, cache_write=0, cache_read=0, account=None):
        if usd is None:
            pi, po, pc = PRICES.get(model, (0, 0, 0))
            usd = (tin * pi + cache_write * pi * 1.25 + cache_read * pc + tout * po) / 1e6
        row = dict(step=step, model=model, tokens_in=tin, tokens_out=tout, usd=round(usd, 4),
                   account=account or self.used or ('personal' if model.startswith('claude') else 'compass'))
        if cache_write or cache_read:
            row.update(cache_write=cache_write, cache_read=cache_read)
        self.usage.append(row)

    def take_usage(self):
        u, self.usage = self.usage, []
        return u

    def chat(self, content, max_tokens=2500, step='写分镜', cache_first=False):
        """按 STEP_MODELS 选模型调用；第一个模型失败（余额、下线、拒答、5xx）就换下一个。
        content 用 OpenAI 写法（text / image_url）。cache_first=True 时第一段文字打缓存标记（放稳定不变的 skill 原文）。"""
        key = next((k for k in STEP_MODELS if step.startswith(k)), '写分镜')
        errs = []
        for k, model in enumerate(STEP_MODELS[key]):
            if model.startswith('px:') and not self.codex:
                continue
            try:
                if model.startswith('px:'):   # PX 回的不是 JSON 也算失败，换 Claude 再写（这几步都要 JSON）
                    out = self._chat_codex(model[3:], content, step); parse_json(out)
                else:
                    out = self._chat_once(model, content, max_tokens, step, cache_first)
                self.last_model = model   # 这次实际用的模型（复核结果里记下来）
                return out
            except PlanError as e:
                errs.append(f'{model}: {e}')
                spare = self.codex and any(m.startswith('px:') for m in STEP_MODELS[key][k + 1:])   # 后面还有 PX（另一个账号）：Claude 用满了也能接着做
                if ACCOUNT_BAD.search(str(e)) and not model.startswith('px:') and not spare:   # Claude 账号本身的问题，换 Claude 的别的模型没用；PX 出问题就换 Claude
                    raise
                self.log(f'{step} 用 {model} 失败，换下一个', str(e)[:120])
        raise PlanError('；'.join(errs)[:300])

    used = ''      # 订阅模式下这次实际用的账号（PC_16 / PC_26）
    last_model = ''   # 上一次 chat 实际用的模型
    blocked = ''   # 个人 Claude 账号整体不能用时的原因（到上限、没余额、密钥失效）；恢复后自动清空

    def ping(self):
        """账号能不能用：发一个最小请求（不到 $0.0001，被拒时不收费）。返回 '' 或原因；网络问题不算账号问题。"""
        if self.accounts:   # 订阅：问一个最短的问题（占用一点点订阅用量，不花钱）
            try:
                self._chat_cli('claude-haiku-5-5', [{'type': 'text', 'text': 'Reply with OK.'}], '检查账号', record=False)
                self.blocked = ''
            except PlanError as e:
                self.blocked = str(e) if ACCOUNT_BAD.search(str(e)) else self.blocked
            return self.blocked
        if not self.claude_key:
            return ''
        try:
            r = self.post(ANTHROPIC_URL, headers={'x-api-key': self.claude_key, 'anthropic-version': '2023-06-01'}, timeout=30,
                          json=dict(model='claude-haiku-5-5', max_tokens=16, messages=[{'role': 'user', 'content': 'hi'}]))
        except requests.RequestException:
            return self.blocked
        msg = friendly_claude(r.status_code, r.text) if r.status_code != 200 else ''
        self.blocked = msg if ACCOUNT_BAD.search(msg) else ''
        return self.blocked

    def _chat_once(self, model, content, max_tokens, step, cache_first):
        """订阅账号走 claude -p；否则个人 Anthropic 密钥直连官方 /v1/messages。限流和 5xx 没有扣费，重试 2 次。"""
        if self.accounts:
            return self._chat_cli(model, content, step)
        if not self.claude_key:
            raise PlanError('还没配置个人 Anthropic 密钥（.env.local 的 CLAUDE_ENV_FILE）')
        blocks = []
        for c in content:
            if c['type'] == 'text':
                blocks.append({'type': 'text', 'text': c['text']})
            else:
                head, data = c['image_url']['url'].split(',', 1)
                blocks.append({'type': 'image', 'source': {'type': 'base64', 'media_type': head[5:].split(';')[0], 'data': data}})
        if cache_first and blocks and blocks[0]['type'] == 'text':
            blocks[0]['cache_control'] = {'type': 'ephemeral'}
        body = dict(model=model, max_tokens=max_tokens + 4000, messages=[{'role': 'user', 'content': blocks}])
        if 'sonnet-5-5' in model:
            body['thinking'] = {'type': 'between_tools'}   # 看图不需要长思考（学堂同样做法）
        for i in range(3):
            try:
                r = self.post(ANTHROPIC_URL, headers={'x-api-key': self.claude_key, 'anthropic-version': '2023-06-01'}, timeout=600 if max_tokens > 20000 else 300, json=body)
            except requests.RequestException as e:
                if i < 2 and isinstance(e, requests.ConnectionError) and not isinstance(e, requests.Timeout):
                    time.sleep(self.retry_s * (i + 1)); continue   # 抽帧请求有几 MB，家里网络偶尔会断
                raise PlanError(f'连不上 Anthropic：{type(e).__name__}')
            if i == 2 or not (r.status_code == 429 or r.status_code >= 500):
                break
            time.sleep(self.retry_s * (i + 1))
        if r.status_code != 200:
            msg = friendly_claude(r.status_code, r.text)
            if ACCOUNT_BAD.search(msg):
                self.blocked = msg
            raise PlanError(msg)
        self.blocked = ''
        try:
            d = r.json()
            u = d.get('usage') or {}
            self._record(step, model, int(u.get('input_tokens') or 0), int(u.get('output_tokens') or 0),
                         cache_write=int(u.get('cache_creation_input_tokens') or 0), cache_read=int(u.get('cache_read_input_tokens') or 0))
            if d.get('stop_reason') == 'refusal':
                raise PlanError('模型拒绝了这个请求')
            if d.get('stop_reason') == 'max_tokens':
                raise PlanError('AI 回复太长被截断了，请重试')
            return ''.join(c.get('text', '') for c in d['content'] if c.get('type') == 'text')
        except (ValueError, KeyError, IndexError, TypeError):
            raise PlanError('Anthropic 返回格式不对')

    def _chat_cli(self, model, content, step, record=True):
        """用 Shuning 自己的 Claude 订阅：启动官方 claude 程序（不带工具、不读设置和 MCP、不存会话、不加载 CLAUDE.md 的规则），
        把文字和图片按 Messages 格式从标准输入传进去，取回最终回答。一个账号满了换下一个；都满了报错（不改用付费 API）。"""
        blocks = []
        for c in content:
            if c['type'] == 'text':
                blocks.append({'type': 'text', 'text': c['text']})
            else:
                head, data = c['image_url']['url'].split(',', 1)
                blocks.append({'type': 'image', 'source': {'type': 'base64', 'media_type': head[5:].split(';')[0], 'data': data}})
        msg = json.dumps({'type': 'user', 'message': {'role': 'user', 'content': blocks}}, ensure_ascii=False) + '\n'
        env = {k: v for k, v in os.environ.items() if not k.startswith(('ANTHROPIC_', 'CLAUDE_CODE_', 'CLAUDECODE'))}   # 别继承本机会话的网关、令牌
        cmd = [CLAUDE_BIN, '-p', '--input-format', 'stream-json', '--output-format', 'stream-json', '--verbose', '--model', model,
               '--tools', '', '--strict-mcp-config', '--setting-sources', 'project', '--no-session-persistence',
               '--system-prompt', 'You are an assistant inside a family video tool. Follow the user message exactly and return only what it asks for.']
        full = []
        tries = [a for a in self.accounts for _ in (0, 1)]; again = set()   # 每个账号最多两次：安全检查偶尔误拦（2026-12-19 同一条分镜再试就过了）
        for n, acct in enumerate(tries):
            name = ACCOUNTS.get(acct, acct)
            if n % 2 and acct not in again:
                continue
            with tempfile.TemporaryDirectory() as cwd:   # 空目录：不会读到任何项目的 CLAUDE.md
                try:
                    r = self.run(cmd, input=msg, capture_output=True, text=True, timeout=900, cwd=cwd,
                                 env=dict(env, CLAUDE_CONFIG_DIR=os.path.expanduser(f'~/.claude-{acct}')))
                except subprocess.TimeoutExpired:
                    raise PlanError(f'Claude（{name}）15 分钟没有回答')
                except OSError as e:
                    raise PlanError(f'这台 Mac 上启动不了 claude 程序：{e}')
            res = next((d for d in map(_jline, r.stdout.splitlines()) if d.get('type') == 'result'), None)
            text = str((res or {}).get('result') or r.stderr or '没有回答')[:300]
            if res and not res.get('is_error'):
                if record:
                    u = res.get('usage') or {}; self.used = name
                    self._record(step, model, int(u.get('input_tokens') or 0) + int(u.get('cache_read_input_tokens') or 0) + int(u.get('cache_creation_input_tokens') or 0),
                                 int(u.get('output_tokens') or 0), usd=0); self.used = ''
                self.blocked = ''; again.discard(acct)
                return res['result']
            if SAFE_WORDS.search(text) and n % 2 == 0:
                again.add(acct); self.log(f'{step} 被安全检查拦了一下，再试一次', name); continue
            again.discard(acct)
            if LIMIT_WORDS.search(text):
                full.append(f'{name}（{text}）'); continue
            if LOGIN_WORDS.search(text):
                full.append(f'{name} 没登录'); continue
            raise PlanError(f'Claude（{name}）出错：{text}')
        self.blocked = f'个人 Claude 订阅都到了用量上限：{"；".join(full)}' if any('没登录' not in x for x in full) else f'个人 Claude 订阅没登录：{"、".join(full)}，在 Mac 上用 CLAUDE_CONFIG_DIR 登录一次（密钥无效）'
        raise PlanError(self.blocked)

    def _chat_codex(self, model, content, step):
        """用 Shuning 个人 Codex 账号（PX）：启动官方 codex exec（只读、空目录、不存会话、不请求批准）。
        图片写成临时文件用 -i 传，文字里在原来的位置标「[图片 N]」；提示词从标准输入传（长 skill 不受命令行长度限制）。
        2026-12-19 踩坑：标准输入不关，codex 会一直等，10 分钟超时。"""
        with tempfile.TemporaryDirectory() as td:
            imgs, txt = [], []
            for c in content:
                if c['type'] == 'text':
                    txt.append(c['text'])
                else:
                    head, data = c['image_url']['url'].split(',', 1)
                    f = Path(td) / f'img{len(imgs) + 1:03d}.{"png" if "png" in head else "jpg"}'; f.write_bytes(base64.b64decode(data)); imgs.append(str(f)); txt.append(f'[图片 {len(imgs)}]')
            prompt = ((f'下面文字里的「[图片 N]」指按顺序附上的第 N 张图片。\n' if imgs else '')
                      + '直接给出答案；不要运行任何命令、不要读写文件、不要上网。\n\n' + '\n'.join(txt))
            out = Path(td) / 'answer.txt'
            cmd = [CODEX_BIN, 'exec', '--json', '-m', model, '-s', 'read-only', '-c', 'approval_policy="never"', '--skip-git-repo-check', '--ephemeral',
                   '-C', td, '-o', str(out)] + [x for f in imgs for x in ('-i', f)] + ['-']
            env = {k: v for k, v in os.environ.items() if not k.startswith('OPENAI_')}
            env['CODEX_HOME'] = self.codex
            try:
                r = self.run(cmd, input=prompt, capture_output=True, text=True, timeout=900, cwd=td, env=env)
            except subprocess.TimeoutExpired:
                raise PlanError('PX 15 分钟没有回答')
            except OSError as e:
                raise PlanError(f'这台 Mac 上启动不了 codex：{e}')
            ev = [_jline(l) for l in r.stdout.splitlines()]
            done = next((d for d in ev if d.get('type') == 'turn.completed'), None)
            answer = out.read_text(encoding='utf-8').strip() if out.is_file() else ''
            if not done or not answer:
                why = next((str(d.get('message') or d.get('error') or d) for d in ev if d.get('type') in ('error', 'turn.failed')), '') or r.stderr.strip()[-200:]
                raise PlanError(f'PX（{model}）没有回答：{why[:200]}')
            u = done.get('usage') or {}
            self.used = 'PX'; self._record(step, model, int(u.get('input_tokens') or 0), int(u.get('output_tokens') or 0), usd=0); self.used = ''
            return answer

    # ---- 1 看图 ----
    def analyze(self, idea, images):
        n = len(images)
        sizes = [_size(b) for b in images]
        ask = f'''你是家庭短视频的导演助理。用户想做一条视频，想法是：
「{idea}」
下面按顺序给你 {n} 张照片（图片1…图片{n}）。{"没有照片，只按文字想法。" if not n else ""}
请只输出一个 JSON 对象，不要其他文字：
{{
  "photos": [{{"i": 1, "scene": 1, "caption": "一句中文，客观描述画面里有什么", "people": true, "characters": true, "people_count": 2, "clear_faces": true,
              "heads": [[left, top, right, bottom], …], "main": [left, top, right, bottom],
              "composition": "English, visible facts only: who stands where (left/right from camera), facing and gaze, shot size, camera height",
              "light": "English: light source and direction, white balance in Kelvin, time of day"}}],
  "title": "不超过 12 个字的标题",
  "style": "全片统一的画面风格一句话（画风、光线、色调、镜头运动），尊重用户想法里的风格要求，不写时长",
  "music_zh": "配乐一句中文（情绪、乐器、速度），纯音乐不要人声",
  "music": "同一配乐的英文描述，给音乐模型用，纯音乐 instrumental"
}}
要求：people 指画面里有没有真人（含背影）；画像、佛像、雕塑、卡通不算真人。characters 指画面里有没有要动起来、要表演的角色：真人、画里的人物、佛菩萨、卡通、动物都算；纯风景才是 false。scene 是场面编号：相邻几张是同一个地方、同一个场面（连拍、同一处稍后的时刻、同一条船继续往前开）就用同一个数字，换了地方或场面就用下一个数字。photos 数组必须正好 {n} 项。
{BOX_RULE}
不要编造照片和用户想法里没有的人物或经历。'''
        content = [{'type': 'text', 'text': ask}]
        for b in images:
            content.append({'type': 'image_url', 'image_url': {'url': 'data:image/jpeg;base64,' + base64.b64encode(_shrink(b)).decode()}})
        d = parse_json(self.chat(content, step='看图'))
        photos = d.get('photos') or []
        if len(photos) != n:
            raise PlanError(f'AI 只看懂了 {len(photos)}/{n} 张照片，请重试')
        for i, ph in enumerate(photos):
            ph['i'] = i + 1
            ph['composition'] = str(ph.get('composition') or '')[:400]; ph['light'] = str(ph.get('light') or '')[:200]
            ph['people'] = bool(ph.get('people'))
            ph['scene'] = ph['scene'] if isinstance(ph.get('scene'), int) and not isinstance(ph.get('scene'), bool) else None
            if 'characters' in ph:
                ph['characters'] = bool(ph['characters']) or ph['people']
            _framing.clean(ph, sizes[i])
            if sizes[i]:
                w, h = sizes[i]; ph['orientation'] = '竖' if h > w * 1.05 else '横' if w > h * 1.05 else '方'
        return dict(photos=photos, title=str(d.get('title') or '')[:30], style=str(d.get('style') or '')[:300],
                    music_zh=str(d.get('music_zh') or '')[:200], music=str(d.get('music') or '')[:400])

    def locate(self, images):
        """只问人在哪（旧任务看图时还没有这一项）。返回 [{w, h, heads, main}]；看不出来就抛 PlanError。"""
        ask = f'''下面按顺序是 {len(images)} 张照片。{BOX_RULE}
只输出 JSON：{{"photos": [{{"i": 1, "heads": [[left, top, right, bottom]], "main": [left, top, right, bottom]}}]}}，photos 正好 {len(images)} 项。'''
        content = [{'type': 'text', 'text': ask}] + [{'type': 'image_url', 'image_url': {'url': 'data:image/jpeg;base64,' + base64.b64encode(_shrink(b)).decode()}} for b in images]
        got = parse_json(self.chat(content, step='看图·人在哪')).get('photos') or []
        if len(got) != len(images) or not all(isinstance(x, dict) for x in got):
            raise PlanError('没看清照片里人的位置')
        return [_framing.clean(dict(heads=x.get('heads') or [], main=x.get('main')), _size(b)) for x, b in zip(got, images)]

    # ---- 3 写分镜 ----
    def write_beats(self, idea, info, keys_plan, extra=(), fixed=None, restyle=False):
        """keys_plan: [(key, 说明)]。返回 {key: 一句分镜}。fixed：已经定下、不能改的段（只补写其余的）。
        restyle：想法改了，顺便更新 info['style']。"""
        caps = '\n'.join(f'图片{p["i"]}：{p.get("caption", "")}' for p in info['photos']) or '（没有照片）'
        lines = '\n'.join(f'- {k}：{desc}' for k, desc in keys_plan)
        done = '\n'.join(f'- {k}：{v}' for k, v in (fixed or {}).items())
        done = f'\n已经定下的段落（不要改、不要重复里面的情节，只让新写的段落和它们衔接）：\n{done}\n' if done else ''
        st = '，"style": "按新想法更新后的全片画面风格一句话"' if restyle else ''
        hero = not fixed and bool(info['photos'])   # 只有照片视频、整份分镜一起写时才认主角（补写几段时不改）
        st += '，"heroes": [{"name": "双头鸟", "look": "样子一句话"}]' if hero else ''
        all_keys = [k for k, _ in keys_plan] + list(fixed or {}); muse = [k for k in all_keys if len(info['photos']) > 1 and (k.endswith('-None') or 'to' in k)]
        twin = ('标着「Muse 版」的段落是同一个故事的另一种剪法，单独成片：它们自己要从头到尾把故事讲完整，和其他照片段落不是前后关系，情节重复没关系。\n'
                if muse and any(re.fullmatch(r'\d+-\d+', k) for k in all_keys) else '')
        ask = f'''你是家庭短视频的导演。用户的想法：
「{idea}」
照片内容：
{caps}
全片风格：{info.get("style", "")}

视频按下面的段落依次生成再拼接成一条，每段的首尾画面按下面的说明由照片锁定。请为每段写一句中文分镜，给家长看、可以改。
按下面导演 skill 的要点写：只写看得见的（谁在哪、做什么动作、镜头怎么动），按“原因 → 结果”写动作，写清这一段最后到达什么画面（镜头和人物还在动着到达，不是停住）；
有人物时给他们一件正在做的事（不写“开心”“感动”这类情绪词）；只用正面说法。
像摄影指导一样写：每段开头写明景别（远景/全景/中景/近景/特写）和唯一的镜头运动（固定机位、缓推、缓拉、横移跟拍、摇、升降，写方向），整片的景别要有变化——先远景交代地点，再走近到动作和细节，最后用远景收；镜头运动要有理由（跟着人或船走、揭示远处的东西）；不写“变焦”。
动作量按段落秒数来：大约每 3 秒只放一个主要动作（4–5 秒 1 个，8 秒最多 2 个，10 秒以上最多 3 个），人从画面一边走到另一边也算一个；想法里的动作多就分给不同段落，或只留最重要的——塞太多会糊、跳帧、动作被跳过，重做要再花一次钱。
要把用户想法里的情节按顺序分配到对应段落，前后衔接自然。不写秒数，不加人、不编造经历，每句 30–80 字。
{twin}再为每个接缝写一句“怎么从上一段接过来”（seams，键是后一段的段落键，第一段不写）：按转场 skill 选一种衔接（镜头连续运动 / 动作接动作 / 形状匹配 / 前景遮挡穿过 / 甩镜头 / 光晕过渡），写清什么一直在动、往哪个方向，20–50 字。

<导演 skill 要点（原文）>
{skillbook.beat_guide()}
</导演 skill 要点>{own_skills(extra)}
{done}要写的段落：
{lines}
{HERO_RULE if hero else ''}只输出 JSON：{{"beats": {{"段落键": "分镜文字"}}, "seams": {{"段落键": "怎么从上一段接过来"}}{st}}}，beats 的键必须和上面完全一致。'''
        d = parse_json(self.chat([{'type': 'text', 'text': ask}], max_tokens=2000, step='写分镜'))
        beats = {k: str(v).strip()[:300] for k, v in (d.get('beats') or {}).items() if str(v).strip()}
        missing = [k for k, _ in keys_plan if k not in beats]
        if missing:
            raise PlanError(f'AI 漏写了 {len(missing)} 段分镜，请重试')
        if restyle and str(d.get('style') or '').strip():
            info['style'] = str(d['style']).strip()[:300]
        if hero:
            old = info.get('hero') or {}; got = _hero.clean_list(d.get('heroes'), old.get('list'))
            info['hero'] = dict(list=got, frames={}, off=bool(old.get('off')) and [h['name'] for h in got] == [h['name'] for h in old.get('list') or []]) if got else None
        seams = {k: str(v).strip()[:160] for k, v in (d.get('seams') or {}).items() if k in beats and str(v).strip()}
        info['seams'] = {**({} if not fixed else info.get('seams') or {}), **seams}   # 怎么从上一段接过来：分镜卡上给人看，导演提示词照着写
        return {k: beats[k] for k, _ in keys_plan}

    def storyboard(self, idea, images, duration, tools=None, extra=(), res='480p'):
        """返回给手机展示和确认的分镜（不花视频的钱）。tools 为空 = 自动推荐。"""
        idea = (idea or '').strip()
        info = self.analyze(strip_duration_words(idea) or idea, images)
        rec, reason = recommend_tool(info['photos'], res)
        chosen = [t for t in (tools or []) if t in TOOLS] or [rec]
        n = len(images)
        main = chosen[0] if rec not in chosen else rec
        segs, keys, desc = layout(main, chosen, n, duration, scenes_of(info['photos'], n))
        beats = self.write_beats(idea, info, [(k, desc[k]) for k in keys], extra)
        picked = skillbook.pick(idea, info['photos'], n)
        return dict(info, tool=rec, reason=reason, tools=chosen, beats=beats, keys=keys, key_desc=desc,
                    segs=[dict(s, key=k) for s, k in zip(segs, seg_keys(segs))], model=CHAT_MODEL,
                    models={k: v[0] for k, v in STEP_MODELS.items()},
                    skills=[dict(name=k, why=w) for k, w in picked] + [dict(name=k, why='素材库') for k, _ in extra])

    def rewrite(self, idea, sb, duration, tools=None, extra=()):
        """想法或设置改了：沿用看图结果，只重写分镜文字（不重新看图）。"""
        sb = dict(sb); rec = sb['tool']; n = len(sb.get('photos') or [])
        chosen = [t for t in (tools or []) if t in TOOLS] or [rec]
        main = chosen[0] if rec not in chosen else rec
        segs, keys, desc = layout(main, chosen, n, duration, scenes_of(sb.get('photos'), n))
        beats = self.write_beats(idea, sb, [(k, desc[k]) for k in keys], extra, restyle=True)
        return dict(sb, tools=chosen, beats=beats, keys=keys, key_desc=desc, segs=[dict(s, key=k) for s, k in zip(segs, seg_keys(segs))],
                    skills=[dict(name=k, why=w) for k, w in skillbook.pick(idea, sb.get('photos'), n)] + [dict(name=k, why='素材库') for k, _ in extra])

    def fill_beats(self, idea, sb, keys, extra=()):
        """只补写缺的段；用户已经定下的段原样不动。"""
        fixed = {k: v for k, v in (sb.get('beats') or {}).items() if v and k not in keys}
        return self.write_beats(idea, sb, [(k, key_desc(k, len(sb.get('photos') or []))) for k in keys], extra, fixed=fixed)

    def skills_for(self, idea, photos, n_img, extra=(), chained=False, tool=None):
        """compile 实际会交给模型的 skill，给页面显示用：[{name, why, chars}]。tool：按模型裁剪后的字数（和 compile 发出去的一致）。"""
        return [dict(name=k, why=w, chars=len(skillbook.skill_text(k, n_img, idea, tool))) for k, w in skillbook.pick(idea, photos, n_img, chained, tool=tool)] + \
               [dict(name=k, why='你从素材库选的', chars=min(30000, len(t))) for k, t in extra or []]

    # ---- 3b 转成模型提示词（确认分镜后、生成前）----
    def compile(self, idea, sb, tool, segs, images, sound='music', extra=(), revise=None, neighbors=None, lessons=''):
        """按 skills/ 里的导演 skill，把（用户确认过的）中文分镜写成发给视频模型的英文提示词。
        revise：{段落键: {prompt, note}}，重做时带上原来用的提示词和要改的问题，只改该改的地方。
        neighbors：重做一段时前后两段现在用的提示词 {prev, next}，新写的这段要和它们接得上。
        返回 ({段落键: 提示词}, {段落键: 仍未解决的问题})。一次调用写完这个工具的所有段落，保证人物、光线前后一致。"""
        photos = sb.get('photos') or []
        segs = [dict(s, has_prev=s.get('has_prev', i > 0 or s.get('first') == 'prev'), has_next=s.get('has_next', i < len(segs) - 1)) for i, s in enumerate(segs)]
        chained = any(s['has_prev'] or s['has_next'] for s in segs)
        seams = sb.get('seams') or {}
        picked = skillbook.pick(idea, photos, len(images or []), chained, tool=tool)
        slack = skillbook.revise_slack(tool) if revise else 0   # 整段重写时最多多给预算的 10%：以前 +800 字，每重做一次就更长
        ends = skillbook.ends_locked(tool); para = skillbook.fmt(tool) == 'paragraph'
        lines = []
        for n, s in enumerate(segs):
            k = s.get('key')
            first = f'image {s["first"] + 1}' if isinstance(s['first'], int) else (('last frame' if ends else 'closing picture') + ' of the previous segment' if s['first'] == 'prev' else 'none (text only)')
            if ends:
                last = 'Last frame = ' + (f'image {s["last"] + 1}' if s.get('last') is not None else 'none (free ending)')
            else:   # 这个模型只收首帧：别让它以为有结束画面
                last = 'Ending = in words only: one sentence on the pose after the main action (this model takes the first-frame image only)'
            if s.get('upto') is not None:
                last += (f'. ONE CONTINUOUS TAKE covering images {s["first"] + 1}–{s["upto"] + 1}: only image {s["first"] + 1} is sent to the video model; the others show where the take goes. '
                         f'Move through what they show, in order, at an even pace, reaching what image {s["upto"] + 1} shows in the final moment. One unbroken take at one shot size')
            nxt = (' | Followed by another segment: end with a short HANDOFF OUT, still moving.' if ends and not para else
                   ' | Followed by another segment: the closing sentence keeps the camera and the subject moving.' if ends else
                   ' | Followed by another segment that continues this take: the closing sentence keeps the camera and the subject moving.' if n + 1 < len(segs) and segs[n + 1]['first'] == 'prev' else
                   ' | Followed by another segment (a cut to the next photo): end on the pose after the main action.')
            lines.append(f'- key "{k}": {s["duration"]} seconds. First frame = {first}. {last}. '
                         f'Storyboard beat (Chinese, approved by the user): {s.get("beat") or ""}'
                         + (f' | Seam INTO this segment (planned, Chinese): {seams.get(k) or "continuous camera move"}' if s['has_prev'] else '')
                         + (nxt if s['has_next'] else ' | Last segment of the film.'))
        caps = '\n'.join(f'image {p["i"]}: {p.get("caption", "")} | composition: {p.get("composition", "")} | light: {p.get("light", "")}'
                          for p in photos) or '(no photos)'
        prefix = ('You are the director of a short family video. Use the skills below to write one video-generation prompt per segment.\n\n'
                  + skillbook.bundle(picked, len(images or []), idea, tool))   # 只含 skill 原文：同一组 skill 每次完全一样，才能命中缓存
        ask = f'''{own_skills(extra)}

{skillbook.house_rules(tool, sound, slack, chained)}
{(chr(10) + lessons + chr(10)) if lessons else ''}
The user's idea (Chinese): {idea}
Overall look agreed with the user: {sb.get("style", "")}
Photos, in order (attached below):
{caps}

Segments to write (each one becomes its own generation; keep people, wardrobe, light and screen direction consistent from one to the next):
{chr(10).join(lines)}'''
        nb = neighbors or {}
        if nb.get('prev'):
            ask += '\n\nThe PREVIOUS segment (kept as it is) ends like this. The opening of this segment continues exactly this motion, direction, speed and light:\n<previous_segment_end>\n' + (skillbook.block(nb['prev'], 'HANDOFF OUT') or nb['prev'][-900:]) + '\n</previous_segment_end>'
        if nb.get('next'):
            ask += '\n\nThe NEXT segment (kept as it is) starts like this. The ending of this segment leads into exactly this motion, direction, speed and light:\n<next_segment_start>\n' + (skillbook.block(nb['next'], 'HANDOFF IN') or nb['next'][:900]) + '\n</next_segment_start>'
        for k, r in (revise or {}).items():
            ask += f'''

REVISION of segment "{k}". It was already generated once and the user watched the result. Seconds are counted from the start of this segment.
What must change (Chinese, highest priority, fix every line):
{r["note"]}
Prompt that produced the flawed result:
<previous_prompt>
{r.get("prompt") or "(not available)"}
</previous_prompt>
Edit the previous prompt so that it fixes every point above. Turn each fix into concrete, visible, positive direction (who, how many, pose, proportions, where things come from and go) placed at the right moment.
This is an EDIT, not a rewrite: the user will compare the two versions word by word. Keep the same structure in the same order and copy every sentence that is not affected by a fix exactly, character for character. Change only the sentences a fix needs (plus anything that breaks a house rule, the character budget, or contradicts the attached images); delete sentences that did not work rather than stacking new ones on top. If the characters have nothing visible to do, add one short sentence with where they look and one reaction. If there is no previous prompt, or it is far over the character budget or in another format than the house rules ask for, write a full new one in that format and keep what worked.'''
        content = [{'type': 'text', 'text': prefix}, {'type': 'text', 'text': ask}]
        for b in images or []:
            content.append({'type': 'image_url', 'image_url': {'url': 'data:image/jpeg;base64,' + base64.b64encode(_shrink(b, 768)).decode()}})
        keys = [s.get('key') for s in segs]
        prompts = self._prompts(self.chat(content, max_tokens=16000, step=f'导演提示词·{tool}', cache_first=True), keys)
        problems = {s['key']: skillbook.lint(prompts.get(s['key']), s, tool, slack) for s in segs}
        problems = {k: v for k, v in problems.items() if v}
        if problems:   # 不合格的段落让模型按问题清单改一次
            fix = ask + '\n\nYour previous prompts:\n' + json.dumps(prompts, ensure_ascii=False) + \
                '\n\nFix ONLY these problems and return the full JSON again:\n' + \
                '\n'.join(f'- {k}: ' + '; '.join(v) for k, v in problems.items())
            try:
                prompts.update({k: v for k, v in self._prompts(self.chat([content[0], {'type': 'text', 'text': fix}] + content[2:], max_tokens=16000,
                                                                       step=f'导演提示词修正·{tool}', cache_first=True), keys).items() if v})
            except PlanError as e:
                self.log('提示词修正失败，用第一版', str(e))
            problems = {s['key']: skillbook.lint(prompts.get(s['key']), s, tool, slack) for s in segs}
            problems = {k: v for k, v in problems.items() if v}
        return prompts, problems

    def revise(self, idea, seg, tool, old, issues, images, video=None, originals=(), neighbors=None, extra=(), look=None):
        """按问题改旧提示词：先拿抽帧和照片判断每条问题的真假和原因，再只给「原句 → 新句」，由程序替换。
        issues：[{who: ai|user, at, desc, fix}]；images：真正会发给视频模型的首（尾）帧；originals：原照片；video：有问题的那一段；
        look：这次换了画幅等，要告诉模型的一句话。
        返回 dict(prompt, triage=[{n, desc, cause, why, todo, edits:[{old,new,zh}]}], missed=[没改成的原因])。"""
        img = lambda b, e: {'type': 'image_url', 'image_url': {'url': 'data:image/jpeg;base64,' + base64.b64encode(_shrink(b, e)).decode()}}
        listed = '\n'.join(f'{n}. [{"written by the USER" if x.get("who") == "user" else "automatic reviewer"}] '
                           + (f'at {x["at"]:.1f}s: ' if x.get('at') is not None else 'whole segment: ') + x['desc']
                           + (f' | suggested fix: {x["fix"]}' if x.get('fix') else '') for n, x in enumerate(issues, 1))
        nb = neighbors or {}
        near = ''.join(f'\nThe {w} segment stays as it is; the seam must still match its {n}:\n{skillbook.block(nb[k], n) or (nb[k][-500:] if k == "prev" else nb[k][:500])}\n'
                       for k, w, n in (('prev', 'PREVIOUS', 'HANDOFF OUT'), ('next', 'NEXT', 'HANDOFF IN')) if nb.get(k))
        prefix = f'<skill name="{skillbook.REVISION}">\n{skillbook.load(skillbook.REVISION)}\n</skill>'
        ask = f'''{own_skills(extra)}

The user watched one generated segment and wants the issues below fixed. Follow the mystudio-prompt-revision skill.

Target model: {skillbook.MODEL_NOTE.get(tool, tool).split('.')[0]}. This segment lasts {seg["duration"]} seconds; seconds are counted from its start. Silent video.
The user's idea (Chinese): {idea}
Storyboard beat (Chinese, approved by the user): {seg.get("beat") or ""}
{("New for this take: " + look) if look else ""}{near}
Issues:
{listed}

Prompt that produced the flawed segment:
<old_prompt>
{old}
</old_prompt>

The patched prompt stays within {skillbook.revise_limit(tool, old)} characters (the old one has {len(old)}); make room by deleting sentences that did not work (an edit with an empty "replace" deletes its passage). English; write "why", "todo" and "zh" in plain Chinese for a parent who does not read the prompt.
Return JSON only:
{{"triage": [{{"issue": 1, "cause": "prompt|too_much|image|not_real", "why": "依据：第几秒看到什么 / 照片里是什么样", "todo": "cause 是 image 时：要换什么图、改什么画幅或时长；其他留空"}}],
 "edits": [{{"issue": 1, "find": "exact passage copied from the old prompt, matches exactly once", "replace": "the corrected passage", "zh": "原来写的是什么 → 现在改成什么"}}]}}
Every issue appears in triage exactly once.'''
        content = [{'type': 'text', 'text': prefix}, {'type': 'text', 'text': ask}]
        names = ['FIRST-FRAME image as it will be sent (the segment must start on it)', 'LAST-FRAME image as it will be sent (the segment must end on it)']
        for n, b in zip(names, images):
            content += [{'type': 'text', 'text': f'[{n}]'}, img(b, 768)]
        for i, b in enumerate(originals or [], 1):
            content += [{'type': 'text', 'text': f'[ORIGINAL photo {i}, uncropped]'}, img(b, 768)]
        if video:
            from pipeline import frames_every
            for t, b in frames_every(video, 4, 512, 40):
                content += [{'type': 'text', 'text': f'[flawed video, {t:.2f}s]'}, {'type': 'image_url', 'image_url': {'url': 'data:image/jpeg;base64,' + base64.b64encode(b).decode()}}]
        best = None; turn = content
        for k in range(3):
            try:
                d = parse_json(self.chat(turn, max_tokens=12000, step='导演提示词·按问题改' + ('（返工）' if k else ''), cache_first=True))
                new, triage, edits, bad = skillbook.check_revision(old, d, issues, seg, tool)
            except PlanError as e:
                if k == 2 and not best:
                    raise
                self.log('按问题改提示词出错', str(e)[:120]); continue
            if best is None or len(bad) < len(best[2]):
                best = (new, triage, bad)
            if not bad:
                break
            turn = content + [{'type': 'text', 'text': 'Your previous answer:\n' + json.dumps(d, ensure_ascii=False) + '\n\nIt was rejected by the checker. Fix these points and return the full JSON again, keeping everything that was fine:\n- ' + '\n- '.join(bad)}]
        new, triage, bad = best
        if bad:
            self.log('按问题改提示词：仍有没过的检查', '；'.join(bad)[:300])
            if len(new) > skillbook.revise_limit(tool, old) or any('occurs' in x or 'triage' in x for x in bad):
                raise PlanError('AI 改了三次仍没通过检查（' + bad[0][:120] + '）')
        return dict(prompt=new, triage=triage, missed=bad)

    @staticmethod
    def _prompts(text, keys):
        d = parse_json(text)
        got = {str(k): str(v).strip() for k, v in (d.get('prompts') or {}).items() if str(v).strip()}
        missing = [k for k in keys if k not in got]
        if missing:
            raise PlanError(f'导演提示词少了 {len(missing)} 段')
        return got

    # ---- 5 成片复核 ----
    def review(self, video, idea, sb, segs, photos=None, cut_times=None, title=''):
        """Claude 不收视频，所以抽帧看：每秒 4 帧（最多 REVIEW_FRAMES 帧，长片自动放稀）+ 每个接缝前后各 1 帧 + 原照片。
        每条问题要写明依据是哪几帧；指不出帧的不收（2026-12-18：每秒 1 帧时把「妈妈咬到冰激凌」看漏、把原图就有的红袖当成问题）。
        返回 {verdict, summary, issues:[{seg,t,severity,type,desc,fix}], limits}。只挑问题，不触发任何重做。"""
        from pipeline import frame_at, frames_every, probe
        dur = probe(video)['dur'] or sum(s['duration'] for s in segs)
        real = [((probe(s['local'])['dur'] if s.get('local') and Path(s['local']).exists() else None) or s['duration']) for s in segs]
        k = dur / (sum(real) or dur); cuts, acc = [], 0
        for x in real:
            acc += x * k; cuts.append(acc)
        if cut_times and len(cut_times) == len(segs) - 1:            # 拼接时记下的真正剪辑点：按段长推算会差几帧
            cuts = [float(x) for x in cut_times] + [dur]
        marks = [(round(c + d, 2), f'，第 {i + w} 段{n}') for i, c in enumerate(cuts[:-1]) for d, w, n in ((-.08, 1, '最后一帧'), (.08, 2, '第一帧'))]
        img = lambda b: {'type': 'image_url', 'image_url': {'url': 'data:image/jpeg;base64,' + base64.b64encode(b).decode()}}
        anime = bool((sb or {}).get('shots'))   # 动画逐镜硬切：换机位、换景别本来就是剪辑，不算接缝问题
        jump = '' if anime else '景别或机位有没有突然跳、'
        same = '' if anime else '相邻两段是不是同样景别、同样机位（景别/跳切）；'
        beats = '\n'.join(f'- 第 {i + 1} 段（{cuts[i - 1] if i else 0:.1f}–{cuts[i]:.1f} 秒）：{s.get("beat") or "（没有分镜文字）"}' for i, s in enumerate(segs))
        content = [{'type': 'text', 'text': f'''你是严格的成片质检。下面是一条 AI 生成视频的抽帧（不是完整视频），请逐帧对照，找出观众会注意到的问题。
用户的想法：「{idea}」
画面风格：{(sb or {}).get("style", "")}
分镜：
{beats}

检查：人物脸部/身份前后是否一致、人数是否变化；手、手指、肢体是否畸形；物体凭空出现或融化；
接缝（每个接缝前后那两帧逐对比较）：亮度/色温有没有突然变、{jump}人物位置或朝向有没有突然换、镜头运动方向有没有反过来；

画风、光线、颜色是否前后一致；分镜写的动作有没有演出来；每张原照片的画面有没有出现；有没有乱码文字。
只写你在画面里确实看到的，并写明是哪几帧；看不清就不写。抽帧看不出动作是否流畅、快慢是否自然，不要猜。
下结论前先核对：
- 抽帧按时间先后排好，标着「第 N 段最后一帧 / 第一帧」的两张就是真正的剪辑点；两段之间正常的切换镜头不是问题。
- 说某个动作“没演出来”，要把那一段时间的每一帧都看过；哪怕只有一两帧做到了，也算演出来了。
- 说外形、衣服、颜色、道具“不对”，先和原照片比。原照片本来就是这样的，不是问题（画里本来就有的彩光、配色也一样）。两张原照片之间本身不同的，也不算视频的错。
- fix 里写到人的长相、发型、衣服时，以原照片为准，不要自己编。
- 也按电影标准看：主体（人头、山顶、船）有没有被画框切掉、画面中间是不是大片空白（构图）；{same}镜头是不是自己变焦或无目的地漂（运镜）；前后两段颜色、亮度是不是对不上（调色）。'''}]
        if anime:   # 动画故事：原照片就是分镜图
            content[0]['text'] += '''
这是动画短片，每一镜之间是逐镜硬切（换机位、换景别是正常剪辑，不算问题）。【原照片】是每一镜的分镜图（前面按镜头顺序是开始画面，后面可能还有结束画面）。再按动画标准看：
- 角色离不离谱：脸型、眼镜、发长、衣服图案、身高比例有没有偏离分镜图；转头时脸有没有变形。
- 关键姿势：这一镜的动作有没有做完，笑点或结果看不看得清；道具数量前后对不对。
- 没有台词的人嘴是不是一直在动；所有人是不是同时乱动；背景有没有跟着晃；画风有没有往写实滑。'''
        if title:   # 2026-12-22：复核把片头的片名当成了提前出现的台词字幕，触发了修不好的重做
            content[0]['text'] += f'\n片头约 0.4–2.8 秒，画面左下方那行小字「{title}」是成片自己加的片名字卡，不是台词字幕，不算问题。'
        for i, b in enumerate(photos or []):
            content += [{'type': 'text', 'text': f'【原照片 {i + 1}】'}, img(_shrink(b, 1024))]
        few = dur <= 6.5                                             # 短片看大图，长片看小图，控制费用
        shots = {t: (b, '') for t, b in frames_every(video, 4, 1024 if few else 768, REVIEW_FRAMES)}
        for t, note in marks:
            b = frame_at(video, t, 1024 if few else 768)
            if b:
                shots[t] = (b, note)
        for t in sorted(shots):
            b, note = shots[t]; seg = next((i for i, c in enumerate(cuts) if t < c - .005), len(cuts) - 1) + 1
            content += [{'type': 'text', 'text': f'【{t:.2f} 秒，第 {seg} 段{note}】'}, img(b)]
        n = len(shots)
        if not n:
            raise PlanError('抽不出画面')
        content.append({'type': 'text', 'text': '''只输出 JSON：
{"verdict": "good 或 minor 或 redo", "summary": "一句中文总评",
 "issues": [{"seg": 1, "t": 3.5, "frames": [3.25, 3.5], "severity": "high 或 low", "type": "人物|肢体|物体|接缝|画风|剧情|照片|文字|构图|景别|调色|运镜", "desc": "看到了什么", "fix": "重做这段时该怎么改，一句话"}]}
verdict：good=没有明显问题；minor=有小瑕疵但能用；redo=至少一段有明显硬伤、建议重做。issues 按严重程度排，最多 8 条，没有就给空数组。frames 是你看到这个问题的帧的秒数（照抄上面标的数字），必填。'''})
        d = parse_json(self.chat(content, max_tokens=8000, step='成片复核'))
        issues = []; dropped = 0
        for x in (d.get('issues') or [])[:8]:
            try:
                seg = int(x.get('seg') or 0); t = round(float(x.get('t') or 0), 1)
            except (TypeError, ValueError):
                continue
            seen = [x for x in (_num(v) for v in (x.get('frames') if isinstance(x.get('frames'), list) else [])) if x is not None and any(abs(x - y) < .13 for y in shots)]
            if not seen:   # 指不出是哪一帧看到的：不采信
                dropped += 1; continue
            if title and len(title) >= 2 and title in str(x.get('desc') or '') and min(seen) < 3.2:   # 说的是片头片名字卡：不是视频的问题，重做也修不了
                dropped += 1; continue
            if 1 <= seg <= len(segs):
                issues.append(dict(seg=seg, t=t, frames=seen[:6], severity='high' if x.get('severity') == 'high' else 'low', type=str(x.get('type') or '')[:10],
                                   desc=str(x.get('desc') or '')[:200], fix=str(x.get('fix') or '')[:200]))
        from _qc import verdict_of   # 结论只按保留下来的问题推：模型自己给的 verdict 不采信（证据不全的严重问题丢掉后它还说 redo）
        return dict(verdict=verdict_of(issues), summary=str(d.get('summary') or '')[:200], issues=issues, frames=n, photos=len(photos or []),
                    model=self.last_model, **({'dropped': dropped} if dropped else {}))

    # ---- 4 配乐 ----
    def music(self, prompt, seconds):
        """返回 (音频字节, 扩展名)。依次尝试 Lyria 3 Pro、Lyria 2；都失败抛 PlanError。"""
        text = f'{prompt}. Instrumental only, no vocals. About {int(seconds)} seconds long, with a gentle natural ending.'
        errs = []
        for m in MUSIC_MODELS:
            if m == 'lyria-002':   # 2026-12-18 经 Compass 实测可用：返回 48kHz WAV（约 30 秒）
                clean = re.sub(r',?\s*(no vocals|instrumental only|without vocals)\.?', '', prompt, flags=re.I).strip(' ,.')
                body = {'instances': [{'prompt': f'{clean}. Instrumental.', 'negative_prompt': 'vocals, singing, speech, lyrics'}],
                        'parameters': {'sample_count': 1}}
                url = f'{self.base}/models/{m}:predict'
            else:
                body = {'contents': [{'role': 'user', 'parts': [{'text': text}]}], 'generationConfig': {'responseModalities': ['AUDIO']}}
                url = f'{self.base}/models/{m}:generateContent'
            r = None
            for attempt in range(2 if m == 'lyria-002' else 1):   # Lyria 2 偶发 400，重试一次
                try:
                    r = self.post(url, headers={'Authorization': 'Bearer ' + self.token}, json=body, timeout=300)
                except requests.RequestException as e:
                    r = None; err = type(e).__name__; continue
                if r.status_code == 200 or r.status_code == 402:
                    break
            if r is None:
                errs.append(f'{m}: {err}'); continue
            if r.status_code == 402:
                raise PlanError(friendly_http(402, r.text))
            if r.status_code != 200:
                errs.append(f'{m}: HTTP {r.status_code}'); continue
            try:
                found = find_audio(r.json())
            except ValueError:
                found = None
            if found:
                self._record('配乐', m, 0, 0, LYRIA2_USD if m == 'lyria-002' else 0.08)
                return found
            errs.append(f'{m}: 返回里没有音频')
        raise PlanError('配乐生成失败（' + '；'.join(errs) + '）')


def find_audio(obj):
    """在模型返回里找 base64 音频：Gemini 的 inlineData、Vertex 的 bytesBase64Encoded / audioContent。"""
    stack = [obj]
    while stack:
        x = stack.pop()
        if isinstance(x, dict):
            inl = x.get('inlineData') or x.get('inline_data')
            if isinstance(inl, dict) and inl.get('data') and 'audio' in (inl.get('mimeType') or inl.get('mime_type') or 'audio'):
                mt = inl.get('mimeType') or inl.get('mime_type') or 'audio/mpeg'
                return base64.b64decode(inl['data']), 'wav' if 'wav' in mt else 'mp3'
            for k in ('bytesBase64Encoded', 'audioContent'):
                if isinstance(x.get(k), str) and len(x[k]) > 100:
                    return base64.b64decode(x[k]), 'wav'
            stack.extend(x.values())
        elif isinstance(x, list):
            stack.extend(x)
    return None
