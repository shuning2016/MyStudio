"""MyAIS Studio 本机服务：python3 server.py  →  http://127.0.0.1:8790/
- 只监听 127.0.0.1；Compass 密钥只在本机读取，不下发给浏览器，也不进仓库、不上 Vercel。
- 需要两个环境变量（或写进本机的 .env.local，已 gitignore）：
    COMPASS_BASE_URL   Compass API 地址（含 /v1）
    COMPASS_AUTH_TOKEN Compass 密钥
  也可以用 COMPASS_ENV_FILE 指向一个含 COMPASS_AUTH_TOKEN= 的文件。
- 支持的视频工具：Seedance 2.5 / 可灵 V4 / Veo 3.1。
- 防重复扣费：任务提交前先落盘，拿到 id 立刻落盘；同一 request_id 只受理一次；失败不自动重试。
- 服务重启会接着轮询未完成的任务。
"""
import base64, http.server, json, os, re, subprocess, sys, threading, time, uuid
from pathlib import Path
from urllib.parse import urlparse
import requests
import mimetypes
mimetypes.add_type('application/manifest+json', '.webmanifest')

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / 'api'))
from _core import TOOLS, RATIO_VAL, plan, estimate  # noqa: E402

JOBS = ROOT / 'jobs'
OUTS = ROOT / 'outputs'
JOBS.mkdir(exist_ok=True); OUTS.mkdir(exist_ok=True)


def _load_env():
    env = {}
    def read(f):
        if f and Path(f).exists():
            for l in Path(f).read_text().splitlines():
                if '=' in l and not l.lstrip().startswith('#'):
                    k, v = l.split('=', 1); env.setdefault(k.strip(), v.strip().strip('"\''))
    read(ROOT / '.env.local')
    # .env.local 里可以只写 COMPASS_ENV_FILE 指向已有的密钥文件，避免把密钥再复制一份
    read(os.environ.get('COMPASS_ENV_FILE') or (Path(env['COMPASS_ENV_FILE']).expanduser() if env.get('COMPASS_ENV_FILE') else None))
    env.update({k: v for k, v in os.environ.items() if k.startswith('COMPASS_')})
    return env


_ENV = _load_env()
MEDIA = Path(os.environ.get('MEDIA_DIR') or _ENV.get('MEDIA_DIR') or ROOT / 'media').resolve()   # 本机历史视频（不进仓库）
TOKEN = _ENV.get('COMPASS_AUTH_TOKEN', '')
BASE = _ENV.get('COMPASS_BASE_URL', '').rstrip('/')
H = {'Authorization': 'Bearer ' + TOKEN}
MAX_JOB_USD = float(os.environ.get('MAX_JOB_USD', '30'))   # 单次生成预估上限，超过拒绝
LOCK = threading.Lock()
SEEN_REQ = set()


# ---------------- 图片处理 ----------------
def decode_data_url(u):
    head, b = u.split(',', 1)
    return base64.b64decode(b)


def img_size(path):
    o = subprocess.run(['sips', '-g', 'pixelWidth', '-g', 'pixelHeight', str(path)], capture_output=True, text=True).stdout
    w = int(re.search(r'pixelWidth: (\d+)', o).group(1)); h = int(re.search(r'pixelHeight: (\d+)', o).group(1))
    return w, h


def crop_to(path, ratio_v, out):
    """居中裁切到目标宽高比（sips -c 为居中裁切）。"""
    w, h = img_size(path)
    if abs(w / h - ratio_v) < 0.01:
        return path
    if w / h > ratio_v:
        nw, nh = int(h * ratio_v), h
    else:
        nw, nh = w, int(w / ratio_v)
    subprocess.run(['sips', '-s', 'format', 'jpeg', '-c', str(nh), str(nw), str(path), '--out', str(out)], capture_output=True)
    return out


def b64file(p):
    return base64.b64encode(Path(p).read_bytes()).decode()


# ---------------- 提交 ----------------
def submit(job, task, imgs):
    t = task['tool']; cap = TOOLS[t]; prompt = job['prompt']
    if t == 'seedance':
        content = [dict(type='text', text=prompt)]
        url = lambda p: 'data:image/jpeg;base64,' + b64file(p)
        if len(imgs) == 1:
            content.append(dict(type='image_url', image_url={'url': url(imgs[0])}, role='first_frame'))
        elif len(imgs) == 2:
            content += [dict(type='image_url', image_url={'url': url(imgs[0])}, role='first_frame'),
                        dict(type='image_url', image_url={'url': url(imgs[1])}, role='last_frame')]
        else:
            content += [dict(type='image_url', image_url={'url': url(p)}, role='reference_image') for p in imgs[:9]]
        body = dict(model=cap['model'], content=content, duration=task['duration'], resolution=task['resolution'],
                    ratio=task['ratio'], generate_audio=True)
        r = requests.post(BASE + '/contents/generations/tasks', headers=H, json=body, timeout=180)
        return r, r.json().get('id') if r.headers.get('content-type', '').startswith('application/json') else None
    if t == 'kling':
        v = RATIO_VAL.get(job['ratio'])
        if v:
            imgs = [crop_to(p, v, Path(p).with_name(Path(p).stem + f'_k.jpg')) for p in imgs]
        contents = [dict(type='prompt', text=prompt), dict(type='first_frame', url='data:image/jpeg;base64,' + b64file(imgs[0]))]
        if len(imgs) >= 2:
            contents.append(dict(type='last_frame', url='data:image/jpeg;base64,' + b64file(imgs[-1])))
        body = dict(model=cap['model'], contents=contents, options={'duration': task['duration']})
        r = requests.post(BASE + '/contents/generations/tasks', headers=H, json=body, timeout=180)
        return r, r.json().get('id') if r.headers.get('content-type', '').startswith('application/json') else None
    if t == 'veo':
        inst = {'prompt': prompt}
        ratio = task['ratio']
        if imgs:
            if ratio == 'auto':
                w, h = img_size(imgs[0]); ratio = '9:16' if h > w else '16:9'
            v = 16 / 9 if ratio == '16:9' else 9 / 16
            cimgs = [crop_to(p, v, Path(p).with_name(Path(p).stem + '_v.jpg')) for p in imgs]
            inst['image'] = {'bytesBase64Encoded': b64file(cimgs[0]), 'mimeType': 'image/jpeg'}
            if len(cimgs) >= 2:
                inst['lastFrame'] = {'bytesBase64Encoded': b64file(cimgs[-1]), 'mimeType': 'image/jpeg'}
        elif ratio == 'auto':
            ratio = '16:9'
        task['ratio'] = ratio
        body = {'instances': [inst], 'parameters': {'durationSeconds': task['duration'], 'resolution': task['resolution'],
                                                    'aspectRatio': ratio, 'generateAudio': True, 'sampleCount': 1,
                                                    'personGeneration': 'allow_all'}}
        r = requests.post(f'{BASE}/models/{cap["model"]}:predictLongRunning', headers=H, json=body, timeout=180)
        return r, r.json().get('name') if r.headers.get('content-type', '').startswith('application/json') else None


def save_job(job):
    with LOCK:
        (JOBS / f'{job["id"]}.json').write_text(json.dumps(job, ensure_ascii=False, indent=1))


def run_task(job, task, imgs):
    try:
        if not task.get('task_id'):
            task['status'] = 'submitting'; save_job(job)
            r, tid = submit(job, task, imgs)
            if r.status_code != 200 or not tid:
                task['status'] = 'failed'; task['error'] = f'提交被拒（HTTP {r.status_code}）：{r.text[:300]}'
                save_job(job); return
            task['task_id'] = tid; task['status'] = 'running'; task['submitted_at'] = time.time(); save_job(job)
        poll(job, task)
    except Exception as e:   # 不自动重提：任务 id 若已落盘，重启服务会继续轮询
        task['status'] = 'error' if not task.get('task_id') else 'running'
        task['error'] = f'{type(e).__name__}: {e}'[:300]; save_job(job)


def poll(job, task):
    for attempt in range(20):   # 网络/接口临时错误：等一下再查，不重新提交
        try:
            return _poll(job, task)
        except (requests.RequestException, ValueError, KeyError) as e:
            task['error'] = f'查询暂时出错，稍后重试：{type(e).__name__}'; save_job(job); time.sleep(30)
    task['status'] = 'unknown'; save_job(job)


def _poll(job, task):
    t = task['tool']; model = TOOLS[t]['model']; out = OUTS / f'{job["id"]}_{t}_{task["n"]}.mp4'
    for _ in range(240):   # 最长约 1 小时
        if t == 'veo':
            d = requests.post(f'{BASE}/models/{model}:fetchPredictOperation', headers=H,
                              json={'operationName': task['task_id']}, timeout=300).json()
            if not d.get('done'):
                time.sleep(15); continue
            task['usd_actual'] = d.get('priceCostUsd')
            vids = (d.get('response') or {}).get('videos') or []
            if not vids:
                task['status'] = 'failed'; task['error'] = json.dumps(d.get('error') or d.get('response') or d, ensure_ascii=False)[:300]
                save_job(job); return
            v = vids[0]
            data = base64.b64decode(v['bytesBase64Encoded']) if v.get('bytesBase64Encoded') else requests.get(v.get('gcsUri') or v.get('uri'), timeout=600).content
            out.write_bytes(data)
        else:
            d = requests.get(f'{BASE}/contents/generations/tasks/{task["task_id"]}?model={model}', headers=H, timeout=60).json()
            st = d.get('status')
            if st in ('queued', 'running', 'in_progress', 'submitted', 'processing'):
                time.sleep(15); continue
            task['usd_actual'] = d.get('price_cost')
            raw = d.get('raw_response') or {}
            outs = [o for x in (raw.get('data') if isinstance(raw.get('data'), list) else []) for o in x.get('outputs', [])]
            url = ((d.get('content') or {}).get('video_url') or (raw.get('content') or {}).get('video_url')
                   or (outs[0]['url'] if outs else None))
            if st not in ('succeeded', 'completed', 'completed_billed') or not url:
                task['status'] = 'failed'; task['error'] = json.dumps(d.get('error') or raw.get('error') or d, ensure_ascii=False)[:300]
                save_job(job); return
            out.write_bytes(requests.get(url, timeout=600).content)
        task.pop('error', None); task['status'] = 'done'; task['video'] = f'/outputs/{out.name}'; task['finished_at'] = time.time()
        save_job(job); return
    task['status'] = 'timeout'; save_job(job)


def start_job(req):
    if not req.get('request_id') or req['request_id'] in SEEN_REQ:
        raise ValueError('重复提交已拦截（同一次点击只受理一次）')
    if not req.get('prompt', '').strip():
        raise ValueError('请先写提示词')
    if not req.get('tools'):
        raise ValueError('至少选择 1 个 AI 工具')
    if any(t not in TOOLS for t in req['tools']):
        raise ValueError('不支持的工具')
    req['count'] = max(1, min(4, int(req.get('count', 1))))
    p = plan(req)
    if 'kling' in req['tools'] and not req.get('images'):
        raise ValueError('可灵需要至少 1 张照片')
    total = round(sum(x['usd'] for x in p), 2)
    if total > MAX_JOB_USD:
        raise ValueError(f'预估 ${total} 超过单次上限 ${MAX_JOB_USD}，请降低清晰度、时长或数量')
    SEEN_REQ.add(req['request_id'])
    jid = time.strftime('%Y%m%d-%H%M%S-') + uuid.uuid4().hex[:4]
    jdir = JOBS / jid; jdir.mkdir()
    imgs = []
    for i, u in enumerate(req.get('images') or []):
        f = jdir / f'img{i + 1}.jpg'; f.write_bytes(decode_data_url(u)); imgs.append(str(f))
    job = dict(id=jid, created=time.time(), prompt=req['prompt'], resolution=req['resolution'], duration=req['duration'],
               ratio=req['ratio'], count=req['count'], images=imgs, est_usd=total, tasks=[])
    for x in p:
        for n in range(1, x['count'] + 1):
            job['tasks'].append(dict(tool=x['tool'], name=x['name'], n=n, resolution=x['resolution'], duration=x['duration'],
                                     ratio=x['ratio'], notes=x['notes'], usd_est=x['usd_each'], status='queued'))
    save_job(job)
    for task in job['tasks']:
        threading.Thread(target=run_task, args=(job, task, imgs), daemon=True).start()
    return job


def resume():
    for f in JOBS.glob('*.json'):
        job = json.loads(f.read_text())
        for task in job['tasks']:
            if task.get('task_id') and task['status'] in ('running', 'submitting'):
                threading.Thread(target=run_task, args=(job, task, job['images']), daemon=True).start()
            elif task['status'] == 'submitting' and not task.get('task_id'):
                task['status'] = 'unknown'; task['error'] = '提交中途服务中断，是否已建任务未知：请先到 Compass 任务列表核对，不要直接重提'
                save_job(job)


# ---------------- HTTP ----------------
class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *a, **k):
        super().__init__(*a, directory=str(ROOT), **k)

    def log_message(self, fmt, *a):
        if '/api/' in str(a[0] if a else ''):
            sys.stderr.write('%s %s\n' % (time.strftime('%H:%M:%S'), fmt % a))

    def _json(self, code, obj):
        b = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code); self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(b))); self.end_headers(); self.wfile.write(b)

    def do_GET(self):
        path = urlparse(self.path).path
        if path == '/':
            self.send_response(302); self.send_header('Location', '/simple.html'); self.end_headers(); return
        if path == '/api/tools':
            return self._json(200, {'mode': 'local' if TOKEN and BASE else 'nokey', 'tools': TOOLS})
        if path == '/api/jobs':
            jobs = sorted((json.loads(f.read_text()) for f in JOBS.glob('*.json')), key=lambda j: -j['created'])[:20]
            for j in jobs: j.pop('images', None)
            return self._json(200, jobs)
        m = re.fullmatch(r'/api/jobs/([\w-]+)', path)
        if m:
            f = JOBS / f'{m.group(1)}.json'
            if not f.exists(): return self._json(404, {'error': 'not found'})
            j = json.loads(f.read_text()); j.pop('images', None); return self._json(200, j)
        # 只开放页面、示例图和视频；脚本、任务记录（含照片）、密钥文件一律不对外
        ok = (re.fullmatch(r'/[\w-]+\.html', path) or re.fullmatch(r'/samples/[\w-]+\.svg', path)
              or path in ('/manifest.webmanifest', '/sw.js', '/pwa.js') or re.fullmatch(r'/icons/[\w-]+\.(png|svg)', path)
              or re.fullmatch(r'/(outputs|media)/[\w.-]+\.(mp4|jpg)', path))
        if '..' in path or not ok:
            self.send_error(404); return
        if path.endswith('.mp4'):
            return self._range_file(path)
        return super().do_GET()

    def _range_file(self, path):
        base = MEDIA if path.startswith('/media/') else ROOT
        f = (base / path.split('/', 2)[2]).resolve() if path.startswith('/media/') else (ROOT / path.lstrip('/')).resolve()
        if (base not in f.parents) or not f.exists():
            self.send_error(404); return
        size = f.stat().st_size; rng = self.headers.get('Range')
        start, end = 0, size - 1
        if rng and (m := re.match(r'bytes=(\d*)-(\d*)', rng)):
            if m.group(1): start = int(m.group(1))
            if m.group(2): end = min(int(m.group(2)), size - 1)
            self.send_response(206); self.send_header('Content-Range', f'bytes {start}-{end}/{size}')
        else:
            self.send_response(200)
        self.send_header('Content-Type', 'video/mp4'); self.send_header('Accept-Ranges', 'bytes')
        self.send_header('Content-Length', str(end - start + 1)); self.end_headers()
        with open(f, 'rb') as fh:
            fh.seek(start); left = end - start + 1
            try:
                while left > 0:
                    chunk = fh.read(min(1 << 20, left))
                    if not chunk: break
                    self.wfile.write(chunk); left -= len(chunk)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def do_POST(self):
        path = urlparse(self.path).path
        n = int(self.headers.get('Content-Length', 0))
        if n > 200 * 1024 * 1024:
            return self._json(413, {'error': '上传太大'})
        try:
            req = json.loads(self.rfile.read(n) or b'{}')
        except Exception:
            return self._json(400, {'error': '请求格式错误'})
        try:
            if path == '/api/estimate':
                return self._json(200, estimate(req, MAX_JOB_USD))
            if path == '/api/generate':
                if not (TOKEN and BASE):
                    raise ValueError('本机还没配置 Compass：设置 COMPASS_BASE_URL 和 COMPASS_AUTH_TOKEN 后重启')
                job = start_job(req); job = dict(job); job.pop('images', None); return self._json(200, job)
        except (ValueError, KeyError) as e:
            return self._json(400, {'error': str(e)})
        self._json(404, {'error': 'unknown endpoint'})


if __name__ == '__main__':
    resume()
    port = int(os.environ.get('PORT', '8790'))
    srv = http.server.ThreadingHTTPServer(('127.0.0.1', port), Handler)
    print(f'MyAIS Studio: http://127.0.0.1:{port}/  （单次上限 ${MAX_JOB_USD}；Compass {"已配置" if TOKEN and BASE else "未配置，只能预览"}）', flush=True)
    srv.serve_forever()
