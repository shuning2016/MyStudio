"""POST /api/generate — 校验口令与预算后，并行提交所有任务；只提交、不等待结果。"""
import base64, os, sys
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler
sys.path.insert(0, os.path.dirname(__file__))
from _core import plan  # noqa: E402
from _http import send, body  # noqa: E402
from _auth import allowed, configured, BASE, TOKEN, MAX_JOB_USD  # noqa: E402
from _compass import submit  # noqa: E402

LIMIT = int(4.4 * 1024 * 1024)   # Vercel 请求体上限约 4.5MB


class handler(BaseHTTPRequestHandler):
    def do_POST(self):
        if not configured():
            return send(self, 403, {'error': '云端还没配置 Compass，暂时不能生成'})
        if not allowed(self):
            return send(self, 401, {'error': '访问口令不对'})
        try:
            req = body(self, LIMIT)
        except ValueError:
            return send(self, 413, {'error': '照片总大小超过 4MB，请减少张数'})
        try:
            prompt = (req.get('prompt') or '').strip()
            if not prompt:
                raise ValueError('请先写提示词')
            if not req.get('tools'):
                raise ValueError('至少选择 1 个 AI 工具')
            images = [base64.b64decode(u.split(',', 1)[1]) for u in (req.get('images') or [])]
            p = plan(req)
            total = round(sum(x['usd'] for x in p), 2)
            if total > MAX_JOB_USD:
                raise ValueError(f'预估 ${total} 超过单次上限 ${MAX_JOB_USD}，请降低清晰度、时长或数量')
            if 'kling' in req['tools'] and not images:
                raise ValueError('可灵需要至少 1 张照片')
        except (ValueError, KeyError, TypeError, IndexError) as e:
            return send(self, 400, {'error': str(e)})

        tasks = [dict(tool=x['tool'], name=x['name'], n=n, resolution=x['resolution'], duration=x['duration'],
                      ratio=x['ratio'], notes=x['notes'], usd_est=x['usd_each'])
                 for x in p for n in range(1, x['count'] + 1)]

        def one(t):
            try:
                tid, err, ratio = submit(BASE, TOKEN, t, prompt, req['ratio'], images)
            except Exception as e:   # 网络异常：是否已建任务未知，不重试
                tid, err, ratio = None, f'提交时网络出错，是否已建任务未知：{type(e).__name__}', t['ratio']
            return dict(t, task_id=tid, ratio=ratio, status='running' if tid else 'failed', error=err)

        with ThreadPoolExecutor(max_workers=12) as ex:
            out = list(ex.map(one, tasks))
        send(self, 200, {'est_usd': total, 'tasks': out})
