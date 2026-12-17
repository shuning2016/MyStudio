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

def _relay_env():
    """方案 B2 取件员要的配置：Blob 凭据在 .env.local；Turso 只从 Fuofuo 的配置文件取这两项。"""
    env = {k: _ENV[k] for k in ('BLOB_READ_WRITE_TOKEN',) if _ENV.get(k)}
    f = _ENV.get('FUOFUO_ENV_FILE')
    if f and Path(f).exists():
        for l in Path(f).read_text().splitlines():
            if l.startswith(('TURSO_DATABASE_URL=', 'TURSO_AUTH_TOKEN=')):
                k, v = l.split('=', 1); env[k] = v.strip().strip('"\'')
    return env


RELAY_ENV = _relay_env()
if _ENV.get('INTERNAL_HOST_SUFFIXES'):
    os.environ.setdefault('INTERNAL_HOST_SUFFIXES', _ENV['INTERNAL_HOST_SUFFIXES'])
MEDIA = Path(os.environ.get('MEDIA_DIR') or _ENV.get('MEDIA_DIR') or ROOT / 'media').resolve()   # 本机历史视频（不进仓库）
TOKEN = _ENV.get('COMPASS_AUTH_TOKEN', '')
BASE = _ENV.get('COMPASS_BASE_URL', '').rstrip('/')
H = {'Authorization': 'Bearer ' + TOKEN}
MAX_JOB_USD = float(os.environ.get('MAX_JOB_USD', '30'))   # 单次生成预估上限，超过拒绝
LOCK = threading.Lock()
SEEN_REQ = set()


from _compass import submit as compass_submit, check as compass_check  # noqa: E402  与 Vercel 共用


def decode_data_url(u):
    return base64.b64decode(u.split(',', 1)[1])


def save_job(job):
    with LOCK:
        (JOBS / f'{job["id"]}.json').write_text(json.dumps(job, ensure_ascii=False, indent=1))


def run_task(job, task, imgs):
    try:
        if not task.get('task_id'):
            task['status'] = 'submitting'; save_job(job)
            data = [Path(p).read_bytes() for p in imgs]
            tid, err, ratio = compass_submit(BASE, TOKEN, task, job['prompt'], job['ratio'], data)
            task['ratio'] = ratio
            if not tid:
                task['status'] = 'failed'; task['error'] = err; save_job(job); return
            task['task_id'] = tid; task['status'] = 'running'; task['submitted_at'] = time.time(); save_job(job)
        poll(job, task)
    except Exception as e:   # 不自动重提：任务 id 若已落盘，重启服务会继续轮询
        task['status'] = 'error' if not task.get('task_id') else 'running'
        task['error'] = f'{type(e).__name__}: {e}'[:300]; save_job(job)


def poll(job, task):
    out = OUTS / f'{job["id"]}_{task["tool"]}_{task["n"]}.mp4'
    errors = 0
    for _ in range(240):   # 最长约 1 小时
        try:
            r = compass_check(BASE, TOKEN, task['tool'], task['task_id'])
        except (requests.RequestException, ValueError, KeyError) as e:   # 临时错误：稍后再查，不重新提交
            errors += 1; task['error'] = f'查询暂时出错，稍后重试：{type(e).__name__}'; save_job(job)
            if errors > 20:
                break
            time.sleep(30); continue
        if r['status'] == 'running':
            time.sleep(15); continue
        task['usd_actual'] = r.get('usd')
        if r['status'] == 'failed':
            task['status'] = 'failed'; task['error'] = r.get('error'); save_job(job); return
        out.write_bytes(requests.get(r['video_url'], timeout=600).content)   # 本机版下载存档，链接过期也不怕
        task.pop('error', None); task['status'] = 'done'; task['video'] = f'/outputs/{out.name}'; task['finished_at'] = time.time()
        save_job(job); return
    task['status'] = 'unknown' if errors > 20 else 'timeout'; save_job(job)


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
    if os.environ.get('MYVIDEO_WORKER', '1') != '0':
        import worker
        w = worker.from_env(RELAY_ENV, BASE, TOKEN, OUTS, log=lambda *a: print(time.strftime('%H:%M:%S'), '[取件员]', *a, flush=True))
        if w:
            threading.Thread(target=w.loop, daemon=True).start()
            print('取件员已启动：手机在 myvideo.fuofuo.com 提交的任务会由这台 Mac 处理', flush=True)
        else:
            print('取件员未启动：缺少 Turso / Blob 配置', flush=True)
    srv = http.server.ThreadingHTTPServer(('127.0.0.1', port), Handler)
    print(f'MyAIS Studio: http://127.0.0.1:{port}/  （单次上限 ${MAX_JOB_USD}；Compass {"已配置" if TOKEN and BASE else "未配置，只能预览"}）', flush=True)
    srv.serve_forever()
