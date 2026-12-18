"""/api/library — 素材库。GET 列表 / 单个；POST JSON 操作；POST application/octet-stream 上传一块（≤4MB）。"""
import os, sys
from http.server import BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
sys.path.insert(0, os.path.dirname(__file__))
import _library as lib  # noqa: E402
from _http import send, body  # noqa: E402
from _auth import allowed, configured  # noqa: E402


class handler(BaseHTTPRequestHandler):
    def _guard(self):
        if not configured():
            send(self, 403, {'error': '云端还没配置素材库'}); return False
        if not allowed(self):
            send(self, 401, {'error': '家庭口令不对'}); return False
        return True

    def _run(self, fn):
        try:
            send(self, 200, fn())
        except LookupError as e:
            send(self, 404, {'error': str(e)})
        except (ValueError, KeyError, TypeError) as e:
            send(self, 400, {'error': str(e)})

    def do_GET(self):
        if not self._guard():
            return
        from _mvqueue import turso_from_env
        self._run(lambda: lib.handle_get(turso_from_env(), parse_qs(urlparse(self.path).query)))

    def do_POST(self):
        if not self._guard():
            return
        from _mvqueue import turso_from_env, Blob
        if self.headers.get('Content-Type', '').startswith('application/octet-stream'):
            n = int(self.headers.get('Content-Length') or 0)
            if n > lib.PART_MAX:
                return send(self, 413, {'error': '单块超过 4MB'})
            data = self.rfile.read(n)
            return self._run(lambda: lib.put_part(Blob(os.environ['BLOB_READ_WRITE_TOKEN']), data))
        from job import read_job
        db = turso_from_env()
        self._run(lambda: lib.handle_post(db, body(self, 1 << 20), find_job=lambda j: read_job(db, j)))
