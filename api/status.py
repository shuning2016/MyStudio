"""POST /api/status — 每个任务查一次状态（手机端每隔几秒调用一次）。"""
import os, sys
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler
sys.path.insert(0, os.path.dirname(__file__))
from _core import TOOLS  # noqa: E402
from _http import send, body  # noqa: E402
from _auth import allowed, BASE, TOKEN  # noqa: E402
from _compass import check  # noqa: E402


class handler(BaseHTTPRequestHandler):
    def do_POST(self):
        if not allowed(self):
            return send(self, 401, {'error': '访问口令不对'})
        try:
            items = [(t['tool'], t['task_id']) for t in body(self)['tasks'] if t.get('tool') in TOOLS and t.get('task_id')][:16]
        except (ValueError, KeyError, TypeError):
            return send(self, 400, {'error': '请求格式错误'})

        def one(it):
            try:
                return dict(check(BASE, TOKEN, *it), task_id=it[1])
            except Exception as e:
                return {'task_id': it[1], 'status': 'running', 'error': f'查询暂时出错：{type(e).__name__}'}

        with ThreadPoolExecutor(max_workers=8) as ex:
            send(self, 200, {'tasks': list(ex.map(one, items))})
