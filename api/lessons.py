"""GET /api/lessons — 经验库清单（专业版看）；POST {op: toggle, tool, type, off, mode?} — 停用 / 恢复一条经验。"""
import os, sys
from http.server import BaseHTTPRequestHandler
sys.path.insert(0, os.path.dirname(__file__))
from _http import send, body  # noqa: E402
from _auth import require  # noqa: E402
import _lessons  # noqa: E402


def handle(db, req=None):
    if req is None:
        return {'items': _lessons.view(db), 'min': _lessons.MIN_SHOW}
    if req.get('op') != 'toggle':
        raise ValueError('不支持的操作')
    return {'items': _lessons.toggle(db, str(req.get('tool') or ''), str(req.get('type') or ''), bool(req.get('off')), str(req.get('mode') or 'photo')), 'min': _lessons.MIN_SHOW}


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if require(self, send):
            from _mvqueue import turso_from_env
            send(self, 200, handle(turso_from_env()))

    def do_POST(self):
        if not require(self, send):
            return
        from _mvqueue import turso_from_env
        try:
            send(self, 200, handle(turso_from_env(), body(self, 4096)))
        except LookupError as e:
            send(self, 404, {'error': str(e)})
        except (ValueError, KeyError, TypeError) as e:
            send(self, 400, {'error': str(e)})
