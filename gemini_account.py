"""用 Shuning 自己的 Google AI 订阅画图（2026-12-31）：启动官方命令行 agy（Antigravity CLI）的无人值守模式，和调 Claude 订阅的做法一样。

- 只用官方程序和它自己的登录，不碰令牌。Google 条款不许几个人共用一个账号的额度：只给 Mac 主人自己的任务用，家里其他人的照旧走 Compass。
- 自定义助手只带 generate_image 一个工具、原样转交提示词：每张约 17 秒、3 千多 token（默认助手要 2 万多）。
- 出图固定约 1K（16:9 是 1344×756），做 720p 视频够用。额度按周恢复；画图另有一个 `agy usage` 看不到的上限：
  AI Plus 2026-12-31 实测画完 4 张就 429（用量还显示 95%），165 小时后才恢复。用满后按它说的时间歇着，记在 state 文件里，重启也不白试。
- 画图工具一次最多收 3 张参考图（2026-12-31 真跑：带 7 张直接被拒），多的拼成两张大图，提示词里写清哪一格是什么。
- 任何问题（额度用完、没登录、出错、提示词或参考图被改过）都抛 AccountOut，调用的地方转回 Compass。
"""
import base64, difflib, json, os, re, shutil, subprocess, tempfile, threading, time
from datetime import datetime
from pathlib import Path

AGY = os.path.expanduser('~/.local/bin/agy')
BRAIN = Path.home() / '.gemini/antigravity-cli/brain'
MODEL = 'gemini-nano-banana-3（我的账号）'
RATIOS = ('1:1', '2:3', '3:2', '3:4', '4:3', '9:16', '16:9')
MIN_LEFT = 3        # 周额度剩不到 3% 就不再试（画到一半没额度更慢）
MAX_IMAGES = 3      # generate_image 的 ImagePaths 上限
CELL = 768          # 拼图时每一格的边长
REST_S = 600        # 出错后歇 10 分钟再用这个账号，免得每张图都白等一次
AGENT = '''---
name: draw
description: Calls generate_image exactly once with the given prompt and reference images.
tools:
  - generate_image
excludeDefaultComponents: true
mainAgent: true
subagent: false
model: flash
---
You are a pass-through to the generate_image tool. The user message is a JSON object with "prompt", "aspect_ratio" and "image_paths". Call generate_image exactly once: Prompt = the prompt string copied character for character (never shorten, translate or improve it), AspectRatio = aspect_ratio, ImagePaths = image_paths in the same order, ImageName = "frame". Then reply only with DONE. If the tool fails, reply only with the exact error text and never retry.
'''


class AccountOut(Exception):
    """这次不能用自己的账号画（原因写给人看）。"""


def sheet(pics):
    """几张图拼成一张网格图（白底、每格等大、不裁不变形），从左到右、从上到下。返回 (JPEG 字节, 每行几格)。"""
    from pipeline import ffmpeg_bin
    cols = min(len(pics), 3 if len(pics) <= 6 else 4); step = CELL + 16
    with tempfile.TemporaryDirectory() as td:
        args = []
        for k, b in enumerate(pics):
            (Path(td) / f'{k}.img').write_bytes(b); args += ['-i', str(Path(td) / f'{k}.img')]
        fl = ''.join(f'[{k}:v]scale={CELL}:{CELL}:force_original_aspect_ratio=decrease,pad={step}:{step}:(ow-iw)/2:(oh-ih)/2:white,setsar=1,format=yuvj420p[c{k}];' for k in range(len(pics)))
        fl += ''.join(f'[c{k}]' for k in range(len(pics))) + (f'xstack=inputs={len(pics)}:fill=white:layout=' + '|'.join(f'{k % cols * step}_{k // cols * step}' for k in range(len(pics))) if len(pics) > 1 else 'null') + '[o]'
        out = Path(td) / 'sheet.jpg'
        r = subprocess.run([ffmpeg_bin(), '-v', 'error', '-y', *args, '-filter_complex', fl, '-map', '[o]', '-frames:v', '1', '-q:v', '2', str(out)], capture_output=True, text=True, timeout=120)
        if r.returncode or not out.is_file():
            raise ValueError('参考图拼不起来：' + r.stderr[-200:])
        return out.read_bytes(), cols


def flatten(parts):
    """Compass 的「文字、图、文字、图」→ 一段提示词 + 按顺序的参考图（最多 3 张）：agy 的画图工具只收这两样。
    超过 3 张时第一张（要改的原图，或场景）单独放，保住清晰度；其余按顺序平分拼成两张。"""
    head, refs, label = [parts[0]['text']], [], ''   # 第一段总是整张图的要求，后面每段文字说明紧跟着的那张图
    for x in parts[1:]:
        if 'text' in x:
            if label:
                head.append(label)
            label = x['text']
        else:
            refs.append((base64.b64decode(x['inlineData']['data']), label)); label = ''
    if label:
        head.append(label)
    if not refs:
        return '\n\n'.join(head), []
    lines = ['REFERENCE IMAGES, in the order they are attached:']; files = []
    one = lambda b, t: (files.append(b), lines.append(f'Reference image {len(files)}' + (f': {t}' if t else '')))
    if len(refs) <= MAX_IMAGES:
        for b, t in refs:
            one(b, t)
    else:
        one(*refs[0]); rest = refs[1:]; half = (len(rest) + 1) // 2
        for group in (rest[:half], rest[half:]):
            if len(group) == 1:
                one(*group[0]); continue
            b, cols = sheet([x for x, _ in group]); files.append(b)
            lines.append(f'Reference image {len(files)} is a SHEET of {len(group)} separate pictures on white, only for looking things up; never draw the sheet, its grid or its white background:')
            lines += [f'  - row {k // cols + 1}, column {k % cols + 1}: {t or "same subject as the previous picture"}' for k, (_, t) in enumerate(group)]
    return '\n\n'.join(head) + '\n\n' + '\n'.join(lines), files


class GeminiAccount:
    def __init__(self, bin=AGY, brain=BRAIN, run=subprocess.run, log=print, clock=time.time, state=None):
        self.bin, self.brain, self.run, self.log, self.clock = str(bin), Path(brain), run, log, clock
        self.lock = threading.Lock(); self.slots = threading.Semaphore(2)   # 同时最多画 2 张
        self.until, self.why, self.checked = 0, '', 0
        self.state = Path(state) if state else None
        try:
            d = json.loads(self.state.read_text()); self.until, self.why = float(d['until']), str(d['why'])
        except (AttributeError, OSError, ValueError, KeyError, TypeError):
            pass

    def _env(self):
        # 有这些变量时程序可能改用按量付费的密钥，或继承别的会话：都去掉
        return {k: v for k, v in os.environ.items() if not re.match(r'(GEMINI|GOOGLE|ANTIGRAVITY|AGY)_', k)}

    def _rest(self, why, until=None):
        with self.lock:
            self.until, self.why = until or self.clock() + REST_S, why
            if self.state and until:   # 只记有明确恢复时间的
                try:
                    self.state.write_text(json.dumps(dict(until=self.until, why=why), ensure_ascii=False))
                except OSError:
                    pass
        self.log('Gemini 账号先不用', why)

    def out(self):
        """现在能不能用：能用返回 ''，否则返回原因。额度一分钟最多查一次（不耗额度）。"""
        with self.lock:
            if self.clock() < self.until:
                return self.why
            if self.clock() - self.checked < 60:
                return ''
            self.checked = self.clock()
        try:
            r = self.run([self.bin, 'usage'], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=40, env=self._env())
            t = (r.stdout or '') + (r.stderr or '')
        except (OSError, subprocess.SubprocessError) as e:
            self._rest(f'Gemini 账号的程序打不开（{type(e).__name__}）'); return self.why
        if re.search(r'sign in|not signed in|not logged', t, re.I):
            self._rest('Gemini 账号没登录（在 Mac 终端运行 ~/.local/bin/agy login）'); return self.why
        m = re.search(r'Gemini Models\s+.*?Remaining\s+(\d+)%\s+(\S+)?', t)
        if not m:
            self._rest('查不到 Gemini 账号的额度'); return self.why
        if int(m.group(1)) < MIN_LEFT:
            try:
                back = datetime.fromisoformat((m.group(2) or '').replace('Z', '+00:00')).timestamp() + 60
            except ValueError:
                back = self.clock() + 3600
            back = max(back, self.clock() + 60)
            self._rest(f'Gemini 账号这周的额度用完了（{time.strftime("%m-%d %H:%M", time.localtime(back))} 恢复）', back); return self.why
        return ''

    def draw(self, parts, ratio):
        """返回图片字节；不行就抛 AccountOut。"""
        why = self.out()
        if why:
            raise AccountOut(why)
        if ratio not in RATIOS:
            raise AccountOut(f'Gemini 账号画不了 {ratio} 的画幅')
        with self.slots:
            why = self.out()   # 排队时前一张可能已经把额度用完
            if why:
                raise AccountOut(why)
            return self._draw(parts, ratio)

    def _draw(self, parts, ratio):
        try:
            prompt, files = flatten(parts)
        except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as e:
            raise AccountOut(f'Gemini 账号：{str(e)[:160]}')
        cid = ''
        with tempfile.TemporaryDirectory(prefix='mystudio-agy-') as td:
            ws = Path(td).resolve(); (ws / '.agents/agents').mkdir(parents=True); (ws / '.agents/agents/draw.md').write_text(AGENT)
            paths = []
            for i, b in enumerate(files, 1):
                f = ws / f'ref{i:02d}.jpg'; f.write_bytes(b); paths.append(str(f))
            ask = json.dumps(dict(prompt=prompt, aspect_ratio=ratio, image_paths=paths), ensure_ascii=False)
            try:
                try:
                    r = self.run([self.bin, '--agent', 'draw', '-p', ask, '--output-format', 'stream-json', '--print-timeout', '200s'],
                                 stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=230, cwd=str(ws), env=self._env())
                except (OSError, subprocess.SubprocessError) as e:
                    self._rest(f'Gemini 账号画图没回应（{type(e).__name__}）'); raise AccountOut(self.why)
                cid, err = self._read(r.stdout or '')
                pics = sorted((self.brain / cid).glob('*.jp*g')) + sorted((self.brain / cid).glob('*.png')) if cid else []
                if not pics:
                    err = (err or (r.stderr or '').strip()[-200:] or '没有返回图片')[:200]
                    if re.search(r'safety|policy|blocked|prohibited|invalid arg', err, re.I):
                        raise AccountOut(f'Gemini 账号拒绝了这张图：{err}')   # 只是这一张的问题，不停用账号
                    m = re.search(r'reset after (?:(\d+)h)?(?:(\d+)m)?(?:(\d+)(?:\.\d+)?s)?', err)
                    wait = sum(int(x or 0) * k for x, k in zip(m.groups(), (3600, 60, 1))) if m else 0
                    if wait:
                        back = self.clock() + wait + 60
                        self._rest(f'Gemini 账号这周的画图张数用完了（{time.strftime("%m-%d %H:%M", time.localtime(back))} 恢复）', back)
                    else:
                        self._rest(f'Gemini 账号画图出错：{err}')
                    raise AccountOut(self.why)
                self._same(cid, prompt, paths)
                return pics[-1].read_bytes()
            finally:
                if re.fullmatch(r'[0-9a-f-]{36}', cid):   # 家里的图不留在 agy 的会话目录里
                    shutil.rmtree(self.brain / cid, ignore_errors=True)

    @staticmethod
    def _read(out):
        """→ (会话编号, 出错原因)。"""
        cid = err = ''
        for l in out.splitlines():
            try:
                d = json.loads(l)
            except ValueError:
                continue
            cid = d.get('conversation_id') or (d.get(d.get('event') or '') or {}).get('conversation_id') or cid
            e = ((d.get('step_update') or {}).get('tool_info') or {}).get('error')
            if e:
                err = str(e.get('message') or e)
        return (cid if re.fullmatch(r'[0-9a-f-]{36}', cid) else ''), err

    def _same(self, cid, prompt, paths):
        """中间隔着一个会改写的模型：核对它真正交给画图工具的提示词和参考图，改过就不用这张。"""
        f = self.brain / cid / '.system_generated/logs/transcript_full.jsonl'
        try:
            calls = [c['args'] for l in f.read_text().splitlines() for c in json.loads(l).get('tool_calls') or [] if c.get('name') == 'generate_image']
        except (OSError, ValueError, KeyError):
            calls = []
        if not calls:
            raise AccountOut('Gemini 账号：核对不了交给画图工具的内容')
        a = calls[-1]; words = lambda s: re.findall(r'\w+', s or '')
        if [str(Path(x).resolve()) for x in a.get('ImagePaths') or []] != [str(Path(x).resolve()) for x in paths]:
            raise AccountOut('Gemini 账号漏带或弄乱了参考图')
        if difflib.SequenceMatcher(None, words(prompt), words(a.get('Prompt')), autojunk=False).ratio() < .97:
            raise AccountOut('Gemini 账号改写了提示词')
