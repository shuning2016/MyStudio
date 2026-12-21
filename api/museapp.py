"""/api/museapp — 给 Shuning 自己的 Muse 账号来取视频任务（见 _museapp.py）。
GET ?op=next 取一条活；GET ?op=job&id= 再看一次手上这条；POST {op: progress|done|fail, id} 报进度/交回；
POST ?op=part&id=&n= （octet-stream）分块上传；GET ?op=openapi 接口说明（建连接器用，不含密钥）。
不用 fuofuo 登录，用 Bearer 密钥（R2 密钥派生，只能动 MyVideoMuse 这一张表）。"""
import os, sys
from http.server import BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
sys.path.insert(0, os.path.dirname(__file__))
from _http import send, body  # noqa: E402
import _museapp as M  # noqa: E402


class handler(BaseHTTPRequestHandler):
    def _ok(self):
        if M.token_ok(self.headers.get('Authorization', ''), os.environ.get('R2_SECRET_ACCESS_KEY', '')):
            return True
        send(self, 401, {'error': 'missing or wrong bearer token'}); return False

    def do_GET(self):
        q = parse_qs(urlparse(self.path).query)
        op = q.get('op', ['next'])[0]
        if op == 'openapi':
            return send(self, 200, M.openapi('https://' + (self.headers.get('Host') or 'myvideo.fuofuo.com')))
        if not self._ok():
            return
        from _mvqueue import turso_from_env, store_from_env
        try:
            if op == 'next':
                return send(self, 200, M.next_job(turso_from_env(), store_from_env()))
            if op == 'job':
                return send(self, 200, M.get_job(turso_from_env(), store_from_env(), q.get('id', [''])[0]))
            if op == 'status':
                return send(self, 200, M.queue_view(turso_from_env()))
            send(self, 400, {'error': 'op must be next, job, status or openapi'})
        except LookupError as e:
            send(self, 404, {'error': str(e)})
        except (ValueError, TypeError) as e:
            send(self, 400, {'error': str(e)})
        except Exception as e:
            send(self, 503, {'error': f'queue unavailable: {type(e).__name__}'})

    def do_POST(self):
        if not self._ok():
            return
        from _mvqueue import turso_from_env, store_from_env
        try:
            if self.headers.get('Content-Type', '').startswith('application/octet-stream'):   # 分块交回成片
                q = parse_qs(urlparse(self.path).query); n = int(self.headers.get('Content-Length') or 0)
                if n > M.PART_MAX:
                    return send(self, 413, {'error': 'each piece must be at most 3 MB'})
                return send(self, 200, M.put_part(turso_from_env(), store_from_env(), q.get('id', [''])[0], q.get('n', [''])[0], self.rfile.read(n)))
            send(self, 200, M.handle_post(turso_from_env(), store_from_env(), body(self, 64 * 1024)))
        except LookupError as e:
            send(self, 404, {'error': str(e)})
        except (ValueError, TypeError) as e:
            send(self, 400, {'error': str(e)})
