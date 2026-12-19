"""/api/anime — 动画故事。GET ?style=C 看素材库里有哪些角色；POST {op: new|replan|draw|redraw|edit|pick|quote|make}（见 _anime.py）。"""
import os, sys
from http.server import BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
sys.path.insert(0, os.path.dirname(__file__))
from _http import send, body  # noqa: E402
from _auth import require, MAX_JOB_USD  # noqa: E402


class handler(BaseHTTPRequestHandler):
    def _run(self, fn):
        u = require(self, send)
        if not u:
            return
        from _mvqueue import turso_from_env
        from _owner import Owned
        try:
            send(self, 200, fn(Owned(turso_from_env(), u['id'])))
        except LookupError as e:
            send(self, 404, {'error': str(e)})
        except PermissionError as e:
            send(self, 409, {'error': str(e)})
        except (ValueError, KeyError, TypeError) as e:
            send(self, 400, {'error': str(e)})

    def do_GET(self):
        import _anime
        self._run(lambda db: _anime.cast_view(db, parse_qs(urlparse(self.path).query).get('style', ['C'])[0]))

    def do_POST(self):
        import _anime
        self._run(lambda db: _anime.handle_post(body(self, 256 * 1024), db, db, MAX_JOB_USD))
