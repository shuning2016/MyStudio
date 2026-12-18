"""看图 + 分镜 + 配乐（只在 Mac 上运行：Compass 网关不接受公网请求）。

流程（专业版的结论搬到简单版）：
1. 看图：每张照片一句描述、有没有人物、横竖；全片统一的画面风格；配乐的情绪。
2. 选工具：有人物 → 可灵；风景空镜 → Veo（_core.recommend_tool）。
3. 写分镜：按选定工具的分段，每段一句“这一段演什么”，用户可在手机上改。
4. 成片后配乐：视频一律无声生成，最后整条配一首音乐（分段视频各自的原生声音在接缝处会跳）。

规则：只用每家最好的模型；AI 不编造照片和用户描述里没有的家庭经历。
"""
import base64, io, json, re
import requests

from _compass import balance_msg
from _core import TOOLS, segments, seg_keys, recommend_tool, strip_duration_words

CHAT_MODEL = 'claude-fable-5-2'          # 看图和写中文分镜（Anthropic 最好的）
MUSIC_MODELS = ('lyria-3-pro-preview', 'lyria-002')   # 先用 Lyria 3 Pro；不可用时退到 Lyria 2（30 秒一段，循环）


class PlanError(Exception):
    pass


def friendly_http(status, text):
    if status == 402 or '40200' in text or 'balance not enough' in text:
        return balance_msg(text)
    if status in (401, 403):
        return f'Compass 拒绝访问（HTTP {status}）：请确认 Mac 连着公司网络、密钥有效'
    return f'Compass 出错（HTTP {status}）：{text[:200]}'


def _shrink(data, edge=1024):
    """发给看图模型的照片缩到最长边 1024，省 token；失败就原样发送。"""
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(data)); im = im.convert('RGB')
        k = edge / max(im.size)
        if k < 1:
            im = im.resize((round(im.width * k), round(im.height * k)))
        buf = io.BytesIO(); im.save(buf, 'JPEG', quality=85)
        return buf.getvalue()
    except Exception:
        return data


def _size(data):
    try:
        from PIL import Image
        return Image.open(io.BytesIO(data)).size
    except Exception:
        return None


def parse_json(text):
    """从模型回复里取出第一个 JSON 对象（容忍 ```json 包裹和前后说明文字）。"""
    m = re.search(r'\{.*\}', text or '', re.S)
    if not m:
        raise PlanError('AI 返回的分镜格式不对，请重试')
    try:
        return json.loads(m.group(0))
    except ValueError:
        raise PlanError('AI 返回的分镜格式不对，请重试')


class Planner:
    def __init__(self, base, token, post=requests.post, log=print):
        self.base, self.token, self.post, self.log = base, token, post, log

    def chat(self, content, max_tokens=2500):
        try:
            r = self.post(self.base + '/chat/completions', headers={'Authorization': 'Bearer ' + self.token}, timeout=180,
                          json=dict(model=CHAT_MODEL, max_tokens=max_tokens, messages=[{'role': 'user', 'content': content}]))
        except requests.RequestException as e:
            raise PlanError(f'连不上 Compass：{type(e).__name__}')
        if r.status_code != 200:
            raise PlanError(friendly_http(r.status_code, r.text))
        try:
            return r.json()['choices'][0]['message']['content']
        except (ValueError, KeyError, IndexError, TypeError):
            raise PlanError('Compass 返回格式不对')

    # ---- 1 看图 ----
    def analyze(self, idea, images):
        n = len(images)
        sizes = [_size(b) for b in images]
        ask = f'''你是家庭短视频的导演助理。用户想做一条视频，想法是：
「{idea}」
下面按顺序给你 {n} 张照片（图片1…图片{n}）。{"没有照片，只按文字想法。" if not n else ""}
请只输出一个 JSON 对象，不要其他文字：
{{
  "photos": [{{"i": 1, "caption": "一句中文，客观描述画面里有什么", "people": true, "people_count": 2, "clear_faces": true}}],
  "title": "不超过 12 个字的标题",
  "style": "全片统一的画面风格一句话（画风、光线、色调、镜头运动），尊重用户想法里的风格要求，不写时长",
  "music_zh": "配乐一句中文（情绪、乐器、速度），纯音乐不要人声",
  "music": "同一配乐的英文描述，给音乐模型用，纯音乐 instrumental"
}}
要求：people 指画面里有没有真人（含背影）；画像、佛像、雕塑、卡通不算真人。photos 数组必须正好 {n} 项。
不要编造照片和用户想法里没有的人物或经历。'''
        content = [{'type': 'text', 'text': ask}]
        for b in images:
            content.append({'type': 'image_url', 'image_url': {'url': 'data:image/jpeg;base64,' + base64.b64encode(_shrink(b)).decode()}})
        d = parse_json(self.chat(content))
        photos = d.get('photos') or []
        if len(photos) != n:
            raise PlanError(f'AI 只看懂了 {len(photos)}/{n} 张照片，请重试')
        for i, ph in enumerate(photos):
            ph['i'] = i + 1
            ph['people'] = bool(ph.get('people'))
            if sizes[i]:
                w, h = sizes[i]; ph['orientation'] = '竖' if h > w * 1.05 else '横' if w > h * 1.05 else '方'
        return dict(photos=photos, title=str(d.get('title') or '')[:30], style=str(d.get('style') or '')[:300],
                    music_zh=str(d.get('music_zh') or '')[:200], music=str(d.get('music') or '')[:400])

    # ---- 3 写分镜 ----
    def write_beats(self, idea, info, keys_plan):
        """keys_plan: [(key, 说明)]。返回 {key: 一句分镜}。"""
        caps = '\n'.join(f'图片{p["i"]}：{p.get("caption", "")}' for p in info['photos']) or '（没有照片）'
        lines = '\n'.join(f'- {k}：{desc}' for k, desc in keys_plan)
        ask = f'''你是家庭短视频的导演。用户的想法：
「{idea}」
照片内容：
{caps}
全片风格：{info.get("style", "")}

视频按下面的段落依次生成再拼接，每段的首尾画面已经由照片锁定。请为每段写一句分镜：这一段画面里发生什么动作、镜头怎么动，
要把用户想法里的情节按顺序分配到对应段落，前后衔接自然。只写画面，不写秒数，不加人、不编造经历，每句 20–60 字。
段落：
{lines}
只输出 JSON：{{"beats": {{"段落键": "分镜文字"}}}}，键必须和上面完全一致。'''
        d = parse_json(self.chat([{'type': 'text', 'text': ask}], max_tokens=2000))
        beats = {k: str(v).strip()[:300] for k, v in (d.get('beats') or {}).items() if str(v).strip()}
        missing = [k for k, _ in keys_plan if k not in beats]
        if missing:
            raise PlanError(f'AI 漏写了 {len(missing)} 段分镜，请重试')
        return beats

    def storyboard(self, idea, images, duration, tools=None):
        """返回给手机展示和确认的分镜（不花视频的钱）。tools 为空 = 自动推荐。"""
        idea = (idea or '').strip()
        info = self.analyze(strip_duration_words(idea) or idea, images)
        rec, reason = recommend_tool(info['photos'])
        chosen = [t for t in (tools or []) if t in TOOLS] or [rec]
        n = len(images)
        main = chosen[0] if rec not in chosen else rec
        segs = segments(main, n, duration)
        # 分镜键取所有选中工具的并集（不同工具续接段数不同）
        keys, desc = [], {}
        for t in [main] + [x for x in chosen if x != main]:
            ss = segments(t, n, duration)
            for s, k in zip(ss, seg_keys(ss)):
                if k in desc:
                    continue
                if s['first'] == 'prev':
                    desc[k] = '紧接上一段的最后一个画面，继续往下演'
                elif s['first'] is None:
                    desc[k] = '开场（没有照片，纯文字生成）'
                elif s['last'] is None:
                    desc[k] = f'从图片{s["first"] + 1}的画面开始'
                else:
                    desc[k] = f'从图片{s["first"] + 1}的画面过渡到图片{s["last"] + 1}的画面'
                keys.append(k)
        beats = self.write_beats(idea, info, [(k, desc[k]) for k in keys])
        return dict(info, tool=rec, reason=reason, tools=chosen, beats=beats, keys=keys, key_desc=desc,
                    segs=[dict(s, key=k) for s, k in zip(segs, seg_keys(segs))], model=CHAT_MODEL)

    # ---- 4 配乐 ----
    def music(self, prompt, seconds):
        """返回 (音频字节, 扩展名)。依次尝试 Lyria 3 Pro、Lyria 2；都失败抛 PlanError。"""
        text = f'{prompt}. Instrumental only, no vocals. About {int(seconds)} seconds long, with a gentle natural ending.'
        errs = []
        for m in MUSIC_MODELS:
            if m == 'lyria-002':
                body = {'instances': [{'prompt': text}], 'parameters': {'sample_count': 1}}
                url = f'{self.base}/models/{m}:predict'
            else:
                body = {'contents': [{'role': 'user', 'parts': [{'text': text}]}]}
                url = f'{self.base}/models/{m}:generateContent'
            try:
                r = self.post(url, headers={'Authorization': 'Bearer ' + self.token}, json=body, timeout=300)
            except requests.RequestException as e:
                errs.append(f'{m}: {type(e).__name__}'); continue
            if r.status_code == 402:
                raise PlanError(friendly_http(402, r.text))
            if r.status_code != 200:
                errs.append(f'{m}: HTTP {r.status_code}'); continue
            try:
                found = find_audio(r.json())
            except ValueError:
                found = None
            if found:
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
