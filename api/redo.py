"""POST /api/redo {id, n, seg, op: quote|redo|pick, mode, note, start, end, take} — 单段重做与版本挑选。"""
import os, sys
from http.server import BaseHTTPRequestHandler
sys.path.insert(0, os.path.dirname(__file__))
from _http import send, body  # noqa: E402
from _auth import allowed, configured, MAX_JOB_USD  # noqa: E402


class handler(BaseHTTPRequestHandler):
    def do_POST(self):
        if not configured():
            return send(self, 403, {'error': '云端还没配置队列'})
        if not allowed(self):
            return send(self, 401, {'error': '家庭口令不对'})
        import _redo
        from job import read_job
        from _mvqueue import turso_from_env
        try:
            req = body(self, 64 * 1024)
            send(self, 200, _redo.request(turso_from_env(), str(req.get('id') or ''), req, MAX_JOB_USD, read_job))
        except LookupError as e:
            send(self, 404, {'error': str(e)})
        except PermissionError as e:
            send(self, 409, {'error': str(e)})
        except (ValueError, KeyError, TypeError) as e:
            send(self, 400, {'error': str(e)})
