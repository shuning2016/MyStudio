"""用 Shuning 自己的 Google AI 订阅画图（2026-12-31）：启动官方命令行 agy（Antigravity CLI）的无人值守模式，和调 Claude 订阅的做法一样。

- 只用官方程序和它自己的登录，不碰令牌。Google 条款不许几个人共用一个账号的额度：只给 Mac 主人自己的任务用，家里其他人的照旧走 Compass。
- 自定义助手只带 generate_image 一个工具、原样转交提示词：每张约 17 秒、3 千多 token（默认助手要 2 万多）。
- 出图固定约 1K（16:9 是 1344×756），做 720p 视频够用。额度按周恢复，每张约占 3%。
- 任何问题（额度用完、没登录、出错、提示词或参考图被改过）都抛 AccountOut，调用的地方转回 Compass。
"""
import base64, difflib, json, os, re, shutil, subprocess, tempfile, threading, time
from datetime import datetime
from pathlib import Path

AGY = os.path.expanduser('~/.local/bin/agy')
BRAIN = Path.home() / '.gemini/antigravity-cli/brain'
MODEL = 'gemini-nano-banana-3（我的账号）'
RATIOS = ('1:1', '2:3', '3:2', '3:4', '4:3', '9:16', '16:9')
MIN_LEFT = 3        # 周额度剩不到 3% 就不再试（一张约占 3%，画到一半没额度更慢）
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


def flatten(parts):
    """Compass 的「文字、图、文字、图」→ 一段提示词 + 按顺序的参考图：agy 的画图工具只收这两样。"""
    head, refs, files, label = [parts[0]['text']], [], [], ''   # 第一段总是整张图的要求，后面每段文字说明紧跟着的那张图
    for x in parts[1:]:
        if 'text' in x:
            if label:
                head.append(label)
            label = x['text']
        else:
            files.append(base64.b64decode(x['inlineData']['data']))
            refs.append(f'Reference image {len(files)}' + (f': {label}' if label else '')); label = ''
    if label:
        head.append(label)
    return '\n\n'.join(head) + ('\n\nREFERENCE IMAGES, in the order they are attached:\n' + '\n'.join(refs) if refs else ''), files


class GeminiAccount:
    def __init__(self, bin=AGY, brain=BRAIN, run=subprocess.run, log=print, clock=time.time):
        self.bin, self.brain, self.run, self.log, self.clock = str(bin), Path(brain), run, log, clock
        self.lock = threading.Lock(); self.slots = threading.Semaphore(2)   # 同时最多画 2 张
        self.until, self.why, self.checked = 0, '', 0

    def _env(self):
        # 有这些变量时程序可能改用按量付费的密钥，或继承别的会话：都去掉
        return {k: v for k, v in os.environ.items() if not re.match(r'(GEMINI|GOOGLE|ANTIGRAVITY|AGY)_', k)}

    def _rest(self, why, until=None):
        with self.lock:
            self.until, self.why = until or self.clock() + REST_S, why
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
        prompt, files = flatten(parts); cid = ''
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
                    if re.search(r'safety|policy|blocked|prohibited', err, re.I):
                        raise AccountOut(f'Gemini 账号拒绝了这张图：{err}')   # 只是这一张的问题，不停用账号
                    self._rest(f'Gemini 账号画图出错：{err}'); raise AccountOut(self.why)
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
