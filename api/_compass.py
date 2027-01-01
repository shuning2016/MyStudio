"""调用 Compass 的提交 / 查询逻辑。本机 server.py 与 Vercel 函数共用。
每个函数只做一次网络往返（适配 Vercel 函数的时长限制）；轮询由调用方负责。
接口格式（2026-12-17 实测）：
  seedance  POST /contents/generations/tasks  {model, content:[text, image_url(role)], duration, ratio, resolution, generate_audio}
  kling     POST /contents/generations/tasks  {model, contents:[prompt, first_frame, last_frame], options:{duration}}
  seedance 草稿：480p 时带 draft=true；正式出片 content:[{type:draft_task, draft_task:{id}}] + resolution，其余参数不能再传（2026-12-18 实测）
  enhance   同一个提交地址 {model, video_url, tool_version: standard|professional, scene, resolution}；原片要公网可访问（2026-12-18 实测）
  muse      POST /contents/generations/tasks  {model, prompt, image_url, duration, aspect_ratio}；字段原样转给 fal，写错的字段会被忽略但照样建任务（2026-12-17 实测）
  veo       POST /models/{m}:predictLongRunning（Vertex 格式）；查询 POST /models/{m}:fetchPredictOperation
"""
import base64, io, json, os, re, subprocess, tempfile
import requests

from _core import TOOLS, RATIO_VAL
from _framing import known, window

ENHANCE_MODEL = 'byteplus-video-quality-enhancement'
RUNNING = ('queued', 'running', 'in_progress', 'submitted', 'processing')
DONE = ('succeeded', 'completed', 'completed_billed')


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def image_size(data: bytes):
    try:
        from PIL import Image
        with Image.open(io.BytesIO(data)) as im:
            return im.size
    except Exception:
        pass
    with tempfile.NamedTemporaryFile(suffix='.jpg') as f:   # macOS 后备（本机 Pillow 不可用时）
        f.write(data); f.flush()
        o = subprocess.run(['sips', '-g', 'pixelWidth', '-g', 'pixelHeight', f.name], capture_output=True, text=True).stdout
        w = int(o.split('pixelWidth:')[1].split()[0]); h = int(o.split('pixelHeight:')[1].split()[0])
        return w, h


def crop_to(data: bytes, ratio: float, photo=None) -> bytes:
    """裁切到目标宽高比，输出 JPEG。photo（看图结果，带人头位置）：裁的时候避开人；没有就居中裁。"""
    w, h = image_size(data)
    if abs(w / h / ratio - 1) < 0.01:
        return data
    nw, nh = (int(h * ratio), h) if w / h > ratio else (w, int(w / ratio))
    l, t = (w - nw) // 2, (h - nh) // 2
    if known(photo):
        b = window(dict(photo, w=w, h=h), ratio); l, t = min(w - nw, round(b[0] * w)), min(h - nh, round(b[1] * h))
    try:
        from PIL import Image
        with Image.open(io.BytesIO(data)) as im:
            out = io.BytesIO(); im.convert('RGB').crop((l, t, l + nw, t + nh)).save(out, 'JPEG', quality=92)
            return out.getvalue()
    except ImportError:
        from pipeline import ffmpeg_bin   # 只有 Mac 会走到这里（Pillow 装的是 x86 版）；sips 只会居中裁，所以用 ffmpeg
        with tempfile.TemporaryDirectory() as d:
            src, dst = os.path.join(d, 'a.jpg'), os.path.join(d, 'b.jpg')
            with open(src, 'wb') as f:
                f.write(data)
            subprocess.run([ffmpeg_bin(), '-v', 'error', '-y', '-i', src, '-vf', f'crop={nw}:{nh}:{l}:{t}:exact=1', '-q:v', '2', dst], check=True, capture_output=True, timeout=60)
            with open(dst, 'rb') as f:
                return f.read()


def is_draft(task):
    """Seedance 480p 一律按草稿提交；记在分段上，14 天内可以用它正式出高清。"""
    return task['tool'] == 'seedance' and task.get('resolution') == '480p' and not task.get('ref_video') and not task.get('draft_id')


def submit(base, token, task, prompt, ratio_req, images):
    """提交一个任务。返回 (task_id 或 None, 错误说明 或 None, 实际比例)。images 为 JPEG 字节列表（已按顺序）。"""
    H = {'Authorization': 'Bearer ' + token}
    t = task['tool']; cap = TOOLS.get(t); ratio = task.get('ratio')
    url = lambda d: 'data:image/jpeg;base64,' + b64(d)
    if t == 'enhance':   # 放大：内容不变，只提高清晰度
        body = dict(model=ENHANCE_MODEL, video_url=task['ref_video'], tool_version=task['tier'], scene='aigc', resolution=task['resolution'])
        r = requests.post(base + '/contents/generations/tasks', headers=H, json=body, timeout=55)
        key = 'id'
    elif t == 'seedance' and task.get('draft_id'):   # 用 480p 草稿出高清：提示词、照片、时长、比例、种子都沿用草稿，再传会报错
        body = dict(model=cap['model'], content=[dict(type='draft_task', draft_task={'id': task['draft_id']})], resolution=task['resolution'])
        r = requests.post(base + '/contents/generations/tasks', headers=H, json=body, timeout=55)
        key = 'id'
    elif t == 'seedance' and task.get('ref_video'):   # 只改原片里的几秒（编辑）：输出和原片一样长
        content = [dict(type='text', text=prompt), dict(type='video_url', video_url={'url': task['ref_video']}, role='reference_video')]
        body = dict(model=cap['model'], content=content, duration=-1, resolution=task['resolution'], ratio='adaptive', generate_audio=False)
        r = requests.post(base + '/contents/generations/tasks', headers=H, json=body, timeout=55)
        key = 'id'
    elif t == 'seedance':
        content = [dict(type='text', text=prompt)]
        if 0 < len(images) <= 2:   # 用首（尾）帧时 Seedance 只收 ratio=adaptive（画幅跟首帧走），要别的比例就先把照片裁好
            v = RATIO_VAL.get(ratio_req) or RATIO_VAL.get(ratio)
            if v:
                images = [crop_to(d, v) for d in images]
            ratio = 'adaptive'
        if len(images) == 1:
            content.append(dict(type='image_url', image_url={'url': url(images[0])}, role='first_frame'))
        elif len(images) == 2:
            content += [dict(type='image_url', image_url={'url': url(images[0])}, role='first_frame'),
                        dict(type='image_url', image_url={'url': url(images[1])}, role='last_frame')]
        elif images:
            content += [dict(type='image_url', image_url={'url': url(d)}, role='reference_image') for d in images[:9]]
        body = dict(model=cap['model'], content=content, duration=task['duration'], resolution=task['resolution'],
                    ratio=ratio, generate_audio=bool(task.get('audio', True)))
        if is_draft(task):
            body['draft'] = True   # 和普通 480p 同价，但之后能用它正式出 1080p / 4K
        r = requests.post(base + '/contents/generations/tasks', headers=H, json=body, timeout=55)
        key = 'id'
    elif t == 'kling':
        if not images:
            return None, '可灵需要至少 1 张照片', ratio
        v = RATIO_VAL.get(ratio_req)
        if v:
            images = [crop_to(d, v) for d in images]
        contents = [dict(type='prompt', text=prompt), dict(type='first_frame', url=url(images[0]))]
        if len(images) >= 2:
            contents.append(dict(type='last_frame', url=url(images[-1])))
        body = dict(model=cap['model'], contents=contents, options={'duration': task['duration']})
        r = requests.post(base + '/contents/generations/tasks', headers=H, json=body, timeout=55)
        key = 'id'
    elif t == 'muse':   # 只收首帧；没有照片用同一家的文生视频。比例写明并先裁好，免得它自己裁掉人
        ratios = {k: v for k, v in RATIO_VAL.items() if v}
        ratio = ratio_req if ratio_req in ratios else ratio if ratio in ratios else None
        if not ratio:
            w, h = image_size(images[0]) if images else (16, 9)
            ratio = min(ratios, key=lambda k: abs(ratios[k] - w / h))
        body = dict(model=cap['model'] if images else cap['text_model'], prompt=prompt, duration=int(task['duration']), aspect_ratio=ratio)
        if images:
            body['image_url'] = url(crop_to(images[0], ratios[ratio]))
        r = requests.post(base + '/contents/generations/tasks', headers=H, json=body, timeout=55)
        key = 'id'
    elif t == 'veo':
        inst = {'prompt': prompt}
        if ratio == 'auto':
            if images:
                w, h = image_size(images[0]); ratio = '9:16' if h > w else '16:9'
            else:
                ratio = '16:9'
        if images:
            v = 16 / 9 if ratio == '16:9' else 9 / 16
            cimgs = [crop_to(d, v) for d in images]
            inst['image'] = {'bytesBase64Encoded': b64(cimgs[0]), 'mimeType': 'image/jpeg'}
            if len(cimgs) >= 2:
                inst['lastFrame'] = {'bytesBase64Encoded': b64(cimgs[-1]), 'mimeType': 'image/jpeg'}
        body = {'instances': [inst], 'parameters': {'durationSeconds': task['duration'], 'resolution': task['resolution'],
                                                    'aspectRatio': ratio, 'generateAudio': bool(task.get('audio', True)), 'sampleCount': 1,
                                                    'personGeneration': 'allow_all'}}
        r = requests.post(f'{base}/models/{cap["model"]}:predictLongRunning', headers=H, json=body, timeout=55)
        key = 'name'
    else:
        return None, '不支持的工具', ratio
    try:
        d = r.json()
    except ValueError:
        d = {}
    tid = d.get(key)
    if r.status_code != 200 or not tid:
        return None, friendly_reject(t, r.status_code, r.text), ratio
    return tid, None, ratio


def balance_msg(text):
    """402 是 Compass 对“这把密钥所属团队”的余额检查，不是 token 上限。带上团队和项目，方便核对是不是用错了项目。"""
    team = re.search(r'Team:\s*([^,"]+)', text or ''); proj = re.search(r'ProjectId:\s*(\w+)', text or '')
    who = '，'.join(x for x in (f'团队 {team.group(1).strip()}' if team else '', f'项目 {proj.group(1)[:8]}…' if proj else '') if x)
    return f'Compass 拒绝了请求：余额不足（HTTP 402{"，" + who if who else ""}）。这是团队余额的限制，不是 token 上限；这次没有扣费'


def _ok_json(r):
    """查询接口本身报错（402/5xx/限流）不等于视频失败：抛异常，让上层稍后再查，付过费的视频不能误判。"""
    if r.status_code != 200:
        raise RuntimeError(f'查询接口 HTTP {r.status_code}: {r.text[:120]}')
    return r.json()


def friendly_reject(tool, status, text):
    """把厂商的拒绝原因翻成中文；认不出的保留原文前 300 字。"""
    if status == 402 or 'balance not enough' in text:
        return balance_msg(text)
    if 'SensitiveContent' in text or 'PrivacyInformation' in text:
        idx = sorted({int(n) for n in re.findall(r"content\[(\d+)\]", text)})
        # content[0] 是文字，content[1] 起才是照片；Seedance 的下标从照片 1 开始对应
        which = '、'.join(f'第 {i} 张' for i in idx if i >= 1) if tool == 'seedance' else ''
        who = {'seedance': 'Seedance', 'kling': '可灵', 'veo': 'Veo', 'muse': 'Muse', 'enhance': '画质增强'}.get(tool, tool)
        return (f'{who} 认为{which or "某张"}照片里有真人，按隐私规则拒绝了（没有扣费）。'
                f'有人物的照片请改用可灵或 Veo，或换成没有清晰人脸的照片。')
    if 'provider is not enabled' in text:   # 2027-01-01：Compass 项目关掉了 fal 通道，Muse Video 2 走的就是它
        if tool == 'muse':
            return ('Compass 这边关掉了 Muse Video 2 的通道（fal 没对这个项目开通），不是提示词或照片的问题，也没有扣费。'
                    '请改用「Muse 我的账号」（用自己账号的每周额度），或换 Seedance / 可灵；要恢复得请 Compass 管理员给项目开通 fal。')
        return f'Compass 这边没给项目开通这个工具的通道，不是提示词或照片的问题，也没有扣费；请换别的工具。（原文：{text[:160]}）'
    return f'提交被拒（HTTP {status}）：{text[:300]}'


def is_internal(url):
    """Compass 转存在公司内网存储的链接：手机在外网打不开，需要 Mac 转存。
    内网域名后缀在本机 .env.local 的 INTERNAL_HOST_SUFFIXES 里配置（逗号分隔），不写进公开仓库。"""
    from urllib.parse import urlparse
    host = (urlparse(url or '').hostname or '').lower()
    sufs = [x.strip().lower() for x in os.environ.get('INTERNAL_HOST_SUFFIXES', '').split(',') if x.strip()]
    return bool(host) and any(host == s or host.endswith('.' + s) or host.endswith(s) for s in sufs)


def check(base, token, tool, task_id):
    """查一次状态。返回 dict(status=running|done|failed, video_url, usd, error)。"""
    H = {'Authorization': 'Bearer ' + token}
    model = ENHANCE_MODEL if tool == 'enhance' else TOOLS[tool]['model']
    if tool == 'veo':
        d = _ok_json(requests.post(f'{base}/models/{model}:fetchPredictOperation', headers=H, json={'operationName': task_id}, timeout=55))
        if not d.get('done'):
            return {'status': 'running'}
        vids = (d.get('response') or {}).get('videos') or []
        if not vids:
            return {'status': 'failed', 'usd': d.get('priceCostUsd'),
                    'error': json.dumps(d.get('error') or d.get('response') or d, ensure_ascii=False)[:300]}
        v = vids[0]
        u = v.get('gcsUri') or v.get('uri')
        if not u:
            return {'status': 'failed', 'usd': d.get('priceCostUsd'), 'error': '结果没有下载地址（只返回了视频数据）', 'inline': bool(v.get('bytesBase64Encoded'))}
        return {'status': 'done', 'video_url': u, 'usd': d.get('priceCostUsd'), 'internal': is_internal(u)}
    d = _ok_json(requests.get(f'{base}/contents/generations/tasks/{task_id}?model={model}', headers=H, timeout=55))
    st = d.get('status')
    if st in RUNNING:
        return {'status': 'running'}
    raw = d.get('raw_response') or {}
    outs = [o for x in (raw.get('data') if isinstance(raw.get('data'), list) else []) for o in x.get('outputs', [])]
    # 优先用厂商原始链接（公网可访问）；Compass 转存到公司内网存储的链接只有公司网络能打开
    u = ((raw.get('result') or {}).get('upload_url') or (raw.get('result') or {}).get('video_url') or (raw.get('content') or {}).get('video_url') or (raw.get('video') or {}).get('url')
         or (outs[0]['url'] if outs else None) or (d.get('content') or {}).get('video_url'))
    if st in DONE and u:
        return {'status': 'done', 'video_url': u, 'usd': d.get('price_cost'), 'internal': is_internal(u)}
    if st not in DONE and not re.search('fail|cancel|expire|reject|error', str(st or ''), re.I):
        raise RuntimeError(f'查询返回了不认识的状态：{st}')
    return {'status': 'failed', 'usd': d.get('price_cost'),
            'error': json.dumps(d.get('error') or raw.get('error') or d, ensure_ascii=False)[:300]}
