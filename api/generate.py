"""POST /api/generate — 校验口令与预算 → 照片存 Blob → 写进队列（status=queued）。真正提交由 Mac 完成。"""
import base64, json, os, sys, time, uuid
from http.server import BaseHTTPRequestHandler
sys.path.insert(0, os.path.dirname(__file__))
from _core import plan  # noqa: E402
from _http import send, body  # noqa: E402
from _auth import allowed, configured, MAX_JOB_USD  # noqa: E402

LIMIT = int(4.4 * 1024 * 1024)   # Vercel 请求体上限约 4.5MB


def enqueue(req, db, blob):
    """校验并入队，返回任务字典。本机测试直接调用这个函数。"""
    prompt = (req.get('prompt') or '').strip()
    if not prompt:
        raise ValueError('请先写提示词')
    if not req.get('tools'):
        raise ValueError('至少选择 1 个 AI 工具')
    images = req.get('images') or []
    for u in images:
        if not (isinstance(u, str) and u.startswith('data:image/') and ',' in u):
            raise ValueError('照片格式不对')
        base64.b64decode(u.split(',', 1)[1], validate=True)
    req['count'] = max(1, min(4, int(req.get('count', 1))))
    p = plan(req)
    total = round(sum(x['usd'] for x in p), 2)
    if total > MAX_JOB_USD:
        raise ValueError(f'预估 ${total} 超过单次上限 ${MAX_JOB_USD}，请降低清晰度、时长或数量')
    if 'kling' in req['tools'] and not images:
        raise ValueError('可灵需要至少 1 张照片')
    jid = time.strftime('%Y%m%d-%H%M%S-') + uuid.uuid4().hex[:6]
    params = {k: req[k] for k in ('resolution', 'duration', 'ratio', 'count', 'tools')} | {'est_usd': total, 'n_images': len(images)}
    tasks = [dict(tool=x['tool'], name=x['name'], n=n, resolution=x['resolution'], duration=x['duration'], ratio=x['ratio'],
                  notes=x['notes'], usd_est=x['usd_each'], status='queued') for x in p for n in range(1, x['count'] + 1)]
    # 照片只给 Mac 用：随机文件名、1 天自动过期，Mac 取走后立即删除
    url = blob.put(f'myvideo/req/{jid}.json', json.dumps({'images': images}).encode(), 'application/json', ttl_days=1)
    now = time.time()
    db.q('INSERT INTO MyVideoJob (id, created, updated, status, prompt, params, tasks, request_url) VALUES (?,?,?,?,?,?,?,?)',
         [jid, now, now, 'queued', prompt, json.dumps(params, ensure_ascii=False), json.dumps(tasks, ensure_ascii=False), url])
    return {'id': jid, 'created': now, 'status': 'queued', 'prompt': prompt, 'params': params, 'tasks': tasks}


class handler(BaseHTTPRequestHandler):
    def do_POST(self):
        if not configured():
            return send(self, 403, {'error': '云端还没配置队列，暂时不能生成'})
        if not allowed(self):
            return send(self, 401, {'error': '家庭口令不对'})
        try:
            req = body(self, LIMIT)
        except ValueError:
            return send(self, 413, {'error': '照片总大小超过 4MB，请减少张数'})
        from _mvqueue import turso_from_env, Blob
        try:
            job = enqueue(req, turso_from_env(), Blob(os.environ['BLOB_READ_WRITE_TOKEN']))
        except (ValueError, KeyError, TypeError) as e:
            return send(self, 400, {'error': str(e)})
        send(self, 200, job)
